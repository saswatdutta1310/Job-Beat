//! On-disk report spool (H6d): the wrapper writes one JSON file per report
//! (fast, local, atomic rename — the job is never delayed by the network),
//! and the daemon delivers oldest-first, deleting only after a 2xx. When the
//! spool exceeds its cap the oldest report is dropped with a log line.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use crate::heartbeat::Config;

pub const SPOOL_CAP_DEFAULT: usize = 1000;
const DRAIN_BACKOFF_BASE_S: u64 = 5;
const DRAIN_BACKOFF_MAX_S: u64 = 15 * 60;

pub fn spool_dir() -> PathBuf {
    if let Some(d) = std::env::var_os("JOBBEAT_SPOOL_DIR") {
        return PathBuf::from(d);
    }
    crate::heartbeat::state_dir().join("spool")
}

fn sanitize(s: &str) -> String {
    s.chars()
        .map(|c| if c.is_ascii_alphanumeric() || matches!(c, '-' | '.' | '_') { c } else { '_' })
        .collect()
}

/// Monotonic sequence so two reports in the same nanosecond still sort.
fn seq() -> u64 {
    static SEQ: AtomicU64 = AtomicU64::new(0);
    SEQ.fetch_add(1, Ordering::Relaxed)
}

fn spool_file_name(run_id: &str) -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    format!("{nanos:020}-{:04}-{}.json", seq() % 10_000, sanitize(run_id))
}

/// Spooled reports, oldest first (file names are zero-padded timestamps).
pub fn pending(dir: &Path) -> Vec<PathBuf> {
    let mut files: Vec<PathBuf> = fs::read_dir(dir)
        .map(|rd| {
            rd.flatten()
                .map(|e| e.path())
                .filter(|p| p.extension().map(|e| e == "json").unwrap_or(false))
                .collect()
        })
        .unwrap_or_default();
    files.sort();
    files
}

/// Write one report into `dir`; drop oldest files beyond `cap`.
pub fn enqueue_report_with(
    dir: &Path,
    cap: usize,
    json: &str,
    run_id: &str,
) -> std::io::Result<PathBuf> {
    fs::create_dir_all(dir)?;
    let name = spool_file_name(run_id);
    let path = dir.join(&name);
    let tmp = dir.join(format!(".{name}.tmp"));
    fs::write(&tmp, json)?;
    fs::rename(&tmp, &path)?;

    let mut files = pending(dir);
    while files.len() > cap {
        let oldest = files.remove(0);
        eprintln!(
            "jobbeat-agent: spool at cap ({cap}), dropping oldest report {}",
            oldest.display()
        );
        let _ = fs::remove_file(oldest);
    }
    Ok(path)
}

pub fn enqueue_report(json: &str, run_id: &str) -> std::io::Result<PathBuf> {
    let dir = spool_dir();
    let cap = std::env::var("JOBBEAT_SPOOL_CAP")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(SPOOL_CAP_DEFAULT);
    enqueue_report_with(&dir, cap, json, run_id)
}

#[derive(Debug, Default, PartialEq)]
pub struct DrainResult {
    pub sent: usize,
    pub errors: usize,
}

/// Deliver spooled reports oldest-first. Stops at the first failure so a dead
/// server is not hammered; the caller backs off and retries later. Only a 2xx
/// (200 duplicate or 201 created) deletes the file.
pub async fn drain_spool_with(
    client: &reqwest::Client,
    cfg: &Config,
    dir: &Path,
) -> DrainResult {
    let url = format!("{}/ingest/v1/runs", cfg.server_url.trim_end_matches('/'));
    let mut result = DrainResult::default();
    for file in pending(dir) {
        let Ok(json) = fs::read_to_string(&file) else {
            continue;
        };
        let mut req = client
            .post(&url)
            .header("content-type", "application/json")
            .body(json);
        if !cfg.token.is_empty() {
            req = req.bearer_auth(&cfg.token);
        }
        match req.send().await {
            Ok(resp) if resp.status().is_success() => {
                let _ = fs::remove_file(&file);
                result.sent += 1;
            }
            Ok(resp) => {
                eprintln!(
                    "jobbeat-agent: server rejected {}: {}",
                    file.display(),
                    resp.status()
                );
                result.errors += 1;
                break;
            }
            Err(e) => {
                eprintln!("jobbeat-agent: could not send {}: {e}", file.display());
                result.errors += 1;
                break;
            }
        }
    }
    result
}

pub async fn drain_spool(client: &reqwest::Client, cfg: &Config) -> DrainResult {
    drain_spool_with(client, cfg, &spool_dir()).await
}

