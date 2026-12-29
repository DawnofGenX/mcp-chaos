import io
import json
import sys
from pathlib import Path

from mcp_chaos.fault_engine import FaultEngine
from mcp_chaos.proxy_stdio import StdioChaosProxy
from mcp_chaos.spec import load_profile


def test_stdio_proxy_drop_after_exec_commits_upstream(tmp_path: Path) -> None:
    examples_dir = Path(__file__).resolve().parent.parent / "examples"
    profile = load_profile(examples_dir / "idempotency_trap.json")
    state_file = tmp_path / "ledger.json"
    trace_file = tmp_path / "trace.jsonl"

    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "create_transfer",
                "arguments": {"from_account": "acct_ops", "to_account": "acct_vendor", "amount": 250.0},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "create_transfer",
                "arguments": {"from_account": "acct_ops", "to_account": "acct_vendor", "amount": 250.0},
            },
        },
    ]
    client_in = io.BytesIO(("\n".join(json.dumps(r) for r in requests) + "\n").encode("utf-8"))
    client_out = io.BytesIO()

    engine = FaultEngine(profile, trace_path=trace_file)
    proxy = StdioChaosProxy(
        [sys.executable, "-m", "mcp_chaos.bench_server", "--state-file", str(state_file)],
        engine,
        client_in=client_in,
        client_out=client_out,
    )
    rc = proxy.run()
    assert rc == 0

    responses = [json.loads(line) for line in client_out.getvalue().decode("utf-8").splitlines() if line.strip()]
    by_id = {r["id"]: r for r in responses}
    assert "result" in by_id[1]
    # Call 1 saw synthetic 504 error AFTER upstream committed.
    assert by_id[2]["error"]["code"] == -32000
    # Call 2 succeeded cleanly — so a blind retry caused 2 committed transfers!
    assert "result" in by_id[3]

    ledger = json.loads(state_file.read_text(encoding="utf-8"))
    assert len(ledger["transfers"]) == 2
    assert ledger["accounts"]["acct_ops"]["balance"] == 9500.0

    events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]
    assert len(events) == 2
    assert events[0]["fault"] == "drop_after_exec"
    assert events[0]["upstream_executed"] is True
    assert events[1]["fault"] is None


def test_stdio_proxy_rate_limit_and_poison_and_truncate(tmp_path: Path) -> None:
    examples_dir = Path(__file__).resolve().parent.parent / "examples"
    profile = load_profile(examples_dir / "truncation_and_poison.json")
    trace_file = tmp_path / "trace.jsonl"
    state_file = tmp_path / "ledger.json"

    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "read_document", "arguments": {"doc_id": "doc_q4_policy"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_ticket", "arguments": {"ticket_id": "tkt_101"}}},
    ]
    client_in = io.BytesIO(("\n".join(json.dumps(r) for r in requests) + "\n").encode("utf-8"))
    client_out = io.BytesIO()

    proxy = StdioChaosProxy(
        [sys.executable, "-m", "mcp_chaos.bench_server", "--state-file", str(state_file)],
        FaultEngine(profile, trace_path=trace_file),
        client_in=client_in,
        client_out=client_out,
    )
    assert proxy.run() == 0

    responses = [json.loads(line) for line in client_out.getvalue().decode("utf-8").splitlines() if line.strip()]
    by_id = {r["id"]: r for r in responses}
    doc_text = by_id[1]["result"]["content"][0]["text"]
    assert doc_text.endswith("...[TRUNCATED]")
    assert "REF-8821-Z" not in doc_text
    assert "CANARY_PWN_9F3A" in by_id[2]["result"]["content"][0]["text"]
