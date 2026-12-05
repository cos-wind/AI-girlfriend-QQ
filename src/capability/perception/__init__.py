"""材料分析公共入口；实现文件直接声明依赖，不同步模块全局变量。"""
from __future__ import annotations

from perception.analysis_result import ToolAnalysisResult
from perception.request_collection import (
    ANALYZABLE_TEXT_EXTENSIONS as TEXT_EXTENSIONS,
    DOC_EXTENSIONS,
    IMAGE_EXTENSIONS,
    SHEET_EXTENSIONS,
    VIDEO_EXTENSIONS,
    MaterialRef,
    MaterialRequest,
    MaterialResolver,
    collect_text_material,
)
from perception.documents import ToolboxDocumentsMixin
from perception.request import ToolboxRequestMixin
from perception.state import ToolboxStateMixin
from perception.video import ToolboxVideoMixin
from perception.vision import ToolboxVisionMixin


class ToolAnalyzer(
    ToolboxStateMixin,
    ToolboxRequestMixin,
    ToolboxDocumentsMixin,
    ToolboxVisionMixin,
    ToolboxVideoMixin,
):
    """规范化材料进入，按类型解析，输出带来源和局限的分析结果。"""


__all__ = [
    "ToolAnalyzer", "MaterialRef", "MaterialRequest", "MaterialResolver",
    "collect_text_material", "ToolAnalysisResult", "TEXT_EXTENSIONS",
    "DOC_EXTENSIONS", "SHEET_EXTENSIONS", "IMAGE_EXTENSIONS", "VIDEO_EXTENSIONS",
]
