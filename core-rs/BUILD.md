# Rust core — build and test

The Python UI stays in `src/zapret_zen`; the native core lives here in `core-rs/`.
Both halves are shipped together, but they are built and tested separately.

## Requirements

- Rust 1.85+ (`rustup default stable`)
- Python 3.11+ (the repository `.venv` is fine)
- Optional: `maturin` for installing the PyO3 module into the venv

## Crates

| Crate | Path | Responsibility |
| --- | --- | --- |
| `zen-core` | `crates/zen-core` | Settings, paths, list/collection merging, strategy parsing, port ranges, hosts block. No OS calls. |
| `zen-platform` | `crates/zen-platform` | Traits for processes, services, firewall, hosts, autostart + `windows`, `linux`, shared `unix` and `macos` (pfctl/launchd behind an engine gate) implementations. |
| `zen-supervisor` | `crates/zen-supervisor` | Action registry (the same action names as `backend_worker.py`) and component supervisor. |
| `zen-cli` | `crates/zen-cli` | `zapret-zen-core` sidecar: one JSON request per line on stdin, one reply per line on stdout. |
| `zapret-zen-core-py` | `crates/zen-py` | PyO3 module `zapret_zen_core` imported by the Python UI. |
| `zen-privileged` | `crates/zen-privileged` | Linux root helper (`zapret-zen-privileged`): nftables, runtime staging, `nfqws2`, `/etc/hosts`, QUIC, Unix socket. |

## Build and test the Rust side

```powershell
cd core-rs
cargo fmt --all --check
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
```

`cargo test --workspace` includes the PyO3 crate, which links against the local
Python interpreter. If no Python is available, run
`cargo test --workspace --exclude zapret-zen-core-py` instead.

## Linux engine pack (`nfqws2`)

Linux needs `nfqws2`, not `winws2.exe`. The pack lives in
`runtime/zapret2-linux/` and is filled by:

```bash
sudo apt-get install -y build-essential git pkg-config \
  libnetfilter-queue-dev libnfnetlink-dev libmnl-dev libcap-dev \
  libluajit-5.1-dev zlib1g-dev
scripts/build_nfqws2.sh
```

The script clones `bol-van/zapret2` (`ZAPRET2_REF`, `ZAPRET2_SRC` override the
source), runs `make` in `nfq2/`, copies `nfqws2` into
`runtime/zapret2-linux/bin/`, refreshes the Lua libraries and prints the version
plus the flags the core uses. LuaJIT (or Lua) headers and `libcap-dev`
(`sys/capability.h`) are required by the upstream Makefile; without them `make`
stops at "could not find lua lib name" or a missing `sys/capability.h`.
Run it on the target architecture: a binary built on another CPU may not execute.

`cargo test` on Linux exercises the fake `nft`/`iptables` runner, the qnum
allocator, the cache `o+x` check and the capture Drop-guard. The root test is
manual and documented in `docs/linux-nfqws2.md`.

## macOS (pfctl + launchd behind an engine gate)

Upstream `zapret2` does not support macOS, so there is **no packet engine**.
Everything that needs one (`apply_capture`, capture privilege checks) returns
`Unsupported`; the engine name in `PlatformCapabilities` is not advertised as
usable and `capture` stays `"none"`. The host-administration pieces are
implemented and tested with a fake command runner (no real `pfctl`/`launchctl`,
no root):

- `macos/pfctl.rs` — `pfctl -a zapret-zen` anchor rules for the `Firewall` trait
  (`rule_exists`, `add_rule`, `delete_rule`), rendered deterministically with a
  `label` per rule.
- `macos/launchd.rs` — LaunchAgent/LaunchDaemon install/delete/stop/state and
  user autostart via `launchctl bootstrap/bootout/kill` with a `load/unload`
  fallback, writing to `~/Library/LaunchAgents` (user) or
  `/Library/LaunchDaemons` (root).
- `macos/cache.rs` — `~/Library/Caches/Zapret-Zen`.
- `macos/privileges.rs` — elevation from `id -u`.
- `macos/engine.rs` — the feasibility gate (`engine_supported()` is always false
  on macOS).

Build checks:

```bash
cd core-rs
cargo fmt --all --check
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace                      # macOS tests run on macOS CI
cargo check --workspace --exclude zapret-zen-core-py --target x86_64-apple-darwin
```

CI runs the same commands on `macos-latest` without root; runtime execution of
`pfctl`/`launchctl` against a real anchor/service is a manual check. Do not add
`#[cfg(target_os = "macos")]` outside `zen-platform`.

## Test fixtures

