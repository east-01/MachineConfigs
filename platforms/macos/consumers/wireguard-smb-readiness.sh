#!/bin/bash
# Read-only WireGuard path readiness: active tunnel route, fresh handshake,
# and a TCP connection to the target. Never uses sudo.
set -euo pipefail

TUNNEL="${1:?}"
HOST="${2:?}"
PORT="${3:?}"
MAX_AGE="${4:-180}"

# shellcheck source=../wireguard/lib.sh
. "$(dirname "$0")/../wireguard/lib.sh"
PEER_STATE="$WG_STATE/peer-state.json"
# The system nc (its -G flag is macOS-specific); tests substitute one on PATH.
NC=/usr/bin/nc
[ -z "${MCFG_TEST_ROOT:-}" ] || NC=nc

unresolved() { echo "Unresolved WireGuard readiness: $*" >&2; exit 1; }
command -v route >/dev/null 2>&1 || unresolved "route utility is unavailable."
command -v nc >/dev/null 2>&1 || unresolved "nc is unavailable."

IFACE="$(route -n get "$HOST" 2>/dev/null | awk '/interface:/{print $2; exit}')"
case "$IFACE" in utun*) ;; *) unresolved "route to $HOST does not use a WireGuard utun interface." ;; esac

NOW="$(date +%s)"
json_number() { sed -n "s/.*\"$1\":\([0-9][0-9]*\).*/\1/p" "$PEER_STATE" | head -n 1; }
json_text() { sed -n "s/.*\"$1\":\"\([^\"]*\)\".*/\1/p" "$PEER_STATE" | head -n 1; }

if HANDSHAKES="$(wg show "$IFACE" latest-handshakes 2>/dev/null)"; then
  # Running as root (or wg is otherwise permitted): read peer state directly.
  FRESH=0
  while IFS=$'\t' read -r _ handshake _; do
    case "$handshake" in ''|0) continue ;; esac
    if [ "$handshake" -le "$NOW" ] && [ "$((NOW - handshake))" -le "$MAX_AGE" ]; then FRESH=1; break; fi
  done <<< "$HANDSHAKES"
  [ "$FRESH" -eq 1 ] || unresolved "no peer handshake is newer than ${MAX_AGE}s."
  SOURCE="wg show"
else
  # wg-quick's control socket is root-only; use the snapshot the root
  # endpoint-switch daemon writes every minute.
  UNREADABLE="$(wg_support_unreadable)"
  [ -z "$UNREADABLE" ] || unresolved "$UNREADABLE Rerun --apply."
  [ -r "$PEER_STATE" ] || unresolved "peer state is unavailable without root and no endpoint-switch snapshot exists at $PEER_STATE."
  WRITTEN="$(json_number written_at)"
  HANDSHAKE="$(json_number latest_handshake)"
  SNAPSHOT_IFACE="$(json_text interface)"
  [ -n "$WRITTEN" ] && [ -n "$HANDSHAKE" ] || unresolved "the endpoint-switch snapshot is unreadable."
  [ "$SNAPSHOT_IFACE" = "$IFACE" ] || unresolved "the endpoint-switch snapshot is for '$SNAPSHOT_IFACE', not the route interface '$IFACE'."
  [ "$((NOW - WRITTEN))" -le 150 ] || unresolved "the endpoint-switch snapshot is $((NOW - WRITTEN))s old (the daemon writes it every minute)."
  [ "$HANDSHAKE" -gt 0 ] && [ "$((WRITTEN - HANDSHAKE))" -le "$MAX_AGE" ] \
    || unresolved "no peer handshake was newer than ${MAX_AGE}s at the last snapshot."
  SOURCE="endpoint-switch snapshot"
fi

"$NC" -z -G 3 -w 3 "$HOST" "$PORT" >/dev/null 2>&1 || unresolved "$HOST:$PORT is not reachable."
echo "WireGuard readiness verified: $IFACE route, fresh handshake ($SOURCE), and TCP $PORT reachable."
