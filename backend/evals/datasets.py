"""Load and check labelled datasets (evals/datasets/<name>.jsonl, one JSON object per line).

Every row needs a unique "id". Loading fails loudly on a bad line so a typo in a label can never
quietly turn into a wrong score.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Optional

DATASET_DIR = Path(__file__).resolve().parent / "datasets"


class DatasetError(ValueError):
    """A dataset file is malformed. The message names the file and line."""


def load_jsonl(name: str, required: Iterable[str] = ("id",), allowed_labels: Optional[dict] = None) -> list[dict]:
    """Rows of datasets/<name>.jsonl.

    required        keys every row must have.
    allowed_labels  {key: set_of_allowed_values}, e.g. {"expected": {"budget", "invest"}}.
    """
    path = DATASET_DIR / f"{name}.jsonl"
    if not path.exists():
        raise DatasetError(f"dataset not found: {path}")
    rows: list[dict] = []
    seen_ids: set[str] = set()
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise DatasetError(f"{path.name}:{number}: not valid JSON ({exc.msg})") from exc
            if not isinstance(row, dict):
                raise DatasetError(f"{path.name}:{number}: each line must be a JSON object")
            for key in required:
                if key not in row:
                    raise DatasetError(f"{path.name}:{number}: missing '{key}'")
            if row["id"] in seen_ids:
                raise DatasetError(f"{path.name}:{number}: duplicate id '{row['id']}'")
            seen_ids.add(row["id"])
            for key, allowed in (allowed_labels or {}).items():
                if row.get(key) not in allowed:
                    raise DatasetError(f"{path.name}:{number}: '{key}' is {row.get(key)!r}, expected one of {sorted(allowed)}")
            rows.append(row)
    if not rows:
        raise DatasetError(f"{path.name} has no rows")
    return rows
