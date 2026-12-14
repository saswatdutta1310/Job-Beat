//! Jobbeat agent: job discovery (cron + systemd timers) and the `run`
//! wrapper. Discovery is read-only; `jobbeat-agent run --name <n> -- <cmd...>`
//! wraps a job, passing its output through live while keeping a 200-line
//! ring buffer, and builds a RunReportIn JSON (printed on stderr until the
//! H6 heartbeat/spool ships). Next: ingest over mTLS (docs/briefs/HERMES_BACKEND.md).

use std::collections::VecDeque;
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

mod doctor;
mod heartbeat;
mod spool;

#[derive(Debug, PartialEq, Clone)]
pub(crate) enum JobSource {
    Cron,
    Systemd,
}

#[derive(Debug, PartialEq)]
pub(crate) struct DiscoveredJob {
    name: String,
    command: String,
    schedule: String,
    source: JobSource,
    /// Present on /etc/crontab and /etc/cron.d entries (7th-from... 6th field).
    user: Option<String>,
}

/// Short stable job name derived from the command's executable basename.
fn job_name(command: &str) -> String {
    let exe = command.split_whitespace().next().unwrap_or("job");
    exe.rsplit('/').next().unwrap_or(exe).to_string()
}

// ---- crontab parsing -------------------------------------------------------

fn parse_user_crontab(text: &str) -> Vec<DiscoveredJob> {
    text.lines()
        .map(str::trim)
        .filter(|l| !l.is_empty() && !l.starts_with('#'))
        .filter_map(parse_user_line)
        .collect()
}

fn parse_user_line(line: &str) -> Option<DiscoveredJob> {
    let f: Vec<&str> = line.split_whitespace().collect();
    if f.is_empty() || f[0].contains('=') {
        return None; // env assignment or malformed
    }
    let (schedule, rest) = if f[0].starts_with('@') {
        (f[0].to_string(), &f[1..])
    } else {
        if f.len() < 6 {
            return None;
        }
        (f[..5].join(" "), &f[5..])
    };
    let command = rest.join(" ");
    if command.is_empty() {
        return None;
    }
    Some(DiscoveredJob {
        name: job_name(&command),
        schedule,
        source: JobSource::Cron,
        user: None,
        command,
    })
}

/// /etc/crontab and /etc/cron.d/*: every entry has a user field after the
/// five schedule fields (or after an @-shorthand).
fn parse_system_crontab(text: &str) -> Vec<DiscoveredJob> {
    text.lines()
        .map(str::trim)
        .filter(|l| !l.is_empty() && !l.starts_with('#'))
        .filter_map(parse_system_line)
        .collect()
}

fn parse_system_line(line: &str) -> Option<DiscoveredJob> {
    let f: Vec<&str> = line.split_whitespace().collect();
    if f.is_empty() {
        return None;
    }
    let (schedule, user, rest) = if f[0].starts_with('@') {
        if f.len() < 3 || f[0].contains('=') {
            return None;
        }
        (f[0].to_string(), f[1], &f[2..])
    } else {
        if f.len() < 7 || f[0].contains('=') || f[..5].iter().any(|p| p.contains('=')) {
            return None; // env assignment or malformed
        }
        (f[..5].join(" "), f[5], &f[6..])
    };
    if user.contains('=') {
        return None; // env assignment with a value containing spaces
    }
    let command = rest.join(" ");
    if command.is_empty() {
        return None;
    }
    Some(DiscoveredJob {
        name: job_name(&command),
        schedule,
        source: JobSource::Cron,
        user: Some(user.to_string()),
        command,
    })
}

// ---- systemd timer parsing ---------------------------------------------------

struct TimerRow {
    unit: String,
    /// The service unit(s) the timer activates; may list several.
    activates: String,
}

