"""后台记忆摄取。

这个 Module 只负责把用户消息转换成可审计的结构化操作，不直接参与回复。
调用者把请求放入有界队列后即可继续回复；模型不可用、超时或输出不合法时，
调用者仍可以使用确定性提取结果，绝不会让记忆异常阻断 OneBot 消息链路。
"""

from __future__ import annotations

import json
import logging
import queue
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def _keep_model_warm() -> bool:
    """与 ``atri_shared.runtime.services.keep_local_model_warm`` 同一判据。

    记忆提炼用的是前台聊天同一个模型；配成常驻时如果再按旧逻辑
    「用完就卸载」，下一轮聊天和后台知识整理都要重新冷加载约 35–40 秒。
    """
    from atri_shared.runtime.services import keep_local_model_warm

    return keep_local_model_warm()

from atri_bot.prompting import load_prompt
from atri_bot.memory.identity import explicit_identity, identity_key
from atri_bot.memory.evidence import assertion_spans, evidence_span
from atri_bot.memory.rule_common import EVENT_HINTS, TIME_HINT_PATTERN, IMPLICIT_INTEREST_HINTS
from atri_shared.runtime.inference_lock import InferenceResourceBusyError, inference_resource_lease_sync

LOGGER = logging.getLogger("atri.memory")


