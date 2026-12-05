from __future__ import annotations

import json
import logging
import random
import re
import time
from collections import defaultdict, deque
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from atri_bot.group_chat import GROUP_PROMPT, group_nudge_text
from atri_bot.group_reply_focus import GroupReplyFocus
from ..application.automatic_tool_runner import AutomaticToolRunner
from atri_bot.cognition.prompt_context import render_cognition_context
from atri_bot.cognition.store import CognitionStateStore
from atri_bot.iteration import judge_correction, iteration_prompt_hint
from atri_bot.language_guard import has_illegal_language_or_garbage
from atri_bot.llm_tools import AUTOMATIC_TOOL_INSTRUCTION_PROMPT, FINAL_ANSWER_TOOL_NAME, TOOL_INSTRUCTION_PROMPT, ToolExecutionReceipt, append_tool_results, available_tool_schemas, final_answer_payload_from_call, has_unsupported_deferred_action, has_unverified_research_claim, needs_fresh_evidence, rejected_final_answer_messages, tool_calls_from_message
from atri_bot.lore import ATRI_LORE_PROMPT, has_lore_trigger, lore_direct_reply
from atri_bot.memory import UserMemoryStore, is_memory_pollution_text
from atri_bot.prompting import load_prompt, render_prompt
from atri_bot.proactive import morning_greeting_text, safe_zoneinfo
from atri_shared.runtime.inference_lock import InferencePriority, inference_resource_lease
from atri_shared.runtime.services import ensure_ollama_service, release_ollama_model
from atri_bot.voice.calls import CallInviteRequest
from atri_shared.voice.schema import VoiceRequest
from atri_bot.voice.delivery import detect_explicit_delivery_intent
from atri_bot.voice.policy import evaluate_call_request, evaluate_reply_voice_choice, evaluate_voice_request, load_voice_behavior, voice_policy_prompt


PERSONA_PROMPT = load_prompt("atri_persona")
LOGGER = logging.getLogger("atri.persona")


class ReplyGuardExhausted(RuntimeError):
    """语言守卫重试耗尽：连续几版回复都不可发送。

    继承 ``RuntimeError`` 以保持 WebUI 试聊等既有调用方的异常处理不变；回复
    主链路会捕获它并改用本地兜底话术，而不是让整轮对话凭空消失。

    守卫把「候选为空」和「候选被判废」都归到这里，所以 ``candidates`` 原样保留
    每一版被拒的文本：排查时必须能分辨空回复，还是表格、公式、颜文字被误判。
    """

    def __init__(
        self,
        attempts: int,
        candidates: list[str] | None = None,
        conversation_id: str = "",
    ) -> None:
        self.attempts = max(0, int(attempts or 0))
        self.candidates = [str(item or "") for item in (candidates or [])]
        self.conversation_id = str(conversation_id or "")
        usable = [item for item in self.candidates if item.strip()]
        self.last_candidate = usable[-1] if usable else ""
        detail = "空内容" if not usable else "乱码或异常语言"
        super().__init__(f"模型连续 {self.attempts} 次返回{detail}")


class GroundingGuardExhausted(ReplyGuardExhausted):
    """证据守卫耗尽：改写后的回复仍然超出了本轮实际读到的材料范围。

    与语言守卫的区别只在兜底话术：这里不能提「乱码」「刚才那句不算」，
    因为用户根本没看到那句话。主链路按类型选择兜底，统计仍归 ``guard_rejected``。
    """

    def __init__(
        self,
        attempts: int,
        candidates: list[str] | None = None,
        conversation_id: str = "",
    ) -> None:
        super().__init__(attempts, candidates, conversation_id)
        self.args = (f"模型回复超出本轮工具证据范围（{self.attempts} 次）",)


# 运行中的规则统一从 docs/prompts 读取；代码只保留加载 seam。
REWRITE_PROMPT = load_prompt("rewrite")
LANGUAGE_GUARD_PROMPT = load_prompt("language_guard")
LANGUAGE_RETRY_PROMPT = load_prompt("language_retry")
COMFORT_REPAIR_PROMPT = load_prompt("comfort_repair")
VISUAL_FAIL_SAFE_PROMPT = load_prompt("visual_fail_safe")


