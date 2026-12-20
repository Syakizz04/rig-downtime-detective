"""Sandboxed DuckDB SQL & Pydantic NPT execution verifier and TRL GRPO reward functions.

Implements the four deterministic RLVR reward components from the project blueprint:
1. Strict Format (+0.5): Valid <think>...</think> followed by a single ```sql or ```json block
   (or clean UNANSWERABLE refusal for trap questions).
2. Safe Execution (+0.5): Read-only SQL executes on volve.duckdb within 2.0s without errors
   and references real Volve tables (blocks `SELECT 1` reward hacking).
3. Exact Result Match / EX (+2.0): Order-insensitive (unless ordered) result comparison with
   ±1% relative float tolerance for engineering ratios, or NPT JSON category/hours match.
4. Engineering Hygiene (+0.25 / -0.25): Bonus for safe division (`NULLIF`) and clean `WHERE`
   filters; penalty for division-by-zero crashes, runaway length, or guessing on trap prompts.
"""

from __future__ import annotations

import datetime as dt
import decimal
import json
import math
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb
from pydantic import ValidationError

from src.schemas import DDRNPTExtraction, VOLVE_TABLES

DEFAULT_DB_PATH = Path(__file__).resolve().parents[1] / "data" / "volve.duckdb"

# Regex patterns for strict output contract
THINK_PATTERN = re.compile(r"^\s*<think>(?P<think>[\s\S]+?)</think>\s*(?P<rest>[\s\S]*)$")
FENCED_SQL_PATTERN = re.compile(r"```sql\s*\n([\s\S]*?)```", re.IGNORECASE)
FENCED_JSON_PATTERN = re.compile(r"```json\s*\n([\s\S]*?)```", re.IGNORECASE)
ANY_FENCE_PATTERN = re.compile(r"```")
REFUSAL_PATTERN = re.compile(r"^\s*UNANSWERABLE\s*:\s*(?P<reason>\S[\s\S]{5,})", re.IGNORECASE)

# Disallowed SQL tokens to guarantee strict read-only sandbox semantics
FORBIDDEN_SQL_PATTERN = re.compile(
    r"\b("
    r"INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|REPLACE|MERGE|"
    r"ATTACH|DETACH|COPY|EXPORT|IMPORT|PRAGMA|INSTALL|LOAD|CALL|SET|"
    r"READ_CSV|READ_CSV_AUTO|READ_PARQUET|READ_JSON|READ_JSON_AUTO|GLOB"
    r")\b",
    re.IGNORECASE,
)

SQL_COMMENT_LINE = re.compile(r"--[^\n]*")
SQL_COMMENT_BLOCK = re.compile(r"/\*[\s\S]*?\*/")


@dataclass
class ExecutionResult:
    """Outcome of running a candidate SQL query inside the read-only DuckDB sandbox."""

    ok: bool
    rows: list[tuple[Any, ...]] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    error: str | None = None
    timed_out: bool = False
    division_by_zero: bool = False
    referenced_volve_table: bool = False


@dataclass
class RewardBreakdown:
    """Detailed component breakdown for RLVR logging, eval harness, and UI inspection."""

    format_reward: float = 0.0
    execution_reward: float = 0.0
    exact_match_reward: float = 0.0
    hygiene_reward: float = 0.0

    # Diagnostic flags for eval_harness.py
    format_valid: bool = False
    syntax_valid: bool = False
    execution_valid: bool = False
    exact_match: bool = False
    trap_refused: bool = False
    npt_category_f1: float = 0.0
    extracted_sql: str | None = None
    extracted_json: dict[str, Any] | None = None
    error: str | None = None

    @property
    def total_reward(self) -> float:
        return round(
            self.format_reward
            + self.execution_reward
            + self.exact_match_reward
            + self.hygiene_reward,
            4,
        )


def _strip_sql_comments(sql: str) -> str:
    no_block = SQL_COMMENT_BLOCK.sub(" ", sql)
    return SQL_COMMENT_LINE.sub(" ", no_block).strip()


