#!/bin/bash
set -eu
umask 077

MODE="${1:?}"
CONFIG_ID="${2:?}"
SOURCE="${3:?}"
SSH_DIR="${HOME}/.ssh"
CONFIG="${SSH_DIR}/config"
FRAGMENT_DIR="${SSH_DIR}/config.d"
FRAGMENT="${FRAGMENT_DIR}/machineconfigs-extended.conf"
BEGIN="# BEGIN MachineConfigs managed SSH include"
INCLUDE="Include ~/.ssh/config.d/*.conf"
END="# END MachineConfigs managed SSH include"

HEADER="# Managed by MachineConfigs; edit the source payload instead."

# Exit-code contract: 0 converged, 4 missing (apply would fix),
# 5 drift/conflict (apply refuses; review manually).
if [ "$MODE" = verify ]; then
  if [ -L "$SSH_DIR" ] || [ -L "$FRAGMENT_DIR" ]; then
    echo "Drift: symlinked SSH configuration directories; review manually." >&2; exit 5
  fi
  if [ -e "$FRAGMENT" ] || [ -L "$FRAGMENT" ]; then
    [ -f "$FRAGMENT" ] && [ ! -L "$FRAGMENT" ] || {
      echo "Drift: $CONFIG_ID fragment is not a regular file." >&2; exit 5; }
    head -n 1 "$FRAGMENT" | grep -Fqx "$HEADER" || {
      echo "Drift: an unmanaged file occupies the $CONFIG_ID fragment path." >&2; exit 5; }
    if [ -f "$SOURCE" ] && ! { echo "$HEADER"; cat "$SOURCE"; } | cmp -s - "$FRAGMENT"; then
      echo "Drift: $CONFIG_ID fragment differs from the bundled source; review and remove it to reinstall." >&2; exit 5
    fi
  fi
  if [ -e "$CONFIG" ] && { [ -L "$CONFIG" ] || [ ! -f "$CONFIG" ]; }; then
    echo "Drift: ~/.ssh/config is not a regular file." >&2; exit 5
  fi
  if [ -f "$CONFIG" ] && ! grep -Fqx "$INCLUDE" "$CONFIG" && grep -Fqx "$BEGIN" "$CONFIG"; then
    echo "Drift: the managed Include block in ~/.ssh/config was modified." >&2; exit 5
  fi
  [ -f "$FRAGMENT" ] || { echo "Missing: $CONFIG_ID fragment is not installed." >&2; exit 4; }
  [ "$(stat -f '%Lp' "$FRAGMENT")" = 600 ] || { echo "Missing: $CONFIG_ID fragment permissions are not 0600." >&2; exit 4; }
  [ -f "$CONFIG" ] && grep -Fqx "$INCLUDE" "$CONFIG" || {
    echo "Missing: ~/.ssh/config does not include the managed fragment." >&2; exit 4; }
  echo "Verified $CONFIG_ID managed SSH config (contents not displayed)."
  exit 0
fi

[ -f "$SOURCE" ] || { echo "Unresolved: SSH config source is missing." >&2; exit 4; }
command -v ssh >/dev/null 2>&1 || { echo "Unresolved: ssh is unavailable." >&2; exit 4; }
mkdir -p "$SSH_DIR" "$FRAGMENT_DIR"
[ ! -L "$SSH_DIR" ] && [ ! -L "$FRAGMENT_DIR" ] || {
  echo "Refusing symlinked SSH configuration directories." >&2
  exit 5
}
chmod 700 "$SSH_DIR" "$FRAGMENT_DIR"

FRAGMENT_TMP="$(mktemp "$FRAGMENT_DIR/.machineconfigs.XXXXXX")"
CONFIG_TMP="$(mktemp "$SSH_DIR/.config.XXXXXX")"
CONFIG_UPDATED="${CONFIG_TMP}.updated"
cleanup() { rm -f "$FRAGMENT_TMP" "$CONFIG_TMP" "$CONFIG_UPDATED"; }
trap cleanup EXIT HUP INT TERM

{
  echo "$HEADER"
  cat "$SOURCE"
} > "$FRAGMENT_TMP"
chmod 600 "$FRAGMENT_TMP"
if [ -e "$FRAGMENT" ]; then
  [ -f "$FRAGMENT" ] && [ ! -L "$FRAGMENT" ] || {
    echo "Refusing non-regular managed SSH config destination." >&2
    exit 5
  }
  head -n 1 "$FRAGMENT" | grep -Fqx "$HEADER" || {
    echo "Refusing to overwrite an unmanaged SSH config fragment." >&2
    exit 5
  }
  cmp -s "$FRAGMENT" "$FRAGMENT_TMP" || {
    echo "Refusing to overwrite a modified managed SSH config fragment." >&2
    exit 5
  }
fi

if [ -e "$CONFIG" ]; then
  [ -f "$CONFIG" ] && [ ! -L "$CONFIG" ] || {
    echo "Refusing non-regular ~/.ssh/config." >&2
    exit 5
  }
  cp -p "$CONFIG" "$CONFIG_TMP"
else
  : > "$CONFIG_TMP"
fi
if ! grep -Fqx "$INCLUDE" "$CONFIG_TMP"; then
  if grep -Fqx "$BEGIN" "$CONFIG_TMP"; then
    echo "Refusing incomplete or conflicting managed SSH include block." >&2
    exit 5
  fi
  {
    printf '%s\n%s\n%s\n' "$BEGIN" "$INCLUDE" "$END"
    [ ! -s "$CONFIG_TMP" ] || printf '\n'
    cat "$CONFIG_TMP"
  } > "$CONFIG_UPDATED"
  mv -f "$CONFIG_UPDATED" "$CONFIG_TMP"
fi
chmod 600 "$CONFIG_TMP"
mv -f "$FRAGMENT_TMP" "$FRAGMENT"
mv -f "$CONFIG_TMP" "$CONFIG"
echo "Installed $CONFIG_ID managed SSH config (contents not displayed)."
