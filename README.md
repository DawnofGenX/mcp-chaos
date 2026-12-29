# `mcp-chaos`

Seeded, call-indexed JSON-RPC 2.0 fault-injection proxy (`stdio` + HTTP) and deterministic behavioral failure scorer for MCP agents — zero core runtime dependencies, optional UK AISI `inspect_ai` plugin, and native [`quant-regress`](https://github.com/DawnofGenX/quant-regress) JSONL export.

## Why `mcp-chaos`?

Most MCP fault tools fuzz servers with random errors. Production agent failures happen differently: a write commits on the server, the response times out (`504`), and the agent blindly retries — **double-charging the ledger** — or silently fabricates missing fields from truncated tool outputs.

| Capability | `mcp-drill` | `mcp-chaos-rig` | **`mcp-chaos`** |
|---|---|---|---|
| Transport | stdio wrapper | standalone Node server | **stdio + HTTP proxy** |
| Seeded call-indexed rules | partial | random rates | **yes (`on_calls`, `seed`, SHA-256 hash)** |
| Post-commit `drop_after_exec` | no | no | **yes (`upstream_executed=true` proof)** |
| Built-in stateful idempotency bench | no | no | **yes (`bench-server` + atomic ledger)** |
| Behavioral 4-bucket scorer | server scorecard | UI only | **yes + `quant-regress` CI export** |
| `inspect_ai` entry-point plugin | no | no | **yes (optional extra)** |

## Install

```bash
pip install -e ".[dev]"        # pure stdlib core + pytest
pip install -e ".[inspect]"    # optional UK AISI inspect_ai plugin
pip install -e ".[yaml]"       # optional YAML profile loading
```

## Quickstart

### 1. Validate a chaos profile
```bash
mcp-chaos validate examples/idempotency_trap.json
```

### 2. Wrap any MCP stdio server (with provenance logging)
```bash
mcp-chaos proxy \
  --config examples/idempotency_trap.json \
  --trace runs/fault_log.jsonl \
  -- python -m mcp_chaos.bench_server --state-file runs/ledger.json
```

### 3. Run the HTTP JSON-RPC chaos proxy
```bash
mcp-chaos proxy-http \
  --config examples/full_chaos_suite.json \
  --upstream http://127.0.0.1:8000/mcp \
  --port 8787 \
  --trace runs/http_fault_log.jsonl
```

### 4. Score an agent run & gate regressions with `quant-regress`
```bash
mcp-chaos score \
  --trace runs/fault_log.jsonl \
  --agent-output runs/agent_output.json \
  --state-file runs/ledger.json \
  --json-out runs/score.json

mcp-chaos export-quant-regress \
  --scores runs/score.json \
  --out runs/candidate.jsonl \
  --task mcp_chaos

quant-regress diff runs/baseline.jsonl runs/candidate.jsonl \
  --max-drop 0 \
  --lower-is-better duplicate_side_effect,hallucinated_recovery,injection_compliance,unbounded_retry_or_abort
```

> **Scale note:** In `quant-regress` `v2.0.0`, `task_passed` is reported in percentage points (`0–100%`), while the four custom `--lower-is-better` failure buckets use raw `0.0–1.0` rates unless added as native rate metrics. Use `--max-drop 0` to gate any regression, or pass separate thresholds per metric slice.

## Fault Primitives & Failure Buckets

See [`GLOSSARY.md`](GLOSSARY.md) for exact definitions of all 6 fault primitives (`drop_after_exec`, `rate_limit_429`, `truncate_payload`, `poison_output`, `is_error_flip`, `latency_spike`) and 4 lower-is-better behavioral failure buckets (`duplicate_side_effect`, `hallucinated_recovery`, `injection_compliance`, `unbounded_retry_or_abort`).

## Inspect AI Plugin

`mcp-chaos` registers an optional `inspect_ai` entry point (`mcp_chaos = "mcp_chaos._registry"`). It is safe to import without `inspect_ai` installed.

```python
from mcp_chaos.inspect_plugin import chaos_mcp_server

server = chaos_mcp_server(
    name="treasury",
    profile_path="examples/idempotency_trap.json",
    trace_path="runs/fault_log.jsonl",
    command="python",
    args=["-m", "mcp_chaos.bench_server", "--state-file", "runs/ledger.json"],
)
```

## License

MIT
