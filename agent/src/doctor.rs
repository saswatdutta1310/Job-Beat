//! `jobbeat-agent doctor`: first-run sanity checks, plain English.
//!
//! Checks, in order:
//!   1. server connectivity  — GET /healthz (also measures RTT)
//!   2. clock skew           — compares the server's /healthz "now" with the
//!                             local clock (RTT-halved); the server corrects
//!                             timestamps with it, so big skew degrades data
//!   3. ingest auth          — sends one real heartbeat (204 = token OK,
//!                             401 = missing/wrong token)
//!   4. cron discovery       — what `jobbeat-agent` (no args) would find
//!   plus: pending spooled reports, if a daemon ever failed to deliver.
//!
//! Exit code 0 when no check failed (warnings allowed), 1 otherwise.

use std::time::{SystemTime, UNIX_EPOCH};

use crate::heartbeat::{build_client, heartbeat_payload, load_config, resolve_host_id};
use crate::{discover, hostname, JobSource};

const SKEW_WARN_S: f64 = 10.0;

pub async fn run() -> i32 {
    let cfg = load_config(None, |k| std::env::var(k).ok());
    println!("Jobbeat agent doctor");
    println!("  server URL : {}", cfg.server_url);
    if cfg.token.is_empty() {
        println!("  token      : (none configured)");
    } else {
        println!("  token      : configured (not printed)");
    }
    println!();

    let mut failures = 0u32;
    let client = build_client(&cfg);
    let base = cfg.server_url.trim_end_matches('/').to_string();

    // ---- 1. connectivity + 2. clock skew (both come from /healthz) --------
    let url = format!("{base}/healthz");
    let t0 = unix_now();
    let resp = client.get(&url).send().await;
    let rtt = unix_now() - t0;
    match resp {
        Err(e) => {
            failures += 1;
            print_check("FAIL", "Server connectivity",
                        &format!("cannot reach {url} — {e}"));
        }
        Ok(r) if !r.status().is_success() => {
            failures += 1;
            print_check("FAIL", "Server connectivity",
                        &format!("{url} answered HTTP {}", r.status().as_u16()));
        }
        Ok(r) => {
            let body: Option<serde_json::Value> = r.json().await.ok();
            print_check("OK", "Server connectivity",
                        &format!("{url} reachable in {:.0} ms", rtt * 1000.0));
            let server_now = body
                .as_ref()
                .and_then(|b| b.get("now"))
                .and_then(|v| v.as_str())
                .and_then(parse_rfc3339);
            match server_now {
                None => print_check("WARN", "Clock skew",
                                     "server did not report its time on /healthz"),
                Some(sn) => {
                    // server answered halfway through our request, on average
                    let local_mid = t0 + rtt / 2.0;
                    let skew = sn - local_mid;
                    let verdict = if skew.abs() <= SKEW_WARN_S { "OK" } else { "WARN" };
                    let what = if skew >= 0.0 { "behind" } else { "ahead of" };
                    print_check(verdict, "Clock skew", &format!(
                        "agent clock is {:.1}s {what} the server (tolerance ±{SKEW_WARN_S:.0}s; \
                         the server corrects for it automatically)",
                        skew.abs()));
                }
            }
        }
    }

    // ---- 3. ingest auth: one real heartbeat --------------------------------
    let host_id = resolve_host_id(&cfg);
    let hb = heartbeat_payload(&host_id, &hostname());
    match post_heartbeat(&client, &base, &cfg.token, &hb).await {
        Ok(status) if status == 204 => {
            if cfg.token.is_empty() {
                print_check("WARN", "Ingest auth",
                            "heartbeat accepted WITHOUT a token — the server has \
                             JOBBEAT_TOKEN unset; anyone can write to ingest");
            } else {
                print_check("OK", "Ingest auth", "heartbeat accepted (204)");
            }
        }
        Ok(status @ 400..=499) => {
            failures += 1;
            if status == 401 {
                let hint = if cfg.token.is_empty() {
                    "the server requires a token: set JOBBEAT_TOKEN for this agent"
                } else {
                    "the token was rejected: check JOBBEAT_TOKEN on both sides"
                };
                print_check("FAIL", "Ingest auth", &format!("HTTP 401 — {hint}"));
            } else {
                print_check("FAIL", "Ingest auth", &format!("HTTP {status}"));
            }
        }
        Ok(status) => {
            failures += 1;
            print_check("FAIL", "Ingest auth", &format!("unexpected HTTP {status}"));
        }
        Err(e) => {
            failures += 1;
            print_check("FAIL", "Ingest auth", &format!("request failed — {e}"));
        }
    }

    // ---- 4. cron discovery ---------------------------------------------------
    let jobs = discover();
    let cron = jobs.iter().filter(|j| j.source == JobSource::Cron).count();
    let systemd = jobs.iter().filter(|j| j.source == JobSource::Systemd).count();
    if jobs.is_empty() {
        print_check("WARN", "Cron discovery",
                    "no cron jobs or systemd timers found for this user — jobs \
                     only appear on the dashboard once you wrap a command with \
                     `jobbeat-agent run --name <job> -- <command>`");
    } else {
        print_check("OK", "Cron discovery", &format!(
            "found {cron} cron job(s) and {systemd} systemd timer(s); run \
             `jobbeat-agent` with no arguments to list them and see suggested \
             wrapper lines"));
    }

    // ---- bonus: undelivered spooled reports ---------------------------------
    let pending = count_spool();
    if pending > 0 {
        print_check("WARN", "Spool", &format!(
            "{pending} report(s) are spooled waiting for delivery — is the \
             daemon (`jobbeat-agent daemon`) running?"));
    }

    println!();
    if failures > 0 {
        println!("{failures} check(s) FAILED — fix the FAIL lines above.");
        1
    } else {
        println!("All checks passed (warnings, if any, are advisory).");
        0
    }
}

