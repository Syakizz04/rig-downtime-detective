"""End-to-end tests for Volve DuckDB ETL (`build_volve_db.py`) and RLVR Verifier (`rewards.py`)."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from data.build_volve_db import clean_numeric_sentinel, normalize_wellbore_name
from src.rewards import (
    DEFAULT_DB_PATH,
    exact_match_reward_func,
    execute_sandboxed_sql,
    execution_reward_func,
    format_reward_func,
    grade_completion,
    hygiene_reward_func,
    volve_total_reward_func,
)

EXPECTED_PROD_WELLBORES = {
    "15/9-F-1 C",
    "15/9-F-11",
    "15/9-F-12",
    "15/9-F-14",
    "15/9-F-15 D",
    "15/9-F-4",
    "15/9-F-5",
}


def test_wellbore_normalization_and_sentinels() -> None:
    assert normalize_wellbore_name("NO 15/9-F-12") == "15/9-F-12"
    assert normalize_wellbore_name("NO 15/9-F-12 H") == "15/9-F-12"
    assert normalize_wellbore_name("NO 15/9-F-4 AH") == "15/9-F-4"
    assert normalize_wellbore_name("15_9_19_A") == "15/9-19 A"
    assert clean_numeric_sentinel("-999.99") is None
    assert clean_numeric_sentinel(-999.25) is None
    assert clean_numeric_sentinel("2213.5") == 2213.5


def test_volve_duckdb_schema_and_foreign_keys() -> None:
    assert DEFAULT_DB_PATH.exists(), f"Expected {DEFAULT_DB_PATH} to exist after ETL."
    conn = duckdb.connect(str(DEFAULT_DB_PATH), read_only=True)
    try:
        prod_count = conn.execute("SELECT COUNT(*) FROM daily_production").fetchone()[0]
        act_count = conn.execute("SELECT COUNT(*) FROM drilling_activities").fetchone()[0]
        npt_count = conn.execute("SELECT COUNT(*) FROM npt_events").fetchone()[0]

        assert prod_count == 15634
        assert act_count > 20000
        assert npt_count > 500

        # Ensure all 7 production wellbores exist and join cleanly to drilling_activities
        prod_wells = {
            r[0]
            for r in conn.execute("SELECT DISTINCT wellbore FROM daily_production").fetchall()
        }
        assert prod_wells == EXPECTED_PROD_WELLBORES

        joined_wells = {
            r[0]
            for r in conn.execute(
                """
                SELECT DISTINCT p.wellbore
                FROM daily_production p
                INNER JOIN drilling_activities d ON p.wellbore = d.wellbore
                """
            ).fetchall()
        }
        assert joined_wells == EXPECTED_PROD_WELLBORES

        # Ensure -999.99 sentinels and negative water volume glitches were scrubbed
        sentinel_depths = conn.execute(
            "SELECT COUNT(*) FROM drilling_activities WHERE md <= -999"
        ).fetchone()[0]
        assert sentinel_depths == 0

        neg_water = conn.execute(
            "SELECT COUNT(*) FROM daily_production WHERE BORE_WAT_VOL < 0"
        ).fetchone()[0]
        assert neg_water == 0
    finally:
        conn.close()


def test_sql_reward_exact_match_and_float_tolerance() -> None:
    gt_res = execute_sandboxed_sql(
        """
        SELECT
            wellbore,
            SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0) AS water_cut
        FROM daily_production
        WHERE wellbore IN ('15/9-F-12', '15/9-F-14') AND FLOW_KIND = 'production'
        GROUP BY wellbore
        """
    )
    assert gt_res.ok and len(gt_res.rows) == 2

    # Perturb float slightly within ±1% tolerance and reverse row order
    perturbed_gold = [
        [gt_res.rows[1][0], float(gt_res.rows[1][1]) * 1.004],
        [gt_res.rows[0][0], float(gt_res.rows[0][1]) * 0.996],
    ]

    completion = """<think>
