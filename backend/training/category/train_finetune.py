"""V8 rung 4: fine-tune a pre-trained encoder with a classification head on train.csv, keep the best epoch on val.csv.

Runs on Colab (GPU, a few minutes) or on your PC (CPU, slower). It imports nothing from the app, so on Colab it only
needs this file, thresholds.py, configs/finetune.yaml and the two CSVs. The TEST set never goes to Colab: it is
scored on your machine afterwards by `python -m evals.run --suite category_finetuned`.

    cd backend                       # on your PC; on Colab see notebooks/category_finetune_colab.ipynb
    python -m training.category.train_finetune
    python -m training.category.train_finetune --epochs 1 --limit 200      # smoke test: does it run at all?

What happens:
  1. The base model (configs/finetune.yaml) is loaded with a NEW classification head: one linear layer that turns the
     sentence vector into 7 scores, one per category. The head starts random; the encoder starts pre-trained.
  2. Each epoch: shuffle train, and for each batch: tokenize, forward pass, cross-entropy loss (class-weighted),
     backward pass (gradients), optimizer step (AdamW). Unlike rung 3, the ENCODER's weights change too.
  3. After each epoch: macro-F1 on validation. The best epoch's weights are kept; training stops early when
     validation has not improved for `patience` epochs (more epochs would only memorise train).
  4. With the best weights: choose the hybrid threshold on validation (thresholds.py), save the model, tokenizer
     and vaultai.json (labels, threshold, config, per-epoch history) to --out.
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import math
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

try:                                    # inside the repo
    from training.category.thresholds import HYBRID_TARGET, LLM_ACCURACY, choose_threshold, threshold_table
except ImportError:                     # on Colab, thresholds.py sits next to this file
    from thresholds import HYBRID_TARGET, LLM_ACCURACY, choose_threshold, threshold_table

HERE = Path(__file__).resolve().parent
VERSION = "finetuned.v1"
# Same list and order as app.core.categories.CATEGORIES (tests/test_category_training.py checks it). Copied so this
# script runs on Colab without the app.
CATEGORIES = ["Food", "Transport", "Shopping", "Utilities", "Health", "Entertainment", "Other"]


def read_csv(path: Path, limit: int = 0) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as handle:
        rows = [r for r in csv.DictReader(handle) if (r.get("text") or "").strip()]
    for line, row in enumerate(rows, start=2):
        if row["label"] not in CATEGORIES:
            raise ValueError(f"{path.name} line {line}: unknown label {row['label']!r}")
    if limit:
        random.Random(0).shuffle(rows)
        rows = rows[:limit]
    return rows


def load_config(path: Path) -> dict:
    import yaml
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def macro_f1(y_true: list[int], y_pred: list[int], k: int = len(CATEGORIES)) -> float:
    """Mean F1 over the categories present in y_true (the same definition as evals/metrics.py)."""
    scores = []
    for c in range(k):
        tp = sum(t == c and p == c for t, p in zip(y_true, y_pred))
        fp = sum(t != c and p == c for t, p in zip(y_true, y_pred))
        fn = sum(t == c and p != c for t, p in zip(y_true, y_pred))
        if tp + fn == 0:
            continue
        scores.append(0.0 if tp == 0 else 2 * tp / (2 * tp + fp + fn))
    return sum(scores) / len(scores) if scores else 0.0


def seed_everything(seed: int) -> None:
    import numpy as np
    import torch
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)


def predict_proba(model, tokenizer, texts: list[str], max_length: int, device, batch_size: int = 128):
    """Softmax probabilities, one row of 7 per text."""
    import torch
    model.eval()
    out = []
    with torch.no_grad():
        for start in range(0, len(texts), batch_size):
            batch = tokenizer(texts[start:start + batch_size], padding=True, truncation=True,
                              max_length=max_length, return_tensors="pt").to(device)
            out.extend(torch.softmax(model(**batch).logits, dim=-1).cpu().tolist())
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m training.category.train_finetune")
    parser.add_argument("--config", type=Path, default=HERE / "configs" / "finetune.yaml")
    parser.add_argument("--train", type=Path, default=HERE / "data" / "private" / "train.csv")
    parser.add_argument("--val", type=Path, default=HERE / "data" / "private" / "val.csv")
    parser.add_argument("--out", type=Path, default=HERE / "artifacts" / "finetuned")
    parser.add_argument("--epochs", type=int, help="override the config (e.g. 1 for a smoke test)")
    parser.add_argument("--limit", type=int, default=0, help="use only this many train and val rows (smoke test)")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")

    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    config = load_config(args.config)
    if args.epochs:
        config["epochs"] = args.epochs
    seed_everything(config["seed"])
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    train, val = read_csv(args.train, args.limit), read_csv(args.val, args.limit)
    label_id = {label: i for i, label in enumerate(CATEGORIES)}
    y_train, y_val = [label_id[r["label"]] for r in train], [label_id[r["label"]] for r in val]
    print(f"device {device}; train {len(train)}, validation {len(val)} rows; base model {config['base_model']}")

    tokenizer = AutoTokenizer.from_pretrained(config["base_model"])
    model = AutoModelForSequenceClassification.from_pretrained(
        config["base_model"], num_labels=len(CATEGORIES),
        id2label=dict(enumerate(CATEGORIES)), label2id=label_id).to(device)

    # Class weights: n / (k * count), so every category adds the same total weight to the loss.
    counts = [max(1, y_train.count(i)) for i in range(len(CATEGORIES))]
    weights = [len(y_train) / (len(CATEGORIES) * c) for c in counts] if config["class_weights"] else [1.0] * len(counts)
    loss_fn = torch.nn.CrossEntropyLoss(weight=torch.tensor(weights, device=device))

    no_decay = ("bias", "LayerNorm.weight")
    groups = [
        {"params": [p for n, p in model.named_parameters() if not any(k in n for k in no_decay)],
         "weight_decay": config["weight_decay"]},
        {"params": [p for n, p in model.named_parameters() if any(k in n for k in no_decay)], "weight_decay": 0.0},
    ]
    optimizer = torch.optim.AdamW(groups, lr=float(config["learning_rate"]))
    steps_per_epoch = math.ceil(len(train) / config["batch_size"])
    total_steps = steps_per_epoch * config["epochs"]
    warmup = max(1, int(total_steps * config["warmup_ratio"]))
    scheduler = torch.optim.lr_scheduler.LambdaLR(
        optimizer, lambda step: min((step + 1) / warmup, max(0.0, (total_steps - step) / max(1, total_steps - warmup))))

    texts = [r["text"] for r in train]
    val_texts = [r["text"] for r in val]
    best = {"f1": -1.0, "epoch": 0, "state": None}
    history = []
    order = list(range(len(train)))
    rng = random.Random(config["seed"])
    print("\n| epoch | train loss | validation macro-F1 | seconds |\n|---|---|---|---|")
    for epoch in range(1, config["epochs"] + 1):
        started = time.perf_counter()
        model.train()
        rng.shuffle(order)
        total_loss = 0.0
        for start in range(0, len(order), config["batch_size"]):
            idx = order[start:start + config["batch_size"]]
            batch = tokenizer([texts[i] for i in idx], padding=True, truncation=True,
                              max_length=config["max_length"], return_tensors="pt").to(device)
            labels = torch.tensor([y_train[i] for i in idx], device=device)
            loss = loss_fn(model(**batch).logits, labels)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)    # no single batch can move the weights far
            optimizer.step()
            scheduler.step()
            optimizer.zero_grad()
            total_loss += loss.item() * len(idx)

        val_pred = [max(range(len(p)), key=p.__getitem__)
                    for p in predict_proba(model, tokenizer, val_texts, config["max_length"], device)]
        f1 = macro_f1(y_val, val_pred)
        seconds = time.perf_counter() - started
        history.append({"epoch": epoch, "train_loss": round(total_loss / len(train), 4), "val_macro_f1": round(f1, 4),
                        "seconds": round(seconds, 1)})
        better = f1 > best["f1"]
        print(f"| {epoch} | {total_loss / len(train):.4f} | {f1:.3f}{' (best)' if better else ''} | {seconds:.0f} |")
        if better:
            best = {"f1": f1, "epoch": epoch, "state": copy.deepcopy({k: v.cpu() for k, v in model.state_dict().items()})}
        elif epoch - best["epoch"] >= config["patience"]:
            print(f"No better validation score for {config['patience']} epochs: stopping.")
            break

    model.load_state_dict(best["state"])
    print(f"\nKept epoch {best['epoch']} (validation macro-F1 {best['f1']:.3f}).")

    probabilities = predict_proba(model, tokenizer, val_texts, config["max_length"], device)
    top = [(max(range(len(p)), key=p.__getitem__), max(p)) for p in probabilities]
    table = threshold_table([p for _, p in top], [label == y for (label, _), y in zip(top, y_val)])
    chosen = choose_threshold(table)
    print(f"\nHybrid threshold on validation (LLM assumed {LLM_ACCURACY:.1%} accurate, target {HYBRID_TARGET:.0%}):")
    print("| threshold | sent to LLM | local accuracy on kept | estimated hybrid |\n|---|---|---|---|")
    for row in table:
        print(f"| {row['threshold']:.2f} | {row['llm_share']:.0%} | {row['kept_accuracy']:.1%} | "
              f"{row['hybrid_estimate']:.1%}{' <-' if row is chosen else ''} |")

    args.out.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(args.out)
    tokenizer.save_pretrained(args.out)
    meta = {"version": VERSION, "base_model": config["base_model"], "labels": CATEGORIES,
            "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "device": str(device),
            "n_train": len(train), "n_val": len(val), "config": config, "best_epoch": best["epoch"],
            "val_macro_f1": round(best["f1"], 4), "history": history, "threshold": chosen["threshold"],
            "threshold_choice": {"target": HYBRID_TARGET, "llm_accuracy": LLM_ACCURACY, **chosen},
            "smoke_test": bool(args.limit)}
    (args.out / "vaultai.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"\nSaved {args.out}. Score it on the test set: python -m evals.run --suite category_finetuned")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
