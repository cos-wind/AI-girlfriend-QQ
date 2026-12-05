"""纯音乐段的表情插点。

QQ 语音条只会被用户点开播放，服务端拿不到播放进度，所以这里同样只按 LRC
时间轴推算：前奏、句间长空档（间奏）、尾奏都是「她在唱但没词」的位置，用一张
表情补上。好处有两个：歌词节奏不受影响，前奏那十几秒的空白也顺带填掉了。

只产出「第几秒、什么角色」，具体挑哪张图由 :func:`pick_sticker` 按确定性哈希
决定，发送层再负责路径与上传。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from atri_bot.music.lyrics import LyricLine

#: 语音发出后多久抛前奏表情；要早于第一句，但不能抢在语音条出现之前。
INTRO_AT = 1.2
#: 估算演唱速度：慢歌每字约 0.7 秒。LRC 只在句首打点，句间间隔里混着「这句
#: 唱了多久」和「中间空了多久」，必须先扣掉前者的估算值，否则一句长词（原版拆
#: 两句、翻唱合成一句时能到 10 秒）会被误判成间奏，图就插在人家正唱的时候。
SING_SECONDS_PER_CHAR = 0.7
#: 扣掉演唱时长后，净空档还得剩这么多秒才算真的没人声。
INTERLUDE_SILENCE = 6.0
#: 唱完之后延迟多久开口，留出尾音消散的时间。
INTERLUDE_LEAD = 2.5
#: 长间奏每隔这么久补一张，避免二十几秒的间奏只有一张图。
INTERLUDE_EVERY = 12.0
#: 最后一句之后再晚一点才收尾，别抢在拖音上。
OUTRO_LEAD = 4.0

#: 只发动画表情。QQ 的 ``sub_type=1`` 是自定义表情，静图在群里只会显示成普通
#: 图片，镜头感差一截；:func:`pick_sticker` 会跳过非此后缀的文件。
STICKER_SUFFIX = ".gif"

#: 前奏是「准备开唱」的固定信号，不该每首歌换一张，所以这几个角色永远取池首。
PINNED_ROLES = frozenset({"intro"})

#: 按角色分池。只写文件名，目录取配置里的 ``STICKER_DIR``。
#: 全部用 gif 动图；前奏固定第一张，后面几张只是缺图时的兜底。
STAGE_STICKERS: dict[str, tuple[str, ...]] = {
    "intro": ("音乐应援.gif", "铃铛.gif", "花.gif"),
    # 间奏十几到二十几秒，听歌时吃吃喝喝最自然，别放正负情绪。
    "interlude": (
        "爆米花.gif",
        "可乐.gif",
        "吃.gif",
        "吃西瓜.gif",
        "嘴馋.gif",
        "喝.gif",
        "思考中....gif",
        "聊天.gif",
    ),
    # 尾奏是唱完之后求夸奖／害羞，一律正面情绪。
    "outro": (
        "比心.gif",
        "可爱.gif",
        "喜欢.gif",
        "害羞.gif",
        "爱.gif",
        "高性能.gif",
        "撒娇.gif",
        "笑.gif",
    ),
}


@dataclass(frozen=True)
class StageCue:
    """一次表情插入：相对整首歌起点的秒数与角色。"""

    at: float
    role: str
    #: 同一角色在本首歌里的第几次，用来错开取图，避免两次间奏插同一张。
    slot: int = 0


def _estimate_sing_seconds(text: str) -> float:
    """粗略估算一句唱多久：按去掉空格后的字数折算。"""

    return len(re.sub(r"\s+", "", text)) * SING_SECONDS_PER_CHAR


def stage_cues(lines: Sequence[LyricLine]) -> list[StageCue]:
    """按歌词时间轴推算表情插入点；没有歌词时返回空列表。"""

    if not lines:
        return []
    slots: dict[str, int] = {}

    def take(role: str) -> int:
        index = slots.get(role, 0)
        slots[role] = index + 1
        return index

    # 前奏表情要让过语音条本身，第一句来得特别早时也不能压到它前面。
    first = lines[0].at
    cues = [
        StageCue(round(min(INTRO_AT, max(0.3, first - 0.5)), 2), "intro", take("intro"))
    ]

    for prev, nxt in zip(lines, lines[1:]):
        sung = _estimate_sing_seconds(prev.text)
        rest = (nxt.at - prev.at) - sung
        if rest < INTERLUDE_SILENCE:
            continue
        start = prev.at + sung + INTERLUDE_LEAD
        available = rest - INTERLUDE_LEAD
        count = max(1, int(available / INTERLUDE_EVERY) + 1)
        for step in range(count):
            at = start + step * INTERLUDE_EVERY
            # 必须落在下一句起唱之前，否则会和歌词挤在一起。
            if at <= nxt.at - 1.0:
                cues.append(StageCue(round(at, 2), "interlude", take("interlude")))

    cues.append(
        StageCue(round(lines[-1].at + OUTRO_LEAD, 2), "outro", take("outro"))
    )
    return cues


def pick_sticker(
    role: str,
    key: str,
    sticker_dir: Path,
    slot: int = 0,
) -> Path | None:
    """在当前角色池里挑一张真实存在的动图；池子空了或目录不可用返回 None。

    ``key`` 做确定性哈希（同一首歌同一位置重播挑到同一张），``slot`` 再按同角色
    的序号偏移（同一首歌里的两次间奏不会撞到同一张）。``PINNED_ROLES`` 里的角色
    不走哈希，固定从池首往后找，保证前奏每首歌都是同一张招牌动图。
    """

    pool = STAGE_STICKERS.get(role, ())
    root = Path(sticker_dir)
    if not pool or not root.is_dir():
        return None
    if role in PINNED_ROLES:
        order = range(len(pool))
    else:
        digest = hashlib.sha1(f"{key}:{role}".encode("utf-8")).hexdigest()
        base = (int(digest[:8], 16) + max(0, int(slot))) % len(pool)
        order = [(base + step) % len(pool) for step in range(len(pool))]
    for index in order:
        name = pool[index]
        if not name.lower().endswith(STICKER_SUFFIX):
            continue
        candidate = root / name
        if candidate.is_file():
            return candidate
    return None