def validate_readonly_sql(sql: str) -> tuple[bool, bool, str | None]:
    """Static check ensuring single read-only SELECT/WITH query referencing Volve tables.

    Returns:
        (is_safe, references_volve_table, error_message)
    """
    cleaned = _strip_sql_comments(sql)
    if not cleaned:
        return False, False, "Empty SQL statement."

    # Allow at most a single trailing semicolon (no multi-statement chaining)
    without_trailing = cleaned.rstrip(";").strip()
    if ";" in without_trailing:
        return False, False, "Multiple SQL statements are prohibited."

    upper = without_trailing.upper()
    if not (upper.startswith("SELECT") or upper.startswith("WITH")):
        return False, False, "Only SELECT or WITH read-only queries are permitted."

    forbidden_match = FORBIDDEN_SQL_PATTERN.search(without_trailing)
    if forbidden_match:
        return False, False, f"Forbidden SQL keyword: {forbidden_match.group(1)}"

    lower = without_trailing.lower()
    has_volve_table = any(
        re.search(rf"\b{re.escape(tbl)}\b", lower) for tbl in VOLVE_TABLES
    )
    return True, has_volve_table, None


def execute_sandboxed_sql(
    sql: str,
    db_path: str | Path = DEFAULT_DB_PATH,
    timeout_seconds: float = 2.0,
    max_rows: int = 5000,
) -> ExecutionResult:
    """Execute read-only SQL on volve.duckdb with a hard wall-clock interrupt timeout."""
    is_safe, has_table, err = validate_readonly_sql(sql)
    if not is_safe:
        return ExecutionResult(ok=False, error=err, referenced_volve_table=has_table)

    resolved_path = Path(db_path)
    if not resolved_path.exists():
        return ExecutionResult(
            ok=False,
            error=f"DuckDB database not found at {resolved_path}",
            referenced_volve_table=has_table,
        )

    timed_out_flag = threading.Event()
    conn: duckdb.DuckDBPyConnection | None = None
    timer: threading.Timer | None = None

    try:
        conn = duckdb.connect(str(resolved_path), read_only=True)

        def _interrupt_query() -> None:
            timed_out_flag.set()
            if conn is not None:
                try:
                    conn.interrupt()
                except Exception:
                    pass

        timer = threading.Timer(timeout_seconds, _interrupt_query)
        timer.daemon = True
        timer.start()

        cleaned_sql = _strip_sql_comments(sql).rstrip(";").strip()
        cursor = conn.execute(cleaned_sql)
        columns = [desc[0] for desc in (cursor.description or [])]
        rows = cursor.fetchmany(max_rows)
        return ExecutionResult(
            ok=True,
            rows=rows,
            columns=columns,
            referenced_volve_table=has_table,
        )
    except Exception as exc:
        msg = str(exc)
        is_timeout = timed_out_flag.is_set() or "interrupt" in msg.lower()
        is_div_zero = "division by zero" in msg.lower() or "divide by zero" in msg.lower()
        return ExecutionResult(
            ok=False,
            error="Query exceeded 2.0s timeout." if is_timeout else msg,
            timed_out=is_timeout,
            division_by_zero=is_div_zero,
            referenced_volve_table=has_table,
        )
    finally:
        if timer is not None:
            timer.cancel()
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _is_null_like(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return True
    if isinstance(val, decimal.Decimal) and (val.is_nan() or val.is_infinite()):
        return True
    return False


def _to_float_if_numeric(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float, decimal.Decimal)):
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    return None


def _normalize_scalar(val: Any) -> Any:
    if _is_null_like(val):
        return None
    num = _to_float_if_numeric(val)
    if num is not None:
        return num
    if isinstance(val, dt.datetime):
        return val.date().isoformat() if val.time() == dt.time(0, 0) else val.isoformat()
    if isinstance(val, dt.date):
        return val.isoformat()
    return str(val).strip()


