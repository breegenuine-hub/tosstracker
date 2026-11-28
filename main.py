#!/usr/bin/env python3
"""토스·배민·쿠팡·컬리 실험/개편 추적기 — 진입점.

사용법
    python main.py --dry-run                        # 수집만: output/ 에 JSON·CSV 저장 (시트 쓰기 없음)
    python main.py --dry-run --only rss,itunes,reviews
    python main.py --dry-run --save-state           # 중복 제거 상태(data/seen.json)까지 갱신
    python main.py --import-android output/android_20261128  # ADB 캡처 변경 행을 시트에 병합
    python main.py                                  # Google Sheets 적재 (SHEET_ID 필요)

환경변수
    SHEET_ID, GOOGLE_SERVICE_ACCOUNT_JSON, SLACK_WEBHOOK(선택), TRACKER_USER_AGENT(선택)
"""

from __future__ import annotations

import argparse
import csv
import datetime
import email.utils
import json
import logging
import os
import pathlib
import sys

import requests
import yaml

from collectors import github_org, itunes, jobs, news, play, reviews, rss, snapshot
from lib.dedupe import load_seen, new_only, save_seen
from lib.state import load_json, save_json

HEADER = ["수집일시", "기업", "채널", "유형", "제목", "변경 요약", "추정 가설",
          "추정 KPI", "신뢰도", "원문 URL", "해시", "스냅샷 경로", "도메인"]

# 채널별 기본 신뢰도: 공식 글/채용 = 상, 스토어/리뷰/뉴스/GitHub = 중, 화면 캡처 = 하
CONFIDENCE = {"tech_blog": "상", "app_store": "상", "career_jd": "상",
              "app_reviews": "중", "play_store": "중", "news": "중",
              "github_org": "중", "web_snapshot": "하", "app_snapshot": "하"}

COLLECTORS = ("rss", "itunes", "reviews", "jobs", "github", "news", "play", "snapshot")
ITUNES_STATE_PATH = pathlib.Path("data/itunes_state.json")
JOBS_STATE_PATH = pathlib.Path("data/jobs_state.json")

log = logging.getLogger("tracker")


def now_kst() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))


def load_config(path: str = "config.yaml") -> dict:
    cfg = yaml.safe_load(pathlib.Path(path).read_text(encoding="utf-8")) or {}
    return cfg


def normalize_date_tag(published_at: str) -> str:
    """RFC 2822 / ISO-8601 날짜 문자열에서 YYYY-MM-DD만 추출합니다."""
    raw = (published_at or "").strip()
    if not raw:
        return ""
    if len(raw) >= 10 and raw[4:5] == "-" and raw[7:8] == "-":
        return raw[:10]
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is not None:
            dt = dt.astimezone(datetime.timezone(datetime.timedelta(hours=9)))
        return dt.strftime("%Y-%m-%d")
    except (TypeError, ValueError, IndexError):
        return ""


