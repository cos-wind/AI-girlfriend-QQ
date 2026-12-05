"""回复失败的归一化与轻量记录。

评测系统里有两种完全不同的「失败」：

* **回复失败**（``status='reply_failed'``）：这一轮没有产出可发送的回复。
  它不是评测结论，而是待排查的样本，因此**不进入 Judge 队列**。
* **评测失败**（``status='failed'``）：回复本身没问题，是 Judge 调用或维度
  配置出问题，可以重试。

两者混在同一个状态里会让「批量重试失败」把没有回答的样本塞给 Judge 打分，
也会让看板上的失败率失真，所以这里给出稳定分类和独立状态。

本模块**不依赖 asyncio、向量模型或 Judge 客户端**，桌面进程也能安全使用。
"""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger("atri.insights.failures")

#: 归类顺序敏感：先匹配更具体的原因，避免被泛化的关键词抢走。
#: 每条规则只描述「运维上要做什么」，不写进用户可见话术。
_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("gpu_busy", ("inferenceresourcebusy", "gpu 推理资源", "推理资源正被", "gpu_busy")),
    ("visual_unreliable", ("视觉材料未取得", "视觉识别不可靠", "视觉证据")),
    ("send_unconfirmed", ("onebot 未确认", "未确认消息发送", "未确认发送")),
    ("grounding_violation", ("证据范围", "未经证实", "未经核验的现实断言")),
    ("incomplete_reply", ("没有完整收尾", "未收尾")),
    ("guard_rejected", ("乱码或异常语言", "被判废", "判为乱码")),
    ("empty_reply", ("未产生可发送", "返回空结果", "返回空内容", "未生成有效回复", "空回复")),
    ("model_timeout", ("readtimeout", "timeout", "timed out", "超时")),
    ("connection_error", ("connecterror", "connection", "ssl", "certificate", "连接失败")),
    ("model_error", ("结构化模型请求失败", "模型接口错误", "http", "status code", "401", "502")),
)

#: code -> 中文短标签。前端直接展示标签，聚合与筛选用 code。
REPLY_FAILURE_LABELS: dict[str, str] = {
    "gpu_busy": "推理资源被占用",
    "visual_unreliable": "视觉识别不可靠",
    "send_unconfirmed": "发送未确认",
    "grounding_violation": "回复超出证据范围",
    "incomplete_reply": "回复未完整收尾",
    "guard_rejected": "回复被判为异常语言",
    "empty_reply": "未生成有效回复",
    "model_timeout": "模型响应超时",
    "connection_error": "连接失败",
    "model_error": "模型接口错误",
    "other": "其他原因",
}


def classify_reply_failure(error: Any) -> str:
    """把自由文本异常归一成稳定 code；未知原因绝不抛错。"""
    text = str(error or "").strip().lower()
    if not text:
        return "empty_reply"
    for code, keywords in _RULES:
        if any(keyword in text for keyword in keywords):
            return code
    return "other"


def failure_label(code: str) -> str:
    return REPLY_FAILURE_LABELS.get(str(code or ""), REPLY_FAILURE_LABELS["other"])


def record_desktop_reply_failure(
    database_path: Path | str,
    *,
    turn_id: str,
    conversation_id: str,
    question: str,
    answer: str = "",
    context: str = "",
    error: str = "",
    model_type: str = "chat",
    model_name: str = "",
) -> bool:
    """桌面进程写一条回复失败记录。

    桌面与控制台共用同一个 SQLite（WAL + busy_timeout），因此这里只做一次
    INSERT，**不启动 worker、不入队、不注册任何调度**，避免两个进程同时消费
    同一批评测任务。

    任何异常都返回 False：记录失败绝不能影响聊天本身。
    """
    reason = str(error or "").strip()
    if not reason:
        return False
    try:
        # 延迟导入，避免仅为了记一条失败就把评测运行时的重依赖拉进桌面进程。
        from evaluation.store import InsightsStore, utc_now

        store = InsightsStore(Path(database_path))
        with store._connect() as db:
            db.execute(
                """INSERT INTO evaluations
                (id, turn_id, conversation_id, group_id, question, answer, context,
                 source, model_type, model_name, status, judge_model, error,
                 failure_reason, created_at, completed_at)
                VALUES (?, ?, ?, '', ?, ?, ?, 'system', ?, ?, 'reply_failed', '',
                        ?, ?, ?, ?)""",
                (
                    _new_id(),
                    str(turn_id or ""),
                    str(conversation_id or ""),
                    str(question or "")[:12000],
                    str(answer or "")[:16000],
                    str(context or "")[:24000],
                    str(model_type or "chat")[:20],
                    str(model_name or "")[:160],
                    reason[:2000],
                    classify_reply_failure(reason),
                    utc_now(),
                    utc_now(),
                ),
            )
        return True
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        LOGGER.debug("桌面回复失败未能写入评测库：%s", exc)
        return False


