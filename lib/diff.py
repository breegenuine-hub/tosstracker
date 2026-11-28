"""스냅샷 비교: 픽셀 변화율 + DOM 텍스트 해시."""

from __future__ import annotations

import hashlib
import logging
import pathlib
import re

log = logging.getLogger(__name__)


def text_hash(text: str) -> str:
    """공백을 정규화한 텍스트의 짧은 해시."""
    norm = re.sub(r"\s+", " ", (text or "")).strip()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def pixel_change_ratio(a_path, b_path, threshold: int = 12) -> float:
    """두 PNG 의 밝기 차이가 threshold 를 넘는 픽셀 비율(0~1).

    크기가 다르면 작은 쪽에 맞춰 잘라 비교합니다.
    """
    import numpy as np
    from PIL import Image

    a = np.asarray(Image.open(a_path).convert("L"), dtype=np.int16)
    b = np.asarray(Image.open(b_path).convert("L"), dtype=np.int16)
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    if h == 0 or w == 0:
        return 0.0
    a, b = a[:h, :w], b[:h, :w]
    changed = np.abs(a - b) > threshold
    return float(changed.mean())


def compare(prev_png, cur_png, prev_text: str | None = None,
            cur_text: str | None = None, threshold: float = 0.005) -> dict:
    """이전/현재 스냅샷 비교 결과.

    반환: {"pixel_ratio": float, "text_changed": bool, "changed": bool}
    """
    result = {"pixel_ratio": 0.0, "text_changed": False, "changed": False}
    try:
        result["pixel_ratio"] = pixel_change_ratio(prev_png, cur_png)
    except Exception as exc:  # Pillow 미설치, 파일 손상 등
        log.warning("픽셀 비교 실패 %s vs %s: %s", prev_png, cur_png, exc)
    if prev_text is not None and cur_text is not None:
        result["text_changed"] = text_hash(prev_text) != text_hash(cur_text)
    result["changed"] = result["pixel_ratio"] >= threshold or result["text_changed"]
    return result


def latest_two(directory) -> tuple[pathlib.Path | None, pathlib.Path | None]:
    """디렉터리에서 가장 최근 PNG 2장(직전, 현재)을 돌려줍니다."""
    files = sorted(pathlib.Path(directory).glob("*.png"))
    if len(files) < 2:
        return None, (files[-1] if files else None)
    return files[-2], files[-1]
