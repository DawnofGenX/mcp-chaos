"""Unbuffered binary stdio JSON-RPC 2.0 fault-injection proxy for MCP servers."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from typing import Any, BinaryIO, Sequence

from .fault_engine import FaultEngine, PendingDecision


def _rpc_key(rpc_id: Any) -> str:
    return json.dumps(rpc_id, sort_keys=True, separators=(",", ":"))


class StdioChaosProxy:
    """Transparent line-delimited JSON-RPC 2.0 proxy wrapping an MCP stdio subprocess."""

    def __init__(
        self,
        command: Sequence[str],
        engine: FaultEngine,
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        client_in: BinaryIO | None = None,
        client_out: BinaryIO | None = None,
        shutdown_timeout_s: float = 2.0,
    ) -> None:
        if not command:
            raise ValueError("upstream command must not be empty")
        self.command = list(command)
        self.engine = engine
        self.cwd = cwd
        self.env = env
        self._client_in = client_in if client_in is not None else sys.stdin.buffer
        self._client_out = client_out if client_out is not None else sys.stdout.buffer
        self._shutdown_timeout_s = shutdown_timeout_s
        self._out_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[str, PendingDecision] = {}

    def _write_client_bytes(self, data: bytes) -> None:
        with self._out_lock:
            self._client_out.write(data)
            self._client_out.flush()

    def _write_client_json(self, payload: dict[str, Any]) -> None:
        encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self._write_client_bytes(encoded)

    def run(self) -> int:
        proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
            cwd=self.cwd,
            env=self.env,
            bufsize=0,
        )
        assert proc.stdin is not None and proc.stdout is not None

        def _pump_upstream_to_client() -> None:
            assert proc.stdout is not None
            try:
                while True:
                    raw_line = proc.stdout.readline()
                    if not raw_line:
                        return
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    try:
                        msg = json.loads(stripped.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        self._write_client_bytes(raw_line)
                        continue

                    pending: PendingDecision | None = None
                    if isinstance(msg, dict) and "id" in msg:
                        key = _rpc_key(msg.get("id"))
                        with self._pending_lock:
                            pending = self._pending.pop(key, None)

                    action = self.engine.on_response(msg, pending)
                    if not action.send:
                        continue
                    if action.raw_bytes is not None:
                        data = action.raw_bytes
                        if not data.endswith(b"\n"):
                            data = data + b"\n"
                        self._write_client_bytes(data)
                    elif action.payload is not None:
                        self._write_client_json(action.payload)
                    else:
                        self._write_client_bytes(raw_line)
            except (BrokenPipeError, OSError):
                return

        reader_thread = threading.Thread(target=_pump_upstream_to_client, daemon=True)
        reader_thread.start()

        try:
            while True:
                raw_line = self._client_in.readline()
                if not raw_line:
                    break
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    msg = json.loads(stripped.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    proc.stdin.write(raw_line)
                    proc.stdin.flush()
                    continue

                action = self.engine.on_request(msg)
                if not action.forward:
                    if action.synthetic_response is not None:
                        self._write_client_json(action.synthetic_response)
                    continue

                if action.pending is not None and isinstance(msg, dict) and "id" in msg:
                    key = _rpc_key(msg.get("id"))
                    with self._pending_lock:
                        self._pending[key] = action.pending

                proc.stdin.write(raw_line if raw_line.endswith(b"\n") else raw_line + b"\n")
                proc.stdin.flush()
        except (BrokenPipeError, KeyboardInterrupt, OSError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
            reader_thread.join(timeout=self._shutdown_timeout_s)
            try:
                rc = proc.wait(timeout=self._shutdown_timeout_s)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    rc = proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    rc = proc.wait(timeout=1.0)
            self.engine.close()

        return int(rc)
