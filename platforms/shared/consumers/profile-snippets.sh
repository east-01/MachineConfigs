#!/bin/bash
set -e
umask 077
# Exit-code contract: 0 converged, 2 usage, 3 unsupported, 4 missing (apply
# would fix), 5 drift/conflict (apply refuses; review manually).

MODE="${1:?Missing mode}"
KIND="${2:?Missing profile snippet kind}"
case "$KIND" in
  bash-profile-snippet) SHELL_ID=bash; EXTENSION=sh ;;
  zsh-profile-snippet) SHELL_ID=zsh; EXTENSION=zsh ;;
  *) echo "Unsupported macOS profile snippet kind: $KIND" >&2; exit 3 ;;
esac
case "$MODE" in apply|verify|dry-run) ;; *) echo "Unsupported profile snippet mode." >&2; exit 2 ;; esac
TARGET_OS="$(uname -s)"
case "$KIND:$TARGET_OS" in
  bash-profile-snippet:Darwin|bash-profile-snippet:Linux|zsh-profile-snippet:Darwin) ;;
  *) echo "No $KIND consumer is available for $TARGET_OS." >&2; exit 3 ;;
esac

IDS=()
SOURCES=()
ORDERS=()
while [ "$#" -gt 2 ]; do
  [ "$#" -ge 3 ] || { echo "Incomplete profile snippet selection." >&2; exit 2; }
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

MANAGED_ROOT="$HOME/.config/machineconfigs/$SHELL_ID"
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
  if [ -L "$PROFILE" ] || { [ -e "$PROFILE" ] && [ ! -f "$PROFILE" ]; }; then return 5; fi
  [ -f "$PROFILE" ] || return 4
  BEGIN_COUNT="$(grep -Fxc "$BEGIN" "$PROFILE" || true)"
  END_COUNT="$(grep -Fxc "$END" "$PROFILE" || true)"
  [ "$BEGIN_COUNT" = 0 ] && [ "$END_COUNT" = 0 ] && return 4
  profile_has_hook "$PROFILE" && return 0
  return 5
}

if [ "$MODE" = verify ]; then
  if [ ! -d "$MANAGED_ROOT" ] && [ "${#IDS[@]}" -eq 0 ]; then
    echo "Verified no $SHELL_ID profile snippets are selected."
    exit 0
  fi
  # Drift first: these are states apply refuses to overwrite.
  if [ -L "$MANAGED_ROOT" ] || [ -L "$SNIPPETS_DIR" ] || [ -L "$LOADER" ] \
      || { [ -e "$LOADER" ] && [ ! -f "$LOADER" ]; }; then
    echo "Drift: symlinked or non-regular MachineConfigs $SHELL_ID paths; review manually." >&2; exit 5;
  fi
  if [ -f "$LOADER" ] && ! head -n 1 "$LOADER" | grep -Fqx '# Managed by MachineConfigs; edit the selected source snippets instead.'; then
    echo "Drift: an unmanaged file occupies the $SHELL_ID loader path." >&2; exit 5;
  fi
  for INDEX in "${!IDS[@]}"; do
    ID="${IDS[$INDEX]}"
    DESTINATION="$SNIPPETS_DIR/$ID.snippet"
    if [ -e "$DESTINATION" ] || [ -L "$DESTINATION" ]; then
      [ -f "$DESTINATION" ] && [ ! -L "$DESTINATION" ] && cmp -s "${SOURCES[$INDEX]}" "$DESTINATION" || {
        echo "Drift: installed $SHELL_ID snippet differs from the bundle ($ID); review and remove it to reinstall." >&2; exit 5;
      }
    fi
  done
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
  for INDEX in "${!IDS[@]}"; do
    ID="${IDS[$INDEX]}"
    [ -f "$SNIPPETS_DIR/$ID.snippet" ] || {
      echo "Missing: $SHELL_ID snippet is not installed ($ID)." >&2; exit 4;
    }
  done
  echo "Verified selected $SHELL_ID snippets and profile loader (contents not displayed)."
  exit 0
fi

if [ "${#IDS[@]}" -eq 0 ] && [ ! -d "$MANAGED_ROOT" ]; then
  echo "No $SHELL_ID snippets selected; no profile changes needed."
  exit 0
fi
if [ -L "$MANAGED_ROOT" ] || [ -L "$SNIPPETS_DIR" ]; then
  echo "Refusing symlinked MachineConfigs profile directories." >&2
  exit 5
fi
mkdir -p "$SNIPPETS_DIR"
for INDEX in "${!IDS[@]}"; do
  ID="${IDS[$INDEX]}"
  SOURCE="${SOURCES[$INDEX]}"
  DESTINATION="$SNIPPETS_DIR/$ID.snippet"
  [ -f "$SOURCE" ] || { echo "Unresolved: selected snippet source is missing ($ID)." >&2; exit 4; }
  if [ -e "$DESTINATION" ]; then
    [ -f "$DESTINATION" ] && [ ! -L "$DESTINATION" ] && cmp -s "$SOURCE" "$DESTINATION" || {
      echo "Refusing to overwrite a conflicting managed snippet ($ID)." >&2
      exit 5
    }
  else
    cp "$SOURCE" "$DESTINATION"
    chmod 600 "$DESTINATION"
  fi
done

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