GENERIC_REPLY_PATTERNS = (
    "我听着呢",
    "慢慢讲给我听",
    "一点点理清楚",
    "不只是表面",
    "我会把注意力放在你这里",
    "可以继续说",
    "我理解你的感受",
    "我能理解你",
    "你的感受是合理的",
    "你并不孤单",
    "我会一直陪着你",
    "保持积极",
    "别想太多",
    "如果你愿意的话",
    "提供情绪价值",
)

CORRECTION_KEYWORDS = (
    "答非所问",
    "没懂",
    "重复",
    "循环",
    "不像真人",
    "错位",
    "不对",
    "说怪话",
    "奇怪的话",
    "莫名其妙",
    "人机",
    "固定文案",
    "模板",
    "思考过程",
    "分析过程",
    "意图识别",
    "不要展现",
    "不要输出",
)

BANNED_ASSISTANT_PATTERNS = (
    "作为一个AI",
    "作为AI",
    "作为一名AI",
    "语言模型",
    "我是一个人工智能",
    "用户您好",
    "客服",
    "以下是",
    "分析如下",
    "作为你的AI女友",
    "情绪价值",
    "本地模式",
    "我抓到重点了",
    "我换个更日常的说法",
    "换成亚托莉自己的说法",
    "我先给个直接建议",
    "这句像是在问我具体答案",
    "你把问题再说完整一点",
    "你要结论版",
    "还是要我陪你一步步拆",
    "我先按你的问题来接",
    "我会直接给你想办法",
    "Thinking",
    "thinking",
    "done thinking",
    "...done thinking",
    "<think>",
    "</think>",
    "思考过程",
    "先说明",
    "我目前能看到的",
    "我能看到的只有",
    "信息有限",
    "资料有限",
    "目前无法确认",
    "无法确认这部分",
    "只能确认",
    "能确认的几点",
    "能确认的有",
    "能确认的是",
    "我手上资料",
    "资料里没写",
    "记得不完整",
    "我再帮你对",
    "我再帮你细看",
    "我再帮你看看",
    "我再帮你找",
    "我再帮你查",
    "你再问我",
    "你再告诉我",
    "告诉我你推到",
    "你是刚打完",
    "说一声我再",
    "官方没有把话说死",
    "官方没有逐条写死",
    "只能算基于",
    "建议自己看一遍",
    "自己看一遍",
    "自己过一遍",
    "比我转述",
    "比我讲得",
    "你自己确认",
    "从简介能确认",
    "证据不足",
    "没有找到相关",
    "我搜不到",
    "需要更多信息才能",
    "我就不替它编了",
    "我就不替他编了",
    "这部分我就不编",
    "我不能替他编",
    "我可以再帮你把",
    "想再往下挖的话",
    "想深挖的话",
    "你要是想知道",
    "顺着……找",
    "比猜更靠谱",
    # 2026-10-05 口吻优化实测新增：模型在"讲不出来的部分"上有三种固定退路，
    # 分别是否认自己的资料、把话题推回用户、以及提前声明是推测。三者都会
    # 让回复退回助手腔，实测第 3 组因此整组既有免责又带助手式收尾。
    "我没能完整读到",
    "没能完整读到",
    "我没读到",
    "我这边没能",
    "我得说实话",
    "我再帮你细看",
    "我再帮你看看",
    "我再帮你找",
    "告诉我版本",
    "基于公开资料的判断",
    "不是逐句核对过",
    "上面是基于",
    "没有官方定论",
    "意图识别",
    "用户要求",
    "用户说",
    "关键点",
    "回复思路",
    "最终回复",
    "一起拆",
    "好感度",
    "亲密值",
    "亲密度",
    "affection",
    "L1",
    "L2",
    "L3",
    "置信度",
    "活跃度",
    "结构化记忆",
    "根据记忆",
    "根据我的记忆",
    "我已记录",
    "读取记忆",
    "后台数值",
)

