# macOS Support Technical Audit (Zapret-Zen 3.3)

Branch: `feat/macos-support` (from `main` at `2cec246`).
Scope: architecture audit and planning for macOS ARM64 (Apple Silicon) and
macOS x86_64 (Intel) as part of the Zapret-Zen 3.3 multi-platform release,
without breaking the existing Linux x86_64/ARM64 and Windows x86_64
implementations.

> **Historical note.** This is the pre-implementation audit retained for
> rationale. The implemented capture path is the `utunws2`/PF/BPF engine
> documented in `docs/macos-networking-backend.md`; the old `engine_supported()
> == false` gate described below no longer reflects the branch.

This document is an audit and plan only. No macOS implementation, packaging or
networking changes were made in this step. Items marked **verify in spike**
depend on Apple entitlements, current SDK/runner behaviour or upstream
artifacts and must be proven before they are claimed as supported.

## Summary

- The repository already contains a **partial macOS host-administration
  skeleton** in `core-rs/crates/zen-platform/src/macos/` (`pfctl` anchor rules,
  `launchd` plist helpers, `~/Library/Caches` and root detection), behind an
  explicit engine gate: `engine_supported() == false`.
- The **critical blocker** is that there is no packet-capture engine for macOS.
  Upstream `bol-van/zapret2` ships `nfqws2` (Linux NFQUEUE), `winws2`
  (Windows/WinDivert) and `dvtws2` (FreeBSD divert). None can be used on
  macOS: Linux netfilter/NFQUEUE is not available, macOS has no divert
  sockets, and a kernel extension is not a viable distribution path. Apple's
  Network Extension framework is a different programming model (flow proxy,
  packet tunnel, DNS proxy, content filter) and does not automatically provide
  `nfqws2` packet-level desynchronisation semantics.
- The **Python layer is still Linux/Windows-shaped**: macOS falls through
  "not Windows" branches that assume Linux (XDG autostart, `~/.zapret-zen`,
  `pkexec`/polkit helpers, `zapret2-linux` runtime pack, Linux install method,
  Linux DNS commands, `setsid`, etc.).
- The **macOS CI job** (`core-macos`) is Intel-only, runs only Rust
  fmt/clippy/test and is `continue-on-error: true`; there is no macOS Python
  test run, no macOS build, no package, no signing/notarisation and no macOS
  release asset.
- Recommended architectural direction: keep the existing Rust
  `PlatformSystem` trait boundary and Python GUI, extend it with an explicit
  capability model, fix the macOS host-integration layer (paths, autostart,
  privileges, DNS, install method, updater), and treat the capture engine as a
  **separate feasibility gate** to be decided by a spike (Network Extension
  packet tunnel vs. pf/utun userspace engine vs. scoping 3.3 macOS to
  non-engine features).

## 1. Current architecture overview

### Python application (`src/zapret_zen`)

- Entry point `src/zapret_zen/main.py` → `src/zapret_zen/app.py` (`run()`):
  single-instance lock/IPC (`QLocalServer`), uninstaller, diagnostics
  (`--diagnose-window`), update guard, autostart launch, then `QApplication` and
  `MainWindow`.
- `src/zapret_zen/bootstrap.py` builds the `ApplicationContext` (paths, settings,
  logging, autostart, process manager, mods, merge, diagnostics, updates,
  profiles, files, Telegram proxy) and chooses the data/state layout.
- GUI: PySide6 (`src/zapret_zen/ui/*`), themes, translations, assets.
- Domain/services (`src/zapret_zen/services/*`):
  - `platform_compat.py` — central Python platform constants/helpers
    (`IS_WINDOWS`, `IS_LINUX`, `IS_MACOS`, `IS_POSIX`), paths, engine name,
    runtime pack, hosts path, process helpers, polkit/helper discovery,
    autostart error text, Telegram download URL.
  - `components.py` — engine/component lifecycle, strategy compilation through
    `core_bridge`, Linux capture/qnum bookkeeping, privilege wrapper.
  - `zapret_runtime.py` — merged runtime builder and hosts application.
  - `autostart.py` — Windows Task Scheduler/Run key and Linux XDG desktop entry.
  - `privileged_daemon.py` — client for the Linux root helper over a Unix
    socket (`serve-privileged`).
  - `install_method.py` — installation-method detection and release-asset
    selection (`InstallMethod` enum, `detect_install_context`,
    `select_release_asset`, `expected_asset_name`, `SHA256SUMS` parsing).
  - `updates.py`, `update_guard.py`, `update_backups.py`, `runtime_updates.py`
    — self-update wrapper over `zen-supervisor`/`core_bridge`.
  - `desktop_integration.py` — XDG desktop entry/icon sync for Homebrew
    installs.
  - `settings.py`, `mods.py`, `profiles.py`, `routing_api.py`, `diagnostics.py`,
    `runtime_diagnostics.py`, `discord_rpc.py`, `tg_proxy_manager.py`, etc.
- Runtime helpers: `runtime/dns_manager.py` (Windows PowerShell + Linux
  resolvectl/nmcli/resolv.conf), `runtime/tg-ws-proxy` (pure Python),
  `runtime/tg-ws-proxy-rs` (native binary), `runtime/zapret2-linux/` (`nfqws2`
  + Lua/lists, built on Linux), strategies under `strategies/`.

### Rust workspace (`core-rs`)

- `zen-core` — platform-independent domain logic: settings, command
  compilation, dialect translation (`Windows`/`Linux`/`Macos`), runtime merge,
  routing, mods, install/asset rules (`TargetArch`, `InstallMethod`),
  paths, hosts path, diagnostics, qnum, snapshots.
- `zen-platform` — host abstraction. Traits in `src/traits.rs`:
  `ProcessControl`, `ServiceControl`, `Firewall`, `CaptureFirewall`,
  `HostsFile`, `Autostart`, `PlatformSystem` (`name`, `is_elevated`,
  `capabilities`, `runtime_cache_root`, `prepare_runtime_directory`,
  `vpn_priority_context`). Backends:
  - `windows.rs` — Windows implementation (`winws2`/WinDivert, services,
    firewall, autostart, hosts, VPN detector).
  - `linux/` — nftables/iptables capture firewall, systemd services,
    polkit/privileged-helper client, capabilities, `/var/cache/zapret-zen`,
    install classification/extraction.
  - `macos/` — `pfctl` anchor rules, `launchd` service/autostart helpers,
    `~/Library/Caches`, `id -u` elevation detection, engine gate.
  - `unix/` — shared POSIX process manager (`kill`/`pgrep`/`pkill`).
  - `net.rs`, `probe.rs`, `desktop.rs`, `process.rs`, `http.rs`, `archive.rs`.
- `zen-supervisor` — `Supervisor`, action registry (`actions.rs`), component
  lifecycle, runtime build, update pipeline (`app_update.rs`), mods install,
  diagnostics. Linux privileged/install/root paths are `cfg(target_os =
  "linux")`; Windows update code is gated separately.
- `zen-api` — action/API types shared across crates.
- `zen-cli` — `zapret-zen-core` sidecar binary (`--self-test`, JSON line
  protocol on stdin/stdout).
- `zen-py` — PyO3 extension module `zapret_zen_core` (`abi3-py311`) used by the
  Python layer.
