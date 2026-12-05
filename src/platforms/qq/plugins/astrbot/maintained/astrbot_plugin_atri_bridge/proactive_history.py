"""Record recent text for explicitly enabled proactive sessions, without replying."""
import asyncio


class ProactiveHistory:
    def __init__(self, context, config):
        self.context, self.config = context, config
        self.account = ''

    def identity(self, account):
        self.account = str(account)

    async def _prune(self, platform, target):
        # AstrBot 4.26 manager.delete(offset_sec) deletes NEWER rows. Explicitly
        # remove only expired rows in this account's platform/session instead.
        from datetime import datetime, timedelta, timezone
        from sqlalchemy import delete
        from astrbot.core.db.po import PlatformMessageHistory
        async with self.context.message_history_manager.db.get_db() as session:
            async with session.begin():
                await session.execute(delete(PlatformMessageHistory).where(
                    PlatformMessageHistory.platform_id == platform,
                    PlatformMessageHistory.user_id == str(target),
                    PlatformMessageHistory.created_at < datetime.now(timezone.utc) - timedelta(days=7)))

    async def _record(self, platform, kind, target, text, sender, name):
        session = f'{platform}:{kind}:{target}'
        allowed = (platform in self.config.get('platform_ids', [])
                   if self.config.get('proactive_all_contacts', False)
                   else session in self.config.get('proactive_history_sessions', []))
        if (not self.account or self.account != str(self.config.get('proactive_history_account', ''))
                or not allowed or not text):
            return
        manager = self.context.message_history_manager
        async def save():
            await manager.insert(platform_id=platform, user_id=str(target),
                                 content={'type': 'bot' if sender == self.account else 'user',
                                          'text': text[:8000]},
                                 sender_id=str(sender), sender_name=str(name))
            await self._prune(platform, target)
        try:
            await asyncio.wait_for(save(), .5)
        except Exception as exc:
            # History availability must never block or replace normal QQ delivery.
            from astrbot.api import logger
            logger.warning('ATRI proactive history unavailable (%s); normal routing continues', type(exc).__name__)

    async def observe(self, event):
        # Ignore other ingress accounts before touching the selected identity.
        if str(event.get_self_id()) != str(self.config.get('proactive_history_account', '')):
            return
        self.identity(event.get_self_id())
        group = event.get_group_id()
        await self._record(event.get_platform_id(), 'GroupMessage' if group else 'FriendMessage',
                           group or event.get_sender_id(), event.message_str,
                           event.get_sender_id(), event.get_sender_name())

    async def sent(self, platform, request):
        if request.get('action') not in ('send_group_msg', 'send_private_msg', 'send_msg'):
            return
        params = request.get('params', {})
        group = params.get('group_id')
        message = params.get('message', [])
        if not isinstance(message, list):
            return
        text = ''.join(s.get('data', {}).get('text', '') for s in message
                       if isinstance(s, dict) and s.get('type') == 'text').strip()
        await self._record(platform, 'GroupMessage' if group else 'FriendMessage',
                           group or params.get('user_id', ''), text, self.account, 'bot')
