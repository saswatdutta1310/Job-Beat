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

#[derive(Debug, Clone, Default)]
pub struct Config {
    pub server_url: String,
    pub token: String,
    pub heartbeat_interval_s: u64,
    /// mTLS (H6e): trust the server only when signed by this CA.
    pub ca_cert: Option<PathBuf>,
    /// mTLS (H6e): present this client cert; its CN becomes the host id.
    pub client_cert: Option<PathBuf>,
    pub client_key: Option<PathBuf>,
}

impl Config {
    pub fn dev() -> Config {
        Config {
            server_url: "http://localhost:8000".into(),
            token: String::new(),
            heartbeat_interval_s: 15,
            ca_cert: None,
            client_cert: None,
            client_key: None,
        }
    }

    /// True when the agent should speak mTLS.
    pub fn mtls(&self) -> bool {
        self.client_cert.is_some() && self.client_key.is_some()
    }
}

/// The subset of fields allowed in the TOML file; everything is optional.
#[derive(Debug, Default, Deserialize)]
struct FileConfig {
    server_url: Option<String>,
    token: Option<String>,
    heartbeat_interval_s: Option<u64>,
    ca_cert: Option<String>,
    client_cert: Option<String>,
    client_key: Option<String>,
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
    let mut cfg = Config::dev();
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
                if let Some(c) = f.ca_cert {
                    cfg.ca_cert = Some(PathBuf::from(c));
                }
                if let Some(c) = f.client_cert {
                    cfg.client_cert = Some(PathBuf::from(c));
                }
                if let Some(k) = f.client_key {
                    cfg.client_key = Some(PathBuf::from(k));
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
    for (env, field) in [
        ("JOBBEAT_CA_CERT", &mut cfg.ca_cert),
        ("JOBBEAT_CLIENT_CERT", &mut cfg.client_cert),
        ("JOBBEAT_CLIENT_KEY", &mut cfg.client_key),
    ] {
        if let Some(v) = env_lookup(env) {
            *field = Some(PathBuf::from(v));
        }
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

/// The agent's stable identity: explicit JOBBEAT_HOST_ID wins, then the
/// client cert's CN (mTLS deployments), else the generated state file.
pub fn resolve_host_id(cfg: &Config) -> String {
    if let Some(id) = std::env::var("JOBBEAT_HOST_ID").ok().filter(|s| !s.is_empty()) {
        return id;
    }
    if let Some(cert) = &cfg.client_cert {
        if let Some(cn) = cert_cn(cert) {
            return cn;
        }
    }
    load_or_create_host_id(&state_dir())
}

/// CN from an RFC2253 subject, e.g. "subject=CN=web-01,O=Jobbeat".
pub fn cn_from_rfc2253(subject: &str) -> Option<String> {
    let subject = subject.trim().strip_prefix("subject=").unwrap_or(subject.trim());
    subject
        .split(',')
        .find_map(|p| p.trim().strip_prefix("CN="))
        .map(str::to_string)
}

/// The client cert's CN via openssl (mTLS identity, H6e).
pub fn cert_cn(cert: &Path) -> Option<String> {
    let out = std::process::Command::new("openssl")
        .arg("x509")
        .arg("-in")
        .arg(cert)
        .args(["-noout", "-subject", "-nameopt", "RFC2253"])
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    cn_from_rfc2253(&String::from_utf8_lossy(&out.stdout))
}

/// reqwest client with the configured client identity and CA (H6e). Falls
/// back to plain HTTP dev mode when no certs are configured.
pub fn build_client(cfg: &Config) -> reqwest::Client {
    let mut builder = reqwest::Client::builder().timeout(Duration::from_secs(10));
    if let (Some(cert), Some(key)) = (&cfg.client_cert, &cfg.client_key) {
        let mut pem = String::new();
        match (fs::read_to_string(key), fs::read_to_string(cert)) {
            (Ok(k), Ok(c)) => {
                pem.push_str(&k);
                pem.push('\n');
                pem.push_str(&c);
                match reqwest::Identity::from_pem(pem.as_bytes()) {
                    Ok(id) => builder = builder.identity(id),
                    Err(e) => eprintln!("jobbeat-agent: bad client identity: {e}"),
                }
            }
            (Err(e), _) | (_, Err(e)) => {
                eprintln!("jobbeat-agent: cannot read client cert/key: {e}")
            }
        }
    }
    if let Some(ca) = &cfg.ca_cert {
        match fs::read(ca) {
            Ok(pem) => match reqwest::Certificate::from_pem(&pem) {
                Ok(c) => {
                    builder = builder.add_root_certificate(c);
                }
                Err(e) => eprintln!("jobbeat-agent: bad CA cert {}: {e}", ca.display()),
            },
            Err(e) => eprintln!("jobbeat-agent: cannot read CA cert {}: {e}", ca.display()),
        }
    }
    builder.build().expect("reqwest client")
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
    let client = build_client(&cfg);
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
    let host_id = resolve_host_id(&cfg);
    let host = hostname();
    println!(
        "jobbeat-agent {AGENT_VERSION}: host_id={host_id} server={}{}",
        cfg.server_url,
        if cfg.mtls() { " (mTLS)" } else { "" }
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
    fn cert_paths_load_from_file_and_env() {
        let dir = std::env::temp_dir().join(format!("jobbeat-cert-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("agent.toml");
        fs::write(
            &path,
            "client_cert = \"/etc/jobbeat/agent.crt\"\nclient_key = \"/etc/jobbeat/agent.key\"\n",
        )
        .unwrap();
        let cfg = load_config(Some(&path), |k| match k {
            "JOBBEAT_CA_CERT" => Some("/env/ca.crt".into()),
            _ => None,
        });
        assert_eq!(cfg.client_cert.as_deref(), Some(Path::new("/etc/jobbeat/agent.crt")));
        assert_eq!(cfg.client_key.as_deref(), Some(Path::new("/etc/jobbeat/agent.key")));
        assert_eq!(cfg.ca_cert.as_deref(), Some(Path::new("/env/ca.crt")));
        assert!(cfg.mtls());
        fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn no_certs_means_no_mtls() {
        let cfg = load_config(None, no_env);
        assert!(!cfg.mtls());
    }

    #[test]
    fn cn_extraction_from_rfc2253_subjects() {
        assert_eq!(cn_from_rfc2253("subject=CN=web-01"), Some("web-01".into()));
        assert_eq!(
            cn_from_rfc2253("subject=CN=db-01,O=Jobbeat,C=IN"),
            Some("db-01".into())
        );
        assert_eq!(cn_from_rfc2253("subject=O=Jobbeat"), None);
        assert_eq!(cn_from_rfc2253(""), None);
    }

    #[test]
    fn cert_cn_reads_a_real_cert() {
        if !std::process::Command::new("openssl").arg("version").output().is_ok() {
            return; // no openssl here: CN-via-cert path is skipped
        }
        let dir = std::env::temp_dir().join(format!("jobbeat-cn-{}", std::process::id()));
        fs::remove_dir_all(&dir).ok();
        fs::create_dir_all(&dir).unwrap();
        let crt = dir.join("agent.crt");
        let ok = std::process::Command::new("openssl")
            .args(["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1"])
            .arg("-keyout").arg(dir.join("agent.key"))
            .arg("-out").arg(&crt)
            .arg("-subj").arg("/CN=cert-host-name")
            .output()
            .unwrap();
        assert!(ok.status.success(), "openssl key generation failed");
        assert_eq!(cert_cn(&crt), Some("cert-host-name".into()));
        fs::remove_dir_all(&dir).ok();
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