- `zen-privileged` — `zapret-zen-privileged` root helper; only the `linux`
  module is compiled, other OSes print "Linux helper" and exit 2.

### Build/packaging/CI

- Linux: `scripts/build_linux_bundle.sh` (Nuitka standalone + maturin +
  `nfqws2` + `tg-ws-proxy-rs` + Rust sidecar/helper), `scripts/package_linux.py`
  (tar.gz/.deb/.rpm/AppImage, ELF/arch/glibc checks), `scripts/install_linux.sh`,
  `packaging/linux/`, `packaging/aur/`.
- Windows: PowerShell scripts (`build_nuitka.ps1`, `build_rust_core.ps1`,
  `build_inno_installer.ps1`), `scripts/prepare_nuitka_release.py`, Inno Setup.
- Shared dev/build: `scripts/build_nfqws2.sh`, `scripts/build_linux_bundle.sh`,
  `dev_run.sh`, `dev_run.bat`.
- GitHub Actions: `ci.yml` (licenses, `core-linux`, `core-linux-arm64`,
  `core-macos` non-blocking Intel-only, `core-windows`, `build-windows-x64`,
  `build-linux-x64`, `build-linux-arm64`), reusable `core-linux.yml` and
  `linux-build.yml`, `release.yml` (Windows/Linux builds, package, release,
  attestations, labels, mirror, AUR), `mirror.yml`, `deploy-website.yml`.

### Existing Linux ARM64 implementation (reference pattern)

`docs/linux-arm64-audit.md` records the established pattern: a shared codebase,
native per-architecture runners, arch-tagged artifacts, explicit arch
validation in packaging scripts, regression tests, reusable workflows, and
truthful status tracking for unverified runtime checks. macOS should follow the
same pattern for ARM64/x86_64, but it is **not** an architecture-only problem:
the OS backend and capture model differ.

## 2. Existing platform-specific dependencies

### Rust

| Crate/module | Dependency/behaviour | macOS status |
| --- | --- | --- |
| `zen-core` | `idna`, `serde`, `serde_json`, `sha2`, `thiserror`; pure logic; `std::env::consts::ARCH` | Pure Rust; compiles in principle (must be verified by blocking macOS CI) |
| `zen-platform` | `flate2` cross-platform; `tar`+`sha2` only `cfg(target_os="linux")`; `windows-sys` only Windows | macOS module uses `std::process::Command` (`id`, `pfctl`, `launchctl`); no external crates |
| `zen-platform/unix` | `kill`, `pgrep`, `pkill`, `process_group(0)` | macOS has these tools; process-name matching details need verification |
| `zen-platform/process.rs` | `pkexec` for elevated detached helpers on Unix; `setsid` in relaunch shell script | **Broken on macOS**: no `pkexec`, no `setsid` by default |
| `zen-platform/macos` | `pfctl`, `launchctl`, `id`, `HOME/Library/Caches`; engine gate returns `Unsupported` | Skeleton only; no capture engine; no UI wiring in Python |
| `zen-privileged` | `libc` only on Linux; Linux-only implementation | Non-Linux binary is a stub that exits 2 |
| `zen-supervisor` | `cfg(target_os="linux")` around `privileged` module, install detection, `extract_tar_gz`, root checks; Windows update module | Mostly gated; verify full `cargo test --workspace` on macOS (CI currently non-blocking) |
| `zen-py` | `pyo3 0.30` `abi3-py311`; Linux-only install branches fall back to `InstallMethod::Windows` for non-Linux | Builds as Mach-O Python extension; has no macOS install-method fallback |
| `zen-cli` | `serde_json`; sidecar behaviour platform-neutral except platform object | Builds; self-test depends on platform code |

### Python and third-party

- `pyproject.toml`: `PySide6>=6.12.1,<6.13`, `certifi`, `pypresence`;
  dev: `nuitka`, `Pillow`; Python `>=3.11`.
- PySide6 macOS wheels and minimum deployment target must be verified for
  both `arm64` and `x86_64` (**verify in spike**; do not assume a wheel tag or
  minimum macOS version from Linux builds).
- Nuitka standalone/app-bundle support on macOS (clang/Xcode tools), and how
  Nuitka lays out data files and compiled extension modules inside `.app`
  (**verify in spike**).
- `runtime/dns_manager.py`: PowerShell (Windows) + `resolvectl`/`nmcli`/
  `/etc/resolv.conf` (Linux). No macOS backend.
- Runtime binaries:
  - `nfqws2` and `libnetfilter_queue` — Linux only, no macOS build.
  - `winws2.exe`/WinDivert — Windows only.
  - `tg-ws-proxy-rs` — `build_linux_bundle.sh` pins Linux musl assets only;
    macOS asset availability/checksums for `aarch64-apple-darwin` /
    `x86_64-apple-darwin` are **not verified**.
  - `tg-ws-proxy` (Python) — pure Python, portable in principle.
- System commands assumed by the code: `pkexec`, `polkit` rules,
  `nft`/`iptables`, `systemctl`, `dpkg`/`rpm`/`pacman`, `xdg-open`,
  `XDG_*` directories, `/proc/...`, `/var/cache/zapret-zen`, `/opt/...`,
  `/usr/libexec/zapret-zen/...`, AppImage environment variables, `setsid`.
  None of these exist on macOS (except none of the Linux ones; macOS has
  `open`, `launchctl`, `pfctl`, `networksetup`, `scutil`, `osascript`,
  `launchd`, `curl`, `ping`).

### Build, packaging and CI

- `scripts/build_linux_bundle.sh`, `package_linux.py`, `build_nfqws2.sh`,
  `install_linux.sh`, `packaging/linux`, `packaging/aur` — Linux-only by
  construction (ELF checks, deb/rpm/AppImage, polkit).
- Windows scripts — PowerShell/Inno Setup only.
- No macOS app-bundle build script, no `.icns`, no `Info.plist`, no
  entitlements file, no codesign/notarization/staple step, no DMG/PKG builder,
  no macOS Homebrew cask/formula in this branch.
- `ci.yml` `core-macos` runs on `macos-15-intel`, only Rust fmt/clippy/test,
  with `continue-on-error: true`. No macOS ARM64 job, no Python tests, no
  PyO3 build, no Nuitka build, no release job or asset handling.
- `release.yml` asset verification, `SHA256SUMS.txt`, attestations,
  `label_release_assets.py` and mirror jobs cover only Windows and Linux.

## 3. macOS compatibility problems

### 3.1 Packet capture engine (blocker)

- `zen-platform/src/macos/engine.rs` hard-codes `engine_supported() == false`
  and returns `PlatformError::Unsupported` for capture.
- `MacosSystem::capabilities()` advertises `runtime_pack =
  LINUX_RUNTIME_PACK`, `engine = nfqws2`, `capture = "none"`
  (`macos/mod.rs`): this is honest about capture being off, but leaves the
  Python side with no engine-specific capability signalling.
- `zen-core/src/dialect.rs` defines `Dialect::Macos` and maps it to the Linux
  `nfqws2` translation (same `argv`, `executable = nfqws2`, `--qnum`,
  capture plan). There is no macOS engine to consume it; tests assert macOS
  mirrors Linux (`dialect.rs` tests). This must not be presented as usable
  macOS capture.
