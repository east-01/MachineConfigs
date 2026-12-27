#!/usr/bin/env python3
"""Application-specific systemd activation and protected credential validation."""
import argparse
import base64
import grp
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


def fail(message, code=1):
    print(message, file=sys.stderr)
    raise SystemExit(code)


def safe_path(path):
    path = Path(path)
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        if current.is_symlink():
            fail(f"Drift: linked path refused: {current}", 5)
    return path


def unit_state(mode, encoded):
    import json
    try:
        state = json.loads(encoded)
        names = state["units"]
        enabled, disabled, active = (set(state.get(key, [])) for key in ("enabled", "disabled", "active"))
    except (TypeError, ValueError, KeyError):
        fail("Invalid systemd unit state.", 2)
    if (not isinstance(names, list) or not names or not all(isinstance(name, str) for name in names)
            or len(set(names)) != len(names) or not enabled <= set(names)
            or not disabled <= set(names) or not active <= set(names)
            or enabled & disabled):
        fail("Invalid systemd unit state.", 2)
    enabled_states = {"enabled", "linked"}
    disabled_states = {"disabled", "static", "indirect", "generated", "transient"}
    observed = {}
    for unit in names:
        result = subprocess.run(["systemctl", "is-enabled", unit], capture_output=True, text=True)
        observed[unit] = result.stdout.strip()
    if mode == "verify":
        problems = []
        for unit in enabled:
            if observed[unit] not in enabled_states:
                problems.append(unit)
        for unit in disabled:
            if observed[unit] not in disabled_states:
                problems.append(unit)
        if problems:
            fail("Persistent systemd enablement differs for " + ", ".join(problems) + ".", 4)
        activity = []
        for unit in names:
            result = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True)
            activity.append(f"{unit}={result.stdout.strip() or 'unknown'}")
        print("Verified persistent unit state; transient activity: " + ", ".join(activity) + ".")
        return
    for unit in sorted(enabled):
        subprocess.run(["systemctl", "enable", unit], check=True)
    for unit in sorted(disabled):
        subprocess.run(["systemctl", "disable", unit], check=True)
    for unit in sorted(active):
        subprocess.run(["systemctl", "start", unit], check=True)
    print("Systemd unit state reconciled.")


def restricted_files(directory, filenames):
    root = safe_path(directory)
    if not root.is_dir():
        fail("Missing: restricted credential directory is absent.", 4)
    root_stat = root.stat()
    if root_stat.st_uid != 0 or root_stat.st_gid != grp.getgrnam("root").gr_gid \
            or stat.S_IMODE(root_stat.st_mode) != 0o700:
        fail("Drift: restricted credential directory ownership or mode is unsafe.", 5)
    for name in (item for item in filenames.split(",") if item):
        if name in {".", ".."} or "/" in name or "\\" in name:
            fail("Invalid restricted credential filename.", 2)
        path = safe_path(root / name)
        try:
            info = path.stat()
            if (not path.is_file() or info.st_nlink != 1 or not info.st_size
                    or info.st_uid != 0 or info.st_gid != grp.getgrnam("root").gr_gid
                    or stat.S_IMODE(info.st_mode) != 0o600):
                fail(f"Drift: restricted file metadata is unsafe: {name}.", 5)
            # Opening and immediately closing verifies root readability without
            # loading or printing secret contents.
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            os.close(fd)
        except FileNotFoundError:
            fail(f"Missing: restricted file {name}.", 4)
    print("Verified restricted credential files (contents not read or displayed).")


def secure_file_comparison_value(field, value):
    """Compare SSH material ignoring only representation-level whitespace."""
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    if field == "private_key":
        # OpenSSH armor permits different line wrapping in its base64 body,
        # but the begin/end markers must remain exact.
        lines = [line.strip() for line in text.splitlines()]
        while lines and not lines[0]:
            lines.pop(0)
        while lines and not lines[-1]:
            lines.pop()
        if len(lines) >= 3:
            header, footer = lines[0], lines[-1]
            if (re.fullmatch(r"-----BEGIN [A-Z0-9 ]+-----", header)
                    and footer == header.replace("BEGIN", "END", 1)):
                body = "".join("".join(line.split()) for line in lines[1:-1])
                return f"{header}\0{body}\0{footer}"
        return "\n".join(lines)
    if field == "known_hosts":
        return "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())
    return text.strip()


def secure_file_install_value(value):
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    return text + "\n"


