#!/usr/bin/env bash
# Zapret-Zen · DEV RUN (Linux)
#
# Bootstrap a source checkout and run the app with the Rust core:
#   1. find Python 3.11+ and create .venv;
#   2. install the project (pip install -e .);
#   3. build the PyO3 module, the sidecar and the privileged helper;
#   4. run `python -m zapret_zen.main`.
#
# Runtime/component updates are developer-only: use `--update-components` or
# the `U` menu entry. They are not available from the application UI.
#
# Flags:
#   --auto               skip the menu and run the app
#   --reinstall          reinstall Python dependencies
#   --rebuild            recreate .venv from scratch
#   --rebuild-rust       rebuild the Rust module and helpers
#   --update-components  update runtime components and exit
#   --ref REF            zapret2 tag/branch for --update-components (default: master)
#   --check              verify the environment and exit
#   --console            accepted for parity with dev_run.ps1 (the app is always
#                        attached to this terminal on Linux)
#   -h, --help           show this help
#
# Any other argument is passed to the application.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$ROOT/.venv"
VENV_PY="$VENV_DIR/bin/python"
CORE_ROOT="$ROOT/core-rs"
SIDECAR="$CORE_ROOT/target/release/zapret-zen-core"
HELPER="$CORE_ROOT/target/release/zapret-zen-privileged"
WHEEL_DIR="$ROOT/.build/wheels"
MIN_MAJOR=3
MIN_MINOR=11

AUTO=0
REINSTALL=0
REBUILD_VENV=0
REBUILD_RUST=0
UPDATE_COMPONENTS=0
CHECK_ONLY=0
ZAPRET2_REF="${ZAPRET2_REF:-master}"
ZAPRET2_BOOTSTRAP_REF="${ZAPRET2_BOOTSTRAP_REF:-v1.0.9}"
APP_ARGS=()

if [[ -t 1 ]]; then
  C_RESET=$'\033[0m'; C_CYAN=$'\033[36m'; C_GREEN=$'\033[32m'
  C_YELLOW=$'\033[33m'; C_RED=$'\033[31m'; C_DIM=$'\033[2m'
else
  C_RESET=''; C_CYAN=''; C_GREEN=''; C_YELLOW=''; C_RED=''; C_DIM=''
fi

say_step() { printf '%s  » %s%s\n' "$C_CYAN" "$*" "$C_RESET"; }
say_ok()   { printf '%s  ✓ %s%s\n' "$C_GREEN" "$*" "$C_RESET"; }
say_warn() { printf '%s  ! %s%s\n' "$C_YELLOW" "$*" "$C_RESET"; }
say_fail() { printf '%s  ✗ %s%s\n' "$C_RED" "$*" "$C_RESET" >&2; }
say_dim()  { printf '%s    %s%s\n' "$C_DIM" "$*" "$C_RESET"; }

usage() {
  sed -n '2,32p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --auto) AUTO=1 ;;
    --reinstall) REINSTALL=1 ;;
    --rebuild) REBUILD_VENV=1 ;;
    --rebuild-rust) REBUILD_RUST=1 ;;
    --update-components) UPDATE_COMPONENTS=1 ;;
    --ref) shift; ZAPRET2_REF="${1:-}" ;;
    --ref=*) ZAPRET2_REF="${1#*=}" ;;
    --check) CHECK_ONLY=1 ;;
    --console) : ;;
    -h|--help) usage; exit 0 ;;
    --) shift; APP_ARGS+=("$@"); break ;;
    -*) say_fail "unknown flag: $1"; usage; exit 2 ;;
    *) APP_ARGS+=("$1") ;;
  esac
  shift
done

find_python() {
  local candidate version
  for candidate in python3.14 python3.13 python3.12 python3.11 python3 python; do
    command -v "$candidate" >/dev/null 2>&1 || continue
    version="$("$candidate" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true)"
    [[ -n "$version" ]] || continue
    if "$candidate" -c "import sys; raise SystemExit(0 if sys.version_info >= ($MIN_MAJOR, $MIN_MINOR) else 1)"; then
      printf '%s\n' "$(command -v "$candidate")"
      return 0
    fi
  done
  return 1
}

ensure_venv() {
  if [[ "$REBUILD_VENV" == 1 && -d "$VENV_DIR" ]]; then
    say_step "Recreating .venv"
    rm -rf "$VENV_DIR"
  fi
  if [[ -x "$VENV_PY" ]]; then
    say_dim ".venv already exists"
    return 0
  fi
  local system_py
  if ! system_py="$(find_python)"; then
    say_fail "Python $MIN_MAJOR.$MIN_MINOR+ was not found"
    say_dim "Install it (for example: sudo pacman -S python / sudo apt install python3)"
    exit 1
  fi
  say_step "Creating .venv with $system_py"
  "$system_py" -m venv "$VENV_DIR"
  say_ok "virtual environment created"
}

