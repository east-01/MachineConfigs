#!/bin/bash
set -euo pipefail
umask 077

MODE="${1:?}"
CONFIG_ID="${2:?}"
SERVER="${3:?}"
SHARE="${4:?}"
VAULT="${5:?}"
ITEM="${6:?}"
USERNAME_FIELD="${7:?}"
PASSWORD_FIELD="${8:?}"
TUNNEL_NAME="${9:?}"
SERVICE="com.machineconfigs.smb.${CONFIG_ID//[^A-Za-z0-9.-]/_}"
LABEL="com.machineconfigs.smb.${CONFIG_ID//[^A-Za-z0-9.-]/_}"
AGENT_DIR="$HOME/Library/LaunchAgents"
AGENT="$AGENT_DIR/$LABEL.plist"
URL="smb://$SERVER/$SHARE"
MOUNT="/Volumes/$SHARE"

# Exit-code contract: 0 converged, 4 missing (apply would fix),
# 5 drift/conflict (apply refuses; review manually).
case "$MODE" in apply|verify) ;; *) echo "Unsupported SMB consumer mode." >&2; exit 2 ;; esac
command -v security >/dev/null 2>&1 || { echo "Unresolved: macOS Keychain tools are unavailable." >&2; exit 4; }

agent_state() {
  # 0 managed agent present, 4 absent, 5 occupied by something else.
  [ -e "$AGENT" ] || [ -L "$AGENT" ] || return 4
  [ -f "$AGENT" ] && [ ! -L "$AGENT" ] || return 5
  [ "$(/usr/libexec/PlistBuddy -c 'Print :Label' "$AGENT" 2>/dev/null || true)" = "$LABEL" ] || return 5
  return 0
}

if [ "$MODE" = verify ]; then
  # Readiness is a separate plan node, so verify reports local state only and
  # never touches the network or the credential value.
  STATE=0; agent_state || STATE=$?
  [ "$STATE" -ne 5 ] || { echo "Drift: $AGENT exists but is not the MachineConfigs agent; review it manually." >&2; exit 5; }
  /usr/bin/security find-internet-password -s "$SERVER" -p "/$SHARE" >/dev/null 2>&1 || {
    echo "Missing: no Keychain credential for $URL." >&2; exit 4; }
  [ "$STATE" -eq 0 ] || { echo "Missing: login reconnect LaunchAgent is not installed." >&2; exit 4; }
  if /sbin/mount | /usr/bin/grep -Fq " on $MOUNT ("; then
    echo "Verified Keychain credential and login reconnect for $CONFIG_ID; mounted at $MOUNT."
  else
    echo "Verified Keychain credential and login reconnect for $CONFIG_ID; not currently mounted."
  fi
  exit 0
fi

# Live gate immediately before any secret retrieval or mutation.
if ! /bin/bash "$(dirname "$0")/wireguard-smb-readiness.sh" "$TUNNEL_NAME" "$SERVER" 445; then
  echo "Unresolved: WireGuard tunnel or SMB path readiness check failed; credentials were not retrieved." >&2
  exit 4
fi

command -v op >/dev/null 2>&1 || { echo "Unresolved: 1Password CLI (op) is not installed." >&2; exit 4; }
command -v swift >/dev/null 2>&1 || { echo "Unresolved: Swift is unavailable for secure Keychain access." >&2; exit 4; }

if [ -e "$AGENT" ]; then
  [ -f "$AGENT" ] && [ ! -L "$AGENT" ] || {
    echo "Refusing non-regular LaunchAgent destination: $AGENT" >&2; exit 5;
  }
  EXISTING_LABEL="$(/usr/libexec/PlistBuddy -c 'Print :Label' "$AGENT" 2>/dev/null || true)"
  [ "$EXISTING_LABEL" = "$LABEL" ] || {
    echo "Unresolved: a user-owned LaunchAgent already occupies $AGENT; review it manually." >&2; exit 5;
  }
fi

USERNAME="$(op read "op://${VAULT}/${ITEM}/${USERNAME_FIELD}")" || {
  echo "Unresolved: could not retrieve the SMB username from 1Password." >&2; exit 4;
}
PASSWORD="$(op read "op://${VAULT}/${ITEM}/${PASSWORD_FIELD}")" || {
  unset USERNAME; echo "Unresolved: could not retrieve the SMB password from 1Password." >&2; exit 4;
}
[ -n "$USERNAME" ] && [ -n "$PASSWORD" ] || {
  unset USERNAME PASSWORD; echo "Unresolved: SMB credential fields are empty." >&2; exit 4;
}

HELPER="$(cd "$(dirname "$0")" && pwd)/smb-keychain.swift"
printf '%s' "$PASSWORD" | /usr/bin/swift "$HELPER" store "$SERVER" "$SHARE" "$USERNAME"
unset PASSWORD

mkdir -p "$AGENT_DIR"
[ ! -L "$AGENT_DIR" ] || { unset USERNAME; echo "Refusing symlinked LaunchAgents directory." >&2; exit 5; }
chmod 700 "$AGENT_DIR"
TMP="$(mktemp "$AGENT_DIR/.${LABEL}.XXXXXX")"
trap 'rm -f "$TMP"; unset USERNAME PASSWORD' EXIT
/usr/bin/plutil -create xml1 "$TMP"
/usr/libexec/PlistBuddy -c "Add :Label string $LABEL" "$TMP"
/usr/libexec/PlistBuddy -c 'Add :ProgramArguments array' "$TMP"
/usr/libexec/PlistBuddy -c 'Add :ProgramArguments:0 string /usr/bin/open' "$TMP"
/usr/libexec/PlistBuddy -c "Add :ProgramArguments:1 string $URL" "$TMP"
/usr/libexec/PlistBuddy -c 'Add :RunAtLoad bool true' "$TMP"
/usr/libexec/PlistBuddy -c 'Add :LimitLoadToSessionType string Aqua' "$TMP"
chmod 600 "$TMP"
mv -f "$TMP" "$AGENT"
launchctl unload "$AGENT" >/dev/null 2>&1 || true
launchctl load "$AGENT"

# Finder performs the native SMB connection and consults the user's Keychain.
if ! /usr/bin/open "$URL"; then
  unset USERNAME
  echo "Unresolved: login reconnect was installed, but the initial SMB connection failed." >&2
  exit 4
fi
MOUNTED=0
for _ in $(seq 1 15); do
  if /sbin/mount | /usr/bin/grep -Fq " on $MOUNT ("; then
    MOUNTED=1
    break
  fi
  /bin/sleep 1
done
unset USERNAME
if [ "$MOUNTED" -ne 1 ]; then
  echo "Unresolved: login reconnect is installed, but the share is not mounted at $MOUNT." >&2
  exit 4
fi
echo "Installed SMB Keychain credential and login reconnect for $CONFIG_ID; verify the share in Finder."
