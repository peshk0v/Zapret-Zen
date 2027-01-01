"""Release-channel identity, exact application branding and coexistence keys.

Channels
--------
* ``stable`` / ``beta`` are the two shipped release channels. They are embedded
  at build time in :mod:`zapret_zen.build_info` (and in macOS ``Info.plist``).
* ``development`` is the explicit designation of unbuilt source/CI builds.
* ``unknown`` marks missing or invalid embedded metadata. It is never treated
  as stable: unknown builds use beta-safe update/identity rules and beta
  branding.

The module is standard-library only so packaging scripts can import it too.
"""

from __future__ import annotations

import re

CHANNEL_STABLE = "stable"
CHANNEL_BETA = "beta"
CHANNEL_DEVELOPMENT = "development"
CHANNEL_UNKNOWN = "unknown"

RELEASE_CHANNELS = (CHANNEL_STABLE, CHANNEL_BETA)

BASE_APP_NAME = "Zapret-Zen"
BETA_BASE_APP_NAME = "Zapret-Zen Beta"
PUBLISHER = "peshk0v"

STABLE_APP_NAME = "Zapret-Zen by peshk0v"
BETA_APP_NAME = "Zapret-Zen Beta by peshk0v"
BETA_BADGE_TEXT = "BETA"

# Stable keeps the identifiers and profile directories shipped before the beta
# channel existed, so existing installations and user data are preserved.
STABLE_BUNDLE_ID = "com.peshkov.zapret-zen"
BETA_BUNDLE_ID = "com.peshkov.zapret-zen.beta"

STABLE_DESKTOP_ID = "zapret-zen"
BETA_DESKTOP_ID = "zapret-zen-beta"

STABLE_PACKAGE_NAME = "zapret-zen"
BETA_PACKAGE_NAME = "zapret-zen-beta"

STABLE_MACOS_APP_BUNDLE = "Zapret-Zen.app"
BETA_MACOS_APP_BUNDLE = "Zapret-Zen Beta.app"

STABLE_WINDOWS_APP_ID = "peshk0v.ZapretZen"
BETA_WINDOWS_APP_ID = "peshk0v.ZapretZen.Beta"

# Inno Setup AppId GUIDs (stable keeps the historical value).
STABLE_WINDOWS_APP_GUID = "F5A2C73E-9B11-4E6B-8C2D-1A7E5D0B3F91"
BETA_WINDOWS_APP_GUID = "9C4B7E2A-6D1F-4B8E-A3C5-2F7D8E1A4B69"

STABLE_WINDOWS_AUTOSTART_NAME = "ZapretZen"
BETA_WINDOWS_AUTOSTART_NAME = "ZapretZenBeta"

_CHANNEL_ALIASES = {
    "stable": CHANNEL_STABLE,
    "release": CHANNEL_STABLE,
    "prod": CHANNEL_STABLE,
    "production": CHANNEL_STABLE,
    "beta": CHANNEL_BETA,
    "prerelease": CHANNEL_BETA,
    "pre-release": CHANNEL_BETA,
    "pre": CHANNEL_BETA,
    "intel-beta": CHANNEL_BETA,
    "preview": CHANNEL_BETA,
    "development": CHANNEL_DEVELOPMENT,
    "dev": CHANNEL_DEVELOPMENT,
    "ci": CHANNEL_DEVELOPMENT,
}

_PRERELEASE_VERSION_RE = re.compile(r"\d+(?:\.\d+)*b\d+", re.IGNORECASE)


def parse_channel(value: object) -> str | None:
    """Return a canonical channel for a recognized value, else ``None``."""
    text = str(value or "").strip().lower()
    if not text:
        return None
    mapped = _CHANNEL_ALIASES.get(text)
    if mapped is not None:
        return mapped
    if "beta" in text or "prerelease" in text or "pre-release" in text:
        return CHANNEL_BETA
    return None


def normalize_channel(value: object) -> str:
    """Normalize any stored value; unrecognized or empty values are unknown."""
    parsed = parse_channel(value)
    return parsed if parsed is not None else CHANNEL_UNKNOWN


def current_channel() -> str:
    """Release channel of the running build from embedded metadata."""
    try:
        from zapret_zen.runtime_env import build_channel

        return normalize_channel(build_channel())
    except Exception:  # noqa: BLE001 - branding must never break startup
        return CHANNEL_UNKNOWN


def _resolve(channel: object | None) -> str:
    return current_channel() if channel is None else normalize_channel(channel)


def is_stable_channel(channel: object | None = None) -> bool:
    return _resolve(channel) == CHANNEL_STABLE


def is_beta_channel(channel: object | None = None) -> bool:
    return _resolve(channel) == CHANNEL_BETA


def is_development_channel(channel: object | None = None) -> bool:
    return _resolve(channel) == CHANNEL_DEVELOPMENT


def is_unknown_channel(channel: object | None = None) -> bool:
    return _resolve(channel) == CHANNEL_UNKNOWN


def is_non_stable_build(channel: object | None = None) -> bool:
    return _resolve(channel) != CHANNEL_STABLE


def application_name(channel: object | None = None) -> str:
    """Exact user-facing application name (stable/beta)."""
    return STABLE_APP_NAME if is_stable_channel(channel) else BETA_APP_NAME