MEMORY_SIGNAL_HINTS = (
    "我叫", "叫我", "我是", "我的", "我喜欢", "我爱", "我讨厌", "不喜欢",
    "平时", "经常", "通常", "每天", "最近", "这段时间", "一直在", "正在",
    "生日", "明天", "后天", "考试", "面试", "会议", "项目", "以后", "不要",
    "别", "只要", "习惯", "来自", "学习", "工作", "准备", "玩", "看", "追",
)
_SENSITIVE_MARKERS = (
    "密码", "验证码", "身份证", "银行卡", "私钥", "token", "cookie", "口令",
)
_ALLOWED_L1 = {"profile_fact", "interest", "preference", "habit", "communication_style"}
_ALLOWED_L2 = {"event", "schedule", "important_interaction"}
# 模型经常把同一个固定键标到不同 category（如「回复方式」时而 preference、
# 时而 communication_style），合并/晋升只看 (layer, category, key)，于是永远
# 攒不到第二条证据。固定词表的类别由程序裁决，模型只负责发现键和值。
_CANONICAL_CATEGORY = {
    "称呼": "profile_fact", "生日": "profile_fact", "身份/专业": "profile_fact",
    "所在地": "profile_fact", "性格特点": "profile_fact",
    "兴趣爱好": "interest", "近期准备": "interest",
    "喜欢的食物": "preference", "讨厌:对象": "preference",
    "日常习惯": "habit", "回复方式": "communication_style",
}
# 「兴趣爱好=喜欢」这类空壳值没有任何可回忆的信息，宁可不记。体裁泛词同样
# 落在这个范围：「兴趣爱好=视频」既不指向作品也不指向活动，等于没记。
_EMPTY_VALUES = {
    "喜欢", "讨厌", "爱", "爱好者", "可以", "还行", "一般", "这个", "那个", "无所谓",
    "视频", "动漫", "音乐", "电影", "游戏", "小说", "聊天", "上网", "刷手机",
    # 代词、泛称、表情包不是「具体的那一个」，填进键表只会让面板出现
    # 「讨厌:对象 = 你」「称呼 = 这样的人」这种读不通的条目（2026-12-02 实测）。
    "我", "你", "他", "她", "人", "人类", "大家", "所有人", "这样的人",
    "动画表情", "表情包", "表情", "图片", "截图",
}
# 这些键的值允许是由证据推断出的概括（「我在实验室做项目」→「研究员」），
# 不能要求逐字共享片段；其余键必须能与原句核对，防止模型凭空编造。
_GROUNDING_EXEMPT_KEYS = {"身份/专业", "性格特点", "近期准备"}
# 长段落通常是百科/新闻转述，不是用户自述；没有第一/第二人称或指令词就别记。
_PERSONAL_MARKER = re.compile(r"我|咱|本人|你|您|请|别|不要|不许|以后|记住")
_PAST_YEAR = re.compile(r"(?:19|20)\d{2}年")
_FUTURE_OR_SELF = re.compile(r"我|咱|明天|后天|下周|下月|周末|要|准备|计划|打算|报名|约")
# 直接进 L1 的是「用户明确说出口的事实/偏好」，不是从行为推断出的人格判断。
# 真实聊天很少用教科书式的「我喜欢X」开头（实测 3 个用户只有 2 条），
# 所以判据放在**键的类型**上：偏好/称呼/生日/所在地/回复方式是一次性可确认的；
# 身份、性格、习惯、近期准备属于推断，必须两条独立证据才晋升。
# value == evidence 说明模型把整句当值，属于情绪台词而非稳定事实，仍留候选。
_DIRECT_L1_KEYS = {
    "称呼", "生日", "所在地", "喜欢的食物", "兴趣爱好", "讨厌:对象", "回复方式",
}
# 键名没有白名单时，模型会给任意一句话编一个新键（实测 `鞋子`、`arc技能`、
# `情感态度`、`自我评价`、`学习态度`）。这类键既不能跨消息合并，在面板上也
# 只能读成一句不通的短语——就是用户说的「狗屁不通」。只认固定词表，以及
# 确定性提取器自己在用的模板键（`兴趣:原神`、`讨厌:英语作文`）。
_CANONICAL_KEYS = frozenset(_CANONICAL_CATEGORY)
_KEY_ALIASES = {
    "喜好": "兴趣爱好", "兴趣": "兴趣爱好", "爱好": "兴趣爱好",
    "喜欢的活动": "兴趣爱好", "喜欢的歌曲": "兴趣爱好", "喜欢的游戏": "兴趣爱好",
    "讨厌的人": "讨厌:对象", "讨厌的事物": "讨厌:对象", "讨厌的对象": "讨厌:对象",
    "学习目标": "近期准备", "近期计划": "近期准备", "准备": "近期准备",
    "观看计划": "近期准备", "计划": "近期准备",
    "昵称": "称呼", "名字": "称呼", "外号": "称呼", "喜欢的称呼": "称呼",
    "职业": "身份/专业", "身份": "身份/专业", "专业": "身份/专业",
    "习惯": "日常习惯", "睡觉时间": "日常习惯", "作息": "日常习惯",
    "游戏": "兴趣爱好", "在玩": "兴趣爱好",
}
_TEMPLATE_KEY = re.compile(
    r"^(?:兴趣|偏好|讨厌|喜欢的食物|兴趣爱好|近期准备|近期(?:玩|看|追|学习|准备|研究|做|用)):.+$"
)
# L2 的键只有「时间:事件」一种形状。时间部分必须是真锚点，事件部分必须有
# 内容，不能把时间词换个说法复述一遍（实测产出 `今天:小雪 = 今天是小雪`）。
_L2_TIME_ANCHOR = re.compile(
    r"^(?:今天|今日|明天|明日|后天|大后天|昨天|前天|"
    r"(?:本|这|下|上)?周[一二三四五六日天]?|周末|"
    r"(?:本|这|下|上)?个?月(?:\d{1,2}[日号])?|"
    r"\d{1,2}月\d{1,2}[日号]?|\d{1,2}[日号]|\d{1,2}[点:：]\d{0,2}|"
    r"今年|明年|去年|以后|持续|生日|考试)$"
)
# 「回复方式」是用户对回复的明确要求（别发日语、说短句、换成猫娘），模型也确实
# 能从这类句子提出来。但它是逐句读的，任何一句都能被编成一个「回复方式」，实测
# 产出过「回复方式=晚安」「=聊元神」「=反应慢」。要求句一定带祈使或指代回复的词，
# 普通陈述句没有——用证据本身来卡，比禁掉整个键稳。
_STYLE_REQUEST = re.compile(
    r"别|不要|不准|不许|不用|以后|之后|从今|换成|改成|"
    r"只(?:说|用|发|要|能|会)|少(?:发|说|回|主动)|"
    r"直接(?:说|回|发|讲|点)|正常(?:中文|说话|回)|"
    r"短句|用中文|用日语|说中文|讲中文|回复|回答|语气|口吻"
)
# 句尾语气、转折连词、第一人称，都是「把原句搬过来当值」的痕迹。记忆的值要
# 能被复述成一句短话，不是长句截断。
_VALUE_TAILS = ("的", "了", "着", "吗", "呢", "吧", "啊", "哦", "嘛", "呀", "啦", "么", "哈")
_VALUE_MARKS = ("因为", "所以", "但是", "不过", "而且", "然后", "就是", "觉得", "感觉", "好像", "如果", "要是")
_VALUE_PRONOUNS = re.compile(r"我|你|他|她|它|咱|俺")
# 骂人句不是偏好表述：「这个傻逼AI改个项目结构这么简单的事做不好」被抽成
# `讨厌:对象=AI`，落到画像里就变成「用户讨厌 AI」。只挡明确的脏话，不用句式
# 去要求「我喜欢X」——真实聊天极少这么说话，卡死了会丢掉大量正常偏好。
_HOSTILE_SPEECH = re.compile(r"傻逼|他妈|妈的|卧槽|我操|操你|艹|滚开|去死|垃圾东西")
# 身份/专业 是模型最爱塞东西的键：`云玩家`/`大佬` 是身份，`反应慢`/`说啥类型的`
# 只是描述。形容词收尾是最省事的判据——身份在中文里几乎不会以形容词结尾。
_ADJECTIVE_TAILS = ("慢", "快", "差", "好", "强", "弱", "大", "小", "多", "少", "高", "矮", "胖", "瘦", "累")
_OPERATION_NAMES = {"ADD", "UPDATE", "DELETE", "NOOP"}
# 「我喜欢A，但是不喜欢B」整句按逗号切成两个 clause 后，第二段以连词开头，
# 会让 fullmatch 整条失败，于是「不喜欢B」被丢掉。
_LEADING_CONNECTIVE = re.compile(
    r"^(?:但是|但|不过|可是|然而|而且|然后|还有|另外|其实|所以|因此|"
    r"顺便说一句|顺便说下|顺便一提|对了|就是)[，,、\s]*"
)
# 「明天要考数学」里没有「考试」，只有「考」。只承认后面跟学科/证件的用法，
# 避免把「我考虑一下」当成事件。
_EXAM_PATTERN = re.compile(r"考(?:试|研|公|驾照|证|数学|语文|英语|物理|化学|生物|政治|历史|地理)")


