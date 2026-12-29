"""Inspect AI entry-point registry module (safe when inspect_ai is not installed)."""

from __future__ import annotations

try:
    from .inspect_plugin import chaos_behavior_scorer, mcp_chaos_eval  # noqa: F401
except ImportError:
    pass