# 回复失败时曾经出现过的固定文案。它们即使通过普通“像不像人”检查，
# 也不能再次发送；失败必须只进入日志和评测，不得伪装成正常聊天。
#
# 注意："在呢，刚忙完呢" 已经不在这里：它是模型回答"在吗"时非常自然的说法，
# 把它当失败文案会导致正常回复被整条丢弃（用户侧表现为"发了消息没反应"）。
# 只保留确实只可能来自兜底代码的句子。
FAILURE_TEMPLATE_PATTERNS = (
    "刚才没接住，再说一遍吧",
    "刚才没接住，你再说一遍吧",
    "这张图这次没有稳定识别出来",
    "有一小段语音没有合成",
)

DISTRESS_KEYWORDS = (
    "难受",
    "难过",
    "烦",
    "焦虑",
    "压力",
    "崩溃",
    "委屈",
    "不开心",
    "心累",
    "破防",
    "想哭",
)

TIRED_KEYWORDS = ("累", "困", "疲惫", "不想动", "撑不住", "熬不住")

STANCE_KEYWORDS = (
    "你觉得",
    "你认为",
    "对吗",
    "对不对",
    "该不该",
    "要不要",
    "能不能",
    "合适吗",
    "值不值得",
    "有没有必要",
    "支持吗",
    "反对吗",
)

STANCE_MARKERS = (
    "我觉得",
    "我认为",
    "我不赞成",
    "不赞成",
    "我支持",
    "支持",
    "我反对",
    "反对",
    "我更倾向",
    "更倾向",
    "我会选",
    "我建议",
    "不建议",
    "可以",
    "不可以",
    "别",
    "不要",
    "应该",
    "不应该",
)

DEFLECTION_PATTERNS = (
    "告诉我更多",
    "说完整一点",
    "再说清楚一点",
    "需要更多信息",
    "这取决于",
    "看情况",
    "你要结论版",
    "还是要我陪你",
    "我先按你的问题来接",
    "我会直接给你想办法",
    "慢慢讲给我听",
    "接住",
)

LORE_IMAGERY_WORDS = (
    "深海",
    "灯塔",
    "水下",
    "海底",
    "海里",
    "海面",
    "打捞",
    "沉没",
    "海风",
    "旧仓库",
    "岸边",
    "水车",
    "潮湿夏天",
    "被带回岸上",
    "灯亮了",
    "灯开了",
    "路就通了",
    "留个灯",
    "照亮",
    "亮起来",
)

STALE_MEME_WORDS = (
    "绝绝子",
    "栓Q",
    "家人们",
    "芜湖",
    "yyds",
    "YYDS",
    "尊嘟假嘟",
    "我真的会谢",
)

REAL_WORLD_ACTION_PATTERNS = (
    "我刚把",
    "我刚拿",
    "我给你泡",
    "我给你倒",
    "我给你按",
    "按按肩膀",
    "揉揉肩",
    "摸摸头",
    "抱抱你",
    "我看到",
    "我听到",
    "听到你",
    "你的声音",
    "声音都变了",
    "我在冰箱",
    "冰箱里",
    "今天天气不错",
    "天气不错",
    "外面天气",
    "倒进杯子",
    "拿出来",
)

HARD_REALITY_CLAIM_PATTERNS = (
    "我刚拿",
    "我给你泡",
    "我给你倒",
    "我给你按",
    "我在冰箱",
    "冰箱里",
    "今天天气不错",
    "天气不错",
    "外面天气",
    "倒进杯子",
    "拿出来",
)

SERIOUS_MODE_SECONDS = 20 * 60

ABSTRACT_TRIGGER_WORDS = (
    "绷不住",
    "蚌埠住",
    "抽象",
    "逆天",
    "红温",
    "破防",
    "乐",
    "6",
)

SERIOUS_MODE_HINTS = (
    "讲中文",
    "说中文",
    "正常说",
    "别发怪话",
    "不要发怪话",
    "别说外语",
    "不要说外语",
    "别玩梗",
    "先别玩梗",
    "认真点",
    "正经点",
    "别抽象",
    "讲人话",
    "说人话",
    "别乱说",
    "不要乱说",
    "别胡言乱语",
    "不要胡言乱语",
)

