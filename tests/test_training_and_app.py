"""Tests for Phase 2/3 Training Loaders, Colab Notebook, and Phase 4 FastAPI Offline Demo."""

from __future__ import annotations

import json
from pathlib import Path

from datasets import Dataset
from fastapi.testclient import TestClient

from app.server import PRESETS, app
from src.train_grpo import (
    get_modular_reward_funcs,
    load_rlvr_prompts_for_trl,
    parse_args as parse_grpo_args,
)
from src.train_sft import (
    filter_supported_kwargs,
    format_conversations_for_tokenizer,
    load_sft_conversations,
    parse_args as parse_sft_args,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _DummyTokenizer:
    def apply_chat_template(
        self,
        messages: list[dict[str, str]],
        tokenize: bool = False,
        add_generation_prompt: bool = False,
        enable_thinking: bool = True,
    ) -> str:
        return "\n".join(f"<{m['role']}>{m['content']}</{m['role']}>" for m in messages)


def test_sft_loader_and_config_parsing() -> None:
    args = parse_sft_args(["--epochs", "2", "--lora-r", "32", "--lora-alpha", "64"])
    assert args.lora_r == 32
    assert args.lora_alpha == 64
    assert args.epochs == 2.0

    rows = load_sft_conversations(args.train_file, max_samples=15)
    assert len(rows) == 15
    formatted = format_conversations_for_tokenizer(rows, _DummyTokenizer())
    ds = Dataset.from_list(formatted)
    assert len(ds) == 15
    assert "<assistant><think>" in ds[0]["text"]

    def _sample_fn(a: int, b: int = 2) -> int:
        return a + b

    assert filter_supported_kwargs(_sample_fn, {"a": 1, "b": 3, "unsupported": 99}) == {"a": 1, "b": 3}


def test_grpo_arrow_dataset_and_modular_rewards() -> None:
    args = parse_grpo_args(["--smoke-test", "--num-generations", "8", "--export-gguf"])
    assert args.smoke_test is True
    assert args.num_generations == 8
    assert args.beta == 0.0
    assert args.export_gguf is True

    # Ensure all 900 mixed SQL + Trap + NPT JSON prompts load into PyArrow Dataset cleanly
    rl_rows = load_rlvr_prompts_for_trl(args.train_file)
    assert len(rl_rows) == 900
    ds = Dataset.from_list(rl_rows)
    assert len(ds) == 900

    funcs = get_modular_reward_funcs()
    assert len(funcs) == 4


def test_colab_notebook_structure() -> None:
    nb_path = PROJECT_ROOT / "notebooks" / "colab_runner.ipynb"
    assert nb_path.exists()
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    assert nb["nbformat"] == 4
    full_source = "\n".join("".join(c.get("source", [])) for c in nb["cells"])
    assert "src.train_sft" in full_source
    assert "src.train_grpo" in full_source
    assert "--export-gguf" in full_source
    assert "--compare" in full_source


def test_offline_demo_fastapi_endpoints_and_side_by_side_presets() -> None:
    client = TestClient(app)

    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert "Rig Downtime Detective" in index_resp.text

    for logo_idx in range(1, 5):
        logo_resp = client.get(f"/static/logos/logo-{logo_idx}.svg")
        assert logo_resp.status_code == 200
        assert "<svg" in logo_resp.text

    status_resp = client.get("/api/status")
    assert status_resp.status_code == 200
    st = status_resp.json()
    assert st["db_ready"] is True
    assert st["tables"]["daily_production"] == 15634

    ddr_resp = client.get("/api/ddr-samples?limit=5")
    assert ddr_resp.status_code == 200
    assert len(ddr_resp.json()["samples"]) == 5

    # Test every showcase preset in Base vs. GRPO Side-by-Side mode
    for preset in PRESETS:
        run_resp = client.post(
            "/api/run",
            json={
                "task_type": preset["task_type"],
                "user_input": preset["input"],
                "is_trap": preset["is_trap"],
                "compare_base": True,
                "inference_mode": "showcase",
                "preset_id": preset["id"],
            },
        )
        assert run_resp.status_code == 200, f"Preset {preset['id']} failed: {run_resp.text}"
        payload = run_resp.json()
        assert payload["grpo"]["verified"] is True, f"GRPO failed on {preset['id']}: {payload['grpo']}"
        assert len(payload["grpo"]["followups"]) == 3
        assert len(payload["grpo"]["plain_summary"]) > 10
        # Base showcase demonstrates failure modes (0 rows on unnormalized join, unprotected div, trap SQL guess, bad JSON)
        if preset["id"] != "oil_vs_npt_by_well":
            assert payload["base"]["verified"] is False
        else:
            # Fan-out inflation demonstration: compare GRPO true F-12 oil (~4.58M Sm3) vs Base inflated fan-out (>1B Sm3)
            grpo_f12 = payload["grpo"]["rows"][0][1]
            base_f12 = payload["base"]["rows"][0][1]
            assert grpo_f12 < 5_000_000
            assert base_f12 > 500_000_000

        if not preset["is_trap"]:
            assert payload["grpo"]["chart"] is not None

    # Direct read-only SQL sandbox check
    ok_sql = client.post(
        "/api/sql",
        json={"sql": "SELECT wellbore, COUNT(*) AS days FROM daily_production GROUP BY 1 ORDER BY 1;"},
    )
    assert ok_sql.status_code == 200
    assert ok_sql.json()["ok"] is True
    assert len(ok_sql.json()["rows"]) == 7

    bad_sql = client.post("/api/sql", json={"sql": "DROP TABLE daily_production;"})
    assert bad_sql.status_code == 200
    assert bad_sql.json()["ok"] is False
