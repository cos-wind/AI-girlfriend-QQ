from __future__ import annotations

from pathlib import Path
from typing import Any

from atri_shared.config import BotConfig
from atri_shared.runtime.paths import ENV_PATH


CONFIG_FIELDS: dict[str, str] = {
    "OPENAI_API_KEY": "openai_api_key",
    "OPENAI_BASE_URL": "openai_base_url",
    "OPENAI_MODEL": "openai_model",
    "TEMPERATURE": "temperature",
    "FREQUENCY_PENALTY": "frequency_penalty",
    "MAX_TOKENS": "max_tokens",
    # 内部聊天（桌面「与亚托莉对话」）的独立模型覆盖；留空表示跟随上方工作台配置。
    "DESKTOP_CHAT_MODEL": "desktop_chat_model",
    "DESKTOP_CHAT_BASE_URL": "desktop_chat_base_url",
    "DESKTOP_CHAT_API_KEY": "desktop_chat_api_key",
    "DESKTOP_CHAT_TEMPERATURE": "desktop_chat_temperature",
    "DESKTOP_CHAT_FREQUENCY_PENALTY": "desktop_chat_frequency_penalty",
    "DESKTOP_CHAT_MAX_TOKENS": "desktop_chat_max_tokens",
    "REPLY_MODE": "reply_mode",
    "REPLY_WEB_SEARCH": "reply_web_search",
    "VIDEO_FAST_MODE": "video_fast_mode",
    "VIDEO_FAST_AUDIO_SECONDS": "video_fast_audio_seconds",
    "VIDEO_MAX_MEDIA_MB": "video_max_media_mb",
    "VIDEO_AUDIO_TRANSCRIBE": "video_audio_transcribe",
    "VIDEO_IMPORT_BUDGET_SECONDS": "video_import_budget_seconds",
    "VIDEO_TIER_SHORT_MINUTES": "video_tier_short_minutes",
    "VIDEO_TIER_MEDIUM_MINUTES": "video_tier_medium_minutes",
    "VIDEO_AUDIO_SHORT_SECONDS": "video_audio_short_seconds",
    "VIDEO_AUDIO_MEDIUM_SECONDS": "video_audio_medium_seconds",
    "VIDEO_AUDIO_LONG_SECONDS": "video_audio_long_seconds",
    "GROUP_FOLLOWUP_MINUTES": "group_followup_minutes",
    "MESSAGE_SPLIT_MAX_CHARS": "message_split_max_chars",
    "MESSAGE_SPLIT_MAX_PARTS": "message_split_max_parts",
    "MESSAGE_SEND_DELAY_MIN": "message_send_delay_min",
    "MESSAGE_SEND_DELAY_MAX": "message_send_delay_max",
    "TYPING_CHARS_PER_SECOND": "typing_chars_per_second",
    "TYPING_MAX_DELAY_SECONDS": "typing_max_delay_seconds",
    "REPLY_FIRST_DELAY_MIN": "reply_first_delay_min",
    "REPLY_FIRST_DELAY_MAX": "reply_first_delay_max",
    "STICKER_CHANCE": "sticker_chance",
    "STICKER_COOLDOWN_SECONDS": "sticker_cooldown_seconds",
    "MEMORY_RETRIEVAL_ENABLED": "memory_retrieval_enabled",
    "MEMORY_RETRIEVAL_PATH": "memory_retrieval_path",
    "MEMORY_RETRIEVAL_MAX_CHARS": "memory_retrieval_max_chars",
    "MEMORY_RETRIEVAL_LORE_LIMIT": "memory_retrieval_lore_limit",
    "MEMORY_RETRIEVAL_MEMORY_LIMIT": "memory_retrieval_memory_limit",
    "MEMORY_VECTOR_ENABLED": "memory_vector_enabled",
    "MEMORY_EMBEDDING_MODEL": "memory_embedding_model",
    "MEMORY_EMBEDDING_BASE_URL": "memory_embedding_base_url",
    "MEMORY_EMBEDDING_TIMEOUT_SECONDS": "memory_embedding_timeout_seconds",
    "MEMORY_EXTRACTION_ENABLED": "memory_extraction_enabled",
    "MEMORY_EXTRACTION_LLM_ENABLED": "memory_extraction_llm_enabled",
    "MEMORY_EXTRACTION_MODEL": "memory_extraction_model",
    "MEMORY_EXTRACTION_BASE_URL": "memory_extraction_base_url",
    "MEMORY_EXTRACTION_API_KEY": "memory_extraction_api_key",
    "KNOWLEDGE_MODEL": "knowledge_model",
    "PROACTIVE_V2_ENABLED": "proactive_v2_enabled",
    "IDLE_PROACTIVE_ENABLED": "idle_proactive_enabled",
    "IDLE_MINUTES": "idle_minutes",
    "IDLE_COOLDOWN_MINUTES": "idle_cooldown_minutes",
    "GROUP_PROACTIVE_ENABLED": "group_proactive_enabled",
    "GROUP_PROACTIVE_IDLE_MINUTES": "group_proactive_idle_minutes",
    "GROUP_PROACTIVE_COOLDOWN_MINUTES": "group_proactive_cooldown_minutes",
    "GROUP_PROACTIVE_DAILY_LIMIT": "group_proactive_daily_limit",
    "GROUP_PROACTIVE_MAX_SILENCE_DAYS": "group_proactive_max_silence_days",
    "MORNING_GREETING_ENABLED": "morning_greeting_enabled",
    "MORNING_GREETING_TIME": "morning_greeting_time",
    "TOOLBOX_VISION_ENABLED": "toolbox_vision_enabled",
    "TOOLBOX_VISION_MODEL": "toolbox_vision_model",
    "TOOLBOX_VISION_FALLBACK_MODEL": "toolbox_vision_fallback_model",
    "TOOLBOX_VISION_BASE_URL": "toolbox_vision_base_url",
    "TOOLBOX_VISION_FALLBACK_BASE_URL": "toolbox_vision_fallback_base_url",
    "TOOLBOX_VISION_API_KEY": "toolbox_vision_api_key",
    "TOOLBOX_VISION_RETRY_COUNT": "toolbox_vision_retry_count",
    "TOOLBOX_VISION_TIMEOUT_SECONDS": "toolbox_vision_timeout_seconds",
    "TOOLBOX_VISION_RESOURCE_WAIT_SECONDS": "toolbox_vision_resource_wait_seconds",
    "CHAT_RESOURCE_WAIT_SECONDS": "chat_resource_wait_seconds",
    "TOOLBOX_VISION_UNLOAD_OTHER_OLLAMA_MODELS": "toolbox_vision_unload_other_ollama_models",
    "TOOLBOX_OCR_ENABLED": "toolbox_ocr_enabled",
    "TOOLBOX_VIDEO_FRAME_ANALYSIS_ENABLED": "toolbox_video_frame_analysis_enabled",
    "TOOLBOX_VIDEO_MAX_FRAMES": "toolbox_video_max_frames",
    "TOOLBOX_VIDEO_DEADLINE_SECONDS": "toolbox_video_deadline_seconds",
    "WEB_SEARCH_ENABLED": "web_search_enabled",
    "WEB_SEARCH_TIMEOUT_SECONDS": "web_search_timeout_seconds",
    "WEB_SEARCH_MAX_RESULTS": "web_search_max_results",
    "TAVILY_API_KEY": "tavily_api_key",
    "SERPAPI_API_KEY": "serpapi_api_key",
    "ATRI_SEARXNG_INSTANCES": "searxng_instances",
    "VOICE_ASR_ENABLED": "voice_asr_enabled",
    "VOICE_TTS_ENABLED": "voice_tts_enabled",
    "VOICE_SERVICE_URL": "voice_service_url",
    "VOICE_SERVICE_TIMEOUT_SECONDS": "voice_service_timeout_seconds",
    "VOICE_PROFILE": "voice_profile",
    "VOICE_GROUP_ENABLED": "voice_group_enabled",
    "VOICE_REPLY_TO_VOICE": "voice_reply_to_voice",
    "VOICE_MAX_CHARS": "voice_max_chars",
    "VOICE_COOLDOWN_SECONDS": "voice_cooldown_seconds",
    "VOICE_INPUT_MAX_BYTES": "voice_input_max_bytes",
    "WEBUI_ENABLED": "webui_enabled",
    "WEBUI_PORT": "webui_port",
    "CORE_API_ENABLED": "core_api_enabled",
    "CORE_API_HOST": "core_api_host",
    "CORE_API_PORT": "core_api_port",
    "CORE_API_KEY": "core_api_key",
    "CORE_API_TIMEOUT_SECONDS": "core_api_timeout_seconds",
}