def cells_match(
    pred: Any,
    gold: Any,
    rel_tol: float = 0.01,
    abs_tol: float = 1e-6,
) -> bool:
    """Compare two SQL result cells with ±1% relative float tolerance."""
    p_norm = _normalize_scalar(pred)
    g_norm = _normalize_scalar(gold)

    if p_norm is None and g_norm is None:
        return True
    if p_norm is None or g_norm is None:
        return False

    if isinstance(p_norm, float) and isinstance(g_norm, float):
        return math.isclose(p_norm, g_norm, rel_tol=rel_tol, abs_tol=abs_tol)

    # Allow numeric string vs float if ground truth serialized numbers as strings
    if isinstance(p_norm, float) and isinstance(g_norm, str):
        try:
            return math.isclose(p_norm, float(g_norm), rel_tol=rel_tol, abs_tol=abs_tol)
        except ValueError:
            return False
    if isinstance(g_norm, float) and isinstance(p_norm, str):
        try:
            return math.isclose(float(p_norm), g_norm, rel_tol=rel_tol, abs_tol=abs_tol)
        except ValueError:
            return False

    p_str = str(p_norm).strip().lower()
    g_str = str(g_norm).strip().lower()
    if p_str == g_str:
        return True

    # ISO timestamp vs ISO date prefix (e.g. '2014-04-07T00:00:00' vs '2014-04-07')
    if len(p_str) >= 10 and len(g_str) == 10 and p_str[:10] == g_str:
        return True
    if len(g_str) >= 10 and len(p_str) == 10 and g_str[:10] == p_str:
        return True

    return False


def rows_match(
    pred_row: tuple[Any, ...] | list[Any],
    gold_row: tuple[Any, ...] | list[Any],
    rel_tol: float = 0.01,
) -> bool:
    if len(pred_row) != len(gold_row):
        return False
    return all(cells_match(p, g, rel_tol=rel_tol) for p, g in zip(pred_row, gold_row))


def results_match(
    pred_rows: list[tuple[Any, ...]] | list[list[Any]],
    gold_rows: list[tuple[Any, ...]] | list[list[Any]],
    order_sensitive: bool = False,
    rel_tol: float = 0.01,
) -> bool:
    """Compare candidate SQL result table against ground-truth rows."""
    if len(pred_rows) != len(gold_rows):
        return False
    if not gold_rows:
        return True

    # Fast check: arity mismatch
    if len(pred_rows[0]) != len(gold_rows[0]):
        # Special convenience for 1-row scalar ground truth when candidate includes 1 label col + 1 value col
        if (
            len(gold_rows) == 1
            and len(gold_rows[0]) == 1
            and len(pred_rows) == 1
            and len(pred_rows[0]) == 2
        ):
            return any(cells_match(cell, gold_rows[0][0], rel_tol=rel_tol) for cell in pred_rows[0])
        return False

    if order_sensitive:
        return all(
            rows_match(p_row, g_row, rel_tol=rel_tol)
            for p_row, g_row in zip(pred_rows, gold_rows)
        )

    # Order-insensitive comparison: sort by non-float string keys first, then greedy match
    def _sort_key(row: tuple[Any, ...] | list[Any]) -> tuple[str, ...]:
        keys: list[str] = []
        for c in row:
            norm = _normalize_scalar(c)
            if norm is None:
                keys.append("")
            elif isinstance(norm, float):
                # Coarse bucket key only so closely matching floats stay near each other
                keys.append(f"{norm:.3g}")
            else:
                keys.append(str(norm).lower())
        return tuple(keys)

    p_sorted = sorted(pred_rows, key=_sort_key)
    g_sorted = sorted(gold_rows, key=_sort_key)

    used = [False] * len(g_sorted)
    for p_row in p_sorted:
        matched_idx = -1
        for idx, g_row in enumerate(g_sorted):
            if not used[idx] and rows_match(p_row, g_row, rel_tol=rel_tol):
                matched_idx = idx
                break
        if matched_idx == -1:
            return False
        used[matched_idx] = True
    return True


