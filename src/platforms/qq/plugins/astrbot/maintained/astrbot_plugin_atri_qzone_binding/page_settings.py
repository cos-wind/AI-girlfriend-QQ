"""Strict, credential-free dashboard configuration contract."""

def defaults():
    return dict(enabled=False, publish=True, reply_mentions=True, comment_friends=False,
                poll_seconds=180, publish_interval_minutes=360, interaction_minutes=10,
                provider_id='', persona_id='', persona_prompt='')


def validate_settings(value):
    if not isinstance(value, dict) or set(value) != set(defaults()):
        raise ValueError('设置字段不完整或包含未知字段')
    for key in ('enabled', 'publish', 'reply_mentions', 'comment_friends'):
        if type(value[key]) is not bool:
            raise ValueError('开关必须为布尔值')
    for key, low, high in (('poll_seconds', 60, 86400),
                           ('publish_interval_minutes', 30, 43200),
                           ('interaction_minutes', 10, 10080)):
        if type(value[key]) is not int or not low <= value[key] <= high:
            raise ValueError(f'{key} 应在 {low} 至 {high} 之间')
    for key in ('provider_id', 'persona_id', 'persona_prompt'):
        if not isinstance(value[key], str) or len(value[key]) > (12000 if key == 'persona_prompt' else 200):
            raise ValueError('人格或模型字段格式无效')
    return {key: item.strip() if isinstance(item, str) else item for key, item in value.items()}
