//! Host identity, TOML config, and the heartbeat loop (H6c).
//!
//! Identity: a stable `host_id` is generated once and stored under
//! /var/lib/jobbeat (root) or ~/.local/share/jobbeat otherwise.
//! Config: TOML file (server URL, token, intervals), every field overridable
//! by env (JOBBEAT_SERVER_URL, JOBBEAT_TOKEN, JOBBEAT_HEARTBEAT_S).
//! Heartbeat: POSTs HeartbeatIn to the server every interval, forever;
//! a failed or rejected heartbeat logs and retries on the next tick — the
//! daemon must survive server downtime.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use serde::{Deserialize, Serialize};

use crate::spool;
use crate::{hostname, iso8601};

pub const AGENT_VERSION: &str = env!("CARGO_PKG_VERSION");

#[derive(Debug, Clone)]
pub struct Config {
    pub server_url: String,
    pub token: String,
    pub heartbeat_interval_s: u64,
}

impl Default for Config {
    fn default() -> Self {
        Config {
            server_url: "http://localhost:8000".into(),
            token: String::new(),
            heartbeat_interval_s: 15,
        }
    }
}

/// The subset of fields allowed in the TOML file; everything is optional.
#[derive(Debug, Default, Deserialize)]
struct FileConfig {
    server_url: Option<String>,
    token: Option<String>,
    heartbeat_interval_s: Option<u64>,
}

fn default_config_path() -> Option<PathBuf> {
    if Path::new("/etc/jobbeat/agent.toml").exists() {
        return Some(PathBuf::from("/etc/jobbeat/agent.toml"));
    }
    std::env::var_os("XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".config")))
        .map(|base| base.join("jobbeat/agent.toml"))
}

/// Load config from `path` (or the default locations), then apply env
/// overrides. `env_lookup` is a function so tests can inject values
/// without mutating process env.
pub fn load_config(path: Option<&Path>, env_lookup: impl Fn(&str) -> Option<String>) -> Config {
    let mut cfg = Config::default();
    let path = match path.map(Path::to_path_buf).or_else(default_config_path) {
        Some(p) => p,
        None => return cfg,
    };
    match fs::read_to_string(&path) {
        Ok(text) => match toml::from_str::<FileConfig>(&text) {
            Ok(f) => {
                if let Some(u) = f.server_url {
                    cfg.server_url = u;
                }
                if let Some(t) = f.token {
                    cfg.token = t;
                }
                if let Some(s) = f.heartbeat_interval_s {
                    cfg.heartbeat_interval_s = s;
                }
            }
            Err(e) => eprintln!("jobbeat-agent: ignoring malformed config {}: {e}", path.display()),
        },
        Err(_) if path.as_path() == Path::new("/etc/jobbeat/agent.toml") => {
            // exists() said it was there; unreadable is not fatal here
        }
        Err(_) => {} // no config file yet: defaults are fine
    }
    if let Some(u) = env_lookup("JOBBEAT_SERVER_URL") {
        cfg.server_url = u;
    }
    if let Some(t) = env_lookup("JOBBEAT_TOKEN") {
        cfg.token = t;
    }
    if let Some(s) = env_lookup("JOBBEAT_HEARTBEAT_S").and_then(|v| v.parse().ok()) {
        cfg.heartbeat_interval_s = s;
    }
    cfg
}

// ---- identity --------------------------------------------------------------

/// /var/lib/jobbeat when we can create it (root), else ~/.local/share/jobbeat.
pub fn state_dir() -> PathBuf {
    let system = Path::new("/var/lib/jobbeat");
    if fs::create_dir_all(system).is_ok() {
        return system.to_path_buf();
    }
    let home = std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."));
    let dir = home.join(".local/share/jobbeat");
    let _ = fs::create_dir_all(&dir);
    dir
}

/// Read the stored host_id, generating and persisting one on first run.
pub fn load_or_create_host_id(dir: &Path) -> String {
    let file = dir.join("host_id");
    if let Ok(id) = fs::read_to_string(&file) {
        let id = id.trim();
        if !id.is_empty() {
            return id.to_string();
        }
    }
    let id = new_host_id();
    let _ = fs::create_dir_all(dir);
    let _ = fs::write(&file, &id);
    id
}

fn new_host_id() -> String {
    // Prefer the kernel boot id (readable, unique); fall back to clock+pid.
    if let Ok(boot) = fs::read_to_string("/proc/sys/kernel/random/boot_id") {
        let hex: String = boot.trim().chars().filter(|c| c.is_ascii_hexdigit()).collect();
        if hex.len() >= 12 {
            return format!("host-{}", &hex[..12]);
        }
    }
    let nanos = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    format!("host-{:012x}", nanos & 0xffff_ffff_ffff)
}

/// The agent's stable identity, honoring an explicit JOBBEAT_HOST_ID.
pub fn resolve_host_id() -> String {
    if let Some(id) = std::env::var("JOBBEAT_HOST_ID").ok().filter(|s| !s.is_empty()) {
        return id;
    }
    load_or_create_host_id(&state_dir())
}

// ---- heartbeat -------------------------------------------------------------

#[derive(Debug, Serialize)]
pub struct Heartbeat {
    pub host_id: String,
    pub hostname: String,
    pub agent_version: &'static str,
    pub sent_at: String,
}

pub fn heartbeat_payload(host_id: &str, hostname: &str) -> Heartbeat {
    Heartbeat {
        host_id: host_id.to_string(),
        hostname: hostname.to_string(),
        agent_version: AGENT_VERSION,
        sent_at: iso8601(SystemTime::now()),
    }
}

/// POST one heartbeat. Ok(()) on 2xx; Err carries a short reason for the log.
pub async fn send_heartbeat(client: &reqwest::Client, cfg: &Config, hb: &Heartbeat) -> Result<(), String> {
    let url = format!("{}/ingest/v1/heartbeat", cfg.server_url.trim_end_matches('/'));
    let mut req = client.post(&url).json(hb);
    if !cfg.token.is_empty() {
        req = req.bearer_auth(&cfg.token);
    }
    let resp = req.send().await.map_err(|e| e.to_string())?;
    let status = resp.status();
    if status.is_success() {
        Ok(())
    } else {
        Err(format!("server returned {status}"))
    }
}

/// Never returns: heartbeats, then drains the report spool each tick.
pub async fn heartbeat_loop(cfg: Config, host_id: String, host: String) -> ! {
    let interval = Duration::from_secs(cfg.heartbeat_interval_s.max(1));
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(10))
        .build()
        .expect("reqwest client");
    let mut next_drain = tokio::time::Instant::now();
    let mut drain_failures: u32 = 0;
    loop {
        let hb = heartbeat_payload(&host_id, &host);
        if let Err(e) = send_heartbeat(&client, &cfg, &hb).await {
            eprintln!("jobbeat-agent: heartbeat failed: {e}");
        }
        if tokio::time::Instant::now() >= next_drain {
            let result = spool::drain_spool(&client, &cfg).await;
            if result.errors == 0 {
                drain_failures = 0;
                if result.sent > 0 {
                    eprintln!("jobbeat-agent: delivered {} spooled report(s)", result.sent);
                }
            } else {
                drain_failures += 1;
                let backoff = spool::drain_backoff(drain_failures);
                eprintln!(
                    "jobbeat-agent: spool drain failed ({}), next attempt in {backoff:?}",
                    result.errors
                );
                next_drain = tokio::time::Instant::now() + backoff;
            }
        }
        tokio::time::sleep(interval).await;
    }
}

