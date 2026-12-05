"""Card-scoped analysis: propose directions, research, write back to the card.

Unlike digest, this is user-triggered and never runs on a read path. The model
only proposes and writes; evidence gathering is deterministic so a run costs
two model calls and a bounded number of searches.
"""
from __future__ import annotations

import asyncio
import json
import re

from .model import complete

MAX_DIRECTIONS = 4
MAX_SOURCES = 3


def _card_text(card: dict) -> str:
    parts = [str(card.get("title") or ""), str(card.get("summary") or "")]
    points = card.get("points") or []
    if isinstance(points, list):
        parts.extend(str(p) for p in points[:5])
    details = str(card.get("details") or "")
    if details:
        parts.append(details[:1500])
    return "\n".join(p for p in parts if p)


def _json_object(text: str) -> dict:
    """Model output may be fenced or have prose around the JSON object."""
    body = str(text or "").strip()
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", body)
    if fenced:
        body = fenced.group(1).strip()
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("分析结果不是有效 JSON")
    value = json.loads(body[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("分析结果不是有效 JSON")
    return value


def directions(config, card: dict, *, related: list[str] | None = None) -> list[dict]:
    """Return up to four concrete analysis directions for this card."""
    prompt = {
        "role": "user",
        "content": (
            "你在帮用户决定「这张知识卡还能怎么分析」。只输出 JSON。\n"
            "卡片内容：\n" + _card_text(card) + "\n"
            + (("库里相关卡片：" + "；".join(related[:5]) + "\n") if related else "")
            + "给出 3 个不同的分析方向，每个方向必须能落地、能验证，不要空话。\n"
            '格式：{"directions":[{"title":"不超过12字","why":"这条方向能回答什么问题，不超过40字",'
            '"tools":["web"]}]}\n'
            'tools 只能取 "web"（需要外部资料）或 "library"（只需对比本库）；'
            "两者都要就写两个。至少一个方向只需要 library。"
        ),
    }
    payload = {"messages": [prompt], "max_tokens": 900, "temperature": 0.7}
    data = _json_object(complete(config, payload, task="analysis-directions"))
    result = []
    for item in data.get("directions") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:24]
        if not title:
            continue
        tools = [t for t in (item.get("tools") or []) if t in {"web", "library"}]
        result.append({
            "title": title,
            "why": str(item.get("why") or "").strip()[:80],
            "tools": tools or ["library"],
        })
        if len(result) >= MAX_DIRECTIONS:
            break
    if not result:
        raise ValueError("模型没有给出可用的分析方向")
    return result


def _search_evidence(config, query: str) -> tuple[str, list[str]]:
    """One bounded web search; failures degrade to no evidence, never block."""
    from webintel.web_search_tool import search_web

    try:
        text = asyncio.run(search_web({"query": query, "max_results": MAX_SOURCES}, config))
    except Exception:
        return "", []
    urls = re.findall(r"https?://[^\s)\]\"']+", str(text))
    return str(text)[:3000], list(dict.fromkeys(urls))[:MAX_SOURCES]


def gather(card: dict, direction: dict, config, *, library_hits: list[str] | None = None) -> dict:
    """Deterministic evidence for one direction: web snippets and/or local cards."""
    tools = set(direction.get("tools") or ["library"])
    evidence, sources = [], []
    if "library" in tools and library_hits:
        evidence.append("本库相关卡片：\n" + "\n".join(f"- {h}" for h in library_hits[:5]))
    if "web" in tools:
        text, urls = _search_evidence(config, f"{card.get('title') or ''} {direction.get('title') or ''}".strip())
        if text:
            evidence.append("网页搜索结果：\n" + text)
            sources.extend(urls)
    return {"evidence": "\n\n".join(evidence)[:6000], "sources": sources}


def report(config, card: dict, direction: dict, evidence: dict) -> dict:
    """One synthesis call over the collected evidence."""
    prompt = {
        "role": "user",
        "content": (
            "根据卡片和资料回答这个分析方向，只输出 JSON。\n"
            f"卡片：{_card_text(card)}\n"
            f"分析方向：{direction.get('title')}（{direction.get('why')}）\n"
            f"资料：\n{evidence.get('evidence') or '（没有外部资料，只能基于卡片本身）'}\n"
            '格式：{"summary":"结论，不超过120字","points":["不超过3条，每条60字"],'
            '"note":"资料不足时说明缺什么"}\n'
            "只能使用资料里的事实；资料没有就直说，不要编造数字、来源或结论。"
        ),
    }
    payload = {"messages": [prompt], "max_tokens": 1200, "temperature": 0.5}
    data = _json_object(complete(config, payload, task="analysis-report"))
    points = [str(p).strip()[:120] for p in (data.get("points") or []) if str(p).strip()][:3]
    summary = str(data.get("summary") or "").strip()[:300]
    if not summary and not points:
        raise ValueError("模型没有给出可用的分析结论")
    return {
        "summary": summary,
        "points": points,
        "note": str(data.get("note") or "").strip()[:200],
        "sources": list(evidence.get("sources") or []),
        "direction": direction.get("title") or "",
    }


def merged_details(card: dict, result: dict) -> str:
    """Append one analysis section; existing text and revisions stay intact."""
    block = [f"## 数据分析：{result.get('direction') or '分析'}"]
    if result.get("summary"):
        block.append(result["summary"])
    block.extend(f"- {p}" for p in result.get("points") or [])
    if result.get("note"):
        block.append(f"（{result['note']}）")
    if result.get("sources"):
        block.append("来源：" + " ".join(result["sources"]))
    base = str(card.get("details") or "").rstrip()
    section = "\n".join(block)
    return f"{base}\n\n{section}".strip() if base else section
