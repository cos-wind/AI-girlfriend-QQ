"""Small reviewed adapter for Self Learning 4.4.3, without its reply engine."""
import asyncio
import time
from collections import OrderedDict


class CultureBridge:
    def __init__(self, context, config):
        self.context, self.config = context, config
        self.groups = OrderedDict()
        self.account = str(config.get('culture_account', ''))
        self.bindings = dict(item.split('=', 1) for item in config.get('culture_bindings', []) if '=' in item)
        ingress = dict(item.split('=', 1) for item in config.get('ingress_accounts', []) if '=' in item)
        if self.bindings and any(not a.isdecimal() or ingress.get(p) != a for p, a in self.bindings.items()):
            raise ValueError('Culture bindings must match native ingress accounts')

    def key(self, account, group):
        return f'{account}:{group}' if self.bindings else str(group)

    def valid_key(self, key):
        account, sep, group = str(key).partition(':')
        return bool(sep and account in self.bindings.values() and group.isdecimal())

    def identity(self, account):
        account = str(account)
        if not self.bindings and account != self.account:
            self.groups.clear()
            self.account = account

    def owns(self, event):
        if self.bindings:
            return (self.config.get('culture_enabled', False)
                    and self.bindings.get(event.get_platform_id()) == str(event.get_self_id())
                    and str(event.get_group_id() or '').isdecimal())
        return (self.config.get('culture_enabled', False)
                and str(self.config.get('culture_account', '')) == str(event.get_self_id())
                and event.get_platform_id() in self.config.get('platform_ids', [])
                and bool(event.get_group_id()))

    def observe(self, event):
        if not self.config.get('culture_enabled', False):
            return
        if hasattr(event, 'set_extra'):
            from .routing import has_plugin_command
            raw = getattr(getattr(event, 'message_obj', None), 'raw_message', {})
            segments = raw.get('message', []) if isinstance(raw, dict) else []
            text = ''.join(s.get('data', {}).get('text', '') for s in segments
                           if isinstance(s, dict) and s.get('type') == 'text')
            # AstrBot strips wake/command prefixes before passive listeners.
            # Preserve ownership before those listeners see the edited text.
            event.set_extra('atri_culture_command', has_plugin_command(event) or text.lstrip().startswith('/'))
        if event.get_platform_id() in self.config.get('platform_ids', []):
            self.identity(event.get_self_id())
        if not self.owns(event):
            return
        self.groups[self.key(str(event.get_self_id()), str(event.get_group_id()))] = None
        if len(self.groups) > 2048:
            self.groups.popitem(last=False)
        self.plugin()  # Install capture guard before the upstream passive hook runs.

    def plugin(self):
        enabled = self.context.get_config().get('plugin_set', ['*'])
        for star in self.context.get_all_stars():
            if (star.name != 'astrbot_plugin_self_learning' or not star.activated
                    or (enabled != ['*'] and star.name not in enabled)):
                continue
            plugin = star.star_cls
            if plugin is None or str(star.version) != '4.4.3':
                return None
            if not getattr(plugin, '_atri_capture_guard', False):
                original = plugin._process_learning_message
                async def scoped(group, sender, text, event):
                    command = (event.get_extra('atri_culture_command', False)
                               if hasattr(event, 'get_extra') else False)
                    if self.owns(event) and not command:
                        key = self.key(str(event.get_self_id()), str(event.get_group_id()))
                        return await original(key, sender, text, event)
                plugin._process_learning_message = scoped
                if self.bindings:
                    # The upstream after-send hook has no account key. Reject
                    # bare keys; the bridge records confirmed sends explicitly.
                    db = plugin.db_manager
                    save = db.save_bot_message
                    async def scoped_save(group_id, message, timestamp=None):
                        if self.valid_key(group_id):
                            return await save(group_id=group_id, message=message, **(
                                {'timestamp': timestamp} if timestamp is not None else {}))
                        return False
                    db.save_bot_message = scoped_save
                    orchestrator = getattr(plugin, '_group_orchestrator', None)
                    if orchestrator:
                        start = orchestrator.smart_start_learning_for_group
                        async def scoped_start(group_id):
                            if self.valid_key(group_id):
                                return await start(group_id)
                        orchestrator.smart_start_learning_for_group = scoped_start
                plugin._atri_capture_guard = True
            return plugin
        return None

    async def lookup(self, account, peer, text, scope='group'):
        """Group reads stay inside the captured window; private reads only reach
        the explicitly shared dictionary so group chat never leaks into 1:1."""
        empty = {'jargon': [], 'examples': []}
        if scope not in ('group', 'private'):
            return empty
        key = self.key(account, f'private:{peer}' if scope == 'private' else peer)
        if (not self.config.get('culture_enabled', False)
                or (account not in self.bindings.values() if self.bindings else (
                    account != str(self.config.get('culture_account', '')) or account != self.account))
                or (scope == 'group' and key not in self.groups)):
            return empty
        group = key
        plugin = self.plugin()
        db = getattr(plugin, 'db_manager', None)
        if not db or not db.is_ready:
            return empty
        async def read():
            # A 1:1 chat has no captured window of its own and must not receive
            # another chat's discussion, so private lookups stay dictionary-only.
            recent = (await self.recent_context(db, group, account)
                      if scope == 'group' else [])
            # Delegate matching, explicit global sharing and cache invalidation
            # to the learning plugin instead of maintaining a second reader.
            query = getattr(plugin, 'jargon_query_service', None)
            # Current message wins the five-term budget. Neighbouring speakers
            # supply vocabulary for short follow-ups, never historical memory.
            jargon = await query.match_jargons(text, group) if query else []
            if query and recent and len(jargon) < 5:
                contextual = await query.match_jargons('\n'.join(r['text'] for r in recent), group)
                terms = {r['term'] for r in jargon}
                jargon = (jargon + [r for r in contextual if r['term'] not in terms])[:5]
            examples = await db.get_approved_few_shots(group, limit=2)
            result = {'jargon': jargon, 'examples': [s[:600] for s in examples[:2] if isinstance(s, str)]}
            if recent:
                result['recent_messages'] = recent
            return result
        return await asyncio.wait_for(read(), .5)

    async def recent_context(self, db, group, account):
        """Reuse upstream capture, keeping only a short, contiguous live window."""
        if not hasattr(db, 'get_recent_raw_messages'):
            return []
        try:
            rows = await asyncio.wait_for(db.get_recent_raw_messages(group, limit=24), .15)
        except Exception:
            return []  # An optional history read must not remove dictionary hits.
        now, selected = time.time(), []
        for row in rows:
            try:
                stamp = float(row['timestamp'])
                sender = str(row.get('sender_id') or '')
                text = row.get('message')
                if (row.get('group_id') != group or not 0 <= now - stamp <= 180
                        or not sender or sender == str(account)
                        or str(row.get('sender_qq') or '') == str(account)
                        or not isinstance(text, str) or not text.strip()
                        or text.lstrip().startswith('/')):
                    continue
                selected.append((stamp, sender, str(row.get('sender_name') or '群友'), text))
            except (KeyError, TypeError, ValueError):
                continue
        selected.sort(key=lambda r: r[0], reverse=True)
        window, seen, previous = [], set(), now
        for stamp, sender, name, text in selected:
            if previous - stamp > 90:
                break  # Do not revive a discussion after a quiet interval.
            previous = stamp
            identity = (stamp, sender, text)
            if identity not in seen:
                seen.add(identity)
                window.append((stamp, sender, name, text))
            if len(window) == 8:
                break
        speakers, result = {}, []
        for stamp, sender, name, text in reversed(window):
            speakers.setdefault(sender, f'群友{len(speakers) + 1}')
            # Local speaker labels distinguish duplicate nicknames without
            # passing account IDs to the model or treating these as its words.
            display = ' '.join(name.split())[:40]
            if display.isdecimal():
                display = '群友'
            result.append({'speaker': f'{display}（{speakers[sender]}）',
                           'text': ' '.join(text.split())[:400], 'age_seconds': int(now - stamp)})
        return result

    async def sent(self, request, account=None):
        """Capture only successful core outbound group text, never attempted sends."""
        if not self.config.get('culture_enabled', False):
            return
        if self.bindings and str(account) not in self.bindings.values():
            return
        if not self.bindings and self.account != str(self.config.get('culture_account', '')):
            return
        params = request.get('params', {})
        group = self.key(str(account), str(params.get('group_id', '')))
        if request.get('action') not in ('send_group_msg', 'send_msg') or group not in self.groups:
            return
        message = params.get('message')
        # Raw strings may contain CQ markup; only collect explicit text segments.
        if not isinstance(message, list):
            return
        text = ''.join(s.get('data', {}).get('text', '') for s in message
                       if isinstance(s, dict) and s.get('type') == 'text').strip()
        plugin = self.plugin()
        db = getattr(plugin, 'db_manager', None)
        if text and db and db.is_ready:
            # This is a background notice, not the chat response path. SQLite
            # may briefly serialize concurrent captures from the two accounts.
            await asyncio.wait_for(db.save_bot_message(group_id=group, message=text[:8000]), 3)