- Python `components.py`:
  - `_rust_command_plan` passes `"windows" if platform.IS_WINDOWS else
    "linux"` — macOS is routed into the Linux dialect.
  - `_extract_zapret2_command`, `_ensure_engine_qnum`,
    `_remember_linux_capture`, `_linuxify_engine_args` are guarded by
    `platform.IS_LINUX`, so macOS gets neither the Linux capture bookkeeping
    nor a working engine start path.
  - `_engine_launch_command` on non-Windows calls `wrap_privileged()` (pkexec
    + Linux helper) and raises `PermissionError` when neither exists (as on
    macOS).
- `platform_compat.py` sets `ENGINE_EXE = "nfqws2"`,
  `RUNTIME_PACK = "zapret2-linux"` for every non-Windows OS.
- `zen-privileged` has no macOS implementation, and its Linux nftables/NFQUEUE
  logic is not portable.
- `NFQUEUE`, `nftables`, `iptables`, `nfqws2`, WinDivert, FreeBSD `divert`
  have no macOS equivalent that can be dropped in. `pf` is a packet filter
  (block/pass/rdr/route-to) and cannot hand packets to a userspace DPI
  desynchroniser the way NFQUEUE does.

### 3.2 Privilege model

- Linux uses `pkexec` + polkit action/rules + persistent Unix-socket helper
  (`privileged_daemon.py`, `zen-platform/src/linux/privileged.rs`,
  `zen-privileged`). On macOS:
  - `find_privileged_helper()` searches Linux paths and root-owned trees;
    `elevation_prefix()` returns `pkexec` or `None`;
    `wrap_privileged()` returns `None` when no helper/pkexec exists.
  - `privileged_daemon.ensure_started()` returns `False` when not `IS_LINUX`.
  - `write_system_hosts()` falls back to `pkexec`, which does not exist.
  - `user_in_admin_group()` checks `wheel`/`sudo`; macOS admin users are
    normally in the `admin` group, so passwordless helper checks are wrong.
  - `is_trusted_privileged_helper()` requires root-owned ancestors; macOS
    `/Applications/*.app` can contain user-owned or Developer ID-signed files
    and helpers; trust must be based on code signature/Team ID/root ownership
    of the installed helper, not only POSIX ownership.
- `zen-platform/src/macos/privileges.rs` only detects `id -u == 0`; it provides
  no elevation, Authorization Services, SMAppService, LaunchDaemon install or
  privileged IPC.
- `MacosSystem::HostsFile::write_hosts` calls `std::fs::write("/etc/hosts")`
  directly; this fails for a normal user and there is no helper path.
- `zen-platform/src/process.rs` uses `pkexec` for elevated detached processes
  and `setsid` in the relaunch shell script; `setsid` is a util-linux command
  not shipped by macOS.
- `MacosSystem::Autostart` writes/removes `~/Library/LaunchAgents/zapret-zen.plist`
  but never calls `launchctl bootstrap/bootout` or `kickstart` and does not
  handle LaunchDaemons, `SMAppService`, or login-item registration.
- `zen-platform/src/macos/launchd.rs` has `bootstrap`/`bootout`/`stop_service`
  helpers for services, but `set_autostart` bypasses them; label
  `zapret-zen` is not reverse-DNS and the plist lacks common keys
  (`StandardOutPath`, `StandardErrorPath`, `ProcessType`, etc.) depending on
  the intended role.

### 3.3 Firewall (`pfctl`) implementation gaps

- `PfctlFirewall` loads rules into anchor `zapret-zen` via
  `pfctl -a zapret-zen -f <file>`. In PF, an anchor loaded this way is only
  evaluated if the main ruleset contains a matching `anchor "zapret-zen"`
  statement (or `load anchor`), and PF must be enabled (`pfctl -e`). The
  current code does neither. The anchor file is written under
  `~/Library/Caches/Zapret-Zen` (user-writable directory; `pfctl` itself
  requires root). **Verify in spike** with real `pfctl -sr`/`pfctl -a ... -sr`
  and traffic tests.
- macOS `/etc/pf.conf` is managed by the OS and may be refreshed by updates;
  adding a user anchor statement must be done carefully (or via a dedicated
  loaded ruleset) and restored by the privileged service.
- Rule rendering only supports basic `pass`/`block` `in`/`out` `tcp`/`udp`
  `port` rules with labels; no tables/lists, no interface/route-to, no
  logging, no IPv6 specifics, and `delete_rule` flushes the whole anchor.
- `Firewall` is used by the supervisor for the QUIC block
  (`Zapret-Zen Block QUIC`); with the anchor not referenced/enabled, QUIC
  blocking will not take effect even if `pfctl` exits 0.

### 3.4 Paths, profile and packaging layout

- `platform_compat.user_data_root()` returns `~/.zapret-zen` for all
  non-Windows OS; `zen-core/src/paths.rs::user_data_root()` does the same;
  `bootstrap.py` uses the Linux profile branch for macOS.
- `zen-platform/src/macos/cache.rs` returns `~/Library/Caches/Zapret-Zen` for
  `runtime_cache_root()` — inconsistent with the Python/Rust profile root.
  macOS conventions would be `~/Library/Application Support/Zapret-Zen` (state),
  `~/Library/Caches/Zapret-Zen` (cache), `~/Library/Logs/Zapret-Zen` (logs).
- `SYSTEM_CACHE_ROOT = /var/cache/zapret-zen` and `system_cache_layout()` are
  Linux-specific.
- `runtime_env.is_packaged_runtime()` works for a Nuitka executable, but
  `packaged_install_root()` = `Path(sys.executable).resolve().parent`. In a
  `.app` bundle that is `Contents/MacOS`, while data/resources commonly live in
  `Contents/Resources` (or `Contents/Frameworks`); `packaged_resource_root()`
  only checks `sys._MEIPASS` (PyInstaller). Resource hydration (`runtime/`,
  `ui_assets/`, `themes/`, `sample_data/`, `translations/`) must be adapted
  and verified against Nuitka's actual `.app` layout.
- `_is_system_install()` returns `False` when not Linux (`bootstrap.py`), so a
  macOS `.app` would be treated as portable unless a macOS branch is added.
- `runtime_env.homebrew_cellar_info()` handles any Homebrew prefix
  (`/opt/homebrew`, `/usr/local`, Linuxbrew), which is reusable, but
  `bootstrap._is_system_install()` is Linux-gated.
- `app.py` icon selection has Linux and Windows branches only; no `.icns`.
  `desktop_integration.ensure_desktop_integration()` runs for every non-Windows
  platform and would create XDG files on macOS; `_desktop_file_name()` and
  `setDesktopFileName()` are Linux/Wayland concepts.
- `app.py` `QApplication` setup lacks macOS-specific integration (menu bar
  actions/Quit/Preferences, Dock/activation policy, `NSApplication` behavior,
  reopen events); window/tray behavior should be reviewed on macOS
  (**verify in spike**, no GUI framework change).
- `zen-platform/src/desktop.rs` Telegram discovery has no macOS
  `/Applications/Telegram.app` candidate; only PATH names and Linux paths.

### 3.5 Autostart

