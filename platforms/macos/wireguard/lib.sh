#!/bin/bash
# Shared helpers for the macOS WireGuard consumers (sourced, never executed).
# Compatible with macOS /bin/bash 3.2.
#
# MCFG_TEST_ROOT exists only for the test suite: it redirects every root-owned
# path under a temporary directory and drops sudo/ownership so verify logic
# can be exercised without root. Production runs never set it.

WG_LABEL_PREFIX="com.machineconfigs.wireguard"
WG_SWITCH_LABEL="com.machineconfigs.wireguard-endpoint-switch"
WG_DAEMON_PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

if [ -n "${MCFG_TEST_ROOT:-}" ]; then
  WG_PREFIX="$MCFG_TEST_ROOT"
  WG_OWNER="$(id -un)"
  WG_SUDO=""
else
  WG_PREFIX=""
  WG_OWNER="root"
  WG_SUDO="sudo"
fi
WG_ETC="$WG_PREFIX/etc/wireguard"
WG_SUPPORT_ROOT="$WG_PREFIX/Library/Application Support/MachineConfigs"
WG_SUPPORT="$WG_SUPPORT_ROOT/wireguard"
WG_STATE="$WG_SUPPORT/state"
WG_DAEMONS="$WG_PREFIX/Library/LaunchDaemons"
WG_LOGS="$WG_PREFIX/Library/Logs/MachineConfigs"
WG_BUNDLE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Print "<owner> <octal mode>" for a path (BSD stat on macOS, GNU stat in tests).
wg_file_meta() {
  stat -f '%Su %Lp' "$1" 2>/dev/null || stat -c '%U %a' "$1" 2>/dev/null
}

# Run one privileged operation (sudo per operation; never the whole script).
wg_root() {
  if [ -n "$WG_SUDO" ]; then sudo "$@"; else "$@"; fi
}

# Install a file root-owned with the given mode.
wg_install_file() {
  local source="$1" destination="$2" mode="$3"
  if [ -n "$WG_SUDO" ]; then
    sudo /usr/bin/install -o root -g wheel -m "$mode" "$source" "$destination"
  else
    install -m "$mode" "$source" "$destination"
  fi
}

# Install a directory root-owned with the given mode. `install -d` would
# create missing parents with the caller's umask (0700 under umask 077, which
# hides everything below from the non-root verify), so each missing parent is
# installed explicitly, and MachineConfigs' own support folder is always
# (re)set, repairing one an earlier bundle left root-only.
wg_install_dir() {
  local directory="$1" mode="$2" parent
  parent="$(dirname "$directory")"
  if [ "$parent" != "$directory" ] && { [ ! -d "$parent" ] || [ "$parent" = "$WG_SUPPORT_ROOT" ]; }; then
    wg_install_dir "$parent" "$mode"
  fi
  if [ -n "$WG_SUDO" ]; then
    sudo /usr/bin/install -d -o root -g wheel -m "$mode" "$directory"
  else
    install -d -m "$mode" "$directory"
  fi
}

# Print why the non-root verify cannot look inside the support folder, or nothing.
wg_support_unreadable() {
  local directory
  for directory in "$WG_SUPPORT_ROOT" "$WG_SUPPORT" "$WG_STATE"; do
    if [ -d "$directory" ] && { [ ! -r "$directory" ] || [ ! -x "$directory" ]; }; then
      echo "$directory is not readable by $(id -un) (a root-only mode); apply resets it to 0755."
      return
    fi
  done
}

# Is a launchd job loaded in the system domain? (read-only)
wg_job_loaded() {
  launchctl print "system/$1" >/dev/null 2>&1
}

# (Re)load a system LaunchDaemon from its plist.
wg_reload_job() {
  local label="$1" plist="$2"
  if wg_job_loaded "$label"; then
    wg_root launchctl bootout "system/$label" >/dev/null 2>&1 || true
  fi
  wg_root launchctl bootstrap system "$plist"
}

_wg_xml_strings() {
  local value
  for value in "$@"; do
    value="${value//&/&amp;}"; value="${value//</&lt;}"; value="${value//>/&gt;}"
    printf '    <string>%s</string>\n' "$value"
  done
}

_wg_plist_head() {
  printf '%s\n' '<?xml version="1.0" encoding="UTF-8"?>' \
    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">' \
    '<!-- Managed by MachineConfigs; changes are reported as drift. -->' \
    '<plist version="1.0">' '<dict>'
  printf '  <key>Label</key>\n  <string>%s</string>\n' "$1"
  printf '  <key>EnvironmentVariables</key>\n  <dict>\n    <key>PATH</key>\n    <string>%s</string>\n  </dict>\n' "$WG_DAEMON_PATH"
  printf '  <key>ProgramArguments</key>\n  <array>\n'
}

# Boot persistence: bring the tunnel up at load, retry until it succeeds.
wg_render_tunnel_plist() {
  local tunnel="$1"
  _wg_plist_head "$WG_LABEL_PREFIX.$tunnel"
  _wg_xml_strings /bin/bash "$WG_SUPPORT/tunnel-up.sh" "$tunnel"
  printf '%s\n' '  </array>' '  <key>RunAtLoad</key>' '  <true/>' \
    '  <key>KeepAlive</key>' '  <dict>' '    <key>SuccessfulExit</key>' '    <false/>' '  </dict>' \
    '  <key>ThrottleInterval</key>' '  <integer>30</integer>' '</dict>' '</plist>'
}

# Endpoint switching: on network changes, at load, and every minute.
wg_render_switch_plist() {
  _wg_plist_head "$WG_SWITCH_LABEL"
  _wg_xml_strings /bin/bash "$WG_SUPPORT/endpoint-switch.sh" "$@"
  printf '%s\n' '  </array>' '  <key>RunAtLoad</key>' '  <true/>' \
    '  <key>WatchPaths</key>' '  <array>' '    <string>/Library/Preferences/SystemConfiguration</string>' '  </array>' \
    '  <key>StartInterval</key>' '  <integer>60</integer>' \
    '  <key>ThrottleInterval</key>' '  <integer>10</integer>' '</dict>' '</plist>'
}

# Compare a rendered document with an installed file: "same", "missing",
# "managed" (ours, but out of date) or "foreign" (not written by us).
wg_compare_managed() {
  local expected="$1" installed="$2"
  if [ ! -e "$installed" ] && [ ! -L "$installed" ]; then echo missing; return; fi
  if [ -L "$installed" ] || [ ! -f "$installed" ]; then echo foreign; return; fi
  if [ "$(cat "$installed")" = "$expected" ]; then echo same; return; fi
  if grep -q 'Managed by MachineConfigs' "$installed" 2>/dev/null; then echo managed; else echo foreign; fi
}