The runtime golden test reads a complete synthetic install tree, including
`data/installed_mods.json`, `mods/**` and `cache/mods_index.json`. These paths
used to be hidden by unanchored `.gitignore` rules (`data/`, `mods/`, `cache/`),
so the files existed locally but were missing in CI. The rules are now anchored
(`/data/`, `/mods/`, `/cache/`). After regenerating the fixture, verify it is
actually tracked:

```bash
.venv/Scripts/python.exe scripts/generate_runtime_golden.py
git ls-files core-rs/crates/zen-core/tests/fixtures/runtime | wc -l
git check-ignore -v core-rs/crates/zen-core/tests/fixtures/runtime/data/installed_mods.json
```

The last command must print nothing. CI also runs `git ls-files --error-unmatch`
for these files as a guard.

## Generated service-rule data

`crates/zen-core/src/service_rules.rs` embeds `core-rs/data/service_rules.json`
with `include_str!`. The file is generated from the Python catalogue and must be
regenerated after changing `src/zapret_zen/services/service_rules.py`:

```powershell
.venv\Scripts\python.exe scripts\export_service_rules.py
.venv\Scripts\python.exe scripts\check_service_rules.py
```

The runtime golden snapshot under
`crates/zen-core/tests/fixtures/runtime/golden/` is produced by the Python
reference builder:

```powershell
.venv\Scripts\python.exe scripts\generate_runtime_golden.py
```

## Build the sidecar

```powershell
cd core-rs
cargo build --release -p zen-core-cli
.\target\release\zapret-zen-core.exe --self-test
```

The binary answers newline-delimited JSON:

```
{"id":"1","action":"ping"}
{"id":"1","action":"ping","ok":true,"payload":{"pong":true}}
```

## Windows packaging

`scripts/build_nuitka.ps1` builds the Rust core before Nuitka and places
`zapret_zen_core.pyd` and `zapret-zen-core.exe` next to `zapret_zen.exe` in
`main.dist`. The packaged app therefore uses the Rust core for in-process
functions by default; `ZAPRET_ZEN_CORE=python` forces the Python path. Rust is a
build requirement (`cargo`/`rustc`), and the CI/release workflows install it
with `dtolnay/rust-toolchain`.

## Build the Python module

Quickest path on Windows (builds release, copies the `.pyd` into `.venv` and
verifies the import):

```powershell
powershell -File scripts\build_rust_core.ps1
```

Preferred (installs into the active venv):

```powershell
.venv\Scripts\pip install maturin
.venv\Scripts\maturin develop --release --manifest-path core-rs\crates\zen-py\Cargo.toml
```

Without extra tooling:

```powershell
cd core-rs
cargo build -p zapret-zen-core-py --release --features extension-module
copy target\release\zapret_zen_core.dll ..\.venv\Lib\site-packages\zapret_zen_core.pyd
```

Verify:

```powershell
.venv\Scripts\python.exe tests\test_rust_core.py
```

The test file skips itself when the module is not built, so it is safe to run
before the native half exists.

## Rules for new code

1. No `#[cfg(target_os = "...")]` outside `zen-platform`. If you need an OS
   behaviour, add a trait method and implement it in both backends.
2. No WinAPI, registry, `taskkill`, `sc.exe`, `netsh`, `.bat` or PowerShell in
   `zen-core` or `zen-supervisor`.
3. File formats (`data/settings.json`, `components.json`, `installed_mods.json`,
   `file_overrides.json`, `merge_state.json`) must stay byte-compatible with the
   Python implementation until the cutover stage is finished.
4. Action names in `zen-supervisor` are the public contract with
   `services/backend_worker.py`. Renaming one requires changing both sides in the
   same commit.
5. New behaviour needs a test: pure logic in `zen-core`, OS behaviour behind the
   traits with a fake implementation, and a parity test in `tests/` when a Python
   counterpart exists.
6. Dialect tests must not depend on the host OS. `Dialect::Windows` expectations
   use `\`, `Dialect::Linux` and `Dialect::Macos` use `/`, regardless of where
   `cargo test` runs.
7. Path normalization in dialect translation touches only file-path arguments
   (`--lua-init=@…`, `--hostlist=…`, `--ipset*=…`) and keeps the `@` prefix.
   Never run a global `replace('\\', "/")` over an argument: it corrupts Lua
   expressions and regular expressions.
8. Fixture files (`data/`, `mods/`, `cache/` under
   `crates/zen-core/tests/fixtures/`) are repository content, not local state.
   Do not add ignore rules that hide them; check with `git ls-files`.
