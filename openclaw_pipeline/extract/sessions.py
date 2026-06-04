"""Collapse OpenClaw API calls into unique conversations.

Each API call carries the full message history, so the same user turn
appears in every subsequent call from the same conversation. Folding by
"conversation identity" is the prerequisite for all downstream sampling.

Identity heuristic: a stable hash of the conversation prefix
(first N system+user turns, normalised). Records sharing the prefix are
treated as the same conversation. The representative we keep per group
is the call with the *longest* `model_params.messages` (richest snapshot).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from .turns import _content_to_text, strip_wrappers

# How many leading turns participate in the prefix-hash. 5 is enough
# to disambiguate distinct user sessions while remaining stable across
# successive calls within one conversation.
DEFAULT_PREFIX_TURNS = 5


def _normalise(text: str) -> str:
    """Cheap normalisation so trivial whitespace differences don't fork sessions."""
    return " ".join(text.split())


def conversation_prefix_hash(
    messages: list[dict[str, Any]], n: int = DEFAULT_PREFIX_TURNS
) -> str:
    """Hash the first `n` non-tool turns of a conversation.

    System prompts often contain volatile timestamps; we strip the
    leading-timestamp wrapper used by OpenClaw before hashing. Tool
    results are excluded because they vary call-to-call within the same
    session even when the user-visible state is identical.
    """
    h = hashlib.blake2b(digest_size=16)
    taken = 0
    for m in messages:
        role = m.get("role")
        if role not in ("system", "user", "assistant"):
            continue
        text = _content_to_text(m.get("content"))
        # Apply the same wrapper-stripping we use for user turns; system
        # prompts get the timestamp/metadata wrappers nuked too.
        text = strip_wrappers(text)
        text = _normalise(text)
        h.update(role.encode())
        h.update(b"\0")
        h.update(text.encode("utf-8", errors="replace"))
        h.update(b"\1")
        taken += 1
        if taken >= n:
            break
    return h.hexdigest()


@dataclass
class SessionFolder:
    """Streaming aggregator: keep the longest-messages record per session hash."""

    n_prefix_turns: int = DEFAULT_PREFIX_TURNS
    # session_hash -> (best_msgs_len, representative_record)
    _best: dict[str, tuple[int, dict[str, Any]]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self._best = {}

    def add(self, record: dict[str, Any]) -> str:
        """Feed one parsed record. Returns its session hash."""
        msgs = (record.get("model_params") or {}).get("messages") or []
        sid = conversation_prefix_hash(msgs, self.n_prefix_turns)
        cur_best = self._best.get(sid)
        if cur_best is None or len(msgs) > cur_best[0]:
            self._best[sid] = (len(msgs), record)
        return sid

    def __len__(self) -> int:
        return len(self._best)

    def items(self):
        for sid, (_n, rec) in self._best.items():
            yield sid, rec
