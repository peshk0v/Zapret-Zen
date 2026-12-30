#!/usr/bin/env bash
# Collect macOS beta diagnostic information into a tar.gz archive.
#
# Usage (on the test Mac, without sudo):
#   bash scripts/collect_macos_beta_logs.sh [output-directory]
# or from the repository root:
#   APP_PATH="/Applications/Zapret-Zen Beta.app" bash scripts/collect_macos_beta_logs.sh
#
# The script only reads files/logs and runs diagnostic commands; it never
# elevates privileges or changes system/network settings. Review the archive
# before attaching it to a public issue; do not include passwords or tokens.

set -u

APP_PATH="${APP_PATH:-/Applications/Zapret-Zen Beta.app}"
TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
OUTPUT_DIR="${1:-$HOME/Desktop/zapret-zen-beta-logs-$TIMESTAMP}"
mkdir -p "$OUTPUT_DIR"

run_capture() {
  local name="$1"
  shift
  {
    printf '### command:'
    printf ' %q' "$@"
    printf '\n\n'
    "$@" 2>&1 || true
  } > "$OUTPUT_DIR/$name"
}

echo "Collecting Zapret-Zen macOS beta diagnostics into: $OUTPUT_DIR"

run_capture system.txt sw_vers
run_capture uname.txt uname -a
run_capture architecture.txt uname -m
run_capture hardware-model.txt sysctl -n hw.model
run_capture hardware-profile.txt system_profiler SPHardwareDataType
run_capture running-processes.txt pgrep -fl zapret-zen

if [ -d "$APP_PATH" ]; then
  run_capture info-plist.txt plutil -p "$APP_PATH/Contents/Info.plist"
  run_capture codesign.txt codesign -dv --verbose=4 "$APP_PATH"
  run_capture xattr.txt xattr -l "$APP_PATH"
  run_capture bundle-executables.txt file \
    "$APP_PATH/Contents/MacOS/zapret-zen" \
    "$APP_PATH/Contents/MacOS/zapret-zen-core"
  MODULE="$(find "$APP_PATH/Contents/MacOS" -maxdepth 1 -name 'zapret_zen_core*.so' -print -quit 2>/dev/null || true)"
  if [ -n "$MODULE" ]; then
    run_capture pyo3-architecture.txt lipo -archs "$MODULE"
  fi
else
  printf 'App bundle not found at %s\n' "$APP_PATH" > "$OUTPUT_DIR/app-missing.txt"
fi

if [ -d "$HOME/Library/Logs/Zapret-Zen Beta" ]; then
  cp -R "$HOME/Library/Logs/Zapret-Zen Beta" "$OUTPUT_DIR/app-logs"
elif [ -d "$HOME/Library/Logs/Zapret-Zen" ]; then
  cp -R "$HOME/Library/Logs/Zapret-Zen" "$OUTPUT_DIR/app-logs"
fi

for state_file in \
  "$HOME/Library/Application Support/Zapret-Zen Beta/networking-state.json" \
  "$HOME/Library/Application Support/Zapret-Zen/networking-state.json" \
  "$HOME/Library/LaunchAgents/com.peshkov.zapret-zen.beta.plist" \
  "$HOME/Library/LaunchAgents/com.peshkov.zapret-zen.plist"; do
  if [ -f "$state_file" ]; then
    safe_name="$(basename "$state_file")"
    cp "$state_file" "$OUTPUT_DIR/$safe_name"
  fi
done

LAUNCH_LABEL="gui/$(id -u)/com.peshkov.zapret-zen.beta"
run_capture launch-agent-beta.txt launchctl print "$LAUNCH_LABEL"
run_capture launch-agent.txt launchctl print "gui/$(id -u)/com.peshkov.zapret-zen"
run_capture dns-config.txt scutil --dns
run_capture network-services.txt networksetup -listallnetworkservices
run_capture pf-rules.txt pfctl -sr
run_capture unified-log.txt log show --last 15m --style compact --predicate 'process == "zapret-zen"'

ARCHIVE="${OUTPUT_DIR}.tar.gz"
tar -czf "$ARCHIVE" -C "$(dirname "$OUTPUT_DIR")" "$(basename "$OUTPUT_DIR")"
printf '\nArchive created: %s\n' "$ARCHIVE"
printf 'Attach this archive to the GitHub issue and describe the failure steps.\n'
printf 'Do not include passwords, tokens or unrelated personal files.\n'
