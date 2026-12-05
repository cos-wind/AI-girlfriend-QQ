"""本地 LRC 歌词：播放模式按时间戳逐句推送。

歌词与音频分开存放：``data/music/lyrics/<歌名>.lrc``。歌单只认直属音频文件，
新增 ``lyrics`` 子目录不会改变 :func:`song_catalog` 的结果，也不影响点歌发送。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from atri_shared.runtime.paths import MUSIC_ROOT


LYRICS_DIRNAME = "lyrics"
_TIMESTAMP = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
# 歌词尾部常带制作人员名单，和正文混在同一个时间轴里，按字段名过滤。
_CREDIT = re.compile(
    r"^(?:作词|作曲|编曲|制作人|制作助理|吉他|贝斯|鼓|键盘|弦乐|和声编写|和声|"
    r"录音工程师|录音工程室|混音工程师|混音工程室|混音|母带|监制|制作统筹|统筹|"
    r"企划|策划|设计|出品人|出品|发行|原唱|演唱|词|曲|OP|SP)\s*[:：]"
)


@dataclass(frozen=True)
class LyricLine:
    """一句歌词及其在音频中的起始秒数。"""

    at: float
    text: str


def lyrics_dir(root: Path = MUSIC_ROOT) -> Path:
    return Path(root) / LYRICS_DIRNAME


def lyrics_path(title: str, root: Path = MUSIC_ROOT) -> Path:
    return lyrics_dir(root) / f"{title}.lrc"


def parse_lrc(content: str) -> list[LyricLine]:
    """解析 LRC 文本；同一行带多个时间戳时展开成多条，空行与制作信息丢弃。"""

    lines: list[LyricLine] = []
    for raw in content.splitlines():
        stamps = list(_TIMESTAMP.finditer(raw))
        if not stamps:
            continue
        text = _TIMESTAMP.sub("", raw).strip()
        if not text or _CREDIT.match(text):
            continue
        for match in stamps:
            minute, second, frac = match.groups()
            at = int(minute) * 60 + int(second)
            if frac:
                at += int(frac) / (10 ** len(frac))
            lines.append(LyricLine(at, text))
    lines.sort(key=lambda item: item.at)
    return lines


def load_lyrics(title: str, root: Path = MUSIC_ROOT) -> list[LyricLine]:
    """读取本地歌词；没有对应文件或读失败时返回空列表，由调用方降级。"""

    path = lyrics_path(title, root)
    try:
        return parse_lrc(path.read_text(encoding="utf-8-sig"))
    except OSError:
        return []


# 收束型的句末标点在连唱里太硬，换成拖音；感叹/问号本身带情绪，原样保留。
_CUT_END = "，,、。.；;：:"
_KEEP_END = "！!？?~～…"

#: 推词样式预设，改这一行即可切换：
#: ``classic`` 4 句一轮两符号（最初版本）／``breath`` 8 句一轮含留白、长句拖两拍
#: ／``rain`` 雨夜主题符号轮换。
STYLE = "breath"

#: 按歌名指定专属样式，只在歌名完全命中时生效，其余走 ``STYLE``。
#: 司凤版是 RVC 鬼畜翻唱，正常抒情样式配不上它。
_TITLE_STYLES = {
    "雨爱 (司凤版)": "chaos",
}


def style_for(title: str) -> str:
    """这首歌该用哪套样式；没登记的歌沿用全局 ``STYLE``。"""

    return _TITLE_STYLES.get(title.strip(), STYLE)


#: 去掉空格后超过这个字数视为长句，句尾多拖一拍。
_TAIL_LONG = 12

# 8 句一轮并刻意留出空位：每句都挂 emoji 会像公告列表，留白才有呼吸感。
_POOL_BREATH = ("🎶 ", "♪ ", "", "♬ ", "", "♪ ", "🎵 ", "")
_POOL_RAIN = ("🌧 ", "💧 ", "☔ ", "🌂 ", "", "💧 ", "🌧 ", "")
_CLASSIC_CYCLE = {0: "🎶 ", 2: "♪ "}

# chaos（司凤版）：16 句一轮，emoji 更密更吵。空位只留两处，且刻意避开副歌起头
# （第 7 句「听雨的声音」）和两次「我相信我将会看到 彩虹的美丽」（第 16／20 句）。
_POOL_CHAOS = (
    "🤪 ", "🎤 ", "💀 ", "💥 ", "🐒 ", "📢 ", "🎶 ", "🥴 ",
    "", "🤡 ", "🎧 ", "😵 ", "", "🔊 ", "🤘 ", "🎉 ",
)
# 句尾拖音轮换，比统一的「~」更没正形。
_CHAOS_TAILS = ("~", "~~", "~！", "~~~", "~♪", "~~！")
# 每 8 句埋一次旁白，落在副歌起头附近，效果最像喊麦破音。
_CHAOS_ASIDES = ("", "", "（破音）", "", "", "（跑调）", "", "（超大声）")


def _decorate_chaos(body: str, index: int) -> str:
    """司凤版专属：密 emoji + 夸张拖音 + 偶发旁白。"""

    if body.endswith("~"):
        body = body[:-1] + _CHAOS_TAILS[index % len(_CHAOS_TAILS)]
    body += _CHAOS_ASIDES[index % len(_CHAOS_ASIDES)]
    return _POOL_CHAOS[index % len(_POOL_CHAOS)] + body


def decorate(text: str, index: int, style: str | None = None) -> str:
    """把一句歌词改成「唱出来」的样式：句首符号 + 句尾拖音 + 长句多拖一拍。

    纯展示层：只影响推出去的文本，不改 LRC 原文，也不影响时间轴。``style`` 不传
    时用全局 ``STYLE``，播放器则按歌名传 :func:`style_for` 的结果。
    """

    current = style or STYLE
    body = text.strip()
    if not body:
        return ""
    if body[-1] in _KEEP_END:
        pass
    elif body[-1] in _CUT_END:
        body = body[:-1].rstrip() + "~"
    else:
        body += "~"

    if current == "classic":
        return _CLASSIC_CYCLE.get(index % 4, "") + body
    if current == "rain":
        return _POOL_RAIN[index % len(_POOL_RAIN)] + body
    if current == "chaos":
        return _decorate_chaos(body, index)
    # breath：长句尾音更绵长
    if body.endswith("~") and len(re.sub(r"\s+", "", body)) > _TAIL_LONG:
        body += "~"
    return _POOL_BREATH[index % len(_POOL_BREATH)] + body
