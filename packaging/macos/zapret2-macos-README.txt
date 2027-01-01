Zapret-Zen macOS runtime pack (zapret2-macos)
=============================================

This directory contains the macOS zapret2 runtime pack:

* `bin/utunws2` — zapret2 nfqws2 with the macOS utun/PF/BPF transport;
* `bin/*.bin` — payload blobs used by the bundled Lua strategies;
* `lists/`, `lua/`, `utils/` — shared zapret2 lists, Lua helpers and targets.

`utunws2` opens a utun control socket, receives packets that PF routes into
`utun50`, and reinjects raw Ethernet frames through `/dev/bpf*`. Root privileges
are requested only by the one-shot macOS administrator helper when the Zapret
component starts; the engine drops to the desktop user afterwards. A root
watchdog flushes the PF capture anchor and restores the TCP `keepinit` sysctl
when the engine or application exits.
