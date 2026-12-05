"""固定点歌：说出歌单里的具体歌名就直接发整首，认不出来时列歌单再确认。"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from atri_shared.runtime.paths import MUSIC_ROOT
from atri_bot.music.library import Song, song_catalog


SINGING_SESSION_TTL_SECONDS = 300
_CATALOG = re.compile(
    r"(?:请|给我|为我|帮我|你|能不能|可以|能|随便|想听你|我想听你)*"
    r"(?:唱(?:歌|首歌|一首歌|两句)|来一首歌|点歌|歌单|歌曲列表|都会唱什么歌|会唱什么歌)"
    r"(?:吧|呀|吗|嘛|给我听)*"
)
_NAMED = re.compile(
    r"(?P<prefix>请|给我|为我|帮我|你能不能|你可以|能不能|可以)?"
    r"唱(?P<title>[^，。！？!?\n]{1,100}?)(?:给我听|吧|呀|吗)*"
)
_CONFIRM = {"确认", "确定", "是", "是的", "对", "就这首", "是的就这首"}
_CANCEL = {"取消", "算了", "不唱了", "别唱了", "不要唱了"}
# @ 在纯文本里被还原成「@群友 / @全体成员 / @<QQ号>」，手打时也可能是机器人名。
_MENTION = re.compile(r"[@＠](?:群友|全体成员|\d{5,12}|亚托莉|atri|萝卜子)\s*", re.IGNORECASE)
# 显式指令：前缀「/」与「@」等价，剥掉前缀后统一识别。
_PLAY = re.compile(r"播放\s*(?P<title>.*)")
_STOP = re.compile(r"(?:停止播放|停止推词|停止|stop)\s*", re.IGNORECASE)
_ORDINAL = re.compile(r"第?([0-9０-９一二三四五六七八九十]+)(?:首)?")
#: 裸的「停止」在闲聊里太常见，没带 @ 也没 / 时不当作指令。
_BARE_STOP = {"停止", "stop"}
_LEADING_SLASH = "/／"

#: 手机输入法默认吐全角括号和全角数字，跟文件名里的半角不是同一个字符。
_FULLWIDTH = str.maketrans("（）　０１２３４５６７８９", "() 0123456789")
_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _ordinal_value(digits: str) -> int:
    """把「14」「１４」「十四」「二十一」都折成整数；认不出的返回 0。"""

    digits = digits.translate(_FULLWIDTH)
    if digits.isdigit():
        return int(digits)
    if "十" in digits:
        head, _, tail = digits.partition("十")
        tens = _CN_DIGITS.get(head, 1) if head else 1
        ones = _CN_DIGITS.get(tail, 0) if tail else 0
        return tens * 10 + ones
    return _CN_DIGITS.get(digits, 0)
#: 书名号、引号是「强调」而不是歌名本身，比较时一律抹掉。
_TITLE_NOISE = re.compile(r"[《》“”\"'‘’]")
#: 歌名里括号内的部分既是别名，也是「连写说法」的拼接段。
_ALIAS = re.compile(r"[（(]([^）)]+)[）)]")


def _fold(text: str) -> str:
    """把歌名折成可比较的形态：全角转半角、去书名号引号、抹掉所有空白。

    只做 ``casefold`` 不够：用户手打「雨爱（司凤版）」「雨爱(司凤版)」
    「雨爱 司凤版」都该等价于文件名里的「雨爱 (司凤版)」，否则指令会静默
    退化成「列歌单」，用户只能看到一堆歌名却不知道为什么没播。
    """

    text = (text or "").translate(_FULLWIDTH)
    text = _TITLE_NOISE.sub("", text)
    return re.sub(r"\s+", "", text).casefold()


@dataclass
class SingingSession:
    updated_at: float
    songs: list[Song]
    candidate: Song | None = None


@dataclass(frozen=True)
class SingingDecision:
    handled: bool
    reason: str = "not_singing"
    song: Song | None = None
    reply_text: str = ""


class SingingConversationController:
    def __init__(
        self,
        *,
        root: Path = MUSIC_ROOT,
        ttl_seconds: float = SINGING_SESSION_TTL_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.root = root
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self._sessions: dict[str, SingingSession] = {}

    def has_session(self, context_id: str) -> bool:
        """是否还在点歌流程里：群里据此放行不带 @ 的后续回复。"""

        session = self._sessions.get(context_id)
        if session is None:
            return False
        if self.clock() - session.updated_at > self.ttl_seconds:
            self._sessions.pop(context_id, None)
            return False
        return True

    def resolve(self, context_id: str, user_text: str) -> SingingDecision:
        raw = (user_text or "").strip()
        # 「@」在纯文本里是「@群友」，手打时是机器人名；「/」是命令前缀。
        # 两者等价，都算显式指令，剥掉后统一按同一套规则识别。
        mentioned = bool(_MENTION.match(raw))
        text = _MENTION.sub(" ", raw).strip()
        slash = bool(text) and text[0] in _LEADING_SLASH
        if slash:
            text = text[1:].lstrip()
        explicit = mentioned or slash
        text = re.sub(r"^(?:亚托莉|ATRI)[，,\s]*", "", text, flags=re.IGNORECASE).strip()
        text = text.strip(" ，,。！？!?~～、；;：:")
        # 会话是「一次性」的：这条消息用掉就没了，只有真正推进了点歌流程
        # （发出歌曲）才会由 _remember 把歌单续期，供下一句继续免前缀。
        session = self._sessions.pop(context_id, None)
        if session and self.clock() - session.updated_at > self.ttl_seconds:
            session = None
        # 显式指令先于自然语言判断，避免「/播放」被当成歌名的一部分。
        play = _PLAY.fullmatch(text)
        if play is not None:
            return self._play(
                context_id,
                play.group("title"),
                explicit=explicit,
                session=session,
            )
        if _STOP.fullmatch(text) is not None and (
            explicit or session is not None or text.strip().casefold() not in _BARE_STOP
        ):
            return SingingDecision(True, "stop_playback", reply_text="好，不推词了。")
        if session and text in _CANCEL:
            self._sessions.pop(context_id, None)
            return SingingDecision(True, "stopped", reply_text="好，不唱了。")
        if _CATALOG.fullmatch(text):
            return self._catalog(context_id)

        named = _NAMED.fullmatch(text)
        title = named.group("title") if named else text
        title = re.sub(r"^(?:就|我选|选)", "", title).removesuffix("吧")
        number = _ORDINAL.fullmatch(title)
        if session:
            song = _find_song(title, session.songs)
            if number:
                index = _ordinal_value(number.group(1))
                song = session.songs[index - 1] if 1 <= index <= len(session.songs) else None
            if text.replace("，", "") in _CONFIRM:
                if session.candidate is None:
                    # 刚发过整首（或压根没有候选）时，「确认」没有对象可选。
                    return SingingDecision(False)
                song = session.candidate
            if song:
                if song.path.is_file():
                    self._remember(context_id, session.songs)
                    return SingingDecision(True, "play", song)
                return self._catalog(context_id)
            if number or text in _CONFIRM:
                return self._catalog(context_id)

        if named:
            songs = song_catalog(self.root)
            candidate = _find_song(title, songs)
            # 歌单里能对上唯一一首就直接发整首：用户说的是具体歌名，不该再问一遍。
            if candidate is not None and candidate.path.is_file():
                self._remember(context_id, songs)
                return SingingDecision(True, "play", candidate)
            if candidate or named.group("prefix") or title.startswith("《"):
                return self._catalog(context_id, songs=songs, candidate=candidate)
        # 显式点了序号但还没要过歌单：先把歌单给出来，别让指令落空。
        # 裸说的「第二首」不在此列——那多半是在聊别的，不能凭空抢答。
        if explicit and session is None and number:
            return self._catalog(context_id)
        return SingingDecision(False)

    def _play(
        self,
        context_id: str,
        raw_title: str,
        *,
        explicit: bool,
        session: SingingSession | None,
    ) -> SingingDecision:
        """解析「播放 <歌名>」：命中成品就进入播放模式，否则回到歌单。"""

        title = (raw_title or "").strip().strip("《》“”\"'").strip()
        songs = session.songs if session is not None else song_catalog(self.root)
        if not title:
            return self._catalog(context_id, songs=songs)
        song = _find_song(title, songs)
        if song is not None and song.path.is_file():
            self._remember(context_id, songs)
            return SingingDecision(True, "lyrics", song)
        # 免前缀的「播放<歌名>」必须精确命中歌单，否则放给聊天模型。
        if not explicit:
            return SingingDecision(False)
        return self._catalog(context_id, songs=songs, candidate=song)

    def _remember(self, context_id: str, songs: list[Song]) -> None:
        """记住这次用到的歌单：同一流程里的下一句不必再加 @ 或 /。"""

        self._sessions[context_id] = SingingSession(self.clock(), songs)

    def _catalog(
        self,
        context_id: str,
        *,
        songs: list[Song] | None = None,
        candidate: Song | None = None,
    ) -> SingingDecision:
        songs = song_catalog(self.root) if songs is None else songs
        if not songs:
            return SingingDecision(True, "empty", reply_text="歌单暂时是空的，还没有可以发送的成品歌曲。")
        self._sessions[context_id] = SingingSession(self.clock(), songs, candidate)
        lines = ["我现在的歌单：", *(f"{i}. 《{song.title}》" for i, song in enumerate(songs, 1))]
        lines.append(
            f"你点的是《{candidate.title}》，回复“确认”发送。"
            if candidate
            else "回复歌名或序号，我会用语音消息发送整首歌；说「播放〈歌名〉」可以边发边推歌词。"
        )
        return SingingDecision(True, "catalog", reply_text="\n".join(lines))


def _find_song(text: str, songs: list[Song]) -> Song | None:
    title = _fold(text)
    if not title:
        return None
    matches = [
        song
        for song in songs
        if title in (
            _fold(song.title),
            *(_fold(alias) for alias in _ALIAS.findall(song.title)),
        )
    ]
    if len(matches) == 1:
        return matches[0]
    if matches:
        return None
    # 精确没命中时，接受「主名+括号别名」的连写说法：唱雨爱司凤版 → 《雨爱 (司凤版)》。
    composed = []
    for song in songs:
        base = _fold(_ALIAS.sub("", song.title))
        for alias in _ALIAS.findall(song.title):
            alias = _fold(alias)
            if base and title in (base + alias, alias + base):
                composed.append(song)
                break
    return composed[0] if len(composed) == 1 else None
