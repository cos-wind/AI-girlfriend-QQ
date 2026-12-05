import asyncio
from contextlib import suppress
import json
import time
import sys
from collections import OrderedDict

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools, register

from atri_platform.client import CoreClient
from atri_platform.delivery import DeliveryLedger
from .bridge import QQBridge
from .relay import OneBotRelay


@register('atri_bridge', 'ATRI', 'QQ → ATRI 统一聊天核心桥接', '0.4.0')
class AtriBridgePlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.bridge = None
        self._monitor = None
        self._proactive_scope_task = None
        self._enabled = config.get('enabled', False)
        self._onebot_url = config.get('onebot_url', '')
        self._onebot_token = config.get('onebot_token', '')
        self._relays = {}
        self._history_clients = {}
        self._messages = OrderedDict()
        self._capabilities = None
        self._config = config
        from .culture import CultureBridge
        self._culture = CultureBridge(context, config)
        from .proactive_history import ProactiveHistory
        self._proactive_history = ProactiveHistory(context, config)
        self._platform_ids = config.get('platform_ids', [])
        # Native plugin ingress keeps each existing chat transport in charge of
        # delivery. Decisions travel back as OneBot actions on that same client.
        self._ingress = dict(item.split('=', 1) for item in config.get('ingress_accounts', []) if '=' in item)
        # Native ingress owns delivery. Saved legacy relay settings must not
        # start a second transport or make online status depend on a retired core.
        if self._ingress:
            self._onebot_url = ''
        if self._enabled and self._onebot_url and len(self._platform_ids) != 1:
            raise ValueError('Full chat requires exactly one platform instance')
        self._state = StarTools.get_data_dir('atri_bridge') / 'connection.json'
        if self._enabled and not self._onebot_url and not self._ingress:
            self.bridge = QQBridge(
                CoreClient(config.get('core_url', 'http://127.0.0.1:8795'), config.get('core_api_key', '')),
                DeliveryLedger(StarTools.get_data_dir('atri_bridge') / 'delivery.sqlite3'),
                platform_ids=self._platform_ids, enabled=True,
                allow_groups=config.get('allow_groups', True))

    async def initialize(self):
        if self._enabled:
            if self._config.get('capability_port'):
                from .capabilities import CapabilityServer
                self._capabilities = CapabilityServer(self.context, self._config, self._culture)
                await self._capabilities.start()
            self._monitor = asyncio.create_task(self._watch_connection())
            if self._config.get('proactive_all_contacts', False):
                from .proactive_scope import ProactiveScope
                self._proactive_scope_task = asyncio.create_task(
                    ProactiveScope(self.context, self._config).run())

    async def terminate(self):
        if self._proactive_scope_task:
            self._proactive_scope_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._proactive_scope_task
        if self._capabilities:
            await self._capabilities.close()
        if self._monitor:
            self._monitor.cancel()
            with suppress(asyncio.CancelledError):
                await self._monitor
        for client, callback, relay in self._relays.values():
            for kind in ('message', 'notice', 'meta_event'):
                client.unsubscribe(kind, callback)
            await relay.close()
        self._relays.clear()
        for client, callback in self._history_clients.values():
            client.unsubscribe('notice', callback)
        self._history_clients.clear()
        self._write_connection(False)

    def _attach_history(self, instance, client):
        previous = self._history_clients.get(instance)
        if previous and previous[0] is client:
            return
        if previous:
            previous[0].unsubscribe('notice', previous[1])
        async def observe(payload):
            if (payload.get('notice_type') == 'atri_core_sent'
                    and str(payload.get('self_id')) == self._ingress.get(instance)):
                await self._proactive_history.sent(instance, payload.get('request', {}))
                with suppress(Exception):
                    await self._culture.sent(payload.get('request', {}), account=str(payload.get('self_id')))
        client.subscribe('notice', observe)
        self._history_clients[instance] = (client, observe)

    async def _attach_relay(self, instance, client):
        if instance in self._relays:
            previous, callback, relay = self._relays[instance]
            if previous is client:
                return relay
            for kind in ('message', 'notice', 'meta_event'):
                previous.unsubscribe(kind, callback)
            await relay.close()
            del self._relays[instance]
        # One complete QQ transport per process. Multiple accounts must not
        # share a OneBotServer or its active outbound connection set.
        if self._relays:
            raise ValueError('Full chat requires exactly one platform instance')
        relay = OneBotRelay(client, self._onebot_url, self._onebot_token)
        async def sent(request):
            await self._proactive_history.sent(instance, request)
            await self._culture.sent(request)
        relay.on_sent = sent

        async def forward(payload):
            # Messages pass through plugin command handling before core routing.
            if payload.get('post_type') == 'message':
                return
            if not await relay.forward(payload):
                logger.warning('ATRI full QQ transport unavailable; event not replayed')

        for kind in ('message', 'notice', 'meta_event'):
            client.subscribe(kind, forward)
        self._relays[instance] = (client, forward, relay)
        await relay.start()
        return relay

    def _write_connection(self, online, uin=''):
        temporary = self._state.with_suffix('.tmp')
        try:
            temporary.write_text(json.dumps({'online': online, 'uin': str(uin),
                                             'updated': time.time()}), encoding='utf-8')
            temporary.replace(self._state)
        except PermissionError:
            # A Windows status reader can briefly deny replacement. The next
            # probe refreshes it; persistent denial makes the old state expire.
            # Never block the async message loop or kill the monitor for this.
            pass

    async def _watch_connection(self):
        while True:
            if self._config.get('culture_enabled', False):
                self._culture.plugin()
            online, uin = False, ''
            for instance in self._culture.bindings:
                platform = self.context.get_platform_inst(instance)
                if platform is not None:
                    self._attach_history(instance, platform.get_client())
            for instance in self._platform_ids:
                try:
                    platform = self.context.get_platform_inst(instance)
                    if platform is None:
                        continue
                    client = platform.get_client()
                    if instance in self._ingress and (self._config.get('proactive_all_contacts', False)
                                                     or instance in self._culture.bindings):
                        self._attach_history(instance, client)
                    relay = await self._attach_relay(instance, client) if self._onebot_url else None
                    status = await asyncio.wait_for(client.get_status(), 2)
                    identity = await asyncio.wait_for(client.get_login_info(), 2)
                    uin = str(identity.get('user_id') or '')
                    self._culture.identity(uin)
                    self._proactive_history.identity(uin)
                    online = status.get('online') is True and bool(uin)
                    if relay is not None:
                        online = online and relay.ready.is_set()
                    if online:
                        break
                except Exception:
                    continue
            self._write_connection(online, uin if online else '')
            await asyncio.sleep(3)

    @filter.event_message_type(
        filter.EventMessageType.PRIVATE_MESSAGE | filter.EventMessageType.GROUP_MESSAGE,
        priority=sys.maxsize + 1,
    )
    async def reserve_message(self, event: AstrMessageEvent):
        if self._config.get('culture_enabled', False):
            self._culture.plugin()
        if self._ingress_event(event):
            event.should_call_llm(False)
            raw = event.message_obj.raw_message
            account = str(raw.get('self_id', ''))
            if account != str(self._ingress[event.get_platform_id()]):
                event.stop_event()
                return
            key = (account, str(raw.get('message_id')))
            if raw.get('message_id') is not None:
                if key in self._messages:
                    event.stop_event()
                    return
                self._messages[key] = None
                if len(self._messages) > 2048:
                    self._messages.popitem(last=False)
            self._culture.observe(event)
            await self._proactive_history.observe(event)
            from .routing import has_plugin_command
            claimed = has_plugin_command(event)
            # Resolve BEFORE running handlers. A slow command must never fall
            # through to a second chatbot. Permission checks remain native.
            segments = raw.get('message', [])
            empty_wake = (len(segments) == 1 and (
                segments[0].get('type') == 'at'
                and str(segments[0].get('data', {}).get('qq')) == account
                or segments[0].get('type') == 'text'
                and segments[0].get('data', {}).get('text', '').strip()
                    in self.context.get_config().get('wake_prefix', [])))
            if claimed or empty_wake:
                await self._ingress_decision(event, claimed)
            if empty_wake and not claimed:
                event.stop_event()
            return
        if self._config.get('culture_enabled', False):
            self._culture.plugin()
        if not self._owns(event):
            return
        event.should_call_llm(False)
        if self._config.get('culture_enabled', False):
            self._culture.observe(event)
        raw = getattr(event.message_obj, 'raw_message', {})
        key = (str(raw.get('self_id')), str(raw.get('message_id')))
        if raw.get('message_id') is not None:
            if key in self._messages:
                event.stop_event()
                return
            self._messages[key] = None
            if len(self._messages) > 2048:
                self._messages.popitem(last=False)
        await self._proactive_history.observe(event)
        # AstrBot's built-in empty-mention waiter runs at sys.maxsize - 1.
        # It would consume the next message and start its own conversation.
        # Preserve these content-free wake events for the existing core instead.
        from .routing import has_plugin_command
        segments = raw.get('message', [])
        prefixes = self.context.get_config().get('wake_prefix', [])
        if (not has_plugin_command(event) and len(segments) == 1
                and (segments[0].get('type') == 'at'
                     and str(segments[0].get('data', {}).get('qq')) == str(raw.get('self_id'))
                     or segments[0].get('type') == 'text'
                     and segments[0].get('data', {}).get('text', '').strip() in prefixes)):
            entry = self._relays.get(event.get_platform_id())
            if entry and not await entry[2].forward(dict(raw)):
                logger.warning('ATRI full QQ transport unavailable; event not replayed')
            event.stop_event()

    def _owns(self, event):
        return (self._enabled and self._onebot_url
                and event.get_platform_name() == 'aiocqhttp'
                and event.get_platform_id() in self._platform_ids)

    def _ingress_event(self, event):
        return (self._enabled and event.get_platform_name() == 'aiocqhttp'
                and event.get_platform_id() in self._ingress)

    async def _ingress_decision(self, event, claimed):
        client = self.context.get_platform_inst(event.get_platform_id()).get_client()
        await client.call_action('atri_plugin_route',
            message_id=str(event.message_obj.raw_message.get('message_id', '')),
            consumed=bool(claimed))

    @filter.event_message_type(
        filter.EventMessageType.PRIVATE_MESSAGE | filter.EventMessageType.GROUP_MESSAGE,
        priority=-100000,
    )
    async def on_message(self, event: AstrMessageEvent):
        if self._ingress_event(event):
            from .routing import has_plugin_command
            if not has_plugin_command(event):
                await self._ingress_decision(event, False)
                event.stop_event()
            return
        if self._owns(event):
            from .routing import has_plugin_command
            event.should_call_llm(False)
            # AstrBot has already matched filters and checked permissions.
            # Passive listeners run first; explicit commands own the message
            # even when they return no text (e.g. denied by plugin permissions).
            if has_plugin_command(event):
                return
            raw = getattr(event.message_obj, 'raw_message', {})
            if raw.get('post_type') == 'message':
                entry = self._relays.get(event.get_platform_id())
                if entry and not await entry[2].forward(dict(raw)):
                    logger.warning('ATRI full QQ transport unavailable; event not replayed')
            event.stop_event()
            return
        if self.bridge is None:
            return
        try:
            await self.bridge.handle(event)
        except Exception as exc:
            # Do not dump URLs, tokens, message contents or provider error bodies.
            logger.error('ATRI bridge failed (%s); event will not be resent automatically', type(exc).__name__)