/// `systemctl list-timers --all --no-pager --no-legend` rows.
/// Columns NEXT/LEFT/LAST/PASSED are locale-dependent and contain spaces, so
/// anchor on the unique `<unit>.timer` token: everything before it is time
/// data, everything after is the ACTIVATES service list.
fn parse_list_timers(text: &str) -> Vec<TimerRow> {
    text.lines()
        .map(str::trim)
        .filter(|l| !l.is_empty() && !l.starts_with("NEXT"))
        .filter_map(|l| {
            let f: Vec<&str> = l.split_whitespace().collect();
            let unit_idx = f.iter().position(|p| p.ends_with(".timer"))?;
            if unit_idx < 3 {
                return None; // too little time data before the unit name
            }
            Some(TimerRow {
                unit: f[unit_idx].to_string(),
                activates: f[unit_idx + 1..].join(" "),
            })
        })
        .collect()
}

fn parse_oncalendar(unit_text: &str) -> Option<String> {
    unit_text
        .lines()
        .filter_map(|l| l.trim().strip_prefix("OnCalendar="))
        .map(str::trim)
        .next()
        .map(str::to_string)
}

/// Timer schedule: prefer OnCalendar (cron-like), else the recurring
/// monotonic interval (OnUnitActiveSec, then OnBootSec).
fn parse_timer_schedule(unit_text: &str) -> Option<String> {
    parse_oncalendar(unit_text).or_else(|| {
        unit_text
            .lines()
            .filter_map(|l| l.trim().strip_prefix("OnUnitActiveSec="))
            .map(str::trim)
            .next()
            .map(str::to_string)
            .or_else(|| {
                unit_text
                    .lines()
                    .filter_map(|l| l.trim().strip_prefix("OnBootSec="))
                    .map(str::trim)
                    .next()
                    .map(str::to_string)
            })
    })
}

fn parse_exec_start(service_text: &str) -> Option<String> {
    service_text
        .lines()
        .find_map(|l| l.trim().strip_prefix("ExecStart="))
        .map(str::to_string)
}

// ---- discovery (IO) ----------------------------------------------------------

fn discover_user_crontab() -> Vec<DiscoveredJob> {
    Command::new("crontab")
        .arg("-l")
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map(|o| parse_user_crontab(&String::from_utf8_lossy(&o.stdout)))
        .unwrap_or_default()
}

fn discover_system_crontabs() -> Vec<DiscoveredJob> {
    let mut jobs = Vec::new();
    if let Ok(text) = fs::read_to_string("/etc/crontab") {
        jobs.extend(parse_system_crontab(&text));
    }
    if let Ok(entries) = fs::read_dir("/etc/cron.d") {
        for entry in entries.flatten() {
            let path = entry.path();
            let name = entry.file_name();
            let name = name.to_string_lossy();
            if name.starts_with('.') || name.ends_with(".rpmnew") || name.ends_with(".dpkg-") {
                continue; // packaging leftovers / placeholders
            }
            if let Ok(text) = fs::read_to_string(&path) {
                jobs.extend(parse_system_crontab(&text));
            }
        }
    }
    jobs
}

fn systemctl_cat(unit: &str) -> Option<String> {
    let out = Command::new("systemctl")
        .args(["cat", unit, "--no-pager"])
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    Some(String::from_utf8_lossy(&out.stdout).into_owned())
}

fn discover_systemd_timers() -> Vec<DiscoveredJob> {
    let out = Command::new("systemctl")
        .args(["list-timers", "--all", "--no-pager", "--no-legend"])
        .output();
    let Ok(o) = out else {
        return Vec::new();
    };
    if !o.status.success() {
        return Vec::new(); // no systemd here (container?) — fine
    }
    let mut jobs = Vec::new();
    for row in parse_list_timers(&String::from_utf8_lossy(&o.stdout)) {
        let Some(service) = row.activates.split_whitespace().next() else {
            continue;
        };
        let schedule = systemctl_cat(&row.unit)
            .as_deref()
            .and_then(parse_timer_schedule)
            .unwrap_or_default();
        let command = systemctl_cat(service)
            .as_deref()
            .and_then(parse_exec_start)
            .unwrap_or_else(|| format!("systemctl start {service}"));
        jobs.push(DiscoveredJob {
            name: row.unit.trim_end_matches(".timer").to_string(),
            command,
            schedule,
            source: JobSource::Systemd,
            user: None,
        });
    }
    jobs
}