def record_desktop_reply_failure_if_enabled(
    *,
    turn_id: str,
    conversation_id: str,
    question: str,
    answer: str = "",
    context: str = "",
    error: str = "",
    model_type: str = "chat",
    model_name: str = "",
) -> bool:
    """桌面聊天失败时调用；评测被关闭则直接跳过。

    库路径与开关只在首次调用时解析一次，之后复用（与 ``.env`` 启动时读取一次
    的既有约定保持一致）。
    """
    path, enabled = _evaluation_sink()
    if not enabled or path is None:
        return False
    return record_desktop_reply_failure(
        path,
        turn_id=turn_id,
        conversation_id=conversation_id,
        question=question,
        answer=answer,
        context=context,
        error=error,
        model_type=model_type,
        model_name=model_name,
    )


_SINK: tuple[Path | None, bool] | None = None
_EXECUTOR: Any = None


def submit_desktop_reply_failure(**payload: Any) -> None:
    """非阻塞提交一次桌面失败记录；调用方（聊天链路）绝不等 SQLite。"""
    global _EXECUTOR
    try:
        if _EXECUTOR is None:
            from concurrent.futures import ThreadPoolExecutor

            _EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="atri-reply-failure")
        _EXECUTOR.submit(record_desktop_reply_failure_if_enabled, **payload)
    except (RuntimeError, OSError, ValueError) as exc:
        LOGGER.debug("桌面失败记录提交被跳过：%s", exc)


def record_reply_degraded(
    database_path: Path | str,
    *,
    turn_id: str,
    conversation_id: str,
    question: str,
    answer: str = "",
    context: str = "",
    error: str = "",
    failure_reason: str = "",
    model_type: str = "chat",
    model_name: str = "",
) -> bool:
    """记录一次「守卫耗尽但已降级送达」。

    与 ``reply_failed`` 的关键区别：这一轮**有内容发出去了**。所以它不是待排查
    的空回复，而是质量信号——降级率升高说明语言守卫误杀变多，或输出上限不够。

    样本不进 Judge 队列：兜底话术是修复动作，不该参与人格打分。
    """
    reason = str(error or "").strip()
    if not reason:
        return False
    code = str(failure_reason or "").strip() or classify_reply_failure(reason)
    try:
        from evaluation.store import InsightsStore, utc_now

        store = InsightsStore(Path(database_path))
        with store._connect() as db:
            db.execute(
                """INSERT INTO evaluations
                (id, turn_id, conversation_id, group_id, question, answer, context,
                 source, model_type, model_name, status, judge_model, error,
                 failure_reason, created_at, completed_at)
                VALUES (?, ?, ?, '', ?, ?, ?, 'system', ?, ?, 'reply_degraded', '',
                        ?, ?, ?, ?)""",
                (
                    _new_id(),
                    str(turn_id or ""),
                    str(conversation_id or ""),
                    str(question or "")[:12000],
                    str(answer or "")[:16000],
                    str(context or "")[:24000],
                    str(model_type or "chat")[:20],
                    str(model_name or "")[:160],
                    reason[:2000],
                    code,
                    utc_now(),
                    utc_now(),
                ),
            )
        return True
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        LOGGER.debug("回复降级记录未能写入评测库：%s", exc)
        return False


