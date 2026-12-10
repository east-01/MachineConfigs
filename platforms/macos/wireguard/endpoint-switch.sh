#!/bin/bash
# Select the runtime endpoint of a running WireGuard tunnel (macOS).
# Run as root by the com.machineconfigs.wireguard-endpoint-switch LaunchDaemon
# on network changes, at load and every minute. Ported from the Windows
# Set-WireGuardEndpoint.ps1 (see docs/specs/wireguard-endpoint-switching.md).
#
#  - Resolves the endpoint host against the DNS servers of the physical uplink
#    (never the system cache or a resolver reachable only through the tunnel).
#    The split-horizon LAN answer selects the direct endpoint; anything else
#    selects the relay. A failed LAN ping is a hint to prefer the relay.
#  - Changes only the runtime endpoint (`wg set ... endpoint`), never the
#    configuration file, keys, AllowedIPs or DNS.
#  - Verifies a switch by a newer handshake, or a successful probe together
#    with increases in both transfer counters; falls back to the relay.
#  - --diagnostic reports the selection and writes nothing.
# Exit codes: 0 done or nothing to do, 1 failed, 2 tunnel not running.
# Compatible with macOS /bin/bash 3.2.
set -u
export PATH="${MCFG_SWITCH_PATH:-/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin}"

DIAGNOSTIC=0
if [ "${1:-}" = --diagnostic ]; then DIAGNOSTIC=1; shift; fi
[ "$#" -eq 8 ] || { echo "Usage: endpoint-switch.sh [--diagnostic] TUNNEL HOST PORT LAN RELAY PROBE COOLDOWN VERIFY" >&2; exit 2; }
TUNNEL="$1"; HOST="$2"; PORT="$3"; LAN="$4"; RELAY="$5"; PROBE="$6"; COOLDOWN="$7"; VERIFY="$8"
case "$TUNNEL" in *[!A-Za-z0-9_=+.-]*|'') echo "Invalid tunnel name." >&2; exit 2 ;; esac

# MCFG_TEST_ROOT exists only for the test suite (see lib.sh).
PREFIX="${MCFG_TEST_ROOT:-}"
RUN_DIR="$PREFIX/var/run/wireguard"
STATE="$PREFIX/Library/Application Support/MachineConfigs/wireguard/state"
LOG_DIR="$PREFIX/Library/Logs/MachineConfigs"
LOG="$LOG_DIR/wireguard-endpoint-switch.log"
STABILIZE="${MCFG_SWITCH_STABILIZE:-3}"
SLEEP_STEP="${MCFG_SWITCH_SLEEP:-2}"

json_escape() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
redact() { printf '%s' "$1" | sed -E 's#(^|[^A-Za-z0-9+/])[A-Za-z0-9+/]{43}=#\1[public key omitted]#g'; }

write_file() {  # atomic replace of a small world-readable state file
  local path="$1" content="$2" temporary
  temporary="$(mktemp "$path.XXXXXX")" || return 1
  printf '%s\n' "$content" > "$temporary" && chmod 644 "$temporary" && mv -f "$temporary" "$path"
}

result() {  # result LEVEL MESSAGE: print, and (unless diagnostic) log and save status
  local level="$1" message="$2" line
  line="$(date '+%Y-%m-%d %H:%M:%S') [$level] $message"
  printf '%s\n' "$line"
  [ "$DIAGNOSTIC" -eq 1 ] && return 0
  mkdir -p "$LOG_DIR" "$STATE" 2>/dev/null || true
  if [ -f "$LOG" ] && [ "$(wc -c < "$LOG" | tr -d ' ')" -gt 1048576 ]; then mv -f "$LOG" "$LOG.1"; fi
  printf '%s\n' "$line" >> "$LOG" 2>/dev/null || true
  write_file "$STATE/last-status.json" "$(printf '{"timestamp":"%s","epoch":%s,"level":"%s","message":"%s"}' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(date +%s)" "$level" "$(json_escape "$(redact "$message")")")" || true
}

peer_field() {  # peer_field SUBCOMMAND: value for $PEER from `wg show $IFACE SUBCOMMAND`
  wg show "$IFACE" "$1" 2>/dev/null | awk -F'\t' -v peer="$PEER" '$1 == peer { $1 = ""; sub(/^[ \t]+/, ""); print; exit }'
}

read_peer() {
  ENDPOINT="$(peer_field endpoints)"; [ "$ENDPOINT" = "(none)" ] && ENDPOINT=""
  HANDSHAKE="$(peer_field latest-handshakes)"; HANDSHAKE="${HANDSHAKE:-0}"
  local transfer; transfer="$(peer_field transfer)"
  RECEIVED="$(printf '%s' "$transfer" | awk '{print $1+0}')"; SENT="$(printf '%s' "$transfer" | awk '{print $2+0}')"
}

