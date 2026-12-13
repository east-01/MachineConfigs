#!/bin/bash
set -e
umask 077
# Exit-code contract: 0 converged, 2 usage, 3 unsupported, 4 missing (apply
# would fix), 5 drift/conflict (apply refuses; review manually).

MODE="${1:?Missing mode}"
KIND="${2:?Missing profile snippet kind}"
. "$(dirname "$0")/managed-files.sh"
case "$KIND" in
  bash-profile-snippet|bash-profile-loader) SHELL_ID=bash; EXTENSION=sh ;;
  zsh-profile-snippet|zsh-profile-loader) SHELL_ID=zsh; EXTENSION=zsh ;;
  *) echo "Unsupported macOS profile snippet kind: $KIND" >&2; exit 3 ;;
esac
case "$MODE" in apply|verify|replace|dry-run) ;; *) echo "Unsupported profile snippet mode." >&2; exit 2 ;; esac
TARGET_OS="$(uname -s)"
case "$KIND:$TARGET_OS" in
  bash-profile-*:Darwin|bash-profile-*:Linux|zsh-profile-*:Darwin) ;;
  *) echo "No $KIND consumer is available for $TARGET_OS." >&2; exit 3 ;;
esac

IDS=()
SOURCES=()
ORDERS=()
case "$KIND" in
  *-snippet)
    [ "$#" -eq 4 ] || [ "$#" -eq 5 ] || exit 2
    ID="$3"; SOURCE="$4"
    [[ "$ID" =~ ^[A-Za-z0-9_.-]+$ ]] && [ "$ID" != . ] && [ "$ID" != .. ] || exit 2
    DESTINATION="$HOME/.config/machineconfigs/$SHELL_ID/snippets/$ID.snippet"
    if [ "$MODE" = verify ]; then mf_state "$DESTINATION" "$SOURCE"; exit $?; fi
    [ "$MODE" != dry-run ] || exit 0
    mf_install "$MODE" "$DESTINATION" "$SOURCE"; exit $?
    ;;
esac
while [ "$#" -gt 2 ]; do
  [ "$#" -ge 5 ] || { echo "Incomplete profile snippet selection." >&2; exit 2; }
  ID="$3"
  SOURCE="$4"
  ORDER="$5"
  shift 3
  [[ "$ID" =~ ^[A-Za-z0-9_.-]+$ ]] || { echo "Invalid profile snippet ID." >&2; exit 2; }
  [[ "$ORDER" =~ ^[0-9]+$ ]] || { echo "Invalid profile snippet order for $ID." >&2; exit 2; }
  IDS+=("$ID")
  SOURCES+=("$SOURCE")
  ORDERS+=("$ORDER")
