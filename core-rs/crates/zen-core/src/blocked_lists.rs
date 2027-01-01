//! Analysis of the external blocked-address and whitelist text lists.
//!
//! Zapret-Zen downloads `text/*.txt` from `runetfreedom/russia-blocked-geoip`
//! (orphan `release` branch). This module owns the analysis: it validates
//! IP/CIDR entries, normalizes them to canonical CIDR notation, removes
//! duplicates and keeps the whitelist from leaking into the blocked set.
//! Downloading lives in the supervisor so this crate stays network-free.

use std::collections::BTreeSet;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

use serde::{Deserialize, Serialize};

use crate::error::{CoreError, Result};

/// Upstream repository generating the lists every six hours.
pub const SOURCE_REPO: &str = "runetfreedom/russia-blocked-geoip";
/// The generated files live on the orphan `release` branch.
pub const SOURCE_BRANCH: &str = "release";
/// Upstream refreshes every 6 hours; downloading more often is pointless.
pub const REFRESH_INTERVAL_SECONDS: i64 = 6 * 60 * 60;

/// Category understood by [`analyze`]: entries end up in `ipset-all.txt`.
pub const CATEGORY_BLOCKED: &str = "blocked";
/// Category understood by [`analyze`]: entries end up in `ipset-exclude.txt`.
pub const CATEGORY_WHITELIST: &str = "whitelist";

/// One text list in the upstream `release` tree.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ListSource {
    pub name: &'static str,
    pub category: &'static str,
    /// Path inside the `release` branch.
    pub path: &'static str,
}

/// The lists Zapret-Zen consumes: the three blocked sets feed `ipset-all.txt`
/// and `ru-whitelist` feeds `ipset-exclude.txt`.
pub const LIST_SOURCES: [ListSource; 4] = [
    ListSource {
        name: "ru-blocked",
        category: CATEGORY_BLOCKED,
        path: "text/ru-blocked.txt",
    },
    ListSource {
        name: "ru-blocked-community",
        category: CATEGORY_BLOCKED,
        path: "text/ru-blocked-community.txt",
    },
    ListSource {
        name: "re-filter",
        category: CATEGORY_BLOCKED,
        path: "text/re-filter.txt",
    },
    ListSource {
        name: "ru-whitelist",
        category: CATEGORY_WHITELIST,
        path: "text/ru-whitelist.txt",
    },
];

/// Download URLs: primary raw GitHub first, jsDelivr mirror second.
pub fn source_urls(source: &ListSource) -> [String; 2] {
    [
        format!(
            "https://raw.githubusercontent.com/{SOURCE_REPO}/{SOURCE_BRANCH}/{}",
            source.path
        ),
        format!(
            "https://cdn.jsdelivr.net/gh/{SOURCE_REPO}@{SOURCE_BRANCH}/{}",
            source.path
        ),
    ]
}

/// One downloaded file handed to [`analyze`].
#[derive(Debug, Clone, Deserialize)]
pub struct SourceInput {
    pub name: String,
    pub category: String,
    pub text: String,
}

/// Per-file counters for diagnostics and the cached state file.
#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct FileAnalysis {
    pub name: String,
    pub category: String,
    /// Non-comment lines inspected.
    pub lines: usize,
    /// Unique valid entries contributed by this file.
    pub entries: usize,
    pub duplicates: usize,
    pub invalid: usize,
}

/// Result of analyzing every source file.
#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct BlockedListsAnalysis {
    /// Canonical blocked CIDRs not covered by the whitelist.
    pub blocked: Vec<String>,
    /// Canonical whitelist CIDRs (`ipset-exclude.txt`).
    pub whitelist: Vec<String>,
    pub files: Vec<FileAnalysis>,
    pub blocked_count: usize,
    pub whitelist_count: usize,
    pub blocked_removed_by_whitelist: usize,
}

/// Canonical IPv4/IPv6 network: host bits cleared, deterministic ordering
/// (IPv4 first, then IPv6; network ascending, then prefix).
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct Net {
    family: u8,
    network: u128,
    prefix: u8,
}

impl Net {
    fn parse(token: &str) -> Option<Self> {
        let token = token.trim();
        if token.is_empty() {
            return None;
        }
        let (address, prefix) = match token.split_once('/') {
            Some((address, prefix)) => (address, Some(prefix.parse::<u8>().ok()?)),
            None => (token, None),
        };
        let address: IpAddr = address.parse().ok()?;
        match address {
            IpAddr::V4(address) => {
                let prefix = prefix.unwrap_or(32);
                if prefix > 32 {
                    return None;
                }
                let mask = if prefix == 0 {
                    0
                } else {
                    u32::MAX << (32 - u32::from(prefix))
                };
                Some(Self {
                    family: 4,
                    network: u128::from(u32::from(address) & mask),
                    prefix,
                })
            }
            IpAddr::V6(address) => {
                let prefix = prefix.unwrap_or(128);
                if prefix > 128 {
                    return None;
                }
                let mask = if prefix == 0 {
                    0
                } else {
                    u128::MAX << (128 - u32::from(prefix))
                };
                Some(Self {
                    family: 6,
                    network: u128::from(address) & mask,
                    prefix,
                })
            }
        }
    }

    fn to_entry(self) -> String {
        match self.family {
            4 => format!("{}/{}", Ipv4Addr::from(self.network as u32), self.prefix),
            _ => format!("{}/{}", Ipv6Addr::from(self.network), self.prefix),
        }
    }
}