- `AutostartManager` (`src/zapret_zen/services/autostart.py`) has Windows and
  Linux branches; every non-Windows platform takes the Linux path and writes
  `~/.config/autostart/zapret-zen.desktop`. macOS autostart must be a
  LaunchAgent (`~/Library/LaunchAgents/*.plist`), registered with
  `launchctl bootstrap gui/<uid> ...` (or SMAppService login item), or a
  LaunchDaemon for system-level tasks.
- `platform_compat.autostart_error_hint()` for non-Windows mentions
  `~/.config/autostart`.
- `_linux_command()` uses `APPIMAGE`/`ARGV0` and `zapret-zen` wrapper paths;
  on macOS the command should be the `.app` bundle executable or a stable
  `Contents/MacOS/...` / launcher path (and must handle app translocation).

### 3.6 Install method and self-update

- `install_method.py::detect_install_context()` computes
  `platform_name = "linux" if sys.platform.startswith("linux") else "windows"`.
  macOS is classified as Windows and returns `InstallMethod.WINDOWS`.
- `zen-core/src/install.rs::detect_install_method()` returns `Windows` for any
  `probe.os != "linux"`; `zen-py/src/lib.rs` passes `InstallMethod::Windows`
  for non-Linux.
- `InstallMethod` has no macOS variants (`.dmg`, `.pkg`, Homebrew cask/tarball,
  App Store) and no macOS asset names; `TargetArch` only has `windows()` and
  `linux()` suffixes. `expected_asset_name`/`asset_matches`/`pick_asset` and
  the Python fallback cannot select macOS artifacts.
- `InstallContext.homebrew_managed` only applies when method is
  `LINUX_TAR_GZ`; on macOS `/opt/homebrew/Cellar/...` would not be recognised
  and the updater would try the Windows path.
- `updates.py::supports_silent_staging` is Windows/AppImage-only;
  `update_guard.py::SUPPORTED` is Windows-only; `zen-supervisor` update flow
  (`app_update.rs`) has Linux-specific extraction/privilege branches and
  Windows loops.
- Self-updating a signed `.app` in place invalidates its code signature and
  Gatekeeper assessment; an updater must replace the whole signed bundle with a
  signed/notarised artifact (or defer to Homebrew/App Store). App translocation
  (quarantined app launched from Downloads) also affects the install root.

### 3.7 DNS implementation

- `runtime/dns_manager.py` has Windows (`netsh`/PowerShell/DOH) and Linux
  (`resolvectl`, `nmcli`, `/etc/resolv.conf`) implementations only;
  `snapshot_system_dns`/`apply_*`/`restore_*`/`reset_*` treat everything
  non-Windows as Linux. On macOS `resolvectl`/`nmcli` do not exist and
  `/etc/resolv.conf` is not authoritative (configd/Dynamic Store is).
- macOS needs `networksetup -getdnsservers/-setdnsservers <service>` (or
  `scutil` Dynamic Store, non-persistent), `scutil --dns`,
  `dscacheutil -flushcache` and/or `killall -HUP mDNSResponder`, and admin
  authorization for network service changes. DoH/encrypted DNS may be handled
  by apps (Safari/Chrome) independently of system DNS.
- The UI/README currently documents the DNS manager as Windows-only; any macOS
  DNS support must be explicitly gated and tested rather than silently routed
  through the Linux code.

### 3.8 Processes, diagnostics and probes

- `unix/process.rs` and `platform_compat.py` use `pgrep -x`/`pkill -x`; macOS
  `pgrep`/`pkill` exist, but process-name matching/truncation and command
  semantics should be verified (names here are short enough). `kill` process
  groups should work.
- `process.rs` relaunch script uses `setsid` (absent on macOS). Detached
  helpers use `pkexec` for elevation (absent).
- `zen-platform/src/probe.rs` builds `ping` arguments with `-c` and `-W`;
  on macOS `ping -W waittime` is in milliseconds, while Linux uses seconds —
  timeout semantics likely need a macOS-specific argument translation
  (**verify in spike**). `parse_ping_latency` already accepts `time=` etc.
  output (macOS `ping` prints `time=... ms`).
- `platform_compat.has_cap_net_admin()`/`has_cap_net_raw()` read
  `/proc/self/status`; on macOS this returns 0, so `is_privileged()` is true
  only for root. There is no macOS capability model (Network Extension runs in
  a system extension; pf/helper needs root).
- `zen-platform/src/desktop.rs` and `platform_compat` use `open` on macOS for
  URLs (good), but Telegram app discovery lacks macOS `.app` paths.
- `components.py` line ~3889 has a `sys.platform == "darwin"` branch for
  Telegram Desktop path; that part is already macOS-aware.

### 3.9 Build, packaging and CI

- No macOS build pipeline exists. `scripts/build_linux_bundle.sh` and
  `package_linux.py` are Linux-specific; Windows `.ps1` scripts are
  PowerShell/Windows-specific.
- No code signing, hardened runtime, entitlements, provisioning profiles,
  notarization or stapling anywhere.
- `ci.yml` `core-macos`:
  - `continue-on-error: true` hides failures;
  - Intel only (`macos-15-intel`), no Apple Silicon runner;
  - only `cargo fmt/clippy/test`; no PyO3/maturin build, no Python tests, no
    Nuitka build, no packaging, no runtime smoke test.
- `release.yml` has no macOS jobs, no macOS assets in verification, checksums,
  attestations, labels or release notes. Mirror/AUR/Homebrew flows are
  Linux/CLI-specific.
- `tests/` contains platform-specific tests (Linux arch, Linux autostart,
  Windows strategy migration, packaging parity) that run only in Linux CI;
  there is no macOS test marker/skip policy and no macOS-specific regression
  tests.

## 4. Required architectural changes

The goal is one codebase with isolated platform code and no regressions on
Linux/Windows.

1. **Capability-driven platform contract**
   - Extend `PlatformCapabilities` (or a new `PlatformFeatureSet`) with explicit
     fields instead of inferring from `name()`/`cfg`:
     engine availability and capture kind (e.g. `nfqws2`, `winws2`,
     `network-extension-packet-tunnel`, `none`), privilege/elevation mechanism,
     autostart kind, DNS backend, service backend, firewall kind, and
     install/update kind.
   - The supervisor and Python UI must query capabilities and show an honest
     state (e.g. macOS without a verified capture backend exposes no fake
     "start zapret" success; diagnostics explain why).
   - Keep `cfg(target_os)` inside `zen-platform`/`zen-privileged`/build scripts;
     `zen-core` and `zen-supervisor` should stay platform-neutral.

