"""Iterate over raw OpenClaw log files."""
from __future__ import annotations

import gzip
import json
import os
from collections.abc import Iterator
from pathlib import Path

from .parse import parse_record


def list_raw_files(root: str | os.PathLike) -> list[Path]:
    """Return all `*.raw.jsonl.gz` under `root` (one level of month dirs)."""
    return sorted(Path(root).glob("*/*.raw.jsonl.gz"))


def iter_records(path: str | os.PathLike) -> Iterator[dict]:
    """Yield parsed records from a single gzipped jsonl file.

    Skips empty lines and lines whose outer JSON fails to decode.
    """
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield parse_record(line)
            except json.JSONDecodeError:
                continue
