"""R5: 4사 채용공고(JD) 병목·투자 우선순위 키워드 펄스 수집기 (API 키 불필요, 무료).

공개 채용 엔드포인트:
- 토스: https://api-public.toss.im/api/v3/ipd-eggnog/career/jobs
- 배민(우아한형제들): https://career.woowahan.com/w1/recruits?size=100
- 쿠팡: https://boards-api.greenhouse.io/v1/boards/coupang/jobs
- 컬리: https://recruit.kurly.com/ (__NEXT_DATA__ -> openings)
"""

from __future__ import annotations

import datetime
import json
import logging
import re

from lib.fetch import get

log = logging.getLogger(__name__)

FOCUS_TERMS = (
    "데이터", "data", "분석", "analyst", "analytics", "그로스", "growth",
    "프로덕트", "product", "pm", "po", "실험", "a/b", "추천", "개인화",
    "ai", "ml", "machine learning", "llm", "전략", "가격", "pricing",
    "crm", "구독", "리텐션", "광고", "ads", "검색", "search",
)

THEME_KEYWORDS = {
    "AI/ML/추천": ("ai", "ml", "llm", "machine learning", "추천", "개인화", "검색", "search", "모델"),
    "데이터/분석/실험": ("데이터", "data", "분석", "analyst", "analytics", "bi", "실험", "a/b"),
    "그로스/CRM/구독": ("그로스", "growth", "crm", "리텐션", "구독", "멤버십", "마케팅", "marketing"),
    "결제/핀테크": ("결제", "페이", "pay", "금융", "정산", "여신", "증권", "뱅크", "카드", "fds"),
    "커머스/가격/광고": ("커머스", "쇼핑", "b마트", "가격", "pricing", "광고", "ads", "셀러", "물류", "배달"),
    "글로벌/신사업": ("글로벌", "global", "해외", "일본", "대만", "북미", "신사업"),
}


def _today_kst() -> str:
    kst = datetime.timezone(datetime.timedelta(hours=9))
    return datetime.datetime.now(kst).strftime("%Y-%m-%d")


def _fetch_toss(timeout: int, retries: int, ua: str | None) -> tuple[list[dict], str]:
    url = "https://api-public.toss.im/api/v3/ipd-eggnog/career/jobs"
    data = get(url, timeout=timeout, retries=retries, ua=ua).json()
    jobs = []
    for item in data.get("success") or []:
        title = (item.get("title") or "").strip()
        if not title:
            continue
        jobs.append({
            "id": str(item.get("id") or title),
            "title": title,
            "url": item.get("absolute_url") or "https://toss.im/career/jobs",
        })
    return jobs, "https://toss.im/career/jobs"


def _fetch_baemin(timeout: int, retries: int, ua: str | None) -> tuple[list[dict], str]:
    url = "https://career.woowahan.com/w1/recruits?size=100"
    data = get(url, timeout=timeout, retries=retries, ua=ua).json()
    jobs = []
    for item in (data.get("data") or {}).get("list") or []:
        title = (item.get("recruitName") or "").strip()
        if not title:
            continue
        num = item.get("recruitNumber") or item.get("recruitSeq") or title
        jobs.append({
            "id": str(num),
            "title": title,
            "url": f"https://career.woowahan.com/recruitment/{num}/detail",
        })
    return jobs, "https://career.woowahan.com/"


def _fetch_coupang(timeout: int, retries: int, ua: str | None) -> tuple[list[dict], str]:
    url = "https://boards-api.greenhouse.io/v1/boards/coupang/jobs"
    data = get(url, timeout=timeout, retries=retries, ua=ua).json()
    jobs = []
    for item in data.get("jobs") or []:
        title = (item.get("title") or "").strip()
        if not title:
            continue
        jobs.append({
            "id": str(item.get("id") or title),
            "title": title,
            "url": item.get("absolute_url") or "https://www.coupang.jobs/kr/jobs/",
        })
    return jobs, "https://www.coupang.jobs/kr/jobs/"


