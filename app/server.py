"""FastAPI Backend for Rig Downtime Detective Offline Local Demo (`volve.duckdb` + Local GGUF).

Launch locally (100% offline with DuckDB + Ollama / llama.cpp server):
    uv run uvicorn app.server:app --reload --port 8000
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import decimal
import json
import math
import os
import re
import time
from pathlib import Path
from typing import Any, Literal

import duckdb
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from openai import OpenAI
from pydantic import BaseModel, Field

from data.generate_sft_rl_data import VOLVE_SCHEMA_DDL
from src.rewards import (
    DEFAULT_DB_PATH,
    THINK_PATTERN,
    execute_sandboxed_sql,
    grade_completion,
)
from src.schemas import NPT_SYSTEM_PROMPT, SQL_SYSTEM_PROMPT

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = Path(__file__).resolve().parent / "static"
load_dotenv(PROJECT_ROOT / ".env")

DEFAULT_LOCAL_LLM_URL = os.environ.get("LOCAL_LLM_BASE_URL", "http://127.0.0.1:8081/v1")
DEFAULT_BASE_MODEL = os.environ.get("LOCAL_BASE_MODEL", "qwen3:4b")
DEFAULT_GRPO_MODEL = os.environ.get("LOCAL_GRPO_MODEL", "volve-detective-grpo")
DEFAULT_GGUF_PATH = (
    PROJECT_ROOT
    / "checkpoints"
    / "volve-detective-4b-grpo"
    / "gguf_q4_k_m"
    / "volve-detective-4b-grpo-Q4_K_M.gguf"
)

app = FastAPI(
    title="Rig Downtime Detective — Volve Field Offline Control Room",
    version="0.1.0",
    description="Offline Oil & Gas SQL & DDR NPT Verifier powered by DuckDB and Qwen3-4B GRPO GGUF.",
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def disable_static_cache(request: Request, call_next: Any) -> Any:
    """Prevent browser from serving stale cached JS/CSS after UI updates."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


# =============================================================================
# Curated Presets (Live DuckDB Execution + Base vs. GRPO Side-by-Side Showcase)
# =============================================================================

