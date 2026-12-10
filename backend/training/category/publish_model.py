"""Upload the fine-tuned category model to a PRIVATE Hugging Face model repo, with MODEL_CARD.md as its README.

    cd backend
    python -m training.category.publish_model --repo <hf-user>/vaultai-category --dry-run   # what would be sent
    $env:HF_TOKEN = "<a token with WRITE access to that repo>"                                # PowerShell, this window only
    python -m training.category.publish_model --repo <hf-user>/vaultai-category

What it does:
  1. checks the model folder (default artifacts/finetuned/): vaultai.json present, labels equal to the app's 7
     categories, not a smoke-test run;
  2. creates the repo as PRIVATE if it does not exist, and REFUSES to upload if the repo exists and is public;
  3. uploads the model files plus README.md (this folder's MODEL_CARD.md) in ONE commit;
  4. prints the commit id: set it as CATEGORY_MODEL_REVISION on the Space so a later upload cannot change the
     running model by surprise.

The token is read from HF_TOKEN and never printed or written anywhere. The Space needs a different, READ-only token.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional

from training.category.common import ARTIFACTS_DIR

MODEL_DIR = ARTIFACTS_DIR / "finetuned"
CARD = Path(__file__).resolve().parent / "MODEL_CARD.md"
SKIP_SUFFIXES = (".zip",)


class PublishError(RuntimeError):
    """A check failed; str(exc) says what to do."""


def model_files(folder: Path) -> list[Path]:
    """The files to upload, after checking the folder holds a real, current fine-tuned model."""
    from app.core.categories import CATEGORIES

    meta_path = folder / "vaultai.json"
    if not meta_path.is_file():
        raise PublishError(f"{folder} has no vaultai.json: train first (python -m training.category.train_finetune)")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if list(meta.get("labels", [])) != list(CATEGORIES):
        raise PublishError(f"model labels {meta.get('labels')} differ from the app's categories {CATEGORIES}: retrain")
    if meta.get("smoke_test"):
        raise PublishError("this is a smoke-test model (--limit / --epochs for a quick check): train the real one")
    files = sorted(p for p in folder.iterdir()
                   if p.is_file() and not p.name.startswith(".") and not p.name.endswith(SKIP_SUFFIXES))
    names = {p.name for p in files}
    missing = {"config.json", "model.safetensors"} - names
    if missing:
        raise PublishError(f"{folder} is missing {sorted(missing)}")
    if "README.md" in names:
        raise PublishError(f"{folder} has its own README.md; remove it, the model card is uploaded as README.md")
    return files


def ensure_private_repo(api, repo: str) -> None:
    api.create_repo(repo_id=repo, repo_type="model", private=True, exist_ok=True)
    if not api.model_info(repo).private:
        raise PublishError(f"{repo} is PUBLIC. Make it private in its Settings on huggingface.co, then run again.")


def publish(repo: str, folder: Path, token: str, message: str) -> str:
    from huggingface_hub import CommitOperationAdd, HfApi

    files = model_files(folder)
    api = HfApi(token=token)
    ensure_private_repo(api, repo)
    operations = [CommitOperationAdd(path_in_repo=p.name, path_or_fileobj=str(p)) for p in files]
    operations.append(CommitOperationAdd(path_in_repo="README.md", path_or_fileobj=str(CARD)))
    commit = api.create_commit(repo_id=repo, repo_type="model", operations=operations, commit_message=message)
    return commit.oid


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", required=True, help="<hf-user>/<name>, created private if missing")
    parser.add_argument("--folder", type=Path, default=MODEL_DIR, help="the model folder (default artifacts/finetuned)")
    parser.add_argument("--message", default=None, help="commit message (default: version and training date)")
    parser.add_argument("--dry-run", action="store_true", help="check and list the files; upload nothing")
    args = parser.parse_args(argv)

    try:
        files = model_files(args.folder)
    except PublishError as exc:
        print(exc, file=sys.stderr)
        return 2
    meta = json.loads((args.folder / "vaultai.json").read_text(encoding="utf-8"))
    print(f"Model {meta.get('version')} trained {meta.get('trained_at')}, val macro-F1 {meta.get('val_macro_f1')}")
    for p in files + [CARD]:
        print(f"  {'README.md' if p == CARD else p.name:<24} {p.stat().st_size / 1e6:8.1f} MB")
    if args.dry_run:
        print(f"Dry run: nothing uploaded. Without --dry-run this goes to the PRIVATE repo {args.repo}.")
        return 0

    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        print("Set HF_TOKEN to a token with write access to the repo (see the top of this file).", file=sys.stderr)
        return 2
    message = args.message or f"{meta.get('version')} trained {meta.get('trained_at')}"
    try:
        revision = publish(args.repo, args.folder, token, message)
    except PublishError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(f"Uploaded to {args.repo} (private), commit {revision}")
    print("On the Space set: CATEGORY_MODEL_REPO, CATEGORY_MODEL_REVISION (that commit) and HF_TOKEN (read-only token).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