def _fetch_kurly(timeout: int, retries: int, ua: str | None) -> tuple[list[dict], str]:
    url = "https://recruit.kurly.com/"
    html = get(url, timeout=timeout, retries=retries, ua=ua).text
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return [], url
    nd = json.loads(m.group(1))
    queries = ((nd.get("props") or {}).get("pageProps") or {}).get("dehydratedState", {}).get("queries") or []
    jobs = []
    for q in queries:
        if q.get("queryKey") == ["openings"]:
            for item in (q.get("state") or {}).get("data") or []:
                title = (item.get("title") or "").strip()
                if not title:
                    continue
                oid = item.get("openingId") or title
                jobs.append({
                    "id": str(oid),
                    "title": title,
                    "url": f"https://recruit.kurly.com/o/{oid}",
                })
            break
    return jobs, url


FETCHERS = {
    "toss": _fetch_toss,
    "baemin": _fetch_baemin,
    "coupang": _fetch_coupang,
    "kurly": _fetch_kurly,
}


def summarize_jobs(jobs: list[dict], prev_ids: set[str] | None = None) -> dict:
    total = len(jobs)
    focus = []
    theme_counts: dict[str, int] = {}
    for job in jobs:
        low = job["title"].lower()
        if any(t in low for t in FOCUS_TERMS):
            focus.append(job)
        for label, terms in THEME_KEYWORDS.items():
            if any(t in low for t in terms):
                theme_counts[label] = theme_counts.get(label, 0) + 1
    theme_counts = dict(sorted(theme_counts.items(), key=lambda kv: -kv[1]))
    new_focus = [j for j in focus if prev_ids is not None and j["id"] not in prev_ids]
    return {
        "total": total,
        "focus_count": len(focus),
        "theme_counts": theme_counts,
        "sample_titles": [j["title"] for j in focus[:4]],
        "new_focus_titles": [j["title"] for j in new_focus[:4]],
        "new_focus_count": len(new_focus),
        "focus_ids": sorted(j["id"] for j in focus),
    }


def collect(companies, timeout: int = 25, retries: int = 3, ua: str | None = None,
            prev_state: dict | None = None, next_state: dict | None = None) -> list[dict]:
    """4사 공개 채용공고를 조회해 투자 우선순위·신규 핵심 직군 펄스를 반환합니다."""
    today = _today_kst()
    rows = []
    for company in companies or []:
        source = company.get("career_source") or company.get("key")
        fetcher = FETCHERS.get(source)
        if not fetcher:
            continue
        try:
            jobs, board_url = fetcher(timeout=timeout, retries=retries, ua=ua)
        except Exception as exc:  # noqa: BLE001
            log.warning("채용공고 수집 실패 (%s): %s", company.get("name"), exc)
            continue
        if not jobs:
            log.warning("채용공고 0건: %s", company.get("name"))
            continue

        prev_ids = None
        if prev_state and company["key"] in prev_state:
            prev_ids = set(prev_state[company["key"]].get("focus_ids") or [])
        stats = summarize_jobs(jobs, prev_ids=prev_ids)

        if next_state is not None:
            next_state[company["key"]] = {
                "date": today,
                "total": stats["total"],
                "focus_count": stats["focus_count"],
                "focus_ids": stats["focus_ids"],
            }

        top_themes = ", ".join(f"{k} {v}건" for k, v in list(stats["theme_counts"].items())[:4]) or "집계 없음"
        extra = ""
        if stats["new_focus_count"]:
            extra = f" · 신규 핵심 +{stats['new_focus_count']}건({', '.join(stats['new_focus_titles'][:2])})"
        elif stats["sample_titles"]:
            extra = f" · 주요: {', '.join(stats['sample_titles'][:3])}"

        summary = (
            f"전체 {stats['total']}건 중 데이터·프로덕트·그로스 {stats['focus_count']}건 "
            f"· 투자축: {top_themes}{extra}"
        )[:800]

        rows.append({
            "uid": f"jd:{company['key']}:{today}",
            "company": company.get("name") or company["key"],
            "channel": "career_jd",
            "kind": "jd_pulse",
            "title": f"{company.get('name') or company['key']} 채용 JD 키워드 펄스 ({today})",
            "summary": summary,
            "source_url": board_url,
            "published_at": today,
            "meta": {
                "total": stats["total"],
                "focus_count": stats["focus_count"],
                "theme_counts": stats["theme_counts"],
                "sample_titles": stats["sample_titles"],
                "new_focus_count": stats["new_focus_count"],
                "new_focus_titles": stats["new_focus_titles"],
            },
        })
    log.info("채용공고 JD → %d사 수집", len(rows))
    return rows
