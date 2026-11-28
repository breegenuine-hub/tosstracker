"""중복 제거: data/seen.json 에 해시(uid) 목록을 보관합니다.

주의: save_seen() 은 시트 적재가 **성공한 뒤에만** 호출하세요.
먼저 저장하면 적재가 실패했을 때 그 항목이 영구히 사라집니다.
"""

from __future__ import annotations

import json
import os
import pathlib
import tempfile

SEEN_PATH = pathlib.Path("data/seen.json")


def load_seen(path: pathlib.Path | str = SEEN_PATH) -> set[str]:
    p = pathlib.Path(path)
    if not p.exists():
        return set()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return set()
    return set(data if isinstance(data, list) else data.keys())


def new_only(rows, seen: set[str]):
    """seen 에 없던 행만 통과시키고, seen 에 새 uid 를 추가합니다(메모리)."""
    fresh = []
    for row in rows:
        uid = row.get("uid")
        if not uid or uid in seen:
            continue
        seen.add(uid)
        fresh.append(row)
    return fresh


def save_seen(seen: set[str], path: pathlib.Path | str = SEEN_PATH) -> None:
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(sorted(seen), ensure_ascii=False, indent=0)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
