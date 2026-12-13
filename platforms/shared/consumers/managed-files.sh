# Shared D1 managed-file operations. Callers set umask 077.
mf_refuse() { echo "Drift: $*; review manually." >&2; return 5; }
mf_directory_safe() {
  local path="$1"
  while [ "$path" != / ] && [ "$path" != . ]; do
    [ ! -L "$path" ] || { mf_refuse "symlinked directory $path"; return 5; }
    if [ -e "$path" ] && [ ! -d "$path" ]; then mf_refuse "non-directory $path"; return 5; fi
    path="$(dirname "$path")"
  done
}
mf_file_safe() {
  mf_directory_safe "$(dirname "$1")" || return 5
  if [ -L "$1" ] || { [ -e "$1" ] && [ ! -f "$1" ]; }; then
    mf_refuse "non-regular or symlinked file $1"; return 5
  fi
}
mf_hash() {
  local output hash
  if command -v sha256sum >/dev/null 2>&1; then
    output="$(sha256sum "$1")" || return 1
  else
    output="$(shasum -a 256 "$1")" || return 1
  fi
  hash="${output%% *}"
  [[ "$hash" =~ ^[A-Fa-f0-9]{64}$ ]] || {
    echo "Unresolved: could not compute managed-file SHA-256." >&2; return 1;
  }
  printf '%s\n' "$hash" || return 1
}
mf_state() {
  local target="$1" source="$2" current record
  mf_file_safe "$target" && mf_file_safe "$target.sha256" || return 5
  [ -f "$source" ] || { echo "Missing: bundled source." >&2; return 4; }
  [ -f "$target" ] || { echo "Missing: $target." >&2; return 4; }
  current="$(mf_hash "$target")" || return 1
  if [ -f "$target.sha256" ]; then
    record="$(cat "$target.sha256")" || return 1
    [ "$current" = "$record" ] || { mf_refuse "$target was edited on this machine"; return 5; }
  elif ! cmp -s "$target" "$source"; then
    mf_refuse "$target has unknown origin"; return 5
  fi
  cmp -s "$target" "$source" || { echo "Missing: $target is out of date with the bundle." >&2; return 4; }
}
mf_install() {
  local mode="$1" target="$2" source="$3" state=0 temp record_temp backup parent timestamp hash
  mf_state "$target" "$source" || state=$?
  case "$state" in 0|4|5) ;; *) return "$state" ;; esac
  # Replace is consent for edits, never consent for unsafe paths.
  mf_file_safe "$target" && mf_file_safe "$target.sha256" || return 5
  [ -f "$source" ] || return 4
  [ "$state" != 5 ] || [ "$mode" = replace ] || return 5
  parent="$(dirname "$target")" || return 1
  if [ -f "$target" ] && { ! cmp -s "$target" "$source" || [ "$state" = 5 ]; }; then
    mf_directory_safe "$parent/backup" || return 5
    mkdir -p "$parent/backup" || return 1
    timestamp="$(date -u +%Y%m%dT%H%M%SZ)" || return 1
    backup="$(mktemp "$parent/backup/$(basename "$target").$timestamp.XXXXXX")" || return 1
    chmod 600 "$backup" || return 1
    cat "$target" > "$backup" || return 1
    echo "Backed up current file to $backup."
  fi
  mkdir -p "$parent" || return 1
  temp="$(mktemp "$parent/.managed.XXXXXX")" || return 1
  if ! { cat "$source" > "$temp" && chmod 600 "$temp"; }; then
    rm -f "$temp"; return 1
  fi
  hash="$(mf_hash "$temp")" || { rm -f "$temp"; return 1; }
  record_temp="$(mktemp "$parent/.hash.XXXXXX")" || { rm -f "$temp"; return 1; }
  if ! { printf '%s\n' "$hash" > "$record_temp" && chmod 600 "$record_temp"; }; then
    rm -f "$temp" "$record_temp"; return 1
  fi
  if [ ! -f "$target" ] || ! cmp -s "$target" "$temp"; then
    mv -f "$temp" "$target" || { rm -f "$temp" "$record_temp"; return 1; }
  else
    rm -f "$temp" || { rm -f "$record_temp"; return 1; }
  fi
  mv -f "$record_temp" "$target.sha256" || { rm -f "$record_temp"; return 1; }
}
