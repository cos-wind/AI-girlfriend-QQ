from __future__ import annotations

from atri_bot.llm_tools.agent_protocol import FINAL_ANSWER_TOOL_NAME, final_answer_from_call, final_answer_payload_from_call, has_unsupported_deferred_action, has_unverified_research_claim, needs_fresh_evidence, rejected_final_answer_messages
from atri_bot.llm_tools.schema import AUTOMATIC_TOOL_INSTRUCTION_PROMPT, TOOL_INSTRUCTION_PROMPT, available_tool_schemas
from atri_bot.llm_tools.tool_loop import ToolExecutionReceipt, append_tool_results, tool_calls_from_message
from atri_bot.llm_tools.registry import ToolRegistry
from atri_bot.llm_tools.time_tool import get_current_time
from atri_bot.llm_tools.weather_tool import get_weather
from webintel.web_search_tool import search_web

# 联网工具的实现已迁到顶层包 ``webintel``。这里注册模块别名，让历史导入路径
# ``atri_bot.llm_tools.web_search_tool`` / ``.web_page_tool`` 仍解析到同一个模块对象，
# 保证 ``monkeypatch.setattr("atri_bot.llm_tools.web_page_tool.open_web_page", ...)`` 不失效。
import importlib as _importlib
import sys as _sys

for _implementation_name in ("web_search_tool", "web_page_tool"):
    _implementation = _importlib.import_module(f"webintel.{_implementation_name}")
    _sys.modules[f"{__name__}.{_implementation_name}"] = _implementation
    globals()[_implementation_name] = _implementation
del _implementation_name, _implementation, _importlib, _sys

__all__ = [
    "TOOL_INSTRUCTION_PROMPT",
    "AUTOMATIC_TOOL_INSTRUCTION_PROMPT",
    "FINAL_ANSWER_TOOL_NAME",
    "ToolExecutionReceipt",
    "ToolRegistry",
    "append_tool_results",
    "available_tool_schemas",
    "get_current_time",
    "get_weather",
    "final_answer_from_call",
    "final_answer_payload_from_call",
    "has_unsupported_deferred_action",
    "has_unverified_research_claim",
    "rejected_final_answer_messages",
    "search_web",
    "tool_calls_from_message",
]
