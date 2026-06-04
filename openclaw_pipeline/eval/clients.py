"""Minimal OpenAI-compatible chat client for the 360 gateway."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

import httpx


@dataclass
class ChatClient:
    """Thin wrapper around POST {base_url}/chat/completions.

    Reads CLAWBENCH_API_KEY (and optional CLAWBENCH_API_BASE_URL,
    CLAWBENCH_ORG_ID) from the environment by default. The api key is
    never accepted as a positional CLI argument — keep it in .env.
    """

    base_url: str = field(
        default_factory=lambda: os.environ.get(
            "CLAWBENCH_API_BASE_URL", "https://api.360.cn/v1"
        )
    )
    api_key: str | None = field(
        default_factory=lambda: os.environ.get("CLAWBENCH_API_KEY")
    )
    org_id: str | None = field(
        default_factory=lambda: os.environ.get("CLAWBENCH_ORG_ID") or None
    )
    timeout: float = 300.0
    # Maximum time to wait for the next chunk of bytes from the server.
    # The 360 gateway has occasionally left ESTABLISHED sockets with no
    # data flow for >7 minutes (observed 2026-05-12 — 4 ThreadPool
    # workers all blocked simultaneously). `httpx.post(timeout=...)` is
    # the total request timeout, but the underlying read pool default
    # is None (no limit), which is what hung us. We force an explicit
    # read timeout via httpx.Timeout below.
    read_timeout: float = 60.0

    def __post_init__(self) -> None:
        if not self.api_key:
            raise RuntimeError(
                "CLAWBENCH_API_KEY not set; export it or put it in .env"
            )
        self._timeout = httpx.Timeout(
            self.timeout,
            connect=10.0,
            read=self.read_timeout,
            write=15.0,
            pool=10.0,
        )

    def _headers(self) -> dict[str, str]:
        h = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if self.org_id:
            h["360GPT-Organization"] = self.org_id
        return h

    # Sampling parameters that some models (notably anthropic/claude-opus-4.7)
    # reject as deprecated. We strip these on a 400 mentioning the param.
    _MAYBE_DEPRECATED = ("temperature", "top_p", "top_k", "frequency_penalty", "presence_penalty")

    def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        stream: bool = False,
        **extra: Any,
    ) -> dict[str, Any]:
        payload = {"model": model, "messages": messages, "stream": stream, **extra}
        for _ in range(len(self._MAYBE_DEPRECATED) + 1):
            r = httpx.post(
                f"{self.base_url}/chat/completions",
                headers=self._headers(),
                json=payload,
                timeout=self._timeout,
            )
            if r.is_success:
                return r.json()
            body = r.text
            # Auto-strip a sampling param if the gateway flags it as deprecated
            # for this model and retry. Repeat up to once per param.
            stripped = False
            if r.status_code == 400 and "deprecated" in body:
                for k in self._MAYBE_DEPRECATED:
                    if k in payload and f"`{k}`" in body:
                        payload.pop(k, None)
                        stripped = True
                        break
            if not stripped:
                raise RuntimeError(
                    f"{r.status_code} {r.reason_phrase} from {model}: {body[:500]}"
                )
        # Should be unreachable; if we somehow looped past every known param.
        raise RuntimeError(f"chat() retry loop exhausted for {model}")
