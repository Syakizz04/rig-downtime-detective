"""Phase 2 — Stage 1 Unsloth QLoRA / LoRA Warm-Start SFT (`Qwen/Qwen3-4B`).

Trains on `data/processed/sft_train.jsonl` (650 verified examples: 300 DDR->NPT JSON,
320 Easy/Medium/Hard SQL, 30 Trap Refusals) for 2 epochs with `r=32, lora_alpha=64`
to lock in the `<think>...</think>` + fenced SQL/JSON/UNANSWERABLE output contract
and North Sea Volve O&G terminology prior to Stage 2 GRPO.

Usage (Colab L4 / A100):
    python -m src.train_sft \
        --model-name Qwen/Qwen3-4B \
        --output-dir checkpoints/volve-detective-4b-sft \
        --epochs 2 \
        --push-to-hub \
        --hub-model-id your-username/volve-detective-4b-sft
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SFT_DATA = PROJECT_ROOT / "data" / "processed" / "sft_train.jsonl"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "checkpoints" / "volve-detective-4b-sft"

TARGET_LORA_MODULES = [
    "q_proj",
    "k_proj",
    "v_proj",
    "o_proj",
    "gate_proj",
    "up_proj",
    "down_proj",
]


def filter_supported_kwargs(callable_obj: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    """Filter kwargs against callable's signature for cross-version TRL compatibility."""
    sig = inspect.signature(callable_obj)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        return kwargs
    return {k: v for k, v in kwargs.items() if k in sig.parameters}


def load_sft_conversations(jsonl_path: Path, max_samples: int | None = None) -> list[dict[str, Any]]:
    """Load `messages` arrays from `sft_train.jsonl`."""
    if not jsonl_path.exists():
        raise FileNotFoundError(
            f"SFT dataset not found at {jsonl_path}. Run `python data/generate_sft_rl_data.py` first."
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
                    "task_type": str(obj.get("task_type", "sql")),
                    "messages": obj["messages"],
                }
            )
    if max_samples is not None and max_samples > 0:
        return rows[:max_samples]
    return rows


def format_conversations_for_tokenizer(
    rows: list[dict[str, Any]],
    tokenizer: Any,
) -> list[dict[str, str]]:
    """Render chat `messages` into formatted training strings using the model's chat template."""
    rendered_rows: list[dict[str, str]] = []
    for row in rows:
        # Disable Qwen3 auto-injected empty thinking tags when assistant message already starts with <think>
        apply_kwargs: dict[str, Any] = {
            "tokenize": False,
            "add_generation_prompt": False,
        }
        sig = inspect.signature(tokenizer.apply_chat_template)
        if "enable_thinking" in sig.parameters:
            apply_kwargs["enable_thinking"] = True
        text = tokenizer.apply_chat_template(row["messages"], **apply_kwargs)
        rendered_rows.append({"uid": row["uid"], "text": text})
    return rendered_rows


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Stage 1 Unsloth LoRA/QLoRA SFT warm-start.")
    parser.add_argument("--model-name", type=str, default="Qwen/Qwen3-4B")
    parser.add_argument("--train-file", type=Path, default=DEFAULT_SFT_DATA)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--max-seq-length", type=int, default=3072)
    parser.add_argument("--load-in-4bit", action="store_true", default=True)
    parser.add_argument("--no-4bit", dest="load_in_4bit", action="store_false", help="Use 16-bit LoRA.")
    parser.add_argument("--lora-r", type=int, default=32)
    parser.add_argument("--lora-alpha", type=int, default=64)
    parser.add_argument("--epochs", type=float, default=2.0)
    parser.add_argument("--batch-size", type=int, default=2)
    parser.add_argument("--grad-accum", type=int, default=4)
    parser.add_argument("--learning-rate", type=float, default=2e-4)
    parser.add_argument("--warmup-ratio", type=float, default=0.06)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-samples", type=int, default=None)
    parser.add_argument("--report-to", type=str, default="wandb", choices=["wandb", "none"])
    parser.add_argument("--push-to-hub", action="store_true")
    parser.add_argument("--hub-model-id", type=str, default=None, help="e.g. username/volve-detective-4b-sft")
    parser.add_argument(
        "--save-merged-16bit",
        action="store_true",
        default=True,
        help="Export merged 16-bit weights so Stage 2 GRPO + vLLM can load directly.",
    )
    return parser.parse_args(argv)


