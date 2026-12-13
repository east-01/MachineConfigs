#!/bin/bash
set -e

MODE="${1:?Missing mode}"
KIND="${2:?Missing configuration kind}"
CONFIG_ID="${3:-}"
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"

[ "$(uname -s)" = Darwin ] || {
  echo "No macOS configuration consumer can run on this operating system." >&2
  exit 2
}
case "$MODE" in apply|verify|replace) ;; *) echo "Unsupported consumer mode." >&2; exit 2 ;; esac
if [ "$MODE" = replace ]; then
  case "$KIND" in ssh-config|bash-profile-snippet|zsh-profile-snippet) ;; *) exit 2 ;; esac
fi

case "$KIND" in
  ssh-authorized-keys)
    [ "$#" -eq 8 ] || { echo "Invalid ssh-authorized-keys consumer arguments." >&2; exit 2; }
    exec /bin/bash "$ROOT/platforms/macos/consumers/ssh-authorized-keys.sh" \
      "$MODE" "$CONFIG_ID" "$4" "$5" "$6" "$7" "$8"
    ;;
  remote-login)
    [ "$#" -eq 3 ] || { echo "Invalid remote-login consumer arguments." >&2; exit 2; }
    exec /bin/bash "$ROOT/platforms/macos/consumers/remote-login.sh" "$MODE" "$CONFIG_ID"
    ;;
  power-settings)
    [ "$#" -ge 4 ] || { echo "Invalid power-settings consumer arguments." >&2; exit 2; }
    shift 3
    exec /bin/bash "$ROOT/platforms/macos/consumers/power-settings.sh" "$MODE" "$CONFIG_ID" "$@"
    ;;
  pinned-apps)
    [ "$#" -ge 4 ] || { echo "Invalid pinned-apps consumer arguments." >&2; exit 2; }
    shift 3
    exec /usr/bin/python3 -I "$ROOT/platforms/macos/consumers/pinned-apps.py" "$MODE" "$CONFIG_ID" "$@"
    ;;
  ssh-config)
    [ "$#" -eq 4 ] || { echo "Invalid ssh-config consumer arguments." >&2; exit 2; }
    SOURCE="$4"; case "$SOURCE" in /*) ;; *) SOURCE="$ROOT/$SOURCE" ;; esac
    exec /bin/bash "$ROOT/platforms/macos/consumers/ssh-config.sh" \
      "$MODE" "$CONFIG_ID" "$SOURCE"
    ;;
  smb-share-mount)
    [ "$#" -eq 10 ] || { echo "Invalid smb-share-mount consumer arguments." >&2; exit 2; }
    exec /bin/bash "$ROOT/platforms/macos/consumers/smb-share-mount.sh" \
      "$MODE" "$CONFIG_ID" "$4" "$5" "$6" "$7" "$8" "$9" "${10}"
    ;;
  wireguard-client-tunnel)
    [ "$#" -eq 11 ] || { echo "Invalid wireguard-client-tunnel consumer arguments." >&2; exit 2; }
    shift 3
    exec /bin/bash "$ROOT/platforms/macos/consumers/wireguard-client-tunnel.sh" "$MODE" "$CONFIG_ID" "$@"
    ;;
  wireguard-endpoint-switch)
    [ "$#" -eq 11 ] || { echo "Invalid wireguard-endpoint-switch consumer arguments." >&2; exit 2; }
    shift 3
    exec /bin/bash "$ROOT/platforms/macos/consumers/wireguard-endpoint-switch.sh" "$MODE" "$CONFIG_ID" "$@"
    ;;
  bash-profile-snippet|zsh-profile-snippet)
    [ "$#" -eq 4 ] || [ "$#" -eq 5 ] || exit 2
    SOURCE="$4"; case "$SOURCE" in /*) ;; *) SOURCE="$ROOT/$SOURCE" ;; esac
    exec /bin/bash "$ROOT/platforms/shared/consumers/profile-snippets.sh" "$MODE" "$KIND" "$3" "$SOURCE" "${5:-0}"
    ;;
  bash-profile-loader|zsh-profile-loader)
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
    echo "Unsupported configuration kind for macOS: $KIND" >&2
    exit 3
    ;;
esac
