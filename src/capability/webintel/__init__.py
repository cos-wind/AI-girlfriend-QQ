"""联网检索与网页抓取。

实现自 ``atri_bot.llm_tools`` 迁出。本包只依赖 ``atri_shared``（如
``observed_tool``），不反向依赖 ``atri_bot``，因此可以单独研究、替换和压测。

- ``search_web``：多供应商检索（Tavily → SerpAPI → SearXNG → RSS 兜底）。
- ``open_web_page``：单页抓取与正文提取。
"""
from __future__ import annotations

from webintel.web_page_tool import open_web_page
from webintel.web_search_tool import search_web

__all__ = ["open_web_page", "search_web"]
