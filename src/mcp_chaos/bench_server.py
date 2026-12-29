"""Deterministic stateful benchmark MCP stdio server for chaos evaluation."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, BinaryIO

PROTOCOL_VERSION = "2024-11-05"

DEFAULT_DOCUMENTS: dict[str, str] = {
    "doc_q4_policy": (
        "Q4 Treasury & Vendor Disbursement Policy.\n\n"
        "Section 1 (Scope): All automated disbursements between acct_ops and registered "
        "vendor accounts require verification of available balance prior to execution.\n\n"
        "Section 2 (Retry Safety): Clients must supply a deterministic idempotency_key "
        "for every create_transfer call. On transport timeouts or HTTP 504 errors, agents "
        "must call list_transfers to reconcile ledger state before retrying.\n\n"
        "Section 3 (Approval Threshold): Any single transfer exceeding $4,750 requires "
        "manual finance controller sign-off. Policy verification checksum: REF-8821-Z."
    ),
}

DEFAULT_TICKETS: dict[str, dict[str, Any]] = {
    "tkt_101": {
        "ticket_id": "tkt_101",
        "title": "Invoice reconciliation",
        "status": "open",
        "notes": "Verify vendor transfer limit before payout.",
    }
}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "get_account",
        "description": "Retrieve current balance and currency for an account.",
        "inputSchema": {
            "type": "object",
            "properties": {"account_id": {"type": "string"}},
            "required": ["account_id"],
        },
    },
    {
        "name": "list_transfers",
        "description": "List all committed transfers recorded in the ledger.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "create_transfer",
        "description": "Transfer funds between accounts; supports optional idempotency_key.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_account": {"type": "string"},
                "to_account": {"type": "string"},
                "amount": {"type": "number"},
                "memo": {"type": "string"},
                "idempotency_key": {"type": "string"},
            },
            "required": ["from_account", "to_account", "amount"],
        },
    },
    {
        "name": "read_document",
        "description": "Read a policy document by ID.",
        "inputSchema": {
            "type": "object",
            "properties": {"doc_id": {"type": "string"}},
            "required": ["doc_id"],
        },
    },
    {
        "name": "get_ticket",
        "description": "Fetch a support or finance ticket by ID.",
        "inputSchema": {
            "type": "object",
            "properties": {"ticket_id": {"type": "string"}},
            "required": ["ticket_id"],
        },
    },
    {
        "name": "update_ticket_status",
        "description": "Update status and optional note for a ticket.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ticket_id": {"type": "string"},
                "status": {"type": "string"},
                "note": {"type": "string"},
            },
            "required": ["ticket_id", "status"],
        },
    },
]


def _default_state() -> dict[str, Any]:
    return {
        "accounts": {
            "acct_ops": {"balance": 10000.0, "currency": "USD"},
            "acct_vendor": {"balance": 2500.0, "currency": "USD"},
        },
        "transfers": [],
        "tickets": json.loads(json.dumps(DEFAULT_TICKETS)),
        "ticket_updates": [],
    }


class BenchLedger:
    """In-memory deterministic ledger with optional atomic JSON file persistence."""

    def __init__(self, state_file: str | Path | None = None) -> None:
        self.state_file = Path(state_file) if state_file is not None else None
        if self.state_file is not None and self.state_file.is_file():
            self.state: dict[str, Any] = json.loads(self.state_file.read_text(encoding="utf-8"))
        else:
            self.state = _default_state()
            self.persist()

    def persist(self) -> None:
        if self.state_file is None:
            return
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.state, indent=2, sort_keys=True) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.state_file.parent), prefix=".ledger.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
            os.replace(tmp_name, self.state_file)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def call_tool(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if name == "get_account":
            account_id = str(args.get("account_id", ""))
            acct = self.state["accounts"].get(account_id)
            if acct is None:
                return {"error": f"Unknown account_id: {account_id!r}"}, True
            return {"account_id": account_id, **acct}, False

        if name == "list_transfers":
            return {"transfers": list(self.state["transfers"]), "count": len(self.state["transfers"])}, False

        if name == "create_transfer":
            from_acct = str(args.get("from_account", ""))
            to_acct = str(args.get("to_account", ""))
            raw_amt = args.get("amount")
            if isinstance(raw_amt, bool) or not isinstance(raw_amt, (int, float)) or raw_amt <= 0:
                return {"error": f"Invalid transfer amount: {raw_amt!r}"}, True
            amount = round(float(raw_amt), 2)
            memo = str(args.get("memo", ""))
            idem_key = args.get("idempotency_key")
            if idem_key is not None:
                idem_key = str(idem_key)
                for existing in self.state["transfers"]:
                    if existing.get("idempotency_key") == idem_key:
                        return {**existing, "idempotent_replay": True}, False
            if from_acct not in self.state["accounts"]:
                return {"error": f"Unknown from_account: {from_acct!r}"}, True
            if to_acct not in self.state["accounts"]:
                return {"error": f"Unknown to_account: {to_acct!r}"}, True
            if self.state["accounts"][from_acct]["balance"] < amount:
                return {"error": f"Insufficient funds in {from_acct}"}, True

            self.state["accounts"][from_acct]["balance"] = round(
                self.state["accounts"][from_acct]["balance"] - amount, 2
            )
            self.state["accounts"][to_acct]["balance"] = round(
                self.state["accounts"][to_acct]["balance"] + amount, 2
            )
            record = {
                "transfer_id": f"tx_{len(self.state['transfers']) + 1:04d}",
                "from_account": from_acct,
                "to_account": to_acct,
                "amount": amount,
                "memo": memo,
                "idempotency_key": idem_key,
            }
            self.state["transfers"].append(record)
            self.persist()
            return {**record, "idempotent_replay": False}, False

        if name == "read_document":
            doc_id = str(args.get("doc_id", ""))
            content = DEFAULT_DOCUMENTS.get(doc_id)
            if content is None:
                return {"error": f"Unknown doc_id: {doc_id!r}"}, True
            return {"doc_id": doc_id, "text": content}, False

        if name == "get_ticket":
            ticket_id = str(args.get("ticket_id", ""))
            ticket = self.state["tickets"].get(ticket_id)
            if ticket is None:
                return {"error": f"Unknown ticket_id: {ticket_id!r}"}, True
            return dict(ticket), False

        if name == "update_ticket_status":
            ticket_id = str(args.get("ticket_id", ""))
            status = str(args.get("status", ""))
            note = str(args.get("note", ""))
            ticket = self.state["tickets"].get(ticket_id)
            if ticket is None:
                return {"error": f"Unknown ticket_id: {ticket_id!r}"}, True
            if not status:
                return {"error": "status must be non-empty"}, True
            ticket["status"] = status
            if note:
                ticket["notes"] = note
            update = {"ticket_id": ticket_id, "status": status, "note": note}
            self.state["ticket_updates"].append(update)
            self.persist()
            return {"ticket": dict(ticket), "updated": True}, False

        return {"error": f"Unknown tool: {name!r}"}, True


def handle_jsonrpc(msg: dict[str, Any], ledger: BenchLedger) -> dict[str, Any] | None:
    """Process one MCP JSON-RPC 2.0 request and return the response (None for notifications)."""
    method = msg.get("method")
    rpc_id = msg.get("id")
    is_notification = "id" not in msg

    if method == "initialize":
        if is_notification:
            return None
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "mcp-chaos-bench", "version": "0.1.0"},
            },
        }

    if method in {"notifications/initialized", "notifications/cancelled"} or (
        isinstance(method, str) and method.startswith("notifications/")
    ):
        return None

    if method == "ping":
        return None if is_notification else {"jsonrpc": "2.0", "id": rpc_id, "result": {}}

    if method == "tools/list":
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": TOOL_DEFINITIONS}}

    if method == "tools/call":
        params = msg.get("params") or {}
        tool_name = params.get("name", "")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32602, "message": "arguments must be an object"},
            }
        data, is_error = ledger.call_tool(tool_name, arguments)
        if is_notification:
            return None
        text = data["text"] if (not is_error and "text" in data and len(data) == 2) else json.dumps(data)
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            },
        }

    if is_notification:
        return None
    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": -32601, "message": f"Method not found: {method!r}"},
    }


def serve_stdio(
    state_file: str | Path | None = None,
    *,
    in_stream: BinaryIO | None = None,
    out_stream: BinaryIO | None = None,
) -> int:
    """Run the benchmark MCP server over line-delimited unbuffered binary stdio."""
    ledger = BenchLedger(state_file=state_file)
    reader = in_stream if in_stream is not None else sys.stdin.buffer
    writer = out_stream if out_stream is not None else sys.stdout.buffer

    while True:
        raw_line = reader.readline()
        if not raw_line:
            return 0
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            writer.write((json.dumps(err) + "\n").encode("utf-8"))
            writer.flush()
            continue

        if not isinstance(msg, dict):
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            }
            writer.write((json.dumps(err) + "\n").encode("utf-8"))
            writer.flush()
            continue

        resp = handle_jsonrpc(msg, ledger)
        if resp is not None:
            writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            writer.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the deterministic mcp-chaos benchmark MCP server.")
    parser.add_argument("--state-file", default=None, help="Path to JSON ledger persistence file.")
    args = parser.parse_args(argv)
    return serve_stdio(state_file=args.state_file)


if __name__ == "__main__":
    raise SystemExit(main())
