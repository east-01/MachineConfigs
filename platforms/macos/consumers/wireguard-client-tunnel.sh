#!/bin/bash
# Managed WireGuard client tunnel (macOS, wireguard-tools / wg-quick).
#
#   /etc/wireguard/<tunnel>.conf        root:wheel 0600 (holds the private key)
#   /etc/wireguard/<tunnel>.mcfg.json   root:wheel 0644 (non-secret managed settings)
#   /etc/wireguard/<tunnel>.client-key  root:wheel 0644 (client public key recorded at
#                                        install; a later change is reported as drift)
#   LaunchDaemon com.machineconfigs.wireguard.<tunnel> brings it up at boot.
#
# verify never uses sudo and never reads the key file: it compares the sidecar,
# the LaunchDaemon and its wrapper with what this bundle would install.
# Exit-code contract: 0 converged, 4 missing (apply would fix),
# 5 drift/conflict (apply refuses; review manually).
set -euo pipefail
umask 077

MODE="${1:?}"
CONFIG_ID="${2:?}"
TUNNEL="${3:?}"
ENDPOINT_HOST="${4:?}"
ENDPOINT_PORT="${5:?}"
ALLOWED_IPS="${6:?}"
KEEPALIVE="${7:?}"
VAULT="${8:?}"
ITEM="${9:?}"
FIELD="${10:?}"

# shellcheck source=../wireguard/lib.sh
. "$(dirname "$0")/../wireguard/lib.sh"

CONFIG="$WG_ETC/$TUNNEL.conf"
SIDECAR="$WG_ETC/$TUNNEL.mcfg.json"
KEY_RECORD="$WG_ETC/$TUNNEL.client-key"
PEER_STATE="$WG_STATE/peer-state.json"
LABEL="$WG_LABEL_PREFIX.$TUNNEL"
PLIST="$WG_DAEMONS/$LABEL.plist"
WRAPPER="$WG_SUPPORT/tunnel-up.sh"
BUNDLED_WRAPPER="$WG_BUNDLE_DIR/tunnel-up.sh"
# Written by earlier bundles (before the tunnel moved to /etc/wireguard).
LEGACY_CONFIG="$HOME/.config/wireguard/MachineConfigs-SMB.conf"

unresolved() { echo "Unresolved WireGuard setup: $*" >&2; exit 4; }
conflict() { echo "Drift: $*" >&2; exit 5; }
case "$MODE" in apply|verify) ;; *) echo "Unsupported WireGuard consumer mode." >&2; exit 2 ;; esac

CIDR='^([0-9]{1,3}\.){3}[0-9]{1,3}/([0-9]|[12][0-9]|3[0-2])$'
KEY='^[A-Za-z0-9+/]{43}=$'
DESIRED_SIDECAR="$(printf '{"managed_by":"machineconfigs","tunnel":"%s","endpoint":"%s:%s","allowed_ips":"%s","keepalive":%s}' \
  "$TUNNEL" "$ENDPOINT_HOST" "$ENDPOINT_PORT" "$ALLOWED_IPS" "$KEEPALIVE")"
DESIRED_PLIST="$(wg_render_tunnel_plist "$TUNNEL")"

check_paths() {
  if [ -L "$WG_ETC" ] || [ -L "$CONFIG" ] || [ -L "$SIDECAR" ] || [ -L "$KEY_RECORD" ] \
      || { [ -e "$CONFIG" ] && [ ! -f "$CONFIG" ]; }; then
    conflict "$CONFIG (or its directory or sidecar) is a symlink or not a regular file; review it manually."
  fi
  if [ -f "$CONFIG" ]; then
    [ "$(wg_file_meta "$CONFIG")" = "$WG_OWNER 600" ] \
      || conflict "$CONFIG must be owned by $WG_OWNER with mode 0600 (found $(wg_file_meta "$CONFIG")); review it manually."
    [ -f "$SIDECAR" ] \
      || conflict "$CONFIG exists but is not managed by MachineConfigs (no $SIDECAR); review it manually."
  fi
  if [ "$(wg_compare_managed "$DESIRED_PLIST" "$PLIST")" = foreign ]; then
    conflict "$PLIST exists but was not written by MachineConfigs; review it manually."
  fi
}

