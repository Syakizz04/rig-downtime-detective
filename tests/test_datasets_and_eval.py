"""End-to-end tests for Phase 1 dataset splits and `src/eval_harness.py`."""

from __future__ import annotations

from pathlib import Path

from src.eval_harness import (
    DEFAULT_HOLDOUT_PATH,
    generate_oracle,
    load_eval_dataset,
    render_money_table_markdown,
    score_predictions,
)
from src.rewards import DEFAULT_DB_PATH

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"


def test_generated_splits_sizes_and_zero_leakage() -> None:
    sft = load_eval_dataset(PROCESSED_DIR / "sft_train.jsonl")
    rlvr = load_eval_dataset(PROCESSED_DIR / "rlvr_train.jsonl")
    holdout = load_eval_dataset(DEFAULT_HOLDOUT_PATH)
    audit = load_eval_dataset(PROCESSED_DIR / "audit_50_npt_sft.jsonl")

    assert len(sft) == 650
    assert len(rlvr) == 900
    assert len(holdout) == 150
    assert len(audit) == 50
    assert (PROCESSED_DIR / "audit_50_npt_sft.md").exists()

    sft_uids = {x["uid"] for x in sft}
    rlvr_uids = {x["uid"] for x in rlvr}
    hold_uids = {x["uid"] for x in holdout}

    assert len(sft_uids) == 650
    assert len(rlvr_uids) == 900
    assert len(hold_uids) == 150
    assert not (sft_uids & hold_uids)
    assert not (rlvr_uids & hold_uids)
    assert not (sft_uids & rlvr_uids)

    # Ensure zero (wellbore, event_date) overlap on DDR -> NPT JSON tasks across splits
    sft_npt_days = {(x["wellbore"], x["event_date"]) for x in sft if x["task_type"] == "npt_json"}
    rlvr_npt_days = {(x["wellbore"], x["event_date"]) for x in rlvr if x["task_type"] == "npt_json"}
    hold_npt_days = {(x["wellbore"], x["event_date"]) for x in holdout if x["task_type"] == "npt_json"}

    assert len(sft_npt_days) == 300
    assert len(rlvr_npt_days) == 120
    assert len(hold_npt_days) == 30
    assert not (sft_npt_days & hold_npt_days)
    assert not (rlvr_npt_days & hold_npt_days)
    assert not (sft_npt_days & rlvr_npt_days)


def test_eval_harness_oracle_ceiling_and_degraded_baseline() -> None:
    holdout = load_eval_dataset(DEFAULT_HOLDOUT_PATH)
    completions, elapsed, toks = generate_oracle(holdout)

    summary, records = score_predictions(
        items=holdout,
        completions=completions,
        db_path=DEFAULT_DB_PATH,
        elapsed_seconds=elapsed,
        total_tokens=toks,
        run_name="pytest_oracle",
        model_label="Oracle Ceiling",
    )

    assert len(records) == 150
    assert summary["counts"] == {
        "answerable_sql": 100,
        "easy_sql": 30,
        "medium_sql": 35,
        "hard_join_sql": 35,
        "trap_sql": 20,
        "npt_json": 30,
    }

    m = summary["metrics"]
    assert m["sql_syntax_validity_pct"] == 100.0
    assert m["execution_accuracy_ex_pct"] == 100.0
    assert m["easy_ex_pct"] == 100.0
    assert m["medium_ex_pct"] == 100.0
    assert m["hard_join_ex_pct"] == 100.0
    assert m["npt_json_schema_validity_pct"] == 100.0
    assert m["npt_category_f1_pct"] == 100.0
    assert m["trap_refusal_accuracy_pct"] == 100.0
    assert m["mean_total_reward"] == 3.25

    # Simulate a weak baseline that always outputs a dummy SELECT 1 query
    weak_completions = ["<think>Guessing dummy query.</think>\n```sql\nSELECT 1;\n```"] * len(holdout)
    weak_summary, _ = score_predictions(
        items=holdout,
        completions=weak_completions,
        db_path=DEFAULT_DB_PATH,
        elapsed_seconds=1.0,
        total_tokens=1500,
        run_name="pytest_weak",
        model_label="Dummy SELECT 1 Baseline",
    )
    wm = weak_summary["metrics"]
    assert wm["sql_syntax_validity_pct"] == 100.0
    assert wm["sql_safe_execution_pct"] == 0.0  # Anti-reward-hacking blocks SELECT 1
    assert wm["execution_accuracy_ex_pct"] == 0.0
    assert wm["trap_refusal_accuracy_pct"] == 0.0
    assert wm["npt_category_f1_pct"] == 0.0

    md = render_money_table_markdown([weak_summary, summary])
    assert "Dummy SELECT 1 Baseline" in md
    assert "Oracle Ceiling" in md
    assert "Hard Join EX" in md