def _has_event_hint(text: str) -> bool:
    return any(hint in text for hint in EVENT_HINTS) or bool(_EXAM_PATTERN.search(text))


@dataclass(frozen=True)
class MemoryExtractionRequest:
    conversation_id: str
    subject_id: str
    text: str
    recent_context: tuple[str, ...] = ()
    known_memory: tuple[str, ...] = ()
    now: float = field(default_factory=time.time)
    visibility: str = "private"
    source_context: str | None = None
    scope_kind: str = "person"


@dataclass(frozen=True)
class MemoryExtractionResult:
    request: MemoryExtractionRequest
    operations: tuple[dict[str, Any], ...]
    model_used: str = "deterministic"
    error: str = ""


def should_enqueue_memory(text: str) -> bool:
    value = str(text or "").strip()
    if not value or len(value) < 4:
        return False
    # 不能只靠“我喜欢/生日”等关键词：用户的兴趣、习惯经常通过连续
    # 追问、举例和上下文间接表达。真正的短消息由长度和噪声门槛过滤，
    # 进入后台后仍由提示词决定“明确记忆 / 候选 / 不记录”。
    return value not in {"哈哈哈哈", "哈哈哈", "呵呵", "嗯嗯", "哦哦", "好的", "收到", "谢谢", "行行行"}