# Prints the first state that keeps the tunnel from being converged, or nothing.
pending_state() {
  if [ ! -f "$CONFIG" ]; then
    if [ -f "$LEGACY_CONFIG" ]; then
      echo "legacy tunnel configuration at $LEGACY_CONFIG; apply offers to migrate it (keeps its key and address)."
    else
      echo "no tunnel configuration for $CONFIG_ID; apply runs the enrollment walkthrough."
    fi
    return
  fi
  local have
  have="$(cat "$SIDECAR")"
  if [ "$have" != "$DESIRED_SIDECAR" ]; then
    echo "managed tunnel settings differ from the catalog (have $have; want $DESIRED_SIDECAR); apply updates the peer settings."
    return
  fi
  if [ ! -f "$KEY_RECORD" ]; then
    echo "the client public key is not recorded yet; apply records it (not a secret) so a later key change is reported."
    return
  fi
  local unreadable
  unreadable="$(wg_support_unreadable)"
  if [ -n "$unreadable" ]; then
    echo "$unreadable"
    return
  fi
  if [ "$(wg_compare_managed "$DESIRED_PLIST" "$PLIST")" != same ] || ! cmp -s "$BUNDLED_WRAPPER" "$WRAPPER"; then
    echo "the boot LaunchDaemon $LABEL is not installed or is out of date."
    return
  fi
  if ! wg_job_loaded "$LABEL"; then
    echo "the boot LaunchDaemon $LABEL is installed but not loaded."
  fi
}

# The key the running tunnel uses, from the root switch daemon's snapshot
# (verify never reads the key file). Empty when no snapshot names this tunnel.
live_client_key() {
  [ -r "$PEER_STATE" ] || return 0
  grep -q "\"tunnel\":\"$TUNNEL\"" "$PEER_STATE" 2>/dev/null || return 0
  sed -n 's/.*"public_key":"\([A-Za-z0-9+/]\{43\}=\)".*/\1/p' "$PEER_STATE" | head -n 1
}

key_changed() {  # key_changed CURRENT SOURCE: drift when it differs from the record
  local recorded
  recorded="$(cat "$KEY_RECORD" 2>/dev/null || true)"
  [ -n "$1" ] && [ -n "$recorded" ] && [ "$1" != "$recorded" ] || return 0
  conflict "the $TUNNEL client public key changed: $recorded was recorded at install, $2 now has $1. The server only answers the key it lists; register the new key on the server and accept it with: sudo rm $KEY_RECORD (or restore the original configuration)."
}

check_paths
if [ ! -f "$CONFIG" ] && [ -f "$KEY_RECORD" ]; then
  conflict "$CONFIG is missing but a client public key is recorded at $KEY_RECORD; a new enrollment would change the key. Restore the configuration, or remove the record to enroll a new key."
fi
LIVE_KEY="$(live_client_key)"
key_changed "$LIVE_KEY" "the running tunnel"
PENDING="$(pending_state)"
if [ "$MODE" = verify ]; then
  [ -z "$PENDING" ] || { echo "Missing: $PENDING" >&2; exit 4; }
  if [ -n "$LIVE_KEY" ]; then
    KEY_NOTE="client key ${LIVE_KEY:0:8}... matches the one recorded at install"
  else
    KEY_NOTE="client key not yet reported by the endpoint-switch daemon"
  fi
  echo "Verified $TUNNEL tunnel: managed settings match, the boot LaunchDaemon is loaded, $KEY_NOTE (private key not read)."
  exit 0
fi
[ -n "$PENDING" ] || { echo "Verified $TUNNEL tunnel; nothing to change."; exit 0; }

