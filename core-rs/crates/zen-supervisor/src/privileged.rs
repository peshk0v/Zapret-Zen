//! Linux privileged helper client.
//!
//! The shared Unix-socket client now lives in `zen-platform` so both the
//! supervisor (engine/nftables) and the platform `HostsFile` implementation can
//! use it without a circular dependency.

pub use zen_platform::linux::privileged::*;