def run_collectors(cfg: dict, only: list[str], itunes_prev: dict | None = None,
                   itunes_next: dict | None = None, jobs_prev: dict | None = None,
                   jobs_next: dict | None = None) -> tuple[list[dict], dict]:
    """수집기를 순서대로 실행. 하나가 죽어도 나머지는 계속 돕니다."""
    companies = cfg.get("companies", [])
    settings = cfg.get("settings", {}) or {}
    ua = os.environ.get("TRACKER_USER_AGENT", "").strip() or settings.get("user_agent")
    timeout = settings.get("request_timeout", 25)
    retries = settings.get("retries", 3)

    rows: list[dict] = []
    stats: dict[str, dict] = {}

    def record(name: str, collected: list[dict] | None, error: str | None = None):
        stats[name] = {"rows": len(collected or []), "error": error}
        if collected:
            rows.extend(collected)

    if "rss" in only:
        collected = []
        for company in companies:
            feeds = company.get("rss") or []
            try:
                collected += rss.collect(feeds, company.get("name") or company["key"],
                                         limit=settings.get("max_items_per_feed", 20), ua=ua,
                                         fallback=company.get("rss_fallback"), timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                log.warning("RSS 수집기 오류 (%s): %s", company.get("key"), exc)
        record("rss", collected)

    if "itunes" in only:
        try:
            record("itunes", itunes.collect(
                companies, timeout=timeout, retries=retries, ua=ua,
                prev_state=itunes_prev, next_state=itunes_next))
        except Exception as exc:  # noqa: BLE001
            log.error("iTunes 수집기 오류: %s", exc)
            record("itunes", [], str(exc))

    if "reviews" in only:
        try:
            record("reviews", reviews.collect(
                companies, keywords=cfg.get("review_keywords"),
                timeout=timeout, retries=retries, ua=ua))
        except Exception as exc:  # noqa: BLE001
            log.error("리뷰 수집기 오류: %s", exc)
            record("reviews", [], str(exc))

    if "jobs" in only:
        try:
            record("jobs", jobs.collect(
                companies, timeout=timeout, retries=retries, ua=ua,
                prev_state=jobs_prev, next_state=jobs_next))
        except Exception as exc:  # noqa: BLE001
            log.error("채용공고 수집기 오류: %s", exc)
            record("jobs", [], str(exc))

    if "github" in only:
        try:
            record("github", github_org.collect(
                companies, timeout=timeout, retries=retries, ua=ua))
        except Exception as exc:  # noqa: BLE001
            log.error("GitHub 수집기 오류: %s", exc)
            record("github", [], str(exc))

    if "news" in only:
        try:
            record("news", news.collect(
                cfg.get("news_queries", []),
                per_query=settings.get("max_news_per_query", 5),
                ua=ua,
                when=settings.get("news_when", "7d")))
        except Exception as exc:  # noqa: BLE001
            log.error("뉴스 수집기 오류: %s", exc)
            record("news", [], str(exc))

    if "play" in only:
        try:
            record("play", play.collect(companies, timeout=timeout, retries=retries))
        except Exception as exc:  # noqa: BLE001
            log.error("Play 수집기 오류: %s", exc)
            record("play", [], str(exc))

    if "snapshot" in only:
        try:
            record("snapshot", snapshot.collect(
                companies,
                out_dir=settings.get("snapshot_dir", "snapshots"),
                threshold=settings.get("pixel_diff_threshold", 0.005)))
        except Exception as exc:  # noqa: BLE001
            log.error("스냅샷 수집기 오류: %s", exc)
            record("snapshot", [], str(exc))

    return rows, stats


def load_android_rows(target_path: str | pathlib.Path) -> list[dict]:
    """android_capture.py 가 만든 rows_*.json 파일(또는 폴더)을 읽어 행 목록을 반환합니다."""
    p = pathlib.Path(target_path)
    if not p.exists():
        raise FileNotFoundError(f"안드로이드 결과 경로를 찾을 수 없습니다: {p}")
    files = [p] if p.is_file() else sorted(p.rglob("rows_*.json"))
    rows: list[dict] = []
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            log.warning("안드로이드 행 파일 읽기 실패 (%s): %s", f, exc)
            continue
        if isinstance(data, list):
            rows.extend(r for r in data if isinstance(r, dict))
    return rows


def build_domain_map(cfg: dict) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for c in cfg.get("companies") or []:
        dom = (c.get("domain") or "").strip()
        if not dom:
            continue
        if c.get("name"):
            mapping[c["name"]] = dom
        if c.get("key"):
            mapping[c["key"]] = dom
    return mapping


def to_sheet_row(row: dict, collected_at: str, domain_map: dict[str, str] | None = None) -> list:
    summary = (row.get("summary") or "").strip()
    date_tag = normalize_date_tag(row.get("published_at", ""))
    if date_tag and not summary.startswith(f"[{date_tag}]"):
        summary = f"[{date_tag}] {summary}".strip()
    company = row.get("company", "")
    domain = (row.get("domain") or "").strip() or (domain_map or {}).get(company, "") or "업계"
    return [
        collected_at,
        company,
        row.get("channel", ""),
        row.get("kind", ""),
        row.get("title", ""),
        summary,
        row.get("hypothesis", ""),
        row.get("kpi", ""),
        row.get("confidence") or CONFIDENCE.get(row.get("channel", ""), "중"),
        row.get("source_url", ""),
        row.get("uid", ""),
        row.get("png", ""),
        domain,
    ]


def write_outputs(out_dir: pathlib.Path, stamp: str, rows: list[dict], sheet_rows: list[list],
                  stats: dict, total: int) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"items_{stamp}.json"
    csv_path = out_dir / f"items_{stamp}.csv"
    summary_path = out_dir / f"summary_{stamp}.json"

    json_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(HEADER)
        writer.writerows(sheet_rows)
    summary_path.write_text(json.dumps({
        "collected_at": stamp,
        "total_rows": total,
        "new_rows": len(sheet_rows),
        "collectors": stats,
        "by_channel": _count_by(rows, "channel"),
        "by_company": _count_by(rows, "company"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return json_path, csv_path, summary_path


def _count_by(rows: list[dict], key: str) -> dict:
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.get(key, "?")] = counts.get(row.get(key, "?"), 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def notify(text: str) -> None:
    webhook = os.environ.get("SLACK_WEBHOOK", "").strip()
    if not webhook:
        return
    try:
        requests.post(webhook, json={"text": text}, timeout=10)
    except requests.RequestException as exc:
        log.warning("Slack 알림 실패: %s", exc)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="토스·배민·쿠팡·컬리 추적기")
    parser.add_argument("--dry-run", action="store_true", help="수집만 하고 시트에는 쓰지 않음")
    parser.add_argument("--only", default="", help=f"수집기 선택: {','.join(COLLECTORS)}")
    parser.add_argument("--import-android", default="", metavar="PATH",
                        help="android_capture.py 의 rows_*.json 파일 또는 날짜 폴더를 시트에 병합")
    parser.add_argument("--save-state", action="store_true", help="dry-run 에서도 data/seen.json 등 상태 갱신")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--out", default="", help="dry-run 결과 저장 폴더(기본: config settings.output_dir)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")

    cfg = load_config(args.config)
    settings = cfg.get("settings", {}) or {}
    started = now_kst()
    stamp = started.strftime("%Y%m%d-%H%M%S")
    collected_at = started.strftime("%Y-%m-%d %H:%M")

    itunes_prev = load_json(ITUNES_STATE_PATH, default={})
    itunes_next = dict(itunes_prev)
    jobs_prev = load_json(JOBS_STATE_PATH, default={})
    jobs_next = dict(jobs_prev)
    ran_itunes = False
    ran_jobs = False

    if args.import_android:
        try:
            rows = load_android_rows(args.import_android)
        except FileNotFoundError as exc:
            log.error("%s", exc)
            return 1
        stats = {"android_import": {"rows": len(rows), "error": None}}
    else:
        selected = [c.strip() for c in args.only.split(",") if c.strip()] or list(COLLECTORS)
        unknown = [c for c in selected if c not in COLLECTORS]
        if unknown:
            parser.error(f"알 수 없는 수집기: {', '.join(unknown)}")
        ran_itunes = "itunes" in selected
        ran_jobs = "jobs" in selected
        rows, stats = run_collectors(
            cfg, selected,
            itunes_prev=itunes_prev, itunes_next=itunes_next,
            jobs_prev=jobs_prev, jobs_next=jobs_next)

    domain_map = build_domain_map(cfg)
    seen = load_seen()
    fresh = new_only(rows, seen)
    sheet_rows = [to_sheet_row(row, collected_at, domain_map=domain_map) for row in fresh]

    print(f"수집 {len(rows)}건 / 신규 {len(fresh)}건 (중복 {len(rows) - len(fresh)}건)")
    for name, stat in stats.items():
        suffix = f" · 오류: {stat['error'][:80]}" if stat["error"] else ""
        print(f"  - {name:14s} {stat['rows']:3d}건{suffix}")
    print(f"  채널별: {_count_by(rows, 'channel')}")

    if args.dry_run:
        out_dir = pathlib.Path(args.out or settings.get("output_dir", "output"))
        json_path, csv_path, summary_path = write_outputs(out_dir, stamp, fresh, sheet_rows, stats, len(rows))
        print(f"저장: {json_path} ({len(fresh)}건)")
        print(f"저장: {csv_path}")
        print(f"저장: {summary_path}")
        if args.save_state:
            save_seen(seen)
            if ran_itunes:
                save_json(itunes_next, ITUNES_STATE_PATH)
            if ran_jobs:
                save_json(jobs_next, JOBS_STATE_PATH)
            print("상태 갱신: data/seen.json"
                  + (" + data/itunes_state.json" if ran_itunes else "")
                  + (" + data/jobs_state.json" if ran_jobs else ""))
        return 0

    sheet_id = os.environ.get("SHEET_ID", "").strip()
    if not sheet_id:
        log.error("SHEET_ID 가 없습니다. --dry-run 으로 먼저 확인하거나 GitHub Secrets 를 설정하세요.")
        notify("[tracker] 실패: SHEET_ID 없음 (시트 적재 불가)")
        return 1

    from lib.sheets import SheetsConfigError, append_rows

    try:
        written = append_rows(sheet_id, "raw_수집로그", sheet_rows, HEADER)
    except SheetsConfigError as exc:
        log.error("시트 설정 오류: %s", exc)
        notify(f"[tracker] 실패: 시트 설정 오류 — {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        log.error("시트 적재 실패: %s", exc)
        notify(f"[tracker] 실패: 시트 적재 오류 — {str(exc)[:200]}")
        return 1

    save_seen(seen)          # 적재 성공 뒤에만 상태 갱신
    if ran_itunes:
        save_json(itunes_next, ITUNES_STATE_PATH)
    if ran_jobs:
        save_json(jobs_next, JOBS_STATE_PATH)
    failures = sum(1 for s in stats.values() if s["error"])
    notify(f"[tracker] 수집 {len(rows)}건 / 신규 {written}건 / 실패 수집기 {failures}")
    print(f"적재 {written}건 → raw_수집로그")
    return 0


if __name__ == "__main__":
    sys.exit(main())
