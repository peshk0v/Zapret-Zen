//! Engine-feasibility gate for macOS.
//!
//! Zapret-Zen ships `utunws2`, a zapret2 `nfqws2` build with the Flowseal
//! macOS transport (utun control socket + PF `route-to` + BPF raw Ethernet
//! sender). Capture is therefore supported on macOS; only a missing runtime
//! pack or a refused administrator authorization makes it unavailable at
//! runtime.

use crate::traits::PlatformError;

/// Whether the macOS packet-capture engine is available on this host.
pub fn engine_supported() -> bool {
    true
}

/// Error used when a capture path is invoked without an engine build.
/// Kept public for diagnostics and tests that assert the old gate is gone.
pub fn capture_unsupported() -> PlatformError {
    PlatformError::Unsupported {
        platform: "macos",
        feature: "macOS utunws2 capture engine",
    }
}