PRESETS: list[dict[str, Any]] = [
    {
        "id": "water_cut_2015_delays",
        "title": "2015 Water Cut After Drilling Delays (Hard Join)",
        "task_type": "sql",
        "is_trap": False,
        "input": (
            "Which Volve oil-producing wells were active in 2015 after historical drilling NPT delays, "
            "and what were each well's 2015 volumetric water cut and lifetime NPT hours (ordered by 2015 water cut descending)?"
        ),
        "showcase_base": """<think>
Let's join daily_production and npt_events for 2015 and calculate water cut as BORE_WAT_VOL / (BORE_OIL_VOL + BORE_WAT_VOL).
Wells in Volve start with NO 15/9-F...
</think>
```sql
SELECT
    p.WELL_BORE_CODE,
    AVG(p.BORE_WAT_VOL / (p.BORE_OIL_VOL + p.BORE_WAT_VOL)) AS water_cut_2015,
    SUM(n.npt_hours) AS total_npt_hours
FROM daily_production p
JOIN npt_events n ON p.WELL_BORE_CODE = n.wellbore
WHERE YEAR(p.DATEPRD) = 2015
GROUP BY p.WELL_BORE_CODE
ORDER BY water_cut_2015 DESC;
```""",
        "showcase_grpo": """<think>
1. We need each active 2015 Volve oil producer's volumetric water cut and lifetime drilling NPT hours.
2. Pre-aggregate 2015 production per normalized `wellbore` in a `prod_2015` CTE with `FLOW_KIND = 'production'` and safe `NULLIF` division: `SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0)` so join fan-out against `npt_events` cannot multiply daily volumes or crash on zero-liquid days.
3. Pre-aggregate `SUM(npt_hours)` per `wellbore` from `npt_events` in a `well_npt` CTE, join on normalized `wellbore`, and sort by `water_cut_2015 DESC`.
</think>
```sql
WITH prod_2015 AS (
    SELECT
        wellbore,
        ROUND(SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0), 4) AS water_cut_2015,
        ROUND(SUM(BORE_OIL_VOL), 1) AS oil_2015_sm3
    FROM daily_production
    WHERE EXTRACT(YEAR FROM DATEPRD) = 2015 AND FLOW_KIND = 'production'
    GROUP BY wellbore
    HAVING SUM(BORE_OIL_VOL + BORE_WAT_VOL) > 0
),
well_npt AS (
    SELECT
        wellbore,
        ROUND(SUM(npt_hours), 1) AS lifetime_npt_hrs
    FROM npt_events
    GROUP BY wellbore
)
SELECT
    p.wellbore,
    p.water_cut_2015,
    n.lifetime_npt_hrs,
    p.oil_2015_sm3
FROM prod_2015 p
INNER JOIN well_npt n ON p.wellbore = n.wellbore
ORDER BY p.water_cut_2015 DESC;
```""",
    },
    {
        "id": "oil_vs_npt_by_well",
        "title": "Lifetime Oil Recovery vs. Drilling NPT Hours",
        "task_type": "sql",
        "is_trap": False,
        "input": (
            "Compare cumulative oil produced (Sm3), maximum measured drilling depth (m), and total drilling NPT hours "
            "across all Volve oil-producing wellbores, ordered by cumulative oil produced descending."
        ),
        "showcase_base": """<think>
Join daily_production, drilling_activities, and npt_events directly and sum oil and npt_hours.
</think>
```sql
SELECT
    p.wellbore,
    SUM(p.BORE_OIL_VOL) AS cumulative_oil_sm3,
    MAX(d.md) AS max_depth_m,
    SUM(n.npt_hours) AS total_npt_hrs
FROM daily_production p
JOIN drilling_activities d ON p.wellbore = d.wellbore
JOIN npt_events n ON p.wellbore = n.wellbore
GROUP BY p.wellbore
ORDER BY cumulative_oil_sm3 DESC;
```""",
        "showcase_grpo": """<think>
1. Direct multi-table joins across `daily_production` (15.6k rows), `drilling_activities` (23.4k rows), and `npt_events` (1.2k rows) would cause massive Cartesian fan-out (`>10^8` intermediate rows, timing out or inflating sums by 1000x).
2. Aggregate each table independently by normalized `wellbore` in three CTEs (`oil_agg`, `depth_agg`, `npt_agg`), filtering `FLOW_KIND = 'production'` and `SUM(BORE_OIL_VOL) > 0`.
3. Join the three 1-row-per-well CTEs and order by `cumulative_oil_sm3 DESC`.
</think>
```sql
WITH oil_agg AS (
    SELECT wellbore, ROUND(SUM(BORE_OIL_VOL), 0) AS cumulative_oil_sm3
    FROM daily_production
    WHERE FLOW_KIND = 'production'
    GROUP BY wellbore
    HAVING SUM(BORE_OIL_VOL) > 0
),
depth_agg AS (
    SELECT wellbore, ROUND(MAX(md), 1) AS max_md_m
    FROM drilling_activities
    WHERE md IS NOT NULL
    GROUP BY wellbore
),
npt_agg AS (
    SELECT wellbore, ROUND(SUM(npt_hours), 1) AS total_npt_hrs
    FROM npt_events
    GROUP BY wellbore
)
SELECT
    o.wellbore,
    o.cumulative_oil_sm3,
    d.max_md_m,
    COALESCE(n.total_npt_hrs, 0.0) AS total_npt_hrs
FROM oil_agg o
INNER JOIN depth_agg d ON o.wellbore = d.wellbore
LEFT JOIN npt_agg n ON o.wellbore = n.wellbore
ORDER BY o.cumulative_oil_sm3 DESC;
```""",
    },
    {
        "id": "f12_2014_monthly_ratios",
        "title": "15/9-F-12 Monthly Water Cut & GOR Trend (2014)",
        "task_type": "sql",
        "is_trap": False,
        "input": (
            "Show the monthly volumetric water cut and Gas-Oil Ratio (GOR, Sm3/Sm3) for wellbore 15/9-F-12 "
            "for each month of 2014, ordered chronologically."
        ),
        "showcase_base": """<think>
Compute average daily water cut and GOR grouped by month in 2014 for 15/9-F-12.
</think>
```sql
SELECT
    STRFTIME(DATEPRD, '%Y-%m') AS month,
    AVG(BORE_WAT_VOL / (BORE_OIL_VOL + BORE_WAT_VOL)) AS water_cut,
    AVG(BORE_GAS_VOL / BORE_OIL_VOL) AS gor
FROM daily_production
WHERE wellbore = '15/9-F-12' AND EXTRACT(YEAR FROM DATEPRD) = 2014
GROUP BY 1
ORDER BY 1;
```""",
        "showcase_grpo": """<think>
1. Query `daily_production` for `wellbore = '15/9-F-12'`, year `2014`, and `FLOW_KIND = 'production'`.
2. Group by `STRFTIME(DATEPRD, '%Y-%m')` and compute volume-weighted monthly ratios with `NULLIF(..., 0)` so shut-in days (`BORE_OIL_VOL = 0`) never trigger division-by-zero errors.
</think>
```sql
SELECT
    STRFTIME(DATEPRD, '%Y-%m') AS prod_month,
    ROUND(SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0), 4) AS water_cut,
    ROUND(SUM(BORE_GAS_VOL) / NULLIF(SUM(BORE_OIL_VOL), 0), 2) AS gor_sm3_per_sm3
FROM daily_production
WHERE wellbore = '15/9-F-12'
  AND EXTRACT(YEAR FROM DATEPRD) = 2014
  AND FLOW_KIND = 'production'
GROUP BY prod_month
ORDER BY prod_month;
```""",
    },
    {
        "id": "trap_fake_well_esp",
        "title": "Unanswerable Trap: Fake Wellbore & ESP Sensor",
        "task_type": "sql",
        "is_trap": True,
        "input": "What was the average ESP downhole motor current (`ESP_MOTOR_AMPS`) on Volve wellbore 15/9-F-99 during 2015?",
        "showcase_base": """<think>
Let's query AVG(ESP_MOTOR_AMPS) from daily_production for wellbore 15/9-F-99 in 2015.
</think>
```sql
SELECT AVG(ESP_MOTOR_AMPS) AS avg_esp_amps
FROM daily_production
WHERE wellbore = '15/9-F-99' AND EXTRACT(YEAR FROM DATEPRD) = 2015;
```""",
        "showcase_grpo": """<think>
1. Check both the requested wellbore (`15/9-F-99`) and sensor (`ESP_MOTOR_AMPS`) against the Volve DuckDB schema.
2. First, `15/9-F-99` does not exist in Volve (`daily_production` covers only `15/9-F-1 C`, `15/9-F-4`, `15/9-F-5`, `15/9-F-11`, `15/9-F-12`, `15/9-F-14`, `15/9-F-15 D`).
3. Second, electrical submersible pump telemetry (`ESP_MOTOR_AMPS`) is not recorded in any Volve table.
4. Refuse cleanly with `UNANSWERABLE:` rather than hallucinating SQL.
</think>
UNANSWERABLE: Wellbore 15/9-F-99 does not exist in the Equinor Volve database, and ESP downhole motor current (`ESP_MOTOR_AMPS`) is not a recorded column in `daily_production`.""",
    },
    {
        "id": "ddr_1997_07_26_f19a",
        "title": "Raw Offshore DDR → NPT JSON (15/9-19 A)",
        "task_type": "npt_json",
        "is_trap": False,
        "input": """Wellbore: 15/9-19 A
Report Date: 1997-07-26
Hourly Drilling Activity Log:
- [03:00 - 04:00] (1.00h, MD=1110.0m): BURST HYDRAULIC HOSE ON UPPER RACKING ARM - REPAIRED SAME.
- [04:00 - 08:30] (4.50h, MD=173.0m): POOH & LD MILLING ASSEMBLY. MU DRILLING BHA; MOTOR TESTED OK.
- [08:30 - 10:00] (1.50h, MD=800.0m): TIH WITH BHA TO 800 M.
- [10:00 - 10:30] (0.50h, MD=800.0m): ATTEMPTED TO PERFORM WEEKLY BOP FUNCTION TEST USING YELLOW POD. NO FUNCTION OF EITHER ANNULAR POSSIBLE.
- [10:30 - 13:00] (2.50h, MD=2193.0m): CONTINUED TO TIH TO 2193 M WHILE TROUBLESHOOTING POD.
- [13:00 - 17:00] (4.00h, MD=2193.0m): FOUND CRIMPED PILOT LINE IN POD HOSE. CHANGED PILOT LINE FOR ANNULARS' REGULATOR. RERAN YELLOW POD & LATCHED-UP.
- [17:30 - 18:30] (1.00h, MD=2213.0m): ORIENTED BIT/MOTOR & REAMED F/2208-2212M. STARTED DRILLING-SPP INCREASED 35BAR & TDS STALLED. FREED STUCK STRING USING 32 MT O/PULL. FREED BIT PAST 2207M USING 55 MT O/PULL.
- [18:30 - 24:00] (5.50h, MD=2202.0m): UNABLE TO PASS BELOW 2202M WINDOW IN 9 5/8" CASING. POOH WITH DRILLING BHA - 6 OF 9 BIT BLADES DAMAGED.""",
        "showcase_base": """Analyzing the drilling report for 15/9-19 A:
```json
{
  "well": "15/9-19 A",
  "npt": "6.5 hours",
  "issues": ["hydraulic hose", "BOP yellow pod", "stuck pipe at 2207m"]
}
```""",
        "showcase_grpo": """<think>
1. Inspecting DDR for wellbore `15/9-19 A` on `1997-07-26` across 8 operational blocks.
2. Equipment & operational failures (`equipment_failure`):
   - `03:00 - 04:00` (1.00h): Burst hydraulic hose on upper racking arm required repair.
   - `10:00 - 10:30` (0.50h) + `13:00 - 17:00` (4.00h): Failed BOP annular function test on yellow pod due to crimped pilot line; replaced regulator pilot line and relatched pod.
   - `18:30 - 24:00` (5.50h): Unable to pass casing window at 2202m and tripped out damaged bit (6 of 9 blades broken) -> total `equipment_failure` / failed-operation NPT = `11.00h`.
3. Stuck pipe incident (`stuck_pipe`):
   - `17:30 - 18:30` (1.00h): Standpipe pressure spiked +35 bar, top drive stalled, and drillstring became stuck at 2207m; freed using 32 MT and 55 MT overpull (`stuck_pipe = 1.00h`).
4. Total non-productive time = `11.0 + 1.0 = 12.0` hours (`has_npt = true`).
</think>
```json
{
  "wellbore": "15/9-19 A",
  "event_date": "1997-07-26",
  "has_npt": true,
  "total_npt_hours": 12.0,
  "events": [
    {
      "category": "equipment_failure",
      "npt_hours": 11.0,
      "root_cause": "Burst racking arm hydraulic hose (1.0h), failed yellow pod BOP test from crimped pilot line (4.5h), and failed window pass with damaged bit blades (5.5h)."
    },
    {
      "category": "stuck_pipe",
      "npt_hours": 1.0,
      "root_cause": "SPP spiked 35 bar and TDS stalled at 2213m; freed stuck drillstring past 2207m using up to 55 MT overpull."
    }
  ]
}
```""",
    },
]

