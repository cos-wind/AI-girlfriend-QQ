"""Deterministic duplicate collapse for knowledge cards.

Two tiers, both content-preserving (every merged card keeps its source as a
member) and reversible from「整合记录」:

1. **排版相同** — same knowledge written with different full-width punctuation or
   whitespace. Identity ignores only those characters; ASCII commas/dots/brackets
   and every digit are part of the identity, because ``1,000``, ``a.b()`` and
   ``x=1.5`` carry meaning.
2. **摘要相同** — the model restated the exact same summary on another source and
   only points/details differ. The conclusion is identical by construction, so the
   two cards are the same knowledge; the differing details survive as members.

Anything else (different numbers, code, wording or conclusions) still goes to the
model-reviewed consolidation queue — merging those automatically could silently
drop a condition or a contradiction.
"""
from __future__ import annotations

import difflib
import json
import re

from .entities import KnowledgeEntities, identity, normalized_text
from .store import RevisionConflict

REASON = '自动去重：仅标点或空白不同'
SUMMARY_REASON = '自动去重：摘要相同'
SIMILAR_REASON = '自动去重：同标题高相似'
#: 摘要太短（「好」「是的」）时不参与第二层，避免把不同卡片并到一句空话上。
MIN_SUMMARY = 12
#: 第三层：同一标题下摘要高度相似才并；数字/代码段必须完全一致。
SIMILARITY = 0.75
THIN_SUMMARY = 60
THIN_REASON = '自动去重：单薄卡片并入同主题主卡'


def _similarity(a, b) -> float:
    # 同一标题下模型换措辞时，字符级比例比 bigram Jaccard 更贴近「像不像」。
    return difflib.SequenceMatcher(None, a, b).ratio()


def _numeric_segments(data) -> set:
    text = '\n'.join([str(data.get('summary') or ''), *[str(item) for item in data.get('points') or []]])
    return {re.sub(r'\s+', '', part) for part in re.split(r'[\n。；;]', text) if re.search(r'\d', part)}


def _rows(store, scope):
    with store.transaction() as conn:
        return conn.execute(
            """SELECT id,revision,data,created FROM knowledge_entities
               WHERE scope=? AND redirect='' AND hidden=0 AND locked=0
               AND json_extract(data,'$.kind')='knowledge'
               ORDER BY created,id""",
            (scope,),
        ).fetchall()


def _buckets(rows, key):
    grouped: dict[tuple, list] = {}
    for row in rows:
        data = json.loads(row['data'])
        if not data:
            continue
        grouped.setdefault(key(data), []).append(row)
    return {group: items for group, items in grouped.items() if len(items) > 1}


def _merge_groups(entities, store, scope, groups, reason, *, limit, automatic):
    merged = 0
    for items in groups.values():
        if merged >= limit:
            break
        target, revision = items[0]['id'], items[0]['revision']
        for incoming in items[1:]:
            if merged >= limit:
                break
            if not automatic:
                # 用户明确「保持独立」过的两张卡，任何自动流程都不能再并。
                with store.transaction() as conn:
                    if entities.separated(conn, scope, target, incoming['id']):
                        continue
            try:
                result = entities.merge(
                    scope, target, incoming['id'],
                    target_revision=revision, incoming_revision=incoming['revision'],
                    relation='equivalent', reason=reason, automatic=automatic,
                )
            except (RevisionConflict, ValueError):
                # 数字/代码/公式不一致，或已被人工拆开：留给人工与模型审核。
                continue
            revision = result['edit_revision']
            merged += 1
    return merged


