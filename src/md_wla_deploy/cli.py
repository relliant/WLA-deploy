"""Deployment CLI with structured failures and explicit unsupported capabilities."""
import argparse
import json
from pathlib import Path
import sys

from .adapters.brainco import inspect_bundle
from .errors import Code, DeployError
from .io import atomic_json, now, read_json
from .registry import Registry
from .resolve import resolve
from .verify import load_run, verify


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise DeployError(message, Code.CONFIG)


def parser():
    p = Parser(prog="wla-deploy", description="CPU-safe BrainCo deployment orchestration; no physical control support")
    p.add_argument("--root", type=Path, default=Path.cwd(), help="Deployment repository root (default: working directory)")
    commands = p.add_subparsers(dest="command", required=True)
    inventory = commands.add_parser("delivery-inventory", help="Hash preserved small legacy files; never executes old runtime")
    inventory.add_argument("--output", type=Path, required=True)
    receipt = commands.add_parser("installation-receipt", help="Verify installed orchestrator against a wheel and record evidence")
    receipt.add_argument("--wheel", type=Path, required=True)
    receipt.add_argument("--test-report", type=Path, required=True)
    receipt.add_argument("--output", type=Path, required=True)
    checkpoints = commands.add_parser("checkpoints", help="Inspect and register immutable checkpoints")
    sub = checkpoints.add_subparsers(dest="operation", required=True)
    sub.add_parser("list")
    show = sub.add_parser("show"); show.add_argument("id"); show.add_argument("--allow-alias", action="store_true")
    inspect = sub.add_parser("inspect"); inspect.add_argument("--bundle", type=Path, required=True)
    inspect.add_argument("--scope", choices=("metadata", "full"), default="metadata")
    inspect.add_argument("--output", type=Path, help="Write new inspection evidence without overwriting")
    register = sub.add_parser("register"); register.add_argument("--bundle", type=Path, required=True)
    register.add_argument("--id", required=True); register.add_argument("--identity", type=Path, required=True)
    dcp = sub.add_parser("verify-dcp", help="Read-only restricted metadata/shard verification; no torch or model load")
    dcp.add_argument("--checkpoint", type=Path, required=True)
    dcp.add_argument("--expected-step", type=int, required=True)
    dcp.add_argument("--scope", choices=("metadata", "full"), default="metadata")
    dcp.add_argument("--output", type=Path, required=True)
    imp = sub.add_parser("import", help="Reserved: blocked until authenticated atomic export integration is implemented")
    imp.add_argument("--checkpoint", type=Path, required=True); imp.add_argument("--id", required=True)
    imp.add_argument("--runtime", required=True)
    alias = sub.add_parser("alias"); alias.add_argument("--name", required=True); alias.add_argument("--target", required=True)
    r = commands.add_parser("resolve", help="Write a unique immutable run; no worker/network/GPU")
    for name in ("checkpoint", "runtime", "site"):
        r.add_argument(f"--{name}", required=True)
    r.add_argument("--mode", default="recorded_shadow")
    r.add_argument("--output", type=Path, required=True); r.add_argument("--allow-alias", action="store_true")
    v = commands.add_parser("verify", help="metadata: small assets only; full: hash weights and probe trusted runtime")
    v.add_argument("--run", type=Path, required=True); v.add_argument("--scope", choices=("metadata", "full"), default="metadata")
    for name in ("status", "stop"):
        q = commands.add_parser(name); q.add_argument("--run", type=Path, required=True)
    serve = commands.add_parser("serve", help="Reserved: blocked until source and numerical evidence gates are integrated")
    serve.add_argument("--run", type=Path, required=True); serve.add_argument("--no-robot", action="store_true", required=True)
    compare = commands.add_parser("compare", help="Reserved: numerical tool integration requires explicit device authorization")
    compare.add_argument("--run", type=Path, required=True); compare.add_argument("--trace", type=Path, required=True)
    compare.add_argument("--checkpoint", type=Path, required=True); compare.add_argument("--training-source-root", type=Path, required=True)
    switch = commands.add_parser("switch", help="Reserved: switching/rollback acceptance is not implemented yet")
    switch.add_argument("--from-run", type=Path, required=True); switch.add_argument("--to-run", type=Path, required=True)
    switch.add_argument("--no-robot", action="store_true", required=True)
    return p


