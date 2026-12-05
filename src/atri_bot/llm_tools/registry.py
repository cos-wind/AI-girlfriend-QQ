from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from atri_bot.llm_tools.time_tool import get_current_time
from atri_bot.llm_tools.weather_tool import get_weather
from atri_shared.reply_trace import observed_tool
from webintel.web_page_tool import open_web_page
from webintel.web_search_tool import search_web


ToolHandler = Callable[[dict[str, Any], Any], Awaitable[str]]


class ToolRegistry:
    """One execution seam for deterministic tools and test doubles.

    Context-specific actions such as speech delivery are intentionally not
    registered here: the conversation turn owns those action proposals.
    """

    def __init__(
        self,
        config: Any,
        handlers: Mapping[str, ToolHandler] | None = None,
    ) -> None:
        self._config = config
        self._handlers: dict[str, ToolHandler] = {
            "get_current_time": _current_time_handler,
            "get_weather": _weather_handler,
            "search_web": _web_search_handler,
            "open_web_page": _web_page_handler,
            "web_survey": _web_survey_handler,
        }
        if handlers:
            self._handlers.update(handlers)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._handlers)

    async def execute(self, name: str, arguments: dict[str, Any]) -> str:
        if str(name).startswith('astrbot__'):
            if not getattr(self._config, 'llm_tools_enabled', True):
                return '工具执行失败：工具功能未启用。'
            from .plugins import execute
            return await execute(name, arguments)
        handler = self._handlers.get(str(name or "").strip())
        if handler is None:
            return f"未知工具：{name}。不要编造这个工具的结果。"
        return await handler(arguments, self._config)


async def _current_time_handler(arguments: dict[str, Any], config: Any) -> str:
    del config
    return get_current_time(arguments)


async def _weather_handler(arguments: dict[str, Any], config: Any) -> str:
    if not bool(getattr(config, "web_search_enabled", True)):
        return "天气查询未启用。不要编造实时天气，可以说明当前无法获取天气数据。"
    return await get_weather(arguments, config)


async def _web_search_handler(arguments: dict[str, Any], config: Any) -> str:
    if not bool(getattr(config, "web_search_enabled", True)):
        return "联网搜索未启用。不要编造实时信息，可以说明当前不能搜索网页。"
    return await search_web(arguments, config)


async def _web_page_handler(arguments: dict[str, Any], config: Any) -> str:
    if not bool(getattr(config, "web_search_enabled", True)):
        return "网页读取未启用。不要编造页面内容。"
    return await open_web_page(arguments, config)


@observed_tool("web_survey")
async def _web_survey_handler(arguments: dict[str, Any], config: Any) -> str:
    """Answer a questionnaire in the desktop browser and report the real result.

    Imported lazily: the QQ process never advertises this tool, so it should
    not pay for loading the module either.
    """
    if not bool(getattr(config, "web_search_enabled", True)):
        return "网页操作未启用。不要编造测试结果。"
    from webintel.survey import read_survey, submit_survey

    action = str(arguments.get("action") or "read").strip().lower()
    url = str(arguments.get("url") or "").strip()
    if not url:
        return "网页作答失败：缺少问卷地址。"
    try:
        if action == "submit":
            answers = arguments.get("answers") or []
            if not isinstance(answers, list) or not answers:
                return "网页作答失败：submit 需要按题目顺序给出 answers（每题一个从 0 开始的选项序号）。不要编造测试结果。"
            data = await submit_survey(url, answers)
        else:
            data = await read_survey(url)
    except Exception as exc:
        detail = re.sub(r"\s+", " ", str(exc).strip() or type(exc).__name__)[:180]
        return f"网页作答失败：{detail}。不要编造这个页面上的结果。"

    if action == "submit":
        head = [
            f"已在网页上完成作答：{data.get('url') or url}",
            f"完成 {data.get('answered')} / {data.get('total')} 题（{data.get('engine')}，{data.get('elapsed')} 秒）",
        ]
        if data.get("result"):
            head.extend(["页面给出的结果显示：", str(data["result"])])
        else:
            head.append("页面没有显示结果文字。")
        if data.get("reason"):
            head.append(f"注意：{data['reason']}")
        head.append("以上结果由页面自己计算并显示，只能依据这些内容回答，不要自行推算或补造分数。")
        body = str(data.get("text") or "").strip()
        if body:
            head.extend(["", "页面正文（节选）：", body])
        return "\n".join(head)

    options = data.get("options") or []
    lines = [f"问卷页面：{data.get('url') or url}"]
    if data.get("progress"):
        lines.append(f"页面进度标识：{data['progress']}")
    if data.get("question"):
        lines.extend(["", "当前题目：", str(data["question"])])
    if options:
        rendered = " | ".join(
            f"{index}={str(item.get('label') or '选项')}" for index, item in enumerate(options)
        )
        lines.extend(["", f"可选答案（序号从 0 开始，共 {len(options)} 个）：", rendered])
    if data.get("reason"):
        lines.extend(["", f"注意：{data['reason']}"])
    body = str(data.get("text") or "").strip()
    if body:
        lines.extend(["", "页面正文（题目可能都在这里）：", body])
    lines.extend(["", "如果要作答，请按题目顺序给出每题从 0 开始的选项序号，再调用 action=submit。"])
    return "\n".join(lines)
