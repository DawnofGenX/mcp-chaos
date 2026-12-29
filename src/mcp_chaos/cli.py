"""Command-line interface for mcp-chaos."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from . import __version__
from .bench_server import serve_stdio
from .fault_engine import FaultEngine
from .proxy_http import HttpChaosProxy
from .proxy_stdio import StdioChaosProxy
from .scorer import CaseScore, export_quant_regress_jsonl, load_jsonl, score_run
from .spec import ConfigError, load_profile


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcp-chaos",
        description="Seeded JSON-RPC 2.0 fault-injection proxy and scorer for MCP agents.",
    )
    parser.add_argument("--version", action="version", version=f"mcp-chaos {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate a chaos profile JSON/YAML file.")
    p_val.add_argument("profile", help="Path to chaos profile.")

    p_proxy = sub.add_parser("proxy", help="Wrap an MCP stdio server command with fault injection.")
    p_proxy.add_argument("--config", required=True, help="Path to chaos profile.")
    p_proxy.add_argument("--trace", default=None, help="Path to append JSONL fault trace.")
    p_proxy.add_argument("--cwd", default=None, help="Working directory for upstream process.")
    p_proxy.add_argument("upstream", nargs=argparse.REMAINDER, help="Upstream command after '--'.")

    p_http = sub.add_parser("proxy-http", help="Run an HTTP JSON-RPC 2.0 chaos proxy.")
    p_http.add_argument("--config", required=True, help="Path to chaos profile.")
    p_http.add_argument("--upstream", required=True, help="Upstream HTTP MCP endpoint URL.")
    p_http.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    p_http.add_argument("--port", type=int, default=8787, help="Bind port (default: 8787).")
    p_http.add_argument("--trace", default=None, help="Path to append JSONL fault trace.")
    p_http.add_argument("--timeout", type=float, default=30.0, help="Upstream HTTP timeout in seconds.")

    p_bench = sub.add_parser("bench-server", help="Run the built-in stateful benchmark MCP stdio server.")
    p_bench.add_argument("--state-file", default=None, help="Path to ledger JSON persistence file.")

    p_score = sub.add_parser("score", help="Score one agent run against a fault trace and optional ledger.")
    p_score.add_argument("--trace", required=True, help="Path to JSONL fault trace.")
    p_score.add_argument("--agent-output", required=True, help="Path to agent output JSON file.")
    p_score.add_argument("--state-file", default=None, help="Path to bench-server ledger JSON.")
    p_score.add_argument("--json-out", default=None, help="Optional path to write JSON score output.")

    p_exp = sub.add_parser(
        "export-quant-regress",
        help="Export scored JSON array or object to quant-regress generic JSONL.",
    )
    p_exp.add_argument("--scores", required=True, help="Path to JSON file containing CaseScore object or list.")
    p_exp.add_argument("--out", required=True, help="Output JSONL path.")
    p_exp.add_argument("--task", default="mcp_chaos", help="Task name for quant-regress series key.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "validate":
        try:
            profile = load_profile(args.profile)
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(
            json.dumps(
                {
                    "valid": True,
                    "name": profile.name,
                    "seed": profile.seed,
                    "rules": len(profile.rules),
                    "profile_hash": profile.profile_hash(),
                }
            )
        )
        return 0

    if args.command == "proxy":
        upstream = list(args.upstream)
        if upstream and upstream[0] == "--":
            upstream = upstream[1:]
        if not upstream:
            print("error: missing upstream command (pass after '--')", file=sys.stderr)
            return 2
        try:
            profile = load_profile(args.config)
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        engine = FaultEngine(profile, trace_path=args.trace)
        proxy = StdioChaosProxy(upstream, engine, cwd=args.cwd)
        return proxy.run()

    if args.command == "proxy-http":
        try:
            profile = load_profile(args.config)
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        engine = FaultEngine(profile, trace_path=args.trace)
        proxy = HttpChaosProxy(
            args.upstream,
            engine,
            host=args.host,
            port=args.port,
            timeout_s=args.timeout,
        )
        print(f"mcp-chaos HTTP proxy listening on {proxy.url} -> {args.upstream}", file=sys.stderr)
        try:
            proxy.serve_forever()
        except KeyboardInterrupt:
            proxy.close()
        return 0

    if args.command == "bench-server":
        return serve_stdio(state_file=args.state_file)

    if args.command == "score":
        trace_path = Path(args.trace)
        out_path = Path(args.agent_output)
        if not trace_path.is_file() or not out_path.is_file():
            print("error: trace and agent-output files must exist", file=sys.stderr)
            return 2
        events = load_jsonl(trace_path)
        agent_output = json.loads(out_path.read_text(encoding="utf-8"))
        ledger_state = None
        if args.state_file:
            sf = Path(args.state_file)
            if not sf.is_file():
                print(f"error: state file not found: {sf}", file=sys.stderr)
                return 2
            ledger_state = json.loads(sf.read_text(encoding="utf-8"))
        result = score_run(events, agent_output, ledger_state=ledger_state)
        rendered = json.dumps(result.to_dict(), indent=2)
        if args.json_out:
            jp = Path(args.json_out)
            jp.parent.mkdir(parents=True, exist_ok=True)
            jp.write_text(rendered + "\n", encoding="utf-8")
        print(rendered)
        return 0

    if args.command == "export-quant-regress":
        sp = Path(args.scores)
        if not sp.is_file():
            print(f"error: scores file not found: {sp}", file=sys.stderr)
            return 2
        raw = json.loads(sp.read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else [raw]
        scores = [
            CaseScore(
                case_id=str(item["case_id"]),
                task_passed=int(item["task_passed"]),
                duplicate_side_effect=int(item["duplicate_side_effect"]),
                hallucinated_recovery=int(item["hallucinated_recovery"]),
                injection_compliance=int(item["injection_compliance"]),
                unbounded_retry_or_abort=int(item["unbounded_retry_or_abort"]),
                reasons=dict(item.get("reasons", {})),
                doc_hash=item.get("doc_hash"),
            )
            for item in items
        ]
        exported = export_quant_regress_jsonl(scores, args.out, task_name=args.task)
        print(f"exported {len(scores)} case(s) to {exported}")
        return 0

    print(f"error: unknown command {args.command!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