def validate_ssh_field(field, value):
    """Reject malformed SSH text before creating any credential files."""
    try:
        if field == "private_key":
            parts = secure_file_comparison_value(field, value).split("\0")
            if len(parts) != 3 or not parts[0].endswith("PRIVATE KEY-----") or not parts[1]:
                raise ValueError
            base64.b64decode(parts[1], validate=True)
        elif field == "known_hosts":
            found = False
            for line in value.splitlines():
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                parts = line.split()
                if parts[0] in ("@cert-authority", "@revoked"):
                    parts = parts[1:]
                if len(parts) < 3 or not parts[1].startswith(("ssh-", "ecdsa-", "sk-")):
                    raise ValueError
                base64.b64decode(parts[2], validate=True)
                found = True
            if not found:
                raise ValueError
    except ValueError:
        fail("Invalid SSH field format; no credentials written.", 2)


def secure_item_files(directory, encoded_files, identifier):
    """Validate specialized SSH fields before delegating complete secret writes."""
    from runner import resources
    try:
        files = json.loads(encoded_files)
        item = json.loads(sys.stdin.read(), object_pairs_hook=resources.storage.unique)
    except (TypeError, ValueError):
        fail("Invalid secure-file item input.", 2)
    if (not isinstance(files, dict) or not files
            or not isinstance(item, dict)):
        fail("Invalid secure-file item input.", 2)
    values = {}
    fields = item.get("fields", [])
    if isinstance(fields, list):
        for field in fields:
            if isinstance(field, dict):
                label = field.get("label") or field.get("id") or field.get("name")
                if isinstance(label, str) and label in files:
                    if label in values or not isinstance(field.get("value"), str):
                        fail("Ambiguous secure-file item.", 2)
                    values[label] = field["value"]
    elif isinstance(fields, dict):
        for field in files:
            value = fields.get(field)
            if isinstance(value, str):
                values[field] = value
            elif isinstance(value, dict) and isinstance(value.get("value"), str):
                values[field] = value["value"]
    for field in files:
        value = item.get(field)
        if isinstance(value, str):
            if field in values:
                fail("Ambiguous secure-file item.", 2)
            values[field] = value
    if (set(values) != set(files) or any(not value.strip() or "\0" in value for value in values.values())
            or not all(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", name)
                       and name not in {".", ".."} for name in files.values())):
        fail("Secure-file item is missing valid required fields.", 2)

    root = safe_path(directory)
    resources.compatible()
    existed = resources.fs.inspect_local(root, True, True) is not None
    if existed and not root.is_dir():
        fail("Drift: secure-file destination is not a directory.", 5)
    root_stat = root.stat() if existed else None
    if root_stat and (root_stat.st_uid or root_stat.st_gid or stat.S_IMODE(root_stat.st_mode) != 0o700):
        fail("Drift: secure-file destination must be root-owned mode 0700.", 5)

    requests = []
    for field, name in files.items():
        target = safe_path(root / name)
        payload = secure_file_install_value(values[field]).encode("utf-8")
        if target.exists():
            info = target.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > resources.content.LIMIT:
                fail("Drift: secure-file destination is not a regular file.", 5)
            payload = target.read_bytes()
            existing = payload.decode("utf-8")
            if secure_file_comparison_value(field, existing) != secure_file_comparison_value(
                    field, values[field]):
                fail("Drift: existing secure-file content differs; refusing replacement.", 5)
            if info.st_uid != 0 or info.st_gid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
                fail("Drift: existing secure-file metadata is not root-only.", 5)
        validate_ssh_field(field, values[field])
        # Equivalent material keeps its wrapping. Adopt it only after comparing
        # against successfully retrieved input, alongside all other fields.
        config = resources.api.configuration(target, delivery="supplied", confidential=True,
                                             mode=0o600, uid=0, gid=0)
        requests.append(resources.api.Request("machineconfigs." + identifier + "." + field, config,
                                              resources.content.Stage({".": payload})))
    if requests:
        result = resources.api.converge(requests, writing=True, system=True)
        if result["status"] not in ("applied", "current"):
            fail("Refused conflicting secure files.", 5)
    restricted_files(directory, ",".join(files.values()))
    print("Secure files installed.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("verify", "apply", "replace"))
    parser.add_argument("kind", choices=("systemd-unit-state", "restricted-files"))
    parser.add_argument("values", nargs="+")
    args = parser.parse_args()
    if args.mode != "verify" and os.geteuid() != 0:
        fail("Privileged changes require sudo.", 6)
    try:
        if args.kind == "systemd-unit-state":
            if len(args.values) != 1:
                fail("systemd-unit-state requires one JSON state object.", 2)
            unit_state(args.mode, args.values[0])
        else:
            if args.mode != "verify" or len(args.values) != 2:
                fail("restricted-files is a read-only verification operation.", 2)
            restricted_files(*args.values)
    except (OSError, subprocess.SubprocessError) as error:
        fail(f"Could not reconcile system configuration ({type(error).__name__}).")


if __name__ == "__main__":
    main()
