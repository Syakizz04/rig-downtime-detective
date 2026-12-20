"""Phase 1 ETL: Build normalized Volve DuckDB (`data/volve.duckdb`).

Loads:
1. Hugging Face DDR dataset: `bengsoon/volve_daily_drilling_report` (1,759 reports -> ~23.4k activities)
2. Kaggle Production Excel: `lamyalbert/volve-production-data` (`Volve production data.xlsx`, 15,634 daily rows)

Creates three normalized DuckDB tables:
- `daily_production`: Cleaned daily production/injection metrics with standardized `wellbore` names
- `drilling_activities`: Flattened hourly DDR rows with computed `duration_hrs` and NULL-cleaned `-999.99` depths
- `npt_events`: Structured Non-Productive Time records (`wellbore`, `event_date`, `npt_hours`, `category`, `root_cause`)
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import math
import re
import shutil
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import pyarrow.parquet as pq
from huggingface_hub import hf_hub_download, list_repo_files
from rich.console import Console
from rich.table import Table

console = Console()

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RAW_DIR = PROJECT_ROOT / "data" / "raw"
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "volve.duckdb"

HF_DDR_REPO = "bengsoon/volve_daily_drilling_report"
KAGGLE_PROD_DATASET = "lamyalbert/volve-production-data"

# Null sentinel thresholds in Equinor WITSML drilling reports (e.g. -999.99, -999.25)
SENTINEL_VALUES: frozenset[float] = frozenset({-999.99, -999.25, -999.0, -9999.0})

# Production WELL_BORE_CODE suffix normalization map when NPD_WELL_BORE_NAME is absent
PROD_SUFFIX_ALIASES: dict[str, str] = {
    "15/9-F-11 H": "15/9-F-11",
    "15/9-F-12 H": "15/9-F-12",
    "15/9-F-14 H": "15/9-F-14",
    "15/9-F-4 AH": "15/9-F-4",
    "15/9-F-5 AH": "15/9-F-5",
}

# Keyword rules for mapping Equinor WITSML interruption/failure activities to the 5 strict NPT categories
STUCK_PIPE_KEYWORDS = re.compile(
    r"\b(stuck|overpull|o/pull|jar|jarring|freed\s+bit|freed\s+string|pack[- ]?off|packed\s+off|fish|fishing|stalled|tight\s+hole)\b",
    re.IGNORECASE,
)
WELL_CONTROL_KEYWORDS = re.compile(
    r"\b(well\s+control(?!\s+drill)|kick(?!\s+drill)|influx|shut[- ]?in|kill\s+mud|kill\s+well|gas\s+peak|h2s|flow\s+check\s+positive|bleed\s+off\s+pressure)\b",
    re.IGNORECASE,
)
CIRCULATION_LOSS_KEYWORDS = re.compile(
    r"\b(lost\s+circulation|circulation\s+loss|mud\s+loss|losses|lcm|lost\s+\d+(\.\d+)?\s*m3|no\s+returns|partial\s+returns)\b",
    re.IGNORECASE,
)
WOW_KEYWORDS = re.compile(
    r"\b(waiting\s+on\s+weather|wow\b|heavy\s+swell|high\s+wind|rough\s+sea|storm|heave|weather\s+delay|wait\s+on\s+weather)\b",
    re.IGNORECASE,
)


def normalize_wellbore_name(raw_name: Any) -> str | None:
    """Standardize Volve wellbore identifiers across DDR and Production datasets.

    Examples:
        'NO 15/9-F-12'   -> '15/9-F-12'
        'NO 15/9-F-12 H' -> '15/9-F-12'
        'NO 15/9-19 A'   -> '15/9-19 A'
        '15_9_19_A'      -> '15/9-19 A'
    """
    if raw_name is None or (isinstance(raw_name, float) and math.isnan(raw_name)):
        return None
    name = str(raw_name).strip()
    if not name or name.lower() in {"none", "nan", "null"}:
        return None

    # Normalize underscore doc slugs if passed
    if name.startswith("15_9_"):
        parts = name.split("_")
        if len(parts) >= 3:
            tail = " ".join(parts[2:])
            name = f"15/9-{tail}"

    # Strip leading country code 'NO '
    name = re.sub(r"^NO\s+", "", name, flags=re.IGNORECASE)
    # Collapse repeated whitespace
    name = re.sub(r"\s+", " ", name).strip()

    # Map known production completion suffixes (H / AH) to canonical NPD wellbore name
    return PROD_SUFFIX_ALIASES.get(name, name)


def clean_numeric_sentinel(value: Any, allow_negative: bool = False) -> float | None:
    """Convert WITSML string floats and -999.99 null sentinels into clean floats or None."""
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or stripped.lower() in {"none", "null", "nan", "na"}:
            return None
        try:
            num = float(stripped)
        except ValueError:
            return None
    elif isinstance(value, (int, float)):
        num = float(value)
    else:
        return None

    if math.isnan(num) or math.isinf(num):
        return None
    if round(num, 2) in SENTINEL_VALUES or num <= -999.0:
        return None
    if not allow_negative and num < 0.0:
        return None
    return num


def classify_npt_category(
    proprietary_code: str | None,
    state: str | None,
    state_detail: str | None,
    comments: str | None,
) -> str | None:
    """Map an Equinor WITSML activity row to one of the 5 NPT categories, or None if normal_ops."""
    pcode = (proprietary_code or "").strip().lower()
    st = (state or "").strip().lower()
    detail = (state_detail or "").strip().lower()
    text = (comments or "").strip()

    is_interruption = pcode.startswith("interruption")
    is_fail = st == "fail" or detail in {
        "equipment failure",
        "circulation loss",
        "mud loss",
        "stuck equipment",
        "operation failed",
    }
    is_wait_weather = pcode.endswith("-- wait") and bool(WOW_KEYWORDS.search(text))

    if not (is_interruption or is_fail or is_wait_weather):
        return None

    # 1. Explicit WITSML structured tags first
    if "waiting on weather" in pcode or WOW_KEYWORDS.search(text):
        return "waiting_on_weather"
    if "well control" in pcode or WELL_CONTROL_KEYWORDS.search(text):
        return "well_control"
    if (
        "lost circulation" in pcode
        or detail in {"circulation loss", "mud loss"}
        or CIRCULATION_LOSS_KEYWORDS.search(text)
    ):
        return "circulation_loss"
    if (
        "interruption -- fish" in pcode
        or detail == "stuck equipment"
        or STUCK_PIPE_KEYWORDS.search(text)
    ):
        return "stuck_pipe"

    # 2. Remaining interruptions (maintain, repair, rig up/down, equipment failure, failed ops)
    return "equipment_failure"


def ensure_raw_datasets(
    raw_dir: Path,
    ddr_path: Path | None = None,
    excel_path: Path | None = None,
) -> tuple[Path, Path]:
    """Download Hugging Face DDR parquet and Kaggle Volve Excel if not already cached locally."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    resolved_ddr = ddr_path or (raw_dir / "volve_ddr.parquet")
    resolved_excel = excel_path or (raw_dir / "Volve production data.xlsx")

    if not resolved_ddr.exists():
        console.print(f"[cyan]Downloading DDR dataset from Hugging Face ({HF_DDR_REPO})...[/cyan]")
        repo_files = list_repo_files(HF_DDR_REPO, repo_type="dataset")
        parquet_files = [f for f in repo_files if f.endswith(".parquet")]
        if not parquet_files:
            raise FileNotFoundError(f"No parquet file found in HF dataset {HF_DDR_REPO}")
        cached = hf_hub_download(
            repo_id=HF_DDR_REPO,
            filename=parquet_files[0],
            repo_type="dataset",
        )
        shutil.copy2(cached, resolved_ddr)
        console.print(f"[green]Saved DDR parquet -> {resolved_ddr}[/green]")
    else:
        console.print(f"[dim]Using cached DDR parquet: {resolved_ddr}[/dim]")

    if not resolved_excel.exists():
        console.print(
            f"[cyan]Downloading Production dataset from Kaggle ({KAGGLE_PROD_DATASET})...[/cyan]"
        )
        import kagglehub

        dl_dir = Path(kagglehub.dataset_download(KAGGLE_PROD_DATASET))
        xlsx_candidates = list(dl_dir.rglob("*.xlsx"))
        if not xlsx_candidates:
            raise FileNotFoundError(
                f"No .xlsx file found inside downloaded Kaggle archive {dl_dir}"
            )
        shutil.copy2(xlsx_candidates[0], resolved_excel)
        console.print(f"[green]Saved Production workbook -> {resolved_excel}[/green]")
    else:
        console.print(f"[dim]Using cached Production workbook: {resolved_excel}[/dim]")

    return resolved_ddr, resolved_excel


