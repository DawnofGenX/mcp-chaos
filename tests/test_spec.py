from pathlib import Path

import pytest

from mcp_chaos.spec import ChaosProfile, ConfigError, FaultRule, FaultType, load_profile


def test_load_all_bundled_examples() -> None:
    examples_dir = Path(__file__).resolve().parent.parent / "examples"
    files = sorted(examples_dir.glob("*.json"))
    assert len(files) >= 4
    for path in files:
        profile = load_profile(path)
        assert profile.name
        assert len(profile.rules) >= 1
        assert len(profile.profile_hash()) == 16


def test_profile_hash_is_deterministic() -> None:
    p1 = ChaosProfile(
        name="p",
        seed=9,
        rules=(FaultRule(name="r1", fault=FaultType.RATE_LIMIT_429, tool="get_*", on_calls=(1,)),),
    )
    p2 = ChaosProfile.from_dict(p1.to_dict())
    assert p1.profile_hash() == p2.profile_hash()


@pytest.mark.parametrize(
    "bad_data",
    [
        {"name": "x", "seed": True, "rules": []},
        {"name": "x", "rules": [{"name": "r", "fault": "unknown_fault"}]},
        {"name": "x", "rules": [{"name": "r", "fault": "rate_limit_429", "probability": True}]},
        {"name": "x", "rules": [{"name": "r", "fault": "rate_limit_429", "probability": 1.5}]},
        {"name": "x", "rules": [{"name": "r", "fault": "rate_limit_429", "on_calls": [0]}]},
        {"name": "x", "rules": [{"name": "r", "fault": "rate_limit_429", "on_calls": [True]}]},
        {"name": "x", "rules": [{"name": "r", "fault": "truncate_payload", "params": {"max_chars": 10, "fraction": 0.5}}]},
        {"name": "x", "rules": [{"name": "r", "fault": "truncate_payload", "params": {"fraction": 1.0}}]},
        {"name": "x", "rules": [{"name": "r", "fault": "drop_after_exec", "params": {"drop_mode": "explode"}}]},
        {"name": "x", "rules": [{"name": "r", "fault": "latency_spike", "params": {"delay_s": -1}}]},
        {"name": "x", "rules": [
            {"name": "dup", "fault": "rate_limit_429"},
            {"name": "dup", "fault": "is_error_flip"},
        ]},
        {"name": "x", "rules": [], "extra_field": 1},
    ],
)
def test_invalid_profiles_rejected(bad_data: dict) -> None:
    with pytest.raises(ConfigError):
        ChaosProfile.from_dict(bad_data)


def test_missing_profile_file_raises_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_profile(tmp_path / "does_not_exist.json")


def test_invalid_json_raises_config_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_profile(bad)