2. **Dedicated macOS backend modules in `zen-platform/src/macos/`**
   - `paths.rs` — macOS profile/cache/log directories (`~/Library/Application
     Support/Zapret-Zen`, `~/Library/Caches/Zapret-Zen`,
     `~/Library/Logs/Zapret-Zen`) matching Python `platform_compat` and
     `zen-core::paths`.
   - `privileges.rs` / `privileged.rs` — macOS elevation/authorization and
     helper/daemon IPC (see section 5/7), replacing Linux polkit/pkexec paths.
   - `firewall.rs` / `pfctl.rs` — anchored PF rules with proper anchor
     inclusion and PF enablement, verified root execution, QUIC block; avoid
     clobbering user rules.
   - `dns.rs` — `networksetup`/`scutil` snapshot/apply/restore/reset with
     admin helper; no `/etc/resolv.conf` assumptions.
   - `service.rs` / `launchd.rs` — LaunchAgent/LaunchDaemon/SMAppService
     lifecycle, reverse-DNS labels, bootstrapped and stopped jobs, plist
     validation, no reliance on `setsid`.
   - `install.rs` — macOS install-method probes (`.app` in `/Applications`,
     Homebrew Cellar, DMG/PKG marker, App Store receipt optionally) and safe
     archive extraction.
   - `desktop.rs` — macOS Telegram/`.app` discovery, `open` URLs.
   - `process.rs` — detached helper spawn without `pkexec`/`setsid`.

3. **Rust domain/install/update changes**
   - `zen-core::install`: add macOS `InstallMethod` variants (at minimum a
     packaged/Homebrew/tarball model with explicit naming), `TargetArch`
     macOS suffix helpers, asset matching/selection and update policy
     (package-manager managed vs. in-place signed bundle replacement).
   - `zen-core::dialect`: decide the macOS dialect explicitly. Until a macOS
     engine exists, either map macOS to an explicit "unsupported capture"
     dialect or keep translation logic isolated and never advertise `nfqws2`
     on macOS. Do not silently treat macOS as Linux in `components.py`.
   - `zen-core::paths`: macOS profile paths; keep Windows/Linux behaviour
     unchanged.
   - `zen-supervisor`: capability-based startup, no Linux helper references on
     macOS; update flow for macOS (bundle replacement/Homebrew, update guard).
   - `zen-privileged`: either add a macOS helper/daemon binary (separate
     implementation, signed, root/XPC or Unix socket with peer validation) or
     move macOS privileged work to a dedicated signed helper/extension target;
     do not pretend the Linux helper works.

4. **Python layer de-Linux-ification**
   - `platform_compat.py`: derive all constants by platform (engine name/runtime
     pack/None on macOS, hosts path, path roots, helper paths, elevation,
     process helpers, autostart text); introduce a `macOS` branch that never
     falls into Linux/polkit code.
   - `autostart.py`: macOS LaunchAgent/SMAppService branch; keep Linux XDG and
     Windows Task Scheduler untouched.
   - `bootstrap.py`: macOS state layout (`~/Library/Application Support/...`),
     `.app` resource root resolution, system-install detection; legacy
     migration must not touch Linux/Windows layouts.
   - `components.py`: use capability/dialect from the core instead of
     `IS_LINUX`/`IS_WINDOWS` guesses; make engine start fail clearly when no
     capture backend is available.
   - `install_method.py`: macOS detection + asset selection, Homebrew managed
     on macOS, update hints.
   - `updates.py`/`update_guard.py`: macOS update path/guard (package manager
     or signed bundle replacement; translocation handling).
   - `desktop_integration.py`/`app.py`: skip XDG integration on macOS; add
     `.icns`/macOS app integration and menu/Dock behavior as needed.
   - `runtime/dns_manager.py`: macOS backend (`networksetup`/`scutil`) or a
     Rust platform implementation invoked via the sidecar/PyO3; explicitly
     gate the UI if unsupported.
   - `privileged_daemon.py`: macOS transport/helper client (or route
     privileged operations through the Rust sidecar/platform API).

5. **Tests and feature gates**
   - Add platform-neutral fake-runner tests for macOS command generation
     (already present for `pfctl`/`launchd`; extend for DNS, paths,
     privileges, install method).
   - Add macOS-only regression tests and skip Linux/Windows-only tests on
     macOS (same pattern as `tests/test_linux_arm64_regression.py` using
     `UNVERIFIED` markers for unavailable runtime checks).
   - Ensure `cargo test --workspace` and Python tests run on both macOS
     architectures in CI before any feature work is merged.

6. **No new GUI framework / no Tauri** — PySide6 remains the GUI; any new
   macOS system extension/helper is a native system integration component, not
   a replacement UI stack.

## 5. Proposed macOS networking implementation

There is no drop-in port of Linux netfilter/NFQUEUE. Evaluate these options in
a time-boxed spike before committing to the 3.3 engine scope.

### Option A — `NETransparentProxyProvider` (Network Extension, macOS 11+)

- Flow-level proxy provider (`NEAppProxyProvider` subclass); app flows matching
  `NETransparentProxyNetworkSettings.includedNetworkRules` are handed to the
  provider (`handleNewFlow` / `handleNewUDPFlow`). Returning `NO` lets a flow
  proceed directly.
- Runs inside a signed Network Extension system extension (Developer ID) or
  app extension (Mac App Store), not in the main Python/Rust process; requires
  the Network Extension entitlement and user approval of the VPN/proxy
  configuration; system extension must be activated via SystemExtensions and
  app should be in `/Applications`.
- Limitation: it operates on flows/streams, not raw IP packets. `nfqws2`
  packet-level tricks (fake packets, TTL changes, TCP/IP-level fragmentation,
  raw payload injection, per-packet desync) cannot be reproduced directly.
  It can implement hostlist-based proxy routing, connection relay, DNS/proxy
  settings are ignored by this provider per Apple docs. Suited to a
  proxy/tunnel-style feature, not a faithful port of existing strategies.

### Option B — `NEPacketTunnelProvider` (Network Extension packet tunnel)

- Provides an IP tunnel interface (utun) and gives the provider IP packets
  (`NEPacketTunnelFlow`); can in principle read/modify/write packets and
  perform packet-level manipulations, with a system extension for Developer ID
  or app extension for App Store.
- Requires implementing a user-space TCP/IP stack (or integrating one) and
  reimplementing strategy/desync logic as a library rather than reusing the
  `nfqws2` binary; substantial complexity, memory/performance constraints in
  the extension sandbox, and App Review/entitlement risk.
- This is the only Network Extension shape that could potentially approach
  packet-level semantics, but it is a major engine project and must be proven
  with a real traffic spike (TCP/UDP/QUIC, hostlists, fragment/fake/TTL
  strategies) before promising compatibility.

### Option C — `pf` + `utun`/userspace transparent proxy (root helper)

- `pf` on macOS supports filtering and `rdr`/`route-to`; a root helper can
  create a `utun` interface, add routes, and run a user-space TCP/IP stack or
  transparent proxy. macOS lacks Linux `SO_ORIGINAL_DST`/`IP_TRANSPARENT`
  semantics and BSD `divert` sockets are not available; transparent proxying
  is therefore non-trivial and requires careful packet/route handling.
- Would run as a signed privileged LaunchDaemon (with user admin approval),
  not App Store compatible, and needs its own packet engine. Also cannot reuse
  `nfqws2`; likely more fragile across macOS updates than Network Extension.

### Option D — Non-engine macOS scope (honest fallback for 3.3 if A/B/C do not clear the gate)

- Ship the PySide GUI, profiles/strategy management, routing editor, mods,
  logs/diagnostics, `tg-ws-proxy` / `tg-ws-proxy-rs` (if a macOS build exists
  or Python proxy is used), hosts/DNS helpers (with admin helper), autostart
  and updates.
- Keep the zapret capture engine explicitly **unsupported** on macOS in UI,
  capabilities and README; do not show a start button that cannot work.
