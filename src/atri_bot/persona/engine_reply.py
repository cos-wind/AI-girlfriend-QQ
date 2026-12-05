from __future__ import annotations

from atri_shared.reply_trace import span, traced

from . import core as _core


class EngineReplyMixin:
    async def reply(self, *args, **kwargs) -> str:
        # One engine is shared by legacy QQ and the API. Serialize each context
        # at its owner, preserving parallel replies in unrelated conversations.
        import asyncio
        locks = self.__dict__.setdefault('_reply_locks', {})
        conversation_id = args[0] if args else kwargs['conversation_id']
        lock = locks.setdefault(conversation_id, asyncio.Lock())
        with span('queue'):
            await lock.acquire()
        try:
            with span('reply'):
                # 让后台整理/提炼在这一轮回复期间让路：它们占用同一把跨进程
                # 推理锁，且优先级只决定排队顺序、无法打断已开始的推理。
                # 放在引擎入口而不是各平台调用点，桌面、QQ、其它通道一次覆盖。
                from atri_bot import chat_activity
                chat_activity.begin()
                try:
                    return await self._reply_in_order(*args, **kwargs)
                finally:
                    chat_activity.end()
        finally:
            self._reply_grounding_context.pop(conversation_id, None)
            lock.release()

    async def _reply_in_order(
        self,
        conversation_id: str,
        user_text: str,
        nickname: str | None = None,
        profile_id: str | None = None,
        observed: bool = False,
        tool_context: _core.Any | None = None,
        reply_focus: _core.GroupReplyFocus | None = None,
        extra_system: str | None = None,
    ) -> str:
        # 主流程遵循“清洗输入 -> 记录记忆 -> 确定性分支/安全兜底
        # -> 组织模型上下文 -> 校验输出”，便于定位每个阶段的责任。
        self._pending_voice_requests.pop(conversation_id, None)
        self._pending_reply_voice_choices.pop(conversation_id, None)
        self._pending_call_requests.pop(conversation_id, None)
        self._pending_reply_failures.pop(conversation_id, None)
        self._reply_grounding_context.pop(conversation_id, None)
        # WebUI 的回复策略（按对象/好感度设定的长度要求）经这里注入，和其它
        # 系统提示合并后一起交给模型，不改变既有的修复/检索分支。
        strategy_system = str(extra_system or "").strip() or None
        clean_text = user_text.strip()
        if not clean_text:
            clean_text = "（用户发来了一条空消息）"

        profile_id = profile_id or conversation_id
        serious_requested = _core._requests_serious_mode(clean_text)
        if serious_requested:
            self._activate_serious_mode(conversation_id, profile_id)
        actor_id = _core._user_id_from_profile_id(profile_id)
        is_owner = _core._is_owner_id(actor_id, self.config.owner_qqs)
        command_reply = self._handle_affection_command(profile_id, clean_text, is_owner)
        if command_reply:
            self._remember(conversation_id, clean_text, command_reply, nickname)
            return command_reply

        if not observed:
            self.memory.observe_user(profile_id, clean_text, nickname=nickname, is_owner=is_owner)
            if profile_id != conversation_id:
                self.memory.observe_user(
                    conversation_id,
                    clean_text,
                    nickname=nickname,
                    is_owner=is_owner,
                )
        profile = self.memory.profile(profile_id)
        context_profile = (
            self.memory.profile(conversation_id)
            if conversation_id.startswith("group:") and profile_id != conversation_id
            else None
        )

        if serious_requested and _core._is_serious_only_message(clean_text):
            serious_reply = "收到，我切回正常中文。抽象梗先收着，后面先按当前话题认真说。"
            self._remember(conversation_id, clean_text, serious_reply, nickname)
            return serious_reply

        iteration_decision = _core.judge_correction(clean_text)
        if iteration_decision:
            self.memory.record_iteration_decision(
                profile_id,
                clean_text,
                iteration_decision.action,
                iteration_decision.reason,
            )
            if profile_id != conversation_id:
                self.memory.record_iteration_decision(
                    conversation_id,
                    clean_text,
                    iteration_decision.action,
                    iteration_decision.reason,
                )

        repair_mode = _core._needs_comfort_repair_mode(clean_text, iteration_decision)
        if repair_mode:
            self._activate_serious_mode(conversation_id, profile_id)

        visual_fail_safe_context = _core._visual_fail_safe_context(tool_context)
        if visual_fail_safe_context is not None:
            # 认不出画面不等于该沉默：降级为纯文字回复，由提示词禁止编造画面。
            # 记忆写入仍走正常收尾路径，避免同一条消息被记两次。
            strategy_system = "\n\n".join(
                part
                for part in (strategy_system, _core.VISUAL_FAIL_SAFE_PROMPT)
                if part
            )

        if self.config.ai_enabled:
            try:
                voice_policy = _core.load_voice_behavior()
                voice_profile = (
                    context_profile
                    if conversation_id.startswith("group:") and context_profile
                    else profile
                )
                voice_choice = _core.evaluate_reply_voice_choice(
                    conversation_id,
                    voice_profile,
                    voice_policy,
                    explicit_request=_core.detect_explicit_delivery_intent(clean_text) is not None,
                    replying_to_voice=bool(
                        getattr(tool_context, "prefer_voice_reply", False)
                    ),
                    emotional_context=(
                        _core._is_distress(clean_text)
                        or any(word in clean_text for word in _core.TIRED_KEYWORDS)
                    ),
                )
                allow_reply_voice = (
                    bool(getattr(self.config, "voice_tts_enabled", False))
                    and (
                        not conversation_id.startswith("group:")
                        or bool(getattr(self.config, "voice_group_enabled", False))
                    )
                    and voice_choice.allowed
                )
                self._pending_reply_voice_choices[conversation_id] = allow_reply_voice
                api_reply = await self._reply_with_guarded_api(
                    conversation_id,
                    clean_text,
                    nickname,
                    extra_system="\n\n".join(
                        part
                        for part in (
                            strategy_system,
                            _core.COMFORT_REPAIR_PROMPT if repair_mode else None,
                        )
                        if part
                    )
                    or None,
                    profile_id=profile_id,
                    profile=profile,
                    context_profile=context_profile,
                    iteration_decision=iteration_decision,
                    tool_context=tool_context,
                    reply_focus=reply_focus,
                    allow_reply_voice=allow_reply_voice,
                )
                human_pipeline = bool(
                    getattr(self.config, "human_reply_pipeline_enabled", True)
                )
                recent_messages = (
                    self._reply_grounding_context.get(conversation_id) or self._recent_conversation_messages(
                        conversation_id,
                        current_user_text=clean_text,
                    )
                    if human_pipeline
                    else []
                )
                if (
                    human_pipeline
                    and not _core._has_current_visual_context(tool_context)
                    and _core._needs_history_grounding_review(api_reply, clean_text, recent_messages)
                    and conversation_id not in self._pending_voice_requests
                ):
                    reviewed_reply = await self._review_history_grounding(
                        clean_text,
                        api_reply,
                        recent_messages,
                        nickname=nickname,
                        conversation_id=conversation_id,
                    )
                    if reviewed_reply:
                        api_reply = reviewed_reply
                    from .attribution import interaction_reply_issue
                    issue = interaction_reply_issue(api_reply, clean_text)
                    if issue:
                        raise RuntimeError('模型未通过本轮互动主体校正：' + issue)
                if (
                    human_pipeline
                    and _core._needs_hard_reality_repair(api_reply)
                    and conversation_id not in self._pending_voice_requests
                ):
                    reality_prompt = (
                        "上一条候选回复把没有经过工具确认的现实动作、环境或实时状态"
                        "说成了已经发生的事实。请自然重写：保留对用户当前话题的回应，"
                        "但不要假装自己拿过物品、观察过现实环境或知道当前天气。"
                        "需要实时信息时应调用可用工具；本轮不需要实时信息时就删掉该断言。"
                        "不要解释内部检查过程，只输出最终回复。\n\n"
                        f"待修正回复：{api_reply}"
                    )
                    reality_reply = await self._reply_with_guarded_api(
                        conversation_id,
                        clean_text,
                        nickname,
                        extra_system="\n\n".join(
                            part
                            for part in (
                                strategy_system,
                                _core.COMFORT_REPAIR_PROMPT if repair_mode else None,
                                reality_prompt,
                            )
                            if part
                        ),
                        profile_id=profile_id,
                        profile=profile,
                        context_profile=context_profile,
                        iteration_decision=iteration_decision,
                        tool_context=tool_context,
                        reply_focus=reply_focus,
                        allow_reply_voice=False,
                    )
                    if reality_reply and not _core._needs_hard_reality_repair(reality_reply):
                        api_reply = reality_reply
                    else:
                        raise RuntimeError("模型连续生成未经证实的现实断言")
                grounding_check = getattr(
                    tool_context,
                    "needs_grounding_repair",
                    None,
                )
                if (
                    human_pipeline
                    and callable(grounding_check)
                    and grounding_check(api_reply)
                    and conversation_id not in self._pending_voice_requests
                ):
                    grounding_prompt = (
                        "上一条候选回复超出了本轮工具实际读取到的材料范围。"
                        "请只依据工具上下文中明确可见的信息重新回复；"
                        "没有读到正文、画面或声音时，不得声称自己看过、听过或读过。"
                        "不要向用户交代判断依据或技术限制，也不要说“我只能基于标题/卡片/摘要判断”、"
                        "“暂不支持读取无扩展名文件”“无法查看具体内容”这类话；"
                        "直接用可见信息回应用户真正关心的内容，"
                        "不要解释内部工具、审核或重写过程。\n\n"
                        f"待修正回复：{api_reply}"
                    )
                    grounded_reply = await self._reply_with_guarded_api(
                        conversation_id,
                        clean_text,
                        nickname,
                        extra_system="\n\n".join(
                            part
                            for part in (
                                strategy_system,
                                _core.COMFORT_REPAIR_PROMPT if repair_mode else None,
                                grounding_prompt,
                            )
                            if part
                        ),
                        profile_id=profile_id,
                        profile=profile,
                        context_profile=context_profile,
                        iteration_decision=iteration_decision,
                        tool_context=tool_context,
                        reply_focus=reply_focus,
                        allow_reply_voice=False,
                    )
                    if grounded_reply and not grounding_check(grounded_reply):
                        api_reply = grounded_reply
                    else:
                        # 不再直接 raise RuntimeError：那条路径会冒到最外层
                        # 的 except，把整轮回复清成空串（2026-11-18 实证：
                        # reply-events 记 status=failed + 空回复）。改走守卫
                        # 降级通道，至少送出一句不描述未读内容的话。
                        raise _core.GroundingGuardExhausted(
                            2, [api_reply, grounded_reply or ""], conversation_id)
                if not human_pipeline:
                    for _ in range(2):
                        if not self._needs_rewrite(conversation_id, clean_text, api_reply):
                            break
                        violations = _core._persona_violations(clean_text, api_reply)
                        rewrite_prompt = (
                            f"{_core.REWRITE_PROMPT}\n\n"
                            f"{_core._rewrite_instruction(clean_text)}\n\n"
                            f"人设校验问题：{'; '.join(violations) if violations else '回复不够具体或有重复风险'}\n\n"
                            f"不合格回复：{api_reply}"
                        )
                        rewritten = await self._reply_with_guarded_api(
                            conversation_id,
                            clean_text,
                            nickname,
                            extra_system="\n\n".join(
                                part
                                for part in (
                                    strategy_system,
                                    _core.COMFORT_REPAIR_PROMPT if repair_mode else None,
                                    rewrite_prompt,
                                )
                                if part
                            ),
                            profile_id=profile_id,
                            profile=profile,
                            context_profile=context_profile,
                            iteration_decision=iteration_decision,
                            tool_context=tool_context,
                            reply_focus=reply_focus,
                            allow_reply_voice=allow_reply_voice,
                        )
                        if rewritten:
                            api_reply = rewritten
                    if self._needs_rewrite(conversation_id, clean_text, api_reply):
                        violations = _core._persona_violations(clean_text, api_reply)
                        reason = (
                            "；".join(violations)
                            if violations
                            else "未满足直答、情绪支持、去重或回复结构要求"
                        )
                        raise RuntimeError(f"模型连续 3 次未通过回复质量检查：{reason}")
                else:
                    # human_pipeline 走自然回复分支，但「复读上一轮」仍必须拦。
                    # 只判重复这一条，不把整套质量门禁套上来误伤自然回复；
                    # 命中给一次改写机会，改写后仍重复就接受，绝不静默。
                    normalized_reply = _core._normalize_for_compare(api_reply)
                    repeating = any(
                        _core.SequenceMatcher(
                            None, normalized_reply, _core._normalize_for_compare(old)
                        ).ratio() >= 0.74
                        for old in self._recent_replies[conversation_id]
                    )
                    if repeating:
                        rewrite_prompt = (
                            f"{_core.REWRITE_PROMPT}\n\n"
                            f"{_core._rewrite_instruction(clean_text)}\n\n"
                            "人设校验问题：回复不够具体或有重复风险\n\n"
                            f"不合格回复：{api_reply}"
                        )
                        rewritten = await self._reply_with_guarded_api(
                            conversation_id,
                            clean_text,
                            nickname,
                            extra_system="\n\n".join(
                                part
                                for part in (
                                    strategy_system,
                                    _core.COMFORT_REPAIR_PROMPT if repair_mode else None,
                                    rewrite_prompt,
                                )
                                if part
                            ),
                            profile_id=profile_id,
                            profile=profile,
                            context_profile=context_profile,
                            iteration_decision=iteration_decision,
                            tool_context=tool_context,
                            reply_focus=reply_focus,
                            allow_reply_voice=allow_reply_voice,
                        )
                        if rewritten:
                            api_reply = rewritten
                if _core._looks_incomplete_reply(api_reply):
                    repaired_reply = _core._repair_incomplete_reply(api_reply)
                    if not repaired_reply:
                        fallback_reply = _core._persona_repair_fallback(
                            clean_text,
                            api_reply,
                            serious_mode=self._serious_mode_active(conversation_id),
                            conversation_id=conversation_id,
                        )
                        repaired_reply = _core._repair_incomplete_reply(fallback_reply)
                    if repaired_reply:
                        api_reply = repaired_reply
                api_reply = self._finalize_reply(
                    conversation_id,
                    clean_text,
                    api_reply,
                    strict_quality=not human_pipeline,
                )
                from .attribution import interaction_reply_issue
                issue = interaction_reply_issue(api_reply, clean_text)
                if issue:
                    raise RuntimeError('最终回复未通过互动主体校正：' + issue)
                if api_reply:
                    self._remember(conversation_id, clean_text, api_reply, nickname)
                    return api_reply
                raise RuntimeError("模型返回空消息")
            except _core.ReplyGuardExhausted as exc:
                # 守卫耗尽不等于该沉默：换一句正常中文说出口，并留痕到评测库。
                # 兜底话术是修复动作，自述了「刚才那句不算」，不冒充正常回复；
                # 但它必须被统计到，不允许无声降级成一次正常回复。
                # 证据守卫的候选从来没被用户看到，话术要换一套（不提乱码）。
                pick_fallback = (
                    _core._grounding_guard_fallback
                    if isinstance(exc, _core.GroundingGuardExhausted)
                    else _core._language_guard_fallback
                )
                degraded = (pick_fallback(clean_text, conversation_id) or "").strip()
                if degraded:
                    self._register_reply_degraded(conversation_id, clean_text, exc, degraded)
                    self._remember(conversation_id, clean_text, degraded, nickname)
                    return degraded
                self._register_reply_failure(
                    conversation_id,
                    f"{type(exc).__name__}: {exc}",
                )
            except Exception as exc:
                self._register_reply_failure(
                    conversation_id,
                    f"{type(exc).__name__}: {exc}",
                )
        else:
            self._register_reply_failure(conversation_id, "聊天模型当前未启用")
        self._remember_user_context(conversation_id, clean_text, nickname)
        return ""

    def _handle_affection_command(
        self,
        profile_id: str,
        text: str,
        is_owner: bool,
    ) -> str | None:
        lowered = text.strip().lower()
        if not lowered.startswith("/affection"):
            return None
        if not is_owner:
            return "这个指令只给主人用。哼，后台感觉这种东西不能随便给别人拨来拨去。"

        user_id = _core._user_id_from_profile_id(profile_id)
        target_id = f"private:{user_id}" if user_id is not None else profile_id
        parts = lowered.split()
        action = parts[1] if len(parts) >= 2 else "get"

        if action == "get":
            return self.memory.affection_summary(target_id, is_owner=True)
        if action == "reset":
            return self.memory.reset_affection(target_id, is_owner=True)
        if action == "set":
            value = _core._parse_affection_set_value(text)
            if value is None:
                return "给我一个能看懂的感觉值啦。比如偏低、普通、偏高，或者用你习惯的设置方式。"
            return self.memory.set_affection(target_id, value, is_owner=True)
        return "我看懂这是调整关系感觉的指令，但这个动作不认识。你可以用查询、调整或重置。"