def run_sft(args: argparse.Namespace) -> None:
    # Unsloth must be imported prior to transformers/trl so kernel patches register cleanly
    import unsloth  # noqa: F401  # type: ignore[import-not-found]
    from datasets import Dataset
    from trl import SFTConfig, SFTTrainer  # type: ignore[import-not-found]
    from unsloth import FastLanguageModel, is_bfloat16_supported  # type: ignore[import-not-found]

    raw_rows = load_sft_conversations(args.train_file, max_samples=args.max_samples)
    print(f"[Stage 1 SFT] Loaded {len(raw_rows)} verified training conversations from {args.train_file}")

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=args.model_name,
        max_seq_length=args.max_seq_length,
        dtype=None,
        load_in_4bit=args.load_in_4bit,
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

    formatted = format_conversations_for_tokenizer(raw_rows, tokenizer)
    train_dataset = Dataset.from_list(formatted)

    bf16_ok = bool(is_bfloat16_supported())
    args.output_dir.mkdir(parents=True, exist_ok=True)

    sft_cfg_kwargs = {
        "output_dir": str(args.output_dir),
        "dataset_text_field": "text",
        "max_seq_length": args.max_seq_length,
        "max_length": args.max_seq_length,
        "per_device_train_batch_size": args.batch_size,
        "gradient_accumulation_steps": args.grad_accum,
        "num_train_epochs": args.epochs,
        "warmup_ratio": args.warmup_ratio,
        "learning_rate": args.learning_rate,
        "fp16": not bf16_ok,
        "bf16": bf16_ok,
        "logging_steps": 10,
        "optim": "adamw_8bit",
        "weight_decay": 0.01,
        "lr_scheduler_type": "cosine",
        "seed": args.seed,
        "save_strategy": "epoch",
        "report_to": args.report_to,
    }
    training_args = SFTConfig(**filter_supported_kwargs(SFTConfig.__init__, sft_cfg_kwargs))

    trainer_kwargs = {
        "model": model,
        "tokenizer": tokenizer,
        "processing_class": tokenizer,
        "train_dataset": train_dataset,
        "dataset_text_field": "text",
        "max_seq_length": args.max_seq_length,
        "args": training_args,
    }
    trainer = SFTTrainer(**filter_supported_kwargs(SFTTrainer.__init__, trainer_kwargs))

    print("[Stage 1 SFT] Starting LoRA warm-start training...")
    trainer.train()

    lora_dir = args.output_dir / "lora_adapter"
    model.save_pretrained(str(lora_dir))
    tokenizer.save_pretrained(str(lora_dir))
    print(f"[Stage 1 SFT] Saved LoRA adapter -> {lora_dir}")

    merged_dir = args.output_dir / "merged_16bit"
    if args.save_merged_16bit:
        print(f"[Stage 1 SFT] Merging 16-bit checkpoint -> {merged_dir} (ready for Stage 2 GRPO vLLM)...")
        model.save_pretrained_merged(str(merged_dir), tokenizer, save_method="merged_16bit")

    if args.push_to_hub and args.hub_model_id:
        hf_token = os.environ.get("HF_TOKEN")
        print(f"[Stage 1 SFT] Pushing merged 16-bit SFT checkpoint to Hugging Face Hub: {args.hub_model_id}")
        model.push_to_hub_merged(
            args.hub_model_id,
            tokenizer,
            save_method="merged_16bit",
            token=hf_token,
        )


if __name__ == "__main__":
    run_sft(parse_args())
