"""Model transport for derived knowledge, sharing the existing inference queue."""
from contextlib import ExitStack
from dataclasses import replace
import logging

import httpx

from atri_bot.llm_tools import ollama_completion
from atri_shared.runtime.inference_lock import InferencePriority, inference_resource_lease_sync

LOGGER = logging.getLogger("atri.knowledge")

# 远端模型不可用时的本地兜底。智谱的免费档长期 429（1305 访问量过大 /
# 1302 账户限流），付费模型又是 1113 余额不足，整理会一条都出不来；
# 本地 Ollama 免费且不限流，用它换速度与稳定性，代价是引用原文更容易走样，
# 所以 validate_result 对「不够逐字」的卡片是丢弃而不是整批失败。
FALLBACK_BASE_URL = "http://127.0.0.1:11434/v1"
FALLBACK_MODEL = "qwen3:4b-instruct"


def _fallback_config(config):
    settings = {'openai_base_url': FALLBACK_BASE_URL, 'openai_model': FALLBACK_MODEL,
                'openai_api_key': 'ollama'}
    try:
        return replace(config, **settings)
    except TypeError:
        # 测试与插件会传 SimpleNamespace 之类的非 dataclass 配置。
        from types import SimpleNamespace
        return SimpleNamespace(**{**vars(config), **settings})


def _complete_once(config, payload, *, task):
    from atri_bot import chat_activity
    local = ollama_completion.is_local_endpoint(config.openai_base_url)
    with ExitStack() as stack:
        if local:
            # 聊天回复在等模型时，后台整理先让路，避免它拿着锁跑完整段。
            chat_activity.wait_idle(120)
            stack.enter_context(inference_resource_lease_sync(
                f'knowledge-{task}:{config.openai_model}', timeout_seconds=35,
                priority=InferencePriority.BACKGROUND))
        # 冷加载一个 4B 模型实测要 35–40 秒（磁盘读 4 GB 权重），再叠上最长
        # 3500 字的卡片输出，60 秒预算会在「模型还没热起来」时就超时，被记成
        # 「模型整理请求失败」。后台任务等得起，给到 180 秒。
        client = stack.enter_context(httpx.Client(timeout=180, trust_env=not local))
        profile = (ollama_completion.load_profile(client, config.openai_base_url, config.openai_model)
                   if local else None)
        if local:
            # Knowledge JSON retains its original structured-output allowance.
            # The shorter interactive-chat cap would cut multi-card responses.
            profile = replace(profile or ollama_completion.ModelProfile(),
                              output_limit=int(payload['max_tokens']))
        url, body, native = ollama_completion.prepare(config.openai_base_url, payload, profile=profile)
        response = client.post(url, headers={'Authorization': f'Bearer {config.openai_api_key}'}, json=body)
        response.raise_for_status()
        data = ollama_completion.completion(response.json()) if native else response.json()
        if data['choices'][0].get('finish_reason') == 'length':
            raise ValueError('知识整理输出被截断，请重试')
        return data['choices'][0]['message']['content']


def _knowledge_config(config):
    """知识整理可以单独绑模型；没绑就跟随聊天模型。"""
    model = (getattr(config, "knowledge_model", "") or "").strip()
    if not model:
        return config
    settings = {'openai_model': model}
    base = (getattr(config, "knowledge_base_url", "") or "").strip()
    if base:
        settings['openai_base_url'] = base
        settings['openai_api_key'] = (getattr(config, "knowledge_api_key", "") or "").strip() or config.openai_api_key
    elif ':' in model and not model.lower().startswith('glm'):
        # qwen3:4b-instruct 这种带 tag 的名字只会来自本地 Ollama；
        # 只换模型名不换地址会让远端接口 404。
        settings.update(openai_base_url=FALLBACK_BASE_URL, openai_api_key='ollama')
    try:
        return replace(config, **settings)
    except TypeError:
        from types import SimpleNamespace
        return SimpleNamespace(**{**vars(config), **settings})


def complete(config, payload, *, task):
    config = _knowledge_config(config)
    # payload 的 model 是调用方按聊天模型填的，必须跟着覆盖后的模型走。
    payload = {**payload, 'model': config.openai_model}
    if ollama_completion.is_local_endpoint(config.openai_base_url):
        return _complete_once(config, payload, task=task)
    try:
        return _complete_once(config, payload, task=task)
    except (httpx.HTTPError, KeyError) as exc:
        # 连不上、限流、欠费、返回结构不对：远端这条路走不通，换本地模型重试一次。
        # 只兜底一次，避免把真实故障（本地也没有模型）掩盖成无限重试。
        reason = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
        LOGGER.warning("知识整理远端模型不可用（%s），改用本地 %s", reason, FALLBACK_MODEL)
    return _complete_once(_fallback_config(config), {**payload, 'model': FALLBACK_MODEL}, task=task)
