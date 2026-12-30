"""Build-time release metadata embedded into every packaged build.

``scripts/set_build_channel.py`` rewrites this module before a packaged build
(Nuitka/Windows/macOS/Linux/AppImage). Source checkouts intentionally identify
as ``development`` so an unbuilt tree is never mistaken for a stable release.
Missing or invalid metadata is handled as an unknown, non-stable channel by
:func:`zapret_zen.runtime_env.build_channel`.
"""

BUILD_CHANNEL = "development"
BUILD_ARCH = ""
BUILD_COMMIT = ""
