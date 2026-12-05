"""每个导入任务的逐步进度快照（桌面右侧进度卡读取）。

导入发生在后台线程，界面每 3 秒轮询附件状态。把进度写进知识库会与聊天写入
抢同一把 SQLite 写锁，因此进度单独落成小 JSON 文件，读写都只碰一个任务。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from atri_shared.runtime.paths import DATA_DIR


PROGRESS_DIR = DATA_DIR / "runtime" / "import-progress"
VIDEO_STEPS: tuple[tuple[str, int], ...] = (
    ("解析链接", 5),
    ("下载视频", 10),
    ("抽帧", 20),
    ("OCR", 20),
    ("视觉理解", 30),
    ("音轨转写", 15),
    ("归档", 5),
)
# 图片/文档不走视频链路，单独一套步骤，避免界面出现七行假等待。
IMAGE_STEPS: tuple[tuple[str, int], ...] = (
    ("读取图片", 90),
    ("归档", 10),
)
DOCUMENT_STEPS: tuple[tuple[str, int], ...] = (
    ("读取文件", 90),
    ("归档", 10),
)
STEP_SETS = {"video": VIDEO_STEPS, "image": IMAGE_STEPS, "document": DOCUMENT_STEPS}
STEPS = VIDEO_STEPS  # 兼容旧调用与契约测试（视频默认）


def steps_for(kind: str) -> tuple[tuple[str, int], ...]:
    return STEP_SETS.get(str(kind or "video"), VIDEO_STEPS)
_VALID_STATES = {"pending", "running", "done", "failed", "skipped"}


def _path(source_id: str) -> Path:
    safe = "".join(char for char in str(source_id) if char.isalnum() or char in "-_")
    return PROGRESS_DIR / f"{safe or 'unknown'}.json"


class ImportProgress:
    def __init__(self, source_id: str, started: float | None = None, kind: str = "video",
                 audio_transcribe: bool = False) -> None:
        self.source_id = str(source_id)
        self.kind = str(kind or "video")
        self.audio_transcribe = bool(audio_transcribe)
        self.started = time.monotonic() if started is None else float(started)
        # 前端用绝对开始时间算秒表，避免只按步骤更新时的 elapsed 跳回。
        self.started_at = time.time()
        self.steps: list[dict[str, Any]] = [
            {"name": name, "weight": weight, "status": "pending", "detail": "",
             "entered": None, "finished": None}
            for name, weight in steps_for(self.kind)
        ]
        PROGRESS_DIR.mkdir(parents=True, exist_ok=True)
        self._write()

    def update(self, name: str, status: str, detail: str = "") -> None:
        if status not in _VALID_STATES:
            return
        now = time.monotonic()
        for step in self.steps:
            if step["name"] != name:
                continue
            if status == "running" and step["entered"] is None:
                step["entered"] = now
            if status in {"done", "failed", "skipped"} and step["finished"] is None:
                step["finished"] = now
            step["status"] = status
            if detail:
                step["detail"] = str(detail)[:160]
            break
        self._write()

    def finish(self) -> None:
        for step in self.steps:
            if step["name"] == "归档":
                step["status"] = "done"
            elif step["status"] in {"pending", "running"}:
                step["status"] = "skipped"
        self._write()

    def fail(self, reason: str = "") -> None:
        for step in self.steps:
            if step["status"] == "running":
                step["status"] = "failed"
                if reason:
                    step["detail"] = str(reason)[:160]
            elif step["status"] == "pending":
                step["status"] = "skipped"
        self._write()

    def clear(self) -> None:
        _path(self.source_id).unlink(missing_ok=True)

    def _percent(self) -> int:
        if any(step["name"] == "归档" and step["status"] == "done" for step in self.steps):
            return 100
        total = sum(step["weight"] for step in self.steps) or 1
        done = sum(step["weight"] for step in self.steps if step["status"] == "done")
        running = sum(step["weight"] for step in self.steps if step["status"] == "running")
        return max(0, min(99, round((done + running * 0.5) * 100 / total)))

    def _step_payload(self, step: dict[str, Any]) -> dict[str, Any]:
        entered = step.get("entered")
        finished = step.get("finished")
        seconds = None
        if entered is not None:
            end = finished if finished is not None else time.monotonic()
            seconds = round(max(0.0, end - entered), 1)
        start_epoch = None
        end_epoch = None
        if entered is not None:
            # 绝对时间戳，供右侧把「发消息→解析→回复」串成一条时间线。
            start_epoch = self.started_at + (entered - self.started)
            end_epoch = self.started_at + (
                (finished if finished is not None else time.monotonic()) - self.started
            )
        return {"name": step["name"], "status": step["status"],
                "detail": step["detail"], "seconds": seconds,
                "start": start_epoch, "end": end_epoch}

    def _write(self) -> None:
        current = next(
            (step["name"] for step in self.steps if step["status"] == "running"), ""
        )
        payload = {
            "source_id": self.source_id,
            "started_at": self.started_at,
            "stage": current,
            "percent": self._percent(),
            "elapsed": round(time.monotonic() - self.started, 1),
            "audio_transcribe": self.audio_transcribe,
            "steps": [self._step_payload(step) for step in self.steps],
        }
        target = _path(self.source_id)
        temporary = target.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            temporary.replace(target)
        except OSError:
            # 进度只用于展示，绝不能因为它失败拖垮解析。
            pass


def read_progress(source_id: str) -> dict[str, Any] | None:
    path = _path(source_id)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def clear_progress(source_id: str) -> None:
    _path(source_id).unlink(missing_ok=True)


def prune_progress(max_age_seconds: float = 86_400) -> None:
    cutoff = time.time() - max_age_seconds
    try:
        for path in PROGRESS_DIR.glob("*.json"):
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
    except OSError:
        return
