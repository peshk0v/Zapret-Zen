//! Child processes on Linux.
//!
//! The implementation is shared with every POSIX host and lives in
//! [`crate::unix::process`]; this module only keeps the `linux::process` path
//! stable for existing callers while the Linux backend stays Linux-specific for
//! `nftables`/`iptables`/`systemd`.

pub use crate::unix::process::ProcessManager;
