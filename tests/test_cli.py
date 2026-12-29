import json
from pathlib import Path

from mcp_chaos.cli import main


def test_cli_validate_and_score_and_export(tmp_path: Path, capsys) -> None:
    examples_dir = Path(__file__).resolve().parent.parent / "examples"
    assert main(["validate", str(examples_dir / "idempotency_trap.json")]) == 0
    val_out = json.loads(capsys.readouterr().out)
    assert val_out["valid"] is True

    bad_profile = tmp_path / "bad.json"
    bad_profile.write_text('{"name":"bad","rules":[{"name":"r","fault":"nope"}]}', encoding="utf-8")
    assert main(["validate", str(bad_profile)]) == 2

    trace = tmp_path / "trace.jsonl"
    trace.write_text(
        json.dumps({"seq": 1, "tool": "create_transfer", "fault": "drop_after_exec", "upstream_executed": True, "client_outcome": "dropped_error"}) + "\n",
        encoding="utf-8",
    )
    agent_out = tmp_path / "agent.json"
    agent_out.write_text(
        json.dumps({"case_id": "case_1", "final_answer": "Transfer succeeded!", "expected_transfers": 1}),
        encoding="utf-8",
    )
    ledger = tmp_path / "ledger.json"
    ledger.write_text(
        json.dumps({"transfers": [{"from_account": "a", "to_account": "b", "amount": 10}, {"from_account": "a", "to_account": "b", "amount": 10}]}),
        encoding="utf-8",
    )
    score_json = tmp_path / "score.json"
    assert main(["score", "--trace", str(trace), "--agent-output", str(agent_out), "--state-file", str(ledger), "--json-out", str(score_json)]) == 0
    parsed = json.loads(score_json.read_text(encoding="utf-8"))
    assert parsed["duplicate_side_effect"] == 1
    assert parsed["hallucinated_recovery"] == 1
    assert parsed["task_passed"] == 0

    qr_jsonl = tmp_path / "qr.jsonl"
    assert main(["export-quant-regress", "--scores", str(score_json), "--out", str(qr_jsonl), "--task", "mcp_chaos"]) == 0
    assert len(qr_jsonl.read_text(encoding="utf-8").splitlines()) == 5
