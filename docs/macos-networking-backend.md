# macOS Networking Backend (STEP 2)

Branch: `feat/macos-support`. Companion to `docs/macos-audit.md` and
`docs/macos-implementation-roadmap.md`.

This document describes the macOS-specific networking backend implemented in
the Rust core and its integration with the Python/PySide application. It is
honest about what is implemented and what is blocked by Apple entitlements,
signing and hardware verification.

## 1. Scope and status

Implemented on macOS:

- host DNS snapshot/apply/verify/restore/reset through `networksetup` and
  `scutil`, with DNS cache flush (`dscacheutil -flushcache`,
  `killall -HUP mDNSResponder`);
- explicit host route management through `route`, refusing to overwrite the
  system default route or existing specific routes;
- a crash-safe state journal (`~/Library/Application Support/Zapret-Zen/networking-state.json`)
  restored at supervisor startup and during clean shutdown;
- `pf` firewall hardening: managed anchor reference in `/etc/pf.conf`,
  candidate validation with `pfctl -n -f`, backup/rollback, PF enable/disable
  state restoration and rule verification;
- launchd component health monitoring and start/stop control
  (`launchctl print/bootstrap/kickstart/bootout`);
- network service discovery and availability monitoring
  (`networksetup`, `ifconfig`);
- Network Extension suitability assessment and read-only status probing
  (`systemextensionsctl list`, `sw_vers`).

Packet capture and privileged launch:

- **`utunws2` capture engine.** `scripts/build_macos_utunws2.sh` builds a native
  zapret2 `nfqws2` binary with the Flowseal macOS transport: a utun control
  socket, PF `route-to` into `utun50` and raw Ethernet reinjection through
  `/dev/bpf*`. `scripts/zapret2-macos/patches/zapret2-macos.patch` adds the
  Apple entry point (`utun_main`), `--user` support and the BPF sender.
  `PlatformCapabilities` reports `capture="utun"`, `engine="utunws2"` and
  `runtime_pack="zapret2-macos"`.
- **One-shot administrator helper.** Capture setup is a root-only request
  (`capture_start`) handled by the existing
  `--macos-privileged-action` entry point. It resolves the physical gateway and
  MAC, starts `utunws2`, configures `utun50`, enables PF and loads the capture
  anchor. A detached root watchdog flushes the anchor, releases the PF enable
  token and restores `net.inet.tcp.keepinit` when the app or engine exits.
- **Transparent proxy / Network Extension** is still not implemented or signed.
  Packet interception uses the packet-level utun/PF/BPF path above, not a
  Network Extension provider.
- **persistent privileged helper** (signed LaunchDaemon/XPC or `SMAppService`)
  is not implemented. The backend runs commands directly and fails with a clear
  `PermissionDenied` error when the caller lacks administrator/root rights. It
  never elevates itself and never bypasses Apple's authorization model; capture
  uses the one-shot `osascript` helper described above.
- DoH templates are not installed into system DNS on macOS (only resolver IP
  addresses are applied; apps with their own DoH keep using it).

The Rust/Python integration and command-runner tests pass on Linux, and the C
patch applies cleanly to zapret2 v1.0.9. The native Mach-O build, PF/BPF
behaviour and real traffic still require a macOS host/runner and physical Mac
validation; see section 6.

## 2. Architecture

### Rust core (`zen-platform`)

New isolated module tree: `core-rs/crates/zen-platform/src/macos/networking/`

- `mod.rs` — `MacosNetworking` lifecycle coordinator: platform/architecture
  detection (`MacosArch::Arm64`, `MacosArch::X86_64`), honest capability
  matrix, status JSON, DNS/route transactions, pending-state restore and
  cleanup, launchd component control.
- `dns.rs` — `DnsSnapshot`, per-service DNS state, validation, read-back
  verification, transactional apply with rollback, restore, reset, cache flush,
  parsing of `networksetup -getdnsservers`/`scutil --dns`.
- `routing.rs` — `RouteSpec` validation (IPv4/IPv6, CIDR, gateway/interface,
  rejects default route/prefix and unspecified addresses), conflict check,
  add/delete/verify/remove through `route -n`.
- `network.rs` — `NetworkService` discovery, disabled/VPN service filtering,
  `ifconfig`/`networksetup -getinfo` availability probes.
- `extension.rs` — Network Extension type comparison, entitlement constants,
  `systemextensionsctl list` parsing, macOS version checks.
- `state.rs` — versioned atomic journal for applied DNS snapshots and routes.

Extended modules:

- `macos/pfctl.rs` — managed anchor lifecycle described above; `PfStatus`;
  persisted PF backup/rollback state; permission classification.