def submit_reply_degraded(**payload: Any) -> None:
    """非阻塞提交一次降级记录；回复已经发出去了，绝不等 SQLite。"""
    global _EXECUTOR
    try:
        path, enabled = _evaluation_sink()
        if not enabled or path is None:
            return
        if _EXECUTOR is None:
            from concurrent.futures import ThreadPoolExecutor

            _EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="atri-reply-degraded")
        _EXECUTOR.submit(record_reply_degraded, path, **payload)
    except (RuntimeError, OSError, ValueError) as exc:
        LOGGER.debug("降级记录提交被跳过：%s", exc)


def record_desktop_evaluation(
    database_path: Path | str,
    *,
    turn_id: str,
    conversation_id: str,
    question: str,
    answer: str = "",
    context: str = "",
    history: list[dict[str, str]] | None = None,
    scenario: str = "private",
    model_type: str = "chat",
    model_name: str = "",
    queued_ceiling: int = 500,
) -> bool:
    """桌面成功回复写一条 ``queued`` 评测记录。

    桌面进程**不启动 worker**（会和 QQ 主进程抢同一批样本），只把样本落库；
    常驻评测服务启动或运行时会把 ``queued`` 记录拉进自己的队列。
    ``queued_ceiling`` 是堆积保护：主进程长期不在时不要让待处理无限增长。
    """
    if not str(question or "").strip() or not str(answer or "").strip():
        return False
    try:
        from evaluation.store import InsightsStore, _json, utc_now

        store = InsightsStore(Path(database_path))
        with store._connect() as db:
            pending = int(
                db.execute(
                    "SELECT COUNT(*) FROM evaluations WHERE status IN ('queued','running')"
                ).fetchone()[0]
            )
            if pending >= max(1, int(queued_ceiling)):
                LOGGER.debug("待评测记录已达上限 %s，桌面样本跳过", pending)
                return False
            db.execute(
                """INSERT INTO evaluations
                (id, turn_id, conversation_id, group_id, question, answer, context,
                 source, model_type, model_name, status, judge_model, history_json,
                 scenario, created_at)
                VALUES (?, ?, ?, '', ?, ?, ?, 'system', ?, ?, 'queued', '',
                        ?, ?, ?)""",
                (
                    _new_id(),
                    str(turn_id or ""),
                    str(conversation_id or ""),
                    str(question or "")[:12000],
                    str(answer or "")[:16000],
                    str(context or "")[:24000],
                    str(model_type or "chat")[:20],
                    str(model_name or "")[:160],
                    _json(list(history or [])[-6:]),
                    str(scenario or "")[:20],
                    utc_now(),
                ),
            )
        return True
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        LOGGER.debug("桌面样本未能写入评测库：%s", exc)
        return False


def submit_desktop_evaluation(**payload: Any) -> None:
    """非阻塞提交一次桌面成功样本；聊天链路绝不等 SQLite。"""
    global _EXECUTOR
    try:
        path, enabled = _evaluation_sink()
        if not enabled or path is None:
            return
        if _EXECUTOR is None:
            from concurrent.futures import ThreadPoolExecutor

            _EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="atri-reply-failure")
        _EXECUTOR.submit(record_desktop_evaluation, path, **payload)
    except (RuntimeError, OSError, ValueError) as exc:
        LOGGER.debug("桌面样本提交被跳过：%s", exc)


def _evaluation_sink() -> tuple[Path | None, bool]:
    global _SINK
    if _SINK is None:
        # 测试进程里 SharedCoreChatClient 会被大量假配置驱动，绝不能让它们写进
        # 真实评测库；由 pytest 自己维护的变量判定，而不是另造开关。
        if os.environ.get("PYTEST_CURRENT_TEST"):
            _SINK = (None, False)
            return _SINK
        try:
            from evaluation.config import InsightsConfig

            config = InsightsConfig.from_env()
            _SINK = (
                config.database_path,
                bool(config.evaluation_enabled and config.system_evaluation_enabled),
            )
        except Exception as exc:  # 配置损坏只影响记录，不影响聊天
            LOGGER.debug("桌面评测配置解析失败：%s", exc)
            _SINK = (None, False)
    return _SINK


def _new_id() -> str:
    import uuid

    return uuid.uuid4().hex
