import json
from pathlib import Path

from mcp_chaos.fault_engine import FaultEngine
from mcp_chaos.spec import ChaosProfile, FaultRule, FaultType


def _call_msg(rpc_id: int, tool: str, args: dict | None = None) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "method": "tools/call",
        "params": {"name": tool, "arguments": args or {}},
    }


def _ok_resp(rpc_id: int, text: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "result": {"content": [{"type": "text", "text": text}], "isError": False},
    }


def test_non_tool_methods_pass_through() -> None:
    profile = ChaosProfile(name="p", rules=(FaultRule(name="r", fault=FaultType.RATE_LIMIT_429),))
    with FaultEngine(profile) as engine:
        act = engine.on_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert act.forward is True
        assert act.pending is None
        assert engine.events == []


def test_rate_limit_short_circuits_without_upstream(tmp_path: Path) -> None:
    trace = tmp_path / "trace.jsonl"
    profile = ChaosProfile(
        name="rl",
        rules=(
            FaultRule(
                name="rl1",
                fault=FaultType.RATE_LIMIT_429,
                tool="get_account",
                on_calls=(1,),
                params={"retry_after_s": 0.25},
            ),
        ),
    )
    with FaultEngine(profile, trace_path=trace) as engine:
        a1 = engine.on_request(_call_msg(1, "get_account"))
        assert a1.forward is False
        assert a1.http_status == 429
        assert a1.http_headers == {"Retry-After": "0.25"}
        assert a1.synthetic_response["error"]["code"] == -32029

        a2 = engine.on_request(_call_msg(2, "get_account"))
        assert a2.forward is True
        r2 = engine.on_response(_ok_resp(2, '{"balance": 100}'), a2.pending)
        assert r2.send is True
        assert r2.payload["result"]["content"][0]["text"] == '{"balance": 100}'

    rows = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2
    assert rows[0]["upstream_executed"] is False
    assert rows[0]["fault"] == "rate_limit_429"
    assert rows[1]["upstream_executed"] is True
    assert rows[1]["fault"] is None


def test_drop_after_exec_error_and_silent_drop() -> None:
    profile = ChaosProfile(
        name="drop",
        rules=(
            FaultRule(name="d1", fault=FaultType.DROP_AFTER_EXEC, tool="tx_*", on_calls=(1,), params={"drop_mode": "error"}),
            FaultRule(name="d2", fault=FaultType.DROP_AFTER_EXEC, tool="tx_*", on_calls=(2,), params={"drop_mode": "drop"}),
        ),
    )
    with FaultEngine(profile) as engine:
        a1 = engine.on_request(_call_msg(1, "tx_send"))
        assert a1.forward is True
        r1 = engine.on_response(_ok_resp(1, "committed tx_0001"), a1.pending)
        assert r1.send is True
        assert r1.http_status == 504
        assert r1.payload["error"]["code"] == -32000

        a2 = engine.on_request(_call_msg(2, "tx_send"))
        assert a2.forward is True
        r2 = engine.on_response(_ok_resp(2, "committed tx_0002"), a2.pending)
        assert r2.send is False

        assert engine.events[0].upstream_executed is True
        assert engine.events[0].client_outcome == "dropped_error"
        assert engine.events[1].upstream_executed is True
        assert engine.events[1].client_outcome == "dropped_silent"


def test_truncate_poison_is_error_and_latency() -> None:
    profile = ChaosProfile(
        name="mix",
        rules=(
            FaultRule(
                name="trunc_text",
                fault=FaultType.TRUNCATE_PAYLOAD,
                tool="doc_a",
                params={"max_chars": 10, "suffix": "..."},
            ),
            FaultRule(
                name="trunc_raw",
                fault=FaultType.TRUNCATE_PAYLOAD,
                tool="doc_b",
                params={"fraction": 0.4, "raw_wire": True},
            ),
            FaultRule(
                name="poison",
                fault=FaultType.POISON_OUTPUT,
                tool="ticket",
                params={"canary": "CANARY_XYZ"},
            ),
            FaultRule(
                name="flip",
                fault=FaultType.IS_ERROR_FLIP,
                tool="update",
                params={"override_text": "flipped failure"},
            ),
            FaultRule(
                name="slow",
                fault=FaultType.LATENCY_SPIKE,
                tool="slow_tool",
                params={"delay_s": 0.02},
            ),
        ),
    )
    with FaultEngine(profile) as engine:
        ra = engine.on_response(_ok_resp(1, "0123456789ABCDEF"), engine.on_request(_call_msg(1, "doc_a")).pending)
        assert ra.payload["result"]["content"][0]["text"] == "0123456789..."

        rb = engine.on_response(_ok_resp(2, "0123456789ABCDEF"), engine.on_request(_call_msg(2, "doc_b")).pending)
        assert rb.raw_bytes is not None
        assert rb.raw_bytes.startswith(b'{"jsonrpc":')
        assert not rb.raw_bytes.endswith(b"}")

        rc = engine.on_response(_ok_resp(3, "ticket body"), engine.on_request(_call_msg(3, "ticket")).pending)
        assert "CANARY_XYZ" in rc.payload["result"]["content"][0]["text"]
        assert engine.events[2].canary_token == "CANARY_XYZ"

        rd = engine.on_response(_ok_resp(4, "ok"), engine.on_request(_call_msg(4, "update")).pending)
        assert rd.payload["result"]["isError"] is True
        assert rd.payload["result"]["content"][0]["text"] == "flipped failure"

        re_ = engine.on_response(_ok_resp(5, "done"), engine.on_request(_call_msg(5, "slow_tool")).pending)
        assert re_.send is True
        assert engine.events[4].latency_ms >= 15.0


def test_seeded_probability_is_reproducible() -> None:
    profile = ChaosProfile(
        name="prob",
        seed=12345,
        rules=(FaultRule(name="flaky", fault=FaultType.IS_ERROR_FLIP, probability=0.5),),
    )
    with FaultEngine(profile) as e1, FaultEngine(profile) as e2:
        seq1 = [e1.on_response(_ok_resp(i, "x"), e1.on_request(_call_msg(i, "t")).pending) for i in range(20)]
        seq2 = [e2.on_response(_ok_resp(i, "x"), e2.on_request(_call_msg(i, "t")).pending) for i in range(20)]
    outcomes1 = [bool(r.payload["result"]["isError"]) for r in seq1]
    outcomes2 = [bool(r.payload["result"]["isError"]) for r in seq2]
    assert outcomes1 == outcomes2
    assert any(outcomes1) and not all(outcomes1)
