"""업계 뉴스 수집 — Google News RSS 키워드 검색.

※ Google News RSS 는 개인·비상업 피드 리더 용도로 제한된다는 문구가 피드에 포함됩니다.
   상업적 재배포·대량 수집에 쓰지 마세요. 검색어당 최대 5건만 읽습니다.
"""

from __future__ import annotations

import hashlib
import logging
from urllib.parse import quote

import feedparser

from lib.fetch import DEFAULT_UA
from lib.text import strip_html

log = logging.getLogger(__name__)

FEED = "https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
COMPANY_HINTS = ("토스", "카카오페이", "네이버페이", "배민", "우아한형제들", "쿠팡이츠", "요기요",
                 "쿠팡", "컬리", "올리브영", "네이버플러스 스토어", "무신사", "지그재그", "에이블리")


def _infer_company(query: str) -> str:
    for name in COMPANY_HINTS:
        if name in query:
            return "배민" if name == "우아한형제들" else name
    return "업계"


def collect(queries, per_query: int = 5, ua: str | None = None, when: str = "7d"):
    rows = []
    for item in queries or []:
        if isinstance(item, dict):
            query = (item.get("query") or "").strip()
            company = (item.get("company") or "").strip() or _infer_company(query)
            domain = (item.get("domain") or "").strip()
        else:
            query = str(item).strip()
            company = _infer_company(query)
            domain = ""
        if not query:
            continue
        effective_query = query if ("when:" in query or not when) else f"{query} when:{when}"
        url = FEED.format(q=quote(effective_query))
        try:
            feed = feedparser.parse(url, agent=ua or DEFAULT_UA)
        except Exception as exc:  # noqa: BLE001
            log.warning("뉴스 검색 실패 %s: %s", query, exc)
            continue
        entries = getattr(feed, "entries", []) or []
        if not entries:
            log.warning("뉴스 검색 결과 0건: %s", query)
            continue
        for entry in entries[:per_query]:
            link = (entry.get("link") or "").strip()
            title = (entry.get("title") or "").strip()
            if not link or not title:
                continue
            rows.append({
                "uid": "news:" + hashlib.sha1(link.encode("utf-8")).hexdigest()[:16],
                "company": company,
                "domain": domain,
                "channel": "news",
                "kind": "market",
                "title": title,
                "summary": strip_html(entry.get("summary") or "", 300),
                "source_url": link,
                "published_at": entry.get("published") or "",
                "meta": {"query": query, "effective_query": effective_query},
            })
        log.info("뉴스 '%s' → %d건", query, min(len(entries), per_query))
    return rows
