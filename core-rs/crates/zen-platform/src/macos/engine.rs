//! Engine-feasibility gate for macOS.
//!
//! Upstream `bol-van/zapret2` ships `winws2` (Windows/WinDivert) and `nfqws2`
//! (Linux/netfilter) binaries, but no macOS build — there is no packet engine to
//! drive `pfctl` capture rules from. Everything that needs an engine
//! (`apply_capture`, capture privilege checks) stays `Unsupported`, while the
//! parts that are purely host administration (`pfctl` firewall rules, `launchd`
//! service/autostart control, the `~/Library/Caches/Zapret-Zen` directory) are
//! implemented here.

use crate::traits::PlatformError;

/// Whether a packet-capture engine is available on this host. Always `false`
/// for macOS until a `zapret2` build that targets macOS exists.
pub fn engine_supported() -> bool {
    false
}

/// The `Unsupported` error used by every capture path so the gate is enforced
/// in one place.
pub fn capture_unsupported() -> PlatformError {
    PlatformError::Unsupported {
        platform: "macos",
        feature: "pfctl capture engine (no zapret2 macOS build)",
    }
}
