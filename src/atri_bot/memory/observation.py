from __future__ import annotations

from atri_bot.memory import _locked_mutation
import atri_bot.memory as _memory

# 群消息只作为检索素材进知识库，不进群画像：单句里的「我喜欢…」属于说话人，
# 记成全群特征会把几个人的偏好混成群体的。太短的「哈哈」「草」没有检索价值。
GROUP_ARCHIVE_MIN_CHARS = 6
# 每群每天上限，防止闲聊把 knowledge.sqlite3 灌到几百兆。
GROUP_ARCHIVE_DAILY_LIMIT = 240


class MemoryObservationMixin:
    def _is_ignored_speaker(self, actor_id: int | str | None) -> bool:
        """已知是另一个亚托莉实例的账号：它的发言不是用户自述。"""
        if actor_id is None:
            return False
        try:
            return int(actor_id) in getattr(self, "_memory_ignored_speakers", set())
        except (TypeError, ValueError):
            return False

    def _archive_group_message(
        self,
        item: dict[str, _memory.Any],
        conversation_id: str,
        text: str,
        actor_id: int | str | None,
        nickname: str | None,
        now: float,
        event_id: str | None,
    ) -> None:
        """把群消息按配额写进知识库，供之后按话题召回。

        只进知识库、不进画像：一句话里的「我喜欢…」属于说话人，写成全群特征
        会把几个人的偏好混成群体的。检索不需要逐条精确，但需要原文。
        """
        body = str(text or "").strip()
        if len(body) < GROUP_ARCHIVE_MIN_CHARS:
            return
        day = _memory.datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        if item.get("knowledge_archived_day") != day:
            item["knowledge_archived_day"] = day
            item["knowledge_archived_count"] = 0
        if int(item.get("knowledge_archived_count", 0) or 0) >= GROUP_ARCHIVE_DAILY_LIMIT:
            return
        try:
            self.knowledge.create(
                conversation_id,
                body,
                kind="message",
                title=f"{nickname or '群成员'}的发言",
                occurred_at=now,
                metadata={"actor_id": actor_id, "group": conversation_id},
                external_id=f"message:{event_id}" if event_id else None,
            )
        except Exception as exc:
            _memory.LOGGER.warning("knowledge group archive failed: %s", exc)
            return
        item["knowledge_archived_count"] = int(item.get("knowledge_archived_count", 0) or 0) + 1

    @_locked_mutation
    def observe_user(
        self,
        conversation_id: str,
        text: str,
        now: float | None = None,
        actor_id: int | str | None = None,
        nickname: str | None = None,
        is_owner: bool = False,
        update_affection: bool | None = None,
        update_group_activity: bool | None = None,
        addressed_to_bot: bool = False,
        visibility: str = "private",
        source_context: str | None = None,
        event_id: str | None = None,
    ) -> None:
        raw_text = str(text or "")
        # 已知的其他亚托莉实例：它的发言不是“用户在说自己”，写进档案会变成
        # 「身份/专业=高性能的嘛」「抱歉啦我已经是夏生先生的人了」这类假事实。
        # 在入口整条跳过，连 L3 与好感度一起挡掉，避免污染继续累积。
        if actor_id is not None and self._is_ignored_speaker(actor_id):
            _memory.LOGGER.debug(
                "跳过已知机器人实例的发言 actor=%s conversation=%s",
                actor_id,
                conversation_id,
            )
            return
        if (conversation_id.startswith("private:") and visibility == "private"
                and not source_context and not _memory.is_memory_pollution_text(raw_text)):
            try:
                self.knowledge.create(conversation_id, raw_text, kind="message", title=nickname or "用户消息",
                                      occurred_at=now, metadata={"actor_id": actor_id},
                                      external_id=f"message:{event_id}" if event_id else None)
            except Exception as exc:
                _memory.LOGGER.warning("knowledge message archive failed: %s", exc)
        # 记忆只需要保存可检索的摘要文本；超长媒体描述、转发内容或异常 payload
        # 不应原样进入持久化树，避免单条消息放大整个快照。
        text = _memory._shorten(str(text or ""), _memory.MAX_MEMORY_TEXT_CHARS)
        if _memory.is_memory_pollution_text(text):
            return
        now = now or _memory.time.time()
        item = self._conversation(conversation_id)
        if _memory._is_group_conversation(conversation_id) and ":user:" not in conversation_id:
            self._archive_group_message(item, conversation_id, text, actor_id, nickname, now, event_id)
        self._initialize_relationship_affection(conversation_id, item, is_owner, now)
        memory = _memory._ensure_structured_memory(item)
        _memory._decay_event_memories(item, now)
        if update_affection is not False and not _memory._is_group_conversation(conversation_id):
            _memory._decay_private_affection_for_idle(item, now)
        if update_affection is None:
            update_affection = not _memory._is_group_conversation(conversation_id)
        if update_group_activity is None:
            update_group_activity = _memory._is_group_conversation(conversation_id)
        if update_group_activity:
            _memory._update_group_activity(item, text, addressed_to_bot, now)
        previous_user_at = _memory._as_float(item.get("last_user_at"))

        count = int(item.get("message_count", 0)) + 1
        item["message_count"] = count
        item["avg_user_chars"] = _memory._running_average(
            _memory._as_float(item.get("avg_user_chars")) or 0.0, count, len(text)
        )

        if previous_user_at:
            gap = max(1.0, now - previous_user_at)
            gap_count = int(item.get("gap_count", 0)) + 1
            item["gap_count"] = gap_count
            item["avg_user_gap_seconds"] = _memory._running_average(
                _memory._as_float(item.get("avg_user_gap_seconds")) or gap, gap_count, gap
            )

        item["last_user_at"] = now
        if not _memory._is_group_conversation(conversation_id):
            item["last_affection_idle_decay_at"] = now
        # Ordinary group traffic is context, not a response to ATRI. Keep an
        # existing opportunity; the planner applies a short conversation cooldown.
        if not _memory._is_group_conversation(conversation_id) or addressed_to_bot:
            item["proactive_awaiting_reply"] = False
            item["proactive_ignored_streak"] = 0
            item.pop("proactive_delivery_uncertain", None)
        item["emoji_count"] = int(item.get("emoji_count", 0)) + _memory._emoji_count(text)
        item["question_count"] = int(item.get("question_count", 0)) + text.count("?") + text.count("？")
        style_flags = _memory._style_flags(text)
        for key, enabled in style_flags.items():
            if enabled:
                item[key] = int(item.get(key, 0)) + 1
        if style_flags["correction_count"]:
            item["last_quality_complaint"] = _memory._shorten(text, 80)
        _memory._merge_feature_counts(item, _memory._message_features(text))
        _memory._append_history(item, "user", text, now, actor_id=actor_id, nickname=nickname)
        item["topic_words"] = _memory._merge_topics(item.get("topic_words"), _memory._extract_topics(text))
        _memory._append_session_l3(self._session_l3, conversation_id, text, now, memory)
        affection_event = _memory._classify_affection_event(text)
        if update_affection:
            if conversation_id.startswith("private:"):
                import hashlib
                relation_id = str(event_id or hashlib.sha256(f"{now}:{text}".encode()).hexdigest())
                self.relationship_snapshot(conversation_id, item, now)
                snapshot = self.relationship_service(conversation_id).observe(
                    relation_id, text, now=now, impression=affection_event)
                item["affection_score"] = snapshot["affection_score"]
                item["relationship_pending_turn"] = {"id": relation_id, "text": text}
            else:
                _memory._update_affection(item, affection_event, is_owner, now=now)
        _memory._remember_structured_from_user(
            item,
            text,
            now,
            affection_event,
            visibility=visibility,
            source_context=source_context,
            scope_kind="group" if _memory._is_group_conversation(conversation_id) and ":user:" not in conversation_id else "person",
        )
        self._enqueue_memory_extraction(
            conversation_id,
            text,
            now,
            visibility=visibility,
            source_context=source_context,
            scope_kind="group" if _memory._is_group_conversation(conversation_id) and ":user:" not in conversation_id else "person",
        )
        if not _memory._is_group_conversation(conversation_id):
            _memory._remember_personal_event(item, text, now)
        self._save()

    @_locked_mutation
    def observe_bot(
        self,
        conversation_id: str,
        reply_text: str,
        sent_sticker: bool = False,
        now: float | None = None,
    ) -> None:
        if conversation_id.startswith("private:") and not _memory.is_memory_pollution_text(reply_text):
            try:
                self.knowledge.create(conversation_id, str(reply_text or ""), kind="assistant",
                                      title="亚托莉回复", occurred_at=now, coverage="assistant_output")
            except Exception as exc:
                _memory.LOGGER.warning("knowledge reply archive failed: %s", exc)
        reply_text = _memory._shorten(str(reply_text or ""), _memory.MAX_MEMORY_TEXT_CHARS)
        if _memory.is_memory_pollution_text(reply_text):
            return
        now = now or _memory.time.time()
        item = self._conversation(conversation_id)
        item["last_bot_at"] = now
        pending = item.get("relationship_pending_turn")
        if conversation_id.startswith("private:") and pending:
            snapshot = self.relationship_service(conversation_id).complete(pending["id"], pending["text"], now=now)
            item["affection_score"] = snapshot["affection_score"]
            item.pop("relationship_pending_turn", None)
        item["avg_bot_chars"] = _memory._running_average(
            _memory._as_float(item.get("avg_bot_chars")) or 0.0,
            int(item.get("bot_reply_count", 0)) + 1,
            len(reply_text),
        )
        item["bot_reply_count"] = int(item.get("bot_reply_count", 0)) + 1
        if sent_sticker:
            item["sent_sticker_count"] = int(item.get("sent_sticker_count", 0)) + 1
            item["last_sticker_at"] = now
        if not _memory.is_memory_pollution_text(reply_text):
            _memory._append_history(item, "assistant", reply_text, now)
        self._save()

    @_locked_mutation
    def remember_target(self, conversation_id: str, event: dict[str, _memory.Any]) -> None:
        item = self._conversation(conversation_id)
        if event.get("message_type") == "private":
            item["target"] = {
                "message_type": "private",
                "user_id": event.get("user_id"),
            }
        elif event.get("message_type") == "group":
            target = {
                "message_type": "group",
                "group_id": event.get("group_id"),
            }
            if ":user:" in conversation_id:
                target["user_id"] = event.get("user_id")
            item["target"] = target
        self._save()

    @_locked_mutation
    def observe_group_message(
        self,
        group_id: int | str,
        user_id: int | str,
        text: str,
        nickname: str | None = None,
        now: float | None = None,
        addressed_to_bot: bool = False,
        is_owner: bool = False,
    ) -> tuple[str, str]:
        group_conversation_id = f"group:{group_id}"
        member_conversation_id = f"group:{group_id}:user:{user_id}"
        if self._is_ignored_speaker(user_id):
            _memory.LOGGER.debug(
                "跳过已知机器人实例的群发言 actor=%s group=%s", user_id, group_id
            )
            return group_conversation_id, member_conversation_id
        self.observe_user(
            group_conversation_id,
            text,
            now=now,
            actor_id=user_id,
            nickname=nickname,
            is_owner=False,
            update_affection=False,
            update_group_activity=True,
            addressed_to_bot=addressed_to_bot,
            visibility=f"group:{group_id}",
            source_context=f"group:{group_id}",
        )
        self.observe_user(
            member_conversation_id,
            text,
            now=now,
            actor_id=user_id,
            nickname=nickname,
            is_owner=is_owner,
            update_affection=addressed_to_bot,
            update_group_activity=False,
            addressed_to_bot=addressed_to_bot,
            visibility=f"group:{group_id}",
            source_context=f"group:{group_id}",
        )
        self.remember_person_profile_from_group(
            group_id,
            user_id,
            text,
            now=now,
            is_owner=is_owner,
        )
        if addressed_to_bot:
            self.observe_affection_event(
                f"private:{user_id}",
                text,
                now=now,
                is_owner=is_owner,
            )
            self._observe_group_mood(group_conversation_id, text, now, user_id)
        return group_conversation_id, member_conversation_id

    def _observe_group_mood(
        self,
        group_conversation_id: str,
        text: str,
        now: float | None,
        actor_id: int | str | None,
    ) -> None:
        """群心情只由被 @ 的场合驱动。

        普通群聊是公共场合，她不会因为陌生人的闲聊就情绪起伏；被点名、被夸、
        被呛才是真实碰面。这里只更新 affect，不产生好感增量。
        """
        try:
            import hashlib
            relation_id = hashlib.sha256(
                f"group-mood:{now}:{actor_id}:{text}".encode()
            ).hexdigest()
            self.relationship_service(group_conversation_id).observe(
                relation_id,
                text,
                now=now,
                impression=_memory._classify_affection_event(text),
            )
        except Exception as exc:
            _memory.LOGGER.debug("群心情更新失败 %s: %s", group_conversation_id, exc)

    @_locked_mutation
    def remember_person_profile_from_group(
        self,
        group_id: int | str,
        user_id: int | str,
        text: str,
        now: float | None = None,
        is_owner: bool = False,
    ) -> None:
        if self._is_ignored_speaker(user_id):
            _memory.LOGGER.debug(
                "跳过已知机器人实例的群发言 actor=%s group=%s", user_id, group_id
            )
            return
        if _memory.is_memory_pollution_text(text):
            return
        now = now or _memory.time.time()
        item = self._conversation(f"private:{user_id}")
        self._initialize_relationship_affection(f"private:{user_id}", item, is_owner, now)
        memory = _memory._ensure_structured_memory(item)
        _memory._append_session_l3(
            self._session_l3,
            f"private:{user_id}",
            text,
            now,
            memory,
        )
        affection_event = _memory._classify_affection_event(text)
        _memory._remember_structured_from_user(
            item,
            text,
            now,
            affection_event,
            visibility=f"group:{group_id}",
            source_context=f"group:{group_id}",
        )
        self._enqueue_memory_extraction(
            f"private:{user_id}",
            text,
            now,
            visibility=f"group:{group_id}",
            source_context=f"group:{group_id}",
            scope_kind="person",
        )
        self._save()

    @_locked_mutation
    def observe_affection_event(
        self,
        conversation_id: str,
        text: str,
        now: float | None = None,
        is_owner: bool = False,
    ) -> None:
        if _memory.is_memory_pollution_text(text):
            return
        now = now or _memory.time.time()
        item = self._conversation(conversation_id)
        self._initialize_relationship_affection(conversation_id, item, is_owner, now)
        _memory._ensure_structured_memory(item)
        affection_event = _memory._classify_affection_event(text)
        if conversation_id.startswith("private:"):
            import hashlib
            self.relationship_snapshot(conversation_id, item, now)
            relation_id = hashlib.sha256(f"{now}:{text}".encode()).hexdigest()
            snapshot = self.relationship_service(conversation_id).observe(relation_id, text, now=now)
            item["affection_score"] = snapshot["affection_score"]
        else:
            _memory._update_affection(item, affection_event, is_owner, now=now)
        _memory._remember_important_interaction(item, text, now, affection_event)
        self._save()

    @_locked_mutation
    def record_iteration_decision(
        self,
        conversation_id: str,
        user_text: str,
        action: str,
        reason: str,
        now: float | None = None,
    ) -> None:
        if _memory.is_memory_pollution_text(user_text) or _memory.is_memory_pollution_text(reason):
            return
        now = now or _memory.time.time()
        item = self._conversation(conversation_id)
        rule_text = _memory._iteration_rule_text(user_text, action, reason)
        decisions = list(item.get("iteration_decisions") or [])
        decisions.append(
            {
                "at": now,
                "user_text": _memory._shorten(user_text, 120),
                "action": action,
                "reason": reason,
                "rule": rule_text,
            }
        )
        item["iteration_decisions"] = decisions[-20:]
        item["last_iteration_decision"] = decisions[-1]

        bucket_name = (
            "accepted_iteration_rules" if action == "accept" else "rejected_iteration_rules"
        )
        _memory._append_iteration_rule(
            item,
            bucket_name,
            {
                "at": now,
                "action": action,
                "rule": rule_text,
                "reason": reason,
                "source": _memory._shorten(user_text, 120),
            },
        )
        self._save()

    def recent_history(self, conversation_id: str, limit: int = 10) -> list[dict[str, _memory.Any]]:
        item = self._conversation(conversation_id, save=False)
        history = item.get("history")
        if not isinstance(history, list):
            return []
        return [entry for entry in history[-max(0, limit) :] if isinstance(entry, dict)]

    def _read_relation(
        self,
        conversation_id: str,
        item: dict[str, _memory.Any],
        now: float,
    ) -> dict[str, _memory.Any] | None:
        """取这一轮该用谁的心情。

        私聊沿用本人关系；群成员沿用他和亚托莉私聊时的心情，群里也能有脾气；
        群级用「群心情」，只由被 @ 的场合驱动，普通闲聊不牵动她的情绪。
        """
        if conversation_id.startswith("private:"):
            return self.relationship_snapshot(conversation_id, item, now)
        member = _memory._group_member_identity(conversation_id)
        if member:
            try:
                return self.relationship_service(f"private:{member[1]}").snapshot(now=now)
            except Exception as exc:
                _memory.LOGGER.debug("群成员心情读取失败 %s: %s", conversation_id, exc)
                return None
        if conversation_id.startswith("group:"):
            try:
                return self.relationship_service(conversation_id).snapshot(now=now)
            except Exception as exc:
                _memory.LOGGER.debug("群心情读取失败 %s: %s", conversation_id, exc)
                return None
        return None

    def profile(self, conversation_id: str, now: float | None = None) -> dict[str, _memory.Any]:
        now = now or _memory.time.time()
        item = self._profile_item(conversation_id)
        relation = self._read_relation(conversation_id, item, now)
        _memory._ensure_structured_memory(item)
        if _memory._decay_event_memories(item, now):
            self._save()
        if _memory._is_group_conversation(conversation_id) and ":user:" not in conversation_id:
            before_group_activity = item.get("group_activity_score")
            _memory._decay_group_activity(item, now)
            if item.get("group_activity_score") != before_group_activity:
                self._save()
        message_count = int(item.get("message_count", 0))
        avg_chars = _memory._as_float(item.get("avg_user_chars")) or 0.0
        avg_gap = _memory._as_float(item.get("avg_user_gap_seconds"))
        emoji_rate = (int(item.get("emoji_count", 0)) / max(1, message_count)) if message_count else 0.0
        question_rate = (
            int(item.get("question_count", 0)) / max(1, message_count)
        ) if message_count else 0.0
        correction_rate = (
            int(item.get("correction_count", 0)) / max(1, message_count)
        ) if message_count else 0.0
        direct_rate = (
            int(item.get("direct_request_count", 0)) / max(1, message_count)
        ) if message_count else 0.0
        comfort_rate = (
            int(item.get("comfort_request_count", 0)) / max(1, message_count)
        ) if message_count else 0.0
        abstract_rate = (
            int(item.get("abstract_signal_count", 0)) / max(1, message_count)
        ) if message_count else 0.0

        if avg_chars <= 12:
            target_chars = 36
            preferred_parts = 1
            length_style = "用户常发短句，回复要更短、更像即时聊天。"
        elif avg_chars <= 45:
            target_chars = 64
            preferred_parts = 2
            length_style = "用户消息长度中等，回复 1 到 2 条短句，别写成长段。"
        else:
            target_chars = 92
            preferred_parts = 3
            length_style = "用户愿意讲细节，回复可以多接一点具体内容，但仍要分短句。"

        if avg_gap is not None and avg_gap <= 45:
            pace_style = "用户互动节奏较快，优先短平快，不要连续追问。"
        elif avg_gap is not None and avg_gap >= 1800:
            pace_style = "用户间隔较久才回来，先自然回应当前消息，不要责备或刷屏。"
        else:
            pace_style = "按正常 QQ 聊天节奏回应。"

        if emoji_rate >= 0.35:
            emoji_style = "用户常用表情，可以偶尔加一个轻表情。"
        else:
            emoji_style = "表情要克制，优先靠语气而不是堆符号。"

        adaptation_styles: list[str] = []
        if correction_rate >= 0.12 or int(item.get("correction_count", 0)) >= 2:
            adaptation_styles.append("用户已经明确讨厌空泛套话和答非所问，回复前必须先给具体重点，别解释模型限制。")
        if direct_rate >= 0.18 or int(item.get("direct_request_count", 0)) >= 2:
            adaptation_styles.append("用户偏好直接结论和明确观点，少铺垫，先表态。")
        if comfort_rate >= 0.18 or int(item.get("comfort_request_count", 0)) >= 2:
            adaptation_styles.append("用户近期有情绪压力，难受时先具体安慰，再给一个小动作，不要讲大道理。")
        if abstract_rate >= 0.18 or int(item.get("abstract_signal_count", 0)) >= 2:
            adaptation_styles.append("用户能接抽象梗和轻吐槽，可以偶尔用一句自然吐槽，但别破坏正事。")
        accepted_rules = [
            rule.get("rule")
            for rule in (item.get("accepted_iteration_rules") or [])[-4:]
            if isinstance(rule, dict) and rule.get("rule")
        ]
        if accepted_rules:
            adaptation_styles.append(
                f"已采纳长期对话规则：{'；'.join(accepted_rules)}。这些规则要优先执行。"
            )
        last_iteration = item.get("last_iteration_decision")
        last_iteration_at = (
            _memory._as_float(last_iteration.get("at"))
            if isinstance(last_iteration, dict)
            else None
        )
        if (
            isinstance(last_iteration, dict)
            and last_iteration_at is not None
            and now - last_iteration_at <= 30 * 60
        ):
            action = last_iteration.get("action")
            reason = last_iteration.get("reason")
            if action == "accept":
                adaptation_styles.append(f"最近一次纠错已采纳：{reason}。下一轮要明显修正，不要重复旧问题。")
            elif action == "pushback":
                adaptation_styles.append(f"最近一次纠错需要保留判断：{reason}。可以认一半，但不要盲目改坏。")
            elif action == "reject":
                adaptation_styles.append(f"最近一次纠错已合理拒绝：{reason}。保持边界，但语气要傲娇不冷硬。")

        structured_memory = _memory._structured_memory_profile(
            item,
            self._session_l3.get(conversation_id)
            or (item.get("structured_memory") or {}).get("l3")
            or [],
        )
        affection_score = float(item.get("affection_score", _memory.DEFAULT_AFFECTION))
        group_activity_score = float(item.get("group_activity_score", _memory.GROUP_ACTIVITY_DEFAULT))
        topic_words = _memory._safe_topics(item.get("topic_words") or [])

        return {
            "conversation_id": conversation_id,
            "message_count": message_count,
            "avg_user_chars": avg_chars,
            "avg_user_gap_seconds": avg_gap,
            "emoji_rate": emoji_rate,
            "question_rate": question_rate,
            "correction_rate": correction_rate,
            "direct_rate": direct_rate,
            "comfort_rate": comfort_rate,
            "abstract_rate": abstract_rate,
            "prefers_direct": direct_rate >= 0.18 or int(item.get("direct_request_count", 0)) >= 2,
            "needs_comfort_first": comfort_rate >= 0.18 or int(item.get("comfort_request_count", 0)) >= 2,
            "likes_light_tucao": abstract_rate >= 0.18 or int(item.get("abstract_signal_count", 0)) >= 2,
            "last_quality_complaint": item.get("last_quality_complaint"),
            "last_iteration_decision": item.get("last_iteration_decision"),
            "accepted_iteration_rules": item.get("accepted_iteration_rules") or [],
            "rejected_iteration_rules": item.get("rejected_iteration_rules") or [],
            "feature_counts": item.get("feature_counts") or {},
            "last_sticker_at": _memory._as_float(item.get("last_sticker_at")),
            "target_reply_chars": target_chars,
            "preferred_parts": preferred_parts,
            "topic_words": topic_words,
            "structured_memory": structured_memory,
            "affection_score": affection_score,
            "relationship": relation,
            "affection_state": _memory._affection_state_text(affection_score),
            "group_activity_score": group_activity_score,
            "group_activity_state": _memory._group_activity_state_text(group_activity_score),
            "personal_question_interval": _memory._personal_question_interval(affection_score),
            "prompt_hint": f"{length_style}{pace_style}{emoji_style}{''.join(adaptation_styles)}",
        }

    def _profile_item(self, conversation_id: str) -> dict[str, _memory.Any]:
        item = self._conversation(conversation_id, save=False)
        member = _memory._group_member_identity(conversation_id)
        if not member:
            return item

        group_id, user_id = member
        canonical = self._data.get("conversations", {}).get(f"private:{user_id}")
        if not isinstance(canonical, dict):
            return item

        merged = dict(item)
        merged["structured_memory"] = _memory._merge_group_safe_structured_memory(
            item,
            canonical,
            f"group:{group_id}",
        )
        return merged

    def recall_context(
        self,
        conversation_id: str,
        user_text: str,
        now: float | None = None,
    ) -> str:
        profile = self.profile(conversation_id, now=now)
        context = ""
        try:
            context = self._retrieval.build(profile, user_text)
        except Exception as exc:  # 检索索引是增强项，绝不能让它阻断 QQ 回复。
            _memory.LOGGER.warning("semantic retrieval fallback: %s", exc)
        context = context or _memory._format_recall_context(profile, user_text)
        try:
            evidence = self.knowledge.recall(conversation_id, user_text, config=self._knowledge_config) if self.knowledge.path.exists() else ""
            return "\n\n".join(part for part in (context, evidence) if part)
        except Exception as exc:
            _memory.LOGGER.warning("knowledge recall failed: %s", exc)
            return context

    def retrieval_status(self) -> dict[str, _memory.Any]:
        """为 WebUI/诊断提供索引状态，不暴露任何跨会话的记忆内容。"""

        return self._retrieval.status()