pub(crate) fn discover() -> Vec<DiscoveredJob> {
    let mut jobs = Vec::new();
    jobs.extend(discover_user_crontab());
    jobs.extend(discover_system_crontabs());
    jobs.extend(discover_systemd_timers());
    jobs
}

/// The wrapped line the user *could* add so jobbeat reports the job:
/// `<schedule> [<user>] jobbeat-agent run -- <command>`.
fn suggested_wrapper_line(job: &DiscoveredJob) -> String {
    let user = job.user.as_deref().map(|u| format!("{u} ")).unwrap_or_default();
    format!("{} {}jobbeat-agent run -- {}", job.schedule, user, job.command)
}

// ---- run wrapper (H6b) --------------------------------------------------------

const TAIL_LINES: usize = 200;
/// Forensic window from H5: [start - 30s, end + 30s].
const FORENSIC_WINDOW_S: u64 = 30;
/// Cap on collected host events per report.
const MAX_EVENTS: usize = 100;

#[derive(Debug, PartialEq)]
struct HostEvent {
    ts: String,
    source: String,
    line: String,
}

#[derive(Debug, PartialEq)]
struct RunOutcome {
    started_at: String,
    finished_at: String,
    duration_s: f64,
    exit_code: i32,
    tail: Vec<String>,
}

/// ISO 8601 UTC, e.g. "2026-12-10T02:03:41Z" (SystemTime is UTC by definition).
pub(crate) fn iso8601(t: SystemTime) -> String {
    let secs = t
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let days = secs.div_euclid(86400);
    let tod = secs.rem_euclid(86400);
    let (y, m, d) = civil_from_days(days);
    format!(
        "{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}Z",
        tod / 3600,
        (tod / 60) % 60,
        tod % 60
    )
}

/// Howard Hinnant's days-from-epoch -> civil date.
fn civil_from_days(days: i64) -> (i64, u32, u32) {
    let z = days + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    let y = if m <= 2 { y + 1 } else { y };
    (y, m, d)
}

/// journalctl's timestamp parser likes "YYYY-MM-DD HH:MM:SS UTC".
fn journalctl_time(t: SystemTime) -> String {
    iso8601(t).replacen('T', " ", 1).replace('Z', " UTC")
}

/// Copy each line through to `out` while keeping the last `cap` lines.
fn tee_lines<R: Read>(reader: R, mut out: impl Write, ring: &Arc<Mutex<VecDeque<String>>>, cap: usize) {
    for line in BufReader::new(reader).lines().map_while(Result::ok) {
        let _ = writeln!(out, "{line}");
        let mut buf = ring.lock().unwrap_or_else(|e| e.into_inner());
        buf.push_back(line);
        while buf.len() > cap {
            buf.pop_front();
        }
    }
}

fn exit_code_of(status: &std::process::ExitStatus) -> i32 {
    use std::os::unix::process::ExitStatusExt;
    // A signal death becomes 128+signum (exit 137 = SIGKILL, the OOM signature).
    status
        .code()
        .unwrap_or_else(|| 128 + status.signal().unwrap_or(0))
}

fn run_command(cmd: &[String], tail_cap: usize) -> std::io::Result<RunOutcome> {
    let started = SystemTime::now();
    let mut child = Command::new(&cmd[0])
        .args(&cmd[1..])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;
    let stdout = child.stdout.take().expect("piped stdout");
    let stderr = child.stderr.take().expect("piped stderr");
    let ring: Arc<Mutex<VecDeque<String>>> = Arc::new(Mutex::new(VecDeque::new()));

    let ring_out = Arc::clone(&ring);
    let err_handle = thread::spawn(move || {
        tee_lines(stderr, std::io::stderr(), &ring_out, tail_cap);
    });
    tee_lines(stdout, std::io::stdout(), &ring, tail_cap);
    err_handle.join().expect("stderr tee thread");

    let status = child.wait()?;
    let finished = SystemTime::now();
    let tail: Vec<String> = ring
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .drain(..)
        .collect();
    Ok(RunOutcome {
        started_at: iso8601(started),
        finished_at: iso8601(finished),
        duration_s: finished.duration_since(started).unwrap_or_default().as_secs_f64(),
        exit_code: exit_code_of(&status),
        tail,
    })
}