def deterministic_operations(
    text: str,
    *,
    now: float,
    visibility: str,
    source_context: str | None,
    scope_kind: str,
) -> list[dict[str, Any]]:
    """处理高置信、可解释的显式表达；复杂语义交给可选本地模型。"""
    operations: list[dict[str, Any]] = []
    style_spans: list[tuple[str, int, int]] = []

    def add(layer, category, key, fact, evidence, confidence=.8, source_type="explicit"):
        fact = _clean_value(fact)
        if not fact or _unsafe_value(fact) or _unsafe_value(evidence):
            return
        operations.append({
            "operation": "ADD", "layer": layer, "category": category,
            "key": key, "value": fact, "confidence": confidence,
            "source_type": source_type, "evidence": evidence,
            "visibility": visibility, "source_context": source_context,
            "created_at": now, "updated_at": now,
            "promote": (source_type == "explicit" and visibility == "private"
                        and category in {"profile_fact", "preference"}),
        })

    for clause, start, end in assertion_spans(str(text or "")):
        clause = _LEADING_CONNECTIVE.sub("", clause).strip()
        if not clause:
            continue
        # A member's self report belongs to that member, never to the group.
        if scope_kind == "group":
            if (re.match(r"^(?:本群|我们群|群里|大家|我们)", clause)
                    and TIME_HINT_PATTERN.search(clause)
                    and _has_event_hint(clause)):
                add("L2", "event", _event_key(clause), clause, clause)
            continue
        # 称呼有方向：用户希望被怎么叫，与用户平时怎么叫亚托莉，必须分开存。
        # 旧正则把「我叫你小亚」也当成用户的名字，导致亚托莉拿错称呼。
        alias_user = re.fullmatch(
            r"(?:以后)?(?:我叫|叫我|你可以叫我|你可以喊我)\s*([^，。！？!?]{1,16})", clause)
        if alias_user:
            value = alias_user[1].strip()
            if value and "亚托莉" not in value and not value.startswith("你"):
                add("L1", "profile_fact", "称呼:用户", value, clause)
        alias_atri = re.fullmatch(
            r"(?:以后)?(?:我叫你|我就叫你|我就喊你|我叫你做)\s*([^，。！？!?]{1,16})", clause)
        if alias_atri:
            value = alias_atri[1].strip()
            if value and "亚托莉" not in value and not value.startswith("我"):
                add("L1", "profile_fact", "称呼:亚托莉", value, clause)
        birthday = re.fullmatch(r"我(?:的)?生日(?:是|在|：|:)?\s*((?:\d{4}年)?\d{1,2}月\d{1,2}[日号]?|\d{1,2}[./-]\d{1,2})", clause)
        if birthday:
            add("L1", "profile_fact", "生日", birthday[1], clause)
        identity = explicit_identity(clause)
        if identity:
            add("L1", "profile_fact", identity_key(identity), identity, clause)

        # One match chooses one label. The old generic regex also matched
        # "玩原神" after the specific regex had already extracted "原神".
        preference = re.fullmatch(
            r"(?:我(?:真的|很|超|也|平时|经常|常常|一直|其实)*|(?=不喝|不吃|不再喜欢|不喜欢|不爱|讨厌))"
            r"(不再喜欢|不喜欢|不爱|讨厌|不喝|不吃|喜欢|爱)(吃|喝|看|玩|做)?\s*(.{1,30})", clause)
        if preference:
            polarity, activity, fact = preference.groups()
            fact = re.sub(r"[了啦呀呢吧]$", "", fact).strip()
            label = ("讨厌" if polarity in {"不再喜欢", "不喜欢", "不爱", "讨厌", "不喝", "不吃"}
                     else "喜欢的食物" if activity in {"吃", "喝"}
                     else "兴趣爱好" if activity else "偏好")
            if _valid_fact(fact):
                add("L1", "preference", f"{label}:{fact}", fact, clause)
        habit = re.fullmatch(r"我(?:平时|经常|常常|一般|每天|习惯|通常)\s*(?:会|都|在)?\s*(.{2,30})", clause)
        if habit and not preference and _valid_fact(habit[1]):
            add("L1", "habit", "日常习惯", habit[1], clause, .75)
        recent = re.fullmatch(r"(?:我)?(?:最近|这段时间|最近几天)(?:一直|总是|都在|在)?\s*(玩|看|追|学习|准备|研究|做|用)\s*(.{1,24})", clause)
        if recent and _valid_fact(recent[2]):
            add("L1", "interest", f"近期{recent[1]}", recent[2], clause, .68, "implicit")
        if (re.match(r"^(?:我(?!们|朋友|同学|同事|的)|(?:今晚|今天|明天|周末)(?:准备|打算|计划|继续|要|想|在))", clause)
                and not preference and not recent):
            for word in IMPLICIT_INTEREST_HINTS:
                if word in clause:
                    add("L1", "interest", f"兴趣:{word}", word, clause, .6, "implicit")

        style_terms = ("别发日语", "不要发日语", "不准发日语", "别用日语", "不要用日语",
                       "别发外语", "不要发外语", "只说中文", "讲中文", "正常中文",
                       "别学我说话", "不要学我说话", "别复读", "不要复读",
                       "别主动发消息", "不要主动发消息", "没事别发消息", "少主动",
                       "别刷屏", "不要刷屏", "不要套话", "有逻辑")
        if (re.match(r"^(?:以后|之后|平时|请|别|不要|不准|只|讲|正常|没事|少)", clause)
                and (any(w in clause for w in style_terms) or (
                    any(w in clause for w in ("短句", "直接", "别绕"))
                    and any(w in clause for w in ("回复", "回答", "说话"))))):
            style_spans.append((clause, start, end))
        event_body = clause
        while match := TIME_HINT_PATTERN.match(event_body):
            event_body = event_body[match.end():].lstrip()
        if (TIME_HINT_PATTERN.search(clause) and _has_event_hint(clause)
                and re.match(r"^(?:我(?!们|朋友|同学|同事|的(?:朋友|同学|同事|家人))|是我的|有|要|会|准备|计划|打算|去|参加|生日|考试|面试|开会|出差|旅行|复习|报名|下周|下个?月|这周|周末)", event_body)):
            add("L2", "event", _event_key(clause), clause, clause)
    if style_spans:
        # Keep all explicit requirements in one message as one claim, so the
        # foreground and background passes cannot confirm different fragments.
        evidence = text[style_spans[0][1]:style_spans[-1][2]]
        add("L1", "communication_style", "回复方式",
            "，".join(_style_rule_value(clause) for clause, _, _ in style_spans), evidence)
    return operations


def _style_rule_value(text: str) -> str:
    # Keep the user's actual requirement; "short replies" does not imply
    # additional preferences, and "do not initiate" must not become "less often".
    return _clean_value(text)


