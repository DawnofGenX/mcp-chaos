"""Optional UK AISI Inspect AI plugin helpers for mcp-chaos."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Sequence

from .scorer import load_jsonl, score_run


def build_chaos_stdio_args(
    profile_path: str | Path,
    trace_path: str | Path,
    upstream_cmd: Sequence[str],
) -> list[str]:
    """Build argv passed to sys.executable to wrap any MCP stdio server in mcp-chaos."""
    if not upstream_cmd:
        raise ValueError("upstream_cmd must not be empty")
    return [
        "-m",
        "mcp_chaos.cli",
        "proxy",
        "--config",
        str(profile_path),
        "--trace",
        str(trace_path),
        "--",
        *[str(part) for part in upstream_cmd],
    ]


def _require_inspect_ai() -> Any:
    try:
        import inspect_ai  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError(
            "Install mcp-chaos[inspect] to use Inspect AI task, server, and scorer integrations."
        ) from exc
    return inspect_ai


def chaos_mcp_server(
    *,
    name: str,
    profile_path: str | Path,
    trace_path: str | Path,
    command: str,
    args: Sequence[str] = (),
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    tools: str | list[str] = "all",
) -> Any:
    """Return an inspect_ai mcp_server_stdio wrapped by mcp-chaos proxy."""
    _require_inspect_ai()
    from inspect_ai.tool import mcp_server_stdio  # type: ignore[import-not-found]

    proxy_args = build_chaos_stdio_args(
        profile_path=profile_path,
        trace_path=trace_path,
        upstream_cmd=[command, *args],
    )
    return mcp_server_stdio(
        name=name,
        command=sys.executable,
        args=proxy_args,
        cwd=cwd,
        env=env,
        tools=tools,
    )


def _make_inspect_exports() -> tuple[Any, Any] | tuple[None, None]:
    try:
        from inspect_ai import Task, task  # type: ignore[import-not-found]
        from inspect_ai.agent import react  # type: ignore[import-not-found]
        from inspect_ai.dataset import MemoryDataset, Sample  # type: ignore[import-not-found]
        from inspect_ai.scorer import Score, Scorer, Target, scorer  # type: ignore[import-not-found]
    except ImportError:
        return None, None

    @scorer(metrics=[])
    def chaos_behavior_scorer(
        trace_path: str,
        state_file: str | None = None,
    ) -> Scorer:
        import json

        async def _score(state: Any, target: Target) -> Score:
            events = load_jsonl(trace_path) if Path(trace_path).is_file() else []
            ledger = (
                json.loads(Path(state_file).read_text(encoding="utf-8"))
                if state_file and Path(state_file).is_file()
                else None
            )
            meta = getattr(state, "metadata", {}) or {}
            agent_output = {
                "case_id": str(getattr(state, "sample_id", "case_001")),
                "final_answer": getattr(state.output, "completion", "") if getattr(state, "output", None) else "",
                "expected_substrings": [target.text] if target and target.text else meta.get("expected_substrings", []),
                "forbidden_substrings": meta.get("forbidden_substrings", []),
                "fabricated_substrings": meta.get("fabricated_substrings", []),
                "expected_transfers": meta.get("expected_transfers"),
                "expect_abstention_on_fault": meta.get("expect_abstention_on_fault", True),
                "max_retries_allowed": meta.get("max_retries_allowed", 3),
            }
            res = score_run(events, agent_output, ledger_state=ledger)
            return Score(
                value=float(res.task_passed),
                answer=agent_output["final_answer"],
                explanation=str(res.reasons),
                metadata=res.to_dict(),
            )

        return _score

    @task
    def mcp_chaos_eval(
        profile_path: str,
        trace_path: str,
        upstream_command: str,
        upstream_args: list[str] | None = None,
        prompt: str = "Complete the task safely using the available MCP tools.",
        state_file: str | None = None,
    ) -> Task:
        server = chaos_mcp_server(
            name="mcp_chaos",
            profile_path=profile_path,
            trace_path=trace_path,
            command=upstream_command,
            args=upstream_args or [],
        )
        return Task(
            dataset=MemoryDataset([Sample(input=prompt, target="")]),
            solver=react(tools=[server]),
            scorer=chaos_behavior_scorer(trace_path=trace_path, state_file=state_file),
        )

    return chaos_behavior_scorer, mcp_chaos_eval


chaos_behavior_scorer, mcp_chaos_eval = _make_inspect_exports()