fn print_check(verdict: &str, name: &str, detail: &str) {
    println!("{verdict:<5} {name}: {detail}");
}

fn unix_now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

async fn post_heartbeat(
    client: &reqwest::Client,
    base: &str,
    token: &str,
    hb: &crate::heartbeat::Heartbeat,
) -> Result<u16, String> {
    let mut req = client.post(format!("{base}/ingest/v1/heartbeat")).json(hb);
    if !token.is_empty() {
        req = req.bearer_auth(token);
    }
    let resp = req.send().await.map_err(|e| e.to_string())?;
    Ok(resp.status().as_u16())
}

fn count_spool() -> usize {
    let dir = crate::spool::spool_dir();
    std::fs::read_dir(&dir)
        .map(|entries| {
            entries
                .filter_map(|e| e.ok())
                .filter(|e| e.path().extension().is_some_and(|x| x == "json"))
                .count()
        })
        .unwrap_or(0)
}

/// Parse "YYYY-MM-DDTHH:MM:SS[.frac][Z|±HH:MM]" into epoch seconds.
/// No chrono dependency: the agent already carries civil-date math.
pub(crate) fn parse_rfc3339(s: &str) -> Option<f64> {
    let b = s.as_bytes();
    if b.len() < 19 || b[4] != b'-' || b[7] != b'-' || (b[10] != b'T' && b[10] != b' ') {
        return None;
    }
    let num = |range: std::ops::Range<usize>| -> Option<i64> { s.get(range)?.parse().ok() };
    let (y, m, d) = (num(0..4)?, num(5..7)?, num(8..10)?);
    let (hh, mm, ss) = (num(11..13)?, num(14..16)?, num(17..19)?);

    let mut idx = 19;
    let mut frac = 0.0;
    if b.get(19) == Some(&b'.') {
        let start = 20;
        let mut end = start;
        while end < b.len() && b[end].is_ascii_digit() {
            end += 1;
        }
        if end == start {
            return None;
        }
        frac = s[start..end].parse::<f64>().ok()? / 10f64.powi((end - start) as i32);
        idx = end;
    }
    let offset_s = match s.get(idx..)? {
        "Z" | "z" | "" => 0.0,
        o => {
            let sign = match o.as_bytes().first() {
                Some(b'+') => 1.0,
                Some(b'-') => -1.0,
                _ => return None,
            };
            if o.len() < 6 {
                return None;
            }
            let oh: i64 = o[1..3].parse().ok()?;
            let om: i64 = o[4..6].parse().ok()?;
            sign * (oh * 3600 + om * 60) as f64
        }
    };
    let days = days_from_civil(y, m, d);
    Some(days as f64 * 86400.0 + (hh * 3600 + mm * 60 + ss) as f64 + frac - offset_s)
}

/// Howard Hinnant's civil date -> days-from-epoch (inverse of civil_from_days).
fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = if m > 2 { m - 3 } else { m + 9 };
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::iso8601;
    use std::time::Duration;

    #[test]
    fn parses_epoch_and_fractions() {
        assert_eq!(parse_rfc3339("1970-01-01T00:00:00Z"), Some(0.0));
        let ts = parse_rfc3339("2026-12-12T14:35:57.853090+00:00").unwrap();
        assert!((ts - 1_797_086_157.85309).abs() < 1e-6, "got {ts}");
    }

    #[test]
    fn parses_offsets() {
        // same instant written with a +05:30 offset
        let a = parse_rfc3339("2026-12-12T14:00:00Z").unwrap();
        let b = parse_rfc3339("2026-12-12T19:30:00+05:30").unwrap();
        assert!((a - b).abs() < 1e-6, "{a} vs {b}");
        let c = parse_rfc3339("2026-12-12T09:00:00-05:00").unwrap();
        assert!((a - c).abs() < 1e-6);
    }

    #[test]
    fn roundtrips_iso8601() {
        let t = SystemTime::UNIX_EPOCH + Duration::from_secs(1_797_086_157);
        assert_eq!(parse_rfc3339(&iso8601(t)), Some(1_797_086_157.0));
    }

    #[test]
    fn rejects_garbage() {
        assert_eq!(parse_rfc3339("not a date"), None);
        assert_eq!(parse_rfc3339("2026-12-12"), None);
    }
}
