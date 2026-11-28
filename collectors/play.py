"""Google Play 릴리즈 노트 추출 — 정적 HTML 파싱(취약, 실패 허용).

공식 API 가 없어 "새로운 기능" 블록을 읽습니다. 오늘은 되지만 내일 깨질 수 있는
방법으로 취급하고, 실패하면 그 앱만 건너뜁니다.
"""

from __future__ import annotations

import hashlib
import logging
import re

from lib.fetch import get

log = logging.getLogger(__name__)

BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
# 노트 뒤에 붙는 화면 잡음 — 여기서 잘라냅니다.
SENTINELS = ("flag 부적절한", "부적절한 앱으로 신고", "자세히 알아보기", "스크린샷", "데이터 보안")


def _clean_note(segment: str, limit: int = 600) -> str:
    text = re.sub(r"<[^>]+>", " ", segment)
    text = re.sub(r"&quot;", '"', text)
    text = re.sub(r"&#39;", "'", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^새로운 기능\s*[·:]?\s*", "", text)
    for marker in SENTINELS:
        pos = text.find(marker)
        if pos > 0:
            text = text[:pos]
    return text.strip()[:limit]


def release_notes(pkg: str, timeout: int = 25, retries: int = 3, ua: str | None = None):
    """패키지의 '새로운 기능' 텍스트. 없거나 실패하면 None."""
    url = f"https://play.google.com/store/apps/details?id={pkg}&hl=ko&gl=KR"
    try:
        resp = get(url, headers={"User-Agent": ua or BROWSER_UA}, timeout=timeout, retries=retries)
    except Exception as exc:  # noqa: BLE001
        log.warning("Play 스토어 요청 실패 %s: %s", pkg, exc)
        return None
    if resp.status_code != 200:
        return None
    html = resp.text
    idx = html.find("새로운 기능")
    if idx < 0:
        log.warning("Play 스토어에서 '새로운 기능' 블록을 찾지 못했습니다: %s", pkg)
        return None
    return _clean_note(html[idx:idx + 1500])


def collect(companies, timeout: int = 25, retries: int = 3, ua: str | None = None):
    """companies: config 의 companies 목록 → 릴리즈 노트 행."""
    rows = []
    for company in companies:
        pkg = company.get("play_id")
        if not pkg:
            continue
        note = release_notes(pkg, timeout=timeout, retries=retries, ua=ua)
        if not note:
            continue
        digest = hashlib.sha1(note.encode("utf-8")).hexdigest()[:12]
        rows.append({
            "uid": f"play:{company['key']}:{digest}",
            "company": company.get("name") or company["key"],
            "channel": "play_store",
            "kind": "release",
            "title": f"{company.get('name')} Play 릴리즈 노트",
            "summary": note,
            "source_url": f"https://play.google.com/store/apps/details?id={pkg}&hl=ko&gl=KR",
            "published_at": "",
            "meta": {"package": pkg},
        })
    log.info("Play 릴리즈 노트 → %d/%d 앱 수집", len(rows), sum(1 for c in companies if c.get("play_id")))
    return rows