class MemoryExtractionWorker:
    """有界、单线程的后台提取队列。"""

    def __init__(
        self,
        callback: Callable[[MemoryExtractionResult], None],
        *,
        enabled: bool = True,
        llm_enabled: bool = False,
        model: str = "qwen3:4b-instruct",
        base_url: str = "http://127.0.0.1:11434",
        api_key: str | None = None,
        timeout_seconds: float = 10.0,
        cooldown_seconds: float = 15.0,
        prompt_path: Path | None = None,
    ) -> None:
        self.callback = callback
        self.enabled = bool(enabled)
        self.llm_enabled = bool(llm_enabled)
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = str(api_key or "ollama")
        self.timeout_seconds = max(2.0, min(30.0, float(timeout_seconds)))
        self.cooldown_seconds = max(3.0, min(300.0, float(cooldown_seconds)))
        self.prompt_path = prompt_path
        self._queue: queue.Queue[MemoryExtractionRequest] = queue.Queue(maxsize=256)
        self._pending_conversations: set[str] = set()
        self._pending_lock = threading.Lock()
        self._last_model_at: dict[str, float] = {}
        # 模型增强只是旁路能力；连续超时后短暂熔断，避免画像线程反复占用网络、CPU 和连接数。
        self._model_failure_count = 0
        self._model_disabled_until = 0.0
        self._model_last_error = ""
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()

    def submit(self, request: MemoryExtractionRequest) -> bool:
        # 提取任务进入有界队列后立即返回；当前回复链路不等待 LLM 记忆提取。
        # 同一会话只允许一个 pending 任务，避免群聊高峰把后台队列堆满。
        if not self.enabled or not should_enqueue_memory(request.text):
            return False
        self._ensure_started()
        with self._pending_lock:
            # 同一会话只保留一个在途任务，避免群聊高峰把后台队列堆满。
            if request.conversation_id in self._pending_conversations:
                return False
            self._pending_conversations.add(request.conversation_id)
        try:
            self._queue.put_nowait(request)
            return True
        except queue.Full:
            with self._pending_lock:
                self._pending_conversations.discard(request.conversation_id)
            return False

    def status(self) -> dict[str, Any]:
        """返回轻量运行状态，供日志/调试面板查看，不触发模型加载。"""
        thread = self._thread
        return {
            "enabled": self.enabled,
            "llm_enabled": self.llm_enabled,
            "model": self.model,
            "queued": self._queue.qsize(),
            "running": bool(thread and thread.is_alive()),
            "last_model_at": max(self._last_model_at.values(), default=0.0),
            "model_disabled_until": self._model_disabled_until,
            "model_failure_count": self._model_failure_count,
            "model_last_error": self._model_last_error,
        }

    def _ensure_started(self) -> None:
        # 采用惰性单线程：没有需要提取的消息时不占线程，开始工作后保持一个
        # 顺序消费者，避免同一用户的画像更新出现竞态。
        with self._start_lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._run,
                name="atri-memory-extractor",
                daemon=True,
            )
            self._thread.start()

    def _run(self) -> None:
        while True:
            request = self._queue.get()
            try:
                operations = deterministic_operations(
                    request.text,
                    now=request.now,
                    visibility=request.visibility,
                    source_context=request.source_context,
                    scope_kind=request.scope_kind,
                )
                model_used = "deterministic"
                error = ""
                if self._can_use_model(request):
                    try:
                        if self._uses_local_ollama():
                            # 后台记忆不能与视觉同时加载本地大模型。拿不到锁时
                            # 直接保留确定性 L1/L2 提取，不阻塞也不影响回复链路。
                            with inference_resource_lease_sync(
                                f"memory:{self.model}",
                                timeout_seconds=0.0,
                            ):
                                try:
                                    operations.extend(self._model_operations(request))
                                finally:
                                    if not _keep_model_warm():
                                        self._unload_local_model()
                        else:
                            operations.extend(self._model_operations(request))
                        model_used = self.model
                        self._model_failure_count = 0
                        self._model_last_error = ""
                    except InferenceResourceBusyError:
                        # 这是预期的资源退让，不是模型故障；规则提取结果照常入库，
                        # 下一条满足冷却条件的消息仍可尝试模型增强。
                        pass
                    except Exception as exc:  # pragma: no cover - network/model dependent
                        error = str(exc)[:240]
                        self._model_failure_count += 1
                        self._model_last_error = error
                        LOGGER.warning(
                            "记忆提取模型调用失败 model=%s base_url=%s failures=%d error=%s",
                            self.model, self.base_url, self._model_failure_count, error,
                        )
                        if self._model_failure_count >= 2:
                            # 五分钟后自动试探一次；此期间仍保留规则提取，保证画像继续增长。
                            self._model_disabled_until = time.time() + 300.0
                operations = _deduplicate_operations(operations)
                # 即使模型失败也回调一次，让主服务记录诊断日志，而不是静默丢失。
                if operations or error:
                    self.callback(MemoryExtractionResult(request, tuple(operations), model_used, error))
            except Exception as exc:  # pragma: no cover - defensive worker boundary
                self.callback(MemoryExtractionResult(request, (), "deterministic", str(exc)[:240]))
            finally:
                with self._pending_lock:
                    self._pending_conversations.discard(request.conversation_id)
                self._queue.task_done()

    def _can_use_model(self, request: MemoryExtractionRequest) -> bool:
        if not self.llm_enabled:
            return False
        now = time.time()
        if now < self._model_disabled_until:
            return False
        previous = self._last_model_at.get(request.conversation_id, 0.0)
        if now - previous < self.cooldown_seconds:
            return False
        self._last_model_at[request.conversation_id] = now
        return True

    def _model_operations(self, request: MemoryExtractionRequest) -> list[dict[str, Any]]:
        prompt = load_prompt("memory_extraction")
        context = "\n".join(request.recent_context[-6:])[:1200]
        known = "；".join(request.known_memory[-12:])[:1000]
        user_content = (
            f"作用域：{request.scope_kind}\n"
            f"记忆主体：{request.subject_id}\n"
            f"可见范围：{request.visibility}\n"
            f"已有相关记忆：{known or '无'}\n"
            f"最近消息：{context or request.text[:1200]}\n"
            f"新消息：{request.text[:1200]}"
        )
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.1,
            # 260 会把 4~6 条 operation 的 JSON 截断在字符串中间，解析必然失败。
            # 800 仍然不够：一段历史里模型常给出 6~9 条，中文每条约 120~180 token，
            # 截断后整段 JSON 报废——日志里大量「未产出可用条目」都是这个原因。
            "max_tokens": 2000,
            "stream": False,
        }
        is_ollama = "127.0.0.1:11434" in self.base_url or "localhost:11434" in self.base_url
        is_deepseek_v4 = (
            "api.deepseek.com" in self.base_url.casefold()
            and self.model.casefold() in {"deepseek-v4-flash", "deepseek-v4-pro"}
        )
        if is_ollama:
            # Ollama 支持这两个扩展字段；云端 OpenAI 兼容服务不应收到 keep_alive。
            payload["response_format"] = {"type": "json_object"}
            if not _keep_model_warm():
                payload["keep_alive"] = "0"
        if is_deepseek_v4:
            # 画像提取只需要结构化事实，不需要深度思考链，避免后台任务拖慢或超时。
            payload["thinking"] = {"type": "disabled"}
        # 只认 /v1 会把 /v4（智谱）、/v3（部分代理）拼成 /v4/v1/chat/completions，
        # 直接 404。凡是已经以版本号结尾的，都当成 OpenAI 兼容根路径。
        if self.base_url.endswith("/chat/completions"):
            endpoint = self.base_url
        elif re.search(r"/v\d+$", self.base_url):
            endpoint = self.base_url + "/chat/completions"
        else:
            endpoint = self.base_url + "/v1/chat/completions"
        request_http = Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
            method="POST",
        )
        with urlopen(request_http, timeout=self.timeout_seconds) as response:
            body = json.loads(response.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"]
        operations = _normalise_model_operations(content, request)
        if not operations:
            # 静默丢弃是这套系统坏了两周没人发现的原因：模型返回了内容却一条
            # 都没落地时，必须留下可检索的证据。
            LOGGER.warning(
                "记忆提取模型未产出可用条目 model=%s conversation=%s raw=%r",
                self.model,
                request.conversation_id,
                str(content)[:240],
            )
        return operations

    def _uses_local_ollama(self) -> bool:
        lowered = self.base_url.casefold()
        return bool(
            "127.0.0.1:11434" in lowered
            or "localhost:11434" in lowered
            or "[::1]:11434" in lowered
        )

    def _unload_local_model(self) -> None:
        """显式卸载 OpenAI 兼容接口可能忽略 keep_alive 的本地模型。"""
        native_base = re.sub(r"/v1/?$", "", self.base_url.rstrip("/"))
        payload = json.dumps(
            {"model": self.model, "keep_alive": 0},
            ensure_ascii=False,
        ).encode("utf-8")
        request_http = Request(
            native_base + "/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(
                request_http,
                timeout=min(5.0, self.timeout_seconds),
            ):
                pass
        except (HTTPError, URLError, TimeoutError, OSError):
            pass


def _value_is_grounded(value: str, evidence: str) -> bool:
    """值必须和证据至少共享一个二字片段，挡掉"今天下雨了→所在地杭州"这类幻觉。

    归一化允许改写（"我的专业是计算机"→"计算机专业"），所以不能要求整串出现，
    只要求有可核对的交集。
    """
    clean = lambda s: re.sub(r"[\s，。！？、,.!?：:；;“”\"'（）()\[\]【】]", "", s or "")
    left, right = clean(value), clean(evidence)
    if not left:
        return False
    if len(left) < 2:
        return left in right
    return any(left[i:i + 2] in right for i in range(len(left) - 1))


def _collect_operations(data: Any) -> list[dict[str, Any]]:
    """把模型可能给出的三种外壳统一成 operation 列表。

    实测 glm-4-flash 会返回 ``[{ "operations": [...] }]``（数组包对象），
    而旧实现只认 ``{"operations": [...]}``，于是整批结果被静默丢弃。
    """
    if isinstance(data, dict):
        for key in ("operations", "items", "memories", "result", "data"):
            value = data.get(key)
            if isinstance(value, list):
                return [entry for entry in value if isinstance(entry, dict)]
            if isinstance(value, dict):
                nested = _collect_operations(value)
                if nested:
                    return nested
        return []
    if isinstance(data, list):
        collected: list[dict[str, Any]] = []
        for entry in data:
            if not isinstance(entry, dict):
                continue
            if isinstance(entry.get("operations"), list):
                collected.extend(child for child in entry["operations"] if isinstance(child, dict))
            elif isinstance(entry.get("operations"), dict):
                collected.extend(_collect_operations(entry))
            else:
                collected.append(entry)
        return collected
    return []


def _normalise_model_operations(content: Any, request: MemoryExtractionRequest) -> list[dict[str, Any]]:
    if isinstance(content, str):
        # 兼容模型把 JSON 放进 ```json ... ``` 或在前后附带一句说明的情况。
        fenced = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", content, flags=re.I | re.S)
        if fenced:
            content = fenced.group(1)
        else:
            match = re.search(r"(\{.*\}|\[.*\])", content, flags=re.S)
            if match:
                content = match.group(1)
    try:
        data = json.loads(content) if isinstance(content, str) else content
    except (TypeError, json.JSONDecodeError):
        return []
    raw_operations = _collect_operations(data)
    if not raw_operations:
        return []
    result: list[dict[str, Any]] = []
    for raw in raw_operations[:12]:
        if not isinstance(raw, dict):
            continue
        operation = str(raw.get("operation") or "NOOP").upper()
        layer = str(raw.get("layer") or "").upper()
        category = str(raw.get("category") or "").strip()
        if operation not in _OPERATION_NAMES or operation == "NOOP":
            continue
        key = _clean_value(raw.get("key"))[:80]
        value = _clean_value(raw.get("value"))[:120]
        # 层级由键的形状裁决，不听模型自报。实测模型会把「今天:修bug」这类
        # 事件标成 L1，于是按画像白名单校验，整批事件被当成非法键丢掉——
        # 这是「聊了很多但只记住几条」的主要原因。
        if operation != "DELETE":
            if _looks_like_l2_key(key):
                layer = "L2"
            elif layer == "L2" and key in _CANONICAL_KEYS:
                layer = "L1"
        # 键名先收敛，再判类别。模型自由发挥的键进不了合并，也不该出现在面板上。
        if operation != "DELETE":
            canonical_key = _model_key_allowed(layer, key)
            if not canonical_key:
                continue
            key = canonical_key
        # 模型常把「所在地」「日常习惯」这类中文键直接当 category 写；必须先按
        # 固定键裁决，再检查白名单，否则正确记忆会在归一化入口被整条丢掉。
        if layer == "L1" and key in _CANONICAL_CATEGORY:
            category = _CANONICAL_CATEGORY[key]
        allowed = _ALLOWED_L1 if layer == "L1" else _ALLOWED_L2 if layer == "L2" else set()
        if category not in allowed:
            continue
        if operation != "DELETE" and not _value_shape_ok(layer, key, value):
            continue
        if operation != "DELETE" and value.strip("，。!?~ ") in _EMPTY_VALUES:
            continue
        if not key or (operation != "DELETE" and not value) or _unsafe_value(value):
            continue
        # The host owns identity/scope. Evidence must resolve to the new message;
        # summaries, previous assistant replies and model-written quotations are
        # not independent evidence. Model-only interpretations need review.
        evidence = raw.get("evidence")
        if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 180:
            continue
        evidence = evidence.strip()
        span = evidence_span(request.text, evidence, request.scope_kind)
        if (span is None or _unsafe_value(evidence) or operation == "DELETE"
                or (key not in _GROUNDING_EXEMPT_KEYS and not _value_is_grounded(value, evidence))
                or (len(evidence) > 60 and not _PERSONAL_MARKER.search(evidence))
                or (layer == "L2" and _PAST_YEAR.search(evidence)
                    and not _FUTURE_OR_SELF.search(evidence))
                or (key == "回复方式" and not _STYLE_REQUEST.search(evidence))
                or (category in {"preference", "interest"} and _HOSTILE_SPEECH.search(evidence))
                or raw.get("subject_id", request.subject_id) != request.subject_id
                or (request.scope_kind == "group" and category == "profile_fact")):
            continue
        try:
            confidence = max(0.0, min(1.0, float(raw.get("confidence", 0.6))))
        except (TypeError, ValueError):
            confidence = 0.6
        direct_l1 = bool(
            layer == "L1"
            and key in _DIRECT_L1_KEYS
            and confidence >= 0.8
            and value != evidence
        )
        result.append(
            {
                "operation": operation,
                "layer": layer,
                "category": category,
                "key": key,
                "value": value,
                "confidence": confidence,
                "source_type": "model",
                "evidence": evidence,
                "evidence_start": span[0],
                "evidence_end": span[1],
                "subject_id": request.subject_id,
                "visibility": request.visibility,
                "source_context": request.source_context,
                "created_at": request.now,
                "updated_at": request.now,
                # L2 事件自带时间与过期语义，只要证据逐字命中，模型结果可以直接
                # 进 L2。L1 分两档：明确自述（第一人称/祈使 + 固定键 + 值不是整句）
                # 一次进 L1；从行为推断的仍进候选，等第二条独立证据再晋升。
                "promote": layer == "L2" or direct_l1,
                "candidate_only": not (layer == "L2" or direct_l1),
                "direct_l1": direct_l1,
            }
        )
    return result


def _deduplicate_operations(operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: dict[tuple[str, str, str], dict[str, Any]] = {}
    for operation in operations:
        key = (
            str(operation.get("layer")),
            str(operation.get("category")),
            str(operation.get("key")),
        )
        previous = result.get(key)
        if previous is None or (previous.get("source_type") != "explicit"
                and (operation.get("source_type") == "explicit"
                     or float(operation.get("confidence", 0.0)) >= float(previous.get("confidence", 0.0)))):
            result[key] = operation
    return list(result.values())


def _event_key(text: str) -> str:
    time_match = re.search(r"今天|明天|后天|大后天|\d{1,2}月\d{1,2}|\d{1,2}[点:：]", text)
    event = next((hint for hint in ("生日", "考试", "面试", "会议", "项目", "截止", "旅行") if hint in text), "事件")
    return f"{time_match.group(0) if time_match else '持续'}:{event}"


def _clean_value(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip(" ，。！？!?~～：:")


def _valid_fact(value: str) -> bool:
    return bool(value) and len(value) <= 30 and not any(marker in value for marker in ("你", "亚托莉", "这个", "那个", "什么", "…", "..."))


def _unsafe_value(value: str) -> bool:
    lower = value.lower()
    return any(marker.lower() in lower for marker in _SENSITIVE_MARKERS)


def _looks_like_l2_key(key: str) -> bool:
    """`今天:修bug` 这类「时间锚点:事件」无论模型标成哪一层，都是 L2 事件。"""
    match = re.match(r"^(.{1,12}?)\s*[:：]\s*(.{2,})$", str(key or ""))
    return bool(match and _L2_TIME_ANCHOR.match(match.group(1).strip()))


def _model_key_allowed(layer: str, key: str) -> str:
    """把模型给的键收敛到固定词表；返回空串表示这条不该记。

    模型输出是不可靠的：同一个事实它会换着名字写（`喜好`/`兴趣爱好`/`喜欢的活动`），
    也会给一句普通闲聊现编一个键（`鞋子`、`渠道`、`情感态度`）。键不收口，合并逻辑
    就永远攒不到第二条证据，面板上也是一堆各说各话的短语。
    """
    if not key:
        return ""
    if key in _CANONICAL_KEYS:
        return key
    alias = _KEY_ALIASES.get(key)
    if alias:
        return alias
    if layer == "L2":
        match = re.match(r"^(.{1,12}?)\s*[:：]\s*(.{2,})$", key)
        if match and _L2_TIME_ANCHOR.match(match.group(1).strip()):
            return key
        return ""
    if _TEMPLATE_KEY.match(key):
        return key
    return ""


def _value_shape_ok(layer: str, key: str, value: str) -> bool:
    """值必须是可复述的短事实，不是被截断的原句。

    `身份/专业` 豁免了证据逐字核对（允许「我在实验室做项目」→「研究员」这种概括），
    但这道豁免也放进来过「在华为应用市场下载的」「说啥类型的」——句尾助词和转折
    连词是最好用的判据，比继续加白名单稳。
    """
    text = value.strip()
    # 键收敛到固定词表后，这条就是 L1 事实，按 L1 的长度要求判；只有真正的
    # 「时间:事件」才要求写够一句完整描述（挡掉 `今天是小雪` 这种复述）。
    strict_l2 = layer == "L2" and key not in _CANONICAL_KEYS
    minimum = 6 if strict_l2 else 1
    if len(text) < minimum or len(text) > 24:
        return False
    if any(text.endswith(tail) for tail in _VALUE_TAILS):
        return False
    if any(mark in text for mark in _VALUE_MARKS):
        return False
    # 中文的「的」出现在短语中间，说明这里是被截下来的半个句子或转述
    # （「绪山真寻的星努力」是角色设定被当成用户身份写进来）。
    if "的" in text and len(text) > 6:
        return False
    # 称呼、所在地、身份这类值是专名，出现人称代词说明模型抄的是整句话。
    if key in {"称呼", "所在地", "身份/专业"} and _VALUE_PRONOUNS.search(text):
        return False
    if key == "身份/专业" and text.endswith(_ADJECTIVE_TAILS):
        return False
    # 身份键豁免了证据逐字核对，模型就把半句引用塞进来过（`繁 世上本没有路`）。
    # 身份是一个专名，不该带空格，也不该长到十几个字。
    if key == "身份/专业" and (len(text) > 10 or re.search(r"\s", text)):
        return False
    return True


__all__ = [
    "MemoryExtractionRequest",
    "MemoryExtractionResult",
    "MemoryExtractionWorker",
    "deterministic_operations",
    "should_enqueue_memory",
]
