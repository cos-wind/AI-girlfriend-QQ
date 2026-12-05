"""从 .env 读取并约束运行配置。

所有数值范围在此处收敛，例如工具调用次数、视频抽帧数和语音长度；下游
模块因此不应自行解析环境变量。修改 .env 后经 WebUI 的 reload_config
或重启服务生效。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from dotenv import load_dotenv

from atri_shared.config.env import _env, _env_bool, _env_float, _env_int, _env_int_tuple, _env_path, _optional_env, _optional_env_float, _optional_env_int, _project_root
from atri_shared.config.schema import VALID_REPLY_MODES, VALID_REPLY_WEB_SEARCH, BotConfig


def load_config(
    env_file: str | Path | None = None,
    *,
    overrides: Mapping[str, Any] | None = None,
) -> BotConfig:
    """加载指定 .env 并返回已校验配置；非法回复模式会立即报错。

    ``overrides`` 是账号作用域的配置覆盖（键名与 .env 同名，见
    ``atri_shared.config_admin.CONFIG_FIELDS``）。它**先写进进程环境再走一遍
    完整的加载流程**，所以所有范围钳制与类型校验（``MESSAGE_SPLIT_MAX_CHARS``
    的上下限之类）对覆盖同样生效——这是刻意的：另写一套校验迟早会和这里漂移。

    写入是**临时**的：读完之后逐个还原 ``os.environ``，避免污染后续调用。
    这一点很重要，因为记忆提取、视觉兜底等模块会直接读环境变量。
    """
    root = _project_root()
    if env_file:
        load_dotenv(env_file, override=True)
    else:
        load_dotenv(root / ".env", override=True)

    if not overrides:
        return _build_config(root)

    applied = {str(key): value for key, value in overrides.items()}
    saved = {key: os.environ.get(key) for key in applied}
    try:
        for key, value in applied.items():
            os.environ[key] = "" if value is None else str(value)
        return _build_config(root)
    finally:
        for key, previous in saved.items():
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous


def _build_config(root: Path) -> BotConfig:
    """按当前进程环境与 .env 组装并校验 ``BotConfig``。"""
    reply_mode = _env("REPLY_MODE", "mention").lower()
    if reply_mode not in VALID_REPLY_MODES:
        modes = ", ".join(sorted(VALID_REPLY_MODES))
        raise ValueError(f"REPLY_MODE must be one of: {modes}")
    reply_web_search = _env("REPLY_WEB_SEARCH", "auto").strip().lower()
    if reply_web_search not in VALID_REPLY_WEB_SEARCH:
        values = ", ".join(sorted(VALID_REPLY_WEB_SEARCH))
        raise ValueError(f"REPLY_WEB_SEARCH must be one of: {values}")

    openai_base_url = _env("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    openai_model = _supported_model_alias(
        openai_base_url,
        _env("OPENAI_MODEL", "gpt-4.1-mini"),
    )
    openai_api_key = _optional_env("OPENAI_API_KEY")
    # 内部聊天（桌面「与亚托莉对话」）可单独绑定模型；空值一律继承工作台配置，
    # 因此没配过的人行为和以前完全一致。
    desktop_chat_base_url = _env("DESKTOP_CHAT_BASE_URL", "").rstrip("/")
    desktop_chat_model = _supported_model_alias(
        desktop_chat_base_url or openai_base_url,
        _env("DESKTOP_CHAT_MODEL", ""),
    )
    # 各接入平台可各自绑定聊天模型；没填的平台沿用上面 openai_* 的默认配置。
    qq_chat = _platform_chat_env("QQ", openai_base_url)
    wechat_chat = _platform_chat_env("WECHAT", openai_base_url)
    douyin_chat = _platform_chat_env("DOUYIN", openai_base_url)
    bilibili_chat = _platform_chat_env("BILIBILI", openai_base_url)
    bot_qq = _env_int("BOT_QQ", 0)
    qq_records_root = _env_path(
        "QQ_RECORDS_ROOT",
        Path.home() / "Documents" / "Tencent Files",
        root,
    )
    # 分段/发送节奏一律在这里收敛：WebUI 的数字输入框没有 min/max，
    # 非法值（负数、小数、超大值）必须先被夹住再落进运行配置。
    split_max_chars = max(8, min(200, _env_int("MESSAGE_SPLIT_MAX_CHARS", 44)))
    split_max_parts = max(1, min(10, _env_int("MESSAGE_SPLIT_MAX_PARTS", 4)))
    send_delay_min = max(0.0, min(10.0, _env_float("MESSAGE_SEND_DELAY_MIN", 0.55)))
    send_delay_max = max(
        send_delay_min,
        min(30.0, _env_float("MESSAGE_SEND_DELAY_MAX", 1.35)),
    )
    first_delay_min = max(0.0, min(30.0, _env_float("REPLY_FIRST_DELAY_MIN", 0.8)))
    first_delay_max = max(
        first_delay_min,
        min(60.0, _env_float("REPLY_FIRST_DELAY_MAX", 2.5)),
    )
    typing_chars_per_second = max(
        0.5, min(40.0, _env_float("TYPING_CHARS_PER_SECOND", 5.5))
    )
    typing_max_delay_seconds = max(
        1.0, min(60.0, _env_float("TYPING_MAX_DELAY_SECONDS", 12.0))
    )
    sticker_chance = max(0.0, min(1.0, _env_float("STICKER_CHANCE", 0.24)))
    sticker_cooldown_seconds = max(
        0, min(86_400, _env_int("STICKER_COOLDOWN_SECONDS", 120))
    )
    return BotConfig(
        bot_qq=bot_qq,
        host=_env("HOST", "127.0.0.1"),
        port=_env_int("PORT", 8765),
        reply_mode=reply_mode,
        reply_web_search=reply_web_search,
        openai_api_key=openai_api_key,
        openai_base_url=openai_base_url,
        openai_model=openai_model,
        temperature=_env_float("TEMPERATURE", 0.8),
        frequency_penalty=_env_float("FREQUENCY_PENALTY", 0.25),
        max_tokens=_env_int("MAX_TOKENS", 350),
        desktop_chat_model=desktop_chat_model,
        desktop_chat_base_url=desktop_chat_base_url,
        desktop_chat_api_key=_optional_env("DESKTOP_CHAT_API_KEY"),
        desktop_chat_temperature=_optional_env_float("DESKTOP_CHAT_TEMPERATURE"),
        desktop_chat_frequency_penalty=_optional_env_float("DESKTOP_CHAT_FREQUENCY_PENALTY"),
        desktop_chat_max_tokens=_optional_env_int("DESKTOP_CHAT_MAX_TOKENS"),
        **_platform_chat_fields("qq", qq_chat),
        **_platform_chat_fields("wechat", wechat_chat),
        **_platform_chat_fields("douyin", douyin_chat),
        **_platform_chat_fields("bilibili", bilibili_chat),
        chat_request_timeout_seconds=max(
            5.0, min(60.0, _env_float("CHAT_REQUEST_TIMEOUT_SECONDS", 25.0))
        ),
        chat_resource_wait_seconds=max(
            5.0, min(60.0, _env_float("CHAT_RESOURCE_WAIT_SECONDS", 35.0))
        ),
        chat_quality_retries=max(
            0, min(2, _env_int("CHAT_QUALITY_RETRIES", 1))
        ),
        # 群内被 @ 后同一成员继续对话的自动续聊窗口；0 表示关闭。
        group_followup_minutes=max(
            0, min(60, _env_int("GROUP_FOLLOWUP_MINUTES", 5))
        ),
        message_split_max_chars=split_max_chars,
        message_split_max_parts=split_max_parts,
        message_send_delay_min=send_delay_min,
        message_send_delay_max=send_delay_max,
        typing_chars_per_second=typing_chars_per_second,
        typing_max_delay_seconds=typing_max_delay_seconds,
        reply_first_delay_min=first_delay_min,
        reply_first_delay_max=first_delay_max,
        sticker_dir=_env_path("STICKER_DIR", root / "data" / "stickers", root),
        sticker_trigger_file=_env_path(
            "STICKER_TRIGGER_FILE", root / "data" / "stickers" / "triggers.json", root
        ),
        sticker_capture_dir=_env_path(
            "STICKER_CAPTURE_DIR",
            qq_records_root / str(bot_qq) / "ATRI" / "chat_history",
            root,
        ),
        sticker_chance=sticker_chance,
        sticker_cooldown_seconds=sticker_cooldown_seconds,
        sticker_capture_enabled=_env_bool("STICKER_CAPTURE_ENABLED", True),
        sticker_capture_max_bytes=_env_int("STICKER_CAPTURE_MAX_BYTES", 3_000_000),
        memory_path=_env_path("MEMORY_PATH", root / "data" / "memory" / "users.json", root),
        memory_retrieval_enabled=_env_bool("MEMORY_RETRIEVAL_ENABLED", True),
        memory_retrieval_path=_env_path(
            "MEMORY_RETRIEVAL_PATH",
            root / "data" / "memory" / "semantic_memory.sqlite3",
            root,
        ),
        memory_retrieval_max_chars=max(
            800, min(3_000, _env_int("MEMORY_RETRIEVAL_MAX_CHARS", 1_800))
        ),
        memory_retrieval_lore_limit=max(
            1, min(5, _env_int("MEMORY_RETRIEVAL_LORE_LIMIT", 3))
        ),
        memory_retrieval_memory_limit=max(
            2, min(8, _env_int("MEMORY_RETRIEVAL_MEMORY_LIMIT", 5))
        ),
        memory_vector_enabled=_env_bool("MEMORY_VECTOR_ENABLED", False),
        memory_embedding_model=_env("MEMORY_EMBEDDING_MODEL", "bge-m3:latest"),
        memory_embedding_base_url=_env(
            "MEMORY_EMBEDDING_BASE_URL", "http://127.0.0.1:11434"
        ).rstrip("/"),
        memory_embedding_timeout_seconds=max(
            0.5, min(20.0, _env_float("MEMORY_EMBEDDING_TIMEOUT_SECONDS", 2.0))
        ),
        memory_extraction_enabled=_env_bool("MEMORY_EXTRACTION_ENABLED", True),
        memory_extraction_llm_enabled=_env_bool("MEMORY_EXTRACTION_LLM_ENABLED", True),
        memory_extraction_model=_env("MEMORY_EXTRACTION_MODEL", "qwen3:4b-instruct"),
        memory_extraction_base_url=_env(
            "MEMORY_EXTRACTION_BASE_URL", openai_base_url
        ).rstrip("/"),
        memory_extraction_api_key=_optional_env("MEMORY_EXTRACTION_API_KEY") or openai_api_key,
        memory_extraction_timeout_seconds=max(
            3.0, min(30.0, _env_float("MEMORY_EXTRACTION_TIMEOUT_SECONDS", 10.0))
        ),
        memory_extraction_cooldown_seconds=max(
            5.0, min(300.0, _env_float("MEMORY_EXTRACTION_COOLDOWN_SECONDS", 45.0))
        ),
        memory_ignored_speakers=_env_int_tuple("MEMORY_IGNORED_SPEAKERS", ()),
        knowledge_model=_env("KNOWLEDGE_MODEL", ""),
        memory_backfill_enabled=_env_bool("MEMORY_BACKFILL_ENABLED", True),
        memory_backfill_max_conversations=max(
            10, min(500, _env_int("MEMORY_BACKFILL_MAX_CONVERSATIONS", 250))
        ),
        proactive_v2_enabled=_env_bool("PROACTIVE_V2_ENABLED", False),
        idle_proactive_enabled=_env_bool("IDLE_PROACTIVE_ENABLED", True),
        idle_minutes=_env_int("IDLE_MINUTES", 180),
        idle_cooldown_minutes=_env_int("IDLE_COOLDOWN_MINUTES", 720),
        idle_check_seconds=_env_int("IDLE_CHECK_SECONDS", 60),
        group_context_enabled=_env_bool("GROUP_CONTEXT_ENABLED", True),
        group_proactive_enabled=_env_bool("GROUP_PROACTIVE_ENABLED", True),
        group_proactive_idle_minutes=_env_int("GROUP_PROACTIVE_IDLE_MINUTES", 90),
        group_proactive_cooldown_minutes=_env_int("GROUP_PROACTIVE_COOLDOWN_MINUTES", 240),
        group_proactive_daily_limit=min(3, _env_int("GROUP_PROACTIVE_DAILY_LIMIT", 3)),
        group_proactive_max_silence_days=max(0, _env_int("GROUP_PROACTIVE_MAX_SILENCE_DAYS", 3)),
        group_proactive_check_seconds=_env_int("GROUP_PROACTIVE_CHECK_SECONDS", 90),
        owner_qqs=_env_int_tuple("OWNER_QQ", ()),
        morning_greeting_enabled=_env_bool("MORNING_GREETING_ENABLED", True),
        morning_greeting_time=_env("MORNING_GREETING_TIME", "07:30"),
        morning_greeting_timezone=_env("MORNING_GREETING_TIMEZONE", "Asia/Shanghai"),
        morning_greeting_catchup_minutes=_env_int("MORNING_GREETING_CATCHUP_MINUTES", 90),
        toolbox_enabled=_env_bool("TOOLBOX_ENABLED", True),
        toolbox_timeout_seconds=_env_float("TOOLBOX_TIMEOUT_SECONDS", 8.0),
        toolbox_max_bytes=_env_int("TOOLBOX_MAX_BYTES", 2_000_000),
        toolbox_max_document_bytes=_env_int("TOOLBOX_MAX_DOCUMENT_BYTES", 20_000_000),
        toolbox_max_media_bytes=_env_int("TOOLBOX_MAX_MEDIA_BYTES", 80_000_000),
        toolbox_vision_enabled=_env_bool("TOOLBOX_VISION_ENABLED", False),
        toolbox_vision_model=_env("TOOLBOX_VISION_MODEL", ""),
        toolbox_vision_fallback_model=_env(
            "TOOLBOX_VISION_FALLBACK_MODEL",
            "",
        ),
        toolbox_vision_base_url=_env("TOOLBOX_VISION_BASE_URL", "").rstrip("/"),
        toolbox_vision_fallback_base_url=_env(
            "TOOLBOX_VISION_FALLBACK_BASE_URL", ""
        ).rstrip("/"),
        toolbox_vision_api_key=_optional_env("TOOLBOX_VISION_API_KEY"),
        toolbox_vision_max_bytes=_env_int("TOOLBOX_VISION_MAX_BYTES", 8_000_000),
        toolbox_vision_retry_count=max(
            0,
            min(3, _env_int("TOOLBOX_VISION_RETRY_COUNT", 1)),
        ),
        toolbox_vision_resource_wait_seconds=max(
            5.0,
            min(
                300.0,
                _env_float("TOOLBOX_VISION_RESOURCE_WAIT_SECONDS", 10.0),
            ),
        ),
        toolbox_vision_timeout_seconds=max(
            20.0,
            min(60.0, _env_float("TOOLBOX_VISION_TIMEOUT_SECONDS", 55.0)),
        ),
        toolbox_vision_unload_other_ollama_models=_env_bool(
            "TOOLBOX_VISION_UNLOAD_OTHER_OLLAMA_MODELS",
            True,
        ),
        toolbox_ocr_enabled=_env_bool("TOOLBOX_OCR_ENABLED", False),
        toolbox_video_frame_analysis_enabled=_env_bool("TOOLBOX_VIDEO_FRAME_ANALYSIS_ENABLED", True),
        toolbox_video_max_frames=max(1, min(8, _env_int("TOOLBOX_VIDEO_MAX_FRAMES", 4))),
        video_max_media_mb=max(50, min(8192, _env_int("VIDEO_MAX_MEDIA_MB", 2048))),
        video_import_budget_seconds=max(60, min(3600, _env_int("VIDEO_IMPORT_BUDGET_SECONDS", 300))),
        video_audio_transcribe=_env_bool("VIDEO_AUDIO_TRANSCRIBE", False),
        video_tier_short_minutes=max(1, min(120, _env_int("VIDEO_TIER_SHORT_MINUTES", 10))),
        video_tier_medium_minutes=max(1, min(600, _env_int("VIDEO_TIER_MEDIUM_MINUTES", 30))),
        video_audio_short_seconds=max(0, min(3600, _env_int("VIDEO_AUDIO_SHORT_SECONDS", 0))),
        video_audio_medium_seconds=max(0, min(3600, _env_int("VIDEO_AUDIO_MEDIUM_SECONDS", 420))),
        video_audio_long_seconds=max(0, min(3600, _env_int("VIDEO_AUDIO_LONG_SECONDS", 120))),
        video_fast_mode=_env_bool("VIDEO_FAST_MODE", True),
        video_fast_audio_seconds=max(0, min(1800, _env_int("VIDEO_FAST_AUDIO_SECONDS", 0))),
        # 上限 180 与 perception/state.py 保持一致：60 秒装不下「浏览器兜底解析 +
        # 下载 18MB + 4 帧 OCR + 视觉」，QQ 交互侧超时即整轮放弃画面证据。
        toolbox_video_deadline_seconds=max(
            20.0,
            min(180.0, _env_float("TOOLBOX_VIDEO_DEADLINE_SECONDS", 60.0)),
        ),
        llm_tools_enabled=_env_bool("LLM_TOOLS_ENABLED", True),
        llm_tool_max_calls=max(1, min(4, _env_int("LLM_TOOL_MAX_CALLS", 2))),
        llm_agent_protocol_enabled=_env_bool("LLM_AGENT_PROTOCOL_ENABLED", False),
        llm_agent_max_steps=max(2, min(10, _env_int("LLM_AGENT_MAX_STEPS", 6))),
        llm_agent_max_tool_calls=max(
            1,
            min(6, _env_int("LLM_AGENT_MAX_TOOL_CALLS", 3)),
        ),
        human_reply_pipeline_enabled=_env_bool("HUMAN_REPLY_PIPELINE_ENABLED", True),
        cognition_shadow_enabled=_env_bool("COGNITION_SHADOW_ENABLED", True),
        cognition_state_path=_env_path(
            "COGNITION_STATE_PATH",
            root / "data" / "cognition" / "state.sqlite3",
            root,
        ),
        cognition_shadow_timeout_seconds=max(
            0.2,
            min(10.0, _env_float("COGNITION_SHADOW_TIMEOUT_SECONDS", 2.0)),
        ),
        cognition_shadow_max_concurrency=max(
            1,
            min(4, _env_int("COGNITION_SHADOW_MAX_CONCURRENCY", 2)),
        ),
        web_search_enabled=_env_bool("WEB_SEARCH_ENABLED", True),
        web_search_timeout_seconds=_env_float("WEB_SEARCH_TIMEOUT_SECONDS", 6.0),
        web_search_max_results=max(1, min(8, _env_int("WEB_SEARCH_MAX_RESULTS", 5))),
        tavily_api_key=_optional_env("TAVILY_API_KEY") or "",
        serpapi_api_key=_optional_env("SERPAPI_API_KEY") or "",
        searxng_instances=_env("ATRI_SEARXNG_INSTANCES", ""),
        web_page_max_chars=max(1000, min(20_000, _env_int("WEB_PAGE_MAX_CHARS", 8_000))),
        web_grounding_review_enabled=_env_bool("WEB_GROUNDING_REVIEW_ENABLED", True),
        web_fact_search_enforcement=_env_bool("WEB_FACT_SEARCH_ENFORCEMENT", True),
        voice_asr_enabled=_env_bool("VOICE_ASR_ENABLED", False),
        voice_tts_enabled=_env_bool("VOICE_TTS_ENABLED", False),
        voice_service_url=_env("VOICE_SERVICE_URL", "http://127.0.0.1:8790").rstrip("/"),
        voice_service_timeout_seconds=max(
            2.0, _env_float("VOICE_SERVICE_TIMEOUT_SECONDS", 180.0)
        ),
        voice_profile=_env("VOICE_PROFILE", "atri"),
        voice_zh_profile=_env("VOICE_ZH_PROFILE", ""),
        voice_group_enabled=_env_bool("VOICE_GROUP_ENABLED", False),
        voice_reply_to_voice=_env_bool("VOICE_REPLY_TO_VOICE", False),
        voice_max_chars=max(20, min(500, _env_int("VOICE_MAX_CHARS", 160))),
        voice_segment_max_chars=max(
            16,
            min(120, _env_int("VOICE_SEGMENT_MAX_CHARS", 100)),
        ),
        voice_cooldown_seconds=max(0, _env_int("VOICE_COOLDOWN_SECONDS", 30)),
        voice_input_max_bytes=max(
            1_000_000, _env_int("VOICE_INPUT_MAX_BYTES", 20_000_000)
        ),
        webui_enabled=_env_bool("WEBUI_ENABLED", True),
        webui_host=_env("WEBUI_HOST", "127.0.0.1"),
        webui_port=_env_int("WEBUI_PORT", 8787),
        core_api_enabled=_env_bool("CORE_API_ENABLED", True),
        core_api_host=_env("CORE_API_HOST", "127.0.0.1"),
        core_api_port=_env_int("CORE_API_PORT", 8795),
        core_api_key=_optional_env("CORE_API_KEY"),
        core_api_timeout_seconds=max(
            10.0,
            min(300.0, _env_float("CORE_API_TIMEOUT_SECONDS", 120.0)),
        ),
        # 账号管理系统默认关闭：关闭时行为与账号化之前逐条一致。
        account_system_enabled=_env_bool("ACCOUNT_SYSTEM_ENABLED", False),
        account_follow_napcat=_env_bool("ACCOUNT_FOLLOW_NAPCAT", False),
        accounts_db_path=_env_path(
            "ACCOUNTS_DB_PATH",
            root / "data" / "accounts" / "index.sqlite3",
            root,
        ),
    )


def _supported_model_alias(base_url: str, model: str) -> str:
    if "api.deepseek.com" not in str(base_url).casefold():
        return model
    return {
        "deepseek-chat": "deepseek-v4-flash",
        "deepseek-reasoner": "deepseek-v4-pro",
    }.get(str(model).strip().casefold(), model)


def _platform_chat_env(prefix: str, fallback_base_url: str) -> dict[str, object]:
    """读取 ``<PREFIX>_CHAT_*`` 一组配置。

    任何一项为空都表示"该平台沿用默认配置"，所以这里不去补默认值——补了
    就分不清"用户显式选了默认模型"和"用户没配过"。
    """

    base_url = _env(f"{prefix}_CHAT_BASE_URL", "").rstrip("/")
    return {
        "base_url": base_url,
        "model": _supported_model_alias(
            base_url or fallback_base_url, _env(f"{prefix}_CHAT_MODEL", "")
        ),
        "api_key": _optional_env(f"{prefix}_CHAT_API_KEY"),
        "temperature": _optional_env_float(f"{prefix}_CHAT_TEMPERATURE"),
        "frequency_penalty": _optional_env_float(f"{prefix}_CHAT_FREQUENCY_PENALTY"),
        "max_tokens": _optional_env_int(f"{prefix}_CHAT_MAX_TOKENS"),
    }


def _platform_chat_fields(platform: str, values: dict[str, object]) -> dict[str, object]:
    """把一组解析结果展开成 ``BotConfig`` 的字段名。"""

    return {
        f"{platform}_chat_model": values["model"],
        f"{platform}_chat_base_url": values["base_url"],
        f"{platform}_chat_api_key": values["api_key"],
        f"{platform}_chat_temperature": values["temperature"],
        f"{platform}_chat_frequency_penalty": values["frequency_penalty"],
        f"{platform}_chat_max_tokens": values["max_tokens"],
    }
