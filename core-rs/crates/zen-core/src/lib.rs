//! Platform-independent domain logic of the Zapret Zen core.
//!
//! Nothing in this crate may touch Windows-only APIs, the registry, WinDivert,
//! `sc.exe`, `taskkill` or `.bat` semantics. Everything that needs the host OS
//! lives behind the traits in `zen-platform`.

pub mod autotune;
pub mod blocked_lists;
pub mod collections;
pub mod command;
pub mod components;
pub mod diagnostics;
pub mod dialect;
pub mod dns;
pub mod engine_args;
pub mod error;
pub mod hosts;
pub mod install;
pub mod jsonio;
pub mod lists;
pub mod merge;
pub mod mirrors;
pub mod mods;
pub mod paths;
pub mod ports;
pub mod qnum;
pub mod routing;
pub mod runtime;
pub mod service_rules;
pub mod settings;
pub mod smart_select;
pub mod strategy;
pub mod tg_proxy;
pub mod time;
pub mod updates;

/// Version of the core contract, exposed to Python (`zapret_zen_core.__version__`).
pub const CORE_VERSION: &str = env!("CARGO_PKG_VERSION");
