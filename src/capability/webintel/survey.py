"""Answer a scale-style questionnaire in a real browser, then read the result.

Why this exists
---------------
Reading a page is not the same as using it. A personality test, a poll or an
evaluation form is a working tool: the content the user wants only appears
*after* somebody answers. ``browser.read_page`` can never produce that, no
matter how long it waits.

Nothing here knows any site by name. The only assumptions are structural and
deliberately loose:

* a *choice group* is three or more visible siblings that all carry a
  ``data-value`` / ``value`` attribute. That covers five-point Likert scales,
  radio matrices and most poll widgets.
* the group's order after sorting by that numeric value is the display order,
  which matches "strongly disagree ... strongly agree".
* a *result trigger* is a button whose visible text mentions showing or
  submitting a result.

If a page does not match, this reports that honestly instead of clicking
around. Guessing would be worse than failing: a wrong answer set produces a
plausible-looking result that means nothing.

Desktop only. The QQ process never registers the tool, so a group link cannot
start a browser.
"""
from __future__ import annotations

import asyncio
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from webintel.browser import _launch, _skip_heavy_assets
from webintel.web_page_tool import _ensure_public_hostname, validate_public_web_url

# Locates the choice group and the question it belongs to. Runs in the page, so
# it must stay dependency-free and tolerant of odd markup.
_PROBE_JS = r"""
() => {
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0';
  };
  const valueOf = (el) => {
    const raw = el.getAttribute('data-value') ?? el.getAttribute('value');
    if (raw === null) return null;
    const n = Number(String(raw).trim());
    return Number.isFinite(n) ? n : null;
  };

  // Group candidates by parent: a scale lives in one container.
  const buckets = new Map();
  document.querySelectorAll('button, [role=radio], [role=option], input, label, li, a, span[data-value], div[data-value]').forEach((el) => {
    if (valueOf(el) === null || !visible(el)) return;
    const parent = el.parentElement;
    if (!parent) return;
    if (!buckets.has(parent)) buckets.set(parent, []);
    buckets.get(parent).push(el);
  });

  let best = null;
  buckets.forEach((items, parent) => {
    if (items.length < 3) return;
    const seen = new Set();
    const opts = [];
    items.forEach((el) => {
      const v = valueOf(el);
      if (seen.has(v)) return;
      seen.add(v);
      opts.push({
        el,
        value: v,
        label: (el.getAttribute('aria-label') || el.innerText || el.textContent || '').trim().slice(0, 40),
      });
    });
    if (opts.length < 3) return;
    if (best && best.opts.length >= opts.length) return;
    best = { parent, opts };
  });
  if (!best) return { found: false };

  best.opts.sort((a, b) => a.value - b.value);

  // The question lives *outside* the option group. Walk up a few levels and
  // collect the preceding siblings at each: the immediate sibling is often a
  // legend ("disagree / agree"), the real prompt sits one level further out.
  // Longest plausible candidate wins; a bare number run is never a question.
  const clean = (text) => String(text || '').replace(/\s+/g, ' ').trim();
  const siblings = [];
  let level = best.parent;
  for (let i = 0; i < 3 && level; i += 1) {
    let sib = level.previousElementSibling;
    while (sib) {
      const text = clean(sib.innerText);
      if (text.length >= 8 && text.length <= 150) siblings.push(text);
      sib = sib.previousElementSibling;
    }
    level = level.parentElement;
  }
  siblings.sort((a, b) => b.length - a.length);
  let question = siblings.length ? siblings[0].slice(0, 400) : '';
  if (/^[\d\s.,/\-–—]+$/.test(question)) question = '';
  if (!question && best.parent.parentElement) {
    const all = clean(best.parent.parentElement.innerText);
    const own = clean(best.parent.innerText);
    const rest = clean(own ? all.split(own).join(' ') : all);
    if (rest.length >= 8) question = rest.slice(0, 400);
  }

  const body = (document.body ? document.body.innerText : '') || '';
  const progressMatch = body.match(/第\s*\d+\s*题\s*\/\s*(\d+)/) || body.match(/(\d+)\s*\/\s*(\d+)/);

  return {
    found: true,
    question,
    options: best.opts.map((o) => ({ value: o.value, label: o.label })),
    progress: progressMatch ? clean(progressMatch[0]) : '',
    // Stable handle for clicking later: index within the sorted group.
    groupSize: best.opts.length,
  };
}
"""

