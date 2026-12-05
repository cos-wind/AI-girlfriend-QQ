"""Adapt upstream QQ Space to isolated, explicitly bound account instances."""
import copy
import asyncio
import functools
import inspect
from http.cookies import SimpleCookie

from astrbot.api.event import filter
from astrbot.api.star import Star
from astrbot.core.star.filter import HandlerFilter
from astrbot.core.star.filter.command import CommandFilter
from astrbot.core.star.star import star_map
from astrbot.core.star.star_handler import star_handlers_registry


TARGET_HANDLERS = {'view_feed', 'comment_feed', 'like_feed'}


class SpaceTargetCommand(CommandFilter):
    """Keep compact target commands in the native permission/filter pipeline."""
    def __init__(self, original):
        self.__dict__.update(original.__dict__)

    def filter(self, event, cfg):
        if event.is_at_or_wake_command:
            text = event.get_message_str().strip()
            for command in self.get_complete_command_names():
                if text.startswith(command + '@'):
                    event.message_str = command + ' ' + text[len(command):]
                    break
        return super().filter(event, cfg)


async def valid_space_target(event):
    """A typed nickname must never silently select the general timeline."""
    from astrbot.core.message.components import At
    text = event.get_message_str()
    if '@' not in text:
        return True
    if any(isinstance(part, At) and str(part.qq).isdigit()
           for part in event.get_messages()[1:]):
        return True
    # Match upstream get_ats exactly; it splits literal spaces, not arbitrary
    # whitespace. A different parser here could approve an ignored target.
    if any(arg.startswith('@') and arg[1:].isdigit() for arg in text.split(' ')):
        return True
    await event.send(event.plain_result(
        '未识别到目标 QQ号。请使用真正的群成员 @，或填写 @数字QQ号，例如：'
        '/看说说 @对方QQ号 1；确认后发送 /评说说 @对方QQ号 1。'
        '请将“对方QQ号”替换成数字，不能只输入 @昵称。'))
    event.stop_event()
    return False


class BoundAccount(HandlerFilter):
    def __init__(self, platform, account):
        self.platform, self.account = platform, str(account)

    def filter(self, event, cfg):
        return (event.get_platform_id() == self.platform
                and str(event.get_self_id()) == self.account)


class BoundAccounts(HandlerFilter):
    def __init__(self, accounts):
        self.accounts = accounts

    def filter(self, event, cfg):
        return self.accounts.get(event.get_platform_id()) == str(event.get_self_id())


class BoundClient:
    def __init__(self, context, platform, account):
        self.context, self.platform, self.account = context, platform, str(account)
        self.api = self

    async def _client(self):
        platform = self.context.get_platform_inst(self.platform)
        if platform is None:
            raise RuntimeError('QQ空间绑定的账号连接未就绪')
        client = platform.get_client()
        info = await client.get_login_info()
        if str(info.get('user_id')) != self.account:
            raise RuntimeError('QQ空间账号与安装绑定不一致，已拒绝操作')
        return client

    async def call_action(self, *args, **kwargs):
        if (args and args[0] == 'get_cookies') or kwargs.get('action') == 'get_cookies':
            kwargs.pop('action', None)
            return await self.get_cookies(**kwargs)
        return await (await self._client()).api.call_action(*args, **kwargs)

    async def get_cookies(self, **kwargs):
        payload = await (await self._client()).get_cookies(**kwargs)
        cookies = SimpleCookie(str(payload.get('cookies') or ''))
        uin = cookies.get('uin')
        if uin is None or uin.value.lstrip('oO0') != self.account.lstrip('0'):
            raise RuntimeError('QQ空间 Cookie 账号不匹配，已拒绝操作')
        return payload

    def __getattr__(self, name):
        async def call(*args, **kwargs):
            return await getattr(await self._client(), name)(*args, **kwargs)
        return call


def protect_session(instance, client):
    """Cached cookies must not bypass transport identity checks after a switch."""
    instance.cfg.client = client
    if getattr(instance.session, '_atri_bound', False):
        return
    original = instance.session.get_ctx

    async def get_ctx():
        await client._client()
        ctx = await original()
        if str(ctx.uin) != client.account:
            await instance.session.invalidate()
            raise RuntimeError('QQ空间缓存账号不匹配，已拒绝操作')
        return ctx
    instance.session.get_ctx = get_ctx
    instance.session._atri_bound = True


def route_handler(owner, name):
    # Preserve async-generator semantics: AstrBot distinguishes these from coroutines.
    method = getattr(type(owner.original), name)
    if inspect.isasyncgenfunction(method):
        @functools.wraps(method)
        async def generate(event, *args, **kwargs):
            target = owner.for_event(event)
            async for result in method(target, event, *args, **kwargs):
                yield result
        return generate

    @functools.wraps(method)
    async def call(event, *args, **kwargs):
        target = owner.for_event(event)
        if name in TARGET_HANDLERS and not await valid_space_target(event):
            return
        return await method(target, event, *args, **kwargs)
    return call