SECRET_KEYS = {"OPENAI_API_KEY", "DESKTOP_CHAT_API_KEY", "TOOLBOX_VISION_API_KEY", "CORE_API_KEY", "TAVILY_API_KEY", "SERPAPI_API_KEY", "MEMORY_EXTRACTION_API_KEY"}

# 各接入平台的独立聊天模型配置，命名规则与 DESKTOP_CHAT_* 一致，
# 前端按「平台 + 字段」拼 key，无需在各处重复枚举。
for _platform in ("qq", "wechat", "douyin", "bilibili"):
    _platform_prefix = f"{_platform.upper()}_CHAT_"
    for _suffix, _attr in (
        ("MODEL", "model"),
        ("BASE_URL", "base_url"),
        ("API_KEY", "api_key"),
        ("TEMPERATURE", "temperature"),
        ("FREQUENCY_PENALTY", "frequency_penalty"),
        ("MAX_TOKENS", "max_tokens"),
    ):
        CONFIG_FIELDS[_platform_prefix + _suffix] = f"{_platform}_chat_{_attr}"
    SECRET_KEYS.add(_platform_prefix + "API_KEY")
del _platform, _platform_prefix, _suffix, _attr

def config_payload(config: BotConfig) -> dict[str, Any]:
    result: dict[str, Any] = {}
    env = read_env()
    for key, attr in CONFIG_FIELDS.items():
        value = getattr(config, attr)
        if isinstance(value, Path):
            value = str(value)
        raw = env.get(key, "")
        result[key] = {
            "value": mask_secret(str(value or "")) if key in SECRET_KEYS else value,
            "raw": mask_secret(raw) if key in SECRET_KEYS else raw,
            "has_secret": bool(raw) if key in SECRET_KEYS else False,
        }
    return result


