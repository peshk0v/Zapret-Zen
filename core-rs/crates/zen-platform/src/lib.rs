//! Host-OS boundary of the core.
//!
//! Every platform-specific action (process launching, driver services, firewall,
//! `hosts`, autostart, privilege checks) is expressed as a trait in [`traits`]
//! and implemented twice: [`windows`] and [`unix`]. The rest of the workspace
//! only ever sees `Box<dyn PlatformSystem>`.

pub mod hosts;
pub mod net;
pub mod traits;

#[cfg(target_os = "windows")]
pub mod windows;

#[cfg(target_os = "linux")]
pub mod linux;

pub use traits::{
    Autostart, CaptureConfig, CaptureFirewall, ChildHandle, Firewall, FirewallRule, HostsFile,
    PlatformCapabilities, PlatformError, PlatformSystem, ProcessControl, Result, ServiceControl,
    SpawnSpec,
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
    #[cfg(not(any(target_os = "windows", target_os = "linux")))]
    {
        compile_error!("Zapret Zen supports Windows and Linux only")
    }
}
