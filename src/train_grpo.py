"""Phase 3 & 4 — Stage 2 Unsloth + TRL GRPO (RLVR) & Q4_K_M GGUF Exporter.

Loads the Stage 1 SFT checkpoint (`checkpoints/volve-detective-4b-sft/merged_16bit` or HF repo)
into Unsloth + vLLM (`fast_inference=True`, `beta=0.0` so no reference model eats VRAM).
Samples G=8 (Colab L4 24GB) or G=16 (Colab A100) completions per prompt and grades each
inside our read-only DuckDB & Pydantic sandbox (`src/rewards.py`):
  - format_reward_func       (+0.5)
  - execution_reward_func    (+0.5)
  - exact_match_reward_func  (+2.0, ±1% float tolerance)
  - hygiene_reward_func      (+0.25 / -0.25)

Also supports `--export-gguf` (`q4_k_m`, ~2.5 GB) for completely offline Phase 4 laptop demos.

Usage:
    # 100-step L4 smoke test (~3 CU)
    python -m src.train_grpo --smoke-test --num-generations 8

    # Full A100 RLVR run + Q4_K_M GGUF export
    python -m src.train_grpo \
        --model-name checkpoints/volve-detective-4b-sft/merged_16bit \
        --num-generations 16 \
        --max-steps 800 \
        --export-gguf \
        --push-to-hub \
        --hub-model-id your-username/volve-detective-4b-grpo
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path
from typing import Any

from src.rewards import (
    DEFAULT_DB_PATH,
    exact_match_reward_func,
    execution_reward_func,
    format_reward_func,
    hygiene_reward_func,
)
from src.train_sft import TARGET_LORA_MODULES, filter_supported_kwargs

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RLVR_DATA = PROJECT_ROOT / "data" / "processed" / "rlvr_train.jsonl"
DEFAULT_SFT_MERGED = PROJECT_ROOT / "checkpoints" / "volve-detective-4b-sft" / "merged_16bit"
DEFAULT_GRPO_OUTPUT = PROJECT_ROOT / "checkpoints" / "volve-detective-4b-grpo"


def load_rlvr_prompts_for_trl(
    jsonl_path: Path,
    max_samples: int | None = None,
) -> list[dict[str, Any]]:
    """Load `rlvr_train.jsonl` with uniform Arrow-safe JSON string `ground_truth`.

    Serializing `ground_truth` to a JSON string avoids PyArrow mixed struct/list errors
    across SQL tables and NPT JSON dictionaries while `src/rewards.py` parses it seamlessly.
    """
    if not jsonl_path.exists():
        raise FileNotFoundError(
            f"RLVR dataset not found at {jsonl_path}. Run `python data/generate_sft_rl_data.py` first."
        )
    rows: list[dict[str, Any]] = []
    with jsonl_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            rows.append(
                {
                    "uid": str(obj.get("uid", "")),
                    "prompt": obj["prompt"],
                    "task_type": str(obj.get("task_type", "sql")),
                    "difficulty": str(obj.get("difficulty", "medium")),
                    "is_trap": bool(obj.get("is_trap", False)),
                    "order_sensitive": bool(obj.get("order_sensitive", False)),
                    "ground_truth": json.dumps(obj.get("ground_truth")),
                }
            )
    if max_samples is not None and max_samples > 0:
        return rows[:max_samples]
    return rows


def get_modular_reward_funcs() -> list[Any]:
    """Return the 4 modular RLVR reward functions so W&B logs each component separately."""
    return [
        format_reward_func,
        execution_reward_func,
        exact_match_reward_func,
        hygiene_reward_func,
    ]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Stage 2 Unsloth + TRL GRPO with DuckDB RLVR.")
    parser.add_argument(
        "--model-name",
        type=str,
        default=str(DEFAULT_SFT_MERGED),
        help="Path or HF repo ID of Stage 1 SFT merged checkpoint (fallback: Qwen/Qwen3-4B).",
    )
    parser.add_argument("--train-file", type=Path, default=DEFAULT_RLVR_DATA)
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_GRPO_OUTPUT)
    parser.add_argument("--max-seq-length", type=int, default=3072)
    parser.add_argument("--max-prompt-length", type=int, default=1792)
    parser.add_argument("--max-completion-length", type=int, default=1024)
    parser.add_argument("--load-in-4bit", action="store_true", default=True)
    parser.add_argument("--no-4bit", dest="load_in_4bit", action="store_false")
    parser.add_argument("--fast-inference", action="store_true", default=True)
    parser.add_argument("--no-fast-inference", dest="fast_inference", action="store_false")
    parser.add_argument("--gpu-memory-utilization", type=float, default=0.6)
    parser.add_argument("--lora-r", type=int, default=32)
    parser.add_argument("--lora-alpha", type=int, default=64)
    parser.add_argument(
        "--num-generations",
        type=int,
        default=8,
        help="Group size G per prompt: use 8 for Colab L4 (24GB) or 16 for Colab A100 (40/80GB).",
    )
    parser.add_argument("--batch-size", type=int, default=1)
    parser.add_argument("--grad-accum", type=int, default=4)
    parser.add_argument("--learning-rate", type=float, default=5e-6)
    parser.add_argument("--beta", type=float, default=0.0, help="KL penalty (0.0 disables reference model VRAM).")
    parser.add_argument("--max-steps", type=int, default=800)
    parser.add_argument("--save-steps", type=int, default=100)
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Run a 100-step L4 smoke test (~3 CU) to verify W&B reward & length stability.",
    )
    parser.add_argument("--max-samples", type=int, default=None)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--report-to", type=str, default="wandb", choices=["wandb", "none"])
    parser.add_argument("--export-gguf", action="store_true", help="Export Q4_K_M GGUF (~2.5 GB) after RL.")
    parser.add_argument("--gguf-quant", type=str, default="q4_k_m")
    parser.add_argument(
        "--drive-save-dir",
        type=Path,
        default=None,
        help="Optional mounted Google Drive directory to immediately copy exported .gguf files into.",
    )
    parser.add_argument("--push-to-hub", action="store_true")
    parser.add_argument("--hub-model-id", type=str, default=None, help="e.g. username/volve-detective-4b-grpo")
    return parser.parse_args(argv)


def run_grpo(args: argparse.Namespace) -> None:
    if not args.db_path.exists():
        raise FileNotFoundError(
            f"Volve DuckDB not found at {args.db_path}. Run `python data/build_volve_db.py` before GRPO."
        )
    os.environ["VOLVE_DB_PATH"] = str(args.db_path.resolve())

    # Unsloth must be imported prior to trl/transformers to enable vLLM GRPO fast generation
    import unsloth  # noqa: F401  # type: ignore[import-not-found]
    from datasets import Dataset
    from trl import GRPOConfig, GRPOTrainer  # type: ignore[import-not-found]
    from unsloth import FastLanguageModel, is_bfloat16_supported  # type: ignore[import-not-found]

    max_steps = 100 if args.smoke_test else args.max_steps
    model_source = args.model_name
    if model_source == str(DEFAULT_SFT_MERGED) and not Path(model_source).exists():
        print(f"[Stage 2 GRPO] Local SFT checkpoint {model_source} not found; falling back to Qwen/Qwen3-4B.")
        model_source = "Qwen/Qwen3-4B"

    rows = load_rlvr_prompts_for_trl(args.train_file, max_samples=args.max_samples)
    train_dataset = Dataset.from_list(rows)
    print(
        f"[Stage 2 GRPO] Loaded {len(train_dataset)} RLVR prompts | "
        f"model={model_source} | G={args.num_generations} | max_steps={max_steps} | beta={args.beta}"
    )

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=model_source,
        max_seq_length=args.max_seq_length,
        load_in_4bit=args.load_in_4bit,
        fast_inference=args.fast_inference,
        max_lora_rank=args.lora_r,
        gpu_memory_utilization=args.gpu_memory_utilization,
    )

    model = FastLanguageModel.get_peft_model(
        model,
        r=args.lora_r,
        target_modules=TARGET_LORA_MODULES,
        lora_alpha=args.lora_alpha,
        lora_dropout=0.0,
        bias="none",
        use_gradient_checkpointing="unsloth",
        random_state=args.seed,
    )

    bf16_ok = bool(is_bfloat16_supported())
    args.output_dir.mkdir(parents=True, exist_ok=True)

    # Ensure per_device_train_batch_size * grad_accum is compatible with TRL num_generations requirements
    eff_batch = max(args.batch_size, 1)
    grpo_cfg_kwargs = {
        "output_dir": str(args.output_dir),
        "learning_rate": args.learning_rate,
        "adam_beta1": 0.9,
        "adam_beta2": 0.99,
        "weight_decay": 0.1,
        "warmup_ratio": 0.05,
        "lr_scheduler_type": "cosine",
        "optim": "adamw_8bit",
        "logging_steps": 1,
        "bf16": bf16_ok,
        "fp16": not bf16_ok,
        "per_device_train_batch_size": eff_batch,
        "gradient_accumulation_steps": args.grad_accum,
        "num_generations": args.num_generations,
        "max_prompt_length": args.max_prompt_length,
        "max_completion_length": args.max_completion_length,
        "max_steps": max_steps,
        "save_steps": args.save_steps,
        "max_grad_norm": 0.1,
        "beta": args.beta,
        "use_vllm": args.fast_inference,
        "seed": args.seed,
        "report_to": args.report_to,
        "push_to_hub": bool(args.push_to_hub and args.hub_model_id),
        "hub_model_id": args.hub_model_id,
    }
    training_args = GRPOConfig(**filter_supported_kwargs(GRPOConfig.__init__, grpo_cfg_kwargs))

    trainer_kwargs = {
        "model": model,
        "tokenizer": tokenizer,
        "processing_class": tokenizer,
        "reward_funcs": get_modular_reward_funcs(),
        "args": training_args,
        "train_dataset": train_dataset,
    }
    if args.drive_save_dir is not None:
        from transformers import TrainerCallback  # type: ignore[import-not-found]

        class _DriveLoRACheckpointCallback(TrainerCallback):
            """Keep only the newest ~130 MB LoRA checkpoint synced to Google Drive mid-run."""

            def on_save(self, cb_args: Any, state: Any, control: Any, **kwargs: Any) -> None:
                ckpt_src = Path(cb_args.output_dir) / f"checkpoint-{state.global_step}"
                if ckpt_src.is_dir() and args.drive_save_dir is not None:
                    dest = args.drive_save_dir / "latest_grpo_checkpoint"
                    tmp_dest = args.drive_save_dir / "latest_grpo_checkpoint_tmp"
                    try:
                        if tmp_dest.exists():
                            shutil.rmtree(tmp_dest)
                        shutil.copytree(ckpt_src, tmp_dest)
                        if dest.exists():
                            shutil.rmtree(dest)
                        tmp_dest.rename(dest)
                        print(f"[Google Drive Backup] Synced step {state.global_step} checkpoint -> {dest}")
                    except Exception as exc:
                        print(f"[Google Drive Backup] Mid-run checkpoint sync warning: {exc}")

        trainer_kwargs["callbacks"] = [_DriveLoRACheckpointCallback()]

    trainer = GRPOTrainer(**filter_supported_kwargs(GRPOTrainer.__init__, trainer_kwargs))

    print("[Stage 2 GRPO] Launching RLVR training with live DuckDB execution verification...")
    trainer.train()

    lora_dir = args.output_dir / "lora_adapter"
    model.save_pretrained(str(lora_dir))
    tokenizer.save_pretrained(str(lora_dir))
    print(f"[Stage 2 GRPO] Saved RLVR LoRA adapter -> {lora_dir}")

    merged_dir = args.output_dir / "merged_16bit"
    model.save_pretrained_merged(str(merged_dir), tokenizer, save_method="merged_16bit")
    print(f"[Stage 2 GRPO] Saved merged 16-bit checkpoint -> {merged_dir}")

    hf_token = os.environ.get("HF_TOKEN")
    if args.push_to_hub and args.hub_model_id:
        print(f"[Stage 2 GRPO] Pushing merged GRPO checkpoint -> {args.hub_model_id}")
        model.push_to_hub_merged(
            args.hub_model_id,
            tokenizer,
            save_method="merged_16bit",
            token=hf_token,
        )

    if args.export_gguf:
        gguf_dir = args.output_dir / f"gguf_{args.gguf_quant}"
        print(f"[Phase 4 GGUF] Exporting {args.gguf_quant} GGUF (~2.5 GB) -> {gguf_dir}...")
        model.save_pretrained_gguf(
            str(gguf_dir),
            tokenizer,
            quantization_method=args.gguf_quant,
        )

        # Locate all generated .gguf files across Unsloth candidate output locations
        search_roots = [
            gguf_dir,
            Path(f"{gguf_dir}_gguf"),
            args.output_dir,
            Path.cwd(),
        ]
        found_ggufs: list[Path] = []
        seen_paths: set[Path] = set()
        for root in search_roots:
            if root.exists():
                for cand in root.glob("*.gguf"):
                    resolved = cand.resolve()
                    if resolved not in seen_paths:
                        seen_paths.add(resolved)
                        found_ggufs.append(resolved)

        print(f"[Phase 4 GGUF] Discovered {len(found_ggufs)} GGUF file(s): {[str(p) for p in found_ggufs]}")

        if args.drive_save_dir is not None:
            args.drive_save_dir.mkdir(parents=True, exist_ok=True)
            if found_ggufs:
                for gguf_file in found_ggufs:
                    target_name = f"volve-detective-4b-grpo-{args.gguf_quant.upper()}_{gguf_file.name}"
                    dest = args.drive_save_dir / target_name
                    print(f"[Google Drive Backup] Copying {gguf_file} -> {dest} ...")
                    shutil.copy2(gguf_file, dest)
                    print(f"[Google Drive Backup] Saved {dest} ({dest.stat().st_size / (1024**3):.2f} GB)")
            else:
                # Fallback: preserve LoRA adapter (~130 MB) to Drive so weights are never lost
                lora_backup = args.drive_save_dir / "grpo_lora_adapter_backup"
                if lora_backup.exists():
                    shutil.rmtree(lora_backup)
                shutil.copytree(lora_dir, lora_backup)
                print(f"[Google Drive Backup] Warning: no .gguf found; backed up LoRA adapter -> {lora_backup}")

            # Always back up the compact GRPO LoRA adapter (~130 MB) to Drive as well
            lora_dest = args.drive_save_dir / "volve-detective-4b-grpo-lora"
            if lora_dest.exists():
                shutil.rmtree(lora_dest)
            shutil.copytree(lora_dir, lora_dest)
            print(f"[Google Drive Backup] Backed up GRPO LoRA adapter -> {lora_dest}")

        if args.push_to_hub and args.hub_model_id:
            gguf_hub_id = f"{args.hub_model_id}-GGUF"
            print(f"[Phase 4 GGUF] Uploading GGUF artifact -> {gguf_hub_id}")
            model.push_to_hub_gguf(
                gguf_hub_id,
                tokenizer,
                quantization_method=[args.gguf_quant],
                token=hf_token,
            )


if __name__ == "__main__":
    run_grpo(parse_args())
