"""Platform-agnostic command line for the bundled runner."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Sequence

from . import engine, exporting, report, state
from .plan import PlanError, closure, load_plan, resolve_selector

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
    mode.add_argument("--verify-manual", dest="mode", action="store_const", const="verify-manual",
                      help="Confirm pending manual packages at a terminal, without installing anything.")
    for name in ("status", "resume", "cancel"):
        mode.add_argument("--" + name, dest="mode", action="store_const", const=name)
    parser.add_argument("--full", action="store_true", help="Recheck all selected work during apply.")
    parser.add_argument("--automatic", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--export", dest="mode", action="store_const", const="export",
                      help="Before a reset: copy what a reinstall can't recreate to the share. "
                           "Changes no configuration.")
    mode.add_argument("--list", dest="mode", action="store_const", const="list",
                      help="List node IDs in execution order.")
    parser.add_argument("--only", action="append", default=[], metavar="ID",
                        help="Limit to a catalog ID (package.git or ssh.config) "
                             "plus its dependencies. Repeatable.")
    parser.add_argument("--json", action="store_true", help="Print the report as JSON.")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="Include unmanaged software in audit, apply and resume reports.")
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
        if result.relocation:
            question = ("Deploy AgentConfigs to the new directory and switch the registration after verification? "
                        "The old files and history will be kept.")
        elif result.ownership_repair:
            question = ("Transfer ownership of this SSH fragment to your Windows account and apply private "
                        "permissions? The file contents will stay unchanged.")
        else:
            question = (f"{node['id']} was edited on this machine. Replace it with the reviewed version? "
                        "The current file is backed up first.")
        print(f"{result.detail}\n{question} [y/N] ", end="", file=err, flush=True)
        answer = sys.stdin.readline()
        if not answer:
            print("", file=err)
        return answer.strip().lower() in ("y", "yes")

    return ask


def review_packages(nodes, adapter, journal, err, *, offer=False):
    pending = journal.pending_packages(nodes)
    if not pending:
        return []
    if not all(stream is not None and stream.isatty() for stream in (sys.stdin, err)):
        if offer:
            return []
        raise PlanError("mcfg verify requires an interactive terminal.")
    if offer:
        print(f"Packages awaiting manual verification: {len(pending)}. Review now? [y/N] ",
              end="", file=err, flush=True)
        if sys.stdin.readline().strip().lower() not in ("y", "yes"):
            return []

    def log(message):
        print(message, file=err, flush=True)

    def ask(node, result):
        log(f"\n{node['id']}: {result.detail}")
        while True:
            print("  Have you checked that it is installed and works? [y] verified / [Enter] skip / [q] finish: ",
                  end="", file=err, flush=True)
            line = sys.stdin.readline()
            answer = line.strip().lower()
            if not line or answer in ("q", "quit"):
                return "quit"
            if answer in ("y", "yes"):
                return "yes"
            if answer in ("", "n", "no", "s", "skip"):
                return "skip"

    log("Manual package review. Test each app first. Each yes is saved immediately.")
    return engine.verify_packages(pending, adapter, journal, ask, log)


def export_prompt(err):
    """Replacing files in the store is opt-in and only offered at a terminal."""
    if not all(stream is not None and stream.isatty() for stream in (sys.stdin, err)):
        return None

    def ask(node: dict, result) -> bool:
        target = f"{node['export']['root']}/{node['export']['path']}"
        print(f"{node['id']}: {target} already holds different files. Back them up and replace "
              "them with this machine's? [y/N] ", end="", file=err, flush=True)
        answer = sys.stdin.readline()
        if not answer:
            print("", file=err)
        return answer.strip().lower() in ("y", "yes")

    return ask


def main(argv: Optional[List[str]] = None, adapter=None, out=None, err=None, *, state_dir=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    out = out or sys.stdout
    err = err or sys.stderr
    try:
        check_removed(argv)
        args = build_parser().parse_args(argv)
        if args.full and args.mode != "apply":
            raise UsageError("--full requires --apply.")
        if args.automatic and args.mode != "resume":
            raise UsageError("--automatic requires --resume.")
        if args.mode == "verify-manual" and args.non_interactive:
            raise UsageError("Manual verification requires an interactive terminal.")
        if args.mode in ("resume", "cancel", "status") and (args.only or args.non_interactive):
            raise UsageError("Recovery and status use the saved scope and interaction mode.")
    except UsageError as error:
        print(f"Usage error: {error}", file=err)
        print("Modes: --dry-run | --audit | --apply [--full] | --verify-manual | --export | --list | --status | --resume | --cancel",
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
        journal = None
        # Injected adapters never touch the operator's state. Integration tests
        # opt in with a private directory and a synthetic identity.
        if args.mode in ("apply", "resume", "status", "cancel", "verify-manual", "audit") and (
                adapter is None or state_dir is not None):
            try:
                folder = state_dir if state_dir is not None else state.directory(args.platform)
                if args.mode != "audit" or any((folder / name).is_file()
                                               for name in ("apply.json", "manual-verifications.json")):
                    machine = "test" if state_dir is not None else state.identity(args.platform)
                    journal = state.Journal(folder, root, plan, machine)
                    if args.mode == "audit":
                        journal.load()
            except (OSError, ValueError) as exc:
                if args.mode != "audit":
                    raise
                print(f"Ignoring saved manual confirmations: {exc}", file=err)
                journal = None
        if args.mode in ("status", "resume", "cancel", "verify-manual") and journal is None:
            raise PlanError("A state directory is required with an injected adapter.")
        if args.mode == "status":
            doc = journal.status()
            print(report.render_json(doc) if args.json else state.render_status(doc), file=out)
            return EXIT_OK
        with journal.exclusive() if journal and args.mode != "audit" else nullcontext():
            if args.mode == "cancel":
                journal.cancel()
                print('{"phase":"cancelled"}' if args.json else "Pending recovery cancelled.", file=out)
                return EXIT_OK
            args.resuming = args.mode == "resume"
            if args.resuming:
                args.only, args.full, interactive = journal.resume(args.automatic)
                args.non_interactive = not interactive
                args.mode = "apply"
            return run_mode(args, root, plan, adapter, journal, out, err)
    except (OSError, ValueError) as error:
        print(f"Cannot run configuration: {error}", file=err)
        return EXIT_USAGE


def run_mode(args, root, plan, adapter, journal, out, err):
    try:
        nodes = plan["nodes"]
        reported = None
        if args.only and args.mode == "audit":
            reported = {node["id"] for node in closure(nodes, args.only)}
        if args.mode == "verify-manual":
            if journal.data.get("phase") in state.PENDING:
                raise PlanError("Finish or cancel pending recovery before verifying packages.")
            if not journal.compatible():
                raise PlanError("Run mcfg apply with this profile and version before verifying packages.")
            if args.only:
                selected = {resolve_selector(key, nodes) for key in args.only}
                nodes = [n for n in nodes if n["id"] in selected]
                if not all(state.manual_package(n) for n in nodes):
                    raise PlanError("Select only packages without an automated verification check.")
        elif args.only:
            nodes = closure(nodes, args.only, exporting=args.mode in ("export", "audit"))
        if args.mode in ("list", "apply"):
            nodes = [node for node in nodes if not node.get("export_only")]
            selected = [node for node in plan["nodes"] if node["id"] in args.only]
            if selected and all(node.get("export_only") for node in selected):
                raise PlanError("--only names export checks only; use --audit or --export for those.")
        elif args.mode == "export":
            if not exporting.export_nodes(nodes):
                raise PlanError("This bundle has nothing to export here: the profile selects no export.store, "
                                "or --only names nothing exportable.")
            # Only what the exports wait for is probed, not the whole pool.
            wanted = [node["id"] for node in nodes if node.get("export_only")]
            exported = exporting.export_nodes(nodes)
            needed = {node["id"] for node in closure(plan["nodes"], wanted)} if wanted else set()
            needed |= {node["id"] for node in exported}
            nodes = [node for node in nodes if node["id"] in needed]
    except PlanError as error:
        print(f"Error: {error}", file=err)
        return EXIT_USAGE

    if args.mode == "list":
        for node in nodes:
            print(node["id"], file=out)
        return EXIT_OK

    production = adapter is None
    if production and args.mode != "dry-run":
        try:
            from . import extfd_release
            if root != Path(__file__).resolve().parents[3]:
                raise ValueError("use the runner from this distribution")
            extfd_release.verify(root)
            from . import resources
            resources.validate_release(root, plan)
            adapter = load_adapter(root, args.platform)
        except (ImportError, AttributeError, KeyError, OSError, ValueError) as error:
            print(f"Error: {error}", file=err)
            return EXIT_USAGE

    export_reports = None
    unmanaged = None
    progress = (lambda message: print(message, file=err, flush=True)) if not args.json else None
    try:
        if args.mode == "verify-manual":
            verified = review_packages(nodes, adapter, journal, err)
            pending = [n["id"] for n in journal.pending_packages(nodes)]
            if args.json:
                print(report.render_json(dict(verified=verified, pending=pending)), file=out)
            else:
                print(f"Verified: {len(verified)}. Still pending: {len(pending)}.", file=out)
                if pending:
                    print("  " + ", ".join(pending), file=out)
            return EXIT_NOT_CONVERGED if pending else EXIT_OK
        elif args.mode == "dry-run":
            reports = engine.plan_only(nodes)
            facts = {}
        elif args.mode == "audit":
            ask = None if args.non_interactive else audit_prompt(err)
            # Never ask to sign in only for what the Exports section needs.
            scoped_ask = ask if reported is None or ask is None else (
                lambda node, result: node["id"] in reported and ask(node, result))
            probed = engine.audit(nodes, adapter, log=None, ask=scoped_ask, journal=journal)
            reports = [item for item in probed if not item.node.get("export_only")
                       and (reported is None or item.id in reported)]
            if any(node.get("export") or node.get("export_only") for node in nodes):
                export_reports = exporting.audit(
                    nodes, adapter, {item.id: item for item in probed}, args.profile)
            facts = adapter.host_facts()
        elif args.mode == "export":
            # An exporting node's install side is irrelevant: only prerequisites are probed.
            checks = [node["id"] for node in nodes if node.get("export_only")]
            prerequisites = closure(nodes, checks) if checks else []
            probed = engine.audit(prerequisites, adapter)
            facts = adapter.host_facts()
            export_reports = exporting.run(
                nodes, adapter, {item.id: item for item in probed}, args.profile, bundle_facts(root), facts,
                interactive=not args.non_interactive,
                ask=None if args.non_interactive else export_prompt(err), log=progress)
            reports = list(export_reports)
            if any(item.status == "BLOCKED" for item in export_reports):
                # Name the usual root cause, not just "blocked by export.store".
                shown = {item.id for item in export_reports}
                reports += [item for item in probed
                            if item.id not in shown and not item.satisfied and item.status != "BLOCKED"]
        else:
            if journal:
                if (not args.resuming and not args.non_interactive and not args.full
                        and journal.data.get("phase") == "finished"):
                    review_packages(nodes, adapter, journal, err, offer=True)
                journal.start(nodes, args.only, args.full, not args.non_interactive, args.resuming, args.automatic)
            if hasattr(adapter, "begin"):
                pending = [node for node in nodes if not journal or not journal.cached(node)]
                adapter.begin("apply", pending, not args.non_interactive)
            ask = None if args.non_interactive else replace_prompt(err)
            reports = engine.apply(nodes, adapter, interactive=not args.non_interactive, log=progress,
                                   ask=ask, journal=journal)
            if journal:
                journal.finish()
            facts = adapter.host_facts()
        if (production and args.mode in ("apply", "audit") and not args.only
                and plan.get("extfd_version")):
            from . import resources
            from .model import NodeReport, FAILED
            try:
                result = resources.reconcile(root, plan, reports, args.mode == "apply", adapter)
                status, detail = result.status, result.detail
            except (ValueError, KeyError, OSError, resources.fs.Refused) as error:
                status, detail = FAILED, f"Registration reconciliation stopped: {error}"
            reports.append(NodeReport({"id": "extfd.reconcile", "kind": "registry",
                                       "name": "extfd.reconcile"}, status, detail))
        if args.mode in ("apply", "audit") and (args.verbose or args.json):
            unmanaged = adapter.unmanaged_inventory(plan["nodes"])
    except KeyboardInterrupt:
        if args.mode == "apply" and journal and journal.data.get("phase") == "running":
            journal.data["automatic"] = False
            journal.save()
        raise
    finally:
        # Always release run-scoped state (for example end a 1Password
        # session), also when the run is interrupted.
        if adapter is not None and hasattr(adapter, "finish"):
            adapter.finish()

    generated = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    document = report.build_document(
        args.mode, plan, reports, facts, bundle_facts(root), unmanaged, generated,
        exports=export_reports, partial=bool(args.only),
    )
    if journal and args.mode in ("apply", "audit") and not args.only:
        document["removal_review"] = journal.removal_review()
    if args.json:
        print(report.render_json(document), file=out)
    else:
        if args.mode == "apply":
            print("", file=out)
        print(report.render_text(document, reports, exports=export_reports, verbose=args.verbose), file=out)
    if args.mode == "dry-run":
        return EXIT_OK
    return EXIT_OK if document["converged"] else EXIT_NOT_CONVERGED