def dispatch(args):
    registry = Registry(args.root)
    if args.command == "installation-receipt":
        from .receipts import installation_receipt
        receipt = installation_receipt(args.wheel, args.test_report, args.output)
        return {"version": receipt["version"], "wheel_sha256": receipt["wheel_sha256"],
                "source_tree_sha256": receipt["source_tree_sha256"], "evidence": str(args.output.absolute())}
    if args.command == "delivery-inventory":
        from .inventory import inventory
        return inventory(args.root, args.output)
    if args.command == "checkpoints":
        if args.operation == "list":
            return {"checkpoints": [{"id": cp["id"], "bundle_id": cp["bundle_id"],
                     "family": cp["identity"]["family"], "origin": cp["identity"]["origin"],
                     "provenance": cp["identity"]["provenance"], "running": False} for cp in registry.list()]}
        if args.operation == "show":
            return registry.select(args.id, allow_alias=args.allow_alias)
        if args.operation == "inspect":
            if args.scope == "full":
                print("Full verification reads and hashes all bundle files, including model weights.", file=sys.stderr)
            info = inspect_bundle(args.bundle, scope=args.scope)
            receipt = {"schema": "wla.deploy.bundle_inspection.v1", "observed_at": now(),
                       "path": str(args.bundle.resolve()), "passed": True,
                       "source_provenance_verified": False, **info}
            if args.output:
                atomic_json(args.output, receipt, exclusive=True)
            return {"bundle_id": info["bundle_id"], "scope": args.scope, "passed": True,
                    "source_provenance_verified": False, "files_checked": len(info["manifest"]["files"]),
                    "evidence": str(args.output.absolute()) if args.output else None}
        if args.operation == "verify-dcp":
            from .dcp import verify_checkpoint
            if args.output.exists():
                raise DeployError("DCP evidence output already exists", Code.CONFIG)
            if args.scope == "full":
                print("Full DCP verification hashes every referenced shard; no torch/model/CUDA is imported.", file=sys.stderr)
            else:
                print("Metadata DCP verification checks shard inventory/sizes/ranges but does not hash shard contents.", file=sys.stderr)
            receipt = verify_checkpoint(args.checkpoint, expected_step=args.expected_step,
                                        hash_shards=args.scope == "full")
            atomic_json(args.output, receipt, exclusive=True)
            if not receipt["passed"]:
                raise DeployError("DCP verification blocked: " + receipt.get("error", "unknown failure"), Code.INTEGRITY)
            return {"step": receipt["step"], "scope": args.scope, "passed": True,
                    "full_hashes": receipt["full_hashes"],
                    "source_provenance_verified": False,
                    "referenced_shards": receipt["referenced_shard_count"],
                    "evidence": str(args.output.absolute())}
        if args.operation == "register":
            print("Registration hashes all bundle files; provenance remains as supplied, not automatically verified.", file=sys.stderr)
            return registry.register(args.bundle, args.id, read_json(args.identity))
        if args.operation == "alias":
            registry.set_alias(args.name, args.target)
            return {"alias": args.name, "target": args.target}
        raise DeployError("DCP import is blocked: authenticated exporter/runtime selection and atomic export are not yet integrated; verify-dcp alone is not a model acceptance.", Code.UNSUPPORTED)
    if args.command == "resolve":
        snapshot = resolve(args.root, args.checkpoint, args.runtime, args.site, args.output,
                           mode=args.mode, allow_alias=args.allow_alias)
        return {"run_id": snapshot["run_id"], "checkpoint": snapshot["checkpoint"]["id"],
                "bundle_id": snapshot["checkpoint"]["bundle_id"], "state": "resolved", "run": str(args.output.absolute())}
    if args.command == "verify":
        if args.scope == "full":
            print("Full verification hashes model/runtime assets and executes an isolated metadata-only runtime probe; no model import.", file=sys.stderr)
        return verify(args.run, scope=args.scope)
    if args.command in {"status", "stop"}:
        snapshot = load_run(args.run)
        from .process import status, stop
        if args.command == "stop":
            return stop(args.run)
        result = status(args.run)
        if result.get("reason") == "No worker attempt" or result.get("state") in {None, "not_started"}:
            result.update(state="resolved", run_id=snapshot["run_id"])
        return result
    if args.command == "serve":
        load_run(args.run)
        raise DeployError("Serve is blocked: production training-source provenance, backbone identity and numerical acceptance gates are not yet integrated. Fake-worker lifecycle tests are not deployment evidence.", Code.NOT_READY)
    if args.command == "compare":
        load_run(args.run)
        raise DeployError("Compare integration is pending. Use the documented trusted runtime tool with explicit checkpoint/training source after device authorization; this command starts nothing.", Code.UNSUPPORTED)
    if args.command == "switch":
        raise DeployError("Switch/rollback is blocked until production serve acceptance and client session reset are integrated; no process was stopped.", Code.UNSUPPORTED)
    raise DeployError("Unknown command")


def main(argv=None):
    try:
        result = dispatch(parser().parse_args(argv))
        print(json.dumps({"status": "ok", "result": result}, sort_keys=True, allow_nan=False))
        return 0
    except DeployError as exc:
        print(json.dumps({"status": "error", "code": int(exc.code), "reason": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return int(exc.code)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"status": "error", "code": int(Code.CONFIG), "reason": f"{type(exc).__name__}: {exc}"}), file=sys.stderr)
        return int(Code.CONFIG)


if __name__ == "__main__":
    sys.exit(main())
