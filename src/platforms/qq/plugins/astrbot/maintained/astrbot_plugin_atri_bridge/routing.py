"""Command ownership after AstrBot's own filter and permission stage."""


def has_plugin_command(event):
    from astrbot.core.star.filter.command import CommandFilter
    for handler in event.get_extra('activated_handlers', []):
        if any(isinstance(item, CommandFilter) for item in handler.event_filters):
            return True
    return False