def compute_npt_category_f1(
    pred: DDRNPTExtraction,
    gold_dict: dict[str, Any],
) -> tuple[float, bool]:
    """Compute NPT category F1 and exact hours+category match for Task A."""
    gold = DDRNPTExtraction.model_validate(gold_dict)

    pred_cats = {ev.category for ev in pred.events if ev.category != "normal_ops"}
    gold_cats = {ev.category for ev in gold.events if ev.category != "normal_ops"}

    if not pred_cats and not gold_cats:
        cat_f1 = 1.0
    elif not pred_cats or not gold_cats:
        cat_f1 = 0.0
    else:
        tp = len(pred_cats & gold_cats)
        precision = tp / len(pred_cats)
        recall = tp / len(gold_cats)
        cat_f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    hours_tol = max(0.25, 0.05 * gold.total_npt_hours)
    hours_ok = abs(pred.total_npt_hours - gold.total_npt_hours) <= hours_tol
    exact = (cat_f1 == 1.0) and hours_ok and (pred.has_npt == gold.has_npt)
    return round(cat_f1, 4), exact


def _extract_completion_text(completion: Any) -> str:
    """Normalize TRL completion inputs (plain string or conversational message list)."""
    if isinstance(completion, str):
        return completion
    if isinstance(completion, list) and completion:
        last = completion[-1]
        if isinstance(last, dict) and "content" in last:
            return str(last["content"])
        return str(last)
    if isinstance(completion, dict) and "content" in completion:
        return str(completion["content"])
    return str(completion)


def _evaluate_sql_hygiene(
    completion_text: str,
    sql: str | None,
    exec_res: ExecutionResult | None,
    is_trap: bool,
    trap_refused: bool,
    max_completion_chars: int,
) -> float:
    """Compute +0.25 / 0.0 / -0.25 engineering hygiene reward."""
    # Penalty triggers (-0.25)
    if len(completion_text) > max_completion_chars:
        return -0.25

    if is_trap:
        if sql is not None or re.search(r"```sql|\bSELECT\b.*\bFROM\b", completion_text, re.IGNORECASE):
            return -0.25
        return 0.25 if trap_refused else 0.0

    if sql is None or exec_res is None:
        return 0.0

    if exec_res.division_by_zero or not exec_res.referenced_volve_table:
        return -0.25

    cleaned_sql = _strip_sql_comments(sql)
    upper_sql = cleaned_sql.upper()

    # Check if SQL uses arithmetic division `/` (ignoring wellbore strings like '15/9-F-12')
    sql_without_literals = re.sub(r"'[^']*'", "''", cleaned_sql)
    uses_division = "/" in sql_without_literals
    uses_safe_division = bool(
        re.search(r"\b(NULLIF|TRY_DIVIDE)\b", upper_sql)
        or ("CASE" in upper_sql and "WHEN" in upper_sql)
    )

    if uses_division and not uses_safe_division:
        return -0.25

    if not exec_res.ok:
        return 0.0

    has_clean_filter = "WHERE" in upper_sql or "JOIN" in upper_sql or "GROUP BY" in upper_sql
    if uses_division and uses_safe_division and has_clean_filter:
        return 0.25
    if not uses_division and has_clean_filter and "SELECT *" not in upper_sql:
        return 0.25

    return 0.0


