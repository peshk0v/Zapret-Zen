//! Shared POSIX layer for Unix-like hosts (Linux and macOS skeletons).
//!
//! Child process groups and signals (`kill`/`pgrep`/`pkill`) live here because
//! they are byte-for-byte identical on Linux and macOS. The system hosts file
//! and the TCP reachability probe stay in the shared [`crate::hosts`] and
//! [`crate::net`] modules. Everything that is Linux-specific (`nftables`,
//! `iptables`, `systemd`, capabilities, the privileged cache) stays in
//! [`crate::linux`], and the `pfctl` anchor, `launchd` service/autostart and
//! `~/Library/Caches` control live in [`crate::macos`].

pub mod process;

pub use process::ProcessManager;
pub use process::is_root;
