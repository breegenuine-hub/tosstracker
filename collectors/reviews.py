"""R7: Google Play 한국 최신 리뷰 키워드·저평점 추이 수집기 (API 키 불필요, 무료).

업데이트 전후 7일 가드레일(불만·오류·결제·배달비·해지·UI) 변화를 정량 추적합니다.
`google-play-scraper` 로 각 앱의 최신 리뷰 50건(별점·버전·날짜·본문)을 수집해
1~2점 저평점 비중과 가드레일 키워드 비율을 계산합니다.
"""

from __future__ import annotations

import datetime
import logging

log = logging.getLogger(__name__)

DEFAULT_KEYWORDS = {
    "오류/버그": ("오류", "에러", "먹통", "튕김", "안됨", "안되", "버그", "로딩", "멈춤", "접속"),
    "결제/정산": ("결제", "카드", "계좌", "송금", "승인", "이체"),
    "배달비/수수료": ("배달비", "배달료", "수수료", "가격", "비싸", "최소주문"),
    "구독/해지": ("해지", "탈퇴", "클럽", "와우", "구독", "환불", "취소"),
    "UI/개편": ("업데이트", "개편", "불편", "바뀌", "화면", "디자인", "버튼", "광고"),
    "로그인/인증": ("로그인", "인증", "비밀번호", "본인확인"),
}


def _today_kst() -> str:
    kst = datetime.timezone(datetime.timedelta(hours=9))
    return datetime.datetime.now(kst).strftime("%Y-%m-%d")


def _fetch_play_reviews(pkg: str, count: int = 50, lang: str = "ko", country: str = "kr") -> list[dict]:
    from google_play_scraper import Sort, reviews as gp_reviews

    result, _ = gp_reviews(pkg, lang=lang, country=country, sort=Sort.NEWEST, count=count)
    cleaned = []
    for item in result or []:
        score = item.get("score")
        if score is None:
            continue
        at = item.get("at")
        updated = at.strftime("%Y-%m-%d") if isinstance(at, datetime.datetime) else str(at or "")[:10]
        cleaned.append({
            "rating": int(score),
            "title": "",
            "content": (item.get("content") or "").strip(),
            "version": (item.get("reviewCreatedVersion") or item.get("appVersion") or "").strip(),
            "updated": updated,
        })
    return cleaned


def summarize_reviews(reviews: list[dict], keywords: dict[str, tuple[str, ...]] | None = None) -> dict:
    kw_map = keywords or DEFAULT_KEYWORDS
    total = len(reviews)
    if total == 0:
        return {"count": 0, "avg_rating": 0.0, "low_count": 0, "low_ratio": 0.0,
                "keyword_counts": {}, "keyword_ratios": {}}
    avg_rating = sum(r["rating"] for r in reviews) / total
    low_count = sum(1 for r in reviews if r["rating"] <= 2)
    kw_counts: dict[str, int] = {}
    for label, terms in kw_map.items():
        hits = 0
        for r in reviews:
            blob = f"{r.get('title', '')} {r.get('content', '')}"
            if any(t in blob for t in terms):
                hits += 1
        if hits:
            kw_counts[label] = hits
    kw_counts = dict(sorted(kw_counts.items(), key=lambda kv: -kv[1]))
    kw_ratios = {k: round(v / total * 100, 1) for k, v in kw_counts.items()}
    return {
        "count": total,
        "avg_rating": round(avg_rating, 2),
        "low_count": low_count,
        "low_ratio": round(low_count / total * 100, 1),
        "keyword_counts": kw_counts,
        "keyword_ratios": kw_ratios,
    }


def collect(apps, country: str = "kr", keywords: dict | None = None,
            count: int = 50, timeout: int = 25, retries: int = 3, ua: str | None = None) -> list[dict]:
    """앱별 최근 Play 스토어 리뷰의 저평점 비중·가드레일 키워드 펄스를 수집합니다."""
    del timeout, retries, ua  # 인터페이스 일관성 유지
    try:
        import google_play_scraper  # noqa: F401
    except ImportError:
        log.warning("google-play-scraper 미설치 → 리뷰 수집 건너뜀 (pip install google-play-scraper)")
        return []

    today = _today_kst()
    rows = []
    for app in apps or []:
        pkg = app.get("play_id")
        if not pkg:
            continue
        try:
            items = _fetch_play_reviews(pkg, count=count, lang="ko", country=country)
        except Exception as exc:  # noqa: BLE001
            log.warning("Play 리뷰 수집 실패 (%s): %s", app.get("name"), exc)
            continue
        if not items:
            log.info("Play 리뷰 0건: %s", app.get("name"))
            continue

        stats = summarize_reviews(items, keywords=keywords)
        top_kw = ", ".join(f"{k} {v}%" for k, v in list(stats["keyword_ratios"].items())[:4]) or "특이 키워드 없음"
        versions = sorted({r["version"] for r in items if r["version"]}, reverse=True)[:3]
        ver_str = f" · 버전 {','.join(versions)}" if versions else ""
        summary = (
            f"최근 {stats['count']}건 · 평균 ★{stats['avg_rating']:.2f} "
            f"· 1~2점 {stats['low_ratio']}%{ver_str} · 키워드: {top_kw}"
        )
        rows.append({
            "uid": f"reviews:{app['key']}:{today}",
            "company": app.get("name") or app["key"],
            "channel": "app_reviews",
            "kind": "review_pulse",
            "title": f"{app.get('name') or app['key']} Play 리뷰 키워드 펄스 ({today})",
            "summary": summary,
            "source_url": f"https://play.google.com/store/apps/details?id={pkg}&hl=ko&gl=KR",
            "published_at": today,
            "meta": {
                **stats,
                "versions": versions,
                "latest_review_at": items[0].get("updated", ""),
            },
        })
    log.info("Play 리뷰 → %d/%d 앱 수집", len(rows), sum(1 for a in (apps or []) if a.get("play_id")))
    return rows
