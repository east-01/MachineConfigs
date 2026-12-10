#!/bin/bash
# Install/verify the WireGuard endpoint-switch LaunchDaemon (macOS).
# The daemon script is installed root-owned under
# /Library/Application Support/MachineConfigs/wireguard; its settings are the
# plist's ProgramArguments, so verify compares exact bytes. verify never uses
# sudo. Exit-code contract: 0 converged, 4 missing, 5 drift.
set -euo pipefail
umask 022

MODE="${1:?}"
CONFIG_ID="${2:?}"
shift 2
[ "$#" -eq 8 ] || { echo "Invalid wireguard-endpoint-switch arguments." >&2; exit 2; }
SETTINGS=("$@")

# shellcheck source=../wireguard/lib.sh
. "$(dirname "$0")/../wireguard/lib.sh"

LABEL="$WG_SWITCH_LABEL"
PLIST="$WG_DAEMONS/$LABEL.plist"
SCRIPT="$WG_SUPPORT/endpoint-switch.sh"
BUNDLED_SCRIPT="$WG_BUNDLE_DIR/endpoint-switch.sh"
STATUS="$WG_STATE/last-status.json"
DESIRED_PLIST="$(wg_render_switch_plist "${SETTINGS[@]}")"

case "$MODE" in apply|verify) ;; *) echo "Unsupported consumer mode." >&2; exit 2 ;; esac
conflict() { echo "Drift: $*" >&2; exit 5; }
unresolved() { echo "Unresolved endpoint switching: $*" >&2; exit 4; }

last_status() {
  [ -r "$STATUS" ] || { echo "no run recorded yet"; return; }
  local message epoch age
  message="$(sed -n 's/.*"message":"\(.*\)"}$/\1/p' "$STATUS" | sed 's/\\"/"/g')"
  epoch="$(sed -n 's/.*"epoch":\([0-9][0-9]*\).*/\1/p' "$STATUS")"
  age=""; [ -n "$epoch" ] && age="$(( $(date +%s) - epoch ))s ago: "
  echo "last run ${age}${message:-unknown}"
}

PLIST_STATE="$(wg_compare_managed "$DESIRED_PLIST" "$PLIST")"
[ "$PLIST_STATE" != foreign ] || conflict "$PLIST exists but was not written by MachineConfigs; review it manually."
if [ -L "$SCRIPT" ]; then conflict "$SCRIPT is a symlink; review it manually."; fi

PENDING="$(wg_support_unreadable)"
if [ -n "$PENDING" ]; then
  :
elif [ "$PLIST_STATE" != same ] || ! cmp -s "$BUNDLED_SCRIPT" "$SCRIPT"; then
  PENDING="the endpoint-switch LaunchDaemon is not installed or is out of date."
elif ! wg_job_loaded "$LABEL"; then
  PENDING="the endpoint-switch LaunchDaemon is installed but not loaded."
fi

if [ "$MODE" = verify ]; then
  [ -z "$PENDING" ] || { echo "Missing: $PENDING" >&2; exit 4; }
  echo "Verified endpoint switching for ${SETTINGS[0]} ($(last_status))."
  exit 0
fi
[ -n "$PENDING" ] || { echo "Verified endpoint switching for ${SETTINGS[0]}; nothing to change."; exit 0; }

WORK="$(mktemp -d "${TMPDIR:-/tmp}/mcfg-endpoint-switch.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT HUP INT TERM
printf '%s\n' "$DESIRED_PLIST" > "$WORK/plist"
wg_install_dir "$WG_SUPPORT" 755
wg_install_dir "$WG_STATE" 755
wg_install_dir "$WG_LOGS" 755
wg_install_file "$BUNDLED_SCRIPT" "$SCRIPT" 755
wg_install_file "$WORK/plist" "$PLIST" 644
wg_reload_job "$LABEL" "$PLIST" || unresolved "launchctl could not load $LABEL."
sleep 8   # let the first run (3 s stabilization plus DNS) record a status
echo "Installed endpoint switching for ${SETTINGS[0]} ($(last_status))."