_CLICK_JS = r"""
(index) => {
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0';
  };
  const valueOf = (el) => {
    const raw = el.getAttribute('data-value') ?? el.getAttribute('value');
    if (raw === null) return null;
    const n = Number(String(raw).trim());
    return Number.isFinite(n) ? n : null;
  };
  const buckets = new Map();
  document.querySelectorAll('button, [role=radio], [role=option], input, label, li, a, span[data-value], div[data-value]').forEach((el) => {
    if (valueOf(el) === null || !visible(el)) return;
    const parent = el.parentElement;
    if (!parent) return;
    if (!buckets.has(parent)) buckets.set(parent, []);
    buckets.get(parent).push(el);
  });
  let best = null;
  buckets.forEach((items, parent) => {
    if (items.length < 3) return;
    const seen = new Set();
    const opts = [];
    items.forEach((el) => {
      const v = valueOf(el);
      if (seen.has(v)) return;
      seen.add(v);
      opts.push({ el, value: v });
    });
    if (opts.length < 3) return;
    if (best && best.opts.length >= opts.length) return;
    best = { parent, opts };
  });
  if (!best) return false;
  best.opts.sort((a, b) => a.value - b.value);
  const target = best.opts[Math.max(0, Math.min(best.opts.length - 1, index))];
  if (!target) return false;
  target.el.scrollIntoView({ block: 'center' });
  target.el.click();
  return true;
}
"""

_CLICK_RESULT_JS = r"""
() => {
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 4 && r.height >= 4;
  };
  const pattern = /查看.{0,6}结果|看结果|显示结果|生成结果|提交|See .{0,10}result|View .{0,10}result|Show .{0,10}result|Submit/i;
  // "还差 15 题查看结果" is a progress nudge, not a submit button. Clicking it
  // does nothing and, repeated once per question, derails the whole run.
  const blocked = /还差|还需|剩余|剩\s*\d+|再做/;
  const candidates = Array.from(document.querySelectorAll('button, [role=button], a, div[role=button]'));
  const hit = candidates.find((el) => {
    if (!visible(el)) return false;
    const text = (el.innerText || '').trim();
    return pattern.test(text) && !blocked.test(text);
  });
  if (!hit) return '';
  hit.scrollIntoView({ block: 'center' });
  hit.click();
  return (hit.innerText || '').trim().slice(0, 40);
}
"""

_CLICK_NEXT_JS = r"""
() => {
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 4 && r.height >= 4;
  };
  const pattern = /^(下一题|下一步|继续|下一頁|下一页|Next|Continue)$/i;
  const candidates = Array.from(document.querySelectorAll('button, [role=button], a, div[role=button]'));
  const hit = candidates.find((el) => visible(el) && pattern.test((el.innerText || '').trim()) && !el.disabled);
  if (!hit) return '';
  hit.click();
  return (hit.innerText || '').trim().slice(0, 20);
}
"""

# Page fingerprint for "did submitting this answer actually advance the form".
# Question text alone is not enough: some scales reuse one prompt for a matrix,
# and a re-rendered question can be textually identical.
_PAGE_FP_JS = r"""
() => {
  const text = (document.body ? document.body.innerText : '') || '';
  return text.length + '|' + text.slice(0, 260) + '|' + text.slice(-120);
}
"""

# Authoritative progress, when the page states it. "已作答 3 / 35" is the only
# signal that cannot be fooled by an animation, a scroll or a re-render.
_PROGRESS_JS = r"""
() => {
  const text = (document.body ? document.body.innerText : '') || '';
  let m = text.match(/已作答\s*(\d+)\s*\/\s*(\d+)/);
  if (m) return { done: Number(m[1]), total: Number(m[2]) };
  m = text.match(/已回答\s*(\d+)\s*\/\s*(\d+)/);
  if (m) return { done: Number(m[1]), total: Number(m[2]) };
  m = text.match(/(\d+)\s*\/\s*(\d+)\s*(?:题|questions?)/i);
  if (m) return { done: Number(m[1]), total: Number(m[2]) };
  return null;
}
"""

_TEXT_JS = "() => (document.body ? document.body.innerText : '')"


async def read_survey(
    url: str,
    *,
    timeout: float = 25.0,
) -> dict[str, Any]:
    """Describe the questionnaire on ``url`` without answering it.

    Returns the visible question, the option labels and the page text, so the
    caller can decide scores from real material instead of inventing options.
    """
    target = validate_public_web_url(str(url or ""))
    if not target:
        raise ValueError("网页地址无效，或指向本机/内网地址")
    await _ensure_public_hostname(target)
    return await asyncio.wait_for(_open_and_probe(target, timeout), timeout=timeout + 12)