def _parse_iso_ts(raw: Any) -> tuple[datetime, datetime] | None:
    """Fast ISO-8601 timestamp parser returning (tz_aware_utc, rig_local_naive).

    Using tz_aware_utc guarantees exact duration math across DST boundaries, while
    rig_local_naive preserves North Sea rig shift dates/hours identically across host timezones.
    """
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s or s.lower() in {"none", "null", "nan"}:
        return None
    try:
        dt_obj = datetime.fromisoformat(s)
        local_naive = dt_obj.replace(tzinfo=None)
        if dt_obj.tzinfo is None:
            utc_aware = dt_obj.replace(tzinfo=timezone.utc)
        else:
            utc_aware = dt_obj.astimezone(timezone.utc)
        return utc_aware, local_naive
    except ValueError:
        return None


def transform_daily_production(excel_path: Path) -> pd.DataFrame:
    """Clean and normalize the 15,634 daily Volve production/injection records."""
    df = pd.read_excel(excel_path, sheet_name="Daily Production Data")

    # Prefer official NPD_WELL_BORE_NAME, falling back to normalized WELL_BORE_CODE
    npd_norm = [normalize_wellbore_name(x) for x in df["NPD_WELL_BORE_NAME"]]
    code_norm = [normalize_wellbore_name(x) for x in df["WELL_BORE_CODE"]]
    wellbores = [n if n else c for n, c in zip(npd_norm, code_norm)]

    out = pd.DataFrame()
    out["wellbore"] = wellbores
    out["DATEPRD"] = pd.to_datetime(df["DATEPRD"], errors="coerce").dt.date
    out["WELL_BORE_CODE"] = df["WELL_BORE_CODE"].astype("string")
    out["NPD_WELL_BORE_CODE"] = pd.to_numeric(df["NPD_WELL_BORE_CODE"], errors="coerce").astype("Int64")

    metric_cols = [
        "ON_STREAM_HRS",
        "AVG_DOWNHOLE_PRESSURE",
        "AVG_DOWNHOLE_TEMPERATURE",
        "AVG_DP_TUBING",
        "AVG_ANNULUS_PRESS",
        "AVG_CHOKE_SIZE_P",
        "AVG_WHP_P",
        "AVG_WHT_P",
        "DP_CHOKE_SIZE",
        "BORE_OIL_VOL",
        "BORE_GAS_VOL",
        "BORE_WAT_VOL",
        "BORE_WI_VOL",
    ]
    for col in metric_cols:
        if col in df.columns:
            series = pd.to_numeric(df[col], errors="coerce")
            # Replace sentinel values <= -999 with NaN; clamp slight negative sensor noise on volumes/hours
            series = series.mask(series <= -999.0)
            if col.startswith("BORE_") or col == "ON_STREAM_HRS":
                series = series.mask(series < 0.0, 0.0)
            if col == "ON_STREAM_HRS":
                series = series.clip(lower=0.0, upper=25.0)
            out[col] = series.astype("float64")

    out["FLOW_KIND"] = df["FLOW_KIND"].astype("string").str.strip().str.lower()
    out["WELL_TYPE"] = df["WELL_TYPE"].astype("string").str.strip().str.upper()

    out = out.dropna(subset=["wellbore", "DATEPRD"]).sort_values(["wellbore", "DATEPRD"]).reset_index(drop=True)
    return out


