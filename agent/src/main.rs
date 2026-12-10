//! Jobbeat agent stub: discovers the current user's crontab entries.
//! Next: heartbeat + run reporting over mTLS (see docs/briefs/HERMES_BACKEND.md).

use std::process::Command;

#[derive(Debug, PartialEq)]
struct CronJob {
    schedule: String,
    command: String,
}

fn parse_crontab(text: &str) -> Vec<CronJob> {
    text.lines()
        .map(str::trim)
        .filter(|l| !l.is_empty() && !l.starts_with('#'))
        .filter_map(|l| {
            let parts: Vec<&str> = l.splitn(6, char::is_whitespace).collect();
            if parts.len() == 6 && !parts[0].contains('=') {
                Some(CronJob { schedule: parts[..5].join(" "), command: parts[5].trim().to_string() })
            } else {
                None // env assignment or malformed line
            }
        })
        .collect()
}

fn main() {
    let out = Command::new("crontab").arg("-l").output();
    match out {
        Ok(o) if o.status.success() => {
            for job in parse_crontab(&String::from_utf8_lossy(&o.stdout)) {
                println!("discovered: [{}] {}", job.schedule, job.command);
            }
        }
        _ => eprintln!("no crontab found for current user"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_basic_entries_and_skips_noise() {
        let t = "# comment\nMAILTO=me@x.io\n\n0 2 * * * /usr/bin/backup.sh --full\n";
        let jobs = parse_crontab(t);
        assert_eq!(jobs.len(), 1);
        assert_eq!(jobs[0].schedule, "0 2 * * *");
        assert_eq!(jobs[0].command, "/usr/bin/backup.sh --full");
    }
}
