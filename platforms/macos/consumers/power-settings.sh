#!/bin/bash
# macOS power management (pmset) settings, for example keeping a server Mac
# awake and reachable.
#
# Usage: power-settings.sh MODE CONFIG_ID NAME=VALUE...
# Exit-code contract: 0 converged, 2 usage, 3 unsupported, 4 missing (apply
# would fix), 5 drift/conflict (apply refuses; review manually).
#
# verify is read-only and needs no elevation. apply runs one `sudo pmset -a`
# for only the settings that differ, and prints each old -> new value so no
# existing setting changes silently.
set -u

MODE="${1:?Missing mode}"
CONFIG_ID="${2:?Missing configuration ID}"
shift 2
PMSET=/usr/bin/pmset
ALLOWED=" sleep womp autorestart displaysleep disksleep powernap tcpkeepalive "

case "$MODE" in apply|verify) ;; *) echo "Unsupported power settings mode." >&2; exit 2 ;; esac
[ "$(uname -s)" = Darwin ] && [ -x "$PMSET" ] || { echo "pmset is unavailable; power settings require macOS." >&2; exit 3; }
[ "$#" -gt 0 ] || { echo "No power settings were selected for $CONFIG_ID." >&2; exit 2; }

NAMES=()
VALUES=()
for PAIR in "$@"; do
  NAME="${PAIR%%=*}"
  VALUE="${PAIR#*=}"
  case "$ALLOWED" in *" $NAME "*) ;; *) echo "Power setting '$NAME' is not on the allowlist." >&2; exit 2 ;; esac
  [[ "$VALUE" =~ ^[0-9]+$ ]] || { echo "Power setting '$NAME' needs a whole-number value." >&2; exit 2; }
  NAMES+=("$NAME")
  VALUES+=("$VALUE")
done

# Current values of the active power source, as "name value" lines.
CURRENT="$("$PMSET" -g 2>/dev/null | /usr/bin/awk 'NF >= 2 && $2 ~ /^[0-9]+$/ { print $1, $2 }')"
current_value() { printf '%s\n' "$CURRENT" | /usr/bin/awk -v name="$1" '$1 == name { print $2; exit }'; }

CHANGES=()
PMSET_ARGS=()
for INDEX in "${!NAMES[@]}"; do
  NAME="${NAMES[$INDEX]}"
  WANT="${VALUES[$INDEX]}"
  HAVE="$(current_value "$NAME")"
  if [ -z "$HAVE" ]; then
    echo "Unsupported: this Mac does not report the '$NAME' power setting." >&2
    exit 3
  fi
  if [ "$HAVE" != "$WANT" ]; then
    CHANGES+=("$NAME $HAVE -> $WANT")
    PMSET_ARGS+=("$NAME" "$WANT")
  fi
done

summary() { local IFS=,; printf '%s' "${*}"; }

if [ "$MODE" = verify ]; then
  if [ "${#CHANGES[@]}" -gt 0 ]; then
    echo "Missing: power settings differ: $(summary "${CHANGES[@]}")." >&2
    exit 4
  fi
  echo "Verified power settings for $CONFIG_ID: $(summary "$@")."
  exit 0
fi

if [ "${#CHANGES[@]}" -eq 0 ]; then
  echo "Power settings for $CONFIG_ID are already in place."
  exit 0
fi
echo "Changing power settings: $(summary "${CHANGES[@]}"). sudo may ask for your password."
sudo "$PMSET" -a "${PMSET_ARGS[@]}" || { echo "Unresolved: pmset could not apply the settings." >&2; exit 4; }
echo "Applied power settings for $CONFIG_ID."
