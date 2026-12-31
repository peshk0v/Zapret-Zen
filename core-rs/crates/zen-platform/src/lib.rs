//! Host-OS boundary of the core.
//!
//! Every platform-specific action (process launching, driver services, firewall,
//! `hosts`, autostart, privilege checks) is expressed as a trait in [`traits`]
//! and implemented per OS. The rest of the workspace only ever sees
//! `Box<dyn PlatformSystem>`.
//!
//! Layout:
//! * [`unix`] — shared POSIX code: process groups, `kill`/`pgrep`/`pkill`.
//! * [`linux`] — `nftables`/`iptables`/`systemd`, capabilities and the cache.
//! * [`macos`] — `pfctl` anchor firewall, `launchd` service/autostart and the
//!   `~/Library/Caches` root, all behind an engine-feasibility gate: packet
//!   capture stays `Unsupported` because no `zapret2` build targets macOS.
//! * [`net`] — host-independent helpers used by every backend.

pub mod archive;
pub mod desktop;
pub mod http;
pub mod net;
pub mod probe;
pub mod process;
pub mod traits;

#[cfg(unix)]
pub mod unix;

#[cfg(target_os = "windows")]
pub mod windows;

#[cfg(target_os = "linux")]
pub mod linux;

// Compiled on macOS for production and on Unix test builds so the pure
// command-runner logic (DNS, routing, PF, launchd, state journal) is exercised
// by `cargo test` on Linux hosts as well. Production on other OSes never sees
// this module.
#[cfg(any(target_os = "macos", all(test, unix)))]
pub mod macos;

pub use traits::{
    Autostart, CaptureConfig, CaptureFirewall, CaptureLaunchSpec, ChildHandle, Firewall,
    FirewallRule, HostsFile, PlatformCapabilities, PlatformError, PlatformSystem, ProcessControl,
    Result, ServiceControl, SpawnSpec,
};

/// The implementation for the OS this binary was compiled for.
pub fn system() -> Box<dyn PlatformSystem> {
    #[cfg(target_os = "windows")]
    {
        Box::new(windows::WindowsSystem::new())
    }
    #[cfg(target_os = "linux")]
    {
        Box::new(linux::LinuxSystem::new())
    }
    #[cfg(target_os = "macos")]
    {
        Box::new(macos::MacosSystem::new())
    }
    #[cfg(not(any(target_os = "windows", target_os = "linux", target_os = "macos")))]
    {
        compile_error!("Zapret Zen supports Windows, Linux and macOS (skeleton) only")
    }
}

/// [`system`] plus a log of the privileged OS commands the platform runs.
///
/// Only Linux builds netfilter rules, so only Linux writes the file; every
/// other OS returns [`system`] unchanged and ignores the path.
pub fn system_with_command_log(command_log: std::path::PathBuf) -> Box<dyn PlatformSystem> {
    #[cfg(target_os = "linux")]
    {
        Box::new(linux::LinuxSystem::with_command_log(command_log))
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = command_log;
        system()
    }
}
