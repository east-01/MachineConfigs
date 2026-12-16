#!/bin/bash
set -e
umask 077
MODE="${1:?}"; SOURCE="${2:?}"; COMMAND="${3:?}"; ENTRY="${4:-}"; PLATFORM="${5:?}"
case "$MODE" in verify|apply|replace) ;; *) exit 2 ;; esac
[[ "$COMMAND" =~ ^[a-z0-9][a-z0-9-]*$ ]] || exit 2
. "$(dirname "$0")/managed-files.sh"
ROOT="$HOME/.config/machineconfigs"
SCRIPT_ROOT="$ROOT/scripts/$COMMAND"
FILES=(); TARGETS=()
mf_directory_safe "$SCRIPT_ROOT" || exit 5
if [ -d "$SOURCE" ]; then
  mf_directory_safe "$SOURCE" || exit 5
  [ -z "$(find "$SOURCE" -type l -print -quit)" ] || { mf_refuse "linked bundled source"; exit 5; }
  [ -n "$ENTRY" ] && [ -f "$SOURCE/$ENTRY" ] || exit 2
  case "/$ENTRY/" in */../*|*/./*|//*|*\\*) exit 2 ;; esac
  while IFS= read -r -d '' FILE; do
    [ ! -L "$FILE" ] || exit 5
    FILES+=("$FILE"); TARGETS+=("$SCRIPT_ROOT/${FILE#"$SOURCE/"}")
  done < <(find "$SOURCE" -type f ! -name '*.pyc' ! -path '*/__pycache__/*' -print0)
  SCRIPT="$SCRIPT_ROOT/$ENTRY"
else
  [ -f "$SOURCE" ] && [ ! -L "$SOURCE" ] && [ -z "$ENTRY" ] || exit 2
  FILES+=("$SOURCE"); TARGETS+=("$SCRIPT_ROOT/$(basename "$SOURCE")")
  SCRIPT="${TARGETS[0]}"
fi
TEMP="$(mktemp "${TMPDIR:-/tmp}/mcfg-bin.XXXXXX")"
trap 'rm -f "$TEMP"' EXIT
# Single-quote a path for the sh shim without expanding its content.
QUOTED="$(printf '%s' "$SCRIPT" | sed "s/'/'\\\\''/g")"
case "$PLATFORM" in macos) PYTHON=/usr/bin/python3 ;; linux) PYTHON=python3 ;; *) exit 2 ;; esac
printf '#!/bin/sh\nexec %s '\''%s'\'' "$@"\n' "$PYTHON" "$QUOTED" > "$TEMP"
FILES+=("$TEMP"); TARGETS+=("$ROOT/bin/$COMMAND")
# Preflight every file before writing any of them. Drift takes precedence.
STATE=0
for I in "${!FILES[@]}"; do
  CODE=0; mf_state "${TARGETS[$I]}" "${FILES[$I]}" || CODE=$?
  case "$CODE" in 0) ;; 4) [ "$STATE" != 0 ] || STATE=4 ;; 5) STATE=5 ;; *) exit "$CODE" ;; esac
done
if [ "$MODE" = verify ]; then
  [ "$STATE" = 0 ] || exit "$STATE"
  [ -x "$ROOT/bin/$COMMAND" ] || exit 4
  exit 0
fi
[ "$STATE" != 5 ] || [ "$MODE" = replace ] || exit 5
for I in "${!FILES[@]}"; do mf_install "$MODE" "${TARGETS[$I]}" "${FILES[$I]}"; done
chmod 700 "$ROOT/bin/$COMMAND"