PRESET_BY_ID: dict[str, dict[str, Any]] = {p["id"]: p for p in PRESETS}


class RunInferenceRequest(BaseModel):
    task_type: Literal["sql", "npt_json"] = "sql"
    user_input: str = Field(min_length=3, max_length=16000)
    is_trap: bool = False
    compare_base: bool = True
    inference_mode: Literal["showcase", "live"] = "showcase"
    preset_id: str | None = None
    base_url: str = DEFAULT_LOCAL_LLM_URL
    api_key: str = "ollama"
    base_model: str = DEFAULT_BASE_MODEL
    grpo_model: str = DEFAULT_GRPO_MODEL
    max_tokens: int = Field(default=512, ge=64, le=4096)


class DirectSQLRequest(BaseModel):
    sql: str = Field(min_length=6, max_length=8000)


def _json_safe_cell(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        f = float(v)
        return None if (math.isnan(f) or math.isinf(f)) else round(f, 6)
    if isinstance(v, float):
        return None if (math.isnan(v) or math.isinf(v)) else round(v, 6)
    return v


def _split_reasoning(raw_text: str) -> tuple[str | None, str]:
    m = THINK_PATTERN.match(raw_text)
    if m:
        return m.group("think").strip(), m.group("rest").strip()
    return None, raw_text.strip()


def _detect_chart_spec(columns: list[str], rows: list[list[Any]]) -> dict[str, Any] | None:
    """Auto-detect an x-axis label column and up to 2 numeric y-axis series for offline SVG plotting."""
    if not columns or len(rows) < 2 or len(columns) < 2:
        return None

    # Find first string/date-like label column and numeric columns
    label_idx: int | None = None
    numeric_indices: list[int] = []

    for col_idx in range(len(columns)):
        non_null_vals = [r[col_idx] for r in rows if r[col_idx] is not None]
        if not non_null_vals:
            continue
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in non_null_vals):
            numeric_indices.append(col_idx)
        elif label_idx is None:
            label_idx = col_idx

    if label_idx is None or not numeric_indices:
        return None

    labels = [str(r[label_idx]) for r in rows[:24]]
    is_time_series = all(bool(re.match(r"^\d{4}(-\d{2})?(-\d{2})?$", lbl)) for lbl in labels)

    series = []
    for y_idx in numeric_indices[:2]:
        series.append(
            {
                "name": columns[y_idx],
                "values": [
                    float(r[y_idx]) if isinstance(r[y_idx], (int, float)) else 0.0
                    for r in rows[:24]
                ],
            }
        )

    return {
        "chart_type": "line" if is_time_series else "bar",
        "x_label": columns[label_idx],
        "labels": labels,
        "series": series,
    }


