#!/usr/bin/env python3
"""Root-managed files and systemd units. Mutations are invoked via sudo by the adapter."""
import argparse
import hashlib
import grp
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

SYSTEMD_UNIT_DIR = Path("/etc/systemd/system")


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


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def managed(mode, source, destination, file_mode, owner, group):
    source = safe_path(source)
    target = safe_path(destination)
    record = Path(str(target) + ".sha256")
    safe_path(record)
    if not source.is_file():
        fail("Missing: bundled file source.", 4)
    if target.exists() and not target.is_file():
        fail(f"Drift: managed destination is not a regular file: {target}.", 5)
    if record.exists() and not record.is_file():
        fail(f"Drift: managed hash record is not a regular file: {record}.", 5)
    wanted = digest(source)
    present = target.is_file()
    actual = digest(target) if present else ""
    state = 0
    if not present:
        state = 4
    elif record.exists():
        record_stat = record.stat()
        if (record_stat.st_uid != 0 or record_stat.st_gid != grp.getgrnam("root").gr_gid
                or stat.S_IMODE(record_stat.st_mode) != 0o600):
            fail(f"Drift: unsafe managed hash record: {record}.", 5)
        if record.read_text().strip() != actual:
            state = 5
    elif actual != wanted:
        state = 5
    if mode == "verify":
        if state == 5:
            fail(f"Drift: {target} changed outside MachineConfigs; review manually.", 5)
        if state or actual != wanted:
            fail(f"Missing: {target} is absent or out of date.", 4)
        expected = int(file_mode, 8)
        st = target.stat()
        if st.st_uid != 0 or st.st_gid != grp.getgrnam(group).gr_gid or stat.S_IMODE(st.st_mode) != expected:
            fail(f"Missing: {target} ownership or permissions are not as configured.", 4)
        print(f"Verified {target}.")
        return
    if state == 5 and mode != "replace":
        fail(f"Drift: {target} changed outside MachineConfigs; consented replacement required.", 5)
    target.parent.mkdir(parents=True, exist_ok=True)
    if present and (state != 0 or actual != wanted):
        backup_dir = target.parent / "backup"
        safe_path(backup_dir)
        if backup_dir.exists():
            backup_stat = backup_dir.stat()
            if (not backup_dir.is_dir() or backup_stat.st_uid != 0 or backup_stat.st_gid != 0
                    or stat.S_IMODE(backup_stat.st_mode) != 0o700):
                fail(f"Drift: backup directory is not root-owned mode 0700: {backup_dir}.", 5)
        backup_dir.mkdir(mode=0o700, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_fd, backup = tempfile.mkstemp(prefix=f"{target.name}.{stamp}.", dir=backup_dir)
        with os.fdopen(backup_fd, "wb") as stream, open(target, "rb") as current_file:
            shutil.copyfileobj(current_file, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(backup, 0o600)
        os.chown(backup, 0, 0)
        print(f"Backed up current file to {backup}.")
    fd, temporary = tempfile.mkstemp(prefix=".managed-", dir=target.parent)
    record_tmp = None
    try:
        with os.fdopen(fd, "wb") as output, open(source, "rb") as input_file:
            shutil.copyfileobj(input_file, output)
            output.flush()
            os.fsync(output.fileno())
        os.chown(temporary, 0, 0)
        os.chmod(temporary, int(file_mode, 8))
        os.replace(temporary, target)
        os.chown(target, 0, 0)
        os.chmod(target, int(file_mode, 8))
        record_fd, record_tmp = tempfile.mkstemp(prefix=".hash-", dir=target.parent)
        with os.fdopen(record_fd, "w", encoding="ascii") as stream:
            stream.write(digest(target) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chown(record_tmp, 0, 0)
        os.chmod(record_tmp, 0o600)
        os.replace(record_tmp, record)
        os.chown(record, 0, 0)
        os.chmod(record, 0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
        if record_tmp and os.path.exists(record_tmp):
            os.unlink(record_tmp)
    print(f"Installed {target}.")


def deploy_units(mode, source, units):
    names = [item for item in units.split(",") if item]
    unit_types = (".service", ".timer", ".socket", ".target", ".path", ".mount",
                  ".automount", ".slice", ".scope", ".device", ".swap")
    if not names or any("/" in item or not item.endswith(unit_types) for item in names):
        fail("Invalid systemd unit list.", 2)
    source = safe_path(source)
    target_dir = SYSTEMD_UNIT_DIR
    drift = []
    missing = []
    for unit in names:
        src = safe_path(source / unit)
        dst = safe_path(target_dir / unit)
        record = Path(str(dst) + ".sha256")
        safe_path(record)
        if not src.is_file():
            fail(f"Missing bundled systemd unit {unit}.", 4)
        if not dst.is_file():
            missing.append(unit)
        elif record.exists() and not record.is_file():
            drift.append(unit)
        elif (dst.stat().st_uid != 0 or dst.stat().st_gid != grp.getgrnam("root").gr_gid
              or stat.S_IMODE(dst.stat().st_mode) != 0o644):
            drift.append(unit)
        elif record.is_file():
            record_stat = record.stat()
            if (record_stat.st_uid != 0 or record_stat.st_gid != grp.getgrnam("root").gr_gid
                    or stat.S_IMODE(record_stat.st_mode) != 0o600
                    or digest(dst) != record.read_text().strip()):
                drift.append(unit)
            elif digest(dst) != digest(src):
                missing.append(unit)
        elif not record.exists() and digest(dst) != digest(src):
            drift.append(unit)
        elif digest(dst) != digest(src):
            missing.append(unit)
    if drift and mode != "replace":
        fail("Drift: locally edited systemd units: " + ", ".join(drift) + ".", 5)
    if mode == "replace":
        missing.extend(drift)
    if mode == "verify":
        if missing:
            fail("Missing or out-of-date systemd unit files: " + ", ".join(missing) + ".", 4)
        print("Verified installed systemd unit files; enablement and activity are managed separately.")
        return
    for unit in missing:
        managed(mode, source / unit, target_dir / unit, "0644", "root", "root")
    if missing:
        subprocess.run(["systemctl", "daemon-reload"], check=True)
    print("Systemd unit files installed.")


def managed_directory(mode, path, owner, group, directory_mode, preserve):
    target = safe_path(path)
    uid, gid = 0, grp.getgrnam("root").gr_gid
    wanted = int(directory_mode, 8)
    if target.exists() and not target.is_dir():
        fail(f"Drift: managed directory is not a directory: {target}.", 5)
    if mode == "verify":
        if not target.is_dir():
            fail(f"Missing: managed directory {target}.", 4)
        info = target.stat()
        if preserve:
            print(f"Verified directory {target}; existing metadata preserved.")
            return
        if info.st_uid != uid or info.st_gid != gid:
            fail(f"Missing: managed directory ownership differs: {target}.", 4)
        if stat.S_IMODE(info.st_mode) != wanted:
            fail(f"Missing: managed directory mode differs: {target}.", 4)
        print(f"Verified directory {target}.")
        return
    existed = target.exists()
    target.mkdir(parents=True, exist_ok=True, mode=wanted)
    info = target.stat()
    if preserve and existed:
        print(f"Preserved existing directory metadata for {target}.")
        return
    if info.st_uid != uid or info.st_gid != gid:
        if preserve and target.exists():
            fail(f"Drift: refusing to change existing directory ownership: {target}.", 5)
        os.chown(target, uid, gid)
    if not preserve:
        os.chmod(target, wanted)
    print(f"Reconciled directory {target}.")


def deploy_dropins(mode, source, templates):
    names = templates.split(",")
    if (not names or len(names) != len(set(names))
            or any(not re.fullmatch(r"[A-Za-z0-9_.@-]+\.service", n)
                   or n in {".service", "..service"} for n in names)):
        fail("Invalid systemd drop-in template list.", 2)
    base = SYSTEMD_UNIT_DIR
    changed = False
    for name in names:
        src = safe_path(Path(source) / f"{name}.d" / "machineconfigs-metrics.conf")
        dst = safe_path(base / f"{name}.d" / "machineconfigs-metrics.conf")
        if not src.is_file():
            fail(f"Missing bundled systemd drop-in for {name}.", 4)
        if dst.exists() and not dst.is_file():
            fail(f"Drift: systemd drop-in destination is not a regular file: {dst}.", 5)
        if dst.exists() and dst.is_file() and dst.read_bytes() == src.read_bytes():
            metadata = dst.stat()
            if metadata.st_uid == 0 and metadata.st_gid == 0 and stat.S_IMODE(metadata.st_mode) == 0o644:
                continue
            if mode == "verify":
                fail(f"Missing or unsafe systemd drop-in metadata: {dst}.", 4)
        if mode == "verify":
            fail(f"Missing or out-of-date systemd drop-in: {dst}.", 4)
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".dropin-", dir=dst.parent)
        try:
            with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
                shutil.copyfileobj(inp, out)
            os.chown(tmp, 0, 0)
            os.chmod(tmp, 0o644)
            os.replace(tmp, dst)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        changed = True
    if changed:
        subprocess.run(["systemctl", "daemon-reload"], check=True)
    print("Systemd drop-ins reconciled.")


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
            if (not path.is_file() or info.st_uid != 0 or info.st_gid != grp.getgrnam("root").gr_gid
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


def secure_item_files(directory, encoded_files):
    import json
    try:
        files = json.loads(encoded_files)
        item = json.loads(sys.stdin.read())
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
                if label in files and isinstance(field.get("value"), str):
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
            values[field] = value
    if (set(values) != set(files) or any(not value or "\0" in value for value in values.values())
            or not all(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", name)
                       and name not in {".", ".."} for name in files.values())):
        fail("Secure-file item is missing valid required fields.", 2)

    root = safe_path(directory)
    existed = root.exists()
    if existed and not root.is_dir():
        fail("Drift: secure-file destination is not a directory.", 5)
    if not existed:
        root.mkdir(mode=0o700, parents=True)
        os.chown(root, 0, 0)
        os.chmod(root, 0o700)
    root_stat = root.stat()
    if root_stat.st_uid != 0 or root_stat.st_gid != 0 or stat.S_IMODE(root_stat.st_mode) != 0o700:
        fail("Drift: secure-file destination must be root-owned mode 0700.", 5)

    targets = {}
    for field, name in files.items():
        target = safe_path(root / name)
        if target.exists():
            info = target.lstat()
            if not stat.S_ISREG(info.st_mode):
                fail("Drift: secure-file destination is not a regular file.", 5)
            existing = target.read_text(encoding="utf-8")
            if secure_file_comparison_value(field, existing) != secure_file_comparison_value(
                    field, values[field]):
                fail("Drift: existing secure-file content differs; refusing replacement.", 5)
            if info.st_uid != 0 or info.st_gid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
                fail("Drift: existing secure-file metadata is not root-only.", 5)
        targets[field] = target

    for field, target in targets.items():
        if target.exists():
            continue
        fd, temporary = tempfile.mkstemp(prefix=".secure-", dir=root)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                output.write(secure_file_install_value(values[field]))
                output.flush()
                os.fsync(output.fileno())
            os.chown(temporary, 0, 0)
            os.replace(temporary, target)
            os.chown(target, 0, 0)
            os.chmod(target, 0o600)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    print("Secure files installed.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("verify", "apply", "replace"))
    parser.add_argument("kind", choices=("managed-file", "managed-directory", "systemd-units",
                                         "systemd-dropins", "systemd-unit-state",
                                         "restricted-files", "secure-item-files"))
    parser.add_argument("values", nargs="+")
    args = parser.parse_args()
    if args.mode != "verify" and os.geteuid() != 0:
        fail("Privileged changes require sudo.", 6)
    try:
        if args.kind == "managed-file":
            if len(args.values) != 5:
                fail("managed-file requires source, destination, mode, owner, and group.", 2)
            source, destination, file_mode, owner, group = args.values
            if owner != "root" or group != "root":
                fail("System managed files must be root:root.", 2)
            if (len(file_mode) != 4 or any(c not in "01234567" for c in file_mode)
                    or int(file_mode, 8) & 0o022):
                fail("Invalid file mode.", 2)
            managed(args.mode, source, destination, file_mode, owner, group)
        elif args.kind == "managed-directory":
            if len(args.values) != 5 or args.values[4] not in {"strict", "preserve"}:
                fail("managed-directory requires path, owner, group, mode, and metadata policy.", 2)
            managed_directory(args.mode, *args.values[:4], preserve=(args.values[4] == "preserve"))
        elif args.kind == "systemd-units":
            if len(args.values) != 2:
                fail("systemd-units requires source and unit filenames.", 2)
            deploy_units(args.mode, *args.values)
        elif args.kind == "systemd-dropins":
            if len(args.values) != 2:
                fail("systemd-dropins requires source and service templates.", 2)
            deploy_dropins(args.mode, *args.values)
        elif args.kind == "secure-item-files":
            if args.mode != "apply" or len(args.values) != 2:
                fail("secure-item-files is an apply-only stdin operation.", 2)
            secure_item_files(*args.values)
        elif args.kind == "systemd-unit-state":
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