- Optionally expose a standard local proxy/SOCKS mode if the product wants a
  manual per-app proxy workflow — this is a separate feature and must not be
  described as transparent system-wide interception.

### Recommendation

1. **Run the spike first**: test Network Extension availability/entitlement
   with a minimal system extension (`NETransparentProxyProvider` and
   `NEPacketTunnelProvider`) and a real `pf`/utun prototype; measure what
   strategy features are actually feasible.
2. **Do not claim engine support in 3.3 until the spike and real-hardware
   traffic tests pass.** If Option B is selected, plan it as a separate
   multi-step engine project (system extension + Rust engine library + XPC +
   signing/entitlements); if not feasible in 3.3, use Option D for macOS and
   document the limitation.
3. Host firewall QUIC blocking can be implemented independently via `pf`
   anchor + privileged helper, but only after fixing anchor inclusion/enable
   and validating on real macOS.

### DNS

- Without Network Extension: manage system DNS via `networksetup`/`scutil`
  (admin helper) with snapshot/restore, plus `dscacheutil -flushcache` and
  `killall -HUP mDNSResponder`; document that apps with their own DoH ignore
  system DNS.
- With Network Extension: `NEDNSProxyProvider` is the sanctioned app-level DNS
  interception path (requires entitlement/system extension); evaluate in the
  same spike.
- `/etc/hosts` remains writable through the macOS privileged helper only.

### Routing / firewall

- PF rules must be loaded into an anchor that is referenced from the active
  ruleset, and PF must be enabled; prefer a dedicated anchor file/plist managed
  by the helper, with a LaunchDaemon to restore after boot/updates. Do not
  blindly overwrite `/etc/pf.conf`; validate the chosen mechanism against
  `pfctl -sr`, `pfctl -a zapret-zen -sr` and real traffic.
- macOS route table (`route`, `networksetup`) is available only to root;
  keep routing state in the helper and clean up on stop/crash.

### Service management / startup / shutdown

- User login autostart: `~/Library/LaunchAgents/<reverse-dns>.plist` with
  `launchctl bootstrap gui/<uid>` (or `SMAppService.agent` on macOS 13+),
  remove via `bootout`; avoid `setsid`; handle sleep/wake and app reopen.
- System/root work (pf, hosts, DNS, engine helper): root `LaunchDaemon` in
  `/Library/LaunchDaemons` installed by signed `.pkg`/installer or
  `SMAppService.daemon` (macOS 13+; verify API/OS minimum) with XPC or
  authenticated Unix socket; never leave a root helper executable in a
  user-writable location (Homebrew Cellar, Downloads, translocated app).
- Clean shutdown: helper stops engine/rules and removes state; app exit must
  not leave PF anchors, routes, `utun` or LaunchDaemons behind; test crash
  recovery/next-launch cleanup.

## 6. Required dependencies and system frameworks

### Rust

- Existing workspace crates remain; add no new unnecessary dependencies.
- For macOS system APIs, choose either a small Swift/ObjC system extension
  target (Xcode/swiftc; not a GUI framework) or Rust bindings
  (`objc2`/`core-foundation`/`security-framework` etc., **verify crate choice
  in spike**). Prefer keeping `zen-core`/`zen-supervisor` free of Apple APIs.
- Targets: `aarch64-apple-darwin`, `x86_64-apple-darwin` (native builds).
- `zen-privileged` remains Linux-only; add a separate macOS helper/daemon
  target rather than adding macOS code paths to the Linux nftables helper.
- Possible `libc`/platform crates only where genuinely needed; current macOS
  skeleton shells out to `id`/`pfctl`/`launchctl`, which can remain for
  command-runner seams or be replaced by direct APIs.

### Python / build

- PySide6 macOS wheels for both architectures and its minimum macOS version
  (**verify**); `certifi`, `pypresence`, `Pillow` (dev), `nuitka` (dev),
  `maturin`.
- Nuitka macOS standalone/app-bundle build; Xcode Command Line Tools/clang on
  runners; `codesign`, `lipo`, `otool`, `plutil`, `xcrun notarytool`,
  `xcrun stapler`, `hdiutil`, `pkgbuild`/`productbuild` (for DMG/PKG).
- Python 3.11+ (or newer) distribution for both architectures.

### macOS system tools/frameworks

- `NetworkExtension` (`NETransparentProxyProvider` macOS 11+, `NEPacketTunnelProvider`,
  `NEDNSProxyProvider`), `SystemExtensions` (`OSSystemExtensionManager`),
  `ServiceManagement` (`SMAppService`, macOS 13+), `Security`/`Authorization`
  Services (`SecCode`, authorization prompts), `Foundation` (XPC).
- CLI tools: `pfctl`, `launchctl`, `networksetup`, `scutil`, `dscacheutil`,
  `mDNSResponder` (HUP), `open`, `osascript` (if used for admin prompt),
  `codesign`, `spctl`.
- `curl` and `ping` are available in base macOS (verify probe argument
  differences, especially `ping -W` units).

### Native runtime binaries

- `zapret2` engine: **none** for macOS today. Requires one of the Option A/B/C
  engine paths or is explicitly unsupported (Option D). `nfqws2` and Linux
  `.so` libraries are not portable.
- `tg-ws-proxy-rs`: check upstream release assets for macOS (`aarch64-apple-darwin`,
  `x86_64-apple-darwin`) and pin extracted-binary SHA-256 values; if absent,
  build from source for macOS or use the Python `tg-ws-proxy` only (its TLS
  and proxy behaviour must be verified).

## 7. Entitlement and permission requirements

Verified facts from Apple documentation (fetched during this audit):

- **Network Extension entitlement** `com.apple.developer.networking.networkextension`:
  - For an app distributed **outside** the Mac App Store (Developer ID): enable
    the Network Extension capability for the Developer ID app in the
    Certificates, Identifiers & Profiles portal, generate/download a
    provisioning profile, enable manual signing with that profile/certificate,
    and add the entitlement key/values to `entitlements.plist`.
  - For an **App Store** app: enable the Network Extension capability in Xcode
    (App Sandbox applies for App Store distribution).
  - Provider values are a list (e.g. `packet-tunnel-provider`,
    `app-proxy-provider`, `dns-proxy`, etc.). For Developer ID **system
    extensions**, Apple Developer Forums reports `*-systemextension` values
    (e.g. `packet-tunnel-provider-systemextension`,
    `app-proxy-provider-systemextension`, `dns-proxy-systemextension`) and
    `com.apple.developer.system-extension.install`; **verify current values,
    provisioning profile contents and portal approval flow in the spike**
    before committing to an extension type.
- **App Store vs Developer ID extension shape**: an NEPacketTunnelProvider /
  network extension provider cannot be the same artifact for both channels:
  App Store uses an app extension (`.appex` in `Contents/PlugIns`), Developer
  ID direct download uses a system extension (`.systemextension` in
  `Contents/Library/SystemExtensions`) and requires system-extension
  activation/approval (verify packaging details in spike).
- **Notarization** (Developer ID, macOS 10.15+ for new software): valid
  Developer ID Application/Installer certificate, **Hardened Runtime**
  enabled, secure timestamp, properly formatted XML entitlements, no
  `com.apple.security.get-task-allow=true`, notarize with `notarytool`
  (not `altool`), staple the ticket. Gatekeeper blocks non-notarized
  downloaded software by default.
