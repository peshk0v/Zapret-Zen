Zapret-Zen macOS runtime pack (zapret2-macos)
=============================================

This directory contains the platform-neutral runtime resources used by the UI:
domain/IP lists, Lua helper scripts and diagnostic target lists.

macOS 3.3 does not ship a packet capture engine. There is no nfqws2/winws2
binary and no signed Network Extension in this bundle, so the Zapret capture
component is intentionally disabled on macOS. The strategies available in the
application can still be browsed and edited, and DNS Manager, the Telegram WS
proxy and host diagnostics work without packet capture.