ensure_deps() {
  local need=0
  if [[ "$REINSTALL" == 1 || "$REBUILD_VENV" == 1 ]]; then
    need=1
  elif ! "$VENV_PY" -c 'import zapret_zen, PySide6' >/dev/null 2>&1; then
    need=1
  fi
  if [[ "$need" == 0 ]]; then
    say_dim "Python dependencies already installed"
  else
    say_step "Installing project dependencies (pip install -e .)"
    "$VENV_PY" -m pip install --disable-pip-version-check -q -e "$ROOT"
    say_ok "dependencies installed"
  fi
  if ! "$VENV_PY" -c 'import maturin' >/dev/null 2>&1 && ! command -v maturin >/dev/null 2>&1; then
    say_step "Installing maturin"
    "$VENV_PY" -m pip install --disable-pip-version-check -q maturin
  fi
}

rust_ready() {
  [[ -f "$SIDECAR" && -f "$HELPER" ]] || return 1
  "$VENV_PY" -c 'import zapret_zen_core' >/dev/null 2>&1 || return 1
}

build_rust() {
  local force="$1"
  command -v cargo >/dev/null 2>&1 || {
    say_fail "cargo/rustc not found. Install Rust: https://rustup.rs"
    exit 1
  }
  if [[ "$force" != 1 ]] && rust_ready; then
    if [[ -n "$(find "$CORE_ROOT/crates" "$CORE_ROOT/data" -type f \( -name '*.rs' -o -name 'Cargo.toml' -o -name '*.json' \) -newer "$SIDECAR" -print -quit 2>/dev/null)" ]]; then
      say_step "Rust sources changed — rebuilding the core"
    else
      say_dim "Rust core already built"
      return 0
    fi
  fi
  local maturin="$VENV_PY"
  local maturin_args=(-m maturin)
  if ! "$VENV_PY" -c 'import maturin' >/dev/null 2>&1; then
    maturin="$(command -v maturin || true)"
    [[ -n "$maturin" ]] || { say_fail "maturin is not available"; exit 1; }
    maturin_args=()
  fi

  say_step "Building zapret_zen_core (PyO3, release)"
  mkdir -p "$WHEEL_DIR"
  PYO3_PYTHON="$VENV_PY" "$maturin" "${maturin_args[@]}" build --release \
    --manifest-path "$CORE_ROOT/crates/zen-py/Cargo.toml" --out "$WHEEL_DIR" >/dev/null
  # shellcheck disable=SC2086
  "$VENV_PY" -m pip install --disable-pip-version-check -q --force-reinstall --no-deps "$WHEEL_DIR"/*.whl
  say_ok "PyO3 module installed"

  say_step "Building zapret-zen-core sidecar"
  cargo build --release -p zen-core-cli --manifest-path "$CORE_ROOT/Cargo.toml"
  say_ok "sidecar built"

  say_step "Building zapret-zen-privileged helper"
  cargo build --release -p zen-privileged --manifest-path "$CORE_ROOT/Cargo.toml"
  say_ok "privileged helper built"
}

export_runtime_env() {
  export PATH="$CORE_ROOT/target/release:$PATH"
  export ZAPRET_ZEN_CORE_SIDECAR="$SIDECAR"
  export ZEN_INSTALL_ROOT="$ROOT"
  # Dev run must resolve ui_assets from the checkout, never from an installed
  # system package that may still carry older icons.
  unset ZAPRET_ZEN_INSTALLED ZAPRET_ZEN_APP_ROOT ZAPRET_ZEN_PACKAGE_FORMAT ZAPRET_ZEN_AUR_INSTALL
}

sync_dev_desktop_icons() {
  # On Wayland/GNOME the taskbar icon comes from the desktop entry's Icon= name
  # resolved through the icon theme, not from QIcon.setWindowIcon(). An older
  # system install keeps its own copy in /usr/share/icons, so mirror the
  # checkout's hicolor tree into the user icon theme (which has higher
  # priority) to keep the dev window from showing the stale package icon.
  local src="$ROOT/ui_assets/icons/hicolor"
  [[ -d "$src" ]] || return 0
  local data_home="${XDG_DATA_HOME:-$HOME/.local/share}"
  local dst="$data_home/icons/hicolor"
  local updated=0 file rel target
  while IFS= read -r -d '' file; do
    rel="${file#"$src/"}"
    target="$dst/$rel"
    if [[ ! -f "$target" ]] || ! cmp -s "$file" "$target"; then
      mkdir -p "$(dirname "$target")"
      cp -f "$file" "$target"
      updated=$((updated + 1))
    fi
  done < <(find "$src" -type f -print0)
  if [[ ! -f "$dst/index.theme" && -f /usr/share/icons/hicolor/index.theme ]]; then
    mkdir -p "$dst"
    cp -f /usr/share/icons/hicolor/index.theme "$dst/index.theme"
    updated=$((updated + 1))
  fi
  if [[ "$updated" -gt 0 ]]; then
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
      gtk-update-icon-cache -q -f -t "$dst" >/dev/null 2>&1 || true
    fi
    say_ok "synced $updated desktop icon file(s) for dev run"
  fi
}

copy_strategy_blobs() {
  local src="$ROOT/runtime/zapret-discord-youtube/bin"
  local dst="$ROOT/runtime/zapret2-linux/bin"
  [[ -d "$src" ]] || return 0
  mkdir -p "$dst"
  local copied=0 blob
  for blob in "$src"/*.bin; do
    [[ -f "$blob" ]] || continue
    if [[ ! -f "$dst/$(basename "$blob")" ]]; then
      cp -f "$blob" "$dst/"
      copied=$((copied + 1))
    fi
  done
  if [[ "$copied" -gt 0 ]]; then
    chmod 0644 "$dst"/*.bin 2>/dev/null || true
    say_ok "copied $copied strategy blob(s) into runtime/zapret2-linux/bin"
  fi
}

ensure_runtime_assets() {
  local pack="$ROOT/runtime/zapret2-linux"
  if [[ ! -x "$pack/bin/nfqws2" ]]; then
    say_step "Building the zapret2 engine (nfqws2, $ZAPRET2_BOOTSTRAP_REF)"
    if ! ZAPRET2_REF="$ZAPRET2_BOOTSTRAP_REF" bash "$ROOT/scripts/build_nfqws2.sh"; then
      say_fail "nfqws2 build failed; install build-essential and retry"
      return 1
    fi
  fi
  copy_strategy_blobs
  if [[ ! -x "$ROOT/runtime/tg-ws-proxy-rs" ]]; then
    say_step "Fetching tg-ws-proxy-rs (developer runtime)"
    if ! "$VENV_PY" -m zapret_zen.dev_components --tg; then
      say_warn "tg-ws-proxy-rs is missing; the TG proxy component will not start"
    fi
  fi
  return 0
}

run_components() {
  say_step "Updating runtime components (developer mode)"
  ensure_venv
  ensure_deps
  export_runtime_env
  "$VENV_PY" -m zapret_zen.dev_components --all --ref "$ZAPRET2_REF"
}

run_app() {
  export_runtime_env
  sync_dev_desktop_icons
  say_dim "Core: Rust (PyO3 + sidecar)"
  say_step "Starting Zapret-Zen (Ctrl+C stops it)"
  exec "$VENV_PY" -m zapret_zen.main "${APP_ARGS[@]}"
}

check_all() {
  export_runtime_env
  "$VENV_PY" - <<'PY'
import zapret_zen
import zapret_zen_core

print("zapret_zen", zapret_zen.__version__)
print("zapret_zen_core", zapret_zen_core.__version__)
PY
  say_ok "environment and Rust core are ready"
}

menu() {
  while true; do
    printf '\n%s    ────────────────────────────────────────────%s\n' "$C_DIM" "$C_RESET"
    printf '%s    Core  : Rust (PyO3 + sidecar)%s\n' "$C_DIM" "$C_RESET"
    printf '%s    ────────────────────────────────────────────%s\n' "$C_DIM" "$C_RESET"
    printf '    %sEnter%s — run the app\n' "$C_GREEN" "$C_RESET"
    printf '    %sD%s     — reinstall dependencies\n' "$C_YELLOW" "$C_RESET"
    printf '    %sR%s     — recreate .venv\n' "$C_YELLOW" "$C_RESET"
    printf '    %sB%s     — rebuild the Rust core\n' "$C_YELLOW" "$C_RESET"
    printf '    %sU%s     — update runtime components (developer)\n' "$C_YELLOW" "$C_RESET"
    printf '    %sQ%s     — quit\n' "$C_RED" "$C_RESET"
    printf '    Your choice: '
    local key
    read -rsn1 key || return 1
    printf '\n'
    case "$key" in
      ""|$'\n') return 0 ;;
      q|Q) return 1 ;;
      d|D) REINSTALL=1; ensure_deps ;;
      r|R) REBUILD_VENV=1; ensure_venv; ensure_deps; build_rust 1 ;;
      b|B) build_rust 1 ;;
      u|U) run_components ;;
    esac
  done
}

main() {
  ensure_venv
  ensure_deps
  if [[ "$UPDATE_COMPONENTS" == 1 ]]; then
    run_components
    exit $?
  fi
  build_rust "$REBUILD_RUST"
  export_runtime_env
  ensure_runtime_assets || exit 1
  if [[ "$CHECK_ONLY" == 1 ]]; then
    check_all
    exit 0
  fi
  if [[ "$AUTO" == 1 || ! -t 0 ]]; then
    run_app
  fi
  menu || exit 0
  run_app
}

main "$@"