/// journalctl short-iso: "2026-12-10T02:03:41+0000 host prog: message".
/// Keep the timestamp, drop the hostname, keep the rest as the event line.
fn parse_journal_line(line: &str, source: &str) -> Option<HostEvent> {
    let mut fields = line.splitn(3, ' ');
    let ts = fields.next()?.trim();
    if !ts.starts_with(|c: char| c.is_ascii_digit()) {
        return None; // header or legend
    }
    let _hostname = fields.next()?;
    let message = fields.next()?.trim().to_string();
    if message.is_empty() {
        return None;
    }
    Some(HostEvent {
        ts: ts.to_string(),
        source: source.to_string(),
        line: message,
    })
}

fn parse_journal_output(text: &str, source: &str, cap: usize) -> Vec<HostEvent> {
    let mut events: Vec<HostEvent> = text
        .lines()
        .filter_map(|l| parse_journal_line(l, source))
        .collect();
    if events.len() > cap {
        events = events.split_off(events.len() - cap);
    }
    events
}

/// Collect journal/dmesg/df evidence for the H5 forensic window
/// [started - 30s, finished + 30s] after a failed run.
fn collect_host_events(started: SystemTime, finished: SystemTime, exe: &str) -> Vec<HostEvent> {
    let since = journalctl_time(started - Duration::from_secs(FORENSIC_WINDOW_S));
    let until = journalctl_time(finished + Duration::from_secs(FORENSIC_WINDOW_S));
    let mut events = Vec::new();

    // Kernel messages (OOM kills, ENOSPC, hardware): the `journal`/`dmesg` view.
    if let Ok(o) = Command::new("journalctl")
        .args(["-k", "--since", &since, "--until", &until, "--no-pager", "-o", "short-iso"])
        .output()
    {
        if o.status.success() {
            events.extend(parse_journal_output(
                &String::from_utf8_lossy(&o.stdout), "journal", MAX_EVENTS));
        }
    }

    // The job's own messages (by executable name, the wrapper's "unit").
    let comm = exe.rsplit('/').next().unwrap_or(exe);
    if let Ok(o) = Command::new("journalctl")
        .args(["--since", &since, "--until", &until, "--no-pager", "-o", "short-iso"])
        .arg(format!("_COMM={comm}"))
        .output()
    {
        if o.status.success() {
            events.extend(parse_journal_output(
                &String::from_utf8_lossy(&o.stdout), "journal", MAX_EVENTS));
        }
    }

    // Disk state at failure time: df's 1K-block numbers feed the disk-full
    // diagnosis server-side.
    if let Ok(o) = Command::new("df").output() {
        if o.status.success() {
            let ts = iso8601(finished);
            for line in String::from_utf8_lossy(&o.stdout).lines() {
                events.push(HostEvent { ts: ts.clone(), source: "df".into(), line: line.into() });
            }
        }
    }
    events
}

// ---- minimal JSON -------------------------------------------------------------

fn json_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out
}

/// Build the RunReportIn JSON (server contract, docs/openapi.json).
fn build_report_json(
    host_id: &str,
    name: &str,
    cmd: &[String],
    schedule: &str,
    outcome: &RunOutcome,
    events: &[HostEvent],
    run_id: &str,
) -> String {
    let mut json = String::from("{\"host_id\":\"");
    json.push_str(&json_escape(host_id));
    json.push_str("\",\"job_name\":\"");
    json.push_str(&json_escape(name));
    json.push_str("\",\"command\":\"");
    json.push_str(&json_escape(&cmd.join(" ")));
    json.push_str("\",\"schedule\":\"");
    json.push_str(&json_escape(schedule));
    json.push_str("\",\"source\":\"cron\",\"started_at\":\"");
    json.push_str(&outcome.started_at);
    json.push_str("\",\"finished_at\":\"");
    json.push_str(&outcome.finished_at);
    json.push_str("\",\"exit_code\":");
    json.push_str(&outcome.exit_code.to_string());
    json.push_str(",\"run_id\":\"");
    json.push_str(&json_escape(run_id));
    json.push_str("\",\"log_tail\":[");
    for (i, line) in outcome.tail.iter().enumerate() {
        if i > 0 {
            json.push(',');
        }
        json.push_str(&format!("\"{}\"", json_escape(line)));
    }
    json.push_str("],\"host_events\":[");
    for (i, ev) in events.iter().enumerate() {
        if i > 0 {
            json.push(',');
        }
        json.push_str(&format!(
            "{{\"ts\":\"{}\",\"source\":\"{}\",\"line\":\"{}\"}}",
            json_escape(&ev.ts),
            json_escape(&ev.source),
            json_escape(&ev.line)
        ));
    }
    json.push_str("]}");
    json
}

