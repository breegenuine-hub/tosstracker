"""웹 UI·프로모션 스냅샷 + diff.

Playwright 가 필요합니다(없으면 수집을 건너뜁니다):
    pip install playwright && python -m playwright install --with-deps chromium

고정 조건(뷰포트·UA·타임존·로케일)이 흔들리면 diff 가 전부 노이즈가 됩니다.
"""

from __future__ import annotations

import datetime
import logging
import pathlib
import re

from lib.diff import compare, text_hash

log = logging.getLogger(__name__)

VIEWPORT = {"width": 390, "height": 844}          # iPhone 14 기준
MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1")
KEEP = 10                                          # 페이지당 보관 스냅샷 수


def _slug(url: str) -> str:
    host = re.sub(r"^https?://", "", url).split("/")[0]
    return re.sub(r"[^a-z0-9]+", "-", host.lower()).strip("-") or "page"


def shoot(url: str, out_dir, tag: str, timeout_ms: int = 45000):
    """한 페이지를 캡처해 {"png","text","text_hash","stamp"} 를 돌려줍니다."""
    from playwright.sync_api import sync_playwright  # 지연 import

    target = pathlib.Path(out_dir) / tag
    target.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).strftime("%Y%m%d-%H%M")
    png = target / f"{stamp}.png"

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-blink-features=AutomationControlled"])
        ctx = browser.new_context(viewport=VIEWPORT, device_scale_factor=2,
                                  user_agent=MOBILE_UA, locale="ko-KR",
                                  timezone_id="Asia/Seoul")
        page = ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        page.wait_for_timeout(3500)                # 이미지·배너 로딩 대기
        for selector in ["#onetrust-accept-btn-handler", "button:has-text('닫기')",
                         "[aria-label='닫기']", "button:has-text('오늘 그만 보기')"]:
            try:
                locator = page.locator(selector).first
                if locator.is_visible(timeout=800):
                    locator.click(timeout=800)
            except Exception:  # noqa: BLE001
                pass
        page.screenshot(path=str(png), full_page=True)
        text = page.inner_text("body")
        browser.close()

    norm = re.sub(r"\s+", " ", text).strip()
    (target / f"{stamp}.txt").write_text(norm, encoding="utf-8")
    for old in sorted(target.glob("*.png"))[:-KEEP]:
        old.unlink(missing_ok=True)
    for old in sorted(target.glob("*.txt"))[:-KEEP]:
        old.unlink(missing_ok=True)
    return {"png": png, "text": norm, "text_hash": text_hash(norm), "stamp": stamp}


def _previous(target: pathlib.Path, current_stamp: str):
    pngs = [p for p in sorted(target.glob("*.png")) if p.stem != current_stamp]
    if not pngs:
        return None, None
    prev_png = pngs[-1]
    prev_txt = prev_png.with_suffix(".txt")
    text = prev_txt.read_text(encoding="utf-8") if prev_txt.exists() else None
    return prev_png, text


def collect(companies, out_dir="snapshots", threshold: float = 0.005, timeout_ms: int = 45000):
    """변경이 감지된 페이지만 행으로 돌려줍니다(첫 캡처는 기준점이라 행 없음)."""
    try:
        import playwright  # noqa: F401
    except ImportError:
        log.warning("Playwright 미설치 → 웹 스냅샷 건너뜀 (pip install playwright 후 브라우저 설치 필요)")
        return []

    rows = []
    for company in companies:
        for url in company.get("web", []) or []:
            tag = f"{company['key']}-{_slug(url)}"
            target = pathlib.Path(out_dir) / tag
            try:
                shot = shoot(url, out_dir, tag, timeout_ms=timeout_ms)
            except Exception as exc:  # noqa: BLE001
                log.warning("스냅샷 실패 %s: %s", url, exc)
                continue
            prev_png, prev_text = _previous(target, shot["stamp"])
            if prev_png is None:
                log.info("기준 스냅샷 저장 %s (%s)", url, shot["png"])
                continue
            result = compare(prev_png, shot["png"], prev_text, shot["text"], threshold=threshold)
            if not result["changed"]:
                continue
            rows.append({
                "uid": f"web:{tag}:{shot['stamp']}",
                "company": company.get("name") or company["key"],
                "channel": "web_snapshot",
                "kind": "ui_change",
                "title": f"{company.get('name')} 화면 변경",
                "summary": (f"픽셀 변화 {result['pixel_ratio'] * 100:.2f}%"
                            + (", DOM 텍스트 변경" if result["text_changed"] else "")),
                "source_url": url,
                "published_at": "",
                "meta": {"pixel_ratio": round(result["pixel_ratio"], 5),
                         "text_changed": result["text_changed"]},
                "png": str(shot["png"]),
            })
    log.info("웹 스냅샷 → 변경 %d건", len(rows))
    return rows
