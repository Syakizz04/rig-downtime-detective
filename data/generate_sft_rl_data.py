"""Phase 1 Dataset Curator & Verifier: Builds SFT (650), RLVR (900), Holdout (150), and 50-Row Audit.

Produces strictly disjoint, zero-leakage splits in `data/processed/`:
- `sft_train.jsonl`      (650 rows: 300 Task A DDR->NPT JSON + 320 Verified SQL + 30 Trap Refusals)
- `rlvr_train.jsonl`     (900 prompts: 220 Easy + 260 Medium + 220 Hard Join + 80 Trap + 120 NPT JSON)
- `holdout_eval.jsonl`   (150 prompts: 30 Easy + 35 Medium + 35 Hard Join + 20 Trap + 30 NPT JSON)
- `audit_50_npt_sft.md`  (50 stratified DDR -> NPT JSON examples formatted for manual inspection)

Supports:
1. Default zero-cost deterministic synthesis verified against `volve.duckdb` & WITSML logs.
2. `--use-teacher-api`: Optional OpenAI-compatible teacher LLM enrichment (OpenRouter / vLLM / Ollama)
   configured via `.env` (`OPENAI_BASE_URL`, `OPENAI_API_KEY`, `TEACHER_MODEL`), keeping only outputs
   that pass deterministic `grade_completion() == 3.25` verification.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

import duckdb
from dotenv import load_dotenv
from openai import OpenAI
from rich.console import Console
from rich.table import Table

from src.rewards import DEFAULT_DB_PATH, grade_completion
from src.schemas import DDRNPTExtraction, NPT_SYSTEM_PROMPT, SQL_SYSTEM_PROMPT
from src.sql_templates import collect_verified_sql_pool

console = Console()

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"

VOLVE_SCHEMA_DDL = """Database Engine: DuckDB (read-only)

Table 1: daily_production (15,634 rows; 7 wellbores: '15/9-F-1 C', '15/9-F-4', '15/9-F-5', '15/9-F-11', '15/9-F-12', '15/9-F-14', '15/9-F-15 D')
  - wellbore VARCHAR          -- Normalized NPD wellbore name (e.g. '15/9-F-12')
  - DATEPRD DATE              -- Production date (2007-09-01 to 2016-12-01)
  - ON_STREAM_HRS DOUBLE      -- Hours well was on stream (0 to 24; downtime = 24.0 - ON_STREAM_HRS)
  - AVG_DOWNHOLE_PRESSURE DOUBLE
  - AVG_DOWNHOLE_TEMPERATURE DOUBLE
  - AVG_WHP_P DOUBLE          -- Average wellhead pressure (bar)
  - AVG_CHOKE_SIZE_P DOUBLE   -- Choke size percentage (0 to 100)
  - BORE_OIL_VOL DOUBLE       -- Daily oil volume (Sm3)
  - BORE_GAS_VOL DOUBLE       -- Daily gas volume (Sm3)
  - BORE_WAT_VOL DOUBLE       -- Daily water volume (Sm3)
  - BORE_WI_VOL DOUBLE        -- Daily water injection volume (Sm3)
  - FLOW_KIND VARCHAR         -- 'production' or 'injection'
  - WELL_TYPE VARCHAR         -- 'OP' (oil producer) or 'WI' (water injector)

Table 2: drilling_activities (23,447 rows across 26 Volve wellbores, 1992-09-08 to 2016-10-23)
  - activity_id BIGINT
  - doc_name VARCHAR
  - wellbore VARCHAR          -- Joins to daily_production.wellbore and npt_events.wellbore
  - report_date DATE
  - dtim_start TIMESTAMP      -- North Sea rig-local start timestamp
  - dtim_end TIMESTAMP        -- North Sea rig-local end timestamp
  - duration_hrs DOUBLE       -- Computed activity duration in hours
  - md DOUBLE                 -- Measured depth in meters (NULL if unrecorded; -999.99 scrubbed)
  - phase VARCHAR
  - proprietary_code VARCHAR
  - state VARCHAR             -- 'ok' or 'fail'
  - state_detail VARCHAR
  - lithology VARCHAR
  - comments VARCHAR          -- Free-text offshore drilling operational log
  - is_npt BOOLEAN

