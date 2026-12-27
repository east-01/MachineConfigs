# Path guards for user-owned loader and Include blocks.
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