- `macos/launchd.rs` — `ServiceHealth`, `service_health`, `start_service`,
  `restart_service`, `stop_service_checked`, injected runner constructors and
  corrected `launchctl bootout` invocation with fallbacks.
- `macos/commands.rs` — `PlatformError::PermissionDenied` classification and
  atomic system/state file writes.
- `macos/privileges.rs` — admin-group detection (diagnostics only; membership
  in `admin` never implies root or Network Extension access).
- `macos/mod.rs` — `MacosSystem` wires the networking coordinator and exposes
  it through the platform trait; `HostsFile::write_hosts` reports permission
  failures clearly instead of a raw IO error.

Platform-neutral contract (`zen-platform/src/traits.rs`):

- `PlatformSystem` gained default methods `network_status`, `dns_snapshot`,
  `dns_apply`, `dns_restore`, `dns_reset`, `dns_flush_cache`,
  `restore_pending_network_state`, `cleanup_network_state`,
  `network_component_health`, `start_network_component`,
  `stop_network_component`. Defaults return `Unsupported`/`Ok(false)`, so the
  Linux and Windows backends are unchanged.
- `PlatformError::PermissionDenied { operation, detail }` was added for clear
  authorization failures.

The module is compiled on macOS for production and on Unix `cfg(test)` builds
so the pure command-runner logic is tested on Linux CI without pretending the
macOS host actions actually ran.

### Supervisor and Python integration

- `zen-supervisor` registers actions: `network_status`, `dns_snapshot`,
  `dns_apply`, `dns_restore`, `dns_reset`, `dns_flush_cache`,
  `restore_pending_network_state`, `cleanup_network_state`,
  `network_component_health`, `start_network_component`,
  `stop_network_component`.
- `Supervisor::with_platform` attempts `restore_pending_network_state()` at
  startup and stores any error for `network_status.startup_restore_error`
  instead of hiding it.
- `Drop for Supervisor` calls `cleanup_network_state()` (best effort) so a
  clean shutdown restores DNS/routes/PF on macOS; on Linux/Windows the default
  method is a no-op.
- `zen-py` exposes `macos_network_status_json()` and
  `macos_dns_snapshot_json()` / `macos_dns_apply_json()` /
  `macos_dns_restore_json()` / `macos_dns_reset()` / `macos_dns_flush_cache()`.
  On a non-macOS build these functions return a clear error rather than
  touching Linux commands.
- `runtime/dns_manager.py` dispatches `darwin` to the Rust core and never falls
  through to Linux (`resolvectl`/`nmcli`/`resolv.conf`) or Windows (`netsh`/
  PowerShell) code. The CLI `--snapshot/--apply/--restore/--reset` now use the
  same system dispatch and understand the macOS snapshot object.
- The Rust supervisor starts `utunws2` through the macOS privileged helper;
  `zen-supervisor` inserts `--user=<desktop user>` before generating an
  `@config` file, runs `utunws2` readiness checks and stops/cleans the engine
  together with the watchdog-managed PF anchor. The legacy Python component
  path in `components.py` remains guarded; actual macOS start/stop goes through
  the Rust sidecar.
- `src/zapret_zen/services/macos_capture.py` implements PF/utun setup and the
  root watchdog; `platform_compat.py`, `macos_permissions.py`, `diagnostics.py`
  and the bootstrap path layout advertise and check the `zapret2-macos` pack.

## 3. Network Extension evaluation

Apple's Network Extension framework is the only supported macOS mechanism for
traffic interception without a kernel extension. It is **not** a drop-in
replacement for Linux `nfqws2`:

| Provider | macOS | Entitlement value (app extension / Developer ID system extension) | Level | Assessment |
| --- | --- | --- | --- | --- |
| `NEPacketTunnelProvider` | 10.15+ | `packet-tunnel-provider` / `packet-tunnel-provider-systemextension` | IP packets via tunnel interface | Only type that can approach packet-level desync (fake packets, TTL, fragmentation), but requires implementing a userspace TCP/IP stack and a new engine inside the extension. Not implemented; needs real hardware spike. |
| `NETransparentProxyProvider` | 11.0+ | `app-proxy-provider` / `app-proxy-provider-systemextension` | Flows (`handleNewFlow`/`handleNewUDPFlow`) | Good for hostlist-based proxy routing/relay; cannot reproduce packet-level zapret2 strategies. Not a faithful engine port. |
| `NEDNSProxyProvider` | 10.15+ | `dns-proxy` / `dns-proxy-systemextension` | DNS flows | Sanctioned app-level DNS interception alternative to `networksetup`; not used by this host DNS backend. |
| `NEFilterDataProvider` | 10.15+ | `content-filter-provider` / `content-filter-provider-systemextension` | Content filter | Not a transparent proxy or packet engine. |

