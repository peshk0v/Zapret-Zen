#!/usr/bin/env bash
# Build the macOS packet-interception engine (utunws2) from pinned zapret2 sources.
#
# The engine is a zapret2 nfqws2 build with the Flowseal macOS transport
# (utun control socket + BPF raw sender) and the PF route-to capture contract.
# It is built natively for ARCH (arm64 or x86_64) using Xcode clang and a static
# LuaJIT library, so the resulting binary has no Homebrew dylib dependencies.

set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
host_os="$(uname -s)"
[[ "$host_os" == "Darwin" ]] || {
    echo "build_macos_utunws2: macOS engine must be built on macOS (got $host_os)" >&2
    exit 1
}

ARCH="${ARCH:-$(uname -m)}"
case "$ARCH" in
    arm64|aarch64) ARCH="arm64" ;;
    x86_64|amd64) ARCH="x86_64" ;;
    *) echo "build_macos_utunws2: unsupported architecture: $ARCH" >&2; exit 1 ;;
esac
HOST_ARCH="$(uname -m)"
case "$HOST_ARCH" in
    arm64|aarch64) HOST_ARCH="arm64" ;;
    x86_64|amd64) HOST_ARCH="x86_64" ;;
esac
[[ "$ARCH" == "$HOST_ARCH" ]] || {
    echo "build_macos_utunws2: native builds only (ARCH=$ARCH host=$HOST_ARCH)" >&2
    exit 1
}

export MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-12.0}"

ZAPRET2_REF="${ZAPRET2_REF:-v1.0.9}"
ZAPRET2_URL="${ZAPRET2_URL:-https://github.com/bol-van/zapret2.git}"
LUAJIT_TAG="${LUAJIT_TAG:-v2.1-20250826}"
LUAJIT_URL="${LUAJIT_URL:-https://github.com/openresty/luajit2.git}"
src_dir="${ZAPRET2_SRC:-$repo_root/.build/zapret2-macos-$ARCH}"
luajit_src="${LUAJIT_SRC:-$repo_root/.build/luajit2-macos-$ARCH}"
output_dir="${OUTPUT_DIR:-$repo_root/dist_macos/runtime/zapret2-macos}"
patch_file="$repo_root/scripts/zapret2-macos/patches/zapret2-macos.patch"
overlay_dir="$repo_root/scripts/zapret2-macos"

die() { printf 'build_macos_utunws2: %s\n' "$*" >&2; exit 1; }
say() { printf '==> %s\n' "$*"; }

for tool in git make curl xcrun install; do
    command -v "$tool" >/dev/null 2>&1 || die "missing required tool: $tool"
done
[[ -f "$patch_file" ]] || die "macOS engine patch is missing: $patch_file"
for name in macsend.c macsend.h macos_utun.c macos_utun.h; do
    [[ -f "$overlay_dir/$name" ]] || die "macOS engine overlay file is missing: $overlay_dir/$name"
done

say "cloning zapret2 $ZAPRET2_REF into $src_dir"
rm -rf "$src_dir"
mkdir -p "$(dirname "$src_dir")"
git clone --depth 1 --branch "$ZAPRET2_REF" "$ZAPRET2_URL" "$src_dir"

say "applying macOS transport overlay and patch"
install -m 0644 \
    "$overlay_dir/macsend.c" \
    "$overlay_dir/macsend.h" \
    "$overlay_dir/macos_utun.c" \
    "$overlay_dir/macos_utun.h" \
    "$src_dir/nfq2/"
(cd "$src_dir" && git apply "$patch_file")

jobs="$(sysctl -n hw.ncpu 2>/dev/null || echo 2)"
jobs="${JOBS:-$jobs}"

say "building static LuaJIT ($LUAJIT_TAG) into $luajit_src"
if [[ ! -f "$luajit_src/src/libluajit.a" ]]; then
    rm -rf "$luajit_src"
    mkdir -p "$(dirname "$luajit_src")"
    git clone --depth 1 --branch "$LUAJIT_TAG" "$LUAJIT_URL" "$luajit_src"
    make -C "$luajit_src" -j"$jobs" BUILDMODE=static XCFLAGS="-DLUAJIT_DISABLE_FFI"
fi
luajit_lib="$luajit_src/src/libluajit.a"
[[ -f "$luajit_lib" ]] || {
    luajit_lib="$(find "$luajit_src" -maxdepth 3 -type f -name 'libluajit*.a' | head -n 1 || true)"
}
[[ -n "$luajit_lib" && -f "$luajit_lib" ]] || die "static LuaJIT library was not produced in $luajit_src"

say "building utunws2 for $ARCH"
sdk_root="$(xcrun --sdk macosx --show-sdk-path)"
clang_bin="$(xcrun -f clang)"
# The source tree is cloned fresh above, so it is already clean. Running
# `make clean` here would parse Makefile's Lua checks without LUA_LIB and fail.
make -C "$src_dir/nfq2" -j"$jobs" macos \
    CC="$clang_bin" \
    MACOS_SDK="$sdk_root" \
    LUA_JIT=1 \
    LUA_CFLAGS="-I$luajit_src/src" \
    LUA_LIB="$luajit_lib" \
    OPTIMIZE="-Os"
binary="$src_dir/nfq2/utunws2"
[[ -x "$binary" ]] || die "make finished but $binary was not produced"

say "installing utunws2 into $output_dir/bin"
mkdir -p "$output_dir/bin"
install -m 0755 "$binary" "$output_dir/bin/utunws2"
chmod 0755 "$output_dir" "$output_dir/bin"

"$output_dir/bin/utunws2" --version 2>&1 | head -n 1 || true
echo "utunws2 path: $output_dir/bin/utunws2"
