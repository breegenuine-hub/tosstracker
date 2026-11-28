"""R15: 4사 공식 GitHub 조직의 최근 공개 저장소 활동 수집기 (무료 공개 API).

최근 14일 내 푸시/신규 생성된 공개 저장소만 추려 신규 SDK·기술 스택 변화 신호를 포착합니다.
GitHub Actions 에서는 GITHUB_TOKEN 환경변수가 있으면 자동으로 Bearer 인증을 사용해 레이트리밋을 넉넉히 확보합니다.
"""

from __future__ import annotations

import datetime
import logging
import os

from lib.fetch import get

log = logging.getLogger(__name__)

ORG_REPOS_URL = "https://api.github.com/orgs/{org}/repos"


def _parse_iso_utc(raw: str) -> datetime.datetime | None:
    if not raw:
        return None
    try:
        return datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def collect(companies, lookback_days: int = 14, per_org: int = 3,
            timeout: int = 25, retries: int = 2, ua: str | None = None) -> list[dict]:
    """최근 lookback_days 일 내 업데이트된 공식 GitHub 저장소를 반환합니다."""
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=lookback_days)
    rows = []

    for company in companies or []:
        org = (company.get("github_org") or "").strip()
        if not org:
            continue
        url = ORG_REPOS_URL.format(org=org)
        try:
            resp = get(url, params={"sort": "pushed", "per_page": 10},
                       headers=headers, timeout=timeout, retries=retries, ua=ua)
            repos = resp.json()
        except Exception as exc:  # noqa: BLE001
            log.warning("GitHub 수집 실패 (%s/%s): %s", company.get("name"), org, exc)
            continue
        if not isinstance(repos, list):
            continue

        picked = 0
        for repo in repos:
            if repo.get("archived") or repo.get("fork"):
                continue
            pushed_at = repo.get("pushed_at") or ""
            dt = _parse_iso_utc(pushed_at)
            if not dt or dt < cutoff:
                continue
            name = repo.get("name") or ""
            pushed_day = pushed_at[:10]
            lang = repo.get("language") or "기타"
            stars = repo.get("stargazers_count") or 0
            desc = (repo.get("description") or "").strip()[:240]
            summary = f"({lang} · ★{stars:,}) {desc or '설명 없음'}"
            rows.append({
                "uid": f"gh:{company['key']}:{name}:{pushed_day}",
                "company": company.get("name") or company["key"],
                "channel": "github_org",
                "kind": "oss_activity",
                "title": f"{company.get('name') or company['key']} GitHub 활동: {org}/{name}",
                "summary": summary,
                "source_url": repo.get("html_url") or f"https://github.com/{org}/{name}",
                "published_at": pushed_day,
                "meta": {"org": org, "repo": name, "language": lang, "stars": stars, "pushed_at": pushed_at},
            })
            picked += 1
            if picked >= per_org:
                break

    log.info("GitHub 활동 → %d건 수집", len(rows))
    return rows
