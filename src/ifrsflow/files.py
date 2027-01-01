from __future__ import annotations

import os
from pathlib import Path


# Older Windows programs save as cp1252
def read_text(path: Path) -> str:
    raw = Path(path).read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


# The lines of a CSV file, its delimiter, and the number of the line where they start in the file
def read_csv_lines(path: Path) -> tuple[list[str], str, int]:
    lines, first = read_text(path).splitlines(), 1
    if lines and lines[0].lower().startswith("sep="):  # tells Excel the delimiter
        lines, first = lines[1:], 2
    header = lines[0] if lines else ""
    return lines, ";" if header.count(";") > header.count(",") else ",", first


# Renamed only when complete, so an interrupted run leaves no half-written file
def write_file(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
