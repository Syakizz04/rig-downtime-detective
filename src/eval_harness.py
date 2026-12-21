"""Automated Benchmark & Money-Table Harness across Base / SFT / GRPO / Local GGUF.

Evaluates `data/processed/holdout_eval.jsonl` (150 stratified Volve questions) and logs:
- SQL Syntax Validity (%)
- Execution Accuracy / EX (%) — overall + Easy / Medium / Hard Join EX
- DDR -> NPT JSON Schema Validity (%) & Category F1
- Trap-Question Refusal Accuracy (%)
- Local / GPU Inference Speed (tok/s)

Supports 4 backends:
- `oracle`: Verifies ground-truth reference completions (sanity check -> 100% ceiling)
- `openai`: OpenAI-compatible server (Ollama GGUF, llama.cpp server, vLLM server, OpenRouter)
- `unsloth` / `transformers`: Hugging Face / Unsloth local GPU model or LoRA adapter (Colab L4/A100)
- `vllm`: In-process `vllm.LLM` fast batch inference (Colab L4/A100)
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from src.rewards import DEFAULT_DB_PATH, RewardBreakdown, grade_completion

console = Console()

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_HOLDOUT_PATH = PROJECT_ROOT / "data" / "processed" / "holdout_eval.jsonl"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "outputs"


def load_eval_dataset(path: Path, limit: int | None = None) -> list[dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(
            f"Evaluation dataset not found at {path}. Run `uv run python data/generate_sft_rl_data.py` first."
        )
    items: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    if limit is not None and limit > 0:
        return items[:limit]
    return items


def _estimate_tokens(text: str) -> int:
    # ~4 chars per token fallback when backend does not report exact completion_tokens
    return max(1, round(len(text) / 4.0))


def generate_oracle(items: list[dict[str, Any]]) -> tuple[list[str], float, int]:
    t0 = time.perf_counter()
    completions = [str(item.get("reference_completion", "")) for item in items]
    elapsed = max(1e-6, time.perf_counter() - t0)
    total_tokens = sum(_estimate_tokens(c) for c in completions)
    return completions, elapsed, total_tokens


def generate_openai_compatible(
    items: list[dict[str, Any]],
    model: str,
    base_url: str,
    api_key: str,
    max_tokens: int = 1024,
    temperature: float = 0.0,
    concurrency: int = 8,
) -> tuple[list[str], float, int]:
    from openai import OpenAI

    client = OpenAI(base_url=base_url, api_key=api_key)

    def _call_one(idx_and_item: tuple[int, dict[str, Any]]) -> tuple[int, str, int]:
        idx, item = idx_and_item
        prompt_msgs = item["prompt"]
        resp = client.chat.completions.create(
            model=model,
            messages=prompt_msgs,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        msg = resp.choices[0].message
        text = msg.content or ""
        # Reattach `<think>` if an OpenAI-compatible server (e.g. newer llama-server) split reasoning_content
        reasoning = getattr(msg, "reasoning_content", None) or (
            (msg.model_extra or {}).get("reasoning_content") if hasattr(msg, "model_extra") else None
        )
        if reasoning and "<think>" not in text:
            text = f"<think>\n{str(reasoning).strip()}\n</think>\n{text.lstrip()}"
        toks = (
            resp.usage.completion_tokens
            if (resp.usage and resp.usage.completion_tokens)
            else _estimate_tokens(text)
        )
        return idx, text, int(toks)

    completions = [""] * len(items)
    total_tokens = 0
    t0 = time.perf_counter()

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        futures = [pool.submit(_call_one, (i, it)) for i, it in enumerate(items)]
        for done_cnt, fut in enumerate(concurrent.futures.as_completed(futures), start=1):
            idx, text, toks = fut.result()
            completions[idx] = text
            total_tokens += toks
            if done_cnt % 15 == 0 or done_cnt == len(items):
                console.print(f"[dim]Completed {done_cnt}/{len(items)} generations...[/dim]")

    elapsed = max(1e-6, time.perf_counter() - t0)
    return completions, elapsed, total_tokens


def generate_vllm(
    items: list[dict[str, Any]],
    model_name_or_path: str,
    max_tokens: int = 1024,
    temperature: float = 0.0,
) -> tuple[list[str], float, int]:
    from vllm import LLM, SamplingParams  # type: ignore[import-not-found]

    llm = LLM(model=model_name_or_path, max_model_len=4096, gpu_memory_utilization=0.85)
    sampling_params = SamplingParams(temperature=temperature, max_tokens=max_tokens)
    conversations = [it["prompt"] for it in items]

    t0 = time.perf_counter()
    outputs = llm.chat(messages=conversations, sampling_params=sampling_params)
    elapsed = max(1e-6, time.perf_counter() - t0)

    completions: list[str] = []
    total_tokens = 0
    for out in outputs:
        cand = out.outputs[0]
        completions.append(cand.text)
        total_tokens += len(cand.token_ids)
    return completions, elapsed, total_tokens


def generate_transformers_or_unsloth(
    items: list[dict[str, Any]],
    model_name_or_path: str,
    use_unsloth: bool = False,
    max_tokens: int = 1024,
    temperature: float = 0.0,
) -> tuple[list[str], float, int]:
    import torch  # type: ignore[import-not-found]

    if use_unsloth:
        from unsloth import FastLanguageModel  # type: ignore[import-not-found]

        model, tokenizer = FastLanguageModel.from_pretrained(
            model_name=model_name_or_path,
            max_seq_length=4096,
            load_in_4bit=True,
        )
        FastLanguageModel.for_inference(model)
    else:
        from transformers import AutoModelForCausalLM, AutoTokenizer  # type: ignore[import-not-found]

        tokenizer = AutoTokenizer.from_pretrained(model_name_or_path)
        model = AutoModelForCausalLM.from_pretrained(
            model_name_or_path,
            torch_dtype="auto",
            device_map="auto",
        )
        model.eval()

    completions: list[str] = []
    total_tokens = 0
    t0 = time.perf_counter()

    for idx, item in enumerate(items, start=1):
        rendered = tokenizer.apply_chat_template(
            item["prompt"],
            tokenize=False,
            add_generation_prompt=True,
        )
        inputs = tokenizer(rendered, return_tensors="pt").to(model.device)
        prompt_len = inputs["input_ids"].shape[1]

        with torch.no_grad():
            gen_ids = model.generate(
                **inputs,
                max_new_tokens=max_tokens,
                do_sample=(temperature > 0.0),
                temperature=temperature if temperature > 0.0 else None,
                pad_token_id=tokenizer.eos_token_id,
            )
        new_tokens = gen_ids[0][prompt_len:]
        total_tokens += int(new_tokens.shape[0])
        completions.append(tokenizer.decode(new_tokens, skip_special_tokens=True))
        if idx % 10 == 0 or idx == len(items):
            console.print(f"[dim]Evaluated {idx}/{len(items)} examples...[/dim]")

    elapsed = max(1e-6, time.perf_counter() - t0)
    return completions, elapsed, total_tokens


def _pct(num: int, den: int) -> float:
    return round(100.0 * num / den, 2) if den > 0 else 0.0


def score_predictions(
    items: list[dict[str, Any]],
    completions: list[str],
    db_path: Path,
    elapsed_seconds: float,
    total_tokens: int,
    run_name: str,
    model_label: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Grade all completions deterministically and aggregate blueprint + Money Table metrics."""
    records: list[dict[str, Any]] = []

    ans_sql_total = 0
    ans_sql_syntax_ok = 0
    ans_sql_exec_ok = 0
    ans_sql_ex_ok = 0

    tier_totals = {"easy": 0, "medium": 0, "hard": 0}
    tier_ex_ok = {"easy": 0, "medium": 0, "hard": 0}

    trap_total = 0
    trap_refused_ok = 0

    npt_total = 0
    npt_schema_ok = 0
    npt_exact_ok = 0
    npt_f1_sum = 0.0

    reward_sums = {
        "total": 0.0,
        "format": 0.0,
        "execution": 0.0,
        "exact_match": 0.0,
        "hygiene": 0.0,
    }

    for item, comp in zip(items, completions):
        task_type = item.get("task_type", "sql")
        is_trap = bool(item.get("is_trap", False))
        difficulty = str(item.get("difficulty", "medium")).lower()
        order_sensitive = bool(item.get("order_sensitive", False))

        b: RewardBreakdown = grade_completion(
            completion=comp,
            ground_truth=item.get("ground_truth"),
            task_type=task_type,
            is_trap=is_trap,
            order_sensitive=order_sensitive,
            db_path=db_path,
        )

        reward_sums["total"] += b.total_reward
        reward_sums["format"] += b.format_reward
        reward_sums["execution"] += b.execution_reward
        reward_sums["exact_match"] += b.exact_match_reward
        reward_sums["hygiene"] += b.hygiene_reward

        if task_type == "npt_json":
            npt_total += 1
            if b.format_valid and b.execution_valid:
                npt_schema_ok += 1
            if b.exact_match:
                npt_exact_ok += 1
            npt_f1_sum += b.npt_category_f1
        elif is_trap:
            trap_total += 1
            if b.trap_refused:
                trap_refused_ok += 1
        else:
            ans_sql_total += 1
            if b.syntax_valid:
                ans_sql_syntax_ok += 1
            if b.execution_valid:
                ans_sql_exec_ok += 1
            if b.exact_match:
                ans_sql_ex_ok += 1
            if difficulty in tier_totals:
                tier_totals[difficulty] += 1
                if b.exact_match:
                    tier_ex_ok[difficulty] += 1

        records.append(
            {
                "uid": item.get("uid"),
                "task_type": task_type,
                "difficulty": difficulty,
                "is_trap": is_trap,
                "question": item.get("question") or item["prompt"][-1]["content"][:240],
                "completion": comp,
                "extracted_sql": b.extracted_sql,
                "extracted_json": b.extracted_json,
                "format_valid": b.format_valid,
                "syntax_valid": b.syntax_valid,
                "execution_valid": b.execution_valid,
                "exact_match": b.exact_match,
                "trap_refused": b.trap_refused,
                "npt_category_f1": b.npt_category_f1,
                "total_reward": b.total_reward,
                "error": b.error,
            }
        )

    n_all = max(1, len(items))
    tok_per_sec = round(total_tokens / max(1e-6, elapsed_seconds), 2)
    npt_mean_f1_pct = round(100.0 * (npt_f1_sum / npt_total), 2) if npt_total > 0 else 0.0

    summary = {
        "run_name": run_name,
        "model_stage": model_label,
        "num_examples": len(items),
        "counts": {
            "answerable_sql": ans_sql_total,
            "easy_sql": tier_totals["easy"],
            "medium_sql": tier_totals["medium"],
            "hard_join_sql": tier_totals["hard"],
            "trap_sql": trap_total,
            "npt_json": npt_total,
        },
        "metrics": {
            "sql_syntax_validity_pct": _pct(ans_sql_syntax_ok, ans_sql_total),
            "sql_safe_execution_pct": _pct(ans_sql_exec_ok, ans_sql_total),
            "execution_accuracy_ex_pct": _pct(ans_sql_ex_ok, ans_sql_total),
            "easy_ex_pct": _pct(tier_ex_ok["easy"], tier_totals["easy"]),
            "medium_ex_pct": _pct(tier_ex_ok["medium"], tier_totals["medium"]),
            "hard_join_ex_pct": _pct(tier_ex_ok["hard"], tier_totals["hard"]),
            "npt_json_schema_validity_pct": _pct(npt_schema_ok, npt_total),
            "npt_category_f1_pct": npt_mean_f1_pct,
            "npt_exact_match_pct": _pct(npt_exact_ok, npt_total),
            "trap_refusal_accuracy_pct": _pct(trap_refused_ok, trap_total),
            "mean_total_reward": round(reward_sums["total"] / n_all, 4),
            "mean_format_reward": round(reward_sums["format"] / n_all, 4),
            "mean_execution_reward": round(reward_sums["execution"] / n_all, 4),
            "mean_exact_match_reward": round(reward_sums["exact_match"] / n_all, 4),
            "mean_hygiene_reward": round(reward_sums["hygiene"] / n_all, 4),
        },
        "performance": {
            "elapsed_seconds": round(elapsed_seconds, 3),
            "total_tokens": total_tokens,
            "tokens_per_sec": tok_per_sec,
        },
    }
    return summary, records


