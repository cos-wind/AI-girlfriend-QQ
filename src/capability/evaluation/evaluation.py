"""不阻塞主回复流程的评测队列。"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import time
from dataclasses import dataclass
from typing import Any

from evaluation.config import InsightsConfig
from evaluation.embeddings import SemanticEncoder
from evaluation.llm import JudgeRateLimited, StructuredLLMClient
from evaluation.metrics import (
    METRIC_REGISTRY,
    RUBRIC_VERSION,
    build_judge_prompt,
    enabled_metrics,
    normalize_judge_result,
)
from evaluation.store import InsightsStore


LOGGER = logging.getLogger("atri.insights.evaluation")

#: 单个维度参与总分时的下限（0~5 分制）。
#: 几何均值对 0 极敏感：以前一个 0 分维度会把总分直接打成 0，
#: 结果"回复略长"和"完全答错"在趋势图上无法区分。
MIN_DIMENSION_SCORE = 0.6


def _metric_weight(name: str) -> float:
    spec = METRIC_REGISTRY.get(name)
    if spec is None:
        return 1.0
    return float(spec.weight)


def calculate_overall_score(scores: dict[str, dict[str, Any]]) -> float | None:
    """使用加权几何均值汇总分数，避免高分维度掩盖关键风险维度。

    算术平均会让一个 1 分的维度被多个 5 分维度"冲淡"；几何均值对低分更敏感。
    护栏维度（gate）不计入：它们是一票否决项，混进均值只会稀释其它维度的信息。
    缺失维度不参与计算，兼容可插拔评测。
    """
    weighted_log = 0.0
    total_weight = 0.0
    for name, item in scores.items():
        spec = METRIC_REGISTRY.get(name)
        if spec is not None and spec.gate:
            continue
        if not isinstance(item, dict) or item.get("score") is None:
            continue
        try:
            value = max(0.0, min(5.0, float(item["score"])))
        except (TypeError, ValueError):
            continue
        weight = _metric_weight(name)
        if weight <= 0:
            continue
        total_weight += weight
        # 保留极小值下限，避免单维 0 分把整条记录打成 0。
        weighted_log += weight * math.log(max(value / 5.0, MIN_DIMENSION_SCORE / 5.0))
    if total_weight <= 0:
        return None
    return round(5.0 * math.exp(weighted_log / total_weight), 4)


@dataclass(frozen=True)
class EvaluationSample:
    turn_id: str
    conversation_id: str
    group_id: str
    question: str
    answer: str
    context: str = ""
    #: 最近几轮的对话，形如 ``[{"role": "user"|"atri", "content": "..."}]``。
    #: 没有历史时 Judge 会把"承接上一轮"的回复判成答非所问。
    history: tuple[dict[str, str], ...] = ()
    #: group / private / proactive，决定长度与主动性的评分标准。
    scenario: str = ""
    # system=ATRi 实际回复自动采集；model=WebUI 手动提交的模型评测样本。
    source: str = "system"
    # 评测所使用的能力分类：chat / vision / voice。
    model_type: str = "chat"
    model_name: str = ""
    #: 发出这条回复的 QQ 号。默认账号沿用全局库，历史多账号的记录会混在同一张表，
    #: 没有它前端就无法说明"这条到底是不是当前账号说的"。
    self_id: str = ""


def context_from_tool_context(tool_context: Any | None) -> str:
    """把现有工具/RAG 对象投影成稳定文本，不让评测模块依赖其具体类型。"""
    if tool_context is None:
        return ""
    prompt_context = getattr(tool_context, "prompt_context", None)
    if callable(prompt_context):
        with contextlib.suppress(Exception):
            value = str(prompt_context() or "").strip()
            if value:
                return value[:24000]
    material = getattr(tool_context, "material_context", None)
    if material is not None and material is not tool_context:
        nested = context_from_tool_context(material)
        if nested:
            return nested
    parts: list[str] = []
    for name in ("findings", "limitations"):
        values = getattr(tool_context, name, None)
        if isinstance(values, (list, tuple)):
            parts.extend(str(value) for value in values if str(value).strip())
    return "\n".join(parts)[:24000]


def format_history(raw: Any, limit: int = 6) -> str:
    """把 history_json 渲染成 Judge 可读的简短对话。"""
    items: list[Any] = []
    if isinstance(raw, str) and raw.strip():
        try:
            items = json.loads(raw)
        except (TypeError, ValueError):
            items = []
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    lines: list[str] = []
    for item in items[-limit:]:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()[:300]
        if not content:
            continue
        role = str(item.get("role") or "user")
        speaker = "亚托莉" if role in {"atri", "assistant", "bot"} else "用户"
        lines.append(f"{speaker}：{content}")
    return "\n".join(lines)


class EvaluationService:
    def __init__(self, store: InsightsStore, config: InsightsConfig) -> None:
        self.store = store
        self.config = config
        self._queue: asyncio.Queue[str] = asyncio.Queue(maxsize=config.evaluation_queue_size)
        self._workers: list[asyncio.Task[None]] = []
        self._persistence_tasks: set[asyncio.Task[Any]] = set()
        self._encoder = SemanticEncoder(
            config.embedding_model, local_only=config.embedding_local_only
        )
        self._semantic_warning_emitted = False
        # 限流熔断状态：连续 429 到达阈值就暂停消费，避免把整批样本消耗成失败记录。
        self._consecutive_rate_limits = 0
        self._paused_until = 0.0
        self._pause_reason = ""
        self._rate_limited_total = 0
        self._last_rate_limit_at = ""

    async def start(self) -> None:
        if self._workers:
            return
        self._workers = [
            asyncio.create_task(self._worker(index), name=f"atri-evaluation-{index}")
            for index in range(self.config.evaluation_workers)
        ]
        # 先启动消费者再恢复持久化队列，避免待恢复记录超过 queue_size 时启动死锁。
        for evaluation_id in await asyncio.to_thread(self.store.queued_evaluation_ids):
            await self._queue.put(evaluation_id)

    def submit(self, sample: EvaluationSample) -> None:
        """只调度持久化任务并立即返回；调用方不会等待 SQLite 或模型。"""
        if not self._can_submit(sample) or not sample.question.strip() or not sample.answer.strip():
            return
        task = asyncio.create_task(self._persist_and_enqueue(sample))
        self._persistence_tasks.add(task)
        task.add_done_callback(self._persistence_tasks.discard)
        task.add_done_callback(self._log_task_error)

    def submit_failure(self, sample: EvaluationSample, error: str) -> None:
        """旁路记录一次未发送回复；不进入 Judge 队列，也不阻塞聊天。"""
        if not self._can_submit(sample) or not sample.question.strip():
            return
        task = asyncio.create_task(self._persist_failure(sample, error))
        self._persistence_tasks.add(task)
        task.add_done_callback(self._persistence_tasks.discard)
        task.add_done_callback(self._log_task_error)

    async def enqueue(self, sample: EvaluationSample) -> str:
        """为 WebUI 手动评测同步返回记录 ID；模型评测不阻塞机器人主流程。"""
        if not self._can_submit(sample):
            raise RuntimeError("当前评测模式未启用")
        if not sample.question.strip() or not sample.answer.strip():
            raise ValueError("问题和回答不能为空")
        evaluation_id = await asyncio.to_thread(
            self.store.create_evaluation,
            turn_id=sample.turn_id,
            conversation_id=sample.conversation_id,
            group_id=sample.group_id,
            question=sample.question,
            answer=sample.answer,
            context=sample.context,
            history=list(sample.history),
            scenario=sample.scenario,
            judge_model=self.config.judge_model,
            source=sample.source,
            model_type=sample.model_type,
            model_name=sample.model_name,
            self_id=sample.self_id,
        )
        await self._queue.put(evaluation_id)
        return evaluation_id

    def _can_submit(self, sample: EvaluationSample) -> bool:
        if not self.config.evaluation_enabled:
            return False
        if sample.source == "model":
            return self.config.model_evaluation_enabled
        return self.config.system_evaluation_enabled

    async def _persist_and_enqueue(self, sample: EvaluationSample) -> None:
        evaluation_id = await asyncio.to_thread(
            self.store.create_evaluation,
            turn_id=sample.turn_id,
            conversation_id=sample.conversation_id,
            group_id=sample.group_id,
            question=sample.question,
            answer=sample.answer,
            context=sample.context,
            history=list(sample.history),
            scenario=sample.scenario,
            source=sample.source,
            model_type=sample.model_type,
            model_name=sample.model_name,
            judge_model=self.config.judge_model,
            self_id=sample.self_id,
        )
        await self._queue.put(evaluation_id)

    async def _persist_failure(self, sample: EvaluationSample, error: str) -> None:
        # 回复失败不是评测结论：单独状态、不评分、不进重试队列。
        await asyncio.to_thread(
            self.store.record_reply_failure,
            turn_id=sample.turn_id,
            conversation_id=sample.conversation_id,
            group_id=sample.group_id,
            question=sample.question,
            answer=sample.answer,
            context=sample.context,
            error=str(error or "回复失败")[:2000],
            source=sample.source,
            model_type=sample.model_type,
            model_name=sample.model_name,
            self_id=sample.self_id,
        )

    async def retry(self, evaluation_id: str) -> bool:
        changed = await asyncio.to_thread(self.store.retry_evaluation, evaluation_id)
        if changed:
            await self._queue.put(evaluation_id)
        return changed

    async def retry_failed(self, source: str = "") -> int:
        """批量重试失败记录；通常在修正 Judge Key 后使用。"""
        ids = await asyncio.to_thread(self.store.failed_evaluation_ids, source)
        count = 0
        for evaluation_id in ids:
            if await asyncio.to_thread(self.store.retry_evaluation, evaluation_id):
                await self._queue.put(evaluation_id)
                count += 1
        return count

    def _pause_remaining(self) -> float:
        return max(0.0, self._paused_until - time.monotonic())

    def _register_rate_limit(self, exc: JudgeRateLimited) -> None:
        """连续限流达到阈值就暂停队列；这是保护而不是绕过。"""
        self._consecutive_rate_limits += 1
        self._rate_limited_total += 1
        self._last_rate_limit_at = time.strftime("%Y-%m-%dT%H:%M:%S")
        threshold = int(self.config.judge_rate_limit_threshold or 0)
        if threshold <= 0 or self._consecutive_rate_limits < threshold:
            return
        pause = float(self.config.judge_pause_seconds or 0)
        if pause <= 0:
            return
        # 判官给了 Retry-After 就以它为准，但不超过配置上限。
        if exc.retry_after:
            pause = max(pause, min(float(self.config.judge_pause_seconds), exc.retry_after))
        self._paused_until = time.monotonic() + pause
        self._pause_reason = f"判官连续限流 {self._consecutive_rate_limits} 次"
        self._consecutive_rate_limits = 0
        LOGGER.warning("评测队列暂停 %.0f 秒：%s（%s）", pause, self._pause_reason, exc)

    async def _worker(self, index: int) -> None:
        while True:
            # 熔断期间不取任务，样本留在队列里等恢复，不消耗成失败记录。
            pause = self._pause_remaining()
            if pause > 0:
                await asyncio.sleep(min(pause, 5.0))
                continue
            evaluation_id = await self._queue.get()
            try:
                await self._evaluate(evaluation_id)
            except JudgeRateLimited as exc:
                self._register_rate_limit(exc)
                LOGGER.warning("评测被限流：id=%s %s", evaluation_id, exc)
                await asyncio.to_thread(
                    self.store.fail_evaluation,
                    evaluation_id,
                    str(exc),
                    "judge_rate_limited",
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning("回复评测失败：id=%s error=%s", evaluation_id, exc)
                await asyncio.to_thread(self.store.fail_evaluation, evaluation_id, str(exc))
            finally:
                self._queue.task_done()
            # 免费档判官约 1 QPS；没有间隔会让重试阶梯形同虚设。
            interval = float(self.config.evaluation_min_interval_seconds or 0.0)
            if interval > 0:
                await asyncio.sleep(interval)

    async def _evaluate(self, evaluation_id: str) -> None:
        record = await asyncio.to_thread(self.store.evaluation_input, evaluation_id)
        if not record:
            return
        await asyncio.to_thread(self.store.mark_evaluation_running, evaluation_id)
        # 记忆类维度需要更早的对话才能判断，没有历史就直接不评：
        # 空数据上照样给满分会把总分整体往上抬，这正是有据性维度被淘汰的原因。
        history_text = format_history(record["history_json"])
        metrics = tuple(
            metric
            for metric in enabled_metrics(self.config.dimensions)
            if not (metric.requires_history and not history_text.strip())
        )
        if not metrics:
            raise RuntimeError("没有启用任何评测维度")
        client = StructuredLLMClient(
            base_url=self.config.judge_base_url,
            api_key=self.config.judge_api_key,
            model=self.config.judge_model,
            timeout=self.config.judge_timeout_seconds,
        )
        system, prompt = build_judge_prompt(
            question=str(record["question"]),
            answer=str(record["answer"]),
            context=str(record["context"] or ""),
            metrics=metrics,
            scenario=str(record["scenario"] or ""),
            history=history_text,
        )
        meta: dict[str, Any] = {}
        judge_payload = await client.complete_json(system=system, prompt=prompt, meta=meta)
        scores, issues = normalize_judge_result(judge_payload, metrics)

        semantic: float | None = None
        if self.config.semantic_enabled:
            try:
                semantic = await asyncio.to_thread(
                    self._encoder.similarity,
                    str(record["question"]),
                    str(record["answer"]),
                )
            except Exception as exc:
                if not self._semantic_warning_emitted:
                    LOGGER.warning("语义相似度辅助暂不可用：%s", exc)
                    self._semantic_warning_emitted = True

        # 语义相似度只作参考：它衡量的是字面接近，混进人设维度会把
        # 角色化短回复系统性地压成低分，而且让分数无法解释。
        if semantic is not None:
            for name in ("moment_relevance", "relevancy"):
                item = scores.get(name)
                if isinstance(item, dict):
                    item.setdefault("metadata", {})["semantic_similarity"] = round(semantic, 4)

        overall = calculate_overall_score(scores)
        prompt_hash = hashlib.sha256(f"{system}\n{prompt}".encode("utf-8", "replace")).hexdigest()[:12]
        await asyncio.to_thread(
            self.store.complete_evaluation,
            evaluation_id,
            scores=scores,
            semantic_similarity=semantic,
            overall_score=overall,
            issues=issues,
            judge_meta={
                "rubric_version": RUBRIC_VERSION,
                "prompt_hash": prompt_hash,
                "temperature": 0.0,
                "latency_ms": int(meta.get("latency_ms") or 0),
                "judge_tokens": int(meta.get("prompt_tokens") or 0)
                + int(meta.get("completion_tokens") or 0),
            },
        )
        # 成功一次就把连续限流计数清零，熔断只针对持续限流。
        self._consecutive_rate_limits = 0
        LOGGER.info("回复评测完成：id=%s overall=%s", evaluation_id, overall)

    async def close(self) -> None:
        if self._persistence_tasks:
            await asyncio.gather(*tuple(self._persistence_tasks), return_exceptions=True)
        for task in self._workers:
            task.cancel()
        for task in self._workers:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._workers.clear()

    @staticmethod
    def _log_task_error(task: asyncio.Task[Any]) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            error = task.exception()
            if error is not None:
                LOGGER.warning("评测任务入队失败：%s", error)

    def status(self) -> dict[str, Any]:
        pause = self._pause_remaining()
        return {
            "enabled": self.config.evaluation_enabled,
            "judge_ready": self.config.judge_ready,
            "model": self.config.judge_model,
            "rubric_version": RUBRIC_VERSION,
            "dimensions": list(self.config.dimensions),
            "semantic_enabled": self.config.semantic_enabled,
            "queue_size": self._queue.qsize(),
            "workers": len(self._workers),
            "paused": pause > 0,
            "paused_seconds": int(pause),
            "pause_reason": self._pause_reason if pause > 0 else "",
            "rate_limited_total": self._rate_limited_total,
            "last_rate_limit_at": self._last_rate_limit_at,
        }
