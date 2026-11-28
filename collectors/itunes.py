"""iOS 앱스토어 릴리즈 트래커 — iTunes Lookup API (키 불필요, 무료).

버전 문자열이 아니라 currentVersionReleaseDate 로 비교하고,
직전 상태(data/itunes_state.json)와 비교해 스크린샷 교체·용량 급변(±10%)·평점 변화(±0.05)도 감지합니다.
"""

from __future__ import annotations

import hashlib
import logging

from lib.fetch import get

log = logging.getLogger(__name__)

LOOKUP_URL = "https://itunes.apple.com/lookup"


def _fmt_mb(size_bytes) -> str:
    try:
        mb = int(size_bytes) / (1024 * 1024)
        return f"{mb:.0f}MB"
    except (TypeError, ValueError):
        return ""


def _shots_hash(urls: list[str] | None) -> str:
    joined = "|".join(urls or [])
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:12] if joined else ""


def _delta_notes(prev: dict | None, cur: dict) -> tuple[list[str], bool]:
    """직전 상태 대비 변화 요약 문구 목록과 스크린샷 변경 여부를 반환합니다."""
    if not prev:
        return [], False
    notes: list[str] = []
    shots_changed = bool(cur["shots_hash"] and prev.get("shots_hash") and cur["shots_hash"] != prev.get("shots_hash"))
    if shots_changed:
        notes.append("스크린샷 교체 감지")

    try:
        prev_b, cur_b = int(prev.get("bytes") or 0), int(cur.get("bytes") or 0)
        if prev_b > 0 and cur_b > 0:
            pct = (cur_b - prev_b) / prev_b * 100
            if abs(pct) >= 10.0:
                notes.append(f"용량 급변 {pct:+.1f}%")
    except (TypeError, ValueError):
        pass

    try:
        prev_r, cur_r = float(prev.get("rating") or 0), float(cur.get("rating") or 0)
        if prev_r > 0 and cur_r > 0 and abs(cur_r - prev_r) >= 0.05:
            notes.append(f"평점 변화 {prev_r:.2f}→{cur_r:.2f}")
    except (TypeError, ValueError):
        pass

    return notes, shots_changed


def collect(apps, country: str = "kr", timeout: int = 25, retries: int = 3,
            ua: str | None = None, prev_state: dict | None = None,
            next_state: dict | None = None):
    """apps: [{"key","name","itunes_id"}] → 릴리즈(+스토어 자산 변경) 행 목록."""
    apps = [a for a in apps if a.get("itunes_id")]
    if not apps:
        return []
    ids = ",".join(str(a["itunes_id"]) for a in apps)
    resp = get(LOOKUP_URL, params={"id": ids, "country": country},
               timeout=timeout, retries=retries, ua=ua)
    results = resp.json().get("results", [])
    by_id = {str(x.get("trackId")): x for x in results}

    rows = []
    for app in apps:
        item = by_id.get(str(app["itunes_id"]))
        if not item:
            log.warning("iTunes Lookup 에서 앱을 찾지 못했습니다: %s (%s)", app.get("name"), app["itunes_id"])
            continue
        version = (item.get("version") or "").strip()
        ver_plain = version[1:] if version[:1] in ("v", "V") else version   # 'v3.87.0' → '3.87.0'
        app_name = item.get("trackName") or app.get("name") or app["key"]
        company = app.get("name") or app["key"]
        title = app_name if (ver_plain and f"v{ver_plain}" in app_name) else f"{app_name} v{ver_plain}".strip()

        shots = item.get("screenshotUrls") or []
        cur_state = {
            "version": ver_plain,
            "release_date": item.get("currentVersionReleaseDate") or "",
            "bytes": item.get("fileSizeBytes"),
            "shots_hash": _shots_hash(shots),
            "shots_count": len(shots),
            "rating": item.get("averageUserRating"),
            "rating_count": item.get("userRatingCount"),
            "min_os": item.get("minimumOsVersion"),
        }
        prev = (prev_state or {}).get(app["key"])
        deltas, shots_changed = _delta_notes(prev, cur_state)
        if next_state is not None:
            next_state[app["key"]] = cur_state

        meta_bits = []
        mb = _fmt_mb(cur_state["bytes"])
        if mb:
            meta_bits.append(mb)
        if cur_state["rating"]:
            rc = cur_state.get("rating_count")
            rc_str = f"({int(rc):,})" if rc else ""
            meta_bits.append(f"★{float(cur_state['rating']):.2f}{rc_str}")
        if cur_state["min_os"]:
            meta_bits.append(f"iOS {cur_state['min_os']}+")
        if deltas:
            meta_bits.extend(deltas)

        prefix = f"({' · '.join(meta_bits)}) " if meta_bits else ""
        notes = (item.get("releaseNotes") or "").strip()[:750]
        rows.append({
            "uid": f"ios:{app['key']}:{ver_plain}",
            "company": company,
            "channel": "app_store",
            "kind": "release",
            "title": title,
            "summary": f"{prefix}{notes}".strip()[:800],
            "source_url": item.get("trackViewUrl") or "",
            "published_at": cur_state["release_date"],
            "meta": {
                "min_os": cur_state["min_os"],
                "bytes": cur_state["bytes"],
                "shots_hash": cur_state["shots_hash"],
                "shots": ";".join(shots)[:2000],
                "rating": cur_state["rating"],
                "rating_count": cur_state["rating_count"],
                "bundle_id": item.get("bundleId"),
                "deltas": deltas,
            },
        })

        # 버전은 그대로인데 앱스토어 스크린샷만 교체된 경우 별도 시그널 행 생성
        if shots_changed and prev and prev.get("version") == ver_plain:
            rows.append({
                "uid": f"ios-shots:{app['key']}:{cur_state['shots_hash']}",
                "company": company,
                "channel": "app_store",
                "kind": "store_asset_change",
                "title": f"{company} App Store 스크린샷 교체 (v{ver_plain})",
                "summary": f"버전 유지 상태에서 스토어 썸네일 {len(shots)}장 구성 변경 (온보딩/가치제안 리뉴얼 신호)",
                "source_url": item.get("trackViewUrl") or "",
                "published_at": cur_state["release_date"],
                "meta": {"shots_hash": cur_state["shots_hash"], "shots": ";".join(shots)[:2000]},
            })

    log.info("iTunes Lookup → %d행 (%d앱 조회)", len(rows), len(apps))
    return rows