def short_application_name(channel: object | None = None) -> str:
    """Exact name without the publisher suffix."""
    return BASE_APP_NAME if is_stable_channel(channel) else BETA_BASE_APP_NAME


def shows_beta_badge(channel: object | None = None) -> bool:
    """Stable builds show no badge; beta/development/unknown do."""
    return is_non_stable_build(channel)


def update_channel(channel: object | None = None) -> str:
    """Release channel the updater may consume."""
    return CHANNEL_STABLE if is_stable_channel(channel) else CHANNEL_BETA


def update_branch(channel: object | None = None) -> str:
    """GitHub release selector for the embedded channel."""
    return "release" if is_stable_channel(channel) else "prerelease"


def is_prerelease_version(version: object) -> bool:
    text = str(version or "").strip().lower()
    if not text:
        return False
    normalized = text.lstrip("v")
    return bool(
        _PRERELEASE_VERSION_RE.search(normalized)
        or "beta" in normalized
        or "prerelease" in normalized
        or "pre-release" in normalized
    )


def version_matches_channel(version: object, channel: object | None = None) -> bool:
    """Whether a release version belongs to the build's update channel.

    Stable builds only accept stable versions; beta (and non-stable) builds
    only accept prerelease/beta versions so they never silently move to a
    stable release. Development/unknown builds follow the beta-safe rule.
    """
    resolved = _resolve(channel)
    if resolved == CHANNEL_DEVELOPMENT:
        # Development builds keep a safe non-stable update branch (beta) but
        # still allow local/test release metadata of either kind.
        return True
    prerelease = is_prerelease_version(version)
    if resolved == CHANNEL_STABLE:
        return not prerelease
    return prerelease


def _isolated_beta_identity(channel: object | None) -> bool:
    """Beta and unknown builds use isolated identifiers/profile directories.

    Stable and development builds keep the historical stable identifiers so
    existing installations, tests and developer profiles are preserved.
    """
    resolved = _resolve(channel)
    return resolved in {CHANNEL_BETA, CHANNEL_UNKNOWN}


def profile_dir_name(channel: object | None = None) -> str:
    return BETA_BASE_APP_NAME if _isolated_beta_identity(channel) else BASE_APP_NAME


def linux_profile_dir_name(channel: object | None = None) -> str:
    return ".zapret-zen-beta" if _isolated_beta_identity(channel) else ".zapret-zen"


def macos_bundle_id(channel: object | None = None) -> str:
    return BETA_BUNDLE_ID if _isolated_beta_identity(channel) else STABLE_BUNDLE_ID


def macos_launch_agent_label(channel: object | None = None) -> str:
    return macos_bundle_id(channel)


def macos_app_bundle_name(channel: object | None = None) -> str:
    return BETA_MACOS_APP_BUNDLE if _isolated_beta_identity(channel) else STABLE_MACOS_APP_BUNDLE


def linux_desktop_id(channel: object | None = None) -> str:
    return BETA_DESKTOP_ID if _isolated_beta_identity(channel) else STABLE_DESKTOP_ID


def homebrew_formula_name(channel: object | None = None) -> str:
    return BETA_PACKAGE_NAME if _isolated_beta_identity(channel) else STABLE_PACKAGE_NAME


def homebrew_cask_name(channel: object | None = None) -> str:
    return BETA_PACKAGE_NAME if _isolated_beta_identity(channel) else STABLE_PACKAGE_NAME


def linux_package_name(channel: object | None = None) -> str:
    return BETA_PACKAGE_NAME if _isolated_beta_identity(channel) else STABLE_PACKAGE_NAME


def linux_install_dir_name(channel: object | None = None) -> str:
    return BETA_PACKAGE_NAME if _isolated_beta_identity(channel) else STABLE_PACKAGE_NAME


def windows_app_user_model_id(channel: object | None = None) -> str:
    return BETA_WINDOWS_APP_ID if _isolated_beta_identity(channel) else STABLE_WINDOWS_APP_ID


def windows_install_dir_name(channel: object | None = None) -> str:
    return BETA_BASE_APP_NAME if _isolated_beta_identity(channel) else BASE_APP_NAME


def windows_app_guid(channel: object | None = None) -> str:
    return BETA_WINDOWS_APP_GUID if _isolated_beta_identity(channel) else STABLE_WINDOWS_APP_GUID


def windows_uninstall_key(channel: object | None = None) -> str:
    guid = windows_app_guid(channel)
    return rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{{{guid}}}_is1"


def windows_autostart_name(channel: object | None = None) -> str:
    return BETA_WINDOWS_AUTOSTART_NAME if _isolated_beta_identity(channel) else STABLE_WINDOWS_AUTOSTART_NAME


def single_instance_suffix(channel: object | None = None) -> str:
    return "_beta" if _isolated_beta_identity(channel) else ""


def packaged_metadata(channel: object | None = None) -> dict[str, str]:
    """Embedded build metadata mapping for all supported platforms/architectures."""
    return {
        "channel": _resolve(channel),
        "app_name": application_name(channel),
        "short_name": short_application_name(channel),
        "profile_dir": profile_dir_name(channel),
        "bundle_id": macos_bundle_id(channel),
        "desktop_id": linux_desktop_id(channel),
        "package_name": linux_package_name(channel),
        "windows_app_id": windows_app_user_model_id(channel),
    }