/// Exponential backoff for drain retries: 5s, 10s, ... capped at 15 min.
pub fn drain_backoff(consecutive_failures: u32) -> Duration {
    let shift = consecutive_failures.saturating_sub(1).min(8);
    let secs = DRAIN_BACKOFF_BASE_S
        .saturating_mul(1u64 << shift)
        .min(DRAIN_BACKOFF_MAX_S);
    Duration::from_secs(secs)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::sync::atomic::AtomicBool;
    use std::sync::{Arc, Mutex};

    fn tmp_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "jobbeat-spool-{tag}-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        fs::remove_dir_all(&dir).ok();
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn enqueue_and_pending_order() {
        let dir = tmp_dir("order");
        enqueue_report_with(&dir, 100, "{\"run_id\":\"r1\"}", "r1").unwrap();
        enqueue_report_with(&dir, 100, "{\"run_id\":\"r2\"}", "r2").unwrap();
        enqueue_report_with(&dir, 100, "{\"run_id\":\"r3\"}", "r3").unwrap();
        let files = pending(&dir);
        assert_eq!(files.len(), 3);
        let bodies: Vec<String> = files.iter().map(|f| fs::read_to_string(f).unwrap()).collect();
        assert_eq!(bodies[0], "{\"run_id\":\"r1\"}"); // oldest first
        assert_eq!(bodies[2], "{\"run_id\":\"r3\"}");
        fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn cap_drops_oldest_beyond_limit() {
        let dir = tmp_dir("cap");
        enqueue_report_with(&dir, 2, "{\"run_id\":\"r1\"}", "r1").unwrap();
        enqueue_report_with(&dir, 2, "{\"run_id\":\"r2\"}", "r2").unwrap();
        enqueue_report_with(&dir, 2, "{\"run_id\":\"r3\"}", "r3").unwrap();
        let files = pending(&dir);
        assert_eq!(files.len(), 2);
        let bodies: Vec<String> = files.iter().map(|f| fs::read_to_string(f).unwrap()).collect();
        assert!(!bodies.iter().any(|b| b.contains("r1")), "oldest must be dropped");
        assert!(bodies.iter().any(|b| b.contains("r2")));
        assert!(bodies.iter().any(|b| b.contains("r3")));
        fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn file_names_are_sanitized() {
        let dir = tmp_dir("sanitize");
        let p = enqueue_report_with(&dir, 10, "{}", "weird/../run:id").unwrap();
        let name = p.file_name().unwrap().to_string_lossy().to_string();
        assert!(name.ends_with(".json"));
        assert!(!name.contains('/'), "no path separators: {name}");
        assert!(!name.contains(':'), "no colons: {name}");
        fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn backoff_grows_exponentially_and_caps() {
        assert_eq!(drain_backoff(1), Duration::from_secs(5));
        assert_eq!(drain_backoff(2), Duration::from_secs(10));
        assert_eq!(drain_backoff(4), Duration::from_secs(40));
        assert_eq!(drain_backoff(30), Duration::from_secs(DRAIN_BACKOFF_MAX_S));
    }

    /// Minimal HTTP server: accepts POSTs, records bodies, answers 204.
    /// While `up` is false it accepts and immediately closes (a "down"
    /// server from reqwest's point of view).
    struct FakeServer {
        addr: std::net::SocketAddr,
        up: Arc<AtomicBool>,
        bodies: Arc<Mutex<Vec<String>>>,
    }

    fn spawn_fake_server() -> FakeServer {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let up = Arc::new(AtomicBool::new(false));
        let bodies: Arc<Mutex<Vec<String>>> = Arc::new(Mutex::new(Vec::new()));
        let up2 = Arc::clone(&up);
        let bodies2 = Arc::clone(&bodies);
        std::thread::spawn(move || {
            for conn in listener.incoming() {
                let Ok(mut stream) = conn else { continue };
                if !up2.load(Ordering::Acquire) {
                    continue; // drop the socket: server "down"
                }
                let mut data = Vec::new();
                let mut buf = [0u8; 8192];
                loop {
                    let n = stream.read(&mut buf).unwrap_or(0);
                    if n == 0 {
                        break;
                    }
                    data.extend_from_slice(&buf[..n]);
                    if let Some(pos) = data.windows(4).position(|w| w == b"\r\n\r\n") {
                        let headers = String::from_utf8_lossy(&data[..pos]).to_lowercase();
                        let len: usize = headers
                            .lines()
                            .find_map(|l| l.strip_prefix("content-length:"))
                            .and_then(|v| v.trim().parse().ok())
                            .unwrap_or(0);
                        if data.len() >= pos + 4 + len {
                            break;
                        }
                    }
                }
                bodies2.lock().unwrap().push(String::from_utf8_lossy(&data).to_string());
                stream
                    .write_all(
                        b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
                    )
                    .unwrap();
            }
        });
        FakeServer { addr, up, bodies }
    }

    #[tokio::test]
    async fn reports_survive_downtime_and_arrive_exactly_once() {
        let dir = tmp_dir("downtime");
        let srv = spawn_fake_server();
        let cfg = Config {
            server_url: format!("http://{}", srv.addr),
            token: String::new(),
            heartbeat_interval_s: 15,
            ..Config::default()
        };
        let client = reqwest::Client::new();

        // Server down: 3 jobs run, each report is spooled, none is lost.
        for i in 1..=3 {
            enqueue_report_with(&dir, 100, &format!("{{\"run_id\":\"r{i}\"}}"), &format!("r{i}"))
                .unwrap();
        }
        assert_eq!(pending(&dir).len(), 3);
        let r = drain_spool_with(&client, &cfg, &dir).await;
        assert_eq!(r.sent, 0, "nothing can be sent while the server is down");
        assert!(r.errors > 0);
        assert_eq!(pending(&dir).len(), 3, "failed sends keep their spool files");

        // Server up: everything drains oldest-first.
        srv.up.store(true, Ordering::Release);
        let r = drain_spool_with(&client, &cfg, &dir).await;
        assert_eq!(r.sent, 3);
        assert_eq!(r.errors, 0);
        assert_eq!(pending(&dir).len(), 0, "files are deleted only after 2xx");

        for i in 1..=3 {
            let hits = srv
                .bodies
                .lock()
                .unwrap()
                .iter()
                .filter(|b| b.contains(&format!("\"run_id\":\"r{i}\"")))
                .count();
            assert_eq!(hits, 1, "report r{i} must arrive exactly once, got {hits}");
        }

        // Nothing left to send; a further drain is a no-op.
        let r = drain_spool_with(&client, &cfg, &dir).await;
        assert_eq!(r.sent, 0);
        fs::remove_dir_all(&dir).ok();
    }
}
