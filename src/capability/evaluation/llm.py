"""DeepSeek/OpenAI 兼容的结构化输出客户端。

判官接口不是总能立刻返回：免费档常见 429，本地模型在冷启动时会 502。
这里的目标是**"限流不等于配置错误"**：

* 429 / 5xx / 网络错误属于可重试的暂时故障，做有限次退避重试；
* 鉴权、额度、请求格式错误不重试，避免无意义地消耗配额；
* 重试耗尽后抛出带状态码与响应摘要的错误，别让 ``error`` 字段只剩一句
  "结构化模型请求失败："。
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

import httpx

from atri_bot.llm_tools.ollama_completion import is_local_endpoint
from atri_shared.networking import tls_context
from atri_shared.runtime.inference_lock import InferencePriority, inference_resource_lease
from atri_shared.runtime.services import ensure_ollama_service, release_ollama_model


#: 429 的退避阶梯（秒）。免费档约 1 QPS，逐级拉长比"立刻重试"有效。
RATE_LIMIT_BACKOFF: tuple[float, ...] = (2.0, 8.0, 30.0)
#: 5xx / 网络抖动只给一次机会，避免把服务故障当成限流反复打。
TRANSIENT_BACKOFF_SECONDS = 3.0
NETWORK_BACKOFF_SECONDS = 2.0
#: Judge 一次要输出多个维度，2200 token 容易截断；调用方可覆盖。
DEFAULT_MAX_TOKENS = 3200


class JudgeRateLimited(RuntimeError):
    """判官接口连续返回 429；调用方应暂停队列而不是继续消耗样本。"""

    def __init__(self, message: str, *, retry_after: float = 0.0) -> None:
        super().__init__(message)
        self.retry_after = float(retry_after or 0.0)


async def _backoff(seconds: float) -> None:
    """退避等待；独立成函数便于测试注入，不产生真实等待。"""
    await asyncio.sleep(max(0.0, float(seconds)))


def parse_json_object(raw: str) -> dict[str, Any]:
    """容忍 Markdown 代码围栏，但拒绝非对象结果。"""
    value = str(raw or "").strip()
    if value.startswith("```"):
        value = value.strip("`").strip()
        if value.lower().startswith("json"):
            value = value[4:].strip()
    # 少数兼容服务会在 JSON 前后补一句话，安全地截取最外层对象。
    if not value.startswith("{") and "{" in value and "}" in value:
        value = value[value.find("{") : value.rfind("}") + 1]
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise ValueError("模型结构化输出不是 JSON 对象")
    return parsed


def _shares_chat_model(model: str) -> bool:
    """评测模型是否就是前台聊天用的那个本地模型。"""

    chat_model = str(os.environ.get("OPENAI_MODEL") or "").strip()
    return bool(chat_model) and chat_model == str(model or "").strip()


def _describe_http_error(exc: httpx.HTTPStatusError) -> str:
    """保留状态码和响应摘要——排查时"429"和空字符串的差别很大。"""
    response = exc.response
    try:
        body = str(response.text or "").strip().replace("\n", " ")[:200]
    except Exception:  # 响应体不可读时不影响错误信息
        body = ""
    detail = f"HTTP {response.status_code}"
    return f"{detail}: {body}" if body else detail


def _retry_after_seconds(exc: httpx.HTTPStatusError) -> float:
    try:
        raw = str(exc.response.headers.get("Retry-After") or "").strip()
    except Exception:
        return 0.0
    try:
        # 只接受秒数形式；HTTP-date 形式按 0 处理，交给固定阶梯。
        return max(0.0, min(120.0, float(raw)))
    except (TypeError, ValueError):
        return 0.0


class StructuredLLMClient:
    def __init__(self, *, base_url: str, api_key: str, model: str, timeout: float) -> None:
        self.base_url = str(base_url).rstrip("/")
        self.api_key = str(api_key)
        self.model = str(model)
        self.timeout = float(timeout)

    async def _post_completion(self, client, *, headers, payload):
        url = f"{self.base_url}/chat/completions"
        if not is_local_endpoint(self.base_url):
            return await client.post(url, headers=headers, json=payload)
        # Evaluation and summaries share the same GPU as foreground chat.
        # Yield between JSON-format attempts so queued chat can run first.
        async with inference_resource_lease(
            f"insights:{self.model}",
            timeout_seconds=self.timeout,
            priority=InferencePriority.BACKGROUND,
        ):
            if not await ensure_ollama_service(timeout_seconds=15.0):
                raise RuntimeError("本地评测模型服务暂时不可用")
            try:
                return await client.post(url, headers=headers, json=payload)
            finally:
                # ⛔ 评测模型和聊天模型是同一个本地模型时，卸载会连带踢掉聊天模型，
                # 下一轮用户消息又要冷加载（实测 qwen3:4b 约 15 秒），表现为
                # 「回复要等一分钟」。只有评测用独立模型时才卸载。
                if not _shares_chat_model(self.model):
                    await release_ollama_model(self.model, self.base_url)

    async def check_connection(self) -> None:
        """验证凭据和接口可达性，不发送评测正文也不消耗模型额度。"""
        if not self.api_key:
            raise RuntimeError("未配置 EVALUATION_API_KEY 或 DEEPSEEK_API_KEY")
        headers = {"Authorization": f"Bearer {self.api_key}"}
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout, connect=min(10.0, self.timeout)),
            verify=tls_context(),
        ) as client:
            response = await client.get(f"{self.base_url}/models", headers=headers)
            if response.status_code == 401:
                raise RuntimeError("DeepSeek API Key 无效或已过期（HTTP 401），请重新配置")
            if response.status_code == 429:
                raise JudgeRateLimited("判官接口限流（HTTP 429），请稍后再试")
            response.raise_for_status()

    async def complete_json(
        self,
        *,
        system: str,
        prompt: str,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """请求结构化 JSON。

        ``meta`` 用于回传耗时与 token 用量（调用方传入 dict 即被填充），
        避免为了统计再额外请求一次。
        """
        if not self.api_key:
            raise RuntimeError("未配置 EVALUATION_API_KEY 或 DEEPSEEK_API_KEY")
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        started = time.monotonic()
        last_error: Exception | None = None
        format_retries = 0
        transport_retries = 0
        rate_limit_hits = 0
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout, connect=min(10.0, self.timeout)),
            verify=tls_context(),
        ) as client:
            while True:
                payload: dict[str, Any] = {
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": system},
                        {
                            "role": "user",
                            "content": prompt
                            + ("\n\n再次强调：仅输出一个完整 JSON 对象，不能输出 Markdown。" if format_retries else ""),
                        },
                    ],
                    "temperature": 0.0,
                    "max_tokens": int(max_tokens),
                }
                if format_retries == 0:
                    payload["response_format"] = {"type": "json_object"}
                try:
                    response = await self._post_completion(client, headers=headers, payload=payload)
                    response.raise_for_status()
                    data = response.json()
                    choice = (data.get("choices") or [{}])[0]
                    message = choice.get("message") or {}
                    content = str(message.get("content") or "").strip()
                    if not content:
                        raise ValueError("判官返回了空的 JSON content")
                    parsed = parse_json_object(content)
                    if meta is not None:
                        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
                        meta.update(
                            {
                                "latency_ms": int((time.monotonic() - started) * 1000),
                                "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                                "completion_tokens": int(usage.get("completion_tokens") or 0),
                                "retries": rate_limit_hits + transport_retries + format_retries,
                            }
                        )
                    return parsed
                except httpx.HTTPStatusError as exc:
                    last_error = exc
                    status = exc.response.status_code
                    if status == 429:
                        rate_limit_hits += 1
                        if rate_limit_hits > len(RATE_LIMIT_BACKOFF):
                            raise JudgeRateLimited(
                                f"判官接口连续限流：{_describe_http_error(exc)}",
                                retry_after=_retry_after_seconds(exc),
                            ) from exc
                        delay = _retry_after_seconds(exc) or RATE_LIMIT_BACKOFF[rate_limit_hits - 1]
                        await _backoff(delay)
                        continue
                    # 只有 JSON 格式类错误值得换一次格式再试。
                    if status in {400, 422} and format_retries == 0:
                        format_retries += 1
                        continue
                    # 服务端 5xx 是一次性抖动，给一次机会；鉴权/额度不重试。
                    if 500 <= status < 600 and transport_retries == 0:
                        transport_retries += 1
                        await _backoff(TRANSIENT_BACKOFF_SECONDS)
                        continue
                    raise RuntimeError(
                        f"结构化模型请求失败：{_describe_http_error(exc)}"
                    ) from exc
                except httpx.RequestError as exc:
                    last_error = exc
                    if transport_retries == 0 and not isinstance(exc, httpx.TimeoutException):
                        transport_retries += 1
                        await _backoff(NETWORK_BACKOFF_SECONDS)
                        continue
                    raise RuntimeError(
                        f"结构化模型请求失败：{type(exc).__name__}: {exc}"
                    ) from exc
                except (KeyError, TypeError, ValueError) as exc:
                    last_error = exc
                    if format_retries == 0:
                        format_retries += 1
                        continue
                    raise RuntimeError(
                        f"结构化模型请求失败：{type(exc).__name__}: {exc}"
                    ) from exc
        # while True 只在 return / raise 时退出；保留兜底以安抚类型检查。
        raise RuntimeError(
            f"结构化模型请求失败：{type(last_error).__name__}: {last_error}"
            if last_error
            else "结构化模型请求失败：未知原因"
        )