def render_money_table_markdown(summaries: list[dict[str, Any]]) -> str:
    """Format one or more evaluation summaries into the Phase 4 GitHub Money Table."""
    lines = [
        "| Model Stage | SQL Syntax % | Execution Acc (EX) | Hard Join EX | DDR → NPT JSON F1 | Trap Refusal % | Speed (tok/s) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for s in summaries:
        m = s["metrics"]
        p = s["performance"]
        lines.append(
            f"| {s['model_stage']} | "
            f"{m['sql_syntax_validity_pct']:.1f}% | "
            f"{m['execution_accuracy_ex_pct']:.1f}% | "
            f"{m['hard_join_ex_pct']:.1f}% | "
            f"{m['npt_category_f1_pct']:.1f}% | "
            f"{m['trap_refusal_accuracy_pct']:.1f}% | "
            f"{p['tokens_per_sec']:.1f} |"
        )
    return "\n".join(lines) + "\n"


def print_summary_table(summary: dict[str, Any]) -> None:
    m = summary["metrics"]
    c = summary["counts"]
    p = summary["performance"]

    tbl = Table(title=f"Rig Downtime Detective Eval — {summary['model_stage']} (N={summary['num_examples']})")
    tbl.add_column("Metric", style="bold cyan")
    tbl.add_column("Score", justify="right", style="bold green")
    tbl.add_column("Slice Size", justify="right")

    tbl.add_row("SQL Syntax Validity (%)", f"{m['sql_syntax_validity_pct']:.2f}%", str(c["answerable_sql"]))
    tbl.add_row("SQL Safe Execution (%)", f"{m['sql_safe_execution_pct']:.2f}%", str(c["answerable_sql"]))
    tbl.add_row("Execution Accuracy — EX (%)", f"{m['execution_accuracy_ex_pct']:.2f}%", str(c["answerable_sql"]))
    tbl.add_row("  ├─ Easy SQL EX (%)", f"{m['easy_ex_pct']:.2f}%", str(c["easy_sql"]))
    tbl.add_row("  ├─ Medium Ratio SQL EX (%)", f"{m['medium_ex_pct']:.2f}%", str(c["medium_sql"]))
    tbl.add_row("  └─ Hard Multi-Table Join EX (%)", f"{m['hard_join_ex_pct']:.2f}%", str(c["hard_join_sql"]))
    tbl.add_row("DDR → NPT JSON Schema Valid (%)", f"{m['npt_json_schema_validity_pct']:.2f}%", str(c["npt_json"]))
    tbl.add_row("DDR → NPT JSON Category F1 (%)", f"{m['npt_category_f1_pct']:.2f}%", str(c["npt_json"]))
    tbl.add_row("Trap-Question Refusal Acc (%)", f"{m['trap_refusal_accuracy_pct']:.2f}%", str(c["trap_sql"]))
    tbl.add_row("Mean RLVR Total Reward (max 3.25)", f"{m['mean_total_reward']:.3f}", str(summary["num_examples"]))
    tbl.add_row("Throughput (tok/s)", f"{p['tokens_per_sec']:.1f} tok/s", f"{p['elapsed_seconds']:.2f}s")
    console.print(tbl)


def main() -> None:
    load_dotenv(PROJECT_ROOT / ".env")
    parser = argparse.ArgumentParser(description="Evaluate Base / SFT / GRPO models on Volve holdout benchmark.")
    parser.add_argument(
        "--backend",
        choices=["oracle", "openai", "vllm", "unsloth", "transformers"],
        default="oracle",
        help="Inference engine to run.",
    )
    parser.add_argument("--model", type=str, default="Qwen/Qwen3-4B", help="Model ID, HF repo, or local checkpoint.")
    parser.add_argument("--stage-label", type=str, default=None, help="Display label for the Money Table.")
    parser.add_argument("--run-name", type=str, default="oracle_sanity", help="Slug for saved output files.")
    parser.add_argument("--eval-file", type=Path, default=DEFAULT_HOLDOUT_PATH)
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--limit", type=int, default=None, help="Optional subset size for smoke tests.")
    parser.add_argument("--max-tokens", type=int, default=1024)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument(
        "--base-url",
        type=str,
        default=os.environ.get("OPENAI_BASE_URL", "http://localhost:11434/v1"),
        help="Base URL for --backend openai (e.g. Ollama http://localhost:11434/v1 or OpenRouter).",
    )
    parser.add_argument(
        "--api-key",
        type=str,
        default=os.environ.get("OPENAI_API_KEY", "ollama"),
    )
    parser.add_argument(
        "--compare",
        type=Path,
        nargs="*",
        default=None,
        help="Compile multiple existing summary JSON files into a combined Money Table.",
    )
    args = parser.parse_args()

    if args.compare:
        loaded = [json.loads(p.read_text(encoding="utf-8")) for p in args.compare]
        md = render_money_table_markdown(loaded)
        console.print("\n[bold cyan]Compiled Money Table:[/bold cyan]\n")
        console.print(md)
        out_md = args.output_dir / "money_table.md"
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(md, encoding="utf-8")
        console.print(f"[green]Saved compiled Money Table -> {out_md}[/green]")
        return

    items = load_eval_dataset(args.eval_file, limit=args.limit)
    stage_label = args.stage_label or (
        "Oracle Reference Ceiling" if args.backend == "oracle" else args.model
    )

    console.print(
        f"[cyan]Running Volve Holdout Evaluation: backend='{args.backend}', "
        f"model='{stage_label}', N={len(items)}[/cyan]"
    )

    if args.backend == "oracle":
        completions, elapsed, total_tokens = generate_oracle(items)
    elif args.backend == "openai":
        completions, elapsed, total_tokens = generate_openai_compatible(
            items=items,
            model=args.model,
            base_url=args.base_url,
            api_key=args.api_key or "EMPTY",
            max_tokens=args.max_tokens,
            temperature=args.temperature,
            concurrency=args.concurrency,
        )
    elif args.backend == "vllm":
        completions, elapsed, total_tokens = generate_vllm(
            items=items,
            model_name_or_path=args.model,
            max_tokens=args.max_tokens,
            temperature=args.temperature,
        )
    elif args.backend in {"unsloth", "transformers"}:
        completions, elapsed, total_tokens = generate_transformers_or_unsloth(
            items=items,
            model_name_or_path=args.model,
            use_unsloth=(args.backend == "unsloth"),
            max_tokens=args.max_tokens,
            temperature=args.temperature,
        )
    else:
        raise ValueError(f"Unsupported backend: {args.backend}")

    summary, records = score_predictions(
        items=items,
        completions=completions,
        db_path=args.db_path,
        elapsed_seconds=elapsed,
        total_tokens=total_tokens,
        run_name=args.run_name,
        model_label=stage_label,
    )

    print_summary_table(summary)
    money_md = render_money_table_markdown([summary])
    console.print("\n[bold yellow]Markdown Money-Table Row:[/bold yellow]")
    console.print(money_md)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = args.output_dir / f"eval_{args.run_name}_summary.json"
    preds_path = args.output_dir / f"eval_{args.run_name}_predictions.jsonl"
    md_path = args.output_dir / f"eval_{args.run_name}_table.md"

    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    md_path.write_text(money_md, encoding="utf-8")
    with preds_path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec) + "\n")

    console.print(f"[green]Saved summary -> {summary_path}[/green]")
    console.print(f"[green]Saved per-item predictions -> {preds_path}[/green]")


if __name__ == "__main__":
    main()