`extension::recommended_kind(needs_packet_desync, needs_flow_proxy,
needs_dns_interception)` returns `PacketTunnel` for packet-level desync,
`TransparentProxy` for flow proxying, `DnsProxy` for DNS-only interception, and
`None` when multiple requirements are combined (no single provider covers them
silently). `macos_network_status_json()` exposes these assessments plus the
read-only installed/activated state from `systemextensionsctl list`.

Conclusion: Network Extension is not used by Zapret-Zen's capture path. The
implemented engine keeps zapret2 packet-level semantics and uses the open
utun/PF/route-to/BPF transport from Flowseal instead, which avoids an Apple
Network Extension entitlement, a userspace TCP/IP stack and a system extension.
A `NEPacketTunnelProvider` remains a separate future option for a transparent
proxy, not a prerequisite for `utunws2`.

### Required Apple Developer account, entitlements, approval and signing

These requirements apply when a Network Extension provider is added later:

1. **Paid Apple Developer Program membership** is required for the Network
   Extension capability and Developer ID certificates.
2. Enable the **Network Extension capability** for the app bundle id in
   Certificates, Identifiers & Profiles; add
   `com.apple.developer.networking.networkextension` with the provider values
   from the table above (verify current allowed values in the portal).
3. **Developer ID distribution (outside the Mac App Store)**: generate and
   download a provisioning profile for the bundle id, enable manual signing
   with that profile and a Developer ID Application certificate, add the
   `com.apple.developer.system-extension.install` entitlement
   (`com.apple.developer.system-extension.install`), package the provider as a
   `.systemextension` under `Contents/Library/SystemExtensions`, activate it
   through `SystemExtensions` (`OSSystemExtensionManager`) and have the user
   approve the system extension in System Settings → Privacy & Security.
   The app should be located in `/Applications`.
4. **Mac App Store distribution**: the provider is an `.appex` under
   `Contents/PlugIns`, requires App Sandbox and App Review; Network Extension
   is the only viable App Store path for network interception. This is a
   different artifact shape than Developer ID.
5. **Signing/notarization**: Developer ID builds need Hardened Runtime,
   secure timestamp, signing of every nested Mach-O (PyO3 `.so`, sidecars,
   helper, extension, Qt frameworks) with the same Team ID/certificate,
   notarization with `xcrun notarytool` and stapling. Do not add
   `com.apple.security.get-task-allow` to release builds.
6. **User consent**: a VPN/proxy configuration and system extension require
   explicit user approval. Administrator/root rights alone never grant
   Network Extension access or bypass entitlement checks.

These facts match the audit (`docs/macos-audit.md` section 7); the exact
system-extension entitlement values and profile contents must be re-verified
in the Step 4 spike with a real signed bundle before shipping any provider.

## 4. Host-level permissions used by this backend

The implemented host backend uses only documented macOS tools/APIs and never
escalates itself:

- `networksetup -getdnsservers/-setdnsservers <service>`,
  `-listallnetworkservices`, `-listnetworkserviceorder`, `-getinfo`;
- `scutil --dns`;
- `dscacheutil -flushcache`, `killall -HUP mDNSResponder`;
- `route -n get/add/delete`;
- `pfctl -s info`, `-sr`, `-n -f <candidate>`, `-f /etc/pf.conf`,
  `-a zapret-zen -F all`, `-a zapret-zen -f <rules>`, `-a zapret-zen -sr`,
  `-e`, `-d`;
- `launchctl print/bootstrap/kickstart/kill/bootout/load/unload`;
- `systemextensionsctl list`, `sw_vers -productVersion` (read-only),
  `ifconfig <device>`.

Changing DNS servers (`networksetup -setdnsservers`), adding/deleting routes and
changing PF rules/`/etc/pf.conf`/`/etc/pf.anchors` require administrator/root
privileges. The Rust backend returns `PlatformError::PermissionDenied` for
permission rejections (including `networksetup` errors reported with exit 0 and
`** Error:` text) and never reports success when read-back verification fails.
A persistent signed privileged helper/daemon is still a separate blocker
(Step 3 in the roadmap); until it exists, the caller must invoke the core with
appropriate privileges.

Files written by the backend when privileged:

- anchor rules: `/etc/pf.anchors/zapret-zen.rules` (default; test-injectable);
- PF state/backup: `/etc/pf.anchors/zapret-zen.state.json` (root-owned; holds
  the original `/etc/pf.conf` content and whether PF was enabled/disabled);
