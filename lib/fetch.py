"""HTTP helper: 공통 User-Agent + 403/429/5xx 재시도(1s → 4s → 12s)."""

from __future__ import annotations

import logging
import os
import time

import requests

log = logging.getLogger(__name__)

DEFAULT_UA = (os.environ.get("TRACKER_USER_AGENT", "").strip()
              or "TossTracker/1.0 (+personal research)")
RETRY_DELAYS = (1, 4, 12)


def get(url, params=None, headers=None, timeout=25, retries=3, ua=None, session=None):
    """GET 요청. 실패하면 재시도 후 마지막 예외를 그대로 올립니다."""
    hdrs = {"User-Agent": ua or DEFAULT_UA, "Accept-Language": "ko-KR,ko;q=0.9"}
    if headers:
        hdrs.update(headers)
    sess = session or requests
    last_exc = None
    for attempt in range(max(1, retries)):
        try:
            resp = sess.get(url, params=params, headers=hdrs, timeout=timeout)
            if resp.status_code in (403, 429) or resp.status_code >= 500:
                last_exc = requests.HTTPError(f"HTTP {resp.status_code}", response=resp)
                log.warning("HTTP %s %s (시도 %d/%d)", resp.status_code, url, attempt + 1, retries)
            else:
                resp.raise_for_status()
                return resp
        except requests.RequestException as exc:  # noqa: PERF203
            last_exc = exc
            log.warning("요청 실패 %s: %s (시도 %d/%d)", url, exc, attempt + 1, retries)
        if attempt < retries - 1:
            time.sleep(RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)])
    raise last_exc if last_exc else RuntimeError(f"요청 실패: {url}")
