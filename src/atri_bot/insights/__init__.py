"""兼容转发：评测实现已迁移到顶层包 ``evaluation``。

保留本包只为不打断历史导入路径：

- ``from atri_bot.insights import InsightsStore`` 仍然可用；
- ``import atri_bot.insights.report`` 得到的就是 ``evaluation.report`` 本体，
  因此测试里的 ``monkeypatch.setattr(atri_bot.insights.report, ...)`` 依然作用于
  真正被调用的那个模块对象，而不是一份副本。

新增代码请直接使用 ``evaluation``。本包不再承载实现，任何逻辑改动都应落在
``src/evaluation/``。
"""
from __future__ import annotations

import importlib
import pkgutil
import sys

_SUBMODULES = (
    "config",
    "embeddings",
    "evaluation",
    "failures",
    "history_import",
    "image_report",
    "llm",
    "metrics",
    "report",
    "runtime",
    "store",
    "summary",
)

for _name in _SUBMODULES:
    _module = importlib.import_module(f"evaluation.{_name}")
    sys.modules[f"{__name__}.{_name}"] = _module
    globals()[_name] = _module  # ``import x.y`` 会设置父模块属性，手动注册必须补齐
del _name

for _package in ("store", "summary"):
    _parent = sys.modules[f"{__name__}.{_package}"]
    for _info in pkgutil.iter_modules(_parent.__path__):
        _child = importlib.import_module(f"evaluation.{_package}.{_info.name}")
        sys.modules[f"{__name__}.{_package}.{_info.name}"] = _child
        setattr(_parent, _info.name, _child)
del _package, _parent, _info

from evaluation import (  # noqa: E402  （注册完别名后再取符号）
    ALL_DIMENSIONS,
    EvaluationSample,
    InsightsConfig,
    InsightsRuntime,
    InsightsStore,
    context_from_tool_context,
    group_summary_html,
    group_summary_image_path,
    render_group_summary_image,
    save_insights_env,
    summary_markdown,
)

__all__ = [
    "ALL_DIMENSIONS",
    "EvaluationSample",
    "InsightsConfig",
    "InsightsRuntime",
    "InsightsStore",
    "context_from_tool_context",
    "save_insights_env",
    "summary_markdown",
    "group_summary_html",
    "render_group_summary_image",
    "group_summary_image_path",
]