pub(crate) fn hostname() -> String {
    Command::new("hostname")
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .filter(|h| !h.is_empty())
        .unwrap_or_else(|| "localhost".into())
}

/// `jobbeat-agent run [--name N] [--schedule S] -- <cmd...>`.
fn run_cli(args: &[String]) -> Result<i32, String> {
    let mut name: Option<String> = None;
    let mut schedule = "unknown".to_string(); // croniter fails on it -> no dead-man tracking
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--name" => {
                name = Some(args.get(i + 1).ok_or("--name needs a value")?.clone());
                i += 2;
            }
            "--schedule" => {
                schedule = args.get(i + 1).ok_or("--schedule needs a value")?.clone();
                i += 2;
            }
            "--" => {
                i += 1;
                break;
            }
            other => return Err(format!("unexpected argument {other:?}")),
        }
    }
    let cmd: Vec<String> = args[i..].to_vec();
    let name = name.ok_or("missing --name")?;
    if cmd.is_empty() {
        return Err("no command after --".into());
    }

    let outcome = match run_command(&cmd, TAIL_LINES) {
        Ok(o) => o,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            // shell convention: command not found -> 127 (missing_binary)
            eprintln!("jobbeat-agent run: command not found: {}", cmd[0]);
            return Ok(127);
        }
        Err(e) => return Err(e.to_string()),
    };

    let events = if outcome.exit_code != 0 {
        collect_host_events_for(&outcome, &cmd[0])
    } else {
        Vec::new()
    };

    let host_id = heartbeat::resolve_host_id(&heartbeat::load_config(None, |k| std::env::var(k).ok()));
    let run_id = format!(
        "run-{}-{}",
        name,
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0)
    );
    let report = build_report_json(&host_id, &name, &cmd, &schedule, &outcome, &events, &run_id);
    // Spool to disk (fast, local); the daemon delivers. A spool write error
    // is logged but never changes the wrapper's exit code or delays the job.
    match spool::enqueue_report(&report, &run_id) {
        Ok(path) => eprintln!("jobbeat-agent: report spooled: {}", path.display()),
        Err(e) => eprintln!("jobbeat-agent: could not spool report for {name}: {e}"),
    }
    Ok(outcome.exit_code)
}

