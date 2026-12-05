"""Conservative source spans shared by rule and model extraction.

These checks establish source attribution, not semantic truth. Unrecognised
statements remain conversational context; model interpretations remain candidates.
"""
from __future__ import annotations

import re


_QUOTED = re.compile(r'```[\s\S]*?(?:```|$)|`[^`\n]*(?:`|$)|“[^”]*(?:”|$)|「[^」]*(?:」|$)|『[^』]*(?:』|$)|"[^"\n]*(?:"|$)')
_NON_ASSERTION = re.compile(r'如果|假如|假设|要是|假装|扮演|比如|例如|转述|原话|台词|是不是|会不会|能不能|(?:朋友|同学|同事|他|她)(?:说|表示|提到)[：:，,]')
_THIRD_PARTY = re.compile(
    r'^(?:他|她|它|他们|她们|别人|人家|我?朋友|我?同学|我?同事|室友|家人|'
    r'我?妈|我?爸|我?哥|我?姐|我?弟|我?妹|老师|群里|群友|大家)'
)


def assertion_spans(text: str) -> list[tuple[str, int, int]]:
    """Return unquoted assertion clauses with offsets in the original message.

    Reject hypothetical sentences as a whole, so their comma-separated
    consequences cannot accidentally turn into self reports.
    """
    # QQ 引用包可在摘要中被压成一行；不能只靠引号/换行辨认说话人。
    # 保留原文坐标，让同步规则与后台模型证据校验使用同一边界。
    start_at = 0
    if text.lstrip().startswith('【引用消息】'):
        boundary = text.find('【用户当前消息】')
        if boundary < 0:
            return []
        start_at = boundary + len('【用户当前消息】')
    quoted = [(m.start(), m.end()) for m in _QUOTED.finditer(text)]
    result = []
    for sentence in re.compile(r'[^。！？!?\n]+[。！？!?]?').finditer(text, start_at):
        body = sentence.group()
        if _NON_ASSERTION.search(body) or body.endswith(('?', '？')):
            continue
        for clause in re.finditer(r'[^，,；;。！？!?]+', body):
            raw = clause.group()
            value = raw.strip()
            start = sentence.start() + clause.start() + len(raw) - len(raw.lstrip())
            end = start + len(value)
            if (not value or value.endswith(('吗', '么'))
                    or any(start < right and end > left for left, right in quoted)):
                continue
            result.append((value, start, end))
    return result


def evidence_span(text: str, evidence: str, scope_kind: str) -> tuple[int, int] | None:
    """Require a verbatim span of a current attributable assertion, never a summary."""
    needle = str(evidence or '').strip()
    if not needle:
        return None
    # 口语很少以「我」开头：「emm学校的饭还可以」「你以后换成猫娘」都是用户
    # 自己的表态。归属判断改为排除第三人称，而不是要求正向开头；引号、假设、
    # 转述、反问仍由 assertion_spans 统一剔除。
    third_party = _THIRD_PARTY
    for clause, start, _ in assertion_spans(text):
        if scope_kind == 'group':
            # Personal interpretation cannot be silently promoted to group culture.
            if not re.match(r'^(?:本群|我们群|群里|大家|我们)', clause):
                continue
        elif third_party.match(clause):
            continue
        offset = clause.find(needle)
        if offset >= 0:
            return start + offset, start + offset + len(needle)
        # 模型习惯把整句（含逗号）当证据，而 clause 已按逗号切开。允许证据的
        # 任一有效分句落在同一条可归因断言内；「嘿嘿，我回到宿舍啦」这类
        # 语气词开头不会被丢掉，但跨句拼接、摘要、第三人称仍一律拒绝。
        if needle != clause:
            parts = sorted(
                (p.strip() for p in re.split(r'[，,；;。！？!?]', needle) if len(p.strip()) >= 4),
                key=len, reverse=True,
            )
            for part in parts:
                offset = clause.find(part)
                if offset >= 0:
                    return start + offset, start + offset + len(part)
    return None