done
[ "$#" -eq 2 ] || { echo "Invalid profile snippet arguments." >&2; exit 2; }
# Insertion sort keeps the loader deterministic even for direct invocations.
for ((I=1; I<${#IDS[@]}; I++)); do
  J="$I"
  while [ "$J" -gt 0 ]; do
    P=$((J-1))
    if [ "$((10#${ORDERS[$P]}))" -lt "$((10#${ORDERS[$J]}))" ]; then break; fi
    if [ "$((10#${ORDERS[$P]}))" -eq "$((10#${ORDERS[$J]}))" ] && [[ "${IDS[$P]}" < "${IDS[$J]}" ]]; then break; fi
    VALUE="${IDS[$P]}"; IDS[$P]="${IDS[$J]}"; IDS[$J]="$VALUE"
    VALUE="${SOURCES[$P]}"; SOURCES[$P]="${SOURCES[$J]}"; SOURCES[$J]="$VALUE"
    VALUE="${ORDERS[$P]}"; ORDERS[$P]="${ORDERS[$J]}"; ORDERS[$J]="$VALUE"
    J="$P"
  done
done

MANAGED_ROOT="$HOME/.config/machineconfigs/$SHELL_ID"
mf_directory_safe "$MANAGED_ROOT" || exit 5
SNIPPETS_DIR="$MANAGED_ROOT/snippets"
LOADER="$MANAGED_ROOT/loader.$EXTENSION"
case "$SHELL_ID" in
  bash)
    PROFILE_FILES=("$HOME/.bashrc" "$HOME/.bash_profile")
    BEGIN="# BEGIN MachineConfigs Bash profile loader"
    END="# END MachineConfigs Bash profile loader"
    HOOK="$(printf '%s\n' "$BEGIN" 'if [[ $- == *i* ]]; then' \
      '  [ -r "$HOME/.config/machineconfigs/bash/loader.sh" ] && . "$HOME/.config/machineconfigs/bash/loader.sh"' \
      'fi' "$END")"
    ;;
  zsh)
    PROFILE_FILES=("$HOME/.zshrc")
    BEGIN="# BEGIN MachineConfigs Zsh profile loader"
    END="# END MachineConfigs Zsh profile loader"
    HOOK="$(printf '%s\n' "$BEGIN" 'if [[ -o interactive ]]; then' \
      '  [ -r "$HOME/.config/machineconfigs/zsh/loader.zsh" ] && . "$HOME/.config/machineconfigs/zsh/loader.zsh"' \
      'fi' "$END")"
    ;;
esac

if [ "$MODE" = dry-run ]; then
  printf 'Selected %s profile snippets: %s\n' "$SHELL_ID" "${#IDS[@]}"
  for ID in "${IDS[@]}"; do printf '  %s\n' "$ID"; done
  exit 0
fi

write_expected_loader() {
  TARGET="$1"
  {
    printf '# Managed by MachineConfigs; edit the selected source snippets instead.\n'
    printf 'if [ -n "${_MCFG_%s_SNIPPETS_LOADED:-}" ]; then return; fi\n' "$SHELL_ID"
    printf '_MCFG_%s_SNIPPETS_LOADED=1\n' "$SHELL_ID"
    for INDEX in "${!IDS[@]}"; do
      printf '. "$HOME/.config/machineconfigs/%s/snippets/%s.snippet"\n' "$SHELL_ID" "${IDS[$INDEX]}"
    done
  } > "$TARGET"
}

profile_has_hook() {
  PROFILE="$1"
  [ -f "$PROFILE" ] && [ ! -L "$PROFILE" ] || return 1
  [ "$(grep -Fxc "$BEGIN" "$PROFILE" || true)" = 1 ] || return 1
  [ "$(grep -Fxc "$END" "$PROFILE" || true)" = 1 ] || return 1
  BLOCK="$(sed -n "/^${BEGIN}$/,/^${END}$/p" "$PROFILE" | tr -d '\r')"
  [ "$BLOCK" = "$HOOK" ]
}

install_profile_hook() {
  PROFILE="$1"
  mf_file_safe "$PROFILE" || return 5
  if [ -L "$PROFILE" ] || { [ -e "$PROFILE" ] && [ ! -f "$PROFILE" ]; }; then
    echo "Refusing non-regular or symlinked profile: $PROFILE" >&2
    return 5
  fi
  if [ -f "$PROFILE" ]; then
    BEGIN_COUNT="$(grep -Fxc "$BEGIN" "$PROFILE" || true)"
    END_COUNT="$(grep -Fxc "$END" "$PROFILE" || true)"
    if [ "$BEGIN_COUNT" = 1 ] && [ "$END_COUNT" = 1 ]; then
      profile_has_hook "$PROFILE" || {
        echo "Refusing modified MachineConfigs loader block in $PROFILE." >&2
        return 5
      }
      return 0
    fi
    if [ "$BEGIN_COUNT" != 0 ] || [ "$END_COUNT" != 0 ]; then
      echo "Refusing incomplete or duplicate MachineConfigs loader block in $PROFILE." >&2
      return 5
    fi
  fi
  PROFILE_DIR="$(dirname "$PROFILE")"
  mkdir -p "$PROFILE_DIR"
  TEMP_PROFILE="$(mktemp "$PROFILE_DIR/.machineconfigs-profile.XXXXXX")"
  if [ -f "$PROFILE" ]; then cp -p "$PROFILE" "$TEMP_PROFILE"; fi
  if [ -s "$TEMP_PROFILE" ] && [ "$(tail -c 1 "$TEMP_PROFILE" | wc -l | tr -d ' ')" = 0 ]; then
    printf '\n' >> "$TEMP_PROFILE"
  fi
  printf '%s\n' "$HOOK" >> "$TEMP_PROFILE"
  mv -f "$TEMP_PROFILE" "$PROFILE"
}

# Read-only classification of one profile file's hook: 0 present, 4 absent, 5 drift.
profile_hook_state() {
  PROFILE="$1"
  mf_file_safe "$PROFILE" || return 5
  if [ -L "$PROFILE" ] || { [ -e "$PROFILE" ] && [ ! -f "$PROFILE" ]; }; then return 5; fi
  [ -f "$PROFILE" ] || return 4
  BEGIN_COUNT="$(grep -Fxc "$BEGIN" "$PROFILE" || true)"
  END_COUNT="$(grep -Fxc "$END" "$PROFILE" || true)"
  [ "$BEGIN_COUNT" = 0 ] && [ "$END_COUNT" = 0 ] && return 4
  profile_has_hook "$PROFILE" && return 0
  return 5
}

if [ "$MODE" = verify ]; then
  # Drift first: these are states apply refuses to overwrite.
  if [ -L "$MANAGED_ROOT" ] || [ -L "$LOADER" ] \
      || { [ -e "$LOADER" ] && [ ! -f "$LOADER" ]; }; then
    echo "Drift: symlinked or non-regular MachineConfigs $SHELL_ID paths; review manually." >&2; exit 5;
  fi
  if [ -f "$LOADER" ] && ! head -n 1 "$LOADER" | grep -Fqx '# Managed by MachineConfigs; edit the selected source snippets instead.'; then
    echo "Drift: an unmanaged file occupies the $SHELL_ID loader path." >&2; exit 5;
  fi
  for PROFILE in "${PROFILE_FILES[@]}"; do
    STATE=0; profile_hook_state "$PROFILE" || STATE=$?
    [ "$STATE" -ne 5 ] || { echo "Drift: MachineConfigs loader block in $PROFILE is modified, duplicated or not a regular file." >&2; exit 5; }
  done
  # Missing: states apply would converge.
  [ -f "$LOADER" ] || { echo "Missing: managed $SHELL_ID loader is not installed." >&2; exit 4; }
  EXPECTED="$(mktemp "${TMPDIR:-/tmp}/mcfg-profile-loader.XXXXXX")"
  cleanup_verify() { rm -f "$EXPECTED"; }
  trap cleanup_verify EXIT HUP INT TERM
  write_expected_loader "$EXPECTED"
  cmp -s "$EXPECTED" "$LOADER" || {
    echo "Missing: managed $SHELL_ID loader does not match the selected snippets." >&2; exit 4;
  }
  for PROFILE in "${PROFILE_FILES[@]}"; do
    profile_has_hook "$PROFILE" || {
      echo "Missing: managed loader is not registered in $PROFILE." >&2; exit 4;
    }
  done
  echo "Verified selected $SHELL_ID snippets and profile loader (contents not displayed)."
  exit 0
fi

mf_file_safe "$LOADER" || exit 5
if [ -L "$MANAGED_ROOT" ]; then
  echo "Refusing symlinked MachineConfigs profile directories." >&2
  exit 5
fi
for PROFILE in "${PROFILE_FILES[@]}"; do
  STATE=0; profile_hook_state "$PROFILE" || STATE=$?
  [ "$STATE" -ne 5 ] || { echo "Drift: modified profile hook; review manually." >&2; exit 5; }
done
mkdir -p "$MANAGED_ROOT"

TEMP_LOADER="$(mktemp "$MANAGED_ROOT/.loader.XXXXXX")"
cleanup_apply() { rm -f "$TEMP_LOADER"; }
trap cleanup_apply EXIT HUP INT TERM
write_expected_loader "$TEMP_LOADER"
if [ -e "$LOADER" ]; then
  [ -f "$LOADER" ] && [ ! -L "$LOADER" ] || {
    echo "Refusing non-regular managed loader." >&2; exit 5;
  }
  head -n 1 "$LOADER" | grep -Fqx '# Managed by MachineConfigs; edit the selected source snippets instead.' || {
    echo "Refusing to overwrite an unmanaged loader." >&2; exit 5;
  }
fi
chmod 600 "$TEMP_LOADER"
mv -f "$TEMP_LOADER" "$LOADER"
for PROFILE in "${PROFILE_FILES[@]}"; do
  HOOK_STATUS=0; install_profile_hook "$PROFILE" || HOOK_STATUS=$?
  [ "$HOOK_STATUS" -eq 0 ] || exit "$HOOK_STATUS"
done
echo "Applied selected $SHELL_ID snippets; unselected snippet files were retained."