/// `jobbeat-agent daemon`: identity + config, then heartbeat forever.
pub async fn run_daemon() -> ! {
    let cfg = load_config(None, |k| std::env::var(k).ok());
    let host_id = resolve_host_id();
    let host = hostname();
    println!(
        "jobbeat-agent {AGENT_VERSION}: host_id={host_id} server={}",
        cfg.server_url
    );
    heartbeat_loop(cfg, host_id, host).await
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn no_env(_: &str) -> Option<String> {
        None
    }

    #[test]
    fn config_defaults_when_nothing_exists() {
        let cfg = load_config(None, no_env);
        assert_eq!(cfg.server_url, "http://localhost:8000");
        assert_eq!(cfg.token, "");
        assert_eq!(cfg.heartbeat_interval_s, 15);
    }

    #[test]
    fn config_file_fields_are_loaded() {
        let dir = std::env::temp_dir().join(format!("jobbeat-test-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("agent.toml");
        let mut f = fs::File::create(&path).unwrap();
        writeln!(f, "server_url = \"https://jobbeat.example.com\"").unwrap();
        writeln!(f, "token = \"tok-file\"").unwrap();
        writeln!(f, "heartbeat_interval_s = 30").unwrap();
        drop(f);

        let cfg = load_config(Some(&path), no_env);
        assert_eq!(cfg.server_url, "https://jobbeat.example.com");
        assert_eq!(cfg.token, "tok-file");
        assert_eq!(cfg.heartbeat_interval_s, 30);
        fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn env_overrides_beat_the_file() {
        let dir = std::env::temp_dir().join(format!("jobbeat-test-env-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("agent.toml");
        fs::write(&path, "server_url = \"https://from-file\"\nheartbeat_interval_s = 30\n").unwrap();

        let cfg = load_config(Some(&path), |k| match k {
            "JOBBEAT_SERVER_URL" => Some("https://from-env".into()),
            "JOBBEAT_TOKEN" => Some("tok-env".into()),
            "JOBBEAT_HEARTBEAT_S" => Some("45".into()),
            _ => None,
        });
        assert_eq!(cfg.server_url, "https://from-env");
        assert_eq!(cfg.token, "tok-env");
        assert_eq!(cfg.heartbeat_interval_s, 45);
        fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn malformed_config_falls_back_to_defaults() {
        let path = std::env::temp_dir().join(format!("jobbeat-bad-{}.toml", std::process::id()));
        fs::write(&path, "this is not = = toml {{{{").unwrap();
        let cfg = load_config(Some(&path), no_env);
        assert_eq!(cfg.server_url, "http://localhost:8000");
        fs::remove_file(&path).ok();
    }

    #[test]
    fn host_id_is_created_once_and_stable() {
        let dir = std::env::temp_dir().join(format!("jobbeat-id-{}", std::process::id()));
        fs::remove_dir_all(&dir).ok();
        let first = load_or_create_host_id(&dir);
        let second = load_or_create_host_id(&dir);
        assert_eq!(first, second);
        assert!(first.starts_with("host-"), "got {first}");
        assert_eq!(first.len(), "host-".len() + 12);
        fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn heartbeat_payload_matches_contract() {
        let hb = heartbeat_payload("host-abc", "web-01");
        assert_eq!(hb.host_id, "host-abc");
        assert_eq!(hb.hostname, "web-01");
        assert_eq!(hb.agent_version, AGENT_VERSION);
        assert!(hb.sent_at.ends_with('Z'));
        let json = serde_json::to_string(&hb).unwrap();
        for field in ["\"host_id\":\"host-abc\"", "\"hostname\":\"web-01\"", "\"agent_version\""] {
            assert!(json.contains(field), "missing {field} in {json}");
        }
    }
}
