#!/bin/bash
set -e

MODE="${1:?Missing mode}"
KIND="${2:?Missing configuration kind}"
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"

[ "$(uname -s)" = Linux ] || {
  echo "No Linux configuration consumer can run on this operating system." >&2
  exit 2
}
case "$MODE" in apply|verify) ;; *) echo "Unsupported consumer mode." >&2; exit 2 ;; esac

case "$KIND" in
  bash-profile-snippet)
    [ "$(( ($# - 2) % 3 ))" -eq 0 ] || {
      echo "Invalid profile snippet selection arguments." >&2
      exit 2
    }
    SNIPPET_ARGS=()
    shift 2
    while [ "$#" -gt 0 ]; do
      ID="$1"
      SOURCE="$2"
      ORDER="$3"
      SNIPPET_ARGS+=("$ID" "$ROOT/$SOURCE" "$ORDER")
      shift 3
    done
    exec /bin/bash "$ROOT/platforms/shared/consumers/profile-snippets.sh" \
      "$MODE" "$KIND" "${SNIPPET_ARGS[@]}"
    ;;
  *)
    echo "Unsupported configuration kind for Linux: $KIND" >&2
    exit 3
    ;;
esac
