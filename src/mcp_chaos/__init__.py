"""mcp-chaos: seeded, call-indexed JSON-RPC 2.0 fault-injection proxy for MCP agents."""

from .fault_engine import FaultEngine, FaultEvent, PendingDecision, RequestAction, ResponseAction
from .scorer import CaseScore, export_quant_regress_jsonl, score_run
from .spec import ChaosProfile, ConfigError, FaultRule, FaultType, load_profile

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "ChaosProfile",
    "ConfigError",
    "FaultEngine",
    "FaultEvent",
    "FaultRule",
    "FaultType",
    "PendingDecision",
    "RequestAction",
    "ResponseAction",
    "CaseScore",
    "export_quant_regress_jsonl",
    "load_profile",
    "score_run",
]
