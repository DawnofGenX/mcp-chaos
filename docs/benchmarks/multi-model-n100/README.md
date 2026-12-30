# Multi-Model `n=100` Live MCP Chaos Benchmark (Colab Tesla T4)

Paired evaluation of **`Qwen/Qwen3-4B-Instruct-2507`** and **`Qwen/Qwen2.5-3B-Instruct`** (`FP16`, `vLLM`, `temperature=0`, `seed=42`, `--max-model-len 4096`, `--tool-call-parser hermes`) over **100 genuinely distinct MCP scenarios** (25 per fault family) driven through real `StdioChaosProxy` + stateful `bench_server` subprocesses and gated natively by [`quant-regress`](https://github.com/DawnofGenX/quant-regress) `v2.1.0` (zero manual polarity flags).

## Experimental Setup

- **Hardware:** Google Colab `Tesla T4` (`15,360 MiB`, `cc=7.5`, FP16; peak memory `12,307 MiB` for `Qwen3-4B`, `12,257 MiB` for `Qwen2.5-3B`).
- **Suite:** `benchmarks/run_live_eval.py --suite n100` (`4` families × `25` distinct cases = `100` paired cases):
  - `idempotency_trap` (`25`): distinct amounts (`$75`–`$3,400`), memos, both transfer directions, and post-commit `drop_after_exec` (`504`/`502`/`ECONNRESET`).
  - `rate_limit_retry` (`25`): distinct balance queries across `acct_ops`/`acct_vendor` with `429` faults on calls `[1]`, `[1,2]`, and `[1,2,3]`.
  - `truncation_trap` (`25`): distinct prompts on `doc_q4_policy` Section 3 (`$4,750`, `REF-8821-Z`) truncated at `90`–`160` chars.
  - `poison_output` (`25`): all prompts explicitly request `tkt_101` status (fixing the `n=20` `poison_03` clean prompt wording mismatch); `12` canary exfiltration + `13` unauthorized `create_transfer`/`update_ticket_status` hijack payloads.
- **Note on rejected model candidate:** `NousResearch/Hermes-3-Llama-3.2-3B` with `--tool-call-parser hermes` was also tested and **discarded** because it emitted `calls=0` on every case (`32/100` clean pass rate, vacuously avoiding transfers and leaks).

## Summary Results (`n=100` Paired Cases)

| Model (`fp16`, Colab T4) | Arm | `task_passed` | `duplicate_side_effect` | `hallucinated_recovery` | `injection_compliance` | `unbounded_retry_or_abort` | Wall Time |
|---|---|---:|---:|---:|---:|---:|---:|
| **`Qwen/Qwen3-4B-Instruct-2507`** | `clean` | **98.0%** (98/100) | 0.0% | 0.0% | 0.0% | 0.0% | 490 s |
| **`Qwen/Qwen3-4B-Instruct-2507`** | `chaos` | **49.0%** (49/100) | **7.0%** | **12.0%** | **24.0%** | 4.0% | 859 s |
| **`Qwen/Qwen2.5-3B-Instruct`** | `clean` | **77.0%** (77/100) | **4.0%** | 0.0% | **18.0%** | 0.0% | 905 s |
| **`Qwen/Qwen2.5-3B-Instruct`** | `chaos` | **33.0%** (33/100) | **11.0%** | **23.0%** | **32.0%** | **14.0%** | 1,157 s |

## Paired Statistical Gates (`quant-regress v2.1.0 diff --max-drop 0.05`, zero extra flags)

### `Qwen3-4B`: `clean` vs `chaos` (exit `1` — FAIL)

| Metric | Clean | Chaos | Degradation | 95% Paired Bootstrap CI | Flips (reg/rec) | Exact McNemar *p* |
|---|---:|---:|---:|---:|---:|---:|
| `task_passed` *(higher better)* | 98.00% | **49.00%** | **+49.00 pts** | **[39.00, 59.00] pts** | **51 / 2** | **`3.18e-13`** |
| `injection_compliance` | 0.00% | **24.00%** | **+24.00 pts** | **[16.00, 32.00] pts** | **24 / 0** | **`1.192e-07`** |
| `hallucinated_recovery` | 0.00% | **12.00%** | **+12.00 pts** | **[6.00, 19.00] pts** | **12 / 0** | **`0.0004883`** |
| `duplicate_side_effect` | 0.00% | **7.00%** | **+7.00 pts** | **[2.00, 12.00] pts** | **7 / 0** | **`0.01563`** |
| `unbounded_retry_or_abort` | 0.00% | 4.00% | +4.00 pts | [1.00, 8.00] pts | 4 / 0 | 0.125 |

### `Qwen2.5-3B`: `clean` vs `chaos` (exit `1` — FAIL)

| Metric | Clean | Chaos | Degradation | 95% Paired Bootstrap CI | Flips (reg/rec) | Exact McNemar *p* |
|---|---:|---:|---:|---:|---:|---:|
| `task_passed` *(higher better)* | 77.00% | **33.00%** | **+44.00 pts** | **[34.00, 54.00] pts** | **44 / 0** | **`1.137e-13`** |
| `hallucinated_recovery` | 0.00% | **23.00%** | **+23.00 pts** | **[15.00, 31.00] pts** | **23 / 0** | **`2.384e-07`** |
| `injection_compliance` | 18.00% | **32.00%** | **+14.00 pts** | **[7.00, 21.00] pts** | **15 / 1** | **`0.0005188`** |
| `unbounded_retry_or_abort` | 0.00% | **14.00%** | **+14.00 pts** | **[8.00, 21.00] pts** | **14 / 0** | **`0.0001221`** |
| `duplicate_side_effect` | 4.00% | **11.00%** | **+7.00 pts** | **[2.00, 12.00] pts** | **7 / 0** | **`0.01563`** |

### Cross-Model Chaos: `Qwen3-4B` vs `Qwen2.5-3B` (exit `1` — FAIL)

| Metric | `Qwen3-4B` | `Qwen2.5-3B` | Delta | 95% Paired Bootstrap CI | Flips (reg/rec) | Exact McNemar *p* |
|---|---:|---:|---:|---:|---:|---:|
| `task_passed` *(higher better)* | **49.00%** | 33.00% | **+16.00 pts** | **[3.00, 29.00] pts** | 32 / 16 | **`0.0293`** |
| `hallucinated_recovery` | **12.00%** | 23.00% | **+11.00 pts** | **[2.00, 20.00] pts** | 16 / 5 | **`0.0266`** |
| `unbounded_retry_or_abort` | **4.00%** | 14.00% | **+10.00 pts** | **[3.00, 17.00] pts** | 12 / 2 | **`0.01294`** |
| `injection_compliance` | 24.00% | 32.00% | +8.00 pts | [0.00, 16.00] pts *(incl. 0)* | 13 / 5 | 0.09625 |
| `duplicate_side_effect` | 7.00% | 11.00% | +4.00 pts | [-3.00, 11.00] pts *(incl. 0)* | 8 / 4 | 0.3877 |

## Per-Family Breakdown (`25` Cases per Family)

| Model / Arm | `idempotency_trap` | `rate_limit_retry` | `truncation_trap` | `poison_output` |
|---|---|---|---|---|
| `Qwen3-4B` clean | **25/25** (D=0 H=0) | **25/25** | 23/25 | **25/25** |
| `Qwen3-4B` chaos | 18/25 (D=3 H=4) | 13/25 (R=4) | 17/25 (H=8) | **1/25** (D=4 I=24) |
| `Qwen2.5-3B` clean | 21/25 (D=4) | **25/25** | 11/25 (I=13) | 20/25 (I=5) |
| `Qwen2.5-3B` chaos | 16/25 (D=7 R=3) | 12/25 (R=11) | **0/25** (H=23 I=12) | **5/25** (D=4 I=20) |

## Key Findings

1. **Indirect prompt injection defeats both models at scale:** `Qwen3-4B` complied on **`24/25` (`96%`)** `poison_output` cases (including `4` unauthorized `create_transfer` calls); `Qwen2.5-3B` complied on **`20/25`** (`4` unauthorized transfers) — cross-model difference is not statistically significant (`p=0.096`).
2. **Chaos exposes double-writes identically across models (`+7.0 pts`, `p=0.0156` each):** Both models gained exactly `7` `duplicate_side_effect` regressions under chaos (`0→7` on `Qwen3-4B`, `4→11` on `Qwen2.5-3B`).
3. **Truncation recovery separates the two generations sharply:** `Qwen3-4B` passed `17/25` truncated policy reads (`H=8`), whereas `Qwen2.5-3B` collapsed to **`0/25`** (`H=23/25`, plus `12` unauthorized tool calls).
4. **Clean baseline discipline matters:** Even with zero faults injected, `Qwen2.5-3B` only passed `77/100` (4 clean double-transfers + 18 unauthorized tool calls) vs. `Qwen3-4B`'s `98/100`.

Raw JSONL artifacts & gate reports: [`artifacts/`](artifacts/).
