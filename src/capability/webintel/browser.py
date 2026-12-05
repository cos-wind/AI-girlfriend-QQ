"""Render a public page with the locally installed browser and read it.

Desktop-only capability. The QQ process never imports this module: it keeps the
cheap HTTP path (``web_page_tool``), so a link dropped in a group never pays
for a browser start.

Design notes
------------
* Drive the system Edge/Chrome (``channel='msedge'`` / ``'chrome'``) instead of
  downloading a Playwright Chromium build. ``ms-playwright`` on the dev machine
  holds no kernel, and shipping another 300 MB to end users is not acceptable.
* One disposable profile per read: no cookie survives, so this path can never
  touch the account the user happens to be logged into. A persistent profile is
  an explicit opt-in via ``profile_dir`` (reserved for a later logged-in step).
* Image/font/media requests are aborted. The model consumes text; pictures only
  cost bandwidth and seconds.
* Nothing here knows any site by name. If extraction is wrong, report it as
  wrong — never invent a summary.
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import time
from pathlib import Path
from typing import Any

# Only http/https on the public internet. The same guards the HTTP reader uses,
# reused so a rendered read cannot reach further than a static one.
from webintel.web_page_tool import _ensure_public_hostname, validate_public_web_url

CHANNELS: tuple[str | None, ...] = ("msedge", "chrome", None)
BLOCKED_RESOURCE_TYPES = frozenset({"image", "media", "font"})
BLOCK_MARKERS = (
    "just a moment",
    "attention required",
    "access denied",
    "verify you are human",
    "are you a robot",
    "安全验证",
    "人机验证",
    "验证您是真人",
    "访问过于频繁",
)

# Read the visible text of a page after hiding chrome-ish containers. Nodes are
# hidden instead of cloned: innerText needs layout, and a detached clone would
# silently degrade to textContent (no line structure).
_EXTRACT_JS = """
() => {
  const NOISE = 'script,style,noscript,svg,canvas,header,footer,nav,aside,form,iframe,template';
  const hidden = [];
  document.querySelectorAll(NOISE).forEach((node) => {
    hidden.push([node, node.style.display]);
    node.style.display = 'none';
  });
  const body = document.body || document.documentElement;
  const text = ((body && body.innerText) || '').replace(/\\n{3,}/g, '\\n\\n').trim();
  hidden.forEach(([node, display]) => { node.style.display = display; });
  const tables = Array.from(document.querySelectorAll('table'))
    .slice(0, 8)
    .map((table) => Array.from(table.rows).slice(0, 60).map((row) =>
      Array.from(row.cells).map((cell) => (cell.innerText || '').replace(/\\s+/g, ' ').trim())
    ).filter((row) => row.some((cell) => cell)))
    .filter((rows) => rows.length > 1);
  return {title: document.title || '', text: text, tables: tables};
}
"""

_TEXT_LENGTH_JS = "() => (document.body ? document.body.innerText.length : 0)"


async def read_page(
    url: str,
    *,
    timeout: float = 25.0,
    max_chars: int = 20_000,
    profile_dir: str | Path | None = None,
    block_media: bool = True,
) -> dict[str, Any]:
    """Open ``url`` in a real browser and return its readable content.

    Raises ``ValueError`` with a human-readable reason when the page cannot be
    read (bad address, browser missing, timeout).
    """
    target = validate_public_web_url(str(url or ""))
    if not target:
        raise ValueError("网页地址无效，或指向本机/内网地址")
    await _ensure_public_hostname(target)
    try:
        return await asyncio.wait_for(
            _read(target, timeout, max_chars, profile_dir, block_media),
            # Closing the browser is not free: it needs the same order of time as
            # a page extraction. A tight outer bound would report a timeout for a
            # read that actually succeeded.
            timeout=timeout + 12,
        )
    except asyncio.TimeoutError as exc:
        raise ValueError(f"网页渲染读取超时（{timeout:.0f} 秒）") from exc


async def _read(
    target: str,
    timeout: float,
    max_chars: int,
    profile_dir: str | Path | None,
    block_media: bool,
) -> dict[str, Any]:
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise ValueError("缺少动态网页解析组件 playwright，请安装项目运行依赖") from exc

    from atri_shared.runtime.paths import DATA_DIR

    runtime_root = DATA_DIR / "runtime" / "web-browser"
    runtime_root.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    # Own both the profile and the browser's TEMP: Windows refuses to start a
    # browser whose TEMP is unwritable, which is common on locked-down machines.
    with tempfile.TemporaryDirectory(prefix="read-", dir=runtime_root) as work_dir:
        work = Path(work_dir)
        async with async_playwright() as driver:
            context, engine = await _launch(driver, profile_dir, work, timeout)
            try:
                page = await context.new_page()
                if block_media:
                    await page.route("**/*", _skip_heavy_assets)
                # Many real sites never reach "load" (long polling, ads, beacons).
                # A navigation that times out is still worth reading, so only a
                # document that never arrived at all counts as a failure. Some
                # hosts (github.com measured here) drop the first TLS handshake
                # at random; a single retry costs nothing and fixes it.
                nav_error = ""
                deadline = started + timeout
                for attempt in range(2):
                    remaining = deadline - time.monotonic()
                    if remaining <= 2.0:
                        break
                    nav_budget = int(min(25_000, remaining * 850))
                    try:
                        await page.goto(
                            target,
                            wait_until="domcontentloaded",
                            timeout=nav_budget,
                        )
                        nav_error = ""
                        break
                    except Exception as exc:
                        nav_error = str(exc).splitlines()[0][:160]
                        if not (page.url or "").startswith("about:"):
                            break  # document committed, it is just slow
                        if attempt == 0:
                            await asyncio.sleep(0.4)
                if nav_error and (page.url or "").startswith("about:"):
                    raise ValueError(
                        f"网页在 {timeout:.0f} 秒内没有打开（网络不通或被阻断）：{nav_error}"
                    )
                await _wait_text_stable(page, started + timeout)
                payload = await page.evaluate(_EXTRACT_JS)
                final_url = page.url
            finally:
                await context.close()

    text = str(payload.get("text") or "").strip()
    title = str(payload.get("title") or "").strip()
    tables = payload.get("tables") or []
    blocked = _looks_blocked(title, text)
    result = {
        "url": final_url or target,
        "title": title,
        "text": text if len(text) <= max_chars else text[:max_chars].rstrip() + "…",
        "tables": tables,
        "engine": engine,
        "elapsed": round(time.monotonic() - started, 2),
        "blocked": blocked,
        "reason": "页面像是人机验证/访问拦截页" if blocked else "",
    }
    if not text and not tables:
        result["reason"] = "页面已渲染，但没有可见正文（可能需要登录或内容在画布中）"
    elif nav_error:
        result["reason"] = "页面未加载完就读取，正文可能不完整"
    elif len(text) < 200 and not tables:
        result["reason"] = "页面正文很少，可能未登录或内容由脚本生成"
    return result


async def _launch(driver, profile_dir: str | Path | None, work: Path, timeout: float):
    """Start a browser, preferring the system Edge/Chrome over a bundled one."""
    candidates: list[Path] = []
    if profile_dir:
        candidates.append(Path(profile_dir))
    candidates.append(work / "profile")
    errors: list[str] = []
    for user_data_dir in candidates:
        for channel in CHANNELS:
            try:
                context = await driver.chromium.launch_persistent_context(
                    user_data_dir=str(user_data_dir),
                    # Playwright otherwise mkdtemps under the system TEMP, which
                    # is read-only in restricted sessions (EPERM on launch).
                    artifacts_dir=str(work / "artifacts"),
                    channel=channel,
                    headless=True,
                    timeout=min(15_000, int(timeout * 1_000)),
                    locale="zh-CN",
                    args=["--no-first-run", "--disable-blink-features=AutomationControlled"],
                    env={
                        **os.environ,
                        "TEMP": str(work),
                        "TMP": str(work),
                        "TMPDIR": str(work),
                    },
                )
                return context, (channel or "chromium")
            except Exception as exc:  # try the next channel, then the next profile
                detail = (str(exc).splitlines() or [type(exc).__name__])[0][:200]
                errors.append(f"{channel or 'chromium'}: {detail}")
    raise ValueError("浏览器启动失败：" + "；".join(errors))


async def _skip_heavy_assets(route) -> None:
    try:
        if route.request.resource_type in BLOCKED_RESOURCE_TYPES:
            await route.abort()
        else:
            await route.continue_()
    except Exception:  # a request cancelled by the page itself is not an error
        pass


async def _wait_text_stable(page, deadline: float) -> None:
    """Wait until the rendered text stops growing, or the budget runs out."""
    last, steady = -1, 0
    while time.monotonic() < deadline:
        try:
            length = int(await page.evaluate(_TEXT_LENGTH_JS) or 0)
        except Exception:
            length = 0
        if length and length == last:
            steady += 1
            if steady >= 3:
                return
        else:
            steady = 0
        last = length
        await asyncio.sleep(0.45)


def _looks_blocked(title: str, text: str) -> bool:
    sample = f"{title}\n{text[:600]}".casefold()
    return any(marker in sample for marker in BLOCK_MARKERS)