class QzoneBinding(Star):
    def __init__(self, context, config):
        super().__init__(context)
        self.context = context
        self.platform = config['platform_id']
        self.account = str(config['account'])
        self.accounts = {self.platform: self.account}
        for item in config.get('accounts', []):
            platform, sep, account = item.partition('=')
            if not sep or platform not in {'atri-plugin-dsh', 'atri-plugin-napcat'} or not account.isdigit():
                raise ValueError('Invalid QQ Space account binding')
            if platform in self.accounts and self.accounts[platform] != account:
                raise ValueError('Conflicting QQ Space account binding')
            self.accounts[platform] = account
        if not self.account.isdigit() or len(set(self.accounts.values())) != len(self.accounts):
            raise ValueError('QQ Space needs explicit distinct numeric accounts')
        active = config.get('active_platforms', [])
        if active:
            if not isinstance(active, list) or not set(active).issubset(self.accounts):
                raise ValueError('Invalid active QQ Space platforms')
            self.accounts = {key: value for key, value in self.accounts.items() if key in active}
        self.instances = {}
        self.original = None
        self.rule = BoundAccounts(self.accounts)
        self._bind_lock = asyncio.Lock()
        self._settings_lock = asyncio.Lock()
        self.config = config
        self.autonomy = {}
        self._autonomy_task = None

    def for_event(self, event):
        platform = event.get_platform_id()
        if self.accounts.get(platform) != str(event.get_self_id()):
            raise RuntimeError('QQ空间事件账号未绑定')
        return self.instances[platform]

    async def _clone(self, original, platform, account):
        from astrbot.core.config.astrbot_config import AstrBotConfig
        clone = copy.copy(original)
        defaults = copy.deepcopy(dict(original.cfg.raw_data()))
        defaults['manage_group'] = ''
        defaults['trigger'].update(publish_cron='', comment_cron='', read_prob=0,
                                   like_when_comment=False)
        config_path = original.cfg._data.config_path
        from pathlib import Path
        path = Path(config_path).with_name('atri_qzone_' + platform + '_config.json')
        config = AstrBotConfig(str(path), default_config=defaults)
        clone.cfg = type(original.cfg)(config, self.context)
        clone.cfg.data_dir = original.cfg.data_dir / 'accounts' / (platform + '-' + account)
        clone.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        clone.cfg.temp_dir = clone.cfg.data_dir / 'temp'
        clone.cfg.temp_dir.mkdir(exist_ok=True)
        clone.cfg.db_path = clone.cfg.data_dir / original.cfg.db_path.name
        clone.session = type(original.session)(clone.cfg)
        clone.qzone = type(original.qzone)(clone.session, clone.cfg)
        clone.db = type(original.db)(clone.cfg)
        clone.llm = type(original.llm)(clone.cfg)
        clone.sender = type(original.sender)(clone.cfg)
        clone.service = type(original.service)(clone.qzone, clone.session, clone.db, clone.llm)
        clone.campus_wall = type(original.campus_wall)(clone.cfg, clone.service, clone.db, clone.sender)
        clone.auto_comment = clone.auto_publish = None
        clone._page_post_refs = {}
        protect_session(clone, BoundClient(self.context, platform, account))
        try:
            await clone.initialize()
        except BaseException:
            await clone.terminate()
            raise
        return clone

    def _register_pages(self, metadata):
        # Dashboard defaults to the first active binding. API callers select an explicit
        # account per request; no mutable global "current account" across browser tabs.
        for route, handler, methods, desc in list(self.context.registered_web_apis):
            if not route.startswith('/astrbot_plugin_qzone/page/'):
                continue
            name = getattr(handler, '_atri_page_name', handler.__name__)
            async def dispatch(_name=name):
                try:
                    from astrbot.api.web import request
                    params = request.query
                except ImportError:
                    from quart import request
                    params = request.args
                selected = params.get('account') or request.headers.get('X-ATRI-Qzone-Account') or next(iter(self.instances))
                aliases = {'napcat': 'atri-plugin-napcat', 'dsh': 'atri-plugin-dsh'}
                target = self.instances.get(aliases.get(selected, selected))
                if target is None:
                    return await self.original._page_response({'ok': False, 'message': 'QQ空间账号未绑定'}, 400)
                return await getattr(target, _name)()
            dispatch._atri_page_name = name
            self.context.register_web_api(route, dispatch, methods, desc)

    @filter.on_astrbot_loaded()
    async def bind(self):
        async with self._bind_lock:
            await self._bind()

    async def _bind(self):
        for metadata in list(star_map.values()):
            if metadata.name != 'astrbot_plugin_qzone' or metadata.star_cls is None:
                continue
            original = metadata.star_cls
            if self.original is not original:
                await self._close_clones()
                self.original = original
                self.instances = {self.platform: original} if self.platform in self.accounts else {}
                protect_session(original, BoundClient(self.context, self.platform, self.account))
                if self.platform not in self.accounts:
                    # The original retains its storage identity, but cannot run
                    # legacy automatic tasks for an account removed from scope.
                    for name in ('auto_publish', 'auto_comment'):
                        task = getattr(original, name, None)
                        if task:
                            await task.terminate()
                            setattr(original, name, None)
                    original.cfg.trigger.read_prob = 0
                for platform, account in self.accounts.items():
                    if platform != self.platform:
                        self.instances[platform] = await self._clone(original, platform, account)
            for handler in star_handlers_registry:
                if handler.handler_module_path == metadata.module_path:
                    handler.event_filters[:] = [self.rule, *[
                        SpaceTargetCommand(rule) if handler.handler_name in TARGET_HANDLERS
                        and isinstance(rule, CommandFilter) else rule
                        for rule in handler.event_filters if not (
                            type(rule).__module__ == __name__
                            and type(rule).__name__ in ('BoundAccount', 'BoundAccounts'))]]
                    handler.handler = route_handler(self, handler.handler_name)
            for tool in self.context.get_llm_tool_manager().func_list:
                if getattr(tool, 'handler_module_path', None) == metadata.module_path:
                    method = getattr(tool.handler, '__name__', '')
                    if not method:
                        method = getattr(getattr(tool.handler, 'func', None), '__name__', '')
                    if method and hasattr(type(original), method):
                        tool.handler = route_handler(self, method)
            for handler in star_handlers_registry:
                if handler.handler_module_path == __name__ and handler.handler_name == 'autonomy_command':
                    handler.event_filters[:] = [self.rule, *[rule for rule in handler.event_filters
                        if not (type(rule).__module__ == __name__ and type(rule).__name__ == 'BoundAccounts')]]
            self._register_pages(metadata)
            if hasattr(self, '_start_autonomy'):
                await self._start_autonomy()
                self.context.register_web_api("/astrbot_plugin_qzone/autonomy", self.autonomy_page, ["GET", "POST"], "QQ空间自主互动设置与预演")
            from astrbot.api import logger
            logger.info(f'ATRI QQ Space binding ready: {len(self.instances)} isolated account(s)')

    async def _close_clones(self):
        task = getattr(self, '_autonomy_task', None)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self._autonomy_task = None
        self.autonomy = {}
        for instance in self.instances.values():
            if instance is not self.original:
                await instance.terminate()
        self.instances = {}

    async def terminate(self):
        await self._close_clones()

    def _autonomy_settings(self, platform):
        alias = 'dsh' if platform == 'atri-plugin-dsh' else 'napcat'
        return self.config.get('autonomy', {}).get(alias, {})

    async def _start_autonomy(self):
        from .autonomy import SpaceAutonomy, generate_with_persona
        for platform, instance in self.instances.items():
            if platform in self.autonomy:
                continue
            settings = lambda p=platform: self._autonomy_settings(p)
            async def generate(kind, prompt, instance=instance, settings=settings):
                return await generate_with_persona(instance, settings, kind, prompt)
            self.autonomy[platform] = SpaceAutonomy(instance, platform,
                self.accounts[platform], settings, generate)
        if self._autonomy_task is None or self._autonomy_task.done():
            self._autonomy_task = asyncio.create_task(self._autonomy_loop())

    @staticmethod
    def _legacy_active(instance):
        trigger = instance.cfg.trigger
        return bool(trigger.publish_cron or trigger.comment_cron or trigger.read_prob)

    async def _autonomy_loop(self):
        from astrbot.api import logger
        while True:
            for platform, runner in list(self.autonomy.items()):
                if not runner.settings().get('enabled'):
                    continue
                if self._legacy_active(runner.instance):
                    runner.last_error = '上游自动任务仍开启，暂停自主引擎以避免重复发送'
                    continue
                try:
                    await asyncio.wait_for(runner.tick(), timeout=90)
                except Exception as exc:
                    runner.last_error = type(exc).__name__
                    runner.next_check = max(runner.next_check, runner.clock() + 120)
                    logger.warning('QQ Space autonomy paused on %s (%s)', platform, type(exc).__name__)
            await asyncio.sleep(30)

    async def autonomy_page(self):
        from astrbot.api.web import request, json_response
        try:
            body = await request.json() if request.method == 'POST' else {}
            if not isinstance(body, dict):
                raise ValueError('请求必须为对象')
            alias = body.get('account') if request.method == 'POST' else request.query.get('account')
            if alias is None and request.method == 'GET':
                alias = next(iter(self.autonomy)).removeprefix('atri-plugin-')
            if alias not in ('dsh', 'napcat'):
                raise ValueError('请选择 DSH 或 NapCat 账号')
            platform = 'atri-plugin-' + alias
            runner = self.autonomy.get(platform)
            if runner is None:
                raise ValueError('该账号的空间引擎未就绪')
            if request.method == 'POST':
                action = body.get('action')
                if action == 'preview':
                    results = await asyncio.wait_for(runner.tick(preview=True), timeout=60)
                    return json_response({'ok': True, 'data': {'text': results[0]['text'] if results else '这次选择不发。'}})
                if action != 'save':
                    raise ValueError('未知操作')
                from .page_settings import validate_settings
                settings = validate_settings(body.get('settings'))
                async with self._settings_lock:
                    if settings['enabled'] and self._legacy_active(runner.instance):
                        raise ValueError('请先在QQ空间原配置关闭旧自动发布、自动评论和随机阅读，再开启自主互动')
                    if settings['enabled'] and not (settings['persona_id'] or settings['persona_prompt']):
                        raise ValueError('请先填写人格ID或空间人格文本')
                    previous = copy.deepcopy(self.config.get('autonomy', {}))
                    was_enabled = bool(runner.settings().get('enabled'))
                    self.config.setdefault('autonomy', {})[alias] = settings
                    try:
                        self.config.save_config()
                    except Exception:
                        self.config['autonomy'] = previous
                        raise
                    if settings['enabled'] and not was_enabled:
                        runner.started = runner.clock()
                        runner.journal.set('started', runner.started)
                        runner.next_check = 0
            from .page_settings import defaults
            settings = {**defaults(), **runner.settings()}
            return json_response({'ok': True, 'data': {
                'settings': {key: settings[key] for key in defaults()},
                'account': alias,
                'accounts': [key.removeprefix('atri-plugin-') for key in self.autonomy],
                'legacy_active': self._legacy_active(runner.instance),
                'last_error': runner.last_error or '',
            }})
        except ValueError as exc:
            return json_response({'ok': False, 'message': str(exc)}, status_code=400)
        except Exception:
            # Provider exceptions may include URLs or credentials; never echo them.
            return json_response({'ok': False, 'message': '操作失败，请检查人格、模型配置及宿主日志'}, status_code=400)

    @filter.command('空间自主')
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def autonomy_command(self, event, action: str = '状态'):
        platform = event.get_platform_id()
        if self.accounts.get(platform) != str(event.get_self_id()):
            return
        runner = self.autonomy.get(platform)
        if runner is None:
            yield event.plain_result('空间自主引擎尚未就绪，请查看绑定插件状态。')
            return
        if action in ('开启', '关闭'):
            if action == '开启' and self._legacy_active(runner.instance):
                yield event.plain_result('请先在QQ空间配置关闭旧自动发布、自动评论及随机阅读，避免两套任务重复发送。')
                return
            if action == '开启' and not (runner.settings().get('persona_id') or runner.settings().get('persona_prompt')):
                yield event.plain_result('请先在QQ空间页面的自主互动中设置当前账号的空间人格。')
                return
            alias = 'dsh' if platform == 'atri-plugin-dsh' else 'napcat'
            settings = self.config.setdefault('autonomy', {}).setdefault(alias, {})
            settings['enabled'] = action == '开启'
            self.config.save_config()
            if action == '开启':
                runner.started = runner.clock()
                runner.journal.set('started', runner.started)
                runner.next_check = 0
            yield event.plain_result('空间自主互动已' + action + '，仅作用于当前QQ账号。')
        elif action == '预演':
            try:
                results = await asyncio.wait_for(runner.tick(preview=True), timeout=60)
                text = results[0]['text'] if results else '这次选择不发。'
                yield event.plain_result('【仅预演，未发表】\n' + text)
            except Exception as exc:
                yield event.plain_result('预演失败：' + type(exc).__name__ + '。请检查人格及模型配置。')
        else:
            settings = runner.settings()
            yield event.plain_result(
                f"空间自主：{'开启' if settings.get('enabled') else '关闭'}\n"
                f"自主发表：{bool(settings.get('publish'))}；评论/@回复：{bool(settings.get('reply_mentions'))}；"
                f"好友评论：{bool(settings.get('comment_friends'))}\n"
                f"最近错误：{runner.last_error or '无'}\n"
                '可用：/空间自主 预演|开启|关闭|状态。轮询仅覆盖可见的最近动态和评论。')

    @filter.on_plugin_loaded()
    async def rebind(self, metadata):
        if metadata.name in ('astrbot_plugin_qzone', 'atri_qzone_binding'):
            await self.bind()
