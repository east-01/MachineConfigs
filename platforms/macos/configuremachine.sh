#!/bin/bash
# Native entry point: bootstrap and identity checks, then hand off to the
# platform-agnostic runner in platforms/shared/runner.
set -u

ROOT="$(cd "$(dirname "$0")" && pwd)"
BOOTSTRAP_ONLY=0
PROFILE=""
RUNNER_ARGS=()

usage() {
  cat <<'EOF'
Usage: ./configuremachine.sh --profile mack (--dry-run | --audit | --apply [--full] | --verify-manual | --list | --status | --resume | --cancel)
                             [--only ID ...] [-v | --verbose] [--json] [--non-interactive]
       ./configuremachine.sh --bootstrap

  --dry-run          Show the dependency-ordered pool; probe and change nothing.
  --audit            Read-only report of where this machine stands against the bundle.
                     If 1Password is signed out, asks whether to test it or skip.
  --apply            Converge every app, configuration and readiness check whose
                     prerequisites are satisfied; report everything else.
  --list             Print node IDs in execution order.
  --verify-manual    Confirm pending manual packages after testing them.
  --only ID          Limit to a node (app:git, config:ssh.config, or a bare ID)
                     plus its dependencies. Repeatable.
  --json             Emit the report as JSON.
  -v, --verbose      Show unmanaged software in audit, apply and resume reports.
  --non-interactive  Never prompt; nodes that would are reported SKIPPED.
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --bootstrap) BOOTSTRAP_ONLY=1; shift ;;
    --profile) [ "$#" -ge 2 ] || { echo "--profile requires a value." >&2; exit 2; }; PROFILE="$2"; shift 2 ;;
    --help|-h) usage; exit 0 ;;
    *) RUNNER_ARGS+=("$1"); shift ;;
  esac
done

# Bootstrap checks always run first. They are read-only and never invoke installers.
if [ "$(uname -s)" != Darwin ]; then echo "This configurator requires macOS." >&2; exit 2; fi
version="$(sw_vers -productVersion)"
arch="$(uname -m)"
case "$arch" in arm64|x86_64) ;; *) echo "Unsupported architecture: $arch" >&2; exit 2;; esac
echo "Detected macOS $version ($arch)." >&2
check_build_tools() {
if ! xcode-select -p >/dev/null 2>&1; then
  echo "Xcode Command Line Tools are missing. Run: xcode-select --install"
  echo "Complete the interactive Apple installation, then rerun this script."
  exit 3
fi
# `ssh host 'command'` runs a non-login shell that skips ~/.zprofile, so
# Homebrew may be installed but not on PATH. Use the standard prefix for this
# architecture if it is there (read-only; this only sets this process's PATH).
if ! command -v brew >/dev/null 2>&1; then
  case "$arch" in arm64) default_brew=/opt/homebrew/bin/brew ;; *) default_brew=/usr/local/bin/brew ;; esac
  if [ -x "$default_brew" ]; then
    eval "$("$default_brew" shellenv)"
    echo "Homebrew was not on PATH in this shell; using ${default_brew%/bin/brew}." >&2
  fi
fi
if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew is missing. Install through the official interactive instructions: https://brew.sh/"
  echo "Apple Silicon default: eval \"$(/opt/homebrew/bin/brew shellenv)\""
  echo "Intel default: eval \"$(/usr/local/bin/brew shellenv)\""
  exit 3
fi
brew_prefix="$(brew --prefix)"
case "$arch:$brew_prefix" in
  arm64:/opt/homebrew|x86_64:/usr/local) ;;
  *) echo "Review Homebrew prefix '$brew_prefix' for architecture '$arch' before proceeding." >&2; exit 4 ;;
esac
}
case " ${RUNNER_ARGS[*]:-} " in
  *" --status "*|*" --cancel "*) ;;
  *) check_build_tools ;;
esac
# The Command Line Tools provide /usr/bin/python3 (3.9+), which the runner uses.
PYTHON=/usr/bin/python3
# Keep the shim's own error: it says why (for example an unaccepted Xcode
# license after installing Xcode.app, or a stale developer directory).
if ! python_check="$("$PYTHON" -c 'import sys; v = sys.version_info; sys.exit(0 if v >= (3, 9) else "found Python %d.%d" % v[:2])' 2>&1)"; then
  echo "Python 3.9+ from the Xcode Command Line Tools is unavailable at $PYTHON." >&2
  [ -z "$python_check" ] || printf '%s\n' "$python_check" | sed 's/^/  /' >&2
  echo "Active developer directory: $(xcode-select -p 2>/dev/null)" >&2
  case "$python_check" in
    *[Ll]icense*)
      echo "Accept the Xcode license (one sudo operation): sudo xcodebuild -license accept" >&2 ;;
    *)
      echo "If Xcode.app was installed recently, open it once or run: sudo xcodebuild -runFirstLaunch" >&2
      echo "To use the Command Line Tools instead: sudo xcode-select --switch /Library/Developer/CommandLineTools" >&2 ;;
  esac
  exit 3
fi
echo "Bootstrap checks passed." >&2
[ "$BOOTSTRAP_ONLY" -eq 1 ] && exit 0

[ "$PROFILE" = "mack" ] || { echo "Select an explicit supported profile: --profile mack" >&2; exit 2; }
[ "$arch" = arm64 ] || { echo "Fatal: Mack profile requires arm64; detected $arch." >&2; exit 2; }
MODEL="$(/usr/sbin/sysctl -n hw.model 2>/dev/null || true)"
case "$MODEL" in Macmini9,1|Macmini*) ;; *) echo "Fatal: unexpected Mac model '$MODEL'; verify Mack identity." >&2; exit 2;; esac
printf 'Profile: %s\nHost: %s\nModel: %s\nArchitecture: %s\n\n' "$PROFILE" "$(hostname)" "$MODEL" "$arch" >&2

exec "$PYTHON" -I "$ROOT/platforms/shared/configure.py" \
  --root "$ROOT" --platform macos --profile "$PROFILE" ${RUNNER_ARGS[@]+"${RUNNER_ARGS[@]}"}