save_peer_state() {  # snapshot for non-root checks (the interface public key only; never a private key)
  [ "$DIAGNOSTIC" -eq 1 ] && return 0
  mkdir -p "$STATE" 2>/dev/null || true
  local public_key
  public_key="$(wg show "$IFACE" public-key 2>/dev/null || true)"
  [[ "$public_key" =~ ^[A-Za-z0-9+/]{43}=$ ]] || public_key=""
  write_file "$STATE/peer-state.json" "$(printf '{"written_at":%s,"tunnel":"%s","interface":"%s","public_key":"%s","endpoint":"%s","latest_handshake":%s,"received_bytes":%s,"sent_bytes":%s}' \
    "$(date +%s)" "$TUNNEL" "$IFACE" "$public_key" "$ENDPOINT" "$HANDSHAKE" "$RECEIVED" "$SENT")" || true
}

ping_once() { ping -c 1 -t 2 "$1" >/dev/null 2>&1; }

uplink_dns_servers() {
  local uplink="$1"
  # Resolvers scoped to the uplink interface, in scutil's order.
  scutil --dns 2>/dev/null | awk -v ifname="$uplink" '
    /^resolver #/ { flush(); servers = ""; scoped = 0; next }
    /nameserver\[[0-9]+\]/ { servers = servers " " $3; next }
    /if_index/ && index($0, "(" ifname ")") { scoped = 1; next }
    function flush() { if (scoped && servers != "") print servers; servers = ""; scoped = 0 }
    END { flush() }' | tr ' ' '\n' | awk 'NF && !seen[$0]++'
  ipconfig getoption "$uplink" domain_name_server 2>/dev/null
}

resolve_endpoint() {
  local uplink servers server answers attempt
  uplink="$(route -n get default 2>/dev/null | awk '/interface:/{print $2; exit}')"
  case "$uplink" in ''|utun*) DNS_ERROR="No physical default route; refusing to use a tunnel-dependent resolver"; return 1 ;; esac
  servers="$(uplink_dns_servers "$uplink" | awk 'NF && !seen[$0]++')"
  [ -n "$servers" ] || { DNS_ERROR="No DNS server is configured on uplink $uplink"; return 1; }
  DNS_SERVERS="$(printf '%s' "$servers" | tr '\n' ',' | sed 's/,$//')"
  for attempt in 1 2 3; do
    for server in $servers; do
      answers="$(dig +short +time=2 +tries=1 "@$server" "$HOST" A 2>/dev/null | grep -E '^[0-9]+(\.[0-9]+){3}$' | sort -u)"
      if [ -n "$answers" ]; then RESOLVED="$(printf '%s' "$answers" | tr '\n' ',' | sed 's/,$//')"; return 0; fi
    done
    [ "$attempt" -lt 3 ] && sleep "$SLEEP_STEP"
  done
  DNS_ERROR="No uplink DNS server ($DNS_SERVERS) returned an IPv4 answer for '$HOST'"
  return 1
}

