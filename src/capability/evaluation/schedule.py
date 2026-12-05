from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta

# 没有周几/几号字段时的退化间隔。旧记录只有 HH:MM，只能按固定间隔顺延。
_FALLBACK_DAYS = {"daily": 1, "weekly": 7, "monthly": 30}


def parse_clock(text: str, default: time = time(0, 10)) -> time:
    """把 "HH:MM" 解析成 time；空值或坏值回落到 00:10。"""
    raw = str(text or "").strip()
    try:
        hour_text, minute_text = raw.split(":", 1)
        return time(int(hour_text), int(minute_text))
    except (ValueError, TypeError):
        return default


def clamp_to_month(year: int, month: int, day: int) -> date:
    """1 月 31 号在 2 月不存在时，取当月最后一天而不是抛错。"""
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(max(1, int(day)), last_day))


def next_occurrence(
    period_type: str,
    time_text: str,
    *,
    after: datetime,
    weekday: int = -1,
    day_of_month: int = 0,
) -> datetime:
    """按计划里保存的时刻推算下一次执行时间。

    `after` 是本地朴素时间（不带时区），返回值同样朴素。
    - `weekday`：0=周一 … 6=周日；旧记录没有该字段时为 -1。
    - `day_of_month`：1–31；0 表示未设置。

    两者未设置时退化成固定间隔顺延，保持旧库里的计划还能继续跑，
    但一旦用户在界面选了周几/几号，就严格按自然周、自然月推进。
    """
    period = str(period_type or "daily").strip().lower()
    clock = parse_clock(time_text)
    base = after.replace(second=0, microsecond=0)

    if period == "daily":
        candidate = datetime.combine(base.date(), clock)
        return candidate + timedelta(days=1) if candidate <= base else candidate

    if period == "weekly":
        if weekday is None or int(weekday) < 0:
            # 旧记录没有周几，只能按 7 天后顺延，但时刻仍要用计划里的 HH:MM。
            return datetime.combine(base.date() + timedelta(days=_FALLBACK_DAYS["weekly"]), clock)
        offset = (int(weekday) % 7 - base.weekday()) % 7
        candidate = datetime.combine(base.date() + timedelta(days=offset), clock)
        return candidate + timedelta(days=7) if candidate <= base else candidate

    if period == "monthly":
        if not day_of_month:
            return datetime.combine(base.date() + timedelta(days=_FALLBACK_DAYS["monthly"]), clock)
        day = int(day_of_month)
        candidate = datetime.combine(clamp_to_month(base.year, base.month, day), clock)
        if candidate > base:
            return candidate
        year, month = (base.year + 1, 1) if base.month == 12 else (base.year, base.month + 1)
        return datetime.combine(clamp_to_month(year, month, day), clock)

    return base + timedelta(days=_FALLBACK_DAYS.get(period, 1))


def next_occurrence_text(
    period_type: str,
    time_text: str,
    *,
    after: datetime,
    weekday: int = -1,
    day_of_month: int = 0,
) -> str:
    """同 `next_occurrence`，直接返回入库用的 `YYYY-MM-DDTHH:MM`。"""
    return next_occurrence(
        period_type, time_text, after=after, weekday=weekday, day_of_month=day_of_month
    ).isoformat(timespec="minutes")
