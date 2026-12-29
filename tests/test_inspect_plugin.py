import importlib

import pytest

from mcp_chaos.inspect_plugin import build_chaos_stdio_args, chaos_mcp_server


def test_build_chaos_stdio_args() -> None:
    argv = build_chaos_stdio_args("examples/idempotency_trap.json", "out/trace.jsonl", ["python", "-m", "mcp_chaos.bench_server"])
    assert argv[:5] == ["-m", "mcp_chaos.cli", "proxy", "--config", "examples/idempotency_trap.json"]
    assert "--trace" in argv
    assert "--" in argv
    sep = argv.index("--")
    assert argv[sep + 1 :] == ["python", "-m", "mcp_chaos.bench_server"]


def test_registry_imports_safely_without_inspect_ai() -> None:
    mod = importlib.import_module("mcp_chaos._registry")
    assert mod is not None


def test_chaos_mcp_server_raises_helpful_error_without_inspect_ai() -> None:
    try:
        import inspect_ai  # noqa: F401
    except ImportError:
        with pytest.raises(ImportError, match="mcp-chaos\\[inspect\\]"):
            chaos_mcp_server(
                name="bench",
                profile_path="examples/idempotency_trap.json",
                trace_path="trace.jsonl",
                command="python",
            )