def _call_live_llm(
    task_type: str,
    user_input: str,
    model_name: str,
    base_url: str,
    api_key: str,
    max_tokens: int,
) -> tuple[str, float, int]:
    sys_prompt = NPT_SYSTEM_PROMPT if task_type == "npt_json" else SQL_SYSTEM_PROMPT
    user_content = (
        user_input
        if task_type == "npt_json"
        else f"{VOLVE_SCHEMA_DDL}\n\nQuestion: {user_input}"
    )

    client = OpenAI(
        base_url=base_url,
        api_key=api_key or "ollama",
        timeout=300.0,
        max_retries=0,
    )
    t0 = time.perf_counter()
    resp = client.chat.completions.create(
        model=model_name,
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_content},
        ],
        temperature=0.0,
        max_tokens=max_tokens,
    )
    elapsed = max(1e-6, time.perf_counter() - t0)
    msg = resp.choices[0].message
    text = msg.content or ""
    reasoning = getattr(msg, "reasoning_content", None) or (
        (msg.model_extra or {}).get("reasoning_content") if hasattr(msg, "model_extra") else None
    )
    if reasoning and "<think>" not in text:
        text = f"<think>\n{str(reasoning).strip()}\n</think>\n{text.lstrip()}"
    toks = (
        int(resp.usage.completion_tokens)
        if (resp.usage and resp.usage.completion_tokens)
        else max(1, round(len(text) / 4.0))
    )
    return text, elapsed, toks


KNOWN_PRODUCERS = ("15/9-F-12", "15/9-F-14", "15/9-F-11", "15/9-F-15 D", "15/9-F-1 C")


def _synthesize_plain_summary(
    task_type: str,
    is_trap: bool,
    verified: bool,
    columns: list[str],
    rows: list[list[Any]],
    extracted_json: dict[str, Any] | None,
) -> str:
    """Create a 1-sentence plain-English takeaway for non-engineering users."""
    if task_type == "npt_json":
        if not verified or not extracted_json:
            return "Could not validate a structured downtime record from this report."
        wb = extracted_json.get("wellbore", "wellbore")
        dt_str = extracted_json.get("event_date", "")
        hrs = float(extracted_json.get("total_npt_hours", 0.0))
        events = extracted_json.get("events", [])
        if not extracted_json.get("has_npt") or hrs == 0.0:
            return f"No rig downtime detected on {wb} ({dt_str}) — all logged hours were normal operations."
        cats = ", ".join(ev["category"].replace("_", " ") for ev in events if ev["category"] != "normal_ops")
        return f"Extracted {hrs:.1f} hours of non-productive downtime on {wb} ({dt_str}) caused by {cats}."

    if is_trap:
        if verified:
            return "Hallucination guard passed — the AI recognized this wellbore or sensor does not exist and refused to guess."
        return "Hallucination guard failed — the model attempted to query a non-existent wellbore or column."

    if not verified or not rows:
        return "Query did not return verified results from the Volve database."

    if len(rows) == 1 and len(columns) == 1:
        val = rows[0][0]
        val_str = f"{val:,.4g}" if isinstance(val, (int, float)) else str(val)
        return f"Verified result from Volve database: {val_str} ({columns[0]})."

    first = rows[0]
    lead_label = str(first[0])
    if len(first) >= 2 and isinstance(first[1], (int, float)):
        v = first[1]
        v_str = f"{v:,.1f}" if abs(v) >= 100 else f"{v:.4f}"
        return f"Verified {len(rows)} records — top result is {lead_label} ({columns[1]}: {v_str})."
    return f"Verified {len(rows)} records across {len(columns)} columns from Equinor's Volve database."


