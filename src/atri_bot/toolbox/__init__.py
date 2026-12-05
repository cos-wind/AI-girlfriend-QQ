"""兼容转发：材料感知（文档/视觉/OCR/视频）实现已迁移到顶层包 ``perception``。

保留本包只为不打断历史导入路径：

- ``from atri_bot.toolbox import ToolAnalyzer`` 仍然可用；
- ``import atri_bot.toolbox.vision`` 得到的就是 ``perception.vision`` 本体，
  因此 ``monkeypatch.setattr("atri_bot.toolbox.vision._xxx", ...)`` 仍然作用于
  真正被调用的那个模块对象。

新增代码请直接使用 ``perception``。本包不再承载实现，任何逻辑改动都应落在
``src/perception/``。
"""
from __future__ import annotations

import importlib
import sys

_SUBMODULES = (
    "analysis_result",
    "documents",
    "douyin",
    "formatting",
    "helpers",
    "media_probe",
    "ocr",
    "office_docs",
    "request",
    "request_collection",
    "state",
    "video",
    "vision",
)

for _name in _SUBMODULES:
    _module = importlib.import_module(f"perception.{_name}")
    sys.modules[f"{__name__}.{_name}"] = _module
    globals()[_name] = _module  # ``import x.y`` 会设置父模块属性，手动注册必须补齐
del _name

from perception import (  # noqa: E402  （注册完别名后再取符号）
    DOC_EXTENSIONS,
    IMAGE_EXTENSIONS,
    SHEET_EXTENSIONS,
    TEXT_EXTENSIONS,
    VIDEO_EXTENSIONS,
    MaterialRef,
    MaterialRequest,
    MaterialResolver,
    ToolAnalysisResult,
    ToolAnalyzer,
    collect_text_material,
)

__all__ = [
    "ToolAnalyzer", "MaterialRef", "MaterialRequest", "MaterialResolver",
    "collect_text_material", "ToolAnalysisResult", "TEXT_EXTENSIONS",
    "DOC_EXTENSIONS", "SHEET_EXTENSIONS", "IMAGE_EXTENSIONS", "VIDEO_EXTENSIONS",
]