def transform_drilling_and_npt(ddr_parquet_path: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Flatten nested DDR hourly activities and extract normalized NPT event logs."""
    table = pq.read_table(ddr_parquet_path)
    df_ddr = table.to_pandas()

    activity_records: list[dict[str, Any]] = []
    # Aggregate NPT hours & root causes per (wellbore, event_date, category) so daily NPT events are clean
    daily_npt_buckets: dict[tuple[str, Any, str], dict[str, Any]] = {}

    act_id = 1
    for _, report in df_ddr.iterrows():
        wellbore = normalize_wellbore_name(report.get("nameWellbore"))
        if not wellbore:
            alias = report.get("wellAlias")
            if isinstance(alias, dict):
                wellbore = normalize_wellbore_name(alias.get("name"))
        if not wellbore:
            continue

        doc_name = str(report.get("docName") or "").strip()
        rep_start = _parse_iso_ts(report.get("dTimStart"))
        rep_end = _parse_iso_ts(report.get("dTimEnd"))
        fallback_date = (
            rep_start[1].date()
            if rep_start is not None
            else (rep_end[1].date() if rep_end is not None else None)
        )

        # Extract primary lithology description from lithShowInfo if logged on this report
        lith_list = report.get("lithShowInfo")
        lithology_summary: str | None = None
        if lith_list is not None and len(lith_list) > 0:
            lith_names = [
                str(item.get("lithology")).strip()
                for item in lith_list
                if isinstance(item, dict) and item.get("lithology")
            ]
            if lith_names:
                lithology_summary = "; ".join(dict.fromkeys(lith_names))[:250]

        # Extract report-level statusInfo depth fallback (-999.99 cleaned)
        status_list = report.get("statusInfo")
        report_md: float | None = None
        if status_list is not None and len(status_list) > 0 and isinstance(status_list[0], dict):
            report_md = clean_numeric_sentinel(status_list[0].get("md"), allow_negative=False)

        activities = report.get("activity")
        if activities is None or len(activities) == 0:
            continue

        for act in activities:
            if not isinstance(act, dict):
                continue

            ts_start = _parse_iso_ts(act.get("dTimStart"))
            ts_end = _parse_iso_ts(act.get("dTimEnd"))

            if ts_start is not None and ts_end is not None:
                delta_hrs = (ts_end[0] - ts_start[0]).total_seconds() / 3600.0
                # Handle midnight wrap or slight clock anomalies cleanly
                duration_hrs = round(max(0.0, min(delta_hrs, 24.0)), 4)
            else:
                duration_hrs = 0.0

            act_date = ts_start[1].date() if ts_start is not None else fallback_date
            if act_date is None:
                continue

            md_val = clean_numeric_sentinel(act.get("md"), allow_negative=False)
            if md_val is None:
                md_val = report_md

            phase = str(act.get("phase") or "").strip() or None
            prop_code = str(act.get("proprietaryCode") or "").strip() or None
            state = str(act.get("state") or "").strip().lower() or None
            state_detail = str(act.get("stateDetailActivity") or "").strip().lower() or None
            comments = str(act.get("comments") or "").strip()

            npt_category = classify_npt_category(
                proprietary_code=prop_code,
                state=state,
                state_detail=state_detail,
                comments=comments,
            )
            is_npt = npt_category is not None and duration_hrs > 0.0

            activity_records.append(
                {
                    "activity_id": act_id,
                    "doc_name": doc_name,
                    "wellbore": wellbore,
                    "report_date": act_date,
                    "dtim_start": ts_start[1] if ts_start is not None else None,
                    "dtim_end": ts_end[1] if ts_end is not None else None,
                    "duration_hrs": duration_hrs,
                    "md": md_val,
                    "phase": phase,
                    "proprietary_code": prop_code,
                    "state": state,
                    "state_detail": state_detail,
                    "lithology": lithology_summary,
                    "comments": comments,
                    "is_npt": is_npt,
                }
            )
            act_id += 1

            if is_npt and npt_category is not None:
                key = (wellbore, act_date, npt_category)
                bucket = daily_npt_buckets.setdefault(
                    key,
                    {
                        "npt_hours": 0.0,
                        "comments": [],
                        "codes": [],
                    },
                )
                bucket["npt_hours"] = min(24.0, round(bucket["npt_hours"] + duration_hrs, 4))
                if comments and comments not in bucket["comments"]:
                    bucket["comments"].append(comments)
                if prop_code and prop_code not in bucket["codes"]:
                    bucket["codes"].append(prop_code)

    df_activities = pd.DataFrame(activity_records)

    npt_rows: list[dict[str, Any]] = []
    for event_id, ((wb, ev_date, category), info) in enumerate(
        sorted(daily_npt_buckets.items(), key=lambda x: (x[0][0], x[0][1], x[0][2])),
        start=1,
    ):
        joined_comments = " | ".join(info["comments"])
        root_cause = joined_comments[:450] if joined_comments else f"WITSML {category} interruption"
        npt_rows.append(
            {
                "event_id": event_id,
                "wellbore": wb,
                "event_date": ev_date,
                "npt_hours": round(float(info["npt_hours"]), 2),
                "category": category,
                "root_cause": root_cause,
                "source_proprietary_code": "; ".join(info["codes"])[:160] or None,
                "extraction_source": "witsml_verified",
            }
        )

    df_npt = pd.DataFrame(npt_rows)
    return df_activities, df_npt


def build_duckdb(
    db_path: Path = DEFAULT_DB_PATH,
    raw_dir: Path = DEFAULT_RAW_DIR,
    ddr_path: Path | None = None,
    excel_path: Path | None = None,
) -> None:
    """Execute full Phase 1 ETL and verify cross-table Volve joins."""
    resolved_ddr, resolved_excel = ensure_raw_datasets(
        raw_dir=raw_dir,
        ddr_path=ddr_path,
        excel_path=excel_path,
    )

    console.print("[cyan]Transforming daily_production...[/cyan]")
    df_prod = transform_daily_production(resolved_excel)

    console.print("[cyan]Flattening drilling_activities and extracting npt_events...[/cyan]")
    df_act, df_npt = transform_drilling_and_npt(resolved_ddr)

    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    conn = duckdb.connect(str(db_path))
    try:
        conn.register("df_prod_view", df_prod)
        conn.register("df_act_view", df_act)
        conn.register("df_npt_view", df_npt)

        conn.execute(
            """
            CREATE TABLE daily_production AS
            SELECT
                wellbore::VARCHAR AS wellbore,
                DATEPRD::DATE AS DATEPRD,
                WELL_BORE_CODE::VARCHAR AS WELL_BORE_CODE,
                NPD_WELL_BORE_CODE::INTEGER AS NPD_WELL_BORE_CODE,
                ON_STREAM_HRS::DOUBLE AS ON_STREAM_HRS,
                AVG_DOWNHOLE_PRESSURE::DOUBLE AS AVG_DOWNHOLE_PRESSURE,
                AVG_DOWNHOLE_TEMPERATURE::DOUBLE AS AVG_DOWNHOLE_TEMPERATURE,
                AVG_DP_TUBING::DOUBLE AS AVG_DP_TUBING,
                AVG_ANNULUS_PRESS::DOUBLE AS AVG_ANNULUS_PRESS,
                AVG_CHOKE_SIZE_P::DOUBLE AS AVG_CHOKE_SIZE_P,
                AVG_WHP_P::DOUBLE AS AVG_WHP_P,
                AVG_WHT_P::DOUBLE AS AVG_WHT_P,
                DP_CHOKE_SIZE::DOUBLE AS DP_CHOKE_SIZE,
                BORE_OIL_VOL::DOUBLE AS BORE_OIL_VOL,
                BORE_GAS_VOL::DOUBLE AS BORE_GAS_VOL,
                BORE_WAT_VOL::DOUBLE AS BORE_WAT_VOL,
                BORE_WI_VOL::DOUBLE AS BORE_WI_VOL,
                FLOW_KIND::VARCHAR AS FLOW_KIND,
                WELL_TYPE::VARCHAR AS WELL_TYPE
            FROM df_prod_view;
            """
        )

        conn.execute(
            """
            CREATE TABLE drilling_activities AS
            SELECT
                activity_id::BIGINT AS activity_id,
                doc_name::VARCHAR AS doc_name,
                wellbore::VARCHAR AS wellbore,
                report_date::DATE AS report_date,
                dtim_start::TIMESTAMP AS dtim_start,
                dtim_end::TIMESTAMP AS dtim_end,
                duration_hrs::DOUBLE AS duration_hrs,
                md::DOUBLE AS md,
                phase::VARCHAR AS phase,
                proprietary_code::VARCHAR AS proprietary_code,
                state::VARCHAR AS state,
                state_detail::VARCHAR AS state_detail,
                lithology::VARCHAR AS lithology,
                comments::VARCHAR AS comments,
                is_npt::BOOLEAN AS is_npt
            FROM df_act_view;
            """
        )

        conn.execute(
            """
            CREATE TABLE npt_events AS
            SELECT
                event_id::BIGINT AS event_id,
                wellbore::VARCHAR AS wellbore,
                event_date::DATE AS event_date,
                npt_hours::DOUBLE AS npt_hours,
                category::VARCHAR AS category,
                root_cause::VARCHAR AS root_cause,
                source_proprietary_code::VARCHAR AS source_proprietary_code,
                extraction_source::VARCHAR AS extraction_source
            FROM df_npt_view;
            """
        )

        conn.execute("CREATE INDEX idx_prod_wb_date ON daily_production(wellbore, DATEPRD);")
        conn.execute("CREATE INDEX idx_act_wb_date ON drilling_activities(wellbore, report_date);")
        conn.execute("CREATE INDEX idx_npt_wb_date ON npt_events(wellbore, event_date);")

        _print_verification_report(conn, db_path)
    finally:
        conn.close()


def _print_verification_report(conn: duckdb.DuckDBPyConnection, db_path: Path) -> None:
    """Print row counts, sentinel checks, NPT category distribution, and join overlap."""
    summary = Table(title=f"Volve DuckDB Verification ({db_path.name})")
    summary.add_column("Table", style="bold cyan")
    summary.add_column("Rows", justify="right")
    summary.add_column("Distinct Wellbores", justify="right")
    summary.add_column("Date Range")

    for tbl, date_col in [
        ("daily_production", "DATEPRD"),
        ("drilling_activities", "report_date"),
        ("npt_events", "event_date"),
    ]:
        cnt, wbs, min_d, max_d = conn.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT wellbore), MIN({date_col}), MAX({date_col}) FROM {tbl}"
        ).fetchone()
        summary.add_row(tbl, f"{cnt:,}", str(wbs), f"{min_d} -> {max_d}")

    console.print(summary)

    # Verify 100% of production wellbores join cleanly to drilling_activities & npt_events
    joined_wells = conn.execute(
        """
        SELECT
            p.wellbore,
            COUNT(DISTINCT p.DATEPRD) AS prod_days,
            (SELECT COUNT(*) FROM drilling_activities d WHERE d.wellbore = p.wellbore) AS ddr_rows,
            (SELECT COUNT(*) FROM npt_events n WHERE n.wellbore = p.wellbore) AS npt_rows,
            (
                SELECT COUNT(*)
                FROM daily_production p2
                INNER JOIN drilling_activities d2
                    ON p2.wellbore = d2.wellbore AND p2.DATEPRD = d2.report_date
                WHERE p2.wellbore = p.wellbore
            ) AS exact_same_day_joins
        FROM daily_production p
        GROUP BY p.wellbore
        ORDER BY p.wellbore;
        """
    ).fetchall()

    join_tbl = Table(title="Cross-Table Wellbore Foreign-Key Join Audit")
    join_tbl.add_column("Normalized Wellbore", style="bold green")
    join_tbl.add_column("Prod Days", justify="right")
    join_tbl.add_column("DDR Activity Rows", justify="right")
    join_tbl.add_column("NPT Events", justify="right")
    join_tbl.add_column("Exact Date Overlap Rows", justify="right")
    for row in joined_wells:
        join_tbl.add_row(*(str(x) for x in row))
    console.print(join_tbl)

    cat_rows = conn.execute(
        """
        SELECT category, COUNT(*) AS events, ROUND(SUM(npt_hours), 1) AS total_hrs
        FROM npt_events
        GROUP BY category
        ORDER BY total_hrs DESC;
        """
    ).fetchall()
    cat_tbl = Table(title="Extracted Volve NPT Events by Category")
    cat_tbl.add_column("Category", style="bold yellow")
    cat_tbl.add_column("Event Count", justify="right")
    cat_tbl.add_column("Total NPT Hours", justify="right")
    for cat, cnt, hrs in cat_rows:
        cat_tbl.add_row(str(cat), f"{cnt:,}", f"{hrs:,.1f}")
    console.print(cat_tbl)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build normalized Volve DuckDB database.")
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    parser.add_argument("--ddr-path", type=Path, default=None)
    parser.add_argument("--excel-path", type=Path, default=None)
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    build_duckdb(
        db_path=args.db_path,
        raw_dir=args.raw_dir,
        ddr_path=args.ddr_path,
        excel_path=args.excel_path,
    )