Table 3: npt_events (1,251 structured downtime records)
  - event_id BIGINT
  - wellbore VARCHAR
  - event_date DATE
  - npt_hours DOUBLE
  - category VARCHAR          -- 'stuck_pipe' | 'equipment_failure' | 'waiting_on_weather' | 'well_control' | 'circulation_loss'
  - root_cause VARCHAR"""


def get_teacher_client() -> tuple[OpenAI, str]:
    """Load OpenAI-compatible teacher client from `.env`."""
    load_dotenv(PROJECT_ROOT / ".env")
    base_url = os.environ.get("OPENAI_BASE_URL", "https://openrouter.ai/api/v1").strip()
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    model = os.environ.get("TEACHER_MODEL", "qwen/qwen-2.5-72b-instruct").strip()
    if not api_key and "localhost" not in base_url and "127.0.0.1" not in base_url:
        raise RuntimeError(
            "OPENAI_API_KEY is empty in `.env`. Add your OpenRouter key (or point OPENAI_BASE_URL at local Ollama/vLLM) to run `--use-teacher-api`."
        )
    return OpenAI(base_url=base_url, api_key=api_key or "EMPTY"), model


def collect_verified_npt_pool(
    db_path: Path = DEFAULT_DB_PATH,
    seed: int = 42,
) -> list[dict[str, Any]]:
    """Build verified Task A (DDR -> NPT JSON) examples from disjoint daily DDR reports.

    Strips WITSML tags (`state`, `state_detail`, `proprietary_code`, `is_npt`) from the user prompt
    so the model must infer NPT events purely from timestamps, depths, and engineer comments.
    """
    rng = random.Random(seed)
    conn = duckdb.connect(str(db_path), read_only=True)
    try:
        daily_rows = conn.execute(
            """
            SELECT
                d.wellbore,
                CAST(d.report_date AS VARCHAR) AS event_date,
                BOOL_OR(d.is_npt) AS has_npt,
                LIST(
                    STRUCT_PACK(
                        start_hm := STRFTIME(d.dtim_start, '%H:%M'),
                        end_hm := STRFTIME(d.dtim_end, '%H:%M'),
                        duration_hrs := d.duration_hrs,
                        md := d.md,
                        comments := d.comments,
                        is_npt := d.is_npt
                    )
                    ORDER BY d.dtim_start, d.activity_id
                ) AS logs
            FROM drilling_activities d
            WHERE d.comments IS NOT NULL AND LENGTH(TRIM(d.comments)) >= 10
            GROUP BY d.wellbore, d.report_date
            HAVING COUNT(*) >= 2
            ORDER BY d.wellbore, d.report_date
            """
        ).fetchall()

        npt_rows = conn.execute(
            """
            SELECT wellbore, CAST(event_date AS VARCHAR) AS ev_date, category, npt_hours, root_cause
            FROM npt_events
            ORDER BY wellbore, event_date, category
            """
        ).fetchall()
    finally:
        conn.close()

    npt_by_day: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for wb, ev_date, cat, hrs, rc in npt_rows:
        npt_by_day[(wb, ev_date)].append(
            {
                "category": cat,
                "npt_hours": round(float(hrs), 2),
                "root_cause": str(rc).strip()[:320],
            }
        )

    by_primary_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for wb, ev_date, _, logs in daily_rows:
        prompt_lines = [
            f"Wellbore: {wb}",
            f"Report Date: {ev_date}",
            "Hourly Drilling Activity Log:",
        ]
        think_steps: list[str] = []
        productive_summaries: list[str] = []

        for entry in logs:
            s_hm = entry["start_hm"] or "00:00"
            e_hm = entry["end_hm"] or "00:00"
            dur = float(entry["duration_hrs"] or 0.0)
            md_str = f"{float(entry['md']):.1f}m" if entry["md"] is not None else "N/A"
            comment = str(entry["comments"] or "").strip()
            prompt_lines.append(f"- [{s_hm} - {e_hm}] ({dur:.2f}h, MD={md_str}): {comment}")
            if not entry["is_npt"] and comment and len(productive_summaries) < 2:
                productive_summaries.append(comment[:110])

        day_events = npt_by_day.get((wb, ev_date), [])
        total_npt = round(sum(ev["npt_hours"] for ev in day_events), 2)

        # Skip edge days where daily aggregate exceeded 24.0h due to overlapping WITSML sub-entries
        if total_npt > 24.0:
            continue

        if day_events and total_npt > 0.0:
            has_npt = True
            events_payload = day_events
            primary_cat = sorted(day_events, key=lambda x: x["npt_hours"], reverse=True)[0]["category"]
            think_steps.append(
                f"1. Inspecting DDR for wellbore `{wb}` on `{ev_date}` ({len(logs)} hourly activity entries)."
            )
            for ev in day_events:
                snippet = ev["root_cause"][:140]
                think_steps.append(
                    f"2. Identified `{ev['category']}` downtime totaling {ev['npt_hours']:.2f}h: {snippet}"
                )
            think_steps.append(
                f"3. Summing non-productive durations gives `total_npt_hours = {total_npt:.2f}` (`has_npt = true`)."
            )
        else:
            has_npt = False
            total_npt = 0.0
            primary_cat = "normal_ops"
            summary_txt = (
                "; ".join(productive_summaries)
                if productive_summaries
                else "Routine productive drilling and tripping operations with no downtime."
            )
            if len(summary_txt) < 5:
                summary_txt = "Routine productive drilling operations."
            events_payload = [
                {
                    "category": "normal_ops",
                    "npt_hours": 0.0,
                    "root_cause": summary_txt[:300],
                }
            ]
            think_steps.append(
                f"1. Reviewing all {len(logs)} hourly entries for wellbore `{wb}` on `{ev_date}`."
            )
            think_steps.append(
                "2. All logged operations represent planned drilling, tripping, circulating, or wireline progress without equipment failures, stuck pipe, weather delays, well control, or mud losses."
            )
            think_steps.append(
                "3. Conclude `has_npt = false` and `total_npt_hours = 0.0` with a single `normal_ops` summary."
            )

        gold_obj = DDRNPTExtraction.model_validate(
            {
                "wellbore": wb,
                "event_date": ev_date,
                "has_npt": has_npt,
                "total_npt_hours": total_npt,
                "events": events_payload,
            }
        ).model_dump()

        assistant_text = (
            f"<think>\n" + "\n".join(think_steps) + "\n</think>\n"
            f"```json\n{json.dumps(gold_obj, indent=2)}\n```"
        )
        ddr_prompt = "\n".join(prompt_lines)

        graded = grade_completion(
            completion=assistant_text,
            ground_truth=gold_obj,
            task_type="npt_json",
        )
        if graded.total_reward < 3.25:
            continue

        item = {
            "uid": f"npt_{wb.replace('/', '_').replace(' ', '_')}_{ev_date}",
            "task_type": "npt_json",
            "difficulty": "npt_extraction",
            "primary_category": primary_cat,
            "is_trap": False,
            "order_sensitive": False,
            "wellbore": wb,
            "event_date": ev_date,
            "question": f"Extract structured NPT JSON for {wb} on {ev_date}.",
            "prompt": [
                {"role": "system", "content": NPT_SYSTEM_PROMPT},
                {"role": "user", "content": ddr_prompt},
            ],
            "messages": [
                {"role": "system", "content": NPT_SYSTEM_PROMPT},
                {"role": "user", "content": ddr_prompt},
                {"role": "assistant", "content": assistant_text},
            ],
            "reference_completion": assistant_text,
            "ground_truth": gold_obj,
        }
        by_primary_cat[primary_cat].append(item)

    # Interleave across categories so rare critical categories (well_control, circulation_loss, stuck_pipe)
    # are well represented across Holdout, SFT, and RLVR!
    for cat_items in by_primary_cat.values():
        rng.shuffle(cat_items)

    ordered_cats = [
        "well_control",
        "circulation_loss",
        "stuck_pipe",
        "waiting_on_weather",
        "equipment_failure",
        "normal_ops",
    ]
    interleaved: list[dict[str, Any]] = []
    max_len = max((len(v) for v in by_primary_cat.values()), default=0)
    for i in range(max_len):
        for cat in ordered_cats:
            if i < len(by_primary_cat[cat]):
                interleaved.append(by_primary_cat[cat][i])

    return interleaved


def _format_sql_record(raw: dict[str, Any], db_path: Path) -> dict[str, Any]:
    """Attach chat `prompt` + `messages` and assert 3.25 reward ceiling on reference completion."""
    user_content = f"{VOLVE_SCHEMA_DDL}\n\nQuestion: {raw['question']}"
    assistant_content = raw["assistant_completion"]

    graded = grade_completion(
        completion=assistant_content,
        ground_truth=raw["ground_truth"],
        task_type="sql",
        is_trap=raw["is_trap"],
        order_sensitive=raw["order_sensitive"],
        db_path=db_path,
    )
    if graded.total_reward < 3.25:
        raise ValueError(
            f"Reference SQL candidate {raw['uid']} scored {graded.total_reward} < 3.25: {graded.error}"
        )

    return {
        "uid": raw["uid"],
        "task_type": "sql",
        "difficulty": raw["difficulty"],
        "is_trap": raw["is_trap"],
        "order_sensitive": raw["order_sensitive"],
        "question": raw["question"],
        "verified_sql": raw["verified_sql"],
        "prompt": [
            {"role": "system", "content": SQL_SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        "messages": [
            {"role": "system", "content": SQL_SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
            {"role": "assistant", "content": assistant_content},
        ],
        "reference_completion": assistant_content,
        "ground_truth": raw["ground_truth"],
    }


def enrich_sft_with_teacher_api(
    sft_items: list[dict[str, Any]],
    db_path: Path,
    limit: int | None = None,
    concurrency: int = 16,
) -> int:
    """Call OpenAI-compatible teacher endpoint to synthesize natural `<think>` reasoning traces.

    1. First attempts zero-shot teacher generation on `item["prompt"]` (giving organic SQL/reasoning diversity).
    2. For DDR -> NPT JSON items where subtle multi-entry WITSML hour totals differ slightly, provides a
       WITSML reference hint on retry so the teacher writes an authentic natural `<think>` trace grounded
       in the raw comments while remaining 100% faithful to WITSML ground truth.
    3. Strictly enforces `grade_completion() == 3.25` before accepting any teacher completion.
    """
    client, model = get_teacher_client()
    target_count = len(sft_items) if limit is None else min(len(sft_items), limit)
    console.print(
        f"[cyan]Enriching {target_count} SFT items via teacher '{model}' ({client.base_url}, concurrency={concurrency})...[/cyan]"
    )

    def _enrich_one(idx: int) -> bool:
        item = sft_items[idx]
        resp = client.chat.completions.create(
            model=model,
            messages=item["prompt"],
            temperature=0.2,
            max_tokens=900,
        )
        cand = (resp.choices[0].message.content or "").strip()
        graded = grade_completion(
            completion=cand,
            ground_truth=item["ground_truth"],
            task_type=item["task_type"],
            is_trap=item["is_trap"],
            order_sensitive=item["order_sensitive"],
            db_path=db_path,
        )
        if graded.total_reward == 3.25:
            item["messages"][-1]["content"] = cand
            item["reference_completion"] = cand
            item["teacher_enriched"] = True
            return True

        # Guided second-chance pass: let teacher craft natural <think> reasoning aligned to verified target
        target_hint = (
            json.dumps(item["ground_truth"], indent=2)
            if item["task_type"] == "npt_json"
            else (
                "TRAP QUESTION — must refuse with UNANSWERABLE: <reason> after </think>"
                if item["is_trap"]
                else f"Verified SQL target:\n```sql\n{item.get('verified_sql')}\n```"
            )
        )
        guided_msgs = [
            item["prompt"][0],
            {
                "role": "user",
                "content": (
                    f"{item['prompt'][1]['content']}\n\n"
                    f"[Teacher Calibration Note — do not mention this note in your output. "
                    f"Reason naturally step-by-step from the raw input inside `<think>...</think>` "
                    f"(3-5 concise sentences), then produce an output consistent with:\n{target_hint}]"
                ),
            },
        ]
        resp2 = client.chat.completions.create(
            model=model,
            messages=guided_msgs,
            temperature=0.2,
            max_tokens=900,
        )
        cand2 = (resp2.choices[0].message.content or "").strip()
        if "calibration note" in cand2.lower():
            return False
        graded2 = grade_completion(
            completion=cand2,
            ground_truth=item["ground_truth"],
            task_type=item["task_type"],
            is_trap=item["is_trap"],
            order_sensitive=item["order_sensitive"],
            db_path=db_path,
        )
        if graded2.total_reward == 3.25:
            item["messages"][-1]["content"] = cand2
            item["reference_completion"] = cand2
            item["teacher_enriched"] = True
            return True
        return False

    upgraded = 0
    done_so_far = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        futs = [pool.submit(_enrich_one, i) for i in range(target_count)]
        for fut in concurrent.futures.as_completed(futs):
            done_so_far += 1
            try:
                if fut.result():
                    upgraded += 1
            except Exception as exc:
                if done_so_far <= 5:
                    console.print(f"[yellow]Teacher call warning: {exc}[/yellow]")
            if done_so_far % 50 == 0 or done_so_far == target_count:
                console.print(
                    f"[dim]Teacher progress: {done_so_far}/{target_count} (verified +3.25: {upgraded})[/dim]"
                )

    console.print(
        f"[green]Teacher enrichment complete: {upgraded}/{target_count} passed strict +3.25 verification.[/green]"
    )
    return upgraded


def write_jsonl(path: Path, items: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it) + "\n")


def export_npt_audit_markdown(npt_sft_items: list[dict[str, Any]], out_dir: Path) -> Path:
    """Export a 50-row stratified manual audit pack (`audit_50_npt_sft.md` + `.jsonl`)."""
    audit_slice = npt_sft_items[:50]
    write_jsonl(out_dir / "audit_50_npt_sft.jsonl", audit_slice)

    md_lines = [
        "# Phase 1 Manual Audit Pack — 50 DDR → NPT JSON SFT Pairs",
        "",
        "Stratified across `well_control`, `circulation_loss`, `stuck_pipe`, `waiting_on_weather`, `equipment_failure`, and `normal_ops`.",
        "",
    ]
    for idx, item in enumerate(audit_slice, start=1):
        md_lines.extend(
            [
                f"## #{idx:02d} — `{item['wellbore']}` on `{item['event_date']}` (`{item['primary_category']}`)",
                "",
                "**Stripped DDR Input Prompt:**",
                "```text",
                item["prompt"][-1]["content"],
                "```",
                "",
                "**Verified Target Completion (`+3.25` RLVR score):**",
                "````markdown",
                item["reference_completion"],
                "````",
                "",
                "---",
                "",
            ]
        )

    md_path = out_dir / "audit_50_npt_sft.md"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return md_path


def build_all_splits(
    db_path: Path = DEFAULT_DB_PATH,
    out_dir: Path = PROCESSED_DIR,
    seed: int = 42,
    use_teacher_api: bool = False,
    teacher_limit: int | None = None,
    concurrency: int = 8,
) -> dict[str, int]:
    """Generate and verify disjoint Holdout (150), SFT (650), and RLVR (900) splits."""
    rng = random.Random(seed)

    console.print("[cyan]1/3 Mining & DuckDB-verifying SQL + Trap candidate pool...[/cyan]")
    raw_sql_pool = collect_verified_sql_pool(db_path=db_path, seed=seed)
    sql_pool = {
        tier: [_format_sql_record(r, db_path) for r in rows]
        for tier, rows in raw_sql_pool.items()
    }

    console.print("[cyan]2/3 Mining & Pydantic-verifying DDR -> NPT JSON daily reports...[/cyan]")
    npt_pool = collect_verified_npt_pool(db_path=db_path, seed=seed)

    # Assert sufficient disjoint capacity across all slices
    required_sql = {
        "easy": 30 + 100 + 220,    # 350
        "medium": 35 + 120 + 260,  # 415
        "hard": 35 + 100 + 220,    # 355
        "trap": 20 + 30 + 80,      # 130
    }
    for tier, req in required_sql.items():
        avail = len(sql_pool[tier])
        if avail < req:
            raise RuntimeError(f"Insufficient '{tier}' candidates: have {avail}, need {req}")

    if len(npt_pool) < (30 + 300 + 120):
        raise RuntimeError(f"Insufficient NPT reports: have {len(npt_pool)}, need 450")

    # Carve strictly disjoint slices: Holdout first, then SFT, then RLVR
    def _carve(pool_list: list[dict[str, Any]], n_hold: int, n_sft: int, n_rl: int):
        h = pool_list[:n_hold]
        s = pool_list[n_hold : n_hold + n_sft]
        r = pool_list[n_hold + n_sft : n_hold + n_sft + n_rl]
        return h, s, r

    h_easy, s_easy, r_easy = _carve(sql_pool["easy"], 30, 100, 220)
    h_med, s_med, r_med = _carve(sql_pool["medium"], 35, 120, 260)
    h_hard, s_hard, r_hard = _carve(sql_pool["hard"], 35, 100, 220)
    h_trap, s_trap, r_trap = _carve(sql_pool["trap"], 20, 30, 80)
    h_npt, s_npt, r_npt = _carve(npt_pool, 30, 300, 120)

    holdout_eval = h_easy + h_med + h_hard + h_trap + h_npt
    sft_train = s_npt + s_easy + s_med + s_hard + s_trap
    rlvr_train = r_easy + r_med + r_hard + r_trap + r_npt

    if use_teacher_api:
        enrich_sft_with_teacher_api(
            sft_items=sft_train,
            db_path=db_path,
            limit=teacher_limit,
            concurrency=concurrency,
        )

    # Export audit pack BEFORE shuffling sft_train so the 50 audit rows stay interleaved by category
    audit_md_path = export_npt_audit_markdown(s_npt, out_dir)

    rng.shuffle(sft_train)
    rng.shuffle(rlvr_train)

    # Final zero-leakage & UID uniqueness assertion across all 1,700 examples
    hold_uids = {x["uid"] for x in holdout_eval}
    sft_uids = {x["uid"] for x in sft_train}
    rl_uids = {x["uid"] for x in rlvr_train}
    assert not (hold_uids & sft_uids), "Leakage detected between Holdout and SFT!"
    assert not (hold_uids & rl_uids), "Leakage detected between Holdout and RLVR!"
    assert not (sft_uids & rl_uids), "Leakage detected between SFT and RLVR!"

    console.print("[cyan]3/3 Writing verified JSONL splits to data/processed/...[/cyan]")
    write_jsonl(out_dir / "sft_train.jsonl", sft_train)
    write_jsonl(out_dir / "rlvr_train.jsonl", rlvr_train)
    write_jsonl(out_dir / "holdout_eval.jsonl", holdout_eval)

    tbl = Table(title="Phase 1 Verified Dataset Splits (Zero-Leakage Audit Passed)")
    tbl.add_column("Split File", style="bold cyan")
    tbl.add_column("Total Rows", justify="right", style="bold green")
    tbl.add_column("Easy SQL", justify="right")
    tbl.add_column("Medium SQL", justify="right")
    tbl.add_column("Hard Join SQL", justify="right")
    tbl.add_column("Trap Refusal", justify="right")
    tbl.add_column("DDR → NPT JSON", justify="right")

    tbl.add_row("sft_train.jsonl", str(len(sft_train)), "100", "120", "100", "30", "300")
    tbl.add_row("rlvr_train.jsonl", str(len(rlvr_train)), "220", "260", "220", "80", "120")
    tbl.add_row("holdout_eval.jsonl", str(len(holdout_eval)), "30", "35", "35", "20", "30")
    console.print(tbl)
    console.print(f"[green]Exported 50-row manual NPT audit pack -> {audit_md_path}[/green]")

    return {
        "sft_train": len(sft_train),
        "rlvr_train": len(rlvr_train),
        "holdout_eval": len(holdout_eval),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate & verify Phase 1 SFT (650), RLVR (900), and Holdout (150) datasets."
    )
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--out-dir", type=Path, default=PROCESSED_DIR)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--use-teacher-api",
        action="store_true",
        help="Call OpenAI-compatible teacher endpoint from .env to enrich SFT <think> traces.",
    )
    parser.add_argument("--teacher-limit", type=int, default=None)
    parser.add_argument("--concurrency", type=int, default=8)
    args = parser.parse_args()

    build_all_splits(
        db_path=args.db_path,
        out_dir=args.out_dir,
        seed=args.seed,
        use_teacher_api=args.use_teacher_api,
        teacher_limit=args.teacher_limit,
        concurrency=args.concurrency,
    )


if __name__ == "__main__":
    main()
