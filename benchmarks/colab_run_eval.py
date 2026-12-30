#!/usr/bin/env python3
"""GPU-aware Google Colab runner for the live Qwen3-4B MCP chaos benchmark.

Designed for `colab exec -s <session> -f benchmarks/colab_run_eval.py` or
`colab run --gpu L4 benchmarks/colab_run_eval.py`.

1. Inspects the assigned Colab GPU compute capability and VRAM.
2. Installs `mcp-chaos` (cloning DawnofGenX/mcp-chaos if not already in /content/mcp-chaos)
   and `vllm` (if missing).
3. Selects precision arms matching the hardware:
   - sm_89+ (L4, H100, RTX 5090): bf16_clean, bf16_chaos, fp8_chaos (FP8W + fp8_e4m3 KV)
   - sm_80..88 (A100): bf16_clean, bf16_chaos, fp8_chaos (auto KV fallback if needed)
   - < sm_80 (T4): fp16_clean, fp16_chaos (float16, max_model_len=4096)
4. Runs all 20 deterministic MCP cases via real StdioChaosProxy + bench_server subprocesses.
5. Writes artifacts to /content/mcp_chaos_artifacts and packs /content/mcp_chaos_results.tar.gz.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

REPO_URL = "https://github.com/DawnofGenX/mcp-chaos.git"
REPO_DIR = Path("/content/mcp-chaos")
OUT_DIR = Path("/content/mcp_chaos_artifacts")
ARCHIVE_PATH = Path("/content/mcp_chaos_results.tar.gz")


def run(cmd: list[str], *, check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    print(f"$ {' '.join(cmd)}", flush=True)
    return subprocess.run(cmd, check=check, text=True, env=env)


def detect_gpu() -> tuple[str, tuple[int, int], float]:
    import torch

    if not torch.cuda.is_available():
        raise RuntimeError("No CUDA GPU detected on this Colab runtime.")
    props = torch.cuda.get_device_properties(0)
    cc = (int(props.major), int(props.minor))
    vram_gib = props.total_memory / (1024**3)
    print(f"GPU: {props.name} | cc={cc[0]}.{cc[1]} | VRAM={vram_gib:.1f} GiB", flush=True)
    return props.name, cc, vram_gib


def ensure_deps() -> None:
    if not REPO_DIR.is_dir():
        run(["git", "clone", "--depth", "1", REPO_URL, str(REPO_DIR)])
    else:
        run(["git", "-C", str(REPO_DIR), "pull", "--ff-only"])

    # Install mcp-chaos editable (zero core runtime deps).
    run([sys.executable, "-m", "pip", "install", "-q", "-e", str(REPO_DIR)])

    # Check if vllm is already installed.
    probe = subprocess.run(
        [sys.executable, "-c", "import vllm; print(vllm.__version__)"],
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        print("Installing vllm (this takes ~1-3 min on Colab)...", flush=True)
        run([sys.executable, "-m", "pip", "install", "-q", "vllm"])
    else:
        print(f"vllm already installed: {probe.stdout.strip()}", flush=True)


def run_eval() -> None:
    gpu_name, cc, vram_gib = detect_gpu()
    sys.path.insert(0, str(REPO_DIR / "src"))
    sys.path.insert(0, str(REPO_DIR / "benchmarks"))

    import run_live_eval as rle  # type: ignore[import-not-found]

    vllm_bin = shutil.which("vllm")
    if not vllm_bin:
        raise RuntimeError("vllm executable not found on PATH after install")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if cc >= (8, 9):
        arms = [
            ("bf16_clean", "Qwen/Qwen3-4B-Instruct-2507", False, []),
            ("bf16_chaos", "Qwen/Qwen3-4B-Instruct-2507", True, []),
            ("fp8_chaos", "Qwen/Qwen3-4B-Instruct-2507-FP8", True, ["--kv-cache-dtype", "fp8_e4m3"]),
        ]
    elif cc >= (8, 0):
        arms = [
            ("bf16_clean", "Qwen/Qwen3-4B-Instruct-2507", False, []),
            ("bf16_chaos", "Qwen/Qwen3-4B-Instruct-2507", True, []),
            ("fp8_chaos", "Qwen/Qwen3-4B-Instruct-2507-FP8", True, []),
        ]
    else:
        # T4 (sm_75, 16 GB): BF16 not natively supported; use float16.
        arms = [
            ("fp16_clean", "Qwen/Qwen3-4B-Instruct-2507", False, ["--dtype", "float16", "--max-model-len", "4096"]),
            ("fp16_chaos", "Qwen/Qwen3-4B-Instruct-2507", True, ["--dtype", "float16", "--max-model-len", "4096"]),
        ]

    # Allow Hugging Face downloads inside Colab.
    orig_env_pop = os.environ.pop
    orig_env_pop("HF_HUB_OFFLINE", None)
    orig_env_pop("TRANSFORMERS_OFFLINE", None)

    # Monkey-patch run_arm to allow online HF download on Colab and pass GPU metadata.
    orig_popen = subprocess.Popen

    def _online_popen(*args, **kwargs):
        env = kwargs.get("env")
        if isinstance(env, dict):
            env = dict(env)
            env["HF_HUB_OFFLINE"] = "0"
            env["TRANSFORMERS_OFFLINE"] = "0"
            kwargs["env"] = env
        return orig_popen(*args, **kwargs)

    rle.subprocess.Popen = _online_popen  # type: ignore[assignment]

    results: dict[str, object] = {}
    for arm_name, model, chaos_enabled, extra_args in arms:
        results[arm_name] = rle.run_arm(
            arm_name=arm_name,
            model=model,
            chaos_enabled=chaos_enabled,
            extra_vllm_args=extra_args,
            output_dir=OUT_DIR,
            vllm_bin=vllm_bin,
            port=8011,
        )

    meta = {
        "gpu_name": gpu_name,
        "compute_capability": f"{cc[0]}.{cc[1]}",
        "vram_gib": round(vram_gib, 2),
        "arms": list(results.keys()),
    }
    (OUT_DIR / "colab_meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    (OUT_DIR / "all_arms_summary.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")

    # Pack JSON and JSONL artifacts (skip bulky vllm logs).
    with tarfile.open(ARCHIVE_PATH, "w:gz") as tar:
        for p in sorted(OUT_DIR.iterdir()):
            if p.suffix in {".json", ".jsonl"}:
                tar.add(p, arcname=p.name)

    print(f"\nPACKED: {ARCHIVE_PATH} ({ARCHIVE_PATH.stat().st_size:,} bytes)", flush=True)
    print(json.dumps({"colab_meta": meta, "metrics": {k: v["metrics"] for k, v in results.items()}}, indent=2))


def main() -> int:
    ensure_deps()
    run_eval()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
