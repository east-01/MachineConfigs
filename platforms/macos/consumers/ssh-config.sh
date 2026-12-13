#!/bin/bash
set -eu
umask 077
. "$(dirname "$0")/../../shared/consumers/managed-files.sh"
MODE="${1:?}"; CONFIG_ID="${2:?}"; SOURCE="${3:?}"
case "$MODE" in verify|apply|replace) ;; *) exit 2 ;; esac
SSH_DIR="$HOME/.ssh"
CONFIG="$SSH_DIR/config"
FRAGMENT_DIR="$SSH_DIR/config.d"
FRAGMENT="$FRAGMENT_DIR/machineconfigs-extended.conf"
BEGIN="# BEGIN MachineConfigs managed SSH include"
INCLUDE="Include ~/.ssh/config.d/*.conf"
END="# END MachineConfigs managed SSH include"
HOOK="$(printf '%s\n%s\n%s' "$BEGIN" "$INCLUDE" "$END")"
mf_directory_safe "$FRAGMENT_DIR" && mf_file_safe "$CONFIG" || exit 5
[ -f "$SOURCE" ] || exit 4
INCLUDED=false
if [ -f "$CONFIG" ]; then
  BC="$(grep -Fc "$BEGIN" "$CONFIG" || true)"
  EC="$(grep -Fc "$END" "$CONFIG" || true)"
  if [ "$BC" != 0 ] || [ "$EC" != 0 ]; then
    BLOCK="$(sed -n "/^${BEGIN}$/,/^${END}$/p" "$CONFIG" | tr -d '\r')"
    [ "$BC" = 1 ] && [ "$EC" = 1 ] && [ "$BLOCK" = "$HOOK" ] || {
      mf_refuse "managed SSH Include block was edited"; exit 5;
    }
    INCLUDED=true
  elif tr -d '\r' < "$CONFIG" | grep -Fqx "$INCLUDE"; then INCLUDED=true
  fi
fi
EXPECTED="$(mktemp "${TMPDIR:-/tmp}/mcfg-ssh.XXXXXX")"
trap 'rm -f "$EXPECTED"' EXIT
{ echo '# Managed by MachineConfigs; edit the source payload instead.'; cat "$SOURCE"; } > "$EXPECTED"
if [ "$MODE" = verify ]; then
  mf_state "$FRAGMENT" "$EXPECTED" || exit $?
  $INCLUDED || { echo "Missing: SSH Include block." >&2; exit 4; }
  exit 0
fi
mf_install "$MODE" "$FRAGMENT" "$EXPECTED" || exit $?
chmod 700 "$SSH_DIR" "$FRAGMENT_DIR"
if ! $INCLUDED; then
  TEMP="$(mktemp "$SSH_DIR/.config.XXXXXX")"
  { printf '%s\n\n' "$HOOK"; [ ! -f "$CONFIG" ] || cat "$CONFIG"; } > "$TEMP"
  chmod 600 "$TEMP"; mv -f "$TEMP" "$CONFIG"
fi
echo "Installed $CONFIG_ID managed SSH config (contents not displayed)."
