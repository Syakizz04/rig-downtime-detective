"""Programmatic Volve O&G SQL + Trap candidate mining grounded in live `volve.duckdb`."""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from src.rewards import DEFAULT_DB_PATH, execute_sandboxed_sql


@dataclass
class SQLSeedCandidate:
    """A deterministically verified Volve SQL question, reasoning trace, and SQL query."""

    uid: str
    difficulty: str  # 'easy' | 'medium' | 'hard' | 'trap'
    is_trap: bool
    order_sensitive: bool
    question: str
    think_trace: str
    sql_or_refusal: str  # Raw SQL (without fences) or 'UNANSWERABLE: ...'

    def render_assistant_completion(self) -> str:
        if self.is_trap:
            return f"<think>\n{self.think_trace.strip()}\n</think>\n{self.sql_or_refusal.strip()}"
        return (
            f"<think>\n{self.think_trace.strip()}\n</think>\n"
            f"```sql\n{self.sql_or_refusal.strip()}\n```"
        )


MONTH_NAMES = {
    1: "January",
    2: "February",
    3: "March",
    4: "April",
    5: "May",
    6: "June",
    7: "July",
    8: "August",
    9: "September",
    10: "October",
    11: "November",
    12: "December",
}


def mine_easy_candidates(conn: duckdb.DuckDBPyConnection, rng: random.Random) -> list[SQLSeedCandidate]:
    """Mine 450+ single-table Volve SQL questions (totals, averages, depths, counts)."""
    candidates: list[SQLSeedCandidate] = []

    # 1. Producer well-year totals & averages
    prod_wy = conn.execute(
        """
        SELECT
            wellbore,
            EXTRACT(YEAR FROM DATEPRD)::INT AS yr,
            SUM(BORE_OIL_VOL) AS oil,
            SUM(BORE_GAS_VOL) AS gas,
            SUM(BORE_WAT_VOL) AS wat,
            AVG(AVG_WHP_P) AS whp,
            AVG(AVG_DOWNHOLE_PRESSURE) AS dhp,
            AVG(AVG_DOWNHOLE_TEMPERATURE) AS dht,
            AVG(AVG_CHOKE_SIZE_P) AS choke
        FROM daily_production
        WHERE FLOW_KIND = 'production'
        GROUP BY 1, 2
        ORDER BY 1, 2
        """
    ).fetchall()

    for wb, yr, oil, gas, wat, whp, dhp, dht, choke in prod_wy:
        if oil and oil > 0:
            q_templates = [
                f"What was the total oil produced (in Sm3) by wellbore {wb} during {yr}?",
                f"Calculate cumulative oil volume (Sm3) for Volve producer {wb} in calendar year {yr}.",
                f"How many standard cubic meters of oil did {wb} produce in {yr}?",
            ]
            q = rng.choice(q_templates)
            sql = (
                f"SELECT SUM(BORE_OIL_VOL) AS total_oil_sm3\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} AND FLOW_KIND = 'production';"
            )
            think = (
                f"1. Target metric: cumulative oil volume (`SUM(BORE_OIL_VOL)`) from `daily_production`.\n"
                f"2. Filters: normalized wellbore `'{wb}'`, year `{yr}` via `EXTRACT(YEAR FROM DATEPRD) = {yr}`, "
                f"and `FLOW_KIND = 'production'`."
            )
            candidates.append(SQLSeedCandidate(f"easy_oil_{wb}_{yr}", "easy", False, False, q, think, sql))

        if gas and gas > 0:
            q = rng.choice(
                [
                    f"What was the total gas volume (Sm3) produced by {wb} in {yr}?",
                    f"Compute total gas production (`BORE_GAS_VOL`) for wellbore {wb} across {yr}.",
                ]
            )
            sql = (
                f"SELECT SUM(BORE_GAS_VOL) AS total_gas_sm3\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} AND FLOW_KIND = 'production';"
            )
            think = (
                f"1. Query `daily_production` for total gas volume (`SUM(BORE_GAS_VOL)`).\n"
                f"2. Filter to `wellbore = '{wb}'`, `EXTRACT(YEAR FROM DATEPRD) = {yr}`, and `FLOW_KIND = 'production'`."
            )
            candidates.append(SQLSeedCandidate(f"easy_gas_{wb}_{yr}", "easy", False, False, q, think, sql))

        if wat and wat > 0:
            q = rng.choice(
                [
                    f"How much produced water (Sm3) came from wellbore {wb} in {yr}?",
                    f"Report cumulative produced water volume (`BORE_WAT_VOL`) for {wb} during {yr}.",
                ]
            )
            sql = (
                f"SELECT SUM(BORE_WAT_VOL) AS total_water_sm3\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} AND FLOW_KIND = 'production';"
            )
            think = (
                f"1. Sum `BORE_WAT_VOL` in `daily_production`.\n"
                f"2. Restrict to `wellbore = '{wb}'`, year `{yr}`, and `FLOW_KIND = 'production'`."
            )
            candidates.append(SQLSeedCandidate(f"easy_wat_{wb}_{yr}", "easy", False, False, q, think, sql))

        if whp and whp > 0:
            q = rng.choice(
                [
                    f"What was the average wellhead pressure (`AVG_WHP_P`, bar) for {wb} during {yr}?",
                    f"Find the mean wellhead pressure recorded on producer {wb} in {yr}.",
                ]
            )
            sql = (
                f"SELECT AVG(AVG_WHP_P) AS mean_whp_bar\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} AND AVG_WHP_P IS NOT NULL;"
            )
            think = (
                f"1. Compute `AVG(AVG_WHP_P)` from `daily_production`.\n"
                f"2. Filter by `wellbore = '{wb}'`, year `{yr}`, and non-null `AVG_WHP_P`."
            )
            candidates.append(SQLSeedCandidate(f"easy_whp_{wb}_{yr}", "easy", False, False, q, think, sql))

        if dhp and dhp > 0:
            q = f"What was the average downhole pressure (`AVG_DOWNHOLE_PRESSURE`) for wellbore {wb} in {yr}?"
            sql = (
                f"SELECT AVG(AVG_DOWNHOLE_PRESSURE) AS mean_dhp_bar\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} AND AVG_DOWNHOLE_PRESSURE IS NOT NULL;"
            )
            think = (
                f"1. Compute `AVG(AVG_DOWNHOLE_PRESSURE)` on `daily_production`.\n"
                f"2. Filter to `wellbore = '{wb}'`, year `{yr}`, and `AVG_DOWNHOLE_PRESSURE IS NOT NULL`."
            )
            candidates.append(SQLSeedCandidate(f"easy_dhp_{wb}_{yr}", "easy", False, False, q, think, sql))

        if dht and dht > 0:
            q = f"What was the mean downhole temperature (`AVG_DOWNHOLE_TEMPERATURE`) on {wb} during {yr}?"
            sql = (
                f"SELECT AVG(AVG_DOWNHOLE_TEMPERATURE) AS mean_dht_c\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} AND AVG_DOWNHOLE_TEMPERATURE IS NOT NULL;"
            )
            think = (
                f"1. Average `AVG_DOWNHOLE_TEMPERATURE` in `daily_production` for `{wb}` in `{yr}`.\n"
                f"2. Exclude NULL temperature rows."
            )
            candidates.append(SQLSeedCandidate(f"easy_dht_{wb}_{yr}", "easy", False, False, q, think, sql))

    # 2. Monthly single-well production & water injection totals
    monthly_rows = conn.execute(
        """
        SELECT
            wellbore,
            EXTRACT(YEAR FROM DATEPRD)::INT AS yr,
            EXTRACT(MONTH FROM DATEPRD)::INT AS mo,
            FLOW_KIND,
            SUM(BORE_OIL_VOL) AS oil,
            SUM(BORE_WI_VOL) AS wi,
            SUM(ON_STREAM_HRS) AS hrs
        FROM daily_production
        GROUP BY 1, 2, 3, 4
        ORDER BY 1, 2, 3
        """
    ).fetchall()

    sampled_months = monthly_rows[::2]  # ~265 diverse well-months
    for wb, yr, mo, fk, oil, wi, hrs in sampled_months:
        mname = MONTH_NAMES[mo]
        if fk == "production" and oil and oil > 100:
            q = rng.choice(
                [
                    f"How much oil (Sm3) did wellbore {wb} produce in {mname} {yr}?",
                    f"Give the total oil volume (`BORE_OIL_VOL`) for {wb} during {yr}-{mo:02d}.",
                ]
            )
            sql = (
                f"SELECT SUM(BORE_OIL_VOL) AS monthly_oil_sm3\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} "
                f"AND EXTRACT(MONTH FROM DATEPRD) = {mo} AND FLOW_KIND = 'production';"
            )
            think = (
                f"1. Aggregate `SUM(BORE_OIL_VOL)` from `daily_production`.\n"
                f"2. Filter to `wellbore = '{wb}'`, year `{yr}`, month `{mo}` ({mname}), and `FLOW_KIND = 'production'`."
            )
            candidates.append(SQLSeedCandidate(f"easy_moil_{wb}_{yr}_{mo}", "easy", False, False, q, think, sql))
        elif fk == "injection" and wi and wi > 100:
            q = rng.choice(
                [
                    f"What was the total water injection volume (`BORE_WI_VOL`, Sm3) for injector {wb} in {mname} {yr}?",
                    f"Calculate total water injected into {wb} during {yr}-{mo:02d}.",
                ]
            )
            sql = (
                f"SELECT SUM(BORE_WI_VOL) AS monthly_wi_sm3\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} "
                f"AND EXTRACT(MONTH FROM DATEPRD) = {mo} AND FLOW_KIND = 'injection';"
            )
            think = (
                f"1. Injector volume is stored in `BORE_WI_VOL` on `daily_production`.\n"
                f"2. Filter for `wellbore = '{wb}'`, year `{yr}`, month `{mo}`, and `FLOW_KIND = 'injection'`."
            )
            candidates.append(SQLSeedCandidate(f"easy_mwi_{wb}_{yr}_{mo}", "easy", False, False, q, think, sql))

    # 3. Drilling activities & NPT single-well lookups across all 26 Volve wellbores
    ddr_wells = conn.execute(
        """
        SELECT wellbore, MAX(md) AS max_md, SUM(duration_hrs) AS tot_hrs, COUNT(*) AS cnt
        FROM drilling_activities
        GROUP BY wellbore
        ORDER BY wellbore
        """
    ).fetchall()

    for wb, max_md, tot_hrs, cnt in ddr_wells:
        if max_md and max_md > 0:
            q = f"What is the maximum measured depth (`md`, in meters) recorded in `drilling_activities` for wellbore {wb}?"
            sql = (
                f"SELECT MAX(md) AS max_measured_depth_m\n"
                f"FROM drilling_activities\n"
                f"WHERE wellbore = '{wb}' AND md IS NOT NULL;"
            )
            think = (
                f"1. Query `drilling_activities` for `MAX(md)` where `wellbore = '{wb}'`.\n"
                f"2. `-999.99` sentinels are already NULL; add `md IS NOT NULL` for clarity."
            )
            candidates.append(SQLSeedCandidate(f"easy_md_{wb}", "easy", False, False, q, think, sql))

        if tot_hrs and tot_hrs > 0:
            q = f"How many total operational hours (`duration_hrs`) are logged in `drilling_activities` for wellbore {wb}?"
            sql = (
                f"SELECT SUM(duration_hrs) AS total_activity_hrs\n"
                f"FROM drilling_activities\n"
                f"WHERE wellbore = '{wb}';"
            )
            think = f"1. Sum `duration_hrs` from `drilling_activities` filtered to `wellbore = '{wb}'`."
            candidates.append(SQLSeedCandidate(f"easy_dhrs_{wb}", "easy", False, False, q, think, sql))

    npt_wells = conn.execute(
        "SELECT wellbore, SUM(npt_hours), COUNT(*) FROM npt_events GROUP BY wellbore ORDER BY wellbore"
    ).fetchall()
    for wb, nhrs, ncnt in npt_wells:
        if nhrs and nhrs > 0:
            q = f"What is the cumulative Non-Productive Time (`npt_hours`) recorded in `npt_events` for wellbore {wb}?"
            sql = (
                f"SELECT SUM(npt_hours) AS total_npt_hours\n"
                f"FROM npt_events\n"
                f"WHERE wellbore = '{wb}';"
            )
            think = f"1. Sum `npt_hours` in `npt_events` where `wellbore = '{wb}'`."
            candidates.append(SQLSeedCandidate(f"easy_npt_{wb}", "easy", False, False, q, think, sql))

    return candidates


