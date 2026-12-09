//! UTC wall-clock helpers shared by the supervisor and the mods manager.
//!
//! Python used `datetime.utcnow()` with several formats; these helpers keep the
//! exact strings (`%Y%m%d-%H%M%S`, `%Y.%m.%d`, `isoformat()`), so backups, mod
//! ids and `merge_state.json` stay compatible.

use std::time::{SystemTime, UNIX_EPOCH};

/// Broken-down UTC time.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct UtcNow {
    pub year: i64,
    pub month: u32,
    pub day: u32,
    pub hour: u32,
    pub minute: u32,
    pub second: u32,
    pub micros: u32,
}

impl UtcNow {
    /// `datetime.utcnow().strftime("%Y%m%d-%H%M%S")` (backup directory names).
    pub fn backup_stamp(&self) -> String {
        format!(
            "{:04}{:02}{:02}-{:02}{:02}{:02}",
            self.year, self.month, self.day, self.hour, self.minute, self.second
        )
    }

    /// `datetime.utcnow().strftime("%Y%m%d%H%M%S")` (mod id suffix).
    pub fn compact_stamp(&self) -> String {
        format!(
            "{:04}{:02}{:02}{:02}{:02}{:02}",
            self.year, self.month, self.day, self.hour, self.minute, self.second
        )
    }

    /// `datetime.utcnow().strftime("%Y.%m.%d")` (default mod version).
    pub fn date(&self) -> String {
        format!("{:04}.{:02}.{:02}", self.year, self.month, self.day)
    }

    /// `datetime.utcnow().isoformat()` (no timezone suffix).
    pub fn isoformat(&self) -> String {
        format!(
            "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}.{:06}",
            self.year, self.month, self.day, self.hour, self.minute, self.second, self.micros
        )
    }
}

/// Build a timestamp from epoch seconds (GitHub `published_at`).
pub fn from_epoch_seconds(seconds: i64) -> UtcNow {
    let days = seconds.div_euclid(86_400);
    let rest = seconds.rem_euclid(86_400);
    let (year, month, day) = civil_from_days(days);
    UtcNow {
        year,
        month,
        day,
        hour: (rest / 3600) as u32,
        minute: ((rest % 3600) / 60) as u32,
        second: (rest % 60) as u32,
        micros: 0,
    }
}

/// Current UTC time.
pub fn utc_now() -> UtcNow {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    let seconds = now.as_secs() as i64;
    let micros = now.subsec_micros();
    let days = seconds.div_euclid(86_400);
    let rest = seconds.rem_euclid(86_400);
    let (year, month, day) = civil_from_days(days);
    UtcNow {
        year,
        month,
        day,
        hour: (rest / 3600) as u32,
        minute: ((rest % 3600) / 60) as u32,
        second: (rest % 60) as u32,
        micros,
    }
}

/// Howard Hinnant's `civil_from_days`.
fn civil_from_days(days: i64) -> (i64, u32, u32) {
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let year = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let month = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (if month <= 2 { year + 1 } else { year }, month, day)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn formats_match_python_strftime() {
        let time = UtcNow {
            year: 2026,
            month: 3,
            day: 9,
            hour: 7,
            minute: 5,
            second: 2,
            micros: 42,
        };
        assert_eq!(time.backup_stamp(), "20260309-070502");
        assert_eq!(time.compact_stamp(), "20260309070502");
        assert_eq!(time.date(), "2026.03.09");
        assert_eq!(time.isoformat(), "2026-03-09T07:05:02.000042");
    }

    #[test]
    fn civil_dates_round_trip_known_values() {
        assert_eq!(civil_from_days(0), (1970, 1, 1));
        assert_eq!(civil_from_days(19_723), (2024, 1, 1));
    }
}