command -v wg >/dev/null 2>&1 && command -v wg-quick >/dev/null 2>&1 || unresolved "install wireguard-tools first."
IFS=, read -r -a IPS <<< "$ALLOWED_IPS"
for ip in "${IPS[@]}"; do [[ "$ip" =~ $CIDR ]] || unresolved "invalid AllowedIPs value in the catalog."; done
WG_BIN="$(command -v wg)"
WG_QUICK_BIN="$(command -v wg-quick)"
WG_TOOLS_PATH="$(dirname "$WG_BIN"):/usr/bin:/bin:/usr/sbin:/sbin"

WORK="$(mktemp -d "${TMPDIR:-/tmp}/mcfg-wireguard.XXXXXX")"
cleanup() { rm -rf "$WORK"; unset PRIVATE_KEY SERVER_PUBLIC_KEY 2>/dev/null || true; }
trap cleanup EXIT HUP INT TERM

read_server_key() {
  command -v op >/dev/null 2>&1 || unresolved "1Password CLI is unavailable."
  SERVER_PUBLIC_KEY="$(op read "op://${VAULT}/${ITEM}/${FIELD}")" || unresolved "could not retrieve the server public key."
  [[ "$SERVER_PUBLIC_KEY" =~ $KEY ]] || unresolved "1Password value is not a valid WireGuard public key."
}

# Read `Key = value` from an [Interface]/[Peer] file (as root when needed).
conf_value() {
  local file="$1" key="$2" reader=(cat)
  [ -r "$file" ] || reader=(wg_root cat)
  "${reader[@]}" "$file" | awk -v key="$key" -F'[[:space:]]*=[[:space:]]*' \
    '$1 == key { sub(/^[^=]*=[[:space:]]*/, ""); print; exit }'
}

write_managed_config() {
  # $PRIVATE_KEY, $ADDRESS and $SERVER_PUBLIC_KEY are set by the caller.
  [[ "$PRIVATE_KEY" =~ $KEY ]] || unresolved "the client private key is not a valid WireGuard key."
  [[ "$ADDRESS" =~ $CIDR ]] || unresolved "the client address must be IPv4 CIDR notation."
  printf '[Interface]\nPrivateKey = %s\nAddress = %s\n\n[Peer]\nPublicKey = %s\nEndpoint = %s:%s\nAllowedIPs = %s\nPersistentKeepalive = %s\n' \
    "$PRIVATE_KEY" "$ADDRESS" "$SERVER_PUBLIC_KEY" "$ENDPOINT_HOST" "$ENDPOINT_PORT" "$ALLOWED_IPS" "$KEEPALIVE" \
    > "$WORK/config"
  printf '%s\n' "$DESIRED_SIDECAR" > "$WORK/sidecar"
  wg_install_dir "$WG_ETC" 755
  wg_install_file "$WORK/config" "$CONFIG" 600
  wg_install_file "$WORK/sidecar" "$SIDECAR" 644
  rm -f "$WORK/config"
}

# Non-root liveness: wg-quick keeps /var/run/wireguard root-only, so look at
# the route to the first AllowedIPs network instead (it uses a utun when up).
tunnel_up() {
  local network="${IPS[0]%/*}"
  local probe="${network%.*}.$(( ${network##*.} + 1 ))"
  route -n get "$probe" 2>/dev/null | awk '/interface:/{print $2; exit}' | grep -q '^utun'
}

RESTART=0
if [ ! -f "$CONFIG" ] && [ -f "$LEGACY_CONFIG" ]; then
  read -r -p "Migrate $LEGACY_CONFIG to $CONFIG with the cataloged endpoint ($ENDPOINT_HOST:$ENDPOINT_PORT) and AllowedIPs ($ALLOWED_IPS)? It keeps the existing key and address. [y/N] " ANSWER
  case "$ANSWER" in y|Y|yes|YES) ;; *) echo "Legacy tunnel configuration left in place; nothing changed." >&2; exit 4 ;; esac
  PRIVATE_KEY="$(conf_value "$LEGACY_CONFIG" PrivateKey)"
  ADDRESS="$(conf_value "$LEGACY_CONFIG" Address)"
  read_server_key
  write_managed_config
  MIGRATED="$LEGACY_CONFIG.migrated-$(date +%Y%m%d%H%M%S)"
  mv "$LEGACY_CONFIG" "$MIGRATED"
  echo "Migrated the tunnel to $CONFIG; the old file is kept as $MIGRATED."