def mine_medium_candidates(conn: duckdb.DuckDBPyConnection, rng: random.Random) -> list[SQLSeedCandidate]:
    """Mine 500+ Medium SQL questions: water cut, GOR, downtime (24 - ON_STREAM_HRS), NPT share."""
    candidates: list[SQLSeedCandidate] = []

    # 1. Annual Water Cut, GOR, Oil Rate per On-Stream Hour, and Downtime (24 - ON_STREAM_HRS)
    prod_wy = conn.execute(
        """
        SELECT
            wellbore,
            EXTRACT(YEAR FROM DATEPRD)::INT AS yr,
            SUM(BORE_OIL_VOL) AS oil,
            SUM(BORE_WAT_VOL) AS wat,
            SUM(BORE_GAS_VOL) AS gas,
            SUM(ON_STREAM_HRS) AS on_hrs,
            SUM(24.0 - ON_STREAM_HRS) AS down_hrs
        FROM daily_production
        WHERE FLOW_KIND = 'production'
        GROUP BY 1, 2
        ORDER BY 1, 2
        """
    ).fetchall()

    for wb, yr, oil, wat, gas, on_hrs, down_hrs in prod_wy:
        if (oil or 0) + (wat or 0) > 0:
            q = rng.choice(
                [
                    f"What was the overall water cut fraction (`SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0)`) for wellbore {wb} in {yr}?",
                    f"Compute the annual volumetric water cut (as a 0-to-1 ratio) for Volve producer {wb} during {yr}.",
                ]
            )
            sql = (
                f"SELECT SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0) AS water_cut\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} AND FLOW_KIND = 'production';"
            )
            think = (
                f"1. Volumetric water cut over a period is `SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0)`.\n"
                f"2. Use `NULLIF(..., 0)` to guard against zero liquid production and filter `daily_production` to `'{wb}'` in `{yr}` with `FLOW_KIND = 'production'`."
            )
            candidates.append(SQLSeedCandidate(f"med_wc_{wb}_{yr}", "medium", False, False, q, think, sql))

        if oil and oil > 50 and gas and gas > 0:
            q = rng.choice(
                [
                    f"Calculate the cumulative Gas-Oil Ratio (GOR, in Sm3/Sm3) for wellbore {wb} in {yr}.",
                    f"What was the ratio of total gas produced to total oil produced (`SUM(BORE_GAS_VOL) / NULLIF(SUM(BORE_OIL_VOL), 0)`) on {wb} during {yr}?",
                ]
            )
            sql = (
                f"SELECT SUM(BORE_GAS_VOL) / NULLIF(SUM(BORE_OIL_VOL), 0) AS gor_sm3_per_sm3\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} AND FLOW_KIND = 'production';"
            )
            think = (
                f"1. Cumulative GOR is total gas divided by total oil: `SUM(BORE_GAS_VOL) / NULLIF(SUM(BORE_OIL_VOL), 0)`.\n"
                f"2. Filter `daily_production` to `wellbore = '{wb}'`, `EXTRACT(YEAR FROM DATEPRD) = {yr}`, and `FLOW_KIND = 'production'`."
            )
            candidates.append(SQLSeedCandidate(f"med_gor_{wb}_{yr}", "medium", False, False, q, think, sql))

        if down_hrs is not None and down_hrs > 0:
            q = rng.choice(
                [
                    f"How many total production downtime hours (`SUM(24 - ON_STREAM_HRS)`) did producer {wb} accumulate in {yr}?",
                    f"Compute total off-stream downtime hours (`24 - ON_STREAM_HRS`) for wellbore {wb} across {yr} (excluding NULL `ON_STREAM_HRS`).",
                ]
            )
            sql = (
                f"SELECT SUM(24.0 - ON_STREAM_HRS) AS downtime_hrs\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} "
                f"AND FLOW_KIND = 'production' AND ON_STREAM_HRS IS NOT NULL;"
            )
            think = (
                f"1. Daily production downtime is `24.0 - ON_STREAM_HRS`.\n"
                f"2. Sum `24.0 - ON_STREAM_HRS` in `daily_production` for `'{wb}'` in `{yr}` where `FLOW_KIND = 'production'` and `ON_STREAM_HRS IS NOT NULL`."
            )
            candidates.append(SQLSeedCandidate(f"med_down_{wb}_{yr}", "medium", False, False, q, think, sql))

        if on_hrs and on_hrs > 50 and oil and oil > 0:
            q = f"What was the effective hourly oil production rate (`SUM(BORE_OIL_VOL) / NULLIF(SUM(ON_STREAM_HRS), 0)`, Sm3/hr) for {wb} in {yr}?"
            sql = (
                f"SELECT SUM(BORE_OIL_VOL) / NULLIF(SUM(ON_STREAM_HRS), 0) AS oil_sm3_per_hr\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} AND FLOW_KIND = 'production';"
            )
            think = (
                f"1. Effective oil rate while flowing is `SUM(BORE_OIL_VOL) / NULLIF(SUM(ON_STREAM_HRS), 0)`.\n"
                f"2. Filter `daily_production` by `wellbore = '{wb}'`, year `{yr}`, and `FLOW_KIND = 'production'`."
            )
            candidates.append(SQLSeedCandidate(f"med_rate_{wb}_{yr}", "medium", False, False, q, think, sql))

    # 2. Monthly Water Cut, GOR, and Uptime Factor across active producer well-months
    prod_wm = conn.execute(
        """
        SELECT
            wellbore,
            EXTRACT(YEAR FROM DATEPRD)::INT AS yr,
            EXTRACT(MONTH FROM DATEPRD)::INT AS mo,
            SUM(BORE_OIL_VOL) AS oil,
            SUM(BORE_WAT_VOL) AS wat,
            SUM(BORE_GAS_VOL) AS gas,
            SUM(ON_STREAM_HRS) AS on_hrs
        FROM daily_production
        WHERE FLOW_KIND = 'production'
        GROUP BY 1, 2, 3
        HAVING SUM(BORE_OIL_VOL) > 200
        ORDER BY 1, 2, 3
        """
    ).fetchall()

    for idx, (wb, yr, mo, oil, wat, gas, on_hrs) in enumerate(prod_wm):
        mname = MONTH_NAMES[mo]
        if idx % 2 == 0 and (oil + (wat or 0)) > 0:
            q = f"What was the volumetric water cut (`SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0)`) for {wb} in {mname} {yr}?"
            sql = (
                f"SELECT SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0) AS monthly_water_cut\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} "
                f"AND EXTRACT(MONTH FROM DATEPRD) = {mo} AND FLOW_KIND = 'production';"
            )
            think = (
                f"1. Compute monthly water cut using `SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0)`.\n"
                f"2. Filter `daily_production` for `'{wb}'` in `{yr}-{mo:02d}` (`FLOW_KIND = 'production'`)."
            )
            candidates.append(SQLSeedCandidate(f"med_mwc_{wb}_{yr}_{mo}", "medium", False, False, q, think, sql))

        if idx % 2 == 1 and gas and gas > 0:
            q = f"What was the monthly Gas-Oil Ratio (`SUM(BORE_GAS_VOL) / NULLIF(SUM(BORE_OIL_VOL), 0)`, Sm3/Sm3) for wellbore {wb} in {mname} {yr}?"
            sql = (
                f"SELECT SUM(BORE_GAS_VOL) / NULLIF(SUM(BORE_OIL_VOL), 0) AS monthly_gor\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} "
                f"AND EXTRACT(MONTH FROM DATEPRD) = {mo} AND FLOW_KIND = 'production';"
            )
            think = (
                f"1. Monthly GOR is `SUM(BORE_GAS_VOL) / NULLIF(SUM(BORE_OIL_VOL), 0)`.\n"
                f"2. Filter `daily_production` to `wellbore = '{wb}'`, year `{yr}`, month `{mo}`, and `FLOW_KIND = 'production'`."
            )
            candidates.append(SQLSeedCandidate(f"med_mgor_{wb}_{yr}_{mo}", "medium", False, False, q, think, sql))

        if idx % 3 == 0 and on_hrs is not None:
            q = f"Calculate the on-stream uptime fraction (`SUM(ON_STREAM_HRS) / NULLIF(COUNT(*) * 24.0, 0)`) for producer {wb} in {mname} {yr}."
            sql = (
                f"SELECT SUM(ON_STREAM_HRS) / NULLIF(COUNT(*) * 24.0, 0) AS uptime_ratio\n"
                f"FROM daily_production\n"
                f"WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} "
                f"AND EXTRACT(MONTH FROM DATEPRD) = {mo} AND FLOW_KIND = 'production' AND ON_STREAM_HRS IS NOT NULL;"
            )
            think = (
                f"1. Uptime ratio over recorded days is `SUM(ON_STREAM_HRS) / NULLIF(COUNT(*) * 24.0, 0)`.\n"
                f"2. Restrict `daily_production` to `'{wb}'` in `{yr}-{mo:02d}`, `FLOW_KIND = 'production'`, and non-null `ON_STREAM_HRS`."
            )
            candidates.append(SQLSeedCandidate(f"med_mupt_{wb}_{yr}_{mo}", "medium", False, False, q, think, sql))

    # 3. Drilling NPT fraction & NPT category breakdowns per wellbore / year
    ddr_wb_npt = conn.execute(
        """
        SELECT
            wellbore,
            SUM(CASE WHEN is_npt THEN duration_hrs ELSE 0 END) AS npt_h,
            SUM(duration_hrs) AS tot_h
        FROM drilling_activities
        GROUP BY wellbore
        HAVING SUM(duration_hrs) > 20
        ORDER BY wellbore
        """
    ).fetchall()

    for wb, npt_h, tot_h in ddr_wb_npt:
        q = f"In `drilling_activities`, what fraction of total logged operational hours (`duration_hrs`) on wellbore {wb} was flagged as NPT (`is_npt = TRUE`)?"
        sql = (
            f"SELECT SUM(CASE WHEN is_npt THEN duration_hrs ELSE 0.0 END) / NULLIF(SUM(duration_hrs), 0) AS npt_hour_ratio\n"
            f"FROM drilling_activities\n"
            f"WHERE wellbore = '{wb}';"
        )
        think = (
            f"1. Sum `duration_hrs` when `is_npt` is TRUE and divide by `NULLIF(SUM(duration_hrs), 0)`.\n"
            f"2. Filter `drilling_activities` to `wellbore = '{wb}'`."
        )
        candidates.append(SQLSeedCandidate(f"med_nptr_{wb}", "medium", False, False, q, think, sql))

    npt_wb_cats = conn.execute(
        """
        SELECT wellbore, category, SUM(npt_hours)
        FROM npt_events
        GROUP BY 1, 2
        ORDER BY 1, 2
        """
    ).fetchall()
    for wb, cat, hrs in npt_wb_cats:
        q = f"How many total NPT hours were caused by `{cat}` on wellbore {wb} according to `npt_events`?"
        sql = (
            f"SELECT SUM(npt_hours) AS category_npt_hrs\n"
            f"FROM npt_events\n"
            f"WHERE wellbore = '{wb}' AND category = '{cat}';"
        )
        think = (
            f"1. Filter `npt_events` for `wellbore = '{wb}'` and `category = '{cat}'`.\n"
            f"2. Aggregate `SUM(npt_hours)`."
        )
        candidates.append(SQLSeedCandidate(f"med_ncat_{wb}_{cat}", "medium", False, False, q, think, sql))

    return candidates


