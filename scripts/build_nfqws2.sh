#!/usr/bin/env bash
# Build the Linux zapret2 engine and fill runtime/zapret2-linux.
#
# zapret2 releases contain sources only (v1.0.9), so nfqws2 has to be compiled
# on the target machine. The script never invents a binary and never touches the
# Windows pack; the Rust core refuses to start when bin/nfqws2 is absent.
#
# Usage:
#   scripts/build_nfqws2.sh
#   ZAPRET2_SRC=/path/to/zapret2 scripts/build_nfqws2.sh
#   ZAPRET2_REF=master scripts/build_nfqws2.sh
#   PACK_DIR=/opt/zapret2-linux scripts/build_nfqws2.sh

set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
pack_dir="${PACK_DIR:-$repo_root/runtime/zapret2-linux}"
src_dir="${ZAPRET2_SRC:-$repo_root/.build/zapret2}"
ref="${ZAPRET2_REF:-v1.0.9}"
url="${ZAPRET2_URL:-https://github.com/bol-van/zapret2.git}"

say() {
    printf '%s\n' "$*"
}

die() {
    printf 'build_nfqws2: %s\n' "$*" >&2
    exit 1
}

if [[ "$(uname -s)" != "Linux" ]]; then
    die "nfqws2 is a Linux binary; run this script on Linux (WSL/VM/CI)"
fi

for tool in make git find install; do
    command -v "$tool" >/dev/null 2>&1 || die "missing build tool: $tool"
done
if ! command -v gcc >/dev/null 2>&1 && ! command -v cc >/dev/null 2>&1; then
    die "missing C compiler (install build-essential)"
fi

if [[ ! -f "$src_dir/Makefile" ]]; then
    if [[ -n "${ZAPRET2_SRC:-}" ]]; then
        die "ZAPRET2_SRC does not contain a Makefile: $src_dir"
    fi
    say "Cloning zapret2 ($ref) into $src_dir"
    rm -rf "$src_dir"
    mkdir -p "$(dirname "$src_dir")"
    if ! git clone --depth 1 --branch "$ref" "$url" "$src_dir"; then
        rm -rf "$src_dir"
        die "cannot clone zapret2 ref $ref from $url"
    fi
fi

jobs="$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2)"
host_arch="$(uname -m)"
optimize="-Os"
case "$host_arch" in
    x86_64|amd64)
        # The engine ships in release packages that must start on baseline x86-64
        # CPUs (Ivy Bridge and older have no AVX2).
        optimize="-Os -march=x86-64 -mtune=generic"
        ;;
    aarch64|arm64)
        # Generic AArch64 code; never use -march=native so the binary runs on
        # every ARM64 CPU.
        optimize="-Os"
        ;;
esac

say "Building nfqws2 with $jobs job(s)"
# The engine is built by nfq2/Makefile; the top-level Makefile has no `nfqws2`
# target (it only copies results into binaries/my). Older snapshots may only
# support the default top-level target, so keep that as a fallback.
if [[ -f "$src_dir/nfq2/Makefile" ]]; then
    if ! make -C "$src_dir/nfq2" -j"$jobs" OPTIMIZE="$optimize"; then
        die "make failed in $src_dir/nfq2 (install libnetfilter-queue-dev, libnfnetlink-dev, libmnl-dev, libcap-dev, zlib1g-dev and Lua/LuaJIT headers)"
    fi
    binary="$src_dir/nfq2/nfqws2"
else
    if ! make -C "$src_dir" -j"$jobs" OPTIMIZE="$optimize"; then
        die "make failed in $src_dir (install libnetfilter-queue-dev, libnfnetlink-dev, libmnl-dev, libcap-dev, zlib1g-dev and Lua/LuaJIT headers)"
    fi
    binary="$(find "$src_dir" -type f -name nfqws2 -perm -u+x 2>/dev/null | head -n 1 || true)"
    if [[ -z "$binary" ]]; then
        binary="$(find "$src_dir" -type f -name nfqws2 2>/dev/null | head -n 1 || true)"
    fi
fi
[[ -n "$binary" && -x "$binary" ]] || die "make finished but no executable nfqws2 was produced in $src_dir"

mkdir -p "$pack_dir/bin" "$pack_dir/lua" "$pack_dir/lists" "$pack_dir/utils"
install -m 0755 "$binary" "$pack_dir/bin/nfqws2"

# Lua libraries are portable. Prefer the freshly built source tree and keep the
# libraries our pack already ships if upstream does not provide them.
if [[ -d "$src_dir/lua" ]]; then
    cp -f "$src_dir"/lua/*.lua "$pack_dir/lua/" 2>/dev/null || true
fi
for name in zapret-lib.lua zapret-antidpi.lua blobs.lua; do
    if [[ ! -f "$pack_dir/lua/$name" && -f "$repo_root/runtime/zapret-discord-youtube/lua/$name" ]]; then
        cp -f "$repo_root/runtime/zapret-discord-youtube/lua/$name" "$pack_dir/lua/$name"
    fi
    [[ -f "$pack_dir/lua/$name" ]] || die "Lua library is missing: $name"
done

# The engine drops privileges and reads these files as a normal user.
chmod 0755 "$pack_dir" "$pack_dir/bin" "$pack_dir/lua" "$pack_dir/lists" "$pack_dir/utils"
chmod 0755 "$pack_dir/bin/nfqws2"
chmod 0644 "$pack_dir"/lua/*.lua
if [[ -d "$pack_dir/lists" ]]; then
    chmod 0644 "$pack_dir"/lists/*.txt 2>/dev/null || true
fi

version="$(git -C "$src_dir" describe --tags --always 2>/dev/null || true)"
if [[ -z "$version" ]]; then
    version="unknown"
fi
engine_version="$("$pack_dir/bin/nfqws2" --version 2>&1 | head -n 1 || true)"
if [[ -z "$engine_version" ]]; then
    engine_version="$version"
fi

say ""
say "zapret2 version: $engine_version ($version)"
say "nfqws2 path:     $pack_dir/bin/nfqws2"
say "architecture:    $host_arch"
say ""
say "nfqws2 --help (flags used by the Rust core):"
"$pack_dir/bin/nfqws2" --help 2>&1 | grep -E -- \
    '--qnum|--filter-tcp|--filter-udp|--filter-l7|--hostlist|--ipset|--lua-init|--lua-desync|--payload|--template|--import|--new|--blob|--in-range|--out-range' \
    || say "(help did not list the expected flags; check the upstream manual)"