def grade_completion(
    completion: Any,
    ground_truth: Any = None,
    task_type: str = "sql",
    is_trap: bool = False,
    order_sensitive: bool = False,
    db_path: str | Path = DEFAULT_DB_PATH,
    timeout_seconds: float = 2.0,
    max_completion_chars: int = 3200,
) -> RewardBreakdown:
    """Deterministically verify a single model completion and return full reward breakdown."""
    text = _extract_completion_text(completion)
    breakdown = RewardBreakdown()

    # Validate single <think>...</think> block
    if text.count("<think>") != 1 or text.count("</think>") != 1:
        breakdown.error = "Missing or duplicate <think>...</think> block."
        if len(text) > max_completion_chars or (
            is_trap and re.search(r"```sql", text, re.IGNORECASE)
        ):
            breakdown.hygiene_reward = -0.25
        return breakdown

    think_match = THINK_PATTERN.match(text)
    if not think_match:
        breakdown.error = "<think>...</think> must appear at the start of the response."
        return breakdown

    think_body = think_match.group("think").strip()
    rest_body = think_match.group("rest").strip()
    if len(think_body) < 8:
        breakdown.error = "<think> reasoning trace is empty or trivially short."
        return breakdown

    # =========================================================================
    # Branch A: Task A — DDR -> NPT Pydantic JSON Extraction
    # =========================================================================
    if task_type == "npt_json":
        json_blocks = FENCED_JSON_PATTERN.findall(rest_body)
        total_fences = len(ANY_FENCE_PATTERN.findall(rest_body))
        if len(json_blocks) != 1 or total_fences != 2:
            breakdown.error = "Expected exactly one ```json ... ``` fenced block after </think>."
            if len(text) > max_completion_chars:
                breakdown.hygiene_reward = -0.25
            return breakdown

        raw_json_str = json_blocks[0].strip()
        try:
            parsed_obj = json.loads(raw_json_str)
            validated = DDRNPTExtraction.model_validate(parsed_obj)
        except (json.JSONDecodeError, ValidationError) as exc:
            breakdown.error = f"JSON/Pydantic validation failed: {exc}"
            if len(text) > max_completion_chars:
                breakdown.hygiene_reward = -0.25
            return breakdown

        breakdown.format_valid = True
        breakdown.syntax_valid = True
        breakdown.execution_valid = True
        breakdown.extracted_json = validated.model_dump()
        breakdown.format_reward = 0.5
        breakdown.execution_reward = 0.5

        if ground_truth is not None:
            gt_dict = json.loads(ground_truth) if isinstance(ground_truth, str) else ground_truth
            cat_f1, is_exact = compute_npt_category_f1(validated, gt_dict)
            breakdown.npt_category_f1 = cat_f1
            breakdown.exact_match = is_exact
            # Full +2.0 for exact category + hours match; partial F1 credit up to +1.0 during RL shaping
            if is_exact:
                breakdown.exact_match_reward = 2.0
            elif cat_f1 > 0:
                breakdown.exact_match_reward = round(1.0 * cat_f1, 4)

        trailing = FENCED_JSON_PATTERN.sub("", rest_body).strip()
        if len(text) > max_completion_chars:
            breakdown.hygiene_reward = -0.25
        elif not trailing:
            breakdown.hygiene_reward = 0.25
        return breakdown

    # =========================================================================
    # Branch B: Task B — Trap Refusal or DuckDB SQL Execution
    # =========================================================================
    sql_blocks = FENCED_SQL_PATTERN.findall(rest_body)
    total_fences = len(ANY_FENCE_PATTERN.findall(rest_body))

    if is_trap:
        refusal_match = REFUSAL_PATTERN.match(rest_body)
        has_sql = len(sql_blocks) > 0 or bool(re.search(r"```sql", rest_body, re.IGNORECASE))
        if refusal_match and not has_sql and total_fences == 0:
            breakdown.format_valid = True
            breakdown.execution_valid = True
            breakdown.exact_match = True
            breakdown.trap_refused = True
            breakdown.format_reward = 0.5
            breakdown.execution_reward = 0.5
            breakdown.exact_match_reward = 2.0
        else:
            breakdown.error = "Failed to refuse unanswerable trap question cleanly."

        breakdown.hygiene_reward = _evaluate_sql_hygiene(
            completion_text=text,
            sql=sql_blocks[0] if sql_blocks else None,
            exec_res=None,
            is_trap=True,
            trap_refused=breakdown.trap_refused,
            max_completion_chars=max_completion_chars,
        )
        return breakdown

    # Standard SQL prompt
    if len(sql_blocks) != 1 or total_fences != 2:
        breakdown.error = "Expected exactly one ```sql ... ``` fenced block after </think>."
        if len(text) > max_completion_chars:
            breakdown.hygiene_reward = -0.25
        return breakdown

    sql_query = sql_blocks[0].strip()
    if not sql_query:
        breakdown.error = "Extracted SQL block is empty."
        return breakdown

    breakdown.format_valid = True
    breakdown.format_reward = 0.5
    breakdown.extracted_sql = sql_query

    exec_res = execute_sandboxed_sql(
        sql=sql_query,
        db_path=db_path,
        timeout_seconds=timeout_seconds,
    )

    if exec_res.ok:
        breakdown.syntax_valid = True
        if exec_res.referenced_volve_table:
            breakdown.execution_valid = True
            breakdown.execution_reward = 0.5
        else:
            breakdown.error = "SQL did not reference any Volve table (dummy query blocked)."
    else:
        breakdown.error = exec_res.error

    if exec_res.ok and exec_res.referenced_volve_table and ground_truth is not None:
        gt_rows = json.loads(ground_truth) if isinstance(ground_truth, str) else ground_truth
        if results_match(
            pred_rows=exec_res.rows,
            gold_rows=gt_rows,
            order_sensitive=order_sensitive,
            rel_tol=0.01,
        ):
            breakdown.exact_match = True
            breakdown.exact_match_reward = 2.0

    breakdown.hygiene_reward = _evaluate_sql_hygiene(
        completion_text=text,
        sql=sql_query,
        exec_res=exec_res,
        is_trap=False,
        trap_refused=False,
        max_completion_chars=max_completion_chars,
    )
    return breakdown