async def submit_survey(
    url: str,
    answers: list[int],
    *,
    timeout: float = 60.0,
    max_chars: int = 12_000,
) -> dict[str, Any]:
    """Click through ``answers`` (0-based option index per question) and read the result.

    ``answers`` holds one 0-based index per question, in page order. Clicking
    stops as soon as the page stops offering a choice group, so an over-long
    list cannot loop forever.
    """
    target = validate_public_web_url(str(url or ""))
    if not target:
        raise ValueError("网页地址无效，或指向本机/内网地址")
    scores = [int(value) for value in (answers or []) if str(value).strip().lstrip("-").isdigit()]
    if not scores:
        raise ValueError("没有拿到可用的作答分数")
    await _ensure_public_hostname(target)
    return await asyncio.wait_for(
        _open_and_answer(target, scores, timeout, max_chars), timeout=timeout + 15
    )


async def _open_and_probe(target: str, timeout: float) -> dict[str, Any]:
    started = time.monotonic()
    async with _session(timeout) as (page, engine):
        await _goto(page, target, started, timeout)
        await _settle(page)
        state = await page.evaluate(_PROBE_JS)
        text = await page.evaluate(_TEXT_JS)
    payload = state or {}
    return {
        "url": target,
        "engine": engine,
        "elapsed": round(time.monotonic() - started, 2),
        "found": bool(payload.get("found")),
        "question": str(payload.get("question") or ""),
        "options": payload.get("options") or [],
        "progress": str(payload.get("progress") or ""),
        "text": _clip(text, 20_000),
        "reason": "" if payload.get("found") else "这个页面没有找到可选项组，可能不是量表问卷，或选项由脚本按钮以外的方式渲染",
    }


async def _open_and_answer(
    target: str, answers: list[int], timeout: float, max_chars: int
) -> dict[str, Any]:
    started = time.monotonic()
    deadline = started + timeout
    answered = 0
    questions: list[str] = []
    total_questions = len(answers)
    async with _session(timeout) as (page, engine):
        await _goto(page, target, started, timeout)
        await _settle(page)
        exhausted = False
        for position, index in enumerate(answers):
            if time.monotonic() > deadline:
                break
            state = await page.evaluate(_PROBE_JS) or {}
            if not state.get("found"):
                exhausted = True
                break
            options = state.get("options") or []
            # A score outside the page's range is a caller bug, not a reason to
            # click the nearest button and pretend.
            if index >= len(options):
                exhausted = True
                break
            if state.get("question"):
                questions.append(str(state["question"]))
            # A swallowed click would shift every later answer onto the wrong
            # question, so each one is verified against the page's own counter
            # and retried once before giving up.
            advanced = False
            for attempt in range(2):
                before = await _progress_done(page)
                fingerprint = ""
                if before is None:
                    fingerprint = await page.evaluate(_PAGE_FP_JS)
                if not await page.evaluate(_CLICK_JS, index):
                    break
                if await _wait_advance(page, before, fingerprint, deadline):
                    advanced = True
                    break
                if attempt == 0:
                    # Some scales need an explicit "next" after picking a value.
                    if await page.evaluate(_CLICK_NEXT_JS):
                        await page.wait_for_timeout(700)
                        if await _wait_advance(page, before, fingerprint, deadline):
                            advanced = True
                            break
            if advanced:
                answered += 1
            elif position < total_questions - 1:
                break
        # Only look for the result trigger once the form is actually done;
        # clicking "show result" early reports a half-finished measurement.
        triggered = ""
        if answered == total_questions:
            triggered = await page.evaluate(_CLICK_RESULT_JS) or ""
            if triggered:
                await page.wait_for_timeout(1_600)
        await _settle(page)
        text = await page.evaluate(_TEXT_JS)

    body = str(text or "")
    # A partial run must not surface a "result": the percentages sitting in the
    # page are the how-it-works copy, not this run's outcome.
    result = _extract_result(body) if answered == total_questions else ""
    reason = ""
    if answered < total_questions:
        reason = f"只完成了 {answered} / {total_questions} 题，页面在第 {answered + 1} 题不再推进"
    elif not result:
        reason = "已点击完全部答案，但没在页面上找到结果文字；可能需要手动提交或结果在弹层之外"
    return {
        "url": target,
        "engine": engine,
        "elapsed": round(time.monotonic() - started, 2),
        "answered": answered,
        "total": len(answers),
        "questions": questions[:120],
        "triggered": triggered,
        "result": result,
        "text": _clip(body, max_chars),
        "reason": reason,
    }