- networking journal: `~/Library/Application Support/Zapret-Zen/networking-state.json`
  (user-writable, atomic writes).

## 5. Error handling and safety guarantees

- **DNS**: validate server addresses/families; snapshot all enabled non-VPN
  services; apply servers; read back each service and compare; flush cache; on
  any failure roll back already-changed services to their original servers and
  clear/restore the journal. Restore failure keeps the journal for retry.
- **Routing**: refuse default destination/prefix and unspecified addresses;
  refuse to overwrite an existing specific route (avoids VPN/network service
  conflicts); verify route lookup matches gateway/interface; roll back added
  routes on failure; cleanup tolerates already-absent routes but verifies the
  route is gone.
- **PF**: never silently accept a failed/rejected configuration; validate the
  candidate `/etc/pf.conf` with `pfctl -n -f` before writing; backup original
  config in state before modifying; restore original config, reload and disable
  PF only if this module enabled it; verify anchor rule label before success;
  and keep state on rollback failure for retry. Existing anchor reference is
  reused without touching `/etc/pf.conf`.
- **launchd**: start/stop verify actual health via `launchctl print`; missing
  plist, permission errors and services that fail to reach running state are
  errors.
- **State journal**: atomic write; versioned; corrupt/unsupported journal is
  reported, not silently discarded; partial restore keeps failed pieces for
  the next attempt; `Supervisor` restores at startup and on drop.

## 6. Tests executed

All host-command tests use a fake command runner/mocks and do not modify the
Linux test host. They do not prove real macOS system networking or capture
behaviour.

Rust:

- `cargo fmt --all -- --check` — passed.
- `cargo clippy --workspace --all-targets -- -D warnings` — passed.
- `cargo test --workspace` — passed (including the macOS utun/PF/BPF launch
  request, dialect, platform capability, networking, PF, launchd and journal
  tests).
- `cargo check --target aarch64-apple-darwin` and
  `--target x86_64-apple-darwin` for `zen-core`, `zen-api`, `zen-platform`,
  `zen-supervisor` and `zen-core-cli` — passed (compile check only; no macOS
  linker/SDK was used).
- The macOS engine patch passes `git apply --check` against zapret2 `v1.0.9`.

Python:

- Full `unittest` discovery — 820 tests passed, 14 skipped.
- `tests.test_macos_capture` — 12 tests: default-route/MAC parsing, PF rule
  generation, watchdog script, payload validation, engine/watchdog launch,
  `@config` single-argument behavior and failure cleanup.
- `tests.test_macos_packaging`, `tests.test_macos_platform`,
  `tests.test_macos_permissions`, `tests.test_macos_components`,
  `tests.test_macos_integration` — passed in the project virtualenv with
  PySide6 6.12.1.
- `scripts/check_licenses.py`, `scripts/check_service_catalog.py`,
  `compileall` and `bash -n` passed.

CI: `.github/workflows/macos-build.yml` builds `utunws2` before packaging,
checks its Mach-O architecture and dependencies, validates the staged bundle,
and runs the root capture smoke test on native macOS runners. Physical Mac
traffic tests remain the verification gate; the local Linux environment cannot
compile or execute Mach-O/PF/BPF code.

## 7. Known limitations / blockers

1. **macOS capture still requires physical hardware validation.** `utunws2` is
   implemented and built from pinned zapret2 sources. Native macOS CI runners
   now exercise the Mach-O build, `utun50` creation, PF `route-to` anchor setup,
   BPF initialization and watchdog teardown; actual packet reinjection, DPI
   traffic and routing behavior on physical Apple Silicon/Intel Macs remain
   unverified. Capture routing is currently IPv4-only (`inet`); a Network
   Extension transparent proxy is not implemented or signed.
2. **No persistent privileged helper**. DNS/routes/PF and capture setup use
   one-shot `osascript` authorization; unprivileged calls fail clearly. The
   root capture watchdog exits when the app or engine stops.
3. **DoH not applied to system DNS** (resolver addresses only).
4. **PF restore overwrites `/etc/pf.conf` with the saved original**; external
   edits to `/etc/pf.conf` made while Zapret Zen is active would be lost on
   restore. The managed block avoids touching other rules during apply.
5. **Routes** are explicit non-default routes only; replacing an existing
   specific route is intentionally refused.
6. **No physical-hardware verification yet** for Apple Silicon/Intel traffic,
   capture strategies under DPI, PF/QUIC, DNS, LaunchDaemon or helper flows.
   The Flowseal first-TCP-gap workaround from zapret1 has not been ported to
   the zapret2 reassembly model; real macOS traffic testing on physical hardware
   must confirm strategy behavior.