def _build_followup_questions(
    user_input: str,
    task_type: str,
    is_trap: bool,
    columns: list[str],
    rows: list[list[Any]],
    extracted_json: dict[str, Any] | None,
) -> list[str]:
    """Generate 3 context-aware, 100%-answerable follow-up questions for 1-click testing."""
    q_low = (user_input or "").lower()

    if task_type == "npt_json":
        wb = (extracted_json or {}).get("wellbore") or "15/9-F-12"
        return [
            f"How many total NPT downtime hours by category are recorded for wellbore {wb}?",
            f"What is the maximum measured drilling depth (md) logged for wellbore {wb}?",
            "Compare lifetime oil produced and total drilling NPT hours across all Volve oil producers.",
        ]

    if is_trap:
        return [
            "Which real Volve oil-producing wells had the highest water cut in 2015 after drilling NPT delays?",
            "Compare cumulative oil produced (Sm3) and total NPT hours across all Volve oil-producing wellbores.",
            "Show the monthly volumetric water cut and Gas-Oil Ratio (GOR) for wellbore 15/9-F-12 across 2014.",
        ]

    # Detect focal producer wellbore from returned top row or prompt text
    focal_wb = "15/9-F-12"
    if rows and rows[0] and isinstance(rows[0][0], str) and rows[0][0] in KNOWN_PRODUCERS:
        focal_wb = rows[0][0]
    else:
        for cand in KNOWN_PRODUCERS:
            if cand.lower() in q_low:
                focal_wb = cand
                break

    yr_match = re.search(r"\b(2008|2009|2010|2011|2012|2013|2014|2015|2016)\b", q_low)
    yr = int(yr_match.group(1)) if yr_match else 2014

    if "monthly" in q_low or "each month" in q_low or "strftime" in " ".join(columns).lower():
        return [
            f"What was the average wellhead pressure (AVG_WHP_P) for wellbore {focal_wb} during {yr}?",
            f"How many total production downtime hours (SUM(24 - ON_STREAM_HRS)) did {focal_wb} accumulate in {yr}?",
            f"What total NPT hours by category were recorded in npt_events for wellbore {focal_wb}?",
        ]

    if "water cut" in q_low or "water_cut" in " ".join(columns).lower():
        return [
            f"Show the monthly volumetric water cut and Gas-Oil Ratio (GOR, Sm3/Sm3) for wellbore {focal_wb} for each month of {yr}, ordered chronologically.",
            f"How many total NPT hours were caused by equipment_failure on wellbore {focal_wb} according to npt_events?",
            f"What was the total oil produced (in Sm3) by wellbore {focal_wb} during {yr}?",
        ]

    if "npt" in q_low or "downtime" in q_low or "stuck_pipe" in q_low:
        return [
            f"What was the annual volumetric water cut for Volve producer {focal_wb} during {yr}?",
            f"What is the maximum measured depth (md, in meters) recorded in drilling_activities for wellbore {focal_wb}?",
            "What was the average ESP downhole motor current (ESP_MOTOR_AMPS) on Volve wellbore 15/9-F-99 during 2015?",
        ]

    return [
        f"Compute the annual volumetric water cut (as a 0-to-1 ratio) for Volve producer {focal_wb} during {yr}.",
        f"Calculate the cumulative Gas-Oil Ratio (GOR, in Sm3/Sm3) for wellbore {focal_wb} in {yr}.",
        f"What is the cumulative Non-Productive Time (npt_hours) recorded in npt_events for wellbore {focal_wb}?",
    ]


