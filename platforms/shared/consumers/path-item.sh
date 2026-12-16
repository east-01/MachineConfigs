#!/bin/bash
set -e
MODE="${1:?}"; ID="${2:?}"; shift 2
[ "$#" -gt 0 ] && [ "$(( $# % 2 ))" = 0 ] || exit 2
while [ "$#" -gt 0 ]; do
  SHELL_ID="$1"; SOURCE="$2"; shift 2
  /bin/bash "$(dirname "$0")/profile-snippets.sh" "$MODE" "$SHELL_ID-profile-snippet" "$ID" "$SOURCE" 0
done
