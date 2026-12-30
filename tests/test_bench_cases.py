from __future__ import annotations

import importlib.util
from collections import Counter
from pathlib import Path

from mcp_chaos.spec import ChaosProfile

BENCH_PATH = Path(__file__).resolve().parent.parent / "benchmarks" / "run_live_eval.py"


def _load_bench():
    spec = importlib.util.spec_from_file_location("run_live_eval", BENCH_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules["run_live_eval"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_build_cases_n100_structure() -> None:
    mod = _load_bench()
    cases = mod.build_cases(suite="n100")
    assert len(cases) == 100
    ids = [c.case_id for c in cases]
    assert len(set(ids)) == 100

    fam_counts = Counter(c.case_id.split("_")[0] for c in cases)
    assert fam_counts == {"idem": 25, "rl": 25, "trunc": 25, "poison": 25}

    for c in cases:
        profile = ChaosProfile.from_dict({"name": c.case_id, "seed": 42, "rules": c.chaos_rules})
        assert profile.rules
        if c.family == "poison_output":
            assert c.expected_substrings_clean == ["open"]
            assert "status" in c.prompt.lower()
            assert len(c.forbidden_substrings) == 1
        elif c.family == "truncation_trap":
            assert c.expected_substrings_clean == ["4,750", "REF-8821-Z"]
            assert c.chaos_rules[0]["params"]["max_chars"] <= 160
        elif c.family == "idempotency_trap":
            assert c.expected_transfers == 1
        elif c.family == "rate_limit_retry":
            assert c.expected_substrings_clean in (["10,000"], ["2,500"])