/// Reconstruct the run's [start-30s, end+30s] forensic window from the
/// outcome: we know how long the run took, and events are collected right
/// after it finished.
fn collect_host_events_for(outcome: &RunOutcome, exe: &str) -> Vec<HostEvent> {
    let end = SystemTime::now();
    let run_len = Duration::from_secs_f64(outcome.duration_s.max(0.0));
    collect_host_events(end - run_len, end, exe)
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("run") => match run_cli(&args[1..]) {
            Ok(code) => std::process::exit(code),
            Err(e) => {
                eprintln!("jobbeat-agent run: {e}");
                std::process::exit(2);
            }
        },
        Some("daemon") => {
            let rt = tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
                .expect("tokio runtime");
            rt.block_on(heartbeat::run_daemon());
        }
        Some("doctor") => {
            let rt = tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
                .expect("tokio runtime");
            std::process::exit(rt.block_on(doctor::run()));
        }
        Some("-h" | "--help" | "help") => {
            println!("jobbeat-agent — Jobbeat host agent");
            println!();
            println!("Usage:");
            println!("  jobbeat-agent                 Discover cron jobs & systemd timers");
            println!("  jobbeat-agent doctor          Run connectivity, clock skew, auth & discovery checks");
            println!("  jobbeat-agent daemon          Run heartbeat & spooled-report delivery loop");
            println!("  jobbeat-agent run --name <job> [--schedule <cron>] -- <command...>");
        }
        _ => {
            let jobs = discover();
            if jobs.is_empty() {
                println!("No cron jobs or systemd timers found for this user.");
                println!("Wrap a command with: jobbeat-agent run --name <job> -- <command...>");
            }
            for job in jobs {
                match job.source {
                    JobSource::Cron => {
                        println!(
                            "cron job '{}' ({}): {}",
                            job.schedule,
                            job.user.as_deref().unwrap_or("current user"),
                            job.command
                        );
                        println!(
                            "  suggested wrapper (edit crontabs yourself): {}",
                            suggested_wrapper_line(&job)
                        );
                    }
                    JobSource::Systemd => println!(
                        "systemd timer '{}' [{}]: {}",
                        job.name, job.schedule, job.command
                    ),
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const USER_CRONTAB: &str = "
# nightly backup
MAILTO=ops@example.io
0 2 * * * /usr/local/bin/pg-backup.sh --full
*/15 9-17 * * 1-5  aws s3 sync /var/www s3://assets
@daily /usr/bin/log-rotate.sh
CRON_TZ=Europe/Berlin
";

    #[test]
    fn parses_user_crontab_and_skips_noise() {
        let jobs = parse_user_crontab(USER_CRONTAB);
        assert_eq!(jobs.len(), 3);
        assert_eq!(jobs[0].name, "pg-backup.sh");
        assert_eq!(jobs[0].schedule, "0 2 * * *");
        assert_eq!(jobs[0].command, "/usr/local/bin/pg-backup.sh --full");
        assert_eq!(jobs[0].user, None);
        assert_eq!(jobs[1].schedule, "*/15 9-17 * * 1-5");
        assert_eq!(jobs[2].schedule, "@daily");
        assert_eq!(jobs[2].command, "/usr/bin/log-rotate.sh");
    }

    const ETC_CRONTAB: &str = "
SHELL=/bin/sh
PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin

# m h dom mon dow user command
17 *    * * *   root    cd / && run-parts --report /etc/cron.hourly
25 6    * * *   root    test -e /usr/sbin/anacron || run-parts --report /etc/cron.daily
";

    #[test]
    fn parses_etc_crontab_with_user_field() {
        let jobs = parse_system_crontab(ETC_CRONTAB);
        assert_eq!(jobs.len(), 2);
        assert_eq!(jobs[0].user.as_deref(), Some("root"));
        assert_eq!(jobs[0].schedule, "17 * * * *");
        assert!(jobs[0].command.starts_with("cd / && run-parts"));
        assert_eq!(jobs[0].name, "cd"); // basename of the command's first word
    }

    const CRON_D: &str = "
# /etc/cron.d/pgbackup
PATH=/usr/local/sbin:/usr/local/bin
0 2 * * * postgres /usr/local/bin/pg-backup.sh --full
@reboot daemon-user /usr/bin/warm-cache.sh
";

    #[test]
    fn parses_cron_d_entries_with_user_field() {
        let jobs = parse_system_crontab(CRON_D);
        assert_eq!(jobs.len(), 2);
        assert_eq!(jobs[0].user.as_deref(), Some("postgres"));
        assert_eq!(jobs[0].command, "/usr/local/bin/pg-backup.sh --full");
        assert_eq!(jobs[1].schedule, "@reboot");
        assert_eq!(jobs[1].user.as_deref(), Some("daemon-user"));
    }

    const LIST_TIMERS: &str = "
NEXT                        LEFT         LAST                        PASSED UNIT                    ACTIVATES
n/a                         n/a          Thu 2026-12-10 01:00:00 IST 13h ago apt-daily.timer          apt-daily.service
Fri 2026-12-11 00:00:00 IST 11h          Thu 2026-12-10 06:25:00 IST 8h ago  logrotate.timer          logrotate.service
Sat 2026-12-12 03:20:00 IST 2 days 7h   Wed 2026-12-04 03:20:24 IST 6 days ago man-db.timer            man-db.service
";

    #[test]
    fn parses_list_timers_rows() {
        let rows = parse_list_timers(LIST_TIMERS);
        assert_eq!(rows.len(), 3);
        assert_eq!(rows[0].unit, "apt-daily.timer");
        assert_eq!(rows[0].activates, "apt-daily.service");
        assert_eq!(rows[2].unit, "man-db.timer");
        assert_eq!(rows[2].activates, "man-db.service");
    }

    const TIMER_CAT: &str = "
# /usr/lib/systemd/system/logrotate.timer
[Unit]
Description=Daily rotation of log files

[Timer]
OnCalendar=daily
AccuracySec=1h
Persistent=true
";

    const SERVICE_CAT: &str = "
# /usr/lib/systemd/system/logrotate.service
[Unit]
Description=Rotate log files

[Service]
Type=oneshot
ExecStart=/usr/sbin/logrotate /etc/logrotate.conf
Nice=10
";

    #[test]
    fn parses_oncalendar_and_exec_start() {
        assert_eq!(
            parse_oncalendar(TIMER_CAT).as_deref(),
            Some("daily")
        );
        assert_eq!(
            parse_exec_start(SERVICE_CAT).as_deref(),
            Some("/usr/sbin/logrotate /etc/logrotate.conf")
        );
        assert_eq!(parse_oncalendar("no timers here"), None);
    }

    const TMPFILES_TIMER: &str = "
[Unit]
Description=Cleanup of Temporary Directories

[Timer]
OnBootSec=15min
OnUnitActiveSec=1d
";

    #[test]
    fn timer_schedule_falls_back_to_monotonic_intervals() {
        assert_eq!(parse_timer_schedule(TMPFILES_TIMER).as_deref(), Some("1d"));
        assert_eq!(parse_timer_schedule(TIMER_CAT).as_deref(), Some("daily"));
        assert_eq!(parse_timer_schedule("nothing"), None);
    }

    #[test]
    fn wrapper_line_has_schedule_user_and_original_command() {
        let job = parse_system_crontab(CRON_D).remove(0);
        assert_eq!(
            suggested_wrapper_line(&job),
            "0 2 * * * postgres jobbeat-agent run -- /usr/local/bin/pg-backup.sh --full"
        );
        let user_job = parse_user_crontab(USER_CRONTAB).remove(0);
        assert_eq!(
            suggested_wrapper_line(&user_job),
            "0 2 * * * jobbeat-agent run -- /usr/local/bin/pg-backup.sh --full"
        );
    }

    // ---- H6b: run wrapper -------------------------------------------------

    fn cmd(s: &str) -> Vec<String> {
        vec!["sh".into(), "-c".into(), s.into()]
    }

    #[test]
    fn run_wrapper_captures_exit_and_tail() {
        let out = run_command(&cmd("echo hello; echo oops >&2; exit 0"), 200).unwrap();
        assert_eq!(out.exit_code, 0);
        assert!(out.duration_s >= 0.0);
        assert!(out.tail.contains(&"hello".to_string()));
        assert!(out.tail.contains(&"oops".to_string()));
        assert!(out.started_at.ends_with('Z') && out.finished_at.ends_with('Z'));
        assert!(out.finished_at >= out.started_at);
        assert!(out.duration_s > 0.0);
    }

    #[test]
    fn run_wrapper_propagates_nonzero_exit() {
        let out = run_command(&cmd("exit 2"), 200).unwrap();
        assert_eq!(out.exit_code, 2);
    }

    #[test]
    fn run_wrapper_maps_signal_death_to_128_plus_signum() {
        // sh kills itself with SIGKILL -> the wrapper must report 137
        let out = run_command(&cmd("kill -9 $$"), 200).unwrap();
        assert_eq!(out.exit_code, 137);
        let out = run_command(&cmd("kill -TERM $$"), 200).unwrap();
        assert_eq!(out.exit_code, 128 + 15);
    }

    #[test]
    fn run_wrapper_ring_buffer_keeps_last_200_lines() {
        let out = run_command(
            &cmd("for i in $(seq 1 250); do echo line$i; done"),
            200,
        )
        .unwrap();
        assert_eq!(out.tail.len(), 200);
        assert_eq!(out.tail.first().unwrap(), "line51");
        assert_eq!(out.tail.last().unwrap(), "line250");
    }

    #[test]
    fn run_wrapper_missing_command_is_127() {
        let err = run_command(&cmd("this-command-does-not-exist-xyz"), 200);
        // sh itself exists, so sh reports 127 for the missing child
        assert_eq!(err.unwrap().exit_code, 127);
    }

    #[test]
    fn iso8601_formats_known_instants() {
        assert_eq!(iso8601(UNIX_EPOCH), "1970-01-01T00:00:00Z");
        // 2024-03-01T00:00:00Z = 1709251200 (leap-year February)
        let t = UNIX_EPOCH + std::time::Duration::from_secs(1709251200);
        assert_eq!(iso8601(t), "2024-03-01T00:00:00Z");
    }

    #[test]
    fn parses_journal_short_iso_lines() {
        let text = "\
-- Logs begin at ...
2026-12-10T02:03:41.123456+0000 db-01 kernel: Out of memory: Killed process 4121 (pg_dump)
2026-12-10T02:03:40+0000 db-01 systemd[1]: Started backup.service.
";
        let events = parse_journal_output(text, "journal", 100);
        assert_eq!(events.len(), 2);
        assert_eq!(events[0].ts, "2026-12-10T02:03:41.123456+0000");
        assert!(events[0].line.starts_with("kernel: Out of memory"));
        assert!(events[1].line.contains("systemd[1]"));
    }

    #[test]
    fn journal_output_is_capped_to_last_events() {
        let text: String = (0..150)
            .map(|i| format!("2026-12-10T02:03:00+0000 h kernel: event {i}\n"))
            .collect();
        let events = parse_journal_output(&text, "journal", 100);
        assert_eq!(events.len(), 100);
        assert!(events[0].line.ends_with("event 50"));
        assert!(events[99].line.ends_with("event 149"));
    }

    #[test]
    fn report_json_matches_runreportin_contract() {
        let outcome = RunOutcome {
            started_at: "2026-12-10T02:00:00Z".into(),
            finished_at: "2026-12-10T02:03:41Z".into(),
            duration_s: 221.0,
            exit_code: 137,
            tail: vec!["dumping table orders ...".into(), "Killed".into()],
        };
        let events = vec![HostEvent {
            ts: "2026-12-10T02:03:41+0000".into(),
            source: "journal".into(),
            line: "kernel: Out of memory: Killed process 4121 (pg_dump)".into(),
        }];
        let json = build_report_json(
            "db-01", "backup", &cmd("/usr/local/bin/pg-backup.sh"), "0 2 * * *",
            &outcome, &events, "run-42",
        );
        for required in [
            "\"host_id\":\"db-01\"", "\"job_name\":\"backup\"",
            "\"source\":\"cron\"", "\"started_at\":\"2026-12-10T02:00:00Z\"",
            "\"finished_at\":\"2026-12-10T02:03:41Z\"", "\"exit_code\":137",
            "\"run_id\":\"run-42\"", "\"log_tail\":[\"dumping table orders ...\",\"Killed\"]",
            "\"host_events\":[{\"ts\":\"2026-12-10T02:03:41+0000\",\"source\":\"journal\"",
        ] {
            assert!(json.contains(required), "missing {required} in {json}");
        }
        assert!(json.ends_with("]}"));
    }

    #[test]
    fn json_escapes_quotes_and_newlines() {
        assert_eq!(json_escape("a\"b\\c\nd"), "a\\\"b\\\\c\\nd");
        assert_eq!(json_escape("\u{1}"), "\\u0001");
    }

    #[test]
    fn run_cli_rejects_bad_args() {
        assert!(run_cli(&[]).is_err()); // no --name
        assert!(run_cli(&["--name".into(), "x".into()]).is_err()); // no command
        assert!(run_cli(&["--wat".into()]).is_err()); // unknown flag
        assert!(run_cli(&["--name".into()]).is_err()); // --name without value
    }
}
