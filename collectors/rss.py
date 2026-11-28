"""기술블로그 RSS 수집기 — 토스 / 우아한형제들(배민) / 컬리.

RSS 가 있으면 HTML 파싱은 하지 않습니다(구조 변경에 강함).
403·파싱 실패 피드는 조용히 건너뛰고 로그만 남깁니다.

`rss_fallback: rss2json` 을 켜면, 직접 요청이 403 으로 막힐 때만 공개 변환 서비스
(rss2json)를 거쳐 같은 피드를 읽습니다. 우아한형제들 블로그는 데이터센터 IP를
Cloudflare 로 막기 때문에 GitHub Actions 러너에서도 403 이 날 수 있습니다.
"""

from __future__ import annotations

import hashlib
import logging

import feedparser

from lib.fetch import DEFAULT_UA, get
from lib.text import strip_html

log = logging.getLogger(__name__)

RSS2JSON_URL = "https://api.rss2json.com/v1/api.json"


def _row(company: str, title: str, link: str, summary: str, published: str, feed_url: str) -> dict:
    return {
        "uid": "rss:" + hashlib.sha1(link.encode("utf-8")).hexdigest()[:16],
        "company": company,
        "channel": "tech_blog",
        "kind": "article",
        "title": title,
        "summary": strip_html(summary or "", 500),
        "source_url": link,
        "published_at": published or "",
        "meta": {"feed": feed_url},
    }


def _via_rss2json(url: str, company: str, limit: int, timeout: int, ua: str | None):
    resp = get(RSS2JSON_URL, params={"rss_url": url}, timeout=timeout, retries=2, ua=ua)
    data = resp.json()
    if data.get("status") != "ok":
        log.warning("rss2json 변환 실패 %s: %s", url, data.get("message") or data.get("status"))
        return []
    rows = []
    for item in (data.get("items") or [])[:limit]:
        link = (item.get("link") or "").strip()
        title = (item.get("title") or "").strip()
        if not link or not title:
            continue
        rows.append(_row(company, title, link,
                         item.get("description") or item.get("content") or "",
                         item.get("pubDate") or "", url))
    log.info("%s → 프록시(rss2json) 경유 %d건 수집", url, len(rows))
    return rows


def collect(feed_urls, company: str, limit: int = 20, ua: str | None = None,
            fallback: str | None = None, timeout: int = 25):
    """RSS 피드들을 읽어 행 목록을 돌려줍니다(중복 제거 전)."""
    rows = []
    if not feed_urls:
        return rows
    for url in feed_urls:
        try:
            feed = feedparser.parse(url, agent=ua or DEFAULT_UA)
        except Exception as exc:  # noqa: BLE001
            log.warning("RSS 요청 실패 %s: %s", url, exc)
            feed = None

        status = getattr(feed, "status", None) if feed is not None else None
        entries = (getattr(feed, "entries", []) or []) if feed is not None else []

        if status and status != 200:
            log.warning("%s → HTTP %s", url, status)
            if fallback == "rss2json":
                rows += _via_rss2json(url, company, limit, timeout, ua)
            else:
                log.warning("%s → 피드 건너뜀", url)
            continue
        if not entries:
            log.warning("%s → 항목 0건 (건너뜀)", url)
            continue

        for entry in entries[:limit]:
            link = (entry.get("link") or "").strip()
            title = (entry.get("title") or "").strip()
            if not link or not title:
                continue
            rows.append(_row(company, title, link,
                             entry.get("summary") or entry.get("description") or "",
                             entry.get("published") or entry.get("updated") or "", url))
        log.info("%s → %d건 수집", url, min(len(entries), limit))
    return rows
