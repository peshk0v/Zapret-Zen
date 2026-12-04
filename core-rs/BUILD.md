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
| `zen-platform` | `crates/zen-platform` | Traits for processes, services, firewall, hosts, autostart + `windows` / `unix` implementations. |
| `zen-supervisor` | `crates/zen-supervisor` | Action registry (the same action names as `backend_worker.py`) and component supervisor. |
| `zen-cli` | `crates/zen-cli` | `zapret-zen-core` sidecar: one JSON request per line on stdin, one reply per line on stdout. |
| `zapret-zen-core-py` | `crates/zen-py` | PyO3 module `zapret_zen_core` imported by the Python UI. |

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
sudo apt-get install -y build-essential git libnetfilter-queue-dev libnfnetlink-dev
sudo scripts/build_nfqws2.sh
```

The script clones `bol-van/zapret2` (`ZAPRET2_REF`, `ZAPRET2_SRC` override the
source), runs `make`, copies `nfqws2` into `runtime/zapret2-linux/bin/`, refreshes
the Lua libraries and prints the version plus the flags the core uses. Run it on
the target architecture: a binary built on another CPU may not execute.

`cargo test` on Linux exercises the fake `nft`/`iptables` runner, the qnum
allocator, the cache `o+x` check and the capture Drop-guard. The root test is
manual and documented in `docs/linux-nfqws2.md`.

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
