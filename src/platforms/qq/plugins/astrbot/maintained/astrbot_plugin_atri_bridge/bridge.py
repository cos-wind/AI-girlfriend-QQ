"""QQ event translation, testable without AstrBot or a real account."""
import json

from atri_platform.client import IngressEvent
from atri_platform.delivery import DeliveryPipeline


class QQBridge:
    def __init__(self, client, ledger, *, platform_ids, enabled=False, allow_groups=True):
        self.client = client
        self.platform_ids = set(platform_ids)
        self.enabled = enabled
        self.allow_groups = allow_groups
        # Same claim→generate→send→record pipeline as the WeChat channel.
        self.pipeline = DeliveryPipeline(ledger, client)

    def normalize(self, event):
        if (not self.enabled or event.get_platform_name() != 'aiocqhttp'
                or event.get_platform_id() not in self.platform_ids):
            return None
        actor, account = str(event.get_sender_id()), str(event.get_self_id())
        text = event.get_message_str().strip()
        message_id = str(getattr(event.message_obj, 'message_id', '') or '')
        if not actor or not account or actor == account or not text or not message_id:
            return None
        group = str(event.get_group_id() or '')
        if group and (not self.allow_groups or not getattr(event, 'is_at_or_wake_command', False)):
            return None
        # AstrBot instance + actual logged-in QQ. Changing either cannot reuse
        # the old account's profile, context or delivery receipts.
        account_id = json.dumps([event.get_platform_id(), account], separators=(',', ':'))
        return IngressEvent('qq', account_id, group or actor, actor, message_id, text,
                            event.get_sender_name(), 'group' if group else 'private')

    async def handle(self, event):
        incoming = self.normalize(event)
        if incoming is None:
            return False
        # Stop default LLM and downstream handlers before waiting for the core.
        # Direct event.send is independent of the pipeline's stopped result.
        event.should_call_llm(False)
        event.stop_event()

        async def send(reply):
            await event.send(event.plain_result(reply))

        outcome = await self.pipeline.run(incoming, send)
        return outcome in {'submitted', 'duplicate'}