BOT_REPAIR_HINTS = (
    "你是真蠢",
    "太蠢",
    "有点蠢",
    "傻福",
    "傻逼",
    "恶心我",
    "个人机",
    "人机",
    "机器味",
    "根本不懂人类",
    "答非所问",
    "莫名其妙",
    "胡言乱语",
    "说怪话",
    "奇怪的话",
    "正常点",
    "正经点",
    "别给我拽日语",
    "别发日语",
    "不要发日语",
    "别说外语",
    "不要说外语",
)

ABSTRACT_NOISE_PATTERNS = (
    "Ciallo",
    "Robotto",
    "思密达",
    "咕咕嘎嘎",
    "chat模块",
    "meaning",
    "调戏ai",
    "调戏AI",
    "原神是一款",
    "恢复出厂设置",
    "高优先级故障节点",
    "有效参数不足",
    "运算逻辑",
)

# 直接辱骂/驱赶/贬损亚托莉本人的话。这类话不是"指出质量问题"（BOT_REPAIR_HINTS），
# 也不是"用户自己低落"（DISTRESS_KEYWORDS），而是针对机器人本身的攻击或轻蔑。
# 命中时不应回怼或阴阳怪气，而应按"被骂→难过/装傻"的专门情绪处理。
ABUSE_HINTS = (
    "滚",
    "撅",
    "闭嘴",
    "滚蛋",
    "爬",
    "爬开",
    "去死",
    "死了",
    "废物",
    "没用的东西",
    "垃圾",
    "傻狗",
    "蠢狗",
    "贱",
    "傻逼机器人",
    "破机器人",
    "破机器",
    "臭机器人",
    "烂机器人",
    "电子垃圾",
    "铁废物",
    "闭嘴吧",
    "闭嘴行不行",
    "别说话",
    "别回了",
    "别回我",
    "别理我",
    "滚远点",
    "一边去",
    "起开",
    "死一边去",
)


def _has_current_visual_context(tool_context: Any | None) -> bool:
    context = tool_context
    visited: set[int] = set()
    while context is not None and id(context) not in visited:
        visited.add(id(context))
        if getattr(context, "visual_kind", "") or getattr(context, "visual_data", None):
            return True
        findings = getattr(context, "findings", None)
        if isinstance(findings, list) and any(
            str(item).startswith(
                ("图片内容分析", "表情包情绪分析", "图片信息", "表情包信息")
            )
            for item in findings
        ):
            return True
        context = getattr(context, "material_context", None)
    return False


def _visual_fail_safe_context(tool_context: Any | None) -> Any | None:
    context = tool_context
    visited: set[int] = set()
    while context is not None and id(context) not in visited:
        visited.add(id(context))
        fail_safe_check = getattr(context, "requires_visual_fail_safe", None)
        if callable(fail_safe_check) and fail_safe_check():
            return context
        context = getattr(context, "material_context", None)
    return None


from .engine_context import EngineContextMixin
from .engine_proactive import EngineProactiveMixin
from .engine_reply import EngineReplyMixin
from .engine_state import EngineStateMixin
from .engine_tools import EngineToolsMixin

class AtriReplyEngine(
    EngineStateMixin,
    EngineProactiveMixin,
    EngineReplyMixin,
    EngineToolsMixin,
    EngineContextMixin,
):
    """ATRI 的回复编排层。

    它把人格提示词、当前会话、三层记忆、认知状态、工具结果和输出护栏
    组装成一次模型请求；不直接发送 QQ 消息，发送由 OneBot 层负责。
    """

from .input_helpers import (
    _as_int,
    _chat_http_timeout,
    _is_affection_command,
    _is_local_ollama_endpoint,
    _is_owner_id,
    _intent_text,
    _model_failure_reply,
    _parse_affection_set_value,
    _shorten,
    _user_id_from_profile_id,
)

from . import reply_fallbacks as _reply_fallbacks
from . import reply_rules as _reply_rules

for _helper_module in (_reply_rules, _reply_fallbacks):
    for _helper_name in dir(_helper_module):
        _helper_value = getattr(_helper_module, _helper_name)
        if _helper_name.startswith("_") and callable(_helper_value):
            globals()[_helper_name] = _helper_value

del _helper_module, _helper_name, _helper_value