- **Network Extension user consent**: users must approve the VPN/proxy
  configuration/system extension in System Settings/Privacy & Security; the
  app should live in `/Applications`; the system extension must be signed by
  the same Team ID and properly packaged.
- **Privileged helper/daemon**: root `LaunchDaemon` must be root-owned in
  `/Library/LaunchDaemons` and installed with admin authorization (pkg installer
  or `SMAppService`); XPC/Unix socket IPC must validate the client
  (`SecRequirement`/audit token), not just file permissions. `SMJobBless` is
  legacy (deprecated in macOS 13 in favour of `SMAppService`); `osascript` with
  administrator privileges is a simple one-shot prompt but gives no persistent
  service and poorer UX.
- **Code signing / hardened runtime**: sign every Mach-O nested in the bundle
  (PyO3 extension `.so`, sidecars, helper, extension, frameworks/dylibs) with
  the same Team ID and Developer ID certificate, `--options runtime`,
  `--timestamp`. If third-party dylibs cannot be signed consistently,
  `com.apple.security.cs.disable-library-validation` may be required — prefer
  signing everything and avoid relaxing it unless proven necessary. Decide
  whether PySide6/Qt requires additional hardened-runtime exceptions (verify
  with `codesign --verify`, `spctl --assess`, actual launch).
- **TCC/privacy prompts**: local network access prompts on newer macOS may
  appear if the app/helper probes LAN interfaces; notifications permission if
  using system notifications; no Accessibility/Full Disk Access should be
  needed. Entitlements/usage strings must be added only when a real API needs
  them.
- **App Sandbox**: required for Mac App Store; for Developer ID the hardened
  runtime is required for notarization, sandbox is optional. If App Store
  distribution is desired, sandboxing limits helper executable spawning,
  arbitrary file access and `/etc/hosts`/`pf` operations — Network Extension
  is the only viable App Store path for network interception; likely the
  project should target Developer ID distribution first (verify product
  decision).

## 8. Packaging and distribution considerations

- **App bundle**: Nuitka standalone macOS app bundle (`*.app`) with
  `Contents/MacOS` (launcher executable), `Contents/Resources` (data) and
  `Contents/Frameworks`/`PlugIns`/`Library/SystemExtensions` as needed.
  `Info.plist` must include `CFBundleIdentifier` (reverse-DNS, e.g.
  `org.zapretzen.app` or chosen bundle id), `CFBundleName`,
  `CFBundleDisplayName`, `CFBundleShortVersionString`, `CFBundleVersion`,
  `CFBundleExecutable`, `CFBundleIconFile` (`.icns`), `LSMinimumSystemVersion`
  verified against PySide6/Qt, `NSHighResolutionCapable`, `NSPrincipalClass`
  and `LSApplicationCategoryType` (e.g. utilities/network). Qt platform plugins
  and PySide6 frameworks must be inside the bundle and signed.
- **Resource layout**: update `runtime_env.packaged_install_root()` and
  `packaged_resource_root()` to resolve `Contents/Resources` correctly for
  macOS, and ensure bundled runtime assets/translations/themes/ui_assets are
  found from the `.app` (verify with Nuitka output). Do not rely on
  `sys._MEIPASS` (PyInstaller-only).
- **Architectures**: build natively per arch (Apple Silicon `arm64` on
  `macos-14`/`macos-15`-class runners; Intel `x86_64` on `macos-13` or
  `macos-15-intel`) or build `universal2` with `lipo` (PySide6 wheels,
  Rust/PyO3 extension, Nuitka/C extensions, Qt frameworks all need consistent
  slices; verify in spike). Native per-arch builds mirror the Linux ARM64
  pattern and reduce risk; decide whether to ship separate or universal
  artifacts.
- **Artifacts**: signed/notarized `.app` inside a `.zip` (portable/Homebrew),
  `.dmg` (drag-to-Applications), optionally `.pkg` for installing a root
  LaunchDaemon/helper and placing the app in `/Applications`. Include
  `SHA256SUMS.txt` entries and release asset labels; update
  `label_release_assets.py`, `tests/test_release_metadata.py`, release notes.
- **No Linux packaging on macOS**: no AppImage, `.deb`, `.rpm`, polkit files,
  `.desktop`, XDG autostart, `/usr/libexec` helper paths on macOS. Conversely,
  keep existing Linux/Windows packaging untouched.
- **Windows/Linux Homebrew note**: README mentions `brew install` for Linux
  and macOS; a macOS cask/formula (tap branch `feat/website-homebrew-tap` is
  separate) must be aligned with signing and update strategy; a cask can
  install the `.app`/`.dmg` and quarantine/Gatekeeper requires notarization.
- **Updates**: self-update on macOS must not corrupt code signature. Prefer
  package-manager-managed (Homebrew/App Store) or strict whole-bundle
  replacement from a signed/notarized release with rollback; handle
  translocation (detect `NSBundle`/`sys.executable` under
  `/private/var/folders/.../AppTranslocation/`), read-only `/Applications`
  installs, and per-user installs. `update_guard` and update staging/rollback
  need macOS tests.
- **Icon/assets**: add `.icns` generation (e.g., extend `sync_app_icon.py` or
  build script from existing PNGs) and app bundle icon; keep existing Linux/
  Windows icon paths.
- **Uninstall**: `.app` drag-to-Trash plus removal of `~/Library` state,
  LaunchAgents/LaunchDaemons, PF anchor/rules, privileged helper; provide
  documented uninstall and clean helper uninstall via `.pkg`/script.

## 9. CI/CD requirements

- **Runners**: add native macOS jobs for both architectures. GitHub-hosted
  labels need verification at implementation time (`macos-14`/`macos-15`
  Apple Silicon arm64 and `macos-13`/`macos-15-intel` Intel; the existing
  `core-macos` uses `macos-15-intel` and notes Intel runner acquisition
  flakiness). Consider larger/paid runners if build time or availability blocks
  releases.
- **Core checks (blocking)**:
  - `cargo fmt --all --check`, `cargo clippy --workspace --all-targets -- -D warnings`,
    `cargo test --workspace` on both macOS architectures.
  - Remove `continue-on-error` from `core-macos` once green and split into
    `core-macos-x64` / `core-macos-arm64` (reusable workflow like
    `core-linux.yml`, parameterised by runner/arch).
  - Build PyO3 module with `maturin` for the host arch; run Python `compileall`
    and the full Python test suite (`QT_QPA_PLATFORM=offscreen` or verify the
    right offscreen/minimal plugin on macOS), with macOS skip markers for
    Linux/Windows-only tests.
  - Rust sidecar `--self-test` and platform self-tests; macOS fake-runner tests
    (pfctl/launchd/etc.) run natively.