elif [ ! -f "$CONFIG" ]; then
  read_server_key
  PRIVATE_KEY="$(wg genkey)" || unresolved "could not generate a client key."
  printf '\nRegister this client public key on the WireGuard server:\n%s\n' "$(printf '%s' "$PRIVATE_KEY" | wg pubkey)"
  read -r -p "Enter this client's assigned tunnel address (CIDR, e.g. 10.8.0.22/32): " ADDRESS
  write_managed_config
  echo "Saved the tunnel configuration at $CONFIG."
elif [ "$(cat "$SIDECAR")" != "$DESIRED_SIDECAR" ]; then
  PRIVATE_KEY="$(conf_value "$CONFIG" PrivateKey)"
  ADDRESS="$(conf_value "$CONFIG" Address)"
  SERVER_PUBLIC_KEY="$(conf_value "$CONFIG" PublicKey)"
  [[ "$SERVER_PUBLIC_KEY" =~ $KEY ]] || read_server_key
  write_managed_config
  echo "Updated the $TUNNEL peer settings (endpoint, AllowedIPs, keepalive); key and address unchanged."
  RESTART=1
fi
unset PRIVATE_KEY SERVER_PUBLIC_KEY

# Record the client public key once, or confirm the configuration still uses it.
PRIVATE_KEY="$(conf_value "$CONFIG" PrivateKey)"
CLIENT_KEY="$(printf '%s' "$PRIVATE_KEY" | wg pubkey 2>/dev/null || true)"
unset PRIVATE_KEY
[[ "$CLIENT_KEY" =~ $KEY ]] || unresolved "could not derive the client public key from $CONFIG."
if [ -f "$KEY_RECORD" ]; then
  key_changed "$CLIENT_KEY" "$CONFIG"
else
  printf '%s\n' "$CLIENT_KEY" > "$WORK/client-key"
  wg_install_file "$WORK/client-key" "$KEY_RECORD" 644
  echo "Recorded the $TUNNEL client public key $CLIENT_KEY; the server's peer entry must list exactly this key."
fi

# Boot persistence. Activation needs the server to know this client's key.
if [ -n "$(wg_support_unreadable)" ] || [ "$(wg_compare_managed "$DESIRED_PLIST" "$PLIST")" != same ] \
    || ! cmp -s "$BUNDLED_WRAPPER" "$WRAPPER" || ! wg_job_loaded "$LABEL"; then
  if ! tunnel_up; then
    read -r -p "Confirm the server has registered this client's public key. Bring $TUNNEL up now and at every boot? [y/N] " CONFIRM
    case "$CONFIRM" in y|Y|yes|YES) ;; *) echo "Tunnel saved but not activated; rerun --apply after registering the key." >&2; exit 4 ;; esac
  fi
  printf '%s\n' "$DESIRED_PLIST" > "$WORK/plist"
  wg_install_dir "$WG_SUPPORT" 755
  wg_install_file "$BUNDLED_WRAPPER" "$WRAPPER" 755
  wg_install_file "$WORK/plist" "$PLIST" 644
  if [ "$RESTART" -eq 1 ] && tunnel_up; then
    wg_root env "PATH=$WG_TOOLS_PATH" "$WG_QUICK_BIN" down "$CONFIG" || true
  fi
  wg_reload_job "$LABEL" "$PLIST" || unresolved "launchctl could not load $LABEL."
elif [ "$RESTART" -eq 1 ] && tunnel_up; then
  wg_root env "PATH=$WG_TOOLS_PATH" "$WG_QUICK_BIN" down "$CONFIG" || true
  wg_root launchctl kickstart -k "system/$LABEL" || unresolved "could not restart $LABEL."
fi

for _ in 1 2 3 4 5 6 7 8 9 10; do tunnel_up && break; sleep 2; done
tunnel_up || unresolved "$TUNNEL did not come up; inspect: sudo wg-quick up $CONFIG"
echo "$TUNNEL is up and its boot LaunchDaemon is loaded."
