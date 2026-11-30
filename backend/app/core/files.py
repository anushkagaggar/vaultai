"""
Small helpers for handling user-supplied file names safely.

Why this exists: a client controls `UploadFile.filename`. Joining it straight onto a
directory (os.path.join(user_dir, file.filename)) lets a name like "../../x" escape the
user's folder. Use `safe_filename` when you *create* a name and `safe_join` whenever you
build a path from a stored or client-supplied name.
"""

from __future__ import annotations

import os
import re

# Block only what is dangerous or illegal in file names: control characters and the
# characters Windows forbids (< > : " / \ | ? *). Everything else, including non-Latin
# scripts and their combining marks (e.g. Hindi vowel signs), is kept as-is.
_UNSAFE_CHARS = re.compile(r'[\x00-\x1f<>:"/\\|?*]')

MAX_FILENAME_LENGTH = 150


def safe_filename(name: str | None, default: str = "document") -> str:
    """
    Return a harmless base file name.

    - drops any directory part (both / and \\ separators)
    - replaces control and Windows-forbidden characters with "_"
    - strips leading/trailing dots and spaces (no hidden files, no "..")
    - keeps the extension (the RAG parser chooses a reader from it)
    - caps the length
    """
    base = os.path.basename((name or "").replace("\\", "/"))
    base = _UNSAFE_CHARS.sub("_", base).strip(" .")

    if len(base) > MAX_FILENAME_LENGTH:
        stem, ext = os.path.splitext(base)
        base = stem[: MAX_FILENAME_LENGTH - len(ext)] + ext

    return base or default


def safe_join(base_dir: str, filename: str) -> str:
    """
    Join `filename` onto `base_dir` and guarantee the result stays inside `base_dir`.

    Raises ValueError if the resulting path would escape the directory.
    """
    base = os.path.abspath(base_dir)
    full = os.path.abspath(os.path.join(base, filename))

    if os.path.commonpath([base, full]) != base:
        raise ValueError("Path escapes the upload directory")

    return full
