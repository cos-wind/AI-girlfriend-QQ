"""固定点歌：说出歌单里的具体歌名就直接发整首，认不出来时列歌单再确认。

``/播放 <歌名>`` 额外进入播放模式：先发整首，再按本地 LRC 逐句推送歌词。
"""

from atri_bot.music.library import Song, prepare_qq_voice, save_song, song_catalog
from atri_bot.music.lyrics import LyricLine, load_lyrics, lyrics_path, parse_lrc
from atri_bot.music.playback import PlaybackController
from atri_bot.music.session import SingingConversationController, SingingDecision
from atri_bot.music.stage import StageCue, pick_sticker, stage_cues

__all__ = [
    "Song",
    "LyricLine",
    "PlaybackController",
    "StageCue",
    "prepare_qq_voice",
    "pick_sticker",
    "save_song",
    "song_catalog",
    "stage_cues",
    "load_lyrics",
    "lyrics_path",
    "parse_lrc",
    "SingingConversationController",
    "SingingDecision",
]
