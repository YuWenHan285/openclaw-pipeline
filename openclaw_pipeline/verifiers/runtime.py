"""Verifier registry + minimal contract."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class VerifierContext:
    workspace: Path
    stdout: str = ""
    exit_code: int = 0


@dataclass
class VerifierResult:
    ok: bool
    checks: list[Check] = field(default_factory=list)
    error: str = ""


_REGISTRY: dict[str, Callable[[VerifierContext], VerifierResult]] = {}


def register(case_id: str):
    """Decorator: bind a verifier function to a case_id (full or 16-hex)."""
    def deco(fn: Callable[[VerifierContext], VerifierResult]):
        if case_id in _REGISTRY:
            raise RuntimeError(f"verifier for {case_id} already registered")
        _REGISTRY[case_id] = fn
        return fn
    return deco


def get_verifier(case_id: str) -> Callable[[VerifierContext], VerifierResult] | None:
    if case_id in _REGISTRY:
        return _REGISTRY[case_id]
    # allow 8-char prefix matching for sanity
    matches = [k for k in _REGISTRY if k.startswith(case_id[:8])]
    if len(matches) == 1:
        return _REGISTRY[matches[0]]
    return None


def list_verifiers() -> list[str]:
    return sorted(_REGISTRY.keys())
