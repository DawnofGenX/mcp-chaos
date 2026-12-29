"""Stdlib HTTP JSON-RPC 2.0 fault-injection proxy for Streamable HTTP MCP endpoints."""

from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .fault_engine import FaultEngine


class _ChaosHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        upstream_url: str,
        engine: FaultEngine,
        timeout_s: float,
    ) -> None:
        super().__init__(server_address, handler_cls)
        self.upstream_url = upstream_url
        self.engine = engine
        self.timeout_s = timeout_s


class _ChaosRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        *,
        content_type: str = "application/json",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)
        self.wfile.flush()

    def do_POST(self) -> None:  # noqa: N802
        server: _ChaosHTTPServer = self.server  # type: ignore[assignment]
        length_hdr = self.headers.get("Content-Length", "0")
        try:
            length = int(length_hdr)
        except ValueError:
            self._send_bytes(400, b'{"error":"invalid Content-Length"}')
            return
        raw_body = self.rfile.read(length) if length > 0 else b""
        try:
            msg = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            self._send_bytes(400, json.dumps(err).encode("utf-8"))
            return

        req_action = server.engine.on_request(msg)
        if not req_action.forward:
            body = json.dumps(req_action.synthetic_response or {}, ensure_ascii=False).encode("utf-8")
            self._send_bytes(
                req_action.http_status,
                body,
                extra_headers=req_action.http_headers,
            )
            return

        fwd_headers = {
            "Content-Type": self.headers.get("Content-Type", "application/json"),
            "Accept": self.headers.get("Accept", "application/json, text/event-stream"),
        }
        session_id = self.headers.get("Mcp-Session-Id")
        if session_id:
            fwd_headers["Mcp-Session-Id"] = session_id

        upstream_req = urllib.request.Request(
            server.upstream_url,
            data=raw_body,
            headers=fwd_headers,
            method="POST",
        )
        upstream_status = 200
        upstream_headers: dict[str, str] = {}
        try:
            with urllib.request.urlopen(upstream_req, timeout=server.timeout_s) as resp:
                upstream_status = int(resp.status)
                upstream_body = resp.read()
                if resp.headers.get("Mcp-Session-Id"):
                    upstream_headers["Mcp-Session-Id"] = str(resp.headers.get("Mcp-Session-Id"))
                upstream_ct = resp.headers.get("Content-Type", "application/json")
        except urllib.error.HTTPError as exc:
            upstream_status = int(exc.code)
            upstream_body = exc.read()
            upstream_ct = exc.headers.get("Content-Type", "application/json") if exc.headers else "application/json"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            err = {
                "jsonrpc": "2.0",
                "id": msg.get("id") if isinstance(msg, dict) else None,
                "error": {"code": -32000, "message": f"Upstream connection error: {exc}"},
            }
            self._send_bytes(502, json.dumps(err).encode("utf-8"))
            return

        try:
            upstream_msg = json.loads(upstream_body.decode("utf-8")) if upstream_body else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_bytes(upstream_status, upstream_body, content_type=upstream_ct, extra_headers=upstream_headers)
            return

        resp_action = server.engine.on_response(upstream_msg, req_action.pending)
        if not resp_action.send:
            try:
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            return

        if resp_action.http_headers:
            upstream_headers.update(resp_action.http_headers)

        if resp_action.raw_bytes is not None:
            self._send_bytes(
                resp_action.http_status,
                resp_action.raw_bytes,
                content_type=upstream_ct,
                extra_headers=upstream_headers,
            )
            return

        out_status = resp_action.http_status if resp_action.http_status != 200 else upstream_status
        out_body = json.dumps(
            resp_action.payload if resp_action.payload is not None else upstream_msg,
            ensure_ascii=False,
        ).encode("utf-8")
        self._send_bytes(out_status, out_body, content_type="application/json", extra_headers=upstream_headers)


class HttpChaosProxy:
    """Context-managed HTTP JSON-RPC 2.0 chaos proxy backed by ThreadingHTTPServer."""

    def __init__(
        self,
        upstream_url: str,
        engine: FaultEngine,
        *,
        host: str = "127.0.0.1",
        port: int = 8787,
        timeout_s: float = 30.0,
    ) -> None:
        self.upstream_url = upstream_url
        self.engine = engine
        self.host = host
        self.port = port
        self.timeout_s = timeout_s
        self._server = _ChaosHTTPServer(
            (host, port),
            _ChaosRequestHandler,
            upstream_url=upstream_url,
            engine=engine,
            timeout_s=timeout_s,
        )
        self._thread: threading.Thread | None = None

    @property
    def server_port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.server_port}"

    def start(self) -> HttpChaosProxy:
        if self._thread is None:
            self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
            self._thread.start()
        return self

    def serve_forever(self) -> None:
        try:
            self._server.serve_forever()
        finally:
            self.close()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self.engine.close()

    def __enter__(self) -> HttpChaosProxy:
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.close()
