"""Opt-in bridge for reviewed event-independent AstrBot decorator tools.

No fabricated chat event or administrator identity is provided. Native QQ
tools and command handlers stay on AstrBot's real event pipeline.
"""
import asyncio
import inspect
import json
import secrets
from contextlib import aclosing

from aiohttp import web


class CapabilityServer:
    def __init__(self, context, config, culture=None):
        self.context, self.config = context, config
        self.culture = culture
        self.runner = None
        self.limit = asyncio.Semaphore(4)

    def tools(self):
        from astrbot.core.star.star import star_map
        enabled = self.context.get_config().get('plugin_set', ['*'])
        allowed = set(self.config.get('shared_tools', []))
        result = {}
        for tool in self.context.get_llm_tool_manager().func_list:
            owner = star_map.get(tool.handler_module_path)
            if (tool.name in allowed and tool.active and tool.handler and owner
                    and owner.activated and (enabled == ['*'] or owner.name in enabled)
                    and not getattr(tool, 'is_background_task', False)):
                result['astrbot__' + tool.name] = tool
        return result

    async def start(self):
        token = self.config.get('capability_token', '')
        if not token:
            raise ValueError('Capability token required')

        @web.middleware
        async def authorize(request, handler):
            if not secrets.compare_digest(request.headers.get('Authorization', ''), 'Bearer ' + token):
                raise web.HTTPUnauthorized()
            return await handler(request)

        app = web.Application(middlewares=[authorize], client_max_size=65536)
        app.router.add_get('/capabilities', self.inventory)
        app.router.add_post('/execute', self.execute)
        app.router.add_post('/culture', self.group_culture)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        try:
            await web.TCPSite(self.runner, '127.0.0.1', int(self.config['capability_port'])).start()
        except BaseException:
            await self.close()
            raise

    async def close(self):
        if self.runner:
            await self.runner.cleanup()
            self.runner = None

    async def inventory(self, request):
        tools = [{'type': 'function', 'function': {'name': name,
                  'description': tool.description, 'parameters': tool.parameters}}
                 for name, tool in self.tools().items()]
        tools.insert(0, {'type': 'function', 'function': {'name': 'astrbot__host_status',
            'description': '查询本机 AstrBot 插件宿主及已安装插件状态，不执行 QQ 操作。',
            'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False}}})
        return web.json_response({'tools': tools, 'mode': 'reviewed-event-independent',
            'plugins': [{'name': s.name, 'version': s.version, 'enabled': s.activated}
                        for s in self.context.get_all_stars()]})

    async def group_culture(self, request):
        try:
            data = await request.json()
            # Exactly one scope: `group` keeps the existing contract, `private`
            # serves 1:1 chats from the shared dictionary only.
            if not isinstance(data, dict):
                raise web.HTTPBadRequest()
            scope = 'private' if 'private' in data else 'group'
            if (('group' in data and 'private' in data)
                    or not isinstance(data.get(scope), str) or not data[scope].isdecimal()
                    or not isinstance(data.get('account'), str) or not data['account'].isdecimal()
                    or not isinstance(data.get('text'), str) or len(data['text']) > 4000):
                raise web.HTTPBadRequest()
            async with self.limit:
                result = (await self.culture.lookup(data['account'], data[scope], data['text'], scope)
                          if self.culture else {'jargon': [], 'examples': []})
            return web.json_response(result)
        except web.HTTPException:
            raise
        except Exception:
            return web.json_response({'jargon': [], 'examples': []})

    async def execute(self, request):
        try:
            data = await request.json()
            if not isinstance(data, dict):
                raise web.HTTPBadRequest()
            if data.get('name') == 'astrbot__host_status' and data.get('arguments', {}) == {}:
                return web.json_response({'result': json.dumps({'online': True,
                    'plugins': [{'name': s.name, 'version': s.version, 'enabled': s.activated}
                                for s in self.context.get_all_stars()]}, ensure_ascii=False)})
            tool = self.tools().get(data.get('name'))
            arguments = data.get('arguments', {})
            if tool is None or not isinstance(arguments, dict):
                raise web.HTTPForbidden()
            # Validate required fields/types before invoking third-party code.
            import jsonschema
            jsonschema.validate(arguments, tool.parameters)
            async def limited():
                async with self.limit:
                    return await self.invoke(tool, arguments)
            result = await asyncio.wait_for(limited(), 15)
            return web.json_response({'result': result[:16000]})
        except web.HTTPException:
            raise
        except Exception as exc:
            # Never return raw plugin exceptions or credentials.
            return web.json_response({'result': '工具执行失败：' + type(exc).__name__}, status=200)

    @staticmethod
    async def invoke(tool, arguments):
        value = tool.handler(None, **arguments)
        if inspect.isasyncgen(value):
            parts = []
            async with aclosing(value):
                async for item in value:
                    if not isinstance(item, str):
                        raise TypeError('Context-dependent result')
                    parts.append(item)
                    if len(parts) > 64 or sum(map(len, parts)) > 16000:
                        raise ValueError('Tool output too large')
            value = '\n'.join(parts)
        if inspect.isawaitable(value):
            value = await value
        # Direct-send results require real platform context, so are unsupported.
        if not isinstance(value, (str, dict, list, int, float, bool, type(None))):
            raise TypeError('Context-dependent result')
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