verified_after_switch() {  # newer handshake, or probe success plus both counters rising
  local base_handshake="$1" base_received="$2" base_sent="$3" deadline probe_ok
  deadline=$(( $(date +%s) + VERIFY ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    probe_ok=0; ping_once "$PROBE" && probe_ok=1
    sleep "$SLEEP_STEP"
    read_peer
    if [ "$HANDSHAKE" -gt "$base_handshake" ]; then
      result INFO "Verification observed a new WireGuard handshake (epoch $HANDSHAKE)."; return 0
    fi
    if [ "$probe_ok" -eq 1 ] && [ "$RECEIVED" -gt "$base_received" ] && [ "$SENT" -gt "$base_sent" ]; then
      result INFO "Verification observed a successful probe and increases in both transfer counters (received=$RECEIVED, sent=$SENT)."; return 0
    fi
  done
  return 1
}

[ "$STABILIZE" -gt 0 ] 2>/dev/null && sleep "$STABILIZE"

IFACE="$(cat "$RUN_DIR/$TUNNEL.name" 2>/dev/null || true)"
if [ -z "$IFACE" ] || ! wg show "$IFACE" >/dev/null 2>&1; then
  result WARN "Tunnel $TUNNEL is not running; no action taken."
  exit 2
fi
PEERS="$(wg show "$IFACE" peers 2>/dev/null | awk 'NF')"
if [ "$(printf '%s\n' "$PEERS" | awk 'NF' | wc -l | tr -d ' ')" -ne 1 ]; then
  result ERROR "Tunnel $TUNNEL has $(printf '%s\n' "$PEERS" | awk 'NF' | wc -l | tr -d ' ') peers; exactly one is supported."
  exit 1
fi
PEER="$PEERS"
read_peer
save_peer_state

DNS_SERVERS=""; RESOLVED=""; DNS_ERROR=""
if ! resolve_endpoint; then
  result ERROR "$DNS_ERROR; no endpoint change made."
  exit 1
fi

LAN_ANSWER=0
case ",$RESOLVED," in *",$LAN,"*) LAN_ANSWER=1 ;; esac
SELECTED="$RELAY"; [ "$LAN_ANSWER" -eq 1 ] && SELECTED="$LAN"
LAN_PING=false; ping_once "$LAN" && LAN_PING=true
PROBE_PING=false; ping_once "$PROBE" && PROBE_PING=true
if [ "$LAN_ANSWER" -eq 1 ] && [ "$LAN_PING" = false ]; then
  result WARN "DNS indicates the home LAN, but the LAN reachability hint failed; selecting the relay. ICMP is only a hint, not WireGuard verification."
  SELECTED="$RELAY"
fi
DESIRED="$SELECTED:$PORT"
AGE=""; [ "$HANDSHAKE" -gt 0 ] && AGE=$(( $(date +%s) - HANDSHAKE ))
result INFO "Interface=$IFACE; Peer=$PEER; CurrentEndpoint=${ENDPOINT:-none}; DNS=$RESOLVED via $DNS_SERVERS; SelectedEndpoint=$DESIRED; LanPing=$LAN_PING; ProbePing=$PROBE_PING; HandshakeAgeSeconds=$AGE; Transfer=$RECEIVED $SENT"

if [ "$ENDPOINT" = "$DESIRED" ]; then
  result INFO "Endpoint already matches selected endpoint $DESIRED; no update required."
  exit 0
fi
if [ "$DIAGNOSTIC" -eq 1 ]; then
  result INFO "Diagnostic only: would set the peer endpoint to $DESIRED."
  exit 0
fi

COOLDOWN_FILE="$STATE/last-switch"
if [ "$COOLDOWN" -gt 0 ] && [ -f "$COOLDOWN_FILE" ]; then
  LAST="$(cat "$COOLDOWN_FILE" 2>/dev/null)"; NOW="$(date +%s)"
  case "$LAST" in ''|*[!0-9]*) ;; *)
    if [ "$NOW" -ge "$LAST" ] && [ $((NOW - LAST)) -lt "$COOLDOWN" ]; then
      result WARN "Endpoint differs, but the ${COOLDOWN}-second switch cooldown is active; retrying on the next run."
      exit 0
    fi ;;
  esac
fi

CANDIDATES="$DESIRED"
[ "$SELECTED" = "$LAN" ] && CANDIDATES="$DESIRED $RELAY:$PORT"
START_ENDPOINT="$ENDPOINT"
BASE_HANDSHAKE="$HANDSHAKE"; BASE_RECEIVED="$RECEIVED"; BASE_SENT="$SENT"
for CANDIDATE in $CANDIDATES; do
  if ! wg set "$IFACE" peer "$PEER" endpoint "$CANDIDATE" 2>/dev/null; then
    result ERROR "wg set endpoint $CANDIDATE failed."
    continue
  fi
  write_file "$COOLDOWN_FILE" "$(date +%s)" || result WARN "Could not persist the switch cooldown marker."
  result INFO "Set runtime endpoint to $CANDIDATE; verifying WireGuard connectivity."
  if verified_after_switch "$BASE_HANDSHAKE" "$BASE_RECEIVED" "$BASE_SENT"; then
    result INFO "Verified WireGuard connectivity via $CANDIDATE."
    save_peer_state
    if [ "$CANDIDATE" != "$START_ENDPOINT" ]; then
      LABEL_TEXT="relay"; [ "$CANDIDATE" = "$LAN:$PORT" ] && LABEL_TEXT="direct LAN"
      write_file "$STATE/last-verified-switch.json" "$(printf '{"timestamp":"%s","tunnel":"%s","endpoint":"%s","path":"%s"}' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$TUNNEL" "$CANDIDATE" "$LABEL_TEXT")" || true
    fi
    exit 0
  fi
  result WARN "No fresh handshake or verified probe/transfer-counter change observed via $CANDIDATE."
  read_peer
  BASE_HANDSHAKE="$HANDSHAKE"; BASE_RECEIVED="$RECEIVED"; BASE_SENT="$SENT"
done
save_peer_state
result ERROR "All endpoint candidates ($CANDIDATES) failed connectivity verification; the last runtime endpoint stays active for a later retry."
exit 1
