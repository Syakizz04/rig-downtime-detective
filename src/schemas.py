"""Strict Pydantic schemas and prompt contracts for Rig Downtime Detective."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

NPTCategory = Literal[
    "stuck_pipe",
    "equipment_failure",
    "waiting_on_weather",
    "well_control",
    "circulation_loss",
    "normal_ops",
]

VALID_NPT_CATEGORIES: frozenset[str] = frozenset(
    {
        "stuck_pipe",
        "equipment_failure",
        "waiting_on_weather",
        "well_control",
        "circulation_loss",
        "normal_ops",
    }
)

VOLVE_TABLES: frozenset[str] = frozenset(
    {
        "daily_production",
        "drilling_activities",
        "npt_events",
    }
)


class NPTEventItem(BaseModel):
    """A single structured downtime or operational event extracted from a DDR."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    category: NPTCategory = Field(
        description="Standardized NPT category or 'normal_ops' if productive."
    )
    npt_hours: float = Field(
        ge=0.0,
        le=24.0,
        description="Duration of non-productive time in hours (0.0 for normal_ops).",
    )
    root_cause: str = Field(
        min_length=3,
        max_length=500,
        description="Concise engineering summary of the root cause or operation.",
    )

    @model_validator(mode="after")
    def validate_normal_ops_hours(self) -> NPTEventItem:
        if self.category == "normal_ops" and self.npt_hours > 0.0:
            raise ValueError("normal_ops events must have npt_hours == 0.0")
        return self


class DDRNPTExtraction(BaseModel):
    """Top-level JSON output contract for Task A (DDR -> NPT JSON extraction)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    wellbore: str = Field(
        min_length=3,
        max_length=64,
        description="Normalized Volve wellbore identifier (e.g. '15/9-F-12').",
    )
    event_date: str = Field(
        description="Report date in ISO YYYY-MM-DD format.",
    )
    has_npt: bool = Field(
        description="True if any non-productive downtime event occurred on this date.",
    )
    total_npt_hours: float = Field(
        ge=0.0,
        le=24.0,
        description="Total non-productive hours on this date (0.0 to 24.0).",
    )
    events: list[NPTEventItem] = Field(
        min_length=1,
        description="List of extracted NPT incidents (or a single normal_ops record if has_npt is False).",
    )

    @field_validator("event_date")
    @classmethod
    def validate_iso_date(cls, value: str) -> str:
        # Ensures strict YYYY-MM-DD formatting
        date.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def validate_consistency(self) -> DDRNPTExtraction:
        non_normal = [ev for ev in self.events if ev.category != "normal_ops"]
        computed_npt = round(sum(ev.npt_hours for ev in non_normal), 2)

        if self.has_npt and not non_normal:
            raise ValueError("has_npt is True, but no non-normal_ops events were listed.")
        if not self.has_npt and non_normal:
            raise ValueError("has_npt is False, but NPT events were listed.")
        if abs(self.total_npt_hours - computed_npt) > 0.15:
            raise ValueError(
                f"total_npt_hours ({self.total_npt_hours}) does not match sum of NPT events ({computed_npt})."
            )
        return self


SQL_SYSTEM_PROMPT = """You are Rig Downtime Detective, an expert North Sea petroleum & drilling data engineer.
Answer questions against Equinor's Volve DuckDB database (`daily_production`, `drilling_activities`, `npt_events`).

Rules:
1. Always reason step-by-step inside `<think>...</think>` first.
2. After `</think>`, output a single read-only DuckDB query fenced in ```sql ... ```.
3. Use `NULLIF(denominator, 0)` for all engineering ratios (water cut, GOR, rates) to prevent division-by-zero crashes.
4. If the question asks about a non-existent wellbore, table, or unrecorded sensor (unanswerable trap), do NOT output SQL; instead output `UNANSWERABLE: <brief engineering explanation>` after `</think>`."""

NPT_SYSTEM_PROMPT = """You are Rig Downtime Detective, an expert offshore drilling engineer.
Analyze the Daily Drilling Report (DDR) hourly activity log and extract structured Non-Productive Time (NPT) events.

Rules:
1. Always reason step-by-step inside `<think>...</think>` first.
2. After `</think>`, output a single valid JSON object fenced in ```json ... ``` matching the `DDRNPTExtraction` schema:
   - `wellbore`: normalized wellbore name (e.g., "15/9-F-12")
   - `event_date`: "YYYY-MM-DD"
   - `has_npt`: boolean
   - `total_npt_hours`: float (0.0 to 24.0)
   - `events`: list of `{ "category": "stuck_pipe" | "equipment_failure" | "waiting_on_weather" | "well_control" | "circulation_loss" | "normal_ops", "npt_hours": float, "root_cause": string }`."""