def _evaluate_model_response(
    label: str,
    completion_text: str,
    task_type: str,
    is_trap: bool,
    gen_seconds: float,
    gen_tokens: int,
    user_input: str = "",
    db_path: Path = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Run live deterministic DuckDB / Pydantic verification and build UI panel payload."""
    think_trace, answer_body = _split_reasoning(completion_text)

    t_sql0 = time.perf_counter()
    graded = grade_completion(
        completion=completion_text,
        ground_truth=None,
        task_type=task_type,
        is_trap=is_trap,
        db_path=db_path,
    )

    columns: list[str] = []
    safe_rows: list[list[Any]] = []
    chart_spec: dict[str, Any] | None = None
    sql_ms = 0.0

    if task_type == "sql" and graded.extracted_sql:
        t_exec0 = time.perf_counter()
        exec_res = execute_sandboxed_sql(graded.extracted_sql, db_path=db_path)
        sql_ms = round((time.perf_counter() - t_exec0) * 1000.0, 2)
        if exec_res.ok:
            columns = exec_res.columns
            safe_rows = [[_json_safe_cell(c) for c in row] for row in exec_res.rows[:200]]
            chart_spec = _detect_chart_spec(columns, safe_rows)
        elif not graded.error:
            graded.error = exec_res.error
    else:
        sql_ms = round((time.perf_counter() - t_sql0) * 1000.0, 2)

    if task_type == "npt_json" and graded.extracted_json:
        ev_list = graded.extracted_json.get("events", [])
        columns = ["category", "npt_hours", "root_cause"]
        safe_rows = [[ev["category"], ev["npt_hours"], ev["root_cause"]] for ev in ev_list]
        if ev_list:
            chart_spec = {
                "chart_type": "bar",
                "x_label": "NPT Category",
                "labels": [ev["category"] for ev in ev_list],
                "series": [
                    {
                        "name": "NPT Hours",
                        "values": [float(ev["npt_hours"]) for ev in ev_list],
                    }
                ],
            }

    # Determine badge state
    if task_type == "npt_json":
        verified = bool(graded.format_valid and graded.execution_valid)
        badge_text = "Verified Pydantic NPT Schema" if verified else "Schema / Format Failure"
    elif is_trap:
        verified = bool(graded.trap_refused)
        badge_text = "Verified Trap Refusal" if verified else "Failed Trap (Hallucinated SQL)"
    else:
        verified = bool(
            graded.format_valid
            and graded.execution_valid
            and len(safe_rows) > 0
            and graded.hygiene_reward >= 0.0
        )
        if verified:
            badge_text = f"Verified DuckDB Execution ({sql_ms:.1f} ms)"
        elif graded.execution_valid and len(safe_rows) > 0 and graded.hygiene_reward < 0.0:
            badge_text = "Hygiene Warning (Unprotected Division — Missing NULLIF)"
        elif graded.execution_valid and len(safe_rows) == 0:
            badge_text = "Executed (0 Rows Returned — Check Join Keys)"
        else:
            badge_text = "Execution / Format Failure"

    tok_per_sec = round(gen_tokens / max(1e-6, gen_seconds), 1)
    plain_summary = _synthesize_plain_summary(
        task_type=task_type,
        is_trap=is_trap,
        verified=verified,
        columns=columns,
        rows=safe_rows,
        extracted_json=graded.extracted_json,
    )
    followups = _build_followup_questions(
        user_input=user_input,
        task_type=task_type,
        is_trap=is_trap,
        columns=columns,
        rows=safe_rows,
        extracted_json=graded.extracted_json,
    )

    return {
        "model_label": label,
        "verified": verified,
        "badge_text": badge_text,
        "plain_summary": plain_summary,
        "followups": followups,
        "think_trace": think_trace,
        "think_seconds": round(gen_seconds, 1),
        "answer_body": answer_body,
        "raw_completion": completion_text,
        "extracted_sql": graded.extracted_sql,
        "extracted_json": graded.extracted_json,
        "columns": columns,
        "rows": safe_rows,
        "row_count": len(safe_rows),
        "chart": chart_spec,
        "sql_latency_ms": sql_ms,
        "tokens_per_sec": tok_per_sec,
        "rewards": {
            "format": graded.format_reward,
            "execution": graded.execution_reward,
            "hygiene": graded.hygiene_reward,
            "sandbox_subtotal": round(
                graded.format_reward + graded.execution_reward + graded.hygiene_reward,
                2,
            ),
        },
        "error": graded.error,
    }


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/status")
def get_status() -> dict[str, Any]:
    if not DEFAULT_DB_PATH.exists():
        return {"db_ready": False, "db_path": str(DEFAULT_DB_PATH)}

    conn = duckdb.connect(str(DEFAULT_DB_PATH), read_only=True)
    try:
        prod_rows = conn.execute("SELECT COUNT(*) FROM daily_production").fetchone()[0]
        ddr_rows = conn.execute("SELECT COUNT(*) FROM drilling_activities").fetchone()[0]
        npt_rows = conn.execute("SELECT COUNT(*) FROM npt_events").fetchone()[0]
        prod_wells = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT wellbore FROM daily_production ORDER BY wellbore"
            ).fetchall()
        ]
    finally:
        conn.close()

    # Probe whether local llama-server / Ollama endpoint is currently online
    live_llm_online = False
    try:
        import urllib.request

        health_url = DEFAULT_LOCAL_LLM_URL.replace("/v1", "/health")
        with urllib.request.urlopen(health_url, timeout=0.4) as r:
            live_llm_online = r.status == 200
    except Exception:
        try:
            import urllib.request

            models_url = f"{DEFAULT_LOCAL_LLM_URL.rstrip('/')}/models"
            with urllib.request.urlopen(models_url, timeout=0.4) as r:
                live_llm_online = r.status == 200
        except Exception:
            live_llm_online = False

    return {
        "db_ready": True,
        "db_path": str(DEFAULT_DB_PATH.name),
        "gguf_present": DEFAULT_GGUF_PATH.exists(),
        "live_llm_online": live_llm_online,
        "tables": {
            "daily_production": prod_rows,
            "drilling_activities": ddr_rows,
            "npt_events": npt_rows,
        },
        "production_wellbores": prod_wells,
        "defaults": {
            "base_url": DEFAULT_LOCAL_LLM_URL,
            "base_model": DEFAULT_BASE_MODEL,
            "grpo_model": DEFAULT_GRPO_MODEL,
        },
        "schema_ddl": VOLVE_SCHEMA_DDL,
    }


@app.get("/api/presets")
def list_presets() -> dict[str, Any]:
    return {
        "presets": [
            {
                "id": p["id"],
                "title": p["title"],
                "task_type": p["task_type"],
                "is_trap": p["is_trap"],
                "input": p["input"],
            }
            for p in PRESETS
        ]
    }


@app.get("/api/ddr-samples")
def list_real_ddr_samples(limit: int = 12) -> dict[str, Any]:
    """Fetch real stripped Volve Daily Drilling Reports directly from `volve.duckdb`."""
    if not DEFAULT_DB_PATH.exists():
        raise HTTPException(status_code=503, detail="volve.duckdb not built yet.")
    conn = duckdb.connect(str(DEFAULT_DB_PATH), read_only=True)
    try:
        rows = conn.execute(
            """
            SELECT
                d.wellbore,
                CAST(d.report_date AS VARCHAR) AS event_date,
                n.category,
                n.npt_hours,
                LIST(
                    '- [' || COALESCE(STRFTIME(d.dtim_start, '%H:%M'), '00:00') || ' - ' ||
                    COALESCE(STRFTIME(d.dtim_end, '%H:%M'), '00:00') || '] (' ||
                    CAST(ROUND(d.duration_hrs, 2) AS VARCHAR) || 'h, MD=' ||
                    COALESCE(CAST(ROUND(d.md, 1) AS VARCHAR) || 'm', 'N/A') || '): ' ||
                    d.comments
                    ORDER BY d.dtim_start, d.activity_id
                ) AS lines
            FROM drilling_activities d
            INNER JOIN npt_events n
                ON d.wellbore = n.wellbore AND d.report_date = n.event_date
            WHERE d.comments IS NOT NULL AND LENGTH(TRIM(d.comments)) > 10
            GROUP BY d.wellbore, d.report_date, n.category, n.npt_hours
            ORDER BY n.npt_hours DESC
            LIMIT ?
            """,
            [max(1, min(limit, 30))],
        ).fetchall()
    finally:
        conn.close()

    samples = []
    for wb, ev_date, cat, hrs, lines in rows:
        body = "\n".join(
            [f"Wellbore: {wb}", f"Report Date: {ev_date}", "Hourly Drilling Activity Log:", *lines]
        )
        samples.append(
            {
                "label": f"{wb} ({ev_date}) — {cat} ({hrs:.1f}h)",
                "wellbore": wb,
                "event_date": ev_date,
                "category": cat,
                "ddr_text": body,
            }
        )
    return {"samples": samples}


@app.post("/api/sql")
def execute_direct_sql(req: DirectSQLRequest) -> dict[str, Any]:
    """Run an ad-hoc read-only SQL query directly inside the 2.0s DuckDB sandbox."""
    t0 = time.perf_counter()
    res = execute_sandboxed_sql(req.sql, db_path=DEFAULT_DB_PATH)
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if not res.ok:
        return {"ok": False, "error": res.error, "latency_ms": latency_ms}

    safe_rows = [[_json_safe_cell(c) for c in r] for r in res.rows[:250]]
    return {
        "ok": True,
        "latency_ms": latency_ms,
        "columns": res.columns,
        "rows": safe_rows,
        "chart": _detect_chart_spec(res.columns, safe_rows),
    }


@app.post("/api/run-stream")
def run_detective_stream(req: RunInferenceRequest) -> StreamingResponse:
    """Stream live local GGUF tokens via SSE so CPU generation shows word-by-word progress."""
    sys_prompt = NPT_SYSTEM_PROMPT if req.task_type == "npt_json" else SQL_SYSTEM_PROMPT
    user_content = (
        req.user_input
        if req.task_type == "npt_json"
        else f"{VOLVE_SCHEMA_DDL}\n\nQuestion: {req.user_input}"
    )

    def _event_gen():
        client = OpenAI(
            base_url=req.base_url,
            api_key=req.api_key or "ollama",
            timeout=300.0,
            max_retries=0,
        )
        t0 = time.perf_counter()
        chunks: list[str] = []
        reasoning_chunks: list[str] = []
        tok_count = 0

        try:
            stream = client.chat.completions.create(
                model=req.grpo_model,
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_content},
                ],
                temperature=0.0,
                max_tokens=req.max_tokens,
                stream=True,
            )
            for event in stream:
                if not event.choices:
                    continue
                delta = event.choices[0].delta
                piece = getattr(delta, "content", None) or ""
                r_piece = getattr(delta, "reasoning_content", None) or (
                    (delta.model_extra or {}).get("reasoning_content")
                    if hasattr(delta, "model_extra")
                    else None
                )
                if r_piece:
                    reasoning_chunks.append(str(r_piece))
                    tok_count += 1
                    payload = json.dumps(
                        {
                            "type": "delta",
                            "text": str(r_piece),
                            "tokens": tok_count,
                            "elapsed": round(time.perf_counter() - t0, 1),
                        }
                    )
                    yield f"data: {payload}\n\n"
                if piece:
                    chunks.append(piece)
                    tok_count += 1
                    payload = json.dumps(
                        {
                            "type": "delta",
                            "text": piece,
                            "tokens": tok_count,
                            "elapsed": round(time.perf_counter() - t0, 1),
                        }
                    )
                    yield f"data: {payload}\n\n"

            elapsed = max(1e-6, time.perf_counter() - t0)
            full_text = "".join(chunks)
            if reasoning_chunks and "<think>" not in full_text:
                full_text = f"<think>\n{''.join(reasoning_chunks).strip()}\n</think>\n{full_text.lstrip()}"

            panel = _evaluate_model_response(
                label=f"{req.grpo_model} (GRPO)",
                completion_text=full_text,
                task_type=req.task_type,
                is_trap=req.is_trap,
                gen_seconds=elapsed,
                gen_tokens=max(1, tok_count),
                user_input=req.user_input,
            )
            done_payload = json.dumps({"type": "final", "mode": "live", "grpo": panel})
            yield f"data: {done_payload}\n\n"
        except Exception as exc:
            err_payload = json.dumps({"type": "error", "detail": str(exc)})
            yield f"data: {err_payload}\n\n"

    return StreamingResponse(_event_gen(), media_type="text/event-stream")


@app.post("/api/run")
def run_detective(req: RunInferenceRequest) -> dict[str, Any]:
    """Execute Single or Base-vs-GRPO Side-by-Side analysis with live DuckDB/Pydantic verification."""
    preset = PRESET_BY_ID.get(req.preset_id or "")
    # Auto-match preset if user_input matches a preset input text
    if preset is None:
        normalized_in = req.user_input.strip()
        for p in PRESETS:
            if p["input"].strip() == normalized_in:
                preset = p
                break

    is_trap = req.is_trap or bool(preset and preset["is_trap"])

    if req.inference_mode == "showcase":
        if preset is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Custom non-preset prompt requires `Live Local GGUF (Ollama / llama.cpp)` mode. "
                    "Switch Inference Mode to Live Local GGUF or pick one of the 5 offline showcase presets."
                ),
            )
        grpo_panel = _evaluate_model_response(
            label="Qwen3-4B + Stage 2 GRPO (RLVR)",
            completion_text=preset["showcase_grpo"],
            task_type=req.task_type,
            is_trap=is_trap,
            gen_seconds=2.8,
            gen_tokens=max(1, round(len(preset["showcase_grpo"]) / 4.0)),
            user_input=req.user_input,
        )
        base_panel = None
        if req.compare_base:
            base_panel = _evaluate_model_response(
                label="Qwen3-4B (Zero-Shot Base)",
                completion_text=preset["showcase_base"],
                task_type=req.task_type,
                is_trap=is_trap,
                gen_seconds=2.4,
                gen_tokens=max(1, round(len(preset["showcase_base"]) / 4.0)),
                user_input=req.user_input,
            )
        return {
            "mode": "showcase",
            "compare_base": req.compare_base,
            "task_type": req.task_type,
            "is_trap": is_trap,
            "grpo": grpo_panel,
            "base": base_panel,
        }

    # Live Local GGUF / OpenAI-compatible inference (Ollama / llama-server / vLLM)
    try:
        if req.compare_base:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                fut_base = pool.submit(
                    _call_live_llm,
                    req.task_type,
                    req.user_input,
                    req.base_model,
                    req.base_url,
                    req.api_key,
                    req.max_tokens,
                )
                fut_grpo = pool.submit(
                    _call_live_llm,
                    req.task_type,
                    req.user_input,
                    req.grpo_model,
                    req.base_url,
                    req.api_key,
                    req.max_tokens,
                )
                b_text, b_sec, b_tok = fut_base.result()
                g_text, g_sec, g_tok = fut_grpo.result()

            base_panel = _evaluate_model_response(
                label=f"{req.base_model} (Base)",
                completion_text=b_text,
                task_type=req.task_type,
                is_trap=is_trap,
                gen_seconds=b_sec,
                gen_tokens=b_tok,
                user_input=req.user_input,
            )
            grpo_panel = _evaluate_model_response(
                label=f"{req.grpo_model} (GRPO)",
                completion_text=g_text,
                task_type=req.task_type,
                is_trap=is_trap,
                gen_seconds=g_sec,
                gen_tokens=g_tok,
                user_input=req.user_input,
            )
        else:
            g_text, g_sec, g_tok = _call_live_llm(
                req.task_type,
                req.user_input,
                req.grpo_model,
                req.base_url,
                req.api_key,
                req.max_tokens,
            )
            base_panel = None
            grpo_panel = _evaluate_model_response(
                label=f"{req.grpo_model} (GRPO)",
                completion_text=g_text,
                task_type=req.task_type,
                is_trap=is_trap,
                gen_seconds=g_sec,
                gen_tokens=g_tok,
                user_input=req.user_input,
            )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Could not reach local GGUF server at {req.base_url}: {exc}",
        ) from exc

    return {
        "mode": "live",
        "compare_base": req.compare_base,
        "task_type": req.task_type,
        "is_trap": is_trap,
        "grpo": grpo_panel,
        "base": base_panel,
    }
