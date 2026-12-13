"""Platform-agnostic command line for the bundled runner."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Sequence

from . import engine, report
from .plan import PlanError, closure, load_plan

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NOT_CONVERGED = 4

REMOVED_FLAGS = {
    "--verify": "--audit",
    "--verify-applications": "--audit",
    "--apply-configurations": "--apply",
    "--install-applications": "--apply",
    "--module": "--only",
    "--list-modules": "--list",
    "--list-apps": "--list",
}


class UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # raise instead of exiting with argparse's 2
        raise UsageError(message)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="configuremachine",
        description="Audit or converge this machine against its profile-resolved bundle.",
    )
    parser.add_argument("--root", required=True, type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--platform", required=True, choices=("macos", "linux", "windows"),
                        help=argparse.SUPPRESS)
    parser.add_argument("--profile", required=True, help="Profile bundled in this distribution.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", dest="mode", action="store_const", const="dry-run",
                      help="Show the ordered pool; probe and change nothing.")
    mode.add_argument("--audit", dest="mode", action="store_const", const="audit",
                      help="Read-only status of every node (live probes, no secrets). "
                           "Offers to test or skip a check that needs a sign-in.")
    mode.add_argument("--apply", dest="mode", action="store_const", const="apply",
                      help="Converge every node whose prerequisites are satisfied.")
    mode.add_argument("--list", dest="mode", action="store_const", const="list",
                      help="List node IDs in execution order.")
    parser.add_argument("--only", action="append", default=[], metavar="ID",
                        help="Limit to a catalog ID (package.git or ssh.config) "
                             "plus its dependencies. Repeatable.")
    parser.add_argument("--json", action="store_true", help="Print the report as JSON.")
    parser.add_argument("--non-interactive", action="store_true",
                        help="Never prompt: nodes that would are reported SKIPPED.")
    return parser


def check_removed(argv: Sequence[str]) -> None:
    for argument in argv:
        flag = argument.split("=", 1)[0]
        if flag in REMOVED_FLAGS:
            raise UsageError(f"{flag} was removed; use {REMOVED_FLAGS[flag]} instead.")


def load_adapter(root: Path, platform: str):
    path = root / "platforms" / platform / "adapter.py"
    if not path.is_file():
        raise PlanError(f"Bundle is missing the {platform} adapter ({path}).")
    spec = importlib.util.spec_from_file_location(f"machineconfigs_{platform}_adapter", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module.create_adapter(root)


def bundle_facts(root: Path) -> dict:
    manifest_path = root / "BUILD-MANIFEST.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": None, "source_revision": None, "source_tree_state": None,
                "built_at_utc": None, "note": "BUILD-MANIFEST.json is missing or unreadable"}
    return {key: manifest.get(key) for key in
            ("version", "source_revision", "source_tree_state", "built_at_utc")}


def audit_prompt(err):
    """Return the test-or-skip question, or None when nobody can answer it.

    It is written to stderr so that --json keeps stdout machine-readable.
    """
    if not all(stream is not None and stream.isatty() for stream in (sys.stdin, err)):
        return None

    def ask(node: dict, result) -> bool:
        print(f"{node['id']}: {result.detail}", file=err)
        while True:
            print("  [t] test now (signs in)   [s] skip   (default: s): ", end="", file=err, flush=True)
            line = sys.stdin.readline()
            answer = line.strip().lower()
            if answer in ("t", "test"):
                return True
            if answer in ("", "s", "skip"):  # also end of input
                if not line:
                    print("", file=err)
                return False
            print("  Please answer t or s.", file=err)

    return ask


def replace_prompt(err):
    """Destructive replacement is opt-in and only offered at a terminal."""
    if not all(stream is not None and stream.isatty() for stream in (sys.stdin, err)):
        return None

    def ask(node: dict, result) -> bool:
        print(f"{node['id']} was edited on this machine. Replace it with the bundle's version? "
              "The current file is backed up first. [y/N] ", end="", file=err, flush=True)
        answer = sys.stdin.readline()
        if not answer:
            print("", file=err)
        return answer.strip().lower() in ("y", "yes")

    return ask


def main(argv: Optional[List[str]] = None, adapter=None, out=None, err=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    out = out or sys.stdout
    err = err or sys.stderr
    try:
        check_removed(argv)
        args = build_parser().parse_args(argv)
    except UsageError as error:
        print(f"Usage error: {error}", file=err)
        print("Modes: --dry-run | --audit | --apply | --list  [--only ID ...] [--json] [--non-interactive]",
              file=err)
        return EXIT_USAGE

    root = args.root.resolve()
    try:
        plan = load_plan(root / "execution-plan.json")
        if plan.get("platform") != args.platform:
            raise PlanError(f"Bundle targets {plan.get('platform')}, not {args.platform}.")
        if plan.get("profile") != args.profile:
            raise PlanError(
                f"This bundle was built for profile '{plan.get('profile')}'; "
                f"rerun with --profile {plan.get('profile')}."
            )
        nodes = plan["nodes"]
        if args.only:
            nodes = closure(nodes, args.only)
    except PlanError as error:
        print(f"Error: {error}", file=err)
        return EXIT_USAGE

    if args.mode == "list":
        for node in nodes:
            print(node["id"], file=out)
        return EXIT_OK

    if adapter is None and args.mode != "dry-run":
        try:
            adapter = load_adapter(root, args.platform)
        except PlanError as error:
            print(f"Error: {error}", file=err)
            return EXIT_USAGE

    progress = (lambda message: print(message, file=err, flush=True)) if not args.json else None
    try:
        if args.mode == "dry-run":
            reports = engine.plan_only(nodes)
            facts = {}
            unmanaged = None
        elif args.mode == "audit":
            ask = None if args.non_interactive else audit_prompt(err)
            reports = engine.audit(nodes, adapter, log=None, ask=ask)
            facts = adapter.host_facts()
            unmanaged = adapter.unmanaged_inventory(plan["nodes"])
        else:
            ask = None if args.non_interactive else replace_prompt(err)
            reports = engine.apply(nodes, adapter, interactive=not args.non_interactive, log=progress, ask=ask)
            facts = adapter.host_facts()
            unmanaged = adapter.unmanaged_inventory(plan["nodes"])
    finally:
        # Always release run-scoped state (for example end a 1Password
        # session), also when the run is interrupted.
        if adapter is not None and hasattr(adapter, "finish"):
            adapter.finish()

    generated = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    document = report.build_document(
        args.mode, plan, reports, facts, bundle_facts(root), unmanaged, generated
    )
    if args.json:
        print(report.render_json(document), file=out)
    else:
        if args.mode == "apply":
            print("", file=out)
        print(report.render_text(document, reports), file=out)
    if args.mode == "dry-run":
        return EXIT_OK
    return EXIT_OK if document["converged"] else EXIT_NOT_CONVERGED