enum LineOutcome {
    Empty,
    Comment,
    Invalid,
    Entry(Net),
}

fn parse_line(line: &str) -> LineOutcome {
    let trimmed = line.trim();
    if trimmed.is_empty() {
        return LineOutcome::Empty;
    }
    if trimmed.starts_with('#') || trimmed.starts_with(';') || trimmed.starts_with("//") {
        return LineOutcome::Comment;
    }
    let token = trimmed.split_whitespace().next().unwrap_or("");
    match Net::parse(token) {
        Some(net) => LineOutcome::Entry(net),
        None => LineOutcome::Invalid,
    }
}

/// Parse and merge the downloaded text lists.
///
/// Lines that are not valid IP/CIDR entries are counted as `invalid` and do
/// not abort the analysis; an unknown category is a hard error because it
/// would silently drop a downloaded file.
pub fn analyze(files: &[SourceInput]) -> Result<BlockedListsAnalysis> {
    let mut blocked: BTreeSet<Net> = BTreeSet::new();
    let mut whitelist: BTreeSet<Net> = BTreeSet::new();
    let mut reports = Vec::with_capacity(files.len());

    for file in files {
        let target = match file.category.as_str() {
            CATEGORY_BLOCKED => &mut blocked,
            CATEGORY_WHITELIST => &mut whitelist,
            other => {
                return Err(CoreError::InvalidInput(format!(
                    "unknown list category `{other}` for {}",
                    file.name
                )));
            }
        };
        let text = file.text.trim_start_matches('\u{feff}');
        let mut lines = 0usize;
        let mut entries = 0usize;
        let mut duplicates = 0usize;
        let mut invalid = 0usize;
        for line in text.lines() {
            match parse_line(line) {
                LineOutcome::Empty | LineOutcome::Comment => continue,
                LineOutcome::Invalid => {
                    lines += 1;
                    invalid += 1;
                }
                LineOutcome::Entry(net) => {
                    lines += 1;
                    if target.insert(net) {
                        entries += 1;
                    } else {
                        duplicates += 1;
                    }
                }
            }
        }
        reports.push(FileAnalysis {
            name: file.name.clone(),
            category: file.category.clone(),
            lines,
            entries,
            duplicates,
            invalid,
        });
    }

    let blocked_removed_by_whitelist = blocked.iter().filter(|net| whitelist.contains(net)).count();
    let blocked_entries: Vec<String> = blocked
        .iter()
        .filter(|net| !whitelist.contains(net))
        .map(|net| net.to_entry())
        .collect();
    let whitelist_entries: Vec<String> = whitelist.iter().map(|net| net.to_entry()).collect();

    Ok(BlockedListsAnalysis {
        blocked_count: blocked_entries.len(),
        whitelist_count: whitelist_entries.len(),
        blocked_removed_by_whitelist,
        blocked: blocked_entries,
        whitelist: whitelist_entries,
        files: reports,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn input(name: &str, category: &str, text: &str) -> SourceInput {
        SourceInput {
            name: name.to_string(),
            category: category.to_string(),
            text: text.to_string(),
        }
    }

    #[test]
    fn entries_are_validated_normalized_and_deduplicated() {
        let analysis = analyze(&[input(
            "ru-blocked",
            CATEGORY_BLOCKED,
            "\u{feff}# comment\n1.2.3.4/32\n1.2.3.4\n5.6.7.8/24 # inline\n2001:0db8:0:0::1/32\nnot-an-ip\n\n",
        )])
        .unwrap();
        assert_eq!(
            analysis.blocked,
            vec![
                "1.2.3.4/32".to_string(),
                "5.6.7.0/24".to_string(),
                "2001:db8::/32".to_string(),
            ]
        );
        let report = &analysis.files[0];
        assert_eq!(report.lines, 5);
        assert_eq!(report.entries, 3);
        assert_eq!(report.duplicates, 1);
        assert_eq!(report.invalid, 1);
    }

    #[test]
    fn whitelist_wins_over_blocked_entries() {
        let analysis = analyze(&[
            input("ru-blocked", CATEGORY_BLOCKED, "10.0.0.0/8\n1.2.3.4/32\n"),
            input("ru-whitelist", CATEGORY_WHITELIST, "10.0.0.0/8\n"),
        ])
        .unwrap();
        assert_eq!(analysis.blocked, vec!["1.2.3.4/32".to_string()]);
        assert_eq!(analysis.whitelist, vec!["10.0.0.0/8".to_string()]);
        assert_eq!(analysis.blocked_removed_by_whitelist, 1);
        assert_eq!(analysis.blocked_count, 1);
        assert_eq!(analysis.whitelist_count, 1);
    }

    #[test]
    fn unknown_category_is_rejected() {
        let error = analyze(&[input("x", "something", "1.2.3.4/32")]).unwrap_err();
        assert!(error.to_string().contains("unknown list category"));
    }

    #[test]
    fn source_urls_cover_raw_and_mirror() {
        let urls = source_urls(&LIST_SOURCES[0]);
        assert!(urls[0].contains("raw.githubusercontent.com/runetfreedom/russia-blocked-geoip/release/text/ru-blocked.txt"));
        assert!(urls[1].contains(
            "cdn.jsdelivr.net/gh/runetfreedom/russia-blocked-geoip@release/text/ru-blocked.txt"
        ));
    }
}