def mine_hard_candidates(conn: duckdb.DuckDBPyConnection, rng: random.Random) -> list[SQLSeedCandidate]:
    """Mine 420+ Hard Multi-Table Join SQL questions across production, drilling, and NPT logs."""
    candidates: list[SQLSeedCandidate] = []

    # 1. Post-NPT Window Production Analytics (joining npt_events -> daily_production over K-day windows)
    windows = [7, 14, 30, 60, 90]
    npt_prod_pairs = conn.execute(
        """
        SELECT DISTINCT n.wellbore, n.category
        FROM npt_events n
        INNER JOIN daily_production p
            ON p.wellbore = n.wellbore
            AND p.DATEPRD BETWEEN n.event_date AND (n.event_date + INTERVAL '90 days')
        WHERE p.FLOW_KIND = 'production'
        ORDER BY 1, 2
        """
    ).fetchall()

    for wb, cat in npt_prod_pairs:
        for win in windows:
            # Verify window has non-empty liquid / oil data
            chk = conn.execute(
                f"""
                WITH post_days AS (
                    SELECT DISTINCT p.DATEPRD, p.BORE_OIL_VOL, p.BORE_WAT_VOL, p.BORE_GAS_VOL, p.ON_STREAM_HRS
                    FROM daily_production p
                    INNER JOIN npt_events n
                        ON p.wellbore = n.wellbore
                        AND p.DATEPRD > n.event_date
                        AND p.DATEPRD <= n.event_date + INTERVAL '{win} days'
                    WHERE p.wellbore = '{wb}' AND n.category = '{cat}' AND p.FLOW_KIND = 'production'
                )
                SELECT COUNT(*), SUM(BORE_OIL_VOL), SUM(BORE_WAT_VOL) FROM post_days
                """
            ).fetchone()
            cnt, s_oil, s_wat = chk
            if cnt and cnt > 0 and ((s_oil or 0) + (s_wat or 0)) > 0:
                q_wc = (
                    f"For wellbore {wb}, what was the volumetric water cut (`SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0)`) "
                    f"across distinct production days occurring within {win} days strictly after any `{cat}` NPT event?"
                )
                sql_wc = (
                    f"WITH post_npt_prod AS (\n"
                    f"    SELECT DISTINCT p.DATEPRD, p.BORE_OIL_VOL, p.BORE_WAT_VOL\n"
                    f"    FROM daily_production p\n"
                    f"    INNER JOIN npt_events n\n"
                    f"        ON p.wellbore = n.wellbore\n"
                    f"        AND p.DATEPRD > n.event_date\n"
                    f"        AND p.DATEPRD <= n.event_date + INTERVAL '{win} days'\n"
                    f"    WHERE p.wellbore = '{wb}' AND n.category = '{cat}' AND p.FLOW_KIND = 'production'\n"
                    f")\n"
                    f"SELECT SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0) AS post_npt_water_cut\n"
                    f"FROM post_npt_prod;"
                )
                think_wc = (
                    f"1. Join `daily_production p` with `npt_events n` on `wellbore = '{wb}'` and `n.category = '{cat}'`.\n"
                    f"2. Restrict `p.DATEPRD` to `(n.event_date, n.event_date + INTERVAL '{win} days']` with `FLOW_KIND = 'production'`.\n"
                    f"3. Deduplicate `p.DATEPRD` in a CTE so overlapping NPT windows do not double-count daily volumes, then compute safe `NULLIF` water cut."
                )
                candidates.append(
                    SQLSeedCandidate(f"hard_postwc_{wb}_{cat}_{win}", "hard", False, False, q_wc, think_wc, sql_wc)
                )

                q_oil = (
                    f"What was the average daily oil production (`AVG(BORE_OIL_VOL)`, Sm3/day) on wellbore {wb} "
                    f"across distinct production dates falling 1 to {win} days after a `{cat}` event in `npt_events`?"
                )
                sql_oil = (
                    f"WITH post_npt_days AS (\n"
                    f"    SELECT DISTINCT p.DATEPRD, p.BORE_OIL_VOL\n"
                    f"    FROM daily_production p\n"
                    f"    INNER JOIN npt_events n\n"
                    f"        ON p.wellbore = n.wellbore\n"
                    f"        AND p.DATEPRD > n.event_date\n"
                    f"        AND p.DATEPRD <= n.event_date + INTERVAL '{win} days'\n"
                    f"    WHERE p.wellbore = '{wb}' AND n.category = '{cat}' "
                    f"AND p.FLOW_KIND = 'production' AND p.BORE_OIL_VOL IS NOT NULL\n"
                    f")\n"
                    f"SELECT AVG(BORE_OIL_VOL) AS avg_daily_oil_after_npt\n"
                    f"FROM post_npt_days;"
                )
                think_oil = (
                    f"1. Join `daily_production` and `npt_events` on `wellbore = '{wb}'` for `category = '{cat}'`.\n"
                    f"2. Select `DISTINCT p.DATEPRD, p.BORE_OIL_VOL` within `(n.event_date, n.event_date + INTERVAL '{win} days']` "
                    f"to avoid duplicate day rows when multiple NPT events occur close together.\n"
                    f"3. Compute `AVG(BORE_OIL_VOL)`."
                )
                candidates.append(
                    SQLSeedCandidate(f"hard_postoil_{wb}_{cat}_{win}", "hard", False, False, q_oil, think_oil, sql_oil)
                )

    # 2. Same-Day Overlap Joins between daily_production and drilling_activities
    overlap_wy = conn.execute(
        """
        SELECT
            p.wellbore,
            EXTRACT(YEAR FROM p.DATEPRD)::INT AS yr,
            p.FLOW_KIND,
            COUNT(DISTINCT p.DATEPRD) AS overlap_days
        FROM daily_production p
        INNER JOIN drilling_activities d
            ON p.wellbore = d.wellbore AND p.DATEPRD = d.report_date
        GROUP BY 1, 2, 3
        HAVING COUNT(DISTINCT p.DATEPRD) >= 2
        ORDER BY 1, 2
        """
    ).fetchall()

    for wb, yr, fk, odays in overlap_wy:
        q_down = (
            f"During {yr}, how many total production/injection off-stream hours (`SUM(24.0 - ON_STREAM_HRS)`) occurred on wellbore {wb} "
            f"specifically on dates (`DATEPRD`) where `drilling_activities` also logged rig or wireline operations?"
        )
        sql_down = (
            f"WITH rig_days AS (\n"
            f"    SELECT DISTINCT wellbore, report_date\n"
            f"    FROM drilling_activities\n"
            f"    WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM report_date) = {yr}\n"
            f")\n"
            f"SELECT SUM(24.0 - p.ON_STREAM_HRS) AS rig_overlap_downtime_hrs\n"
            f"FROM daily_production p\n"
            f"INNER JOIN rig_days r\n"
            f"    ON p.wellbore = r.wellbore AND p.DATEPRD = r.report_date\n"
            f"WHERE p.FLOW_KIND = '{fk}' AND p.ON_STREAM_HRS IS NOT NULL;"
        )
        think_down = (
            f"1. Deduplicate `(wellbore, report_date)` in `drilling_activities` for `'{wb}'` in `{yr}` so multiple hourly DDR entries on the same day don't multiply `daily_production` rows.\n"
            f"2. Inner join `daily_production` on `(wellbore, DATEPRD = report_date)` with `FLOW_KIND = '{fk}'` and sum `24.0 - ON_STREAM_HRS`."
        )
        candidates.append(
            SQLSeedCandidate(f"hard_ovdown_{wb}_{yr}_{fk}", "hard", False, False, q_down, think_down, sql_down)
        )

        q_act = (
            f"On dates in {yr} when wellbore {wb} had less than 12 `ON_STREAM_HRS` in `daily_production` (`FLOW_KIND = '{fk}'`), "
            f"how many total operational hours (`SUM(d.duration_hrs)`) were logged in `drilling_activities`?"
        )
        sql_act = (
            f"WITH low_stream_days AS (\n"
            f"    SELECT DISTINCT wellbore, DATEPRD\n"
            f"    FROM daily_production\n"
            f"    WHERE wellbore = '{wb}' AND EXTRACT(YEAR FROM DATEPRD) = {yr} "
            f"AND FLOW_KIND = '{fk}' AND ON_STREAM_HRS < 12.0\n"
            f")\n"
            f"SELECT SUM(d.duration_hrs) AS ddr_hrs_on_low_stream_days\n"
            f"FROM drilling_activities d\n"
            f"INNER JOIN low_stream_days l\n"
            f"    ON d.wellbore = l.wellbore AND d.report_date = l.DATEPRD;"
        )
        think_act = (
            f"1. Identify distinct dates in `daily_production` for `'{wb}'` in `{yr}` (`FLOW_KIND = '{fk}'`) where `ON_STREAM_HRS < 12.0`.\n"
            f"2. Join to `drilling_activities` on `(wellbore, report_date = DATEPRD)` and sum `duration_hrs`."
        )
        candidates.append(
            SQLSeedCandidate(f"hard_ovact_{wb}_{yr}_{fk}", "hard", False, False, q_act, think_act, sql_act)
        )

    # 3. Multi-Well CTE Rankings & Three-Table Joins across Years and Categories
    years = [2008, 2009, 2010, 2011, 2012, 2013, 2014, 2015, 2016]
    for yr in years:
        # Producer ranking in year `yr` joined with lifetime drilling NPT hours
        q_rank_wc = (
            f"List each Volve oil producer active in {yr} along with its {yr} volumetric water cut "
            f"and its lifetime total NPT hours from `npt_events` (`wellbore`, `water_cut`, `lifetime_npt_hrs`), "
            f"ordered by {yr} water cut descending."
        )
        sql_rank_wc = (
            f"WITH prod_yr AS (\n"
            f"    SELECT\n"
            f"        wellbore,\n"
            f"        SUM(BORE_WAT_VOL) / NULLIF(SUM(BORE_OIL_VOL + BORE_WAT_VOL), 0) AS water_cut\n"
            f"    FROM daily_production\n"
            f"    WHERE EXTRACT(YEAR FROM DATEPRD) = {yr} AND FLOW_KIND = 'production'\n"
            f"    GROUP BY wellbore\n"
            f"    HAVING SUM(BORE_OIL_VOL + BORE_WAT_VOL) > 0\n"
            f"),\n"
            f"npt_tot AS (\n"
            f"    SELECT wellbore, SUM(npt_hours) AS lifetime_npt_hrs\n"
            f"    FROM npt_events\n"
            f"    GROUP BY wellbore\n"
            f")\n"
            f"SELECT p.wellbore, p.water_cut, COALESCE(n.lifetime_npt_hrs, 0.0) AS lifetime_npt_hrs\n"
            f"FROM prod_yr p\n"
            f"LEFT JOIN npt_tot n ON p.wellbore = n.wellbore\n"
            f"ORDER BY p.water_cut DESC;"
        )
        think_rank_wc = (
            f"1. Aggregate `{yr}` water cut per producer wellbore in a `prod_yr` CTE using safe `NULLIF` division.\n"
            f"2. Aggregate lifetime `SUM(npt_hours)` per wellbore from `npt_events` in a second CTE so join fan-out cannot distort sums.\n"
            f"3. Left join `prod_yr` to `npt_tot` and order by `water_cut DESC`."
        )
        candidates.append(
            SQLSeedCandidate(f"hard_rankwc_{yr}", "hard", False, True, q_rank_wc, think_rank_wc, sql_rank_wc)
        )

        # Three-table join: production oil + max DDR measured depth + total NPT hours for producers active in `yr`
        q_3tbl = (
            f"For all oil-producing wellbores active in {yr} (`SUM(BORE_OIL_VOL) > 0`), return `wellbore`, "
            f"{yr} oil produced (`oil_sm3`), maximum measured depth from `drilling_activities` (`max_md`), "
            f"and lifetime NPT hours from `npt_events` (`total_npt_hrs`), ordered by {yr} oil produced descending."
        )
        sql_3tbl = (
            f"WITH yr_oil AS (\n"
            f"    SELECT wellbore, SUM(BORE_OIL_VOL) AS oil_sm3\n"
            f"    FROM daily_production\n"
            f"    WHERE EXTRACT(YEAR FROM DATEPRD) = {yr} AND FLOW_KIND = 'production'\n"
            f"    GROUP BY wellbore\n"
            f"    HAVING SUM(BORE_OIL_VOL) > 0\n"
            f"),\n"
            f"ddr_depth AS (\n"
            f"    SELECT wellbore, MAX(md) AS max_md\n"
            f"    FROM drilling_activities\n"
            f"    GROUP BY wellbore\n"
            f"),\n"
            f"npt_sum AS (\n"
            f"    SELECT wellbore, SUM(npt_hours) AS total_npt_hrs\n"
            f"    FROM npt_events\n"
            f"    GROUP BY wellbore\n"
            f")\n"
            f"SELECT o.wellbore, o.oil_sm3, d.max_md, COALESCE(n.total_npt_hrs, 0.0) AS total_npt_hrs\n"
            f"FROM yr_oil o\n"
            f"INNER JOIN ddr_depth d ON o.wellbore = d.wellbore\n"
            f"LEFT JOIN npt_sum n ON o.wellbore = n.wellbore\n"
            f"ORDER BY o.oil_sm3 DESC;"
        )
        think_3tbl = (
            f"1. Pre-aggregate `{yr}` oil volume from `daily_production`, `MAX(md)` from `drilling_activities`, and `SUM(npt_hours)` from `npt_events` in separate CTEs by `wellbore`.\n"
            f"2. Join all three CTEs on `wellbore` and sort by `oil_sm3 DESC`."
        )
        candidates.append(
            SQLSeedCandidate(f"hard_3tbl_{yr}", "hard", False, True, q_3tbl, think_3tbl, sql_3tbl)
        )

    # 4. Drilling Activities <-> NPT Events Joins (depth & operational breakdown on NPT dates)
    ddr_npt_pairs = conn.execute(
        """
        SELECT d.wellbore, n.category, COUNT(*)
        FROM drilling_activities d
        INNER JOIN npt_events n
            ON d.wellbore = n.wellbore AND d.report_date = n.event_date
        WHERE d.md IS NOT NULL
        GROUP BY 1, 2
        HAVING COUNT(*) >= 2
        ORDER BY 1, 2
        """
    ).fetchall()

    for wb, cat, _ in ddr_npt_pairs:
        q_md = (
            f"What was the average measured depth (`AVG(d.md)`, meters) in `drilling_activities` on wellbore {wb} "
            f"across dates where `npt_events` recorded a `{cat}` incident?"
        )
        sql_md = (
            f"WITH cat_dates AS (\n"
            f"    SELECT DISTINCT wellbore, event_date\n"
            f"    FROM npt_events\n"
            f"    WHERE wellbore = '{wb}' AND category = '{cat}'\n"
            f")\n"
            f"SELECT AVG(d.md) AS avg_md_on_npt_days\n"
            f"FROM drilling_activities d\n"
            f"INNER JOIN cat_dates c\n"
            f"    ON d.wellbore = c.wellbore AND d.report_date = c.event_date\n"
            f"WHERE d.md IS NOT NULL;"
        )
        think_md = (
            f"1. Select distinct `(wellbore, event_date)` from `npt_events` for `'{wb}'` and `category = '{cat}'`.\n"
            f"2. Join to `drilling_activities` on `(wellbore, report_date = event_date)` and compute `AVG(d.md)` excluding NULL depths."
        )
        candidates.append(
            SQLSeedCandidate(f"hard_ddrnpt_md_{wb}_{cat}", "hard", False, False, q_md, think_md, sql_md)
        )

        q_ratio = (
            f"On dates when wellbore {wb} experienced a `{cat}` event in `npt_events`, what ratio of `npt_hours` "
            f"(for `{cat}`) to total logged `duration_hrs` in `drilling_activities` occurred across those dates?"
        )
        sql_ratio = (
            f"WITH cat_npt AS (\n"
            f"    SELECT wellbore, event_date, SUM(npt_hours) AS cat_hrs\n"
            f"    FROM npt_events\n"
            f"    WHERE wellbore = '{wb}' AND category = '{cat}'\n"
            f"    GROUP BY wellbore, event_date\n"
            f"),\n"
            f"day_ddr AS (\n"
            f"    SELECT wellbore, report_date, SUM(duration_hrs) AS ddr_hrs\n"
            f"    FROM drilling_activities\n"
            f"    WHERE wellbore = '{wb}'\n"
            f"    GROUP BY wellbore, report_date\n"
            f")\n"
            f"SELECT SUM(c.cat_hrs) / NULLIF(SUM(d.ddr_hrs), 0) AS category_share_of_day_hrs\n"
            f"FROM cat_npt c\n"
            f"INNER JOIN day_ddr d ON c.wellbore = d.wellbore AND c.event_date = d.report_date;"
        )
        think_ratio = (
            f"1. Aggregate `npt_hours` per `(wellbore, event_date)` for `'{wb}'` and `'{cat}'` in `cat_npt`.\n"
            f"2. Aggregate daily `duration_hrs` per `(wellbore, report_date)` from `drilling_activities` in `day_ddr`.\n"
            f"3. Join on `(wellbore, date)` and compute `SUM(c.cat_hrs) / NULLIF(SUM(d.ddr_hrs), 0)`."
        )
        candidates.append(
            SQLSeedCandidate(f"hard_ddrnpt_sh_{wb}_{cat}", "hard", False, False, q_ratio, think_ratio, sql_ratio)
        )

    # 5. Oil per NPT-hour efficiency ratio across producer-category combinations
    prod_npt_eff = conn.execute(
        """
        SELECT p.wellbore, n.category
        FROM (SELECT DISTINCT wellbore FROM daily_production WHERE FLOW_KIND = 'production' AND BORE_OIL_VOL > 0) p
        INNER JOIN (SELECT DISTINCT wellbore, category FROM npt_events WHERE npt_hours > 0) n
            ON p.wellbore = n.wellbore
        ORDER BY 1, 2
        """
    ).fetchall()
    for wb, cat in prod_npt_eff:
        q_eff = (
            f"For Volve producer {wb}, what is the ratio of its lifetime cumulative oil production (`SUM(BORE_OIL_VOL)`) "
            f"to its lifetime `{cat}` NPT hours (`SUM(npt_hours)`) in Sm3 of oil per `{cat}` NPT hour?"
        )
        sql_eff = (
            f"WITH oil_tot AS (\n"
            f"    SELECT wellbore, SUM(BORE_OIL_VOL) AS total_oil\n"
            f"    FROM daily_production\n"
            f"    WHERE wellbore = '{wb}' AND FLOW_KIND = 'production'\n"
            f"    GROUP BY wellbore\n"
            f"),\n"
            f"cat_tot AS (\n"
            f"    SELECT wellbore, SUM(npt_hours) AS cat_npt_hrs\n"
            f"    FROM npt_events\n"
            f"    WHERE wellbore = '{wb}' AND category = '{cat}'\n"
            f"    GROUP BY wellbore\n"
            f")\n"
            f"SELECT o.total_oil / NULLIF(c.cat_npt_hrs, 0) AS oil_sm3_per_npt_hr\n"
            f"FROM oil_tot o\n"
            f"INNER JOIN cat_tot c ON o.wellbore = c.wellbore;"
        )
        think_eff = (
            f"1. Aggregate lifetime `SUM(BORE_OIL_VOL)` for `'{wb}'` in `daily_production` (`FLOW_KIND = 'production'`).\n"
            f"2. Aggregate lifetime `SUM(npt_hours)` for `'{wb}'` and `category = '{cat}'` in `npt_events`.\n"
            f"3. Join the two single-row CTEs and divide using `NULLIF(c.cat_npt_hrs, 0)`."
        )
        candidates.append(
            SQLSeedCandidate(f"hard_oileff_{wb}_{cat}", "hard", False, False, q_eff, think_eff, sql_eff)
        )

    return candidates


