"""Scope groups for the desktop diary.

Desktop chat archives one scope per conversation so that switching a chat cannot
leak memory into another. The diary is a single personal journal, so it reads
the owner scope plus every desktop session scope. Writes still go to the scope
that owns the record; only the read side aggregates.
"""
from __future__ import annotations

from typing import Any, Sequence

OWNER_SCOPE = "desktop:owner"
SESSION_PREFIX = "private:desktop:session:"
# Older desktop builds archived under the identity scope; keep it readable.
LEGACY_SCOPES = ("private:desktop:owner",)


def as_scopes(value: str | Sequence[str] | None) -> list[str]:
    """Normalise a single scope or a scope group into a de-duplicated list."""
    if value is None:
        return [OWNER_SCOPE]
    if isinstance(value, str):
        return [value] if value else [OWNER_SCOPE]
    seen: list[str] = []
    for item in value:
        if isinstance(item, str) and item and item not in seen:
            seen.append(item)
    return seen or [OWNER_SCOPE]


def is_desktop_scope(scope: str) -> bool:
    return scope == OWNER_SCOPE or scope in LEGACY_SCOPES or scope.startswith(SESSION_PREFIX)


def diary_scopes(store: Any) -> list[str]:
    """Owner first (it holds the authored diary), then every desktop session."""
    scopes = [OWNER_SCOPE, *LEGACY_SCOPES]
    try:
        existing = store.scopes()
    except Exception:  # a fresh/read-only database without the table
        existing = []
    scopes.extend(sorted(scope for scope in existing if scope.startswith(SESSION_PREFIX)))
    return as_scopes(scopes)


def placeholders(scopes: Sequence[str]) -> str:
    return ",".join("?" for _ in scopes)
