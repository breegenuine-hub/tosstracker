"""텍스트 정리 유틸."""

from __future__ import annotations

import html
import re


def strip_html(value: str, limit: int = 500) -> str:
    """HTML 태그·엔티티를 걷어내고 한 줄로 정리해 limit 자로 자릅니다."""
    if not value:
        return ""
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", value, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def one_line(value: str, limit: int = 300) -> str:
    return re.sub(r"\s+", " ", (value or "")).strip()[:limit]
