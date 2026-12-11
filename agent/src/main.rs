//! Jobbeat agent: job discovery — user crontab, /etc/crontab, /etc/cron.d/*,
//! and systemd timers (via `systemctl list-timers`, mapped to their service
//! unit's ExecStart). Read-only: we never edit anyone's crontab; we print the
//! suggested wrapped command line instead. Next: heartbeat + ingest (see
//! docs/briefs/HERMES_BACKEND.md).

use std::fs;
use std::process::Command;

#[derive(Debug, PartialEq, Clone)]
enum JobSource {
    Cron,
    Systemd,
}

#[derive(Debug, PartialEq)]
struct DiscoveredJob {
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

fn discover() -> Vec<DiscoveredJob> {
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

fn main() {
    for job in discover() {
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
}
