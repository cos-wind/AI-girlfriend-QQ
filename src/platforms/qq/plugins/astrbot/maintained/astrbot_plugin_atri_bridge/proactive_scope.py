"""Populate upstream native sessions from the bound QQ account's contacts."""
import asyncio


class ProactiveScope:
    def __init__(self, context, config):
        self.context, self.config = context, config
        self._plugin = None
        self._registered = set()

    def _retire(self, plugin, current):
        # Upstream cancels by target alone; cancel exact UMO keys here so a
        # retired account cannot keep a timer or block a new account's task.
        for attr in ('auto_trigger_timers', 'group_timers'):
            timers = getattr(plugin, attr, {})
            for session in set(timers) - current:
                timers.pop(session).cancel()
        jobs = plugin.scheduler.get_jobs() if hasattr(plugin.scheduler, 'get_jobs') else []
        for job in jobs:
            if str(job.id) not in current:
                plugin.scheduler.remove_job(job.id)
        for session, data in plugin.session_data.items():
            if session not in current:
                for key in tuple(data):
                    if key == 'next_trigger_time' or key.startswith('last_schedul'):
                        data.pop(key, None)

    async def sync(self):
        if not self.config.get('proactive_all_contacts', False):
            return False
        account = str(self.config.get('proactive_history_account', ''))
        platforms = self.config.get('platform_ids', [])
        if not account or len(platforms) != 1:
            return False
        bindings = dict(item.split('=', 1) for item in self.config.get('ingress_accounts', []) if '=' in item)
        if bindings and bindings.get(platforms[0]) != account:
            return False
        enabled = self.context.get_config().get('plugin_set', ['*'])
        plugin = next((s.star_cls for s in self.context.get_all_stars()
                       if s.name == 'astrbot_plugin_proactive_chat' and s.activated
                       and str(s.version).lstrip('v') == '1.2.6'
                       and (enabled == ['*'] or s.name in enabled)), None)
        if (plugin is None or not plugin.scheduler or not plugin.scheduler.running
                or plugin._terminating):
            return False
        platform = self.context.get_platform_inst(platforms[0])
        if platform is None:
            return False
        client = platform.get_client()
        identity = await asyncio.wait_for(client.get_login_info(), 5)
        if str(identity.get('user_id', '')) != account:
            # No old target may remain eligible on a different QQ account.
            for key in ('friend_settings', 'group_settings'):
                plugin.config[key]['session_list'] = []
            self._retire(plugin, set())
            self._registered.clear()
            return False
        friends, groups = await asyncio.gather(
            asyncio.wait_for(client.get_friend_list(), 5),
            asyncio.wait_for(client.get_group_list(), 5))
        # Do not replace a valid snapshot with an unsupported API response.
        if not isinstance(friends, list) or not isinstance(groups, list):
            raise ValueError('QQ contact lists unavailable')
        if plugin is not self._plugin:
            self._registered.clear()
            self._plugin = plugin
        current = set()
        changed = False
        selections = []
        for key, kind, rows, field in (
                ('friend_settings', 'FriendMessage', friends, 'user_id'),
                ('group_settings', 'GroupMessage', groups, 'group_id')):
            settings = plugin.config[key]
            sessions = sorted({f'{platforms[0]}:{kind}:{row[field]}' for row in rows
                               if row.get(field) and str(row[field]) != account})
            changed = changed or settings.get('session_list') != sessions
            settings['session_list'] = sessions
            current.update(sessions)
            selections.append((settings, sessions))
        self._retire(plugin, current)
        for settings, sessions in selections:
            for session in sessions:
                if session not in self._registered:
                    plugin.session_data.setdefault(session, {})['self_id'] = account
                    await plugin._setup_auto_trigger_for_session_config(settings, session)
                    self._registered.add(session)
        self._registered.intersection_update(current)
        if changed:
            # Private local snapshot lets upstream restore persisted schedules on restart.
            plugin.config.save_config()
            from astrbot.api import logger
            logger.info('ATRI proactive scope synced: %d friends, %d groups',
                        len(plugin.config['friend_settings']['session_list']),
                        len(plugin.config['group_settings']['session_list']))
        return True

    async def run(self):
        from astrbot.api import logger
        while True:
            ready = False
            try:
                ready = await self.sync()
            except Exception:
                logger.warning('ATRI proactive contact sync unavailable; will retry')
            await asyncio.sleep(300 if ready else 5)