- **Build/validation job (`macos-build.yml` reusable)**:
  - Install Python 3.11+, project deps, Rust stable, maturin, Nuitka; build
    sidecar (`zapret-zen-core`), PyO3 extension, macOS helper/daemon (if any)
    and Nuitka `.app`.
  - Verify Mach-O arch with `file`/`lipo -archs` for every bundled binary
    (launcher, sidecar, PyO3 `.so`, helper, extension, Qt frameworks/dylibs).
  - Verify bundle contents/resources/Info.plist/entitlements; ad-hoc sign for
    CI smoke tests (Developer ID only in release secrets), run
    `codesign --verify --deep --strict` (ad-hoc or dev cert), launch headless
    smoke `--diagnose-window` in an isolated HOME/TMPDIR and inspect startup
    trace/diagnose output; verify `--self-test` for sidecar/helper.
  - Package `.dmg`/`.zip` (and `.pkg` if used) and upload arch-tagged
    artifacts (`zapret-zen-macos-arm64`, `zapret-zen-macos-x64`).
- **Release workflow**:
  - Add `build-macos-arm64` and `build-macos-x64` jobs with Developer ID
    signing/notarization secrets (certificate `.p12` + password, keychain,
    provisioning profile(s) for Network Extension if applicable, notarytool
    credentials/API key), sign order from inner binaries to `.app`/`.dmg`/`.pkg`,
    notarize + staple, validate `spctl --assess`/`codesign --verify`, upload
    assets.
  - Add macOS assets to verification lists, `SHA256SUMS.txt`, attestation
    subjects, release notes generation, `label_release_assets.py`,
    `tests/test_release_metadata.py`, mirror (check SourceForge/Codeberg size
    limits), Homebrew tap update if part of release.
  - Do not alter Windows/Linux jobs beyond shared reusable refactors.
- **Lint/tests**: add shell/Python lint for new macOS build scripts
  (`bash -n`, `shellcheck` where applicable, `python -m compileall`); add
  release metadata tests for macOS asset names/labels; add regression tests
  for paths, autostart, install method, asset selection, update policy.
- **Verification gates**: native hardware/VM tests on Apple Silicon and Intel
  (install, Gatekeeper launch, first-run, hosts/DNS/autostart, helper
  install/uninstall, update, and engine traffic tests only if an engine path
  is implemented). Keep explicit `UNVERIFIED` markers in tests until run on
  real hosts, as done for Linux ARM64.

## 10. Potential risks and blockers

1. **No macOS packet engine (critical).** Upstream `zapret2` has no macOS
   build; NFQUEUE/netfilter, WinDivert and BSD divert are unavailable.
   Network Extension is flow/packet-tunnel based and requires a new engine
   implementation; this is the largest scope/technology risk for 3.3.
2. **Apple entitlement and distribution gates.** Network Extension requires a
   paid Apple Developer Program membership, capability/provisioning profile
   setup, system extension/app extension packaging, notarization and user
   approval; App Store requires sandbox and review; Developer ID outside App
   Store still requires the Network Extension capability/profile per Apple
   docs. Approval is not guaranteed and must be validated before promising
   features.
3. **Signing/notarization infrastructure.** No certificates/profiles/secrets
   exist in the repository or CI; adding Apple credentials is a release-process
   change. Hardened runtime/library validation with Nuitka, PySide6/Qt,
   PyO3 modules and Rust binaries/dylibs needs careful signing and testing.
4. **New native component shape.** A Network Extension system extension or a
   root LaunchDaemon is a new signed binary/target (not Tauri, not a new GUI
   framework) and introduces a new build/sign/packaging pipeline; App Store
   and Developer ID require different extension shapes.
5. **Privilege and security redesign.** Replacing polkit/pkexec with macOS
   Authorization/SMAppService/XPC requires secure IPC peer validation,
   root-owned helper installation and uninstall; `/etc/hosts`, DNS and PF
   changes run as root and can break the user's network if not cleanly
   restored (crash/uninstall tests required).
6. **PF anchor effectiveness and OS updates.** Current anchor loading does
   not include an anchor reference in the main ruleset and does not enable PF;
   `/etc/pf.conf` is OS-managed. Needs a spike and persistent but non-invasive
   restore mechanism.
7. **Path/bundle/update mismatches.** `~/.zapret-zen` vs `~/Library/...`,
   `.app` `Contents/Resources`, Nuitka layout, app translocation, Homebrew
   Cellar detection being Linux-gated, signed bundle self-update, and
   macOS classification as Windows in install/update code will break updates
   and first run until fixed.
8. **CI coverage and runner constraints.** macOS job is non-blocking,
   Intel-only, Rust-only; Intel runner availability is flaky per the existing
   workflow comment; macOS Nuitka builds may be slow; Python test suite has
   Linux/Windows assumptions. Until blocking native macOS tests exist, “macOS
   compiles” is not verified.
9. **Third-party binary availability.** `tg-ws-proxy-rs` macOS assets and
   PySide6 6.12 macOS wheel/OS baseline need verification; assuming they exist
   is not acceptable.
10. **Product/UX expectations.** Users may expect the same zapret strategies
    on macOS. If only GUI/DNS/hosts/proxy features ship, the UI, diagnostics
    and README must clearly say the packet engine is unavailable; avoid a
    fake “running” state or claims of seamless parity.

## 11. Recommended implementation order

Detailed steps and exit criteria are in `docs/macos-implementation-roadmap.md`.
Summary order:

1. **Baseline verification**: make native macOS ARM64 + Intel CI blocking for
   Rust/PyO3/Python tests; record/fix existing failures; confirm Linux/Windows
   unaffected.
2. **Platform abstraction cleanup**: explicit capabilities; macOS paths;
   `Dialect::Macos`/engine gate honesty; macOS `InstallMethod`/asset rules;
   cfg boundaries in Rust.
3. **macOS host integration (no engine)**: profile/log/cache paths, LaunchAgent
   autostart, desktop-in-app integration, detached processes without
   `pkexec`/`setsid`, hosts + DNS via signed privileged helper, PF/QUIC anchored
   firewall fix and validation.
4. **Privileged helper/daemon**: choose SMAppService (macOS 13+) vs LaunchDaemon
   + Authorization; implement signed helper/XPC or Unix socket, secure peer
   validation, install/uninstall/cleanup.
5. **Networking feasibility spike (parallel with 3–4)**: Network Extension
   (`NETransparentProxyProvider`/`NEPacketTunnelProvider`) and pf/utun
   evaluation; document exactly which strategy features are supportable; make
   the 3.3 scope decision before engine implementation.
6. **Engine implementation if gate passes** (else Option D scope): system
   extension + Rust engine/XPC + strategy compiler reuse + DNS provider/tests;
   otherwise capability-gated UI + documentation.
7. **Packaging and distribution**: Nuitka `.app`, Info.plist/`.icns`, resource
   layout, Mach-O arch checks, universal2 decision, signing/notarization/staple
   scripts, DMG/PKG/ZIP, Homebrew cask/tap alignment.
8. **Updates and install methods**: macOS install detection/asset naming,
   package-manager-managed paths, signed bundle update/rollback/translocation
   handling, update guard.
9. **CI/CD and release**: reusable macOS workflows, blocking checks, build and
   release jobs with secrets/signing/notarization, checksums/attestations/
   labels/mirror/release notes.
10. **Verification and release**: real Apple Silicon and Intel hardware tests
    (install, launch, autostart, hosts/DNS, QUIC, helper cleanup, updates,
    engine traffic only if verified), Apple notarization validation, docs and
    release notes update, PR readiness.
