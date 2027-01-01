//! Wire protocol and action registry.
//!
//! The action names are the same strings the Python UI already sends to
//! `BackendWorkerClient.submit()`, so the sidecar can replace `backend_worker.py`
//! without touching `main_window.py`.

pub mod actions;
pub mod api;
pub mod app_update;
pub mod blocked_lists;
pub mod diagnostics;
pub mod files;
pub mod mod_install;
pub mod mods;
#[cfg(target_os = "linux")]
pub mod privileged;
pub mod protocol;
pub mod supervisor;
pub mod tg_tuning;
pub mod update_backups;
pub mod win_update;

#[cfg(test)]
pub(crate) mod testing;

pub use actions::Registry;
pub use protocol::{ActionError, ActionReply, ActionRequest, action_error_source};
pub use supervisor::Supervisor;

/// Protocol version negotiated with the Python client.
pub const PROTOCOL_VERSION: u32 = 1;
