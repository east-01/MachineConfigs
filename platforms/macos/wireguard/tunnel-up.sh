#!/bin/bash
# Bring a managed WireGuard tunnel up at boot. Run by a root LaunchDaemon
# installed by MachineConfigs (KeepAlive relaunches it until it succeeds).
# Idempotent: exits 0 when the tunnel is already up. Compatible with bash 3.2.
set -u
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

TUNNEL="${1:?tunnel name required}"
case "$TUNNEL" in *[!A-Za-z0-9_=+.-]*|'') echo "Invalid tunnel name." >&2; exit 2 ;; esac
CONFIG="/etc/wireguard/$TUNNEL.conf"
NAME_FILE="/var/run/wireguard/$TUNNEL.name"

[ -f "$CONFIG" ] || { echo "No tunnel configuration at $CONFIG." >&2; exit 1; }

if [ -f "$NAME_FILE" ]; then
  INTERFACE="$(cat "$NAME_FILE" 2>/dev/null)"
  if [ -n "$INTERFACE" ] && ifconfig "$INTERFACE" >/dev/null 2>&1; then
    echo "$TUNNEL is already up on $INTERFACE."
    exit 0
  fi
fi

# Wait (up to two minutes) for a default route: at boot the network, and the
# DNS needed to resolve the endpoint host, may not be ready yet.
attempt=0
until route -n get default >/dev/null 2>&1; do
  attempt=$((attempt + 1))
  [ "$attempt" -ge 60 ] && { echo "No default route yet; launchd will retry." >&2; exit 1; }
  sleep 2
done
exec wg-quick up "$CONFIG"
