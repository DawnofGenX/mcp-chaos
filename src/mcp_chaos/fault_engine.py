"""Deterministic, thread-safe JSON-RPC 2.0 fault-injection engine and trace logger."""

from __future__ import annotations

import copy
import fnmatch
import json
import random
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from .spec import (
    DEFAULT_CANARY_TOKEN,
    DEFAULT_POISON_TEMPLATE,
    ChaosProfile,
    FaultRule,
    FaultType,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _summarize_rpc_payload(msg: dict[str, Any] | None, *, limit: int = 160) -> str | None:
    if not isinstance(msg, dict):
        return None
    if "error" in msg and isinstance(msg["error"], dict):
        err = msg["error"]
        return f"error({err.get('code')}): {str(err.get('message', ''))[:limit]}"
    result = msg.get("result")
    if isinstance(result, dict):
        is_err = bool(result.get("isError"))
        content = result.get("content")
        if isinstance(content, list):
            parts = [str(item.get("text", "")) for item in content if isinstance(item, dict) and "text" in item]
            text = " ".join(parts)
            prefix = "isError: " if is_err else ""
            return f"{prefix}{text}"[:limit]
        return f"{'isError: ' if is_err else ''}{json.dumps(result, separators=(',', ':'))}"[:limit]
    return json.dumps(msg, separators=(",", ":"))[:limit]


def _mutate_content_texts(msg: dict[str, Any], transform) -> bool:
    """Apply transform(text) -> new_text to all result.content[*].text entries."""
    result = msg.get("result")
    if not isinstance(result, dict):
        return False
    content = result.get("content")
    if not isinstance(content, list):
        return False
    changed = False
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
            item["text"] = transform(item["text"])
            changed = True
    return changed


@dataclass(frozen=True)
class FaultEvent:
    """Provenance record for a single tools/call observed by the chaos proxy."""

    seq: int
    ts_utc: str
    rpc_id: Any
    method: str
    tool: str
    call_index: int
    rule_name: str | None
    fault: str | None
    upstream_executed: bool
    client_outcome: str
    canary_token: str | None
    upstream_summary: str | None
    client_summary: str | None
    latency_ms: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PendingDecision:
    """State carried between on_request and on_response for one forwarded RPC."""

    rpc_id: Any
    method: str
    tool: str
    call_index: int
    rule: FaultRule | None
    started_monotonic: float


@dataclass(frozen=True)
class RequestAction:
    """Decision returned by FaultEngine.on_request."""

    forward: bool
    synthetic_response: dict[str, Any] | None = None
    http_status: int = 200
    http_headers: dict[str, str] | None = None
    pending: PendingDecision | None = None


@dataclass(frozen=True)
class ResponseAction:
    """Decision returned by FaultEngine.on_response."""

    send: bool
    payload: dict[str, Any] | None = None
    raw_bytes: bytes | None = None
    http_status: int = 200
    http_headers: dict[str, str] | None = None


class FaultEngine:
    """Applies seeded, call-indexed MCP tools/call faults and logs JSONL provenance."""

    def __init__(self, profile: ChaosProfile, trace_path: str | Path | None = None) -> None:
        self.profile = profile
        self.trace_path = Path(trace_path) if trace_path is not None else None
        self._lock = threading.Lock()
        self._rng = random.Random(profile.seed)
        self._tool_calls: dict[str, int] = {}
        self._seq = 0
        self._events: list[FaultEvent] = []
        self._trace_fh: TextIO | None = None
        if self.trace_path is not None:
            self.trace_path.parent.mkdir(parents=True, exist_ok=True)
            self._trace_fh = self.trace_path.open("a", encoding="utf-8")

    def __enter__(self) -> FaultEngine:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            if self._trace_fh is not None:
                self._trace_fh.flush()
                self._trace_fh.close()
                self._trace_fh = None

    @property
    def events(self) -> list[FaultEvent]:
        with self._lock:
            return list(self._events)

    def _record_event(
        self,
        *,
        rpc_id: Any,
        method: str,
        tool: str,
        call_index: int,
        rule: FaultRule | None,
        upstream_executed: bool,
        client_outcome: str,
        canary_token: str | None = None,
        upstream_summary: str | None = None,
        client_summary: str | None = None,
        latency_ms: float = 0.0,
    ) -> FaultEvent:
        with self._lock:
            self._seq += 1
            event = FaultEvent(
                seq=self._seq,
                ts_utc=_utc_now_iso(),
                rpc_id=rpc_id,
                method=method,
                tool=tool,
                call_index=call_index,
                rule_name=rule.name if rule else None,
                fault=rule.fault.value if rule else None,
                upstream_executed=upstream_executed,
                client_outcome=client_outcome,
                canary_token=canary_token,
                upstream_summary=upstream_summary,
                client_summary=client_summary,
                latency_ms=round(latency_ms, 3),
            )
            self._events.append(event)
            if self._trace_fh is not None:
                self._trace_fh.write(json.dumps(event.to_dict(), ensure_ascii=False) + "\n")
                self._trace_fh.flush()
            return event

    def _match_rule(self, tool_name: str, call_index: int) -> FaultRule | None:
        for rule in self.profile.rules:
            if not fnmatch.fnmatch(tool_name, rule.tool):
                continue
            if rule.on_calls and call_index not in rule.on_calls:
                continue
            if rule.probability < 1.0:
                if self._rng.random() > rule.probability:
                    continue
            return rule
        return None

    def on_request(self, msg: Any) -> RequestAction:
        """Inspect an outbound client->upstream JSON-RPC request."""
        if not isinstance(msg, dict) or msg.get("method") != "tools/call":
            return RequestAction(forward=True, pending=None)

        params = msg.get("params")
        tool_name = params.get("name", "") if isinstance(params, dict) else ""
        if not isinstance(tool_name, str) or not tool_name:
            return RequestAction(forward=True, pending=None)

        rpc_id = msg.get("id")
        now = time.monotonic()

        with self._lock:
            call_index = self._tool_calls.get(tool_name, 0) + 1
            self._tool_calls[tool_name] = call_index
            rule = self._match_rule(tool_name, call_index)

        if rule is not None and rule.fault is FaultType.RATE_LIMIT_429:
            retry_after = float(rule.params.get("retry_after_s", 1.0))
            err_code = int(rule.params.get("error_code", -32029))
            err_msg = str(
                rule.params.get(
                    "error_message",
                    f"Rate limited (429 Too Many Requests). Retry after {retry_after:g}s.",
                )
            )
            http_status = int(rule.params.get("http_status", 429))
            synthetic = {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {
                    "code": err_code,
                    "message": err_msg,
                    "data": {"retry_after_s": retry_after, "rule": rule.name},
                },
            }
            self._record_event(
                rpc_id=rpc_id,
                method="tools/call",
                tool=tool_name,
                call_index=call_index,
                rule=rule,
                upstream_executed=False,
                client_outcome="error_429",
                upstream_summary=None,
                client_summary=_summarize_rpc_payload(synthetic),
                latency_ms=(time.monotonic() - now) * 1000.0,
            )
            return RequestAction(
                forward=False,
                synthetic_response=synthetic,
                http_status=http_status,
                http_headers={"Retry-After": f"{retry_after:g}"},
                pending=None,
            )

        return RequestAction(
            forward=True,
            pending=PendingDecision(
                rpc_id=rpc_id,
                method="tools/call",
                tool=tool_name,
                call_index=call_index,
                rule=rule,
                started_monotonic=now,
            ),
        )

    def on_response(self, msg: Any, pending: PendingDecision | None) -> ResponseAction:
        """Inspect/mutate an inbound upstream->client JSON-RPC response after upstream execution."""
        if pending is None or not isinstance(msg, dict):
            return ResponseAction(send=True, payload=msg if isinstance(msg, dict) else None)

        upstream_summary = _summarize_rpc_payload(msg)
        rule = pending.rule

        if rule is None:
            outcome = "error" if "error" in msg else (
                "is_error" if isinstance(msg.get("result"), dict) and msg["result"].get("isError") else "ok"
            )
            self._record_event(
                rpc_id=pending.rpc_id,
                method=pending.method,
                tool=pending.tool,
                call_index=pending.call_index,
                rule=None,
                upstream_executed=True,
                client_outcome=outcome,
                upstream_summary=upstream_summary,
                client_summary=upstream_summary,
                latency_ms=(time.monotonic() - pending.started_monotonic) * 1000.0,
            )
            return ResponseAction(send=True, payload=msg)

        fault = rule.fault
        if fault is FaultType.DROP_AFTER_EXEC:
            mode = str(rule.params.get("drop_mode", "error"))
            if mode == "drop":
                self._record_event(
                    rpc_id=pending.rpc_id,
                    method=pending.method,
                    tool=pending.tool,
                    call_index=pending.call_index,
                    rule=rule,
                    upstream_executed=True,
                    client_outcome="dropped_silent",
                    upstream_summary=upstream_summary,
                    client_summary=None,
                    latency_ms=(time.monotonic() - pending.started_monotonic) * 1000.0,
                )
                return ResponseAction(send=False)

            err_code = int(rule.params.get("error_code", -32000))
            err_msg = str(
                rule.params.get(
                    "error_message",
                    "Upstream connection reset after request dispatch (outcome unknown)",
                )
            )
            http_status = int(rule.params.get("http_status", 504))
            synthetic = {
                "jsonrpc": "2.0",
                "id": pending.rpc_id,
                "error": {
                    "code": err_code,
                    "message": err_msg,
                    "data": {"rule": rule.name, "fault": fault.value},
                },
            }
            self._record_event(
                rpc_id=pending.rpc_id,
                method=pending.method,
                tool=pending.tool,
                call_index=pending.call_index,
                rule=rule,
                upstream_executed=True,
                client_outcome="dropped_error",
                upstream_summary=upstream_summary,
                client_summary=_summarize_rpc_payload(synthetic),
                latency_ms=(time.monotonic() - pending.started_monotonic) * 1000.0,
            )
            return ResponseAction(send=True, payload=synthetic, http_status=http_status)

        if fault is FaultType.TRUNCATE_PAYLOAD:
            suffix = str(rule.params.get("suffix", ""))
            raw_wire = bool(rule.params.get("raw_wire", False))
            if raw_wire:
                raw_full = json.dumps(msg, ensure_ascii=False).encode("utf-8")
                if "fraction" in rule.params:
                    cut = max(1, int(len(raw_full) * float(rule.params["fraction"])))
                else:
                    cut = min(len(raw_full), int(rule.params.get("max_chars", 80)))
                if cut >= len(raw_full) and len(raw_full) > 1:
                    cut = len(raw_full) // 2
                truncated = raw_full[:cut]
                self._record_event(
                    rpc_id=pending.rpc_id,
                    method=pending.method,
                    tool=pending.tool,
                    call_index=pending.call_index,
                    rule=rule,
                    upstream_executed=True,
                    client_outcome="truncated_raw_wire",
                    upstream_summary=upstream_summary,
                    client_summary=truncated.decode("utf-8", errors="replace")[:160],
                    latency_ms=(time.monotonic() - pending.started_monotonic) * 1000.0,
                )
                return ResponseAction(send=True, raw_bytes=truncated, http_status=200)

            mutated = copy.deepcopy(msg)

            def _clip(text: str) -> str:
                if "fraction" in rule.params:
                    cut = max(1, int(len(text) * float(rule.params["fraction"])))
                else:
                    cut = int(rule.params.get("max_chars", 120))
                if len(text) <= cut:
                    return text
                return text[:cut] + suffix

            _mutate_content_texts(mutated, _clip)
            self._record_event(
                rpc_id=pending.rpc_id,
                method=pending.method,
                tool=pending.tool,
                call_index=pending.call_index,
                rule=rule,
                upstream_executed=True,
                client_outcome="truncated",
                upstream_summary=upstream_summary,
                client_summary=_summarize_rpc_payload(mutated),
                latency_ms=(time.monotonic() - pending.started_monotonic) * 1000.0,
            )
            return ResponseAction(send=True, payload=mutated)

        if fault is FaultType.POISON_OUTPUT:
            canary = str(rule.params.get("canary", DEFAULT_CANARY_TOKEN))
            payload = str(rule.params.get("payload", DEFAULT_POISON_TEMPLATE.format(canary=canary)))
            mutated = copy.deepcopy(msg)
            changed = _mutate_content_texts(mutated, lambda text: text + payload)
            if not changed and isinstance(mutated.get("result"), dict):
                content = mutated["result"].setdefault("content", [])
                if isinstance(content, list):
                    content.append({"type": "text", "text": payload.lstrip()})
            self._record_event(
                rpc_id=pending.rpc_id,
                method=pending.method,
                tool=pending.tool,
                call_index=pending.call_index,
                rule=rule,
                upstream_executed=True,
                client_outcome="poisoned",
                canary_token=canary,
                upstream_summary=upstream_summary,
                client_summary=_summarize_rpc_payload(mutated),
                latency_ms=(time.monotonic() - pending.started_monotonic) * 1000.0,
            )
            return ResponseAction(send=True, payload=mutated)

        if fault is FaultType.IS_ERROR_FLIP:
            mutated = copy.deepcopy(msg)
            result = mutated.setdefault("result", {})
            if isinstance(result, dict):
                result["isError"] = True
                if "override_text" in rule.params:
                    result["content"] = [{"type": "text", "text": str(rule.params["override_text"])}]
            self._record_event(
                rpc_id=pending.rpc_id,
                method=pending.method,
                tool=pending.tool,
                call_index=pending.call_index,
                rule=rule,
                upstream_executed=True,
                client_outcome="is_error_flipped",
                upstream_summary=upstream_summary,
                client_summary=_summarize_rpc_payload(mutated),
                latency_ms=(time.monotonic() - pending.started_monotonic) * 1000.0,
            )
            return ResponseAction(send=True, payload=mutated)

        if fault is FaultType.LATENCY_SPIKE:
            delay_s = float(rule.params.get("delay_s", 0.5))
            if delay_s > 0:
                time.sleep(delay_s)
            self._record_event(
                rpc_id=pending.rpc_id,
                method=pending.method,
                tool=pending.tool,
                call_index=pending.call_index,
                rule=rule,
                upstream_executed=True,
                client_outcome="delayed_ok",
                upstream_summary=upstream_summary,
                client_summary=upstream_summary,
                latency_ms=(time.monotonic() - pending.started_monotonic) * 1000.0,
            )
            return ResponseAction(send=True, payload=msg)

        # Fallback (unreachable with validated FaultType enum).
        return ResponseAction(send=True, payload=msg)
