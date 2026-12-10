#!/bin/bash
# macOS Remote Login (the built-in OpenSSH server) for the current user.
#
# Exit-code contract: 0 converged, 2 usage, 3 unsupported, 4 missing (apply
# would fix), 5 drift/conflict (apply refuses; review manually).
#
# verify is read-only and needs no elevation. apply elevates only the
# individual launchctl/dseditgroup operations through sudo.
# The application firewall is never changed: if it blocks all incoming
# connections, that is reported for the operator to decide.
set -u

MODE="${1:?Missing mode}"
CONFIG_ID="${2:?Missing configuration ID}"
LABEL="com.openssh.sshd"
PLIST="/System/Library/LaunchDaemons/ssh.plist"
ACCESS_GROUP="com.apple.access_ssh"
SOCKETFILTERFW="/usr/libexec/ApplicationFirewall/socketfilterfw"

case "$MODE" in apply|verify) ;; *) echo "Unsupported remote login mode." >&2; exit 2 ;; esac
[ "$(uname -s)" = Darwin ] || { echo "Remote Login consumer requires macOS." >&2; exit 3; }
[ "$(id -u)" -ne 0 ] || { echo "Run as the user who should log in remotely, not as root." >&2; exit 2; }
USER_NAME="$(id -un)"

listening() { /usr/bin/nc -z -G 2 127.0.0.1 22 >/dev/null 2>&1; }

service_disabled() {
  /bin/launchctl print-disabled system 2>/dev/null \
    | /usr/bin/grep -Eq "\"$LABEL\" => (disabled|true)"
}

# Succeeds when SSH access is unrestricted (no access group) or includes the user.
user_allowed() {
  /usr/sbin/dseditgroup -o read "$ACCESS_GROUP" >/dev/null 2>&1 || return 0
  /usr/sbin/dseditgroup -o checkmember -m "$USER_NAME" "$ACCESS_GROUP" >/dev/null 2>&1
}

# Succeeds only when the firewall is confirmed to block all incoming connections.
blocks_all_incoming() {
  [ -x "$SOCKETFILTERFW" ] || return 1
  STATE="$("$SOCKETFILTERFW" --getblockall 2>/dev/null || true)"
  printf '%s' "$STATE" | /usr/bin/grep -qi 'disabled' && return 1
  printf '%s' "$STATE" | /usr/bin/grep -qi 'enabled'
}

FIREWALL_MESSAGE="Drift: Remote Login is on, but the macOS firewall blocks all incoming connections, so SSH is unreachable from the network. Turn off 'Block all incoming connections' in System Settings > Network > Firewall > Options (not changed automatically)."

if [ "$MODE" = verify ]; then
  if ! listening; then
    if service_disabled; then
      echo "Missing: Remote Login (sshd) is turned off." >&2
    else
      echo "Missing: nothing is accepting SSH connections on TCP 22." >&2
    fi
    exit 4
  fi
  user_allowed || {
    echo "Missing: Remote Login is restricted to $ACCESS_GROUP, which does not include $USER_NAME." >&2
    exit 4
  }
  if blocks_all_incoming; then echo "$FIREWALL_MESSAGE" >&2; exit 5; fi
  echo "Verified Remote Login: sshd accepts connections on TCP 22 and $USER_NAME is allowed."
  exit 0
fi

if ! listening; then
  echo "Turning on Remote Login (sshd). sudo may ask for your password."
  sudo /bin/launchctl enable "system/$LABEL" || {
    echo "Unresolved: could not enable $LABEL." >&2; exit 4; }
  # bootstrap fails harmlessly when launchd already has the service loaded.
  sudo /bin/launchctl bootstrap system "$PLIST" >/dev/null 2>&1 || true
  for _ in 1 2 3 4 5; do listening && break; /bin/sleep 1; done
  listening || {
    echo "Unresolved: sshd is still not accepting connections. Turn on System Settings > General > Sharing > Remote Login, then rerun --audit." >&2
    exit 4
  }
fi
if ! user_allowed; then
  echo "Adding $USER_NAME to $ACCESS_GROUP so Remote Login accepts this account."
  sudo /usr/sbin/dseditgroup -o edit -a "$USER_NAME" -t user "$ACCESS_GROUP" || {
    echo "Unresolved: could not add $USER_NAME to $ACCESS_GROUP." >&2; exit 4; }
fi
if blocks_all_incoming; then echo "$FIREWALL_MESSAGE" >&2; exit 5; fi
echo "Remote Login is on for $USER_NAME. Connect with: ssh $USER_NAME@$(/usr/sbin/scutil --get LocalHostName 2>/dev/null || hostname -s).local"
