"""把记忆层的最近对话裁剪成评测样本可用的历史。

Judge 只看得到「这一轮的问题 + 回复」，看不到上文，于是任何"承接上一轮"的
回复都会被判成答非所问——这是旧评测最系统性的误判来源。这里负责从记忆层
取最近几轮，并剥掉与当前轮重复的条目（记忆层写入发生在采样之前）。
"""

from __future__ import annotations

from typing import Any, Iterable

#: 只带最近 3 轮；再长会稀释当前轮，也白烧判官 token。
DEFAULT_HISTORY_LIMIT = 6


def _content(entry: dict[str, Any]) -> str:
    return str(entry.get("text") or entry.get("content") or "").strip()


def _same(left: str, right: str) -> bool:
    a, b = left.strip(), right.strip()
    if not a or not b:
        return False
    return a == b or a.endswith(b) or b.endswith(a)


def recent_dialogue(
    entries: Iterable[dict[str, Any]] | None,
    *,
    question: str = "",
    answer: str = "",
    limit: int = DEFAULT_HISTORY_LIMIT,
) -> tuple[dict[str, str], ...]:
    """返回 ``[{"role": "user"|"atri", "content": ...}]``，不含当前轮。"""
    if not entries:
        return ()
    items: list[dict[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        text = _content(entry)
        if not text:
            continue
        role = "atri" if str(entry.get("role") or "") in {"assistant", "atri", "bot"} else "user"
        items.append({"role": role, "content": text[:300]})

    # 记忆层在采样时已经把本轮问题/回复写进去了，直接带上会重复甚至自证。
    while items and items[-1]["role"] == "atri" and _same(items[-1]["content"], answer):
        items.pop()
    while items and items[-1]["role"] == "user" and _same(items[-1]["content"], question):
        items.pop()
    return tuple(items[-max(1, limit) :])
