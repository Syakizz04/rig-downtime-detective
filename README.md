# <img src="app/static/logo.svg" width="32" height="32" align="top" alt="RIGSIGHT" /> RIGSIGHT — Rig Downtime Detective (Volve Field SFT + GRPO)

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/Syakizz04/rig-downtime-detective/blob/main/notebooks/colab_runner.ipynb)

Offline-ready, self-verifying Oil & Gas AI that turns offshore Daily Drilling Reports (DDRs) into structured Non-Productive Time (NPT) logs and answers engineering/management questions by writing and executing verified SQL across Equinor's North Sea Volve drilling and production data.

## Benchmark Results (150-Question Holdout Set — Colab A100 & Local Q4_K_M GGUF)

| Model Stage | SQL Syntax % | Execution Acc (EX) | Hard Join EX | NPT Schema Valid % | DDR → NPT F1 | Trap Refusal % | Speed (tok/s) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Qwen3-4B (Zero-Shot Base)** | 53.0% | 51.0% | 5.7% | — | 3.3% | 85.0% | 4,413.4 (A100 vLLM) |
| **+ Stage 1 QLoRA SFT** | 91.0% | 71.0% | 31.4% | 93.3% | 45.6% | 85.0% | 3,107.6 (A100 vLLM) |
| **+ Stage 2 GRPO (RLVR)** | **98.0%** | **92.0%** | **88.6%** | **100.0%** | **43.3%** | **85.0%** | 3,666.3 (A100) / **4.2 (Offline Laptop CPU)** |

## Repository Structure

```text
.
├── data/
│   ├── build_volve_db.py        # Phase 1 ETL: HF DDR + Kaggle Excel -> data/volve.duckdb
│   ├── generate_sft_rl_data.py  # Phase 1 Curator: 650 SFT + 900 RLVR + 150 Holdout + 50 Audit
│   ├── processed/               # Zero-leakage JSONL splits & 50-row manual NPT audit pack
│   └── volve.duckdb             # Normalized local DuckDB database (gitignored)
├── src/
│   ├── schemas.py               # Strict Pydantic schemas & prompt contracts
│   ├── sql_templates.py         # Volve Easy / Medium / Hard Join / Trap SQL candidate miner
│   ├── rewards.py               # Read-only DuckDB sandbox (<2s timeout) & TRL GRPO reward functions
│   ├── eval_harness.py          # Multi-backend 150-question benchmark & Money Table compiler
│   ├── train_sft.py             # Phase 2: Stage 1 Unsloth LoRA/QLoRA warm-start SFT
│   └── train_grpo.py            # Phase 3 & 4: Stage 2 Unsloth + TRL GRPO (RLVR) & Q4_K_M GGUF export
├── notebooks/
│   └── colab_runner.ipynb       # Colab L4 / A100 launcher (Base Eval -> SFT -> GRPO -> GGUF)
├── app/
│   ├── Modelfile.volve          # Ollama Modelfile for local ~2.5 GB Q4_K_M GGUF deployment
│   ├── server.py                # Offline FastAPI backend + live DuckDB & Pydantic verifier
│   └── static/                  # Zero-CDN control-room UI with Base-vs-GRPO toggle & SVG charts
└── tests/                       # 13 end-to-end pytest tests across DB, RLVR, splits, and demo UI
```

## Phase 1 — Build Sandbox & Verified Datasets (Local CPU, 0 CU)

```bash
# 1. Install Python 3.12 environment via uv
uv sync

# 2. Download Volve datasets and build normalized DuckDB
uv run python data/build_volve_db.py

# 3. Generate verified SFT (650), RLVR (900), Holdout (150), and 50-row NPT audit pack
uv run python data/generate_sft_rl_data.py

# 4. Run all verification tests & 150-question oracle benchmark
uv run pytest -v
uv run python -m src.eval_harness --backend oracle --run-name oracle_ceiling
```

## Phase 2 & 3 — Unsloth SFT + DuckDB-Verified GRPO (Colab L4 / A100)

Open `notebooks/colab_runner.ipynb` in Google Colab (or VS Code Colab extension), or run directly:

```bash
# Zero-shot Base benchmark
python -m src.eval_harness --backend vllm --model Qwen/Qwen3-4B --stage-label "Qwen3-4B (Zero-Shot Base)" --run-name qwen3_4b_base

# Stage 1 QLoRA SFT warm-start (r=32, alpha=64, 2 epochs)
python -m src.train_sft --model-name Qwen/Qwen3-4B --epochs 2 --output-dir checkpoints/volve-detective-4b-sft

# Stage 2 GRPO 100-step L4 smoke test (G=8, beta=0.0)
python -m src.train_grpo --smoke-test --num-generations 8

# Stage 2 GRPO full A100 run + Phase 4 Q4_K_M GGUF export (~2.5 GB)
python -m src.train_grpo --num-generations 16 --max-steps 800 --export-gguf --gguf-quant q4_k_m
```

## Phase 4 — Offline Control-Room Web Demo (`app/` + `run_demo.sh`)

```bash
# One-command 100% offline launcher (starts llama-server on your 2.4 GB Q4_K_M GGUF + FastAPI UI)
# Pressing Ctrl+C cleanly stops BOTH processes so zero background tasks drain battery:
./run_demo.sh

# Or preview UI instantly without loading the 2.4 GB GGUF into RAM:
uv run uvicorn app.server:app --port 8765
```
Open `http://localhost:8765` to explore the **3-Tab Dark Offshore Slate UI**:
1. **Ask Volve Data**: Plain-English questions $\rightarrow$ verified DuckDB SQL, auto-plotted SVG charts, and trap-question refusals.
2. **Rig Report Analyzer**: Raw Equinor Daily Drilling Reports $\rightarrow$ visual NPT downtime KPI cards & Pydantic-validated JSON.
3. **Before vs. After RL**: Your real Colab A100 Money Table (`5.7% → 88.6%` Hard Join EX) + interactive Untrained Base vs. Fine-Tuned GRPO failure-mode inspector.
