"""播放模式：整首歌发出后，按 LRC 时间轴逐句推送歌词。

QQ 语音条由用户手动点开才播放，服务端拿不到播放事件，也查不到播放进度，
因此这里只能以「语音发送完成」为基准做本地定时，属于近似同步。为减少累积
漂移，调度用事件循环的单调时钟对齐绝对时间点，而不是逐句 ``sleep(差值)``。

同一会话只保留一个播放任务；新点歌会顶掉旧的，避免两首歌的歌词交错刷屏。
"""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, Sequence

from atri_bot.music.lyrics import LyricLine, decorate, style_for
from atri_bot.music.stage import StageCue


LyricSender = Callable[[str], Awaitable[None]]
CueSender = Callable[[StageCue], Awaitable[None]]


class PlaybackController:
    def __init__(self, *, max_consecutive_failures: int = 3) -> None:
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._titles: dict[str, str] = {}
        self._max_failures = max(1, int(max_consecutive_failures))

    def active(self, context_id: str) -> bool:
        return context_id in self._tasks

    def titles(self) -> dict[str, str]:
        return dict(self._titles)

    def start(
        self,
        context_id: str,
        title: str,
        lines: Sequence[LyricLine],
        send: LyricSender,
        *,
        start_delay: float = 0.0,
        cues: Sequence[StageCue] = (),
        send_cue: CueSender | None = None,
    ) -> bool:
        """启动时间轴；没有歌词或没有事件循环时返回 False。

        ``cues`` 是纯音乐段的插入点，和歌词共用同一条绝对时间轴；没有
        ``send_cue`` 时自动忽略，调用方不必为旧行为多做判断。
        """

        if not lines:
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        self.stop(context_id)
        task = loop.create_task(
            self._run(
                context_id,
                lines,
                send,
                max(0.0, float(start_delay)),
                tuple(cues) if send_cue is not None else (),
                send_cue,
                style_for(title),
            )
        )
        self._tasks[context_id] = task
        self._titles[context_id] = title
        return True

    def stop(self, context_id: str) -> bool:
        task = self._tasks.pop(context_id, None)
        self._titles.pop(context_id, None)
        if task is None:
            return False
        if not task.done():
            task.cancel()
        return True

    def stop_all(self) -> None:
        for task in list(self._tasks.values()):
            if not task.done():
                task.cancel()
        self._tasks.clear()
        self._titles.clear()

    async def _run(
        self,
        context_id: str,
        lines: Sequence[LyricLine],
        send: LyricSender,
        start_delay: float,
        cues: Sequence[StageCue],
        send_cue: CueSender | None,
        style: str,
    ) -> None:
        loop = asyncio.get_running_loop()
        origin = loop.time() + start_delay

        # 歌词和表情合成一条时间轴，同一秒内先出词再出图，避免图挡住刚发的句子。
        events: list[tuple[float, int, str, object]] = [
            (line.at, 0, "lyric", (index, line))
            for index, line in enumerate(lines)
        ]
        if send_cue is not None:
            events.extend((cue.at, 1, "cue", cue) for cue in cues)
        events.sort(key=lambda item: (item[0], item[1]))

        failures = 0
        try:
            for at, _order, kind, payload in events:
                wait = at - (loop.time() - origin)
                if wait > 0:
                    await asyncio.sleep(wait)
                if kind == "cue":
                    assert send_cue is not None
                    try:
                        await send_cue(payload)  # type: ignore[arg-type]
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        # 表情只是点缀，发失败不能中断整首歌的推词。
                        continue
                    continue
                index, line = payload  # type: ignore[misc]
                try:
                    await send(decorate(line.text, index, style))
                except asyncio.CancelledError:
                    raise
                except Exception:
                    failures += 1
                    if failures >= self._max_failures:
                        break
                else:
                    failures = 0
        except asyncio.CancelledError:
            raise
        finally:
            current = self._tasks.get(context_id)
            if current is asyncio.current_task():
                self._tasks.pop(context_id, None)
                self._titles.pop(context_id, None)
