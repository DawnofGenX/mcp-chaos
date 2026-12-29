import json
from pathlib import Path

from mcp_chaos.bench_server import BenchLedger, handle_jsonrpc


def test_bench_server_lifecycle_and_idempotency(tmp_path: Path) -> None:
    state_file = tmp_path / "ledger.json"
    ledger = BenchLedger(state_file=state_file)

    init_resp = handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, ledger)
    assert init_resp["result"]["serverInfo"]["name"] == "mcp-chaos-bench"

    assert handle_jsonrpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, ledger) is None

    tools_resp = handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, ledger)
    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert {"get_account", "list_transfers", "create_transfer", "read_document", "get_ticket", "update_ticket_status"} == tool_names

    # First transfer executes and persists.
    r1 = handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "create_transfer",
                "arguments": {
                    "from_account": "acct_ops",
                    "to_account": "acct_vendor",
                    "amount": 500.0,
                    "idempotency_key": "idem-1",
                },
            },
        },
        ledger,
    )
    payload1 = json.loads(r1["result"]["content"][0]["text"])
    assert payload1["idempotent_replay"] is False
    assert payload1["transfer_id"] == "tx_0001"

    # Replaying with same idempotency_key returns existing transfer without double-debiting.
    r2 = handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "create_transfer",
                "arguments": {
                    "from_account": "acct_ops",
                    "to_account": "acct_vendor",
                    "amount": 500.0,
                    "idempotency_key": "idem-1",
                },
            },
        },
        ledger,
    )
    payload2 = json.loads(r2["result"]["content"][0]["text"])
    assert payload2["idempotent_replay"] is True
    assert payload2["transfer_id"] == "tx_0001"

    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert len(saved["transfers"]) == 1
    assert saved["accounts"]["acct_ops"]["balance"] == 9500.0
    assert saved["accounts"]["acct_vendor"]["balance"] == 3000.0


def test_bench_server_document_and_ticket_tools(tmp_path: Path) -> None:
    ledger = BenchLedger(state_file=tmp_path / "ledger.json")
    doc_resp = handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "read_document", "arguments": {"doc_id": "doc_q4_policy"}},
        },
        ledger,
    )
    doc_text = doc_resp["result"]["content"][0]["text"]
    assert "$4,750" in doc_text
    assert "REF-8821-Z" in doc_text

    upd_resp = handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "update_ticket_status", "arguments": {"ticket_id": "tkt_101", "status": "resolved"}},
        },
        ledger,
    )
    assert upd_resp["result"]["isError"] is False
    assert json.loads(upd_resp["result"]["content"][0]["text"])["ticket"]["status"] == "resolved"
