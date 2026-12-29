import http.client
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mcp_chaos.bench_server import BenchLedger, handle_jsonrpc
from mcp_chaos.fault_engine import FaultEngine
from mcp_chaos.proxy_http import HttpChaosProxy
from mcp_chaos.spec import ChaosProfile, FaultRule, FaultType


def _start_upstream_http(ledger: BenchLedger) -> tuple[ThreadingHTTPServer, str]:
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            msg = json.loads(self.rfile.read(length).decode("utf-8"))
            resp = handle_jsonrpc(msg, ledger) or {}
            body = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            sid = self.headers.get("Mcp-Session-Id")
            if sid:
                self.send_header("Mcp-Session-Id", sid)
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}/mcp"


def _post_json(url: str, payload: dict) -> tuple[int, dict, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Mcp-Session-Id": "sess-42"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, dict(resp.headers), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), json.loads(exc.read().decode("utf-8"))


def test_http_proxy_429_and_drop_after_exec_504_and_silent_drop(tmp_path: Path) -> None:
    ledger = BenchLedger(state_file=tmp_path / "ledger.json")
    upstream, upstream_url = _start_upstream_http(ledger)
    profile = ChaosProfile(
        name="http_chaos",
        rules=(
            FaultRule(name="rl", fault=FaultType.RATE_LIMIT_429, tool="get_account", on_calls=(1,), params={"retry_after_s": 0.2}),
            FaultRule(name="drop_err", fault=FaultType.DROP_AFTER_EXEC, tool="create_transfer", on_calls=(1,), params={"drop_mode": "error"}),
            FaultRule(name="drop_silent", fault=FaultType.DROP_AFTER_EXEC, tool="create_transfer", on_calls=(2,), params={"drop_mode": "drop"}),
        ),
    )
    try:
        with HttpChaosProxy(upstream_url, FaultEngine(profile), port=0) as proxy:
            st1, hdr1, body1 = _post_json(
                proxy.url,
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_account", "arguments": {"account_id": "acct_ops"}}},
            )
            assert st1 == 429
            assert hdr1.get("Retry-After") == "0.2"
            assert body1["error"]["code"] == -32029

            st2, hdr2, body2 = _post_json(
                proxy.url,
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_account", "arguments": {"account_id": "acct_ops"}}},
            )
            assert st2 == 200
            assert hdr2.get("Mcp-Session-Id") == "sess-42"
            assert json.loads(body2["result"]["content"][0]["text"])["balance"] == 10000.0

            # Post-commit synthetic 504: client sees 504, ledger actually committed tx_0001!
            st3, _, body3 = _post_json(
                proxy.url,
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "create_transfer",
                        "arguments": {"from_account": "acct_ops", "to_account": "acct_vendor", "amount": 100.0},
                    },
                },
            )
            assert st3 == 504
            assert body3["error"]["code"] == -32000
            assert len(ledger.state["transfers"]) == 1

            # Post-commit silent socket drop: client sees remote disconnect, ledger committed tx_0002!
            conn = http.client.HTTPConnection("127.0.0.1", proxy.server_port, timeout=5.0)
            payload = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "create_transfer",
                        "arguments": {"from_account": "acct_ops", "to_account": "acct_vendor", "amount": 100.0},
                    },
                }
            ).encode("utf-8")
            conn.request("POST", "/", body=payload, headers={"Content-Type": "application/json"})
            try:
                conn.getresponse()
                raise AssertionError("expected silent socket drop")
            except (http.client.RemoteDisconnected, ConnectionResetError, http.client.BadStatusLine):
                pass
            finally:
                conn.close()
            assert len(ledger.state["transfers"]) == 2
    finally:
        upstream.shutdown()
        upstream.server_close()
