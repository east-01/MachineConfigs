#!/bin/bash
set -eu
umask 077

MODE="${1:?}"
CONFIG_ID="${2:?}"
SOURCE_TYPE="${3:?}"
VAULT="${4:?}"
ITEM="${5:?}"
SECTION="${6:-}"
FIELD_OR_ATTACHMENT="${7:?}"
SSH_DIR="${HOME}/.ssh"
DESTINATION="${SSH_DIR}/authorized_keys"

# Exit-code contract: 0 converged, 4 missing (apply would fix),
# 5 drift/conflict (apply refuses; review manually).
# Verify is local-only: it never reads 1Password, so it cannot prove the file
# holds every key in the vault item. The runner re-applies (an idempotent
# merge) on every --apply to pick up added keys.
if [ "$MODE" = verify ]; then
  if [ -L "$SSH_DIR" ] || [ -L "$DESTINATION" ] || { [ -e "$DESTINATION" ] && [ ! -f "$DESTINATION" ]; }; then
    echo "Drift: ~/.ssh or ~/.ssh/authorized_keys is a symlink or not a regular file." >&2
    exit 5
  fi
  [ -f "$DESTINATION" ] || { echo "Missing: ~/.ssh/authorized_keys does not exist." >&2; exit 4; }
  [ "$(stat -f '%Lp' "$DESTINATION")" = 600 ] || {
    echo "Missing: ~/.ssh/authorized_keys permissions are not 0600." >&2; exit 4; }
  echo "Verified $CONFIG_ID file and permissions (vault contents not compared)."
  exit 0
fi

case "$SOURCE_TYPE" in
  onepassword-field|onepassword-attachment) ;;
  *) echo "Unsupported 1Password source type for $CONFIG_ID." >&2; exit 2 ;;
esac
command -v op >/dev/null 2>&1 || {
  echo "Unresolved: 1Password CLI (op) is not installed." >&2
  exit 4
}
command -v ssh-keygen >/dev/null 2>&1 || {
  echo "Unresolved: ssh-keygen is unavailable." >&2
  exit 4
}

mkdir -p "$SSH_DIR"
[ ! -L "$SSH_DIR" ] || { echo "Refusing symlinked ~/.ssh directory." >&2; exit 5; }
chmod 700 "$SSH_DIR"
TEMP="$(mktemp "${TMPDIR:-/tmp}/mcfg-authorized-keys.XXXXXX")"
MERGED="$(mktemp "$SSH_DIR/.authorized_keys.XXXXXX")"
DEDUP="${MERGED}.dedup"
cleanup() { rm -f "$TEMP" "$MERGED" "$DEDUP"; }
trap cleanup EXIT HUP INT TERM

REF="op://${VAULT}/${ITEM}"
[ -z "$SECTION" ] || REF="${REF}/${SECTION}"
REF="${REF}/${FIELD_OR_ATTACHMENT}"
if ! op read --force --file-mode 600 --out-file "$TEMP" "$REF" >/dev/null; then
  echo "Unresolved: could not retrieve 1Password data for $CONFIG_ID; check sign-in and item access." >&2
  exit 4
fi
[ -s "$TEMP" ] || { echo "Unresolved: retrieved authorized_keys data is empty." >&2; exit 4; }
if ! awk '
  /^[[:space:]]*($|#)/ { next }
  $1 !~ /^(ssh-|ecdsa-|sk-)/ { exit 1 }
  END { if (NR == 0) exit 1 }
' "$TEMP"; then
  echo "Unresolved: input must contain authorized_keys public-key lines, not known_hosts records." >&2
  exit 4
fi
if ! ssh-keygen -lf "$TEMP" >/dev/null 2>&1; then
  echo "Unresolved: retrieved data is not valid authorized_keys public-key data." >&2
  exit 4
fi

if [ -L "$DESTINATION" ]; then
  echo "Refusing to replace symlinked ~/.ssh/authorized_keys." >&2
  exit 5
fi
if [ -e "$DESTINATION" ]; then
  [ -f "$DESTINATION" ] || { echo "Refusing non-file ~/.ssh/authorized_keys." >&2; exit 5; }
  cat "$DESTINATION" > "$MERGED"
  if [ -s "$MERGED" ] && [ "$(tail -c 1 "$MERGED" | wc -l | tr -d ' ')" = 0 ]; then
    printf '\n' >> "$MERGED"
  fi
fi
cat "$TEMP" >> "$MERGED"
awk '!seen[$0]++' "$MERGED" > "$DEDUP"
chmod 600 "$DEDUP"
mv -f "$DEDUP" "$DESTINATION"
echo "Installed $CONFIG_ID at ~/.ssh/authorized_keys (contents not displayed)."