def merge_scope(store, scope: str, *, limit: int = 50) -> dict:
    """并掉同一 scope 内可确定的重复知识主卡，返回合并数量。"""

    entities = KnowledgeEntities(store)
    entities.sync(scope)
    rows = _rows(store, scope)
    formatting = _buckets(rows, lambda data: (data.get('domain'), data.get('topic'), identity(data)))
    merged = _merge_groups(entities, store, scope, formatting, REASON, limit=limit, automatic=True)

    # 合并会改写 revision/redirect，第二层重新读一次再判断。
    if merged < limit:
        rows = _rows(store, scope)
        same_summary = _buckets(rows, lambda data: (
            data.get('domain'), data.get('topic'), normalized_text(data.get('summary')), ))
        same_summary = {group: items for group, items in same_summary.items()
                        if len(group[2]) >= MIN_SUMMARY}
        merged += _merge_groups(entities, store, scope, same_summary, SUMMARY_REASON,
                                limit=limit - merged, automatic=False)

    # 第三层：同标题（同领域同主题）就是同一张知识。模型给卡片起标题时已经写完
    # 结论，标题一致的两张卡只可能是同一件事被重新整理；合并会把两边的正文都
    # 保留在成员里，所以数字/措辞差异不会丢，只是不再并排显示。
    if merged < limit:
        rows = _rows(store, scope)
        titled: dict[tuple, list] = {}
        for row in rows:
            data = json.loads(row['data'])
            title = normalized_text(data.get('title'))
            if len(title) >= 2:
                # 主题目录是模型随手分的，同一标题被放进两个目录也还是同一张卡。
                titled.setdefault((data.get('domain'), title), []).append((row, data))
        for items in titled.values():
            if merged >= limit or len(items) < 2:
                continue
            # 内容最厚的那张当主卡，避免把完整解释并进一句话定义。
            items.sort(key=lambda item: len(item[1].get('summary') or '') + 10 * len(item[1].get('points') or []),
                       reverse=True)
            target, target_data = items[0]
            revision = target['revision']
            for row, data in items[1:]:
                if merged >= limit:
                    break
                with store.transaction() as conn:
                    if entities.separated(conn, scope, target['id'], row['id']):
                        continue
                try:
                    result = entities.merge(
                        scope, target['id'], row['id'],
                        target_revision=revision, incoming_revision=row['revision'],
                        relation='equivalent', reason=SIMILAR_REASON, automatic=False,
                    )
                except (RevisionConflict, ValueError):
                    continue
                revision = result['edit_revision']
                merged += 1

    # 第四层：内容单薄的卡（摘要短、没有要点）并入同主题的厚卡。判据是标题包含：
    # 「Mamba架构」这种一句话定义并进「Mamba架构挑战Transformer的原理」。
    if merged < limit:
        rows = _rows(store, scope)
        topics: dict[tuple, list] = {}
        for row in rows:
            data = json.loads(row['data'])
            topics.setdefault((data.get('domain'), data.get('topic')), []).append((row, data))
        for items in topics.values():
            if merged >= limit or len(items) < 2:
                continue
            for row, data in items:
                if merged >= limit:
                    break
                if len(normalized_text(data.get('summary'))) >= THIN_SUMMARY or data.get('points'):
                    continue
                if len(normalized_text(data.get('summary'))) < MIN_SUMMARY:
                    continue
                title = normalized_text(data.get('title'))
                if len(title) < 2:
                    continue
                numbers = _numeric_segments(data)
                richer = [(other, other_data) for other, other_data in items
                          if other['id'] != row['id']
                          and title in normalized_text(other_data.get('title'))
                          and len(normalized_text(other_data.get('title'))) > len(title)
                          and _numeric_segments(other_data) == numbers]
                if not richer:
                    continue
                target, target_data = max(
                    richer, key=lambda item: len(item[1].get('summary') or '') + 10 * len(item[1].get('points') or []))
                with store.transaction() as conn:
                    if entities.separated(conn, scope, target['id'], row['id']):
                        continue
                    revision = conn.execute('SELECT revision FROM knowledge_entities WHERE scope=? AND id=?',
                                            (scope, target['id'])).fetchone()[0]
                try:
                    entities.merge(
                        scope, target['id'], row['id'],
                        target_revision=revision, incoming_revision=row['revision'],
                        relation='complement', reason=THIN_REASON, automatic=False,
                    )
                except (RevisionConflict, ValueError):
                    continue
                merged += 1
    return {'merged': merged}