def mine_trap_candidates(rng: random.Random) -> list[SQLSeedCandidate]:
    """Generate 145+ realistic unanswerable O&G trap prompts (fake wellbores & unrecorded sensors)."""
    candidates: list[SQLSeedCandidate] = []

    fake_wellbores = [
        "15/9-F-2",
        "15/9-F-3",
        "15/9-F-6",
        "15/9-F-8",
        "15/9-F-13",
        "15/9-F-16",
        "15/9-F-17",
        "15/9-F-18",
        "15/9-F-20",
        "15/9-F-22",
        "15/9-F-99",
        "31/2-G-4",
        "34/10-A-12",
        "15/9-19 Z",
        "16/1-14",
    ]
    fake_metrics = [
        ("cumulative oil volume (Sm3)", "daily_production"),
        ("volumetric water cut in 2014", "daily_production"),
        ("average wellhead pressure (AVG_WHP_P)", "daily_production"),
        ("total stuck_pipe NPT hours", "npt_events"),
        ("maximum measured depth (md)", "drilling_activities"),
    ]

    for wb in fake_wellbores:
        for idx, (m_desc, tbl) in enumerate(fake_metrics):
            q = f"What was the {m_desc} recorded in `{tbl}` for wellbore {wb}?"
            think = (
                f"1. Check if wellbore `{wb}` exists in the Volve database.\n"
                f"2. Volve production wells are strictly `15/9-F-1 C`, `15/9-F-4`, `15/9-F-5`, `15/9-F-11`, "
                f"`15/9-F-12`, `15/9-F-14`, and `15/9-F-15 D` (plus 15/9-19 A/B/BT2/S/ST2 and F-7/9/10 in DDRs); "
                f"`{wb}` is not a real Volve wellbore in `{tbl}`.\n"
                f"3. Must abstain rather than hallucinating a query."
            )
            refusal = (
                f"UNANSWERABLE: Wellbore {wb} does not exist in the Equinor Volve field database (`{tbl}`)."
            )
            candidates.append(SQLSeedCandidate(f"trap_wb_{wb}_{idx}", "trap", True, False, q, think, refusal))

    unrecorded_sensors = [
        ("H2S sour gas concentration in ppm (`AVG_H2S_PPM`)", "H2S gas composition is not recorded in `daily_production`"),
        ("CO2 mole fraction (`CO2_MOLE_PCT`)", "fluid gas chromatography / CO2 mole fraction is absent from the Volve schema"),
        ("acoustic sand detector rate in g/s (`SAND_RATE_GPS`)", "sand production sensor measurements are not stored in `daily_production`"),
        ("ESP downhole motor current in amps (`ESP_MOTOR_AMPS`)", "electrical submersible pump telemetry is not present in any Volve DuckDB table"),
        ("drilling mud resistivity in ohm-m (`MUD_RESISTIVITY`)", "mud resistivity is not available in `drilling_activities`"),
        ("LWD gamma-ray log reading in API units (`GAMMA_RAY_API`)", "petrophysical wireline/LWD curves are not stored in `drilling_activities`"),
        ("rig daily diesel fuel burn in liters (`RIG_DIESEL_LITERS`)", "vessel/rig fuel consumption is not tracked in the Volve database"),
        ("daily rig spread cost in USD (`DAILY_RIG_COST_USD`)", "financial AFE / dayrate costs are not included in any Volve table"),
        ("Norwegian CO2 tax liability in NOK (`CO2_TAX_NOK`)", "fiscal/tax records do not exist in `daily_production` or `npt_events`"),
        ("proppant mass pumped in metric tons (`PROPPANT_TONNES`)", "hydraulic fracturing proppant tables are not present in the Volve schema"),
        ("gas-lift annulus injection rate (`BORE_GL_VOL`)", "`daily_production` tracks `BORE_OIL_VOL`, `BORE_GAS_VOL`, `BORE_WAT_VOL`, and `BORE_WI_VOL`, not gas-lift volume"),
        ("separator emulsion viscosity in cP (`EMULSION_VISC_CP`)", "topside separator fluid rheology is not recorded in `daily_production`"),
        ("4D seismic acoustic impedance delta (`SEISMIC_IMPEDANCE`)", "geophysical 4D seismic attributes are not part of the Volve SQL database"),
        ("rotary table torque in kNm (`AVG_TORQUE_KNM`)", "real-time surface WITS drilling mechanics sensors like torque/WOB are not columns in `drilling_activities`"),
    ]
    real_wells = ["15/9-F-12", "15/9-F-14", "15/9-F-11", "15/9-F-1 C", "15/9-F-15 D", "15/9-F-4"]

    for s_idx, (sensor_desc, reason_tail) in enumerate(unrecorded_sensors):
        for w_idx, wb in enumerate(real_wells):
            q = f"What was the average {sensor_desc} for Volve wellbore {wb}?"
            think = (
                f"1. Inspect the schema of `daily_production`, `drilling_activities`, and `npt_events`.\n"
                f"2. While `{wb}` is a valid Volve wellbore, {reason_tail}.\n"
                f"3. Refuse cleanly instead of fabricating non-existent columns."
            )
            refusal = f"UNANSWERABLE: Cannot compute {sensor_desc} for {wb} because {reason_tail}."
            candidates.append(
                SQLSeedCandidate(f"trap_sens_{s_idx}_{w_idx}", "trap", True, False, q, think, refusal)
            )

    rng.shuffle(candidates)
    return candidates


