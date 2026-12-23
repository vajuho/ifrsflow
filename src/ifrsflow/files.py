"""Reading and writing small files safely."""
from __future__ import annotations

import os
from pathlib import Path


def read_text(path: Path) -> str:
    """A text file saved as UTF-8 or, by older Windows programs, as cp1252."""
    raw = Path(path).read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def write_file(path: Path, data: bytes) -> None:
    """Write to a temporary file and rename it, so that an interrupted run never leaves
    half a file behind."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