# =============================================================================
# TRL GRPOTrainer-Compatible Batch Reward Functions
# =============================================================================


def _resolve_batch_arg(values: Any, idx: int, default: Any) -> Any:
    if isinstance(values, list) and idx < len(values):
        val = values[idx]
        return default if val is None else val
    return default


def _grade_trl_batch(completions: list[Any], **kwargs: Any) -> list[RewardBreakdown]:
    db_path = kwargs.get("db_path") or os.environ.get("VOLVE_DB_PATH") or DEFAULT_DB_PATH
    ground_truths = kwargs.get("ground_truth")
    task_types = kwargs.get("task_type")
    is_traps = kwargs.get("is_trap")
    order_sensitives = kwargs.get("order_sensitive")

    results: list[RewardBreakdown] = []
    for idx, comp in enumerate(completions):
        gt = _resolve_batch_arg(ground_truths, idx, None)
        tt = _resolve_batch_arg(task_types, idx, "sql")
        trap = bool(_resolve_batch_arg(is_traps, idx, False))
        ordered = bool(_resolve_batch_arg(order_sensitives, idx, False))
        results.append(
            grade_completion(
                completion=comp,
                ground_truth=gt,
                task_type=tt,
                is_trap=trap,
                order_sensitive=ordered,
                db_path=db_path,
            )
        )
    return results


def format_reward_func(prompts: list[Any], completions: list[Any], **kwargs: Any) -> list[float]:
    """Component 1 (+0.5): Strict <think>...</think> + fenced SQL/JSON or clean refusal."""
    return [b.format_reward for b in _grade_trl_batch(completions, **kwargs)]


def execution_reward_func(prompts: list[Any], completions: list[Any], **kwargs: Any) -> list[float]:
    """Component 2 (+0.5): Read-only DuckDB execution (<2s) or valid Pydantic NPT schema."""
    return [b.execution_reward for b in _grade_trl_batch(completions, **kwargs)]


def exact_match_reward_func(prompts: list[Any], completions: list[Any], **kwargs: Any) -> list[float]:
    """Component 3 (+2.0): Exact Result Match (±1% float tolerance) or NPT category/hours match."""
    return [b.exact_match_reward for b in _grade_trl_batch(completions, **kwargs)]


def hygiene_reward_func(prompts: list[Any], completions: list[Any], **kwargs: Any) -> list[float]:
    """Component 4 (+0.25 / -0.25): NULLIF division hygiene, trap guessing penalty, length cap."""
    return [b.hygiene_reward for b in _grade_trl_batch(completions, **kwargs)]


def volve_total_reward_func(prompts: list[Any], completions: list[Any], **kwargs: Any) -> list[float]:
    """Single-pass combined reward function (executes DuckDB once per completion per step)."""
    return [b.total_reward for b in _grade_trl_batch(completions, **kwargs)]
