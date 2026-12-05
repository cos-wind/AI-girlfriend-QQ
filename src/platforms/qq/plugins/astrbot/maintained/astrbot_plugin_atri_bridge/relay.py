"""Lossless local OneBot transport; no personality, memory or reply generation."""
import asyncio
from collections import OrderedDict
from contextlib import suppress
import json
from urllib.parse import urlsplit

from websockets.asyncio.client import connect


class OneBotRelay:
    def __init__(self, client, url, token):
        target = urlsplit(url)
        if (target.scheme != 'ws' or target.hostname != '127.0.0.1'
                or target.path != '/onebot' or target.username or target.password
                or target.query or target.fragment or not token):
            raise ValueError('Full QQ relay requires an authenticated loopback endpoint')
        self.client, self.url, self.token = client, url, token
        self.ready = asyncio.Event()
        self._socket = None
        self._runner = None
        self._seen = OrderedDict()
        self.on_sent = None

    async def start(self):
        if self._runner is None:
            self._runner = asyncio.create_task(self._run())

    async def close(self):
        if self._runner is not None:
            self._runner.cancel()
            with suppress(asyncio.CancelledError):
                await self._runner
            self._runner = None
        self.ready.clear()
        self._socket = None

    async def forward(self, payload):
        socket = self._socket
        if socket is None or not self.ready.is_set():
            return False
        key = None
        if payload.get('post_type') == 'message' and payload.get('message_id') is not None:
            key = (str(payload.get('self_id')), str(payload['message_id']))
            if key in self._seen:
                return True
            # Claim before send. A failed send may already have reached the core;
            # never automatically replay it after reconnecting.
            self._seen[key] = None
            if len(self._seen) > 2048:
                self._seen.popitem(last=False)
        try:
            await socket.send(json.dumps(dict(payload), ensure_ascii=False))
            return True
        except Exception:
            return False

    async def _execute(self, socket, request):
        response = {'echo': request.get('echo')}
        try:
            data = await asyncio.wait_for(self.client.call_action(
                request['action'], **request.get('params', {})), timeout=180)
            response.update(status='ok', retcode=0, data=data)
        except Exception as exc:
            # QQ errors are delivery failures, never successful empty receipts.
            code = getattr(exc, 'retcode', -1) or -1
            response.update(status='failed', retcode=code, data=None,
                            wording='OneBot action failed')
        with suppress(Exception):
            await socket.send(json.dumps(response, ensure_ascii=False))
        if response.get('status') == 'ok' and self.on_sent:
            # Learning failure never changes an already successful delivery receipt.
            with suppress(Exception):
                await self.on_sent(request)

    async def _run(self):
        while True:
            tasks = set()
            try:
                async with connect(self.url, additional_headers={
                        'Authorization': 'Bearer ' + self.token},
                        max_size=16 * 1024 * 1024, open_timeout=3) as socket:
                    self._socket = socket
                    self.ready.set()
                    async for raw in socket:
                        request = json.loads(raw)
                        if not isinstance(request, dict) or not isinstance(request.get('action'), str):
                            continue
                        # Keep the reader free for action results, events and
                        # proactive sends; bound concurrent platform operations.
                        if len(tasks) >= 64:
                            await socket.send(json.dumps({'status': 'failed', 'retcode': -1,
                                'echo': request.get('echo'), 'wording': 'Relay busy'}))
                            continue
                        task = asyncio.create_task(self._execute(socket, request))
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
            except Exception:
                pass
            finally:
                self.ready.clear()
                self._socket = None
                for task in tasks:
                    task.cancel()
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.sleep(1)
