"""IO helpers shared across scripts."""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def read_jsonl(path: str | Path) -> Iterator[dict[str, Any]]:
    """Stream a JSONL file one record at a time.

    Why not ``Path(p).read_text().splitlines()``? Python's ``str.splitlines``
    treats U+2028 (LINE SEPARATOR) and U+2029 (PARAGRAPH SEPARATOR) as line
    breaks. Real OpenClaw user payloads sometimes include those characters
    inside paste-captured strings, and ``json.dumps(..., ensure_ascii=False)``
    does NOT escape them by default — splitlines then bisects valid JSON
    rows. Reading via ``open()`` in text mode only splits on real newline
    sequences, so we round-trip cleanly.
    """
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line:
                continue
            yield json.loads(line)
