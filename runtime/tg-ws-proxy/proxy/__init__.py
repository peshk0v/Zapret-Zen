"""Version marker for the bundled Telegram WS proxy runtime.

The Python proxy implementation was removed; the application runs the
``tg-ws-proxy-rs`` binary. This leaf file is kept so the existing version
detection in Python and Rust can read the bundled version string.
"""

__version__ = "1.12.0"
