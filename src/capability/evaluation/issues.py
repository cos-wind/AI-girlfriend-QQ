"""评测 issues 的归一化。

Judge 对同一类缺陷会有无数种说法（"缺乏检索上下文"就有十几种写法），
直接按原文聚合会让看板的"集中问题"被同一件事占满。这里把自由文本映射
成固定 code，看板按 code 聚合，原文只做样例保留。

与 ``failures.py`` 同构：分类规则只描述"运维上要做什么"，不写用户话术。
"""

from __future__ import annotations

from typing import Any, Iterable

#: 顺序敏感：先匹配更具体的说法，避免被泛化关键词抢走。
_ISSUE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "no_context",
        (
            "没有检索上下文",
            "缺乏检索上下文",
            "无检索上下文",
            "缺少检索上下文",
            "没有可用的检索",
            "无法验证忠实度",
            "无法验证任何",
            "无法验证其",
            "无上下文支持",
            "缺乏上下文",
            "no context",
        ),
    ),
    ("ooc", ("出戏", "客服腔", "客服口吻", "作为ai", "作为 ai", "语言模型", "不像亚托莉", "人格崩", "人设崩")),
    ("off_topic", ("答非所问", "跑题", "未回应", "没有回应", "脱离问题", "偏离", "与问题无关", "不相关", "曲解")),
    ("too_long", ("过长", "冗长", "小作文", "太长", "篇幅过")),
    ("too_short", ("过短", "太短", "敷衍", "过于简短", "单字")),
    ("template", ("模板", "套路", "套话", "习惯性追问", "重复句式", "千篇一律")),
    ("hallucination", ("虚构", "编造", "幻觉", "无依据", "不存在", "捏造", "无中生有")),
    ("tone_mismatch", ("语气", "情绪", "冷漠", "生硬", "过度安抚", "说教")),
    ("incomplete", ("不完整", "未收尾", "遗漏", "没有覆盖")),
)

ISSUE_LABELS: dict[str, str] = {
    "no_context": "缺少可核对的依据",
    "ooc": "出戏或客服腔",
    "off_topic": "没接住当前话题",
    "too_long": "回复过长",
    "too_short": "回复过短",
    "template": "模板化或习惯性追问",
    "hallucination": "疑似虚构或无依据",
    "tone_mismatch": "语气不贴合",
    "incomplete": "回复不完整",
    "other": "其他问题",
}


def classify_issue(text: Any) -> str:
    """把一条 issue 自由文本归一成固定 code；未知一律 ``other``。"""
    value = str(text or "").strip().lower()
    if not value:
        return "other"
    for code, keywords in _ISSUE_RULES:
        if any(keyword in value for keyword in keywords):
            return code
    return "other"


def issue_label(code: str) -> str:
    return ISSUE_LABELS.get(str(code or ""), ISSUE_LABELS["other"])


def aggregate_issues(issue_lists: Iterable[Iterable[Any]], limit: int = 10) -> list[dict[str, Any]]:
    """按 code 聚合多条记录的 issues。

    同一条评测记录里重复命中同一 code 只算一次——看板要回答的是
    "多少条回复有这个问题"，不是"Judge 写了几遍"。
    """
    counts: dict[str, int] = {}
    samples: dict[str, str] = {}
    for issues in issue_lists:
        seen: set[str] = set()
        for raw in issues or ():
            text = str(raw or "").strip()
            if not text:
                continue
            code = classify_issue(text)
            samples.setdefault(code, text[:160])
            if code in seen:
                continue
            seen.add(code)
            counts[code] = counts.get(code, 0) + 1
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[: max(1, limit)]
    return [
        {"code": code, "issue": issue_label(code), "count": count, "sample": samples.get(code, "")}
        for code, count in ordered
    ]