class _session:
    """Launch once, always close; same launch policy as ``browser.read_page``."""

    def __init__(self, timeout: float) -> None:
        self._timeout = timeout
        self._stack = None

    async def __aenter__(self):
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:  # pragma: no cover - dependency guard
            raise ValueError("缺少动态网页解析组件 playwright，请安装项目运行依赖") from exc

        from atri_shared.runtime.paths import DATA_DIR

        runtime_root = DATA_DIR / "runtime" / "web-browser"
        runtime_root.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(prefix="survey-", dir=runtime_root)
        work = Path(self._tmp.name)
        self._driver_cm = async_playwright()
        driver = await self._driver_cm.__aenter__()
        try:
            context, engine = await _launch(driver, None, work, self._timeout)
        except Exception:
            await self._driver_cm.__aexit__(None, None, None)
            self._tmp.cleanup()
            raise
        self._context = context
        page = await context.new_page()
        await page.route("**/*", _skip_heavy_assets)
        return page, engine

    async def __aexit__(self, *exc_info):
        try:
            await self._context.close()
        except Exception:
            pass
        try:
            await self._driver_cm.__aexit__(None, None, None)
        except Exception:
            pass
        self._tmp.cleanup()
        return False


async def _goto(page, target: str, started: float, timeout: float) -> None:
    deadline = started + timeout
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 2.0:
            break
        try:
            await page.goto(target, wait_until="domcontentloaded", timeout=int(min(25_000, remaining * 850)))
            return
        except Exception:
            # A committed document that is merely slow is still usable.
            if not (page.url or "").startswith("about:"):
                return
            if attempt == 0:
                await asyncio.sleep(0.4)
    if (page.url or "").startswith("about:"):
        raise ValueError(f"网页在 {timeout:.0f} 秒内没有打开（网络不通或被阻断）")


async def _settle(page) -> None:
    """Give script-rendered widgets a moment, without waiting for a full load."""
    last, steady = -1, 0
    for _ in range(14):
        try:
            length = int(await page.evaluate(_TEXT_JS_LENGTH))
        except Exception:
            length = 0
        if length and length == last:
            steady += 1
            if steady >= 3:
                return
        else:
            steady = 0
        last = length
        await page.wait_for_timeout(400)


_TEXT_JS_LENGTH = "() => (document.body ? document.body.innerText.length : 0)"


async def _progress_done(page) -> int | None:
    """The page's own answered-count, when it publishes one."""
    try:
        state = await page.evaluate(_PROGRESS_JS)
    except Exception:
        return None
    if not state:
        return None
    try:
        return int(state.get("done"))
    except (TypeError, ValueError):
        return None


async def _wait_advance(page, before_done: int | None, fingerprint: str, deadline: float) -> bool:
    """After a click, wait until the form visibly moves on.

    The page's own counter is authoritative. Only when it is unavailable does
    this fall back to a page fingerprint, and then only a *change* counts —
    animations and scrolling do not move the fingerprint in a way that can be
    mistaken for progress, because the question text lives in it.
    """
    for _ in range(10):
        if time.monotonic() > deadline:
            return False
        await page.wait_for_timeout(240)
        if before_done is not None:
            now = await _progress_done(page)
            if now is not None and now > before_done:
                return True
            continue
        try:
            current = await page.evaluate(_PAGE_FP_JS)
        except Exception:
            return False
        if current != fingerprint:
            return True
        # The choice group vanishing is also progress (usually the last item).
        state = await page.evaluate(_PROBE_JS) or {}
        if not state.get("found"):
            return True
    return False


def _extract_result(body: str) -> str:
    """Pull the result-looking part out of the page text, if any.

    A real result is a *set* of percentages: a seven-axis score, a rating, a
    distribution. Requiring three of them is what separates an outcome from the
    site's own "scores range from 0% to 100%" explainer, which otherwise reads
    like a result and is the easiest way to report a fabricated measurement.
    """
    text = str(body or "")
    if not text:
        return ""
    lines = [line.strip() for line in text.splitlines()]
    percent = re.compile(r"\d{1,3}\s*[%％]")

    for index, line in enumerate(lines):
        if not any(marker in line for marker in ("主导", "测试结果", "你的结果", "结果")):
            continue
        block = [item for item in lines[index:index + 34] if item]
        if len(percent.findall("\n".join(block))) >= 3:
            return "\n".join(block)[:3_000]

    for index, line in enumerate(lines):
        if not percent.search(line):
            continue
        block = [item for item in lines[index:index + 34] if item]
        if len(percent.findall("\n".join(block))) >= 3:
            return "\n".join(block)[:3_000]
    return ""


def _clip(value: str, limit: int) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[:limit].rstrip() + "…"