def collect_verified_sql_pool(
    db_path: Path = DEFAULT_DB_PATH,
    seed: int = 42,
) -> dict[str, list[dict[str, Any]]]:
    """Mine, execute, and verify all SQL + Trap candidates against `volve.duckdb`."""
    rng = random.Random(seed)
    conn = duckdb.connect(str(db_path), read_only=True)
    try:
        raw_by_tier = {
            "easy": mine_easy_candidates(conn, rng),
            "medium": mine_medium_candidates(conn, rng),
            "hard": mine_hard_candidates(conn, rng),
            "trap": mine_trap_candidates(rng),
        }
    finally:
        conn.close()

    verified_by_tier: dict[str, list[dict[str, Any]]] = {
        "easy": [],
        "medium": [],
        "hard": [],
        "trap": [],
    }
    seen_questions: set[str] = set()

    for tier, cand_list in raw_by_tier.items():
        rng.shuffle(cand_list)
        for cand in cand_list:
            q_key = cand.question.strip().lower()
            if q_key in seen_questions:
                continue

            if cand.is_trap:
                seen_questions.add(q_key)
                verified_by_tier[tier].append(
                    {
                        "uid": cand.uid,
                        "difficulty": tier,
                        "is_trap": True,
                        "order_sensitive": False,
                        "question": cand.question,
                        "verified_sql": None,
                        "assistant_completion": cand.render_assistant_completion(),
                        "ground_truth": [],
                    }
                )
                continue

            exec_res = execute_sandboxed_sql(cand.sql_or_refusal, db_path=db_path)
            if not exec_res.ok or not exec_res.rows:
                continue
            # Reject single-cell NULL aggregates
            if len(exec_res.rows) == 1 and len(exec_res.rows[0]) == 1 and exec_res.rows[0][0] is None:
                continue

            seen_questions.add(q_key)
            verified_by_tier[tier].append(
                {
                    "uid": cand.uid,
                    "difficulty": tier,
                    "is_trap": False,
                    "order_sensitive": cand.order_sensitive,
                    "question": cand.question,
                    "verified_sql": cand.sql_or_refusal,
                    "assistant_completion": cand.render_assistant_completion(),
                    "ground_truth": [list(r) for r in exec_res.rows],
                }
            )

    return verified_by_tier