def update_env(changes: dict[str, Any]) -> None:
    current = read_env()
    allowed = set(CONFIG_FIELDS)
    for key, value in changes.items():
        if key not in allowed:
            continue
        if key in SECRET_KEYS and (
            str(value).strip() == "" or "*" in str(value)
        ):
            continue
        current[key] = normalize_env_value(value)
    write_env(current)


def read_env() -> dict[str, str]:
    result: dict[str, str] = {}
    if not ENV_PATH.exists():
        return result
    for line in ENV_PATH.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        result[key.strip()] = value.strip()
    return result


def write_env(values: dict[str, str], *, extra_keys: tuple[str, ...] = ()) -> None:
    existing_lines: list[str] = []
    if ENV_PATH.exists():
        existing_lines = ENV_PATH.read_text(encoding="utf-8-sig", errors="replace").splitlines()

    seen: set[str] = set()
    new_lines: list[str] = []
    for line in existing_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            new_lines.append(line)
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in values:
            new_lines.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            new_lines.append(line)

    for key in (*CONFIG_FIELDS, *extra_keys):
        if key in values and key not in seen:
            new_lines.append(f"{key}={values[key]}")
    # newline="\n" 必须显式给：Windows 文本模式会把 \n 翻译成 \r\n，一次保存就把
    # 整个 .env 的换行符改掉，diff 看起来像全文件重写。
    ENV_PATH.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8", newline="\n")


def normalize_env_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).strip()


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if value == "ollama":
        return value
    if len(value) <= 8:
        return "********"
    return f"{value[:4]}****{value[-4:]}"

