"""Durable import jobs. Leases prevent duplicate workers from committing stale results."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

from atri_bot.knowledge.store import KnowledgeStore

LOG = logging.getLogger(__name__)
_workers: set[str] = set()
_rerun: set[str] = set()
# 同一数据库可能承载多个对话身份（桌面每个对话是独立用户）。导入线程仍按库
# 串行，避免并发解析争抢视觉/OCR 资源，但收尾时必须把每个出现过的身份都交给
# 提炼队列，否则新对话的资料永远等不到知识整理。
_scopes: dict[str, set[str]] = {}
_lock = threading.Lock()


def _video_evidence(materials: list[dict]) -> list[dict]:
    """Persist only structured sample/error evidence, never frame/original bytes."""
    return [{"sample_positions_seconds": m["sample_positions_seconds"],
             "issues": m.get("video_issues", [])}
            for m in materials if "sample_positions_seconds" in m]


def archive_analysis(store: KnowledgeStore, scope: str, result: Any, *, event_id: str = "",
                     occurred_at: float | None = None) -> list[str]:
    """Fresh tool results only. Summaries are labelled; they never pretend to be full text."""
    materials = getattr(result, "knowledge_materials", [])
    if not materials:
        materials = [{"title": "媒体分析记录", "locator": ", ".join(getattr(result, "sources", [])),
                      "text": "\n".join(getattr(result, "findings", [])),
                      "coverage": "analysis_summary:" + str(getattr(result, "read_level", "metadata_only")),
                      "raw": getattr(result, "visual_data", None),
                      "filename": "visual.bin"}]
    ids = []
    for i, material in enumerate(materials):
        item = store.create(scope, material.get("text", ""), title=material.get("title", "资料"), kind="material",
                            occurred_at=occurred_at, locator=material.get("locator", ""),
                            filename=material.get("filename", ""), raw=material.get("raw"),
                            blocks=material.get("blocks"), coverage=material.get("coverage", "partial_content"),
                            metadata={"limitations": list(getattr(result, "limitations", [])),
                                      "video_evidence": _video_evidence([material])},
                            external_id=f"material:{event_id}:{i}" if event_id else None)
        ids.append(item["id"])
    return ids


def _job_kind(job: dict) -> str:
    from pathlib import Path
    if job.get('metadata', {}).get('import_url'):
        return 'video'
    name = str(job.get('filename') or job.get('locator') or '')
    ext = Path(name).suffix.lower()
    if ext in {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'}:
        return 'image'
    if ext in {'.mp4', '.mov', '.mkv', '.webm', '.flv', '.avi', '.m4v'}:
        return 'video'
    return 'document'


def run_pending(store: KnowledgeStore, config: Any, *, max_jobs: int = 8, source_id: str = "") -> int:
    from atri_bot.toolbox import ToolAnalyzer
    from atri_bot.knowledge.progress import ImportProgress, prune_progress

    prune_progress()
    analyzer = ToolAnalyzer(config)
    # 导入预算按设置走：长视频可调到 1800 秒；QQ 交互仍用自身上限。
    analyzer.video_deadline_seconds = max(
        analyzer.video_deadline_seconds,
        float(getattr(config, "video_import_budget_seconds", 300) or 300),
    )
    count = 0
    from atri_bot import chat_activity
    for _ in range(max_jobs):
        # 回复正在等模型时先不领新导入：下一段 ASR/视觉会继续占推理锁，
        # 让用户可见的回复排在后面等 10 秒以上。等待有上限——让路信号要是
        # 因为异常路径没清干净，导入不能无限期停在这里。
        chat_activity.wait_idle(180.0)
        job = store.claim_job(source_id=source_id)
        if job is None:
            break
        started = time.monotonic()
        progress = ImportProgress(job['id'], started, kind=_job_kind(job),
                                  audio_transcribe=bool(getattr(config, 'video_audio_transcribe', False)))
        analyzer.import_progress = progress.update
        try:
            async def analyze():
                if job['metadata'].get('import_url'):
                    message_id = job['metadata'].get('message_source_id')
                    message = store.get(job['scope'], message_id) if message_id else None
                    operation = analyzer.analyze_url_material(job['locator'], message['text'] if message else '')
                else:
                    operation = analyzer._analyze_file_bytes(job['raw'] or b'', job['locator'], job['filename'])
                return await asyncio.wait_for(operation, timeout=analyzer.video_deadline_seconds + 30)
            result = asyncio.run(analyze())
            materials = getattr(result, 'knowledge_materials', [])
            if result.read_level == "metadata_only":
                # QQ can continue with share-title evidence when a remote page
                # is unavailable. Preserve that evidence with honest coverage;
                # a bare URL or a received-file notice still cannot succeed.
                materials = [m for m in materials if m.get('coverage') == 'user_share_metadata_only'
                             and m.get('text', '').strip()]
                if not materials:
                    raise ValueError("；".join(result.limitations) or "未提取到可检索正文，原件已保留")
            if materials:
                text = "\n\n".join(m.get("text", "") for m in materials)
                blocks = [b for m in materials for b in (m.get("blocks") or [{"anchor": "text", "text": m.get("text", "")}])]
                coverage = "; ".join(dict.fromkeys(m.get("coverage", "partial_content") for m in materials))
            else:
                text = "\n".join(result.findings)
                blocks = None
                coverage = "analysis_summary:" + result.read_level
            if not text.strip():
                raise ValueError("；".join(result.limitations) or "未提取到可检索正文，原件已保留")
            progress.update('归档', 'running')
            store.finish_job(job, text=text, blocks=blocks, coverage=coverage, analysis={
                "category": result.category,
                "style": result.style,
                "read_level": result.read_level,
                "visual_kind": getattr(result, "visual_kind", ""),
                "visual_status": getattr(result, "visual_status", ""),
                "visual_fallback_available": bool(getattr(result, "visual_fallback_available", False)),
                "limitations": list(result.limitations),
                "findings": list(result.findings),
                "elapsed_seconds": round(time.monotonic()-started, 1),
                "video_evidence": _video_evidence(materials),
            })
            progress.finish()
        except Exception as exc:
            progress.fail(str(exc))
            store.finish_job(job, error=str(exc))
            LOG.warning("knowledge import failed: %s", exc)
        finally:
            analyzer.import_progress = None
        count += 1
    return count


def start_pending(store: KnowledgeStore, config: Any, scope: str = "desktop:owner") -> None:
    """Called on import and workbench reads; persisted pending/expired jobs resume there."""
    from atri_bot.knowledge import digest
    digest.start_pending(store, config, scope)
    key = str(store.path.resolve())
    with _lock:
        _scopes.setdefault(key, set()).add(scope)
        if key in _workers:
            _rerun.add(key)
            return
        _workers.add(key)

    def work() -> None:
        released = False
        try:
            while True:
                while run_pending(store, config) == 8:
                    pass
                with _lock:
                    if key in _rerun:
                        _rerun.discard(key)
                        continue
                    _workers.discard(key)
                    released = True
                    break
        except Exception:
            LOG.exception("knowledge worker stopped; jobs remain resumable")
        finally:
            with _lock:
                touched = _scopes.pop(key, {scope})
            for name in touched:
                digest.start_pending(store, config, name)
            if not released:
                with _lock:
                    _workers.discard(key)
                    _rerun.discard(key)

    threading.Thread(target=work, name="atri-knowledge-import", daemon=True).start()
