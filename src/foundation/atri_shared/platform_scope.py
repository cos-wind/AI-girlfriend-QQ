"""回复链路当前所属的接入平台。

每个平台可以单独绑定一套聊天模型，但回复引擎是单实例、被多个平台共用
（QQ 走 8765 直连，微信/抖音/B站走 8795 Core API）。这里用一个 contextvar
标记"这条回复属于哪个平台"，引擎取模型参数时只覆盖模型相关的几项，其余
配置照旧。

默认值 ``""`` 表示不做任何覆盖：没配置过平台模型的机器行为完全不变。
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

_current_platform: ContextVar[str] = ContextVar("atri_platform_scope", default="")


def current_platform() -> str:
    """当前回复所属平台；空串表示"没有指定，用默认配置"。"""

    return _current_platform.get()


@contextmanager
def platform_scope(platform: str) -> Iterator[None]:
    """在 ``with`` 块内把当前平台标记为 ``platform``。

    只影响本协程上下文（``create_task`` 会复制一份），不会串到评测、语音等
    旁路任务上。
    """

    token = _current_platform.set(str(platform or "").strip().lower())
    try:
        yield
    finally:
        _current_platform.reset(token)
