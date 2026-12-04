//! Effective privileges for netfilter/NFQUEUE.
//!
//! The core never elevates itself: the Python bootstrap owns `pkexec`/polkit.
//! Here we only detect whether the current process already has what `nft` and
//! `nfqws2` need, and return a message the UI can show verbatim.

use crate::traits::{PlatformError, Result};

/// `CAP_NET_ADMIN` bit in `CapEff` (capability 12).
pub const CAP_NET_ADMIN: u32 = 12;
/// `CAP_NET_RAW` bit (capability 13); `nfqws2` needs it for raw sends.
pub const CAP_NET_RAW: u32 = 13;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Privileges {
    pub euid: u32,
    pub effective: u64,
}

impl Privileges {
    pub fn is_root(self) -> bool {
        self.euid == 0
    }

    pub fn has_cap_net_admin(self) -> bool {
        self.is_root() || has_capability(self.effective, CAP_NET_ADMIN)
    }

    pub fn has_cap_net_raw(self) -> bool {
        self.is_root() || has_capability(self.effective, CAP_NET_RAW)
    }
}

/// Read `/proc/self/status`; unknown fields fall back to euid 65534 (`nobody`).
pub fn current() -> Privileges {
    let status = std::fs::read_to_string("/proc/self/status").unwrap_or_default();
    parse_status(&status)
}

pub fn parse_status(status: &str) -> Privileges {
    let mut euid = 65_534;
    let mut effective = 0_u64;
    for line in status.lines() {
        if let Some(value) = line.strip_prefix("Uid:") {
            if let Some(first) = value.split_whitespace().next() {
                euid = first.parse().unwrap_or(euid);
            }
        } else if let Some(value) = line.strip_prefix("CapEff:") {
            effective = u64::from_str_radix(value.trim(), 16).unwrap_or(0);
        }
    }
    Privileges { euid, effective }
}

pub fn has_capability(effective: u64, capability: u32) -> bool {
    capability < 64 && (effective & (1_u64 << capability)) != 0
}

/// Called before the first `nft`/`iptables` command and before spawning
/// `nfqws2`. The message names the two supported ways to get the privilege.
pub fn require_net_admin() -> Result<()> {
    let privileges = current();
    if privileges.has_cap_net_admin() {
        return Ok(());
    }
    Err(PlatformError::Other(
        "Linux packet capture needs root or CAP_NET_ADMIN (CAP_NET_RAW for nfqws2). \
         Restart Zapret Zen through the Python bootstrap, which asks for elevation with pkexec/polkit; \
         the core does not try to escalate."
            .to_string(),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_root_and_capability_bits() {
        let status = "Name:\tzapret-zen-core\nUid:\t0\t0\t0\t0\nCapEff:\t0000003fffffffff\n";
        let privileges = parse_status(status);
        assert!(privileges.is_root());
        assert!(privileges.has_cap_net_admin());
        assert!(privileges.has_cap_net_raw());
    }

    #[test]
    fn non_root_without_caps_is_rejected() {
        let status =
            "Name:\tzapret-zen-core\nUid:\t1000\t1000\t1000\t1000\nCapEff:\t0000000000000000\n";
        let privileges = parse_status(status);
        assert!(!privileges.is_root());
        assert!(!privileges.has_cap_net_admin());
        assert!(!privileges.has_cap_net_raw());
    }

    #[test]
    fn capability_mask_uses_the_documented_bit_numbers() {
        let only_net_admin = 1_u64 << CAP_NET_ADMIN;
        assert!(has_capability(only_net_admin, CAP_NET_ADMIN));
        assert!(!has_capability(only_net_admin, CAP_NET_RAW));
        assert!(!has_capability(0, CAP_NET_ADMIN));
    }

    #[test]
    fn missing_proc_entry_degrades_to_nobody() {
        let privileges = parse_status("");
        assert_eq!(privileges.euid, 65_534);
        assert_eq!(privileges.effective, 0);
    }
}