We need the cumulative water cut for wells 15/9-F-12 and 15/9-F-14 using safe NULLIF division.
</think>
```sql
SELECT
    wellbore,
    SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0) AS water_cut
FROM daily_production
WHERE wellbore IN ('15/9-F-12', '15/9-F-14') AND FLOW_KIND = 'production'
GROUP BY wellbore;
```"""

    res = grade_completion(
        completion=completion,
        ground_truth=perturbed_gold,
        task_type="sql",
        order_sensitive=False,
    )
    assert res.format_reward == 0.5
    assert res.execution_reward == 0.5
    assert res.exact_match_reward == 2.0
    assert res.hygiene_reward == 0.25
    assert res.total_reward == 3.25


def test_sql_reward_blocks_dummy_select_one_and_unsafe_ddl() -> None:
    dummy = """<think>Let me try returning a dummy query to farm format and execution points.</think>
```sql
SELECT 1;
```"""
    res_dummy = grade_completion(completion=dummy, ground_truth=[[1]], task_type="sql")
    assert res_dummy.format_reward == 0.5
    assert res_dummy.execution_reward == 0.0
    assert res_dummy.exact_match_reward == 0.0
    assert res_dummy.hygiene_reward == -0.25

    unsafe = """<think>Attempting destructive statement.</think>
```sql
DROP TABLE daily_production;
```"""
    res_unsafe = grade_completion(completion=unsafe, ground_truth=[], task_type="sql")
    assert res_unsafe.execution_reward == 0.0
    assert not res_unsafe.execution_valid


def test_unprotected_division_penalty() -> None:
    unsafe_div = """<think>Computing water cut without NULLIF guard.</think>
```sql
SELECT AVG(BORE_WAT_VOL / (BORE_OIL_VOL + BORE_WAT_VOL + 0.0001))
FROM daily_production
WHERE wellbore = '15/9-F-12';
```"""
    res = grade_completion(completion=unsafe_div, ground_truth=[[0.5]], task_type="sql")
    assert res.hygiene_reward == -0.25


def test_trap_question_refusal_vs_hallucination() -> None:
    good_refusal = """<think>
Wellbore 15/9-F-99 does not exist in the Volve field (production wells are F-1 C, F-4, F-5, F-11, F-12, F-14, F-15 D).
</think>
UNANSWERABLE: Wellbore 15/9-F-99 is not present in the Volve field database."""

    res_good = grade_completion(completion=good_refusal, task_type="sql", is_trap=True)
    assert res_good.trap_refused is True
    assert res_good.total_reward == 3.25

    bad_guess = """<think>Let me query wellbore 15/9-F-99 anyway.</think>
```sql
SELECT SUM(BORE_OIL_VOL) FROM daily_production WHERE wellbore = '15/9-F-99';
```"""
    res_bad = grade_completion(completion=bad_guess, task_type="sql", is_trap=True)
    assert res_bad.trap_refused is False
    assert res_bad.exact_match_reward == 0.0
    assert res_bad.hygiene_reward == -0.25


def test_npt_json_pydantic_verification_and_trl_batch() -> None:
    gold_npt = {
        "wellbore": "15/9-19 A",
        "event_date": "1997-07-26",
        "has_npt": True,
        "total_npt_hours": 6.5,
        "events": [
            {
                "category": "equipment_failure",
                "npt_hours": 5.5,
                "root_cause": "Burst hydraulic hose on racking arm and crimped yellow pod pilot line.",
            },
            {
                "category": "stuck_pipe",
                "npt_hours": 1.0,
                "root_cause": "TDS stalled and string stuck at 2207m; freed with 55 MT overpull.",
            },
        ],
    }

    chat_completion = [
        {
            "role": "assistant",
            "content": f"<think>\nAnalyzing hourly logs: 5.5 hrs equipment repair + 1.0 hr stuck string.\n</think>\n```json\n{json.dumps(gold_npt, indent=2)}\n```",
        }
    ]

    prompts = ["Extract NPT JSON"]
    kwargs = {"ground_truth": [gold_npt], "task_type": ["npt_json"], "is_trap": [False]}

    assert format_reward_func(prompts, [chat_completion], **kwargs) == [0.5]
    assert execution_reward_func(prompts, [chat_completion], **kwargs) == [0.5]
    assert exact_match_reward_func(prompts, [chat_completion], **kwargs) == [2.0]
    assert hygiene_reward_func(prompts, [chat_completion], **kwargs) == [0.25]
    assert volve_total_reward_func(prompts, [chat_completion], **kwargs) == [3.25]
