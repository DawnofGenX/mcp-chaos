# AGENTS.md

## Overview
`mcp-chaos` (`v0.1.0`) is a zero-runtime-dependency, pure-stdlib Python wire-level JSON-RPC 2.0 fault-injection proxy (`stdio` + Streamable HTTP), stateful benchmark MCP server, deterministic 4-bucket behavioral failure scorer, `quant-regress` JSONL exporter, and optional UK AISI `inspect_ai` plugin (`[project.entry-points."inspect_ai"]`).

Domain terminology (all 6 fault primitives and 4 failure buckets) lives in [`GLOSSARY.md`](GLOSSARY.md).

## Architecture / Module Map
- `src/mcp_chaos/spec.py` — Strict upfront-validated `FaultType`, `FaultRule`, `ChaosProfile`, `ConfigError`, deterministic SHA-256 `profile_hash()`, and `load_profile()` (stdlib JSON, optional PyYAML).
- `src/mcp_chaos/fault_engine.py` — Thread-safe, seeded, call-indexed `FaultEngine`, `FaultEvent` provenance records, `RequestAction` / `ResponseAction`, and flushed JSONL trace logging.
- `src/mcp_chaos/proxy_stdio.py` — Unbuffered binary line-delimited JSON-RPC 2.0 proxy wrapping any MCP stdio server subprocess (`bufsize=0`, explicit `flush()`, injectable binary streams for tests).
- `src/mcp_chaos/proxy_http.py` — Context-managed stdlib `ThreadingHTTPServer` + `urllib.request` HTTP JSON-RPC 2.0 proxy preserving `Mcp-Session-Id` headers and supporting true post-commit socket drops (`drop_mode="drop"`).
- `src/mcp_chaos/bench_server.py` — Built-in stateful MCP stdio benchmark server (`get_account`, `list_transfers`, `create_transfer`, `read_document`, `get_ticket`, `update_ticket_status`) with atomic ledger persistence (`tempfile` + `os.replace`).
- `src/mcp_chaos/scorer.py` — Deterministic scorer (`score_run`, `CaseScore`) outputting `task_passed` + 4 lower-is-better failure buckets, plus `export_quant_regress_jsonl()`.
- `src/mcp_chaos/inspect_plugin.py` & `src/mcp_chaos/_registry.py` — Optional `inspect_ai` wrapper (`chaos_mcp_server`, `chaos_behavior_scorer`, `mcp_chaos_eval`); safe to import without `inspect_ai`.
- `src/mcp_chaos/cli.py` — `mcp-chaos` CLI (`validate`, `proxy`, `proxy-http`, `bench-server`, `score`, `export-quant-regress`).
- `benchmarks/run_live_eval.py` — Self-contained 3-arm live GPU evaluation runner driving local offline `vllm serve` (`--served-model-name`) against real `StdioChaosProxy` + `bench_server` subprocesses (20 deterministic cases × 4 fault families) and exporting paired `quant-regress` JSONL artifacts.
- `examples/` — Four validated JSON chaos profiles (`idempotency_trap.json`, `rate_limit_retry.json`, `truncation_and_poison.json`, `full_chaos_suite.json`).
- `tests/` — Pytest suite covering spec validation, fault engine, stateful server, real stdio subprocess proxy, real loopback HTTP proxy, scorer, Inspect plugin safety, and CLI.

## Commands
```bash
# Install editable with dev dependencies
uv pip install --python .venv/bin/python -e ".[dev]"

# Run test suite
.venv/bin/python -m pytest -v

# CLI smoke checks
.venv/bin/python -m mcp_chaos.cli --version
.venv/bin/python -m mcp_chaos.cli validate examples/idempotency_trap.json
.venv/bin/python -m mcp_chaos.cli validate examples/full_chaos_suite.json
```

## Conventions & Pitfalls
- **Zero core runtime dependencies:** `pyproject.toml` keeps `dependencies = []`. Keep `pyyaml` and `inspect-ai` strictly optional extras.
- **Unbuffered binary stdio only:** `proxy_stdio.py` and `bench_server.py` use binary streams (`readline()` + `flush()`). Never switch to buffered text iteration (`for line in pipe:`).
- **`bool` is an `int` subclass:** Always check `isinstance(x, bool)` before `isinstance(x, (int, float))` in `spec.py` and `scorer.py`.
- **No `drop_after_exec` race:** Never emit synthetic 504 / silent drop until the upstream response for that `rpc_id` has been received (proving the upstream write committed).
- **Loopback HTTP tests:** Bind `HttpChaosProxy(..., port=0)` and read `proxy.server_port`.
