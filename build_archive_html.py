#!/usr/bin/env python3
"""안드로이드 ADB 캡처(PNG + uiautomator XML) → 버전별 인터랙티브 HTML 앱 아카이브 생성기.

특징
- 단일 HTML 파일로 출력(서버 불필요, 브라우저에서 바로 열기)
- 3가지 뷰 모드:
  1) 프로토타입 모드: 스마트폰 프레임 안에서 버튼 핫스팟을 클릭해 화면 전환 + 버전 타임머신 전환
  2) 버전 비교 모드: v1 vs v2 나란히 보기 / 슬라이더 커튼 비교 + 추가·삭제 텍스트 diff
  3) 와이어프레임 모드: 사진·로고 없이 XML 좌표(bounds)만 렌더링 (포트폴리오 공개용 안전 뷰)
- 개인정보 보호: `--blur-top-px 120` 옵션으로 상단 배달 주소/상태바 영역 자동 블러 처리

사용법
    python build_archive_html.py --demo                              # 2버전 데모 데이터 + HTML 생성
    python build_archive_html.py --input output --out output/app_archive.html
    python build_archive_html.py --input output --blur-top-px 110    # 상단 주소 영역 블러
    python build_archive_html.py --input output --wireframe-only     # 이미지 제외(공개 안전판)
"""

from __future__ import annotations

import argparse
import base64
import html
import io
import json
import pathlib
import re
import sys
import xml.etree.ElementTree as ET
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
ROOT = pathlib.Path(__file__).resolve().parent


def parse_bounds(raw: str) -> tuple[int, int, int, int] | None:
    m = BOUNDS_RE.match((raw or "").strip())
    if not m:
        return None
    x1, y1, x2, y2 = (int(v) for v in m.groups())
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


def parse_ui_nodes(xml_text: str, screen_w: int, screen_h: int) -> list[dict[str, Any]]:
    """uiautomator XML 에서 좌표(bounds)가 있는 UI 노드 목록을 추출합니다."""
    if not xml_text or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    nodes: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for el in root.iter("node"):
        bounds = parse_bounds(el.attrib.get("bounds", ""))
        if not bounds:
            continue
        x1, y1, x2, y2 = bounds
        w, h = x2 - x1, y2 - y1
        # 화면 전체를 덮는 루트 컨테이너는 제외
        if screen_w > 0 and screen_h > 0 and w >= screen_w * 0.98 and h >= screen_h * 0.95:
            continue
        text = (el.attrib.get("text") or el.attrib.get("content-desc") or "").strip()
        cls = (el.attrib.get("class") or "").split(".")[-1]
        clickable = el.attrib.get("clickable", "false").lower() == "true" or "Button" in cls
        target = (el.attrib.get("target-screen") or "").strip()
        if not text and not clickable and not target:
            continue
        sig = (x1, y1, x2, y2, text)
        if sig in seen:
            continue
        seen.add(sig)
        nodes.append({
            "x": x1, "y": y1, "w": w, "h": h,
            "x_pct": round(x1 / screen_w * 100, 2) if screen_w else 0,
            "y_pct": round(y1 / screen_h * 100, 2) if screen_h else 0,
            "w_pct": round(w / screen_w * 100, 2) if screen_w else 0,
            "h_pct": round(h / screen_h * 100, 2) if screen_h else 0,
            "text": text[:80],
            "cls": cls or "View",
            "clickable": clickable or bool(target),
            "target": target,
            "res_id": (el.attrib.get("resource-id") or "").split("/")[-1],
        })
    return nodes


def encode_png_data_uri(png_path: pathlib.Path, blur_top_px: int = 0, max_width: int = 440) -> str:
    """PNG 를 축소·선택적 상단 블러 후 data URI 로 인코딩합니다."""
    if not png_path.exists():
        return ""
    img = Image.open(png_path).convert("RGB")
    if blur_top_px > 0:
        h = min(int(blur_top_px), img.height)
        region = img.crop((0, 0, img.width, h)).filter(ImageFilter.GaussianBlur(radius=12))
        img.paste(region, (0, 0))
    if max_width > 0 and img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, max(1, int(img.height * ratio))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _auto_assign_targets(shots: list[dict[str, Any]]) -> None:
    """명시적 target 이 없는 클릭 요소에 화면 순서 기반 자동 전환 링크를 보조로 연결합니다."""
    labels = [s["label"] for s in shots]
    if len(labels) < 2:
        return
    label_hints = {
        "장바구니": "cart", "카트": "cart", "주문하기": "cart",
        "리뷰": "review", "AI 리뷰": "review",
        "타임세일": "detail", "맛집": "detail", "치킨": "detail", "상세": "detail",
        "홈": "home", "뒤로": "home", "이전": "home", "닫기": "home",
    }
    for idx, shot in enumerate(shots):
        next_label = labels[idx + 1] if idx + 1 < len(labels) else labels[0]
        for node in shot["nodes"]:
            if node.get("target") and node["target"] in labels:
                continue
            matched = ""
            for kw, target_key in label_hints.items():
                if kw in node.get("text", ""):
                    for candidate in labels:
                        if target_key in candidate.lower() and candidate != shot["label"]:
                            matched = candidate
                            break
                if matched:
                    break
            if matched:
                node["target"] = matched
                node["clickable"] = True
            elif node.get("clickable") and not node.get("target"):
                node["target"] = next_label


def collect_archive_data(input_dir: pathlib.Path, blur_top_px: int = 0,
                         wireframe_only: bool = False) -> dict[str, Any]:
    """output/android_*/run_*/index.json 을 모두 스캔해 앱별·버전별 아카이브 구조를 만듭니다."""
    index_files = sorted(input_dir.rglob("index.json"))
    apps_map: dict[str, dict[str, Any]] = {}

    for idx_path in index_files:
        try:
            index = json.loads(idx_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        run_dir = idx_path.parent
        run_at = index.get("run_at") or run_dir.name
        version_label = index.get("version_label") or run_at
        device = index.get("device") or {}
        device_str = f"{device.get('maker', '')} {device.get('model', '')} (Android {device.get('android', '?')})".strip()

        transitions_path = run_dir / "transitions.json"
        transitions = {}
        if transitions_path.exists():
            try:
                transitions = json.loads(transitions_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                transitions = {}

        for app in index.get("apps") or []:
            key = app.get("key") or "unknown"
            app_entry = apps_map.setdefault(key, {
                "key": key,
                "name": app.get("name") or key,
                "package": app.get("package") or "",
                "versions": [],
            })
            shots_out: list[dict[str, Any]] = []
            for shot in app.get("shots") or []:
                png_rel = shot.get("png") or ""
                xml_rel = shot.get("xml") or ""
                png_file = run_dir / png_rel if png_rel else None
                xml_file = run_dir / xml_rel if xml_rel else None
                w = int(shot.get("width") or 360)
                h = int(shot.get("height") or 740)
                xml_text = xml_file.read_text(encoding="utf-8", errors="replace") if (xml_file and xml_file.exists()) else ""
                nodes = parse_ui_nodes(xml_text, w, h)

                # transitions.json 이 있으면 라벨+노드 텍스트 기준 전환 적용
                app_trans = (transitions.get(key) or {}).get(shot.get("label", "")) or {}
                for node in nodes:
                    if node["text"] in app_trans:
                        node["target"] = app_trans[node["text"]]
                        node["clickable"] = True

                img_uri = ""
                if not wireframe_only and png_file and png_file.exists():
                    img_uri = encode_png_data_uri(png_file, blur_top_px=blur_top_px)

                vs = shot.get("vs_previous") or {}
                shots_out.append({
                    "label": shot.get("label") or f"screen_{len(shots_out)+1}",
                    "title": shot.get("title") or shot.get("label") or f"화면 {len(shots_out)+1}",
                    "screen_kind": shot.get("screen_kind") or "OK",
                    "width": w,
                    "height": h,
                    "image": img_uri,
                    "texts": shot.get("texts") or [],
                    "nodes": nodes,
                    "pixel_ratio": vs.get("pixel_ratio"),
                    "changed": bool(vs.get("changed")),
                })

            _auto_assign_targets(shots_out)
            if shots_out:
                app_entry["versions"].append({
                    "id": f"{run_dir.parent.name}/{run_dir.name}",
                    "label": version_label,
                    "run_at": run_at,
                    "device": device_str,
                    "note": index.get("note") or "",
                    "shots": shots_out,
                })

    return {
        "generated_from": str(input_dir),
        "wireframe_only": wireframe_only,
        "blur_top_px": blur_top_px,
        "apps": list(apps_map.values()),
    }


def _load_ko_font(size: int):
    candidates = [
        "C:/Windows/Fonts/malgunbd.ttf",
        "C:/Windows/Fonts/malgun.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    ]
    for path in candidates:
        if pathlib.Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _draw_demo_screen(png_path: pathlib.Path, xml_path: pathlib.Path, w: int, h: int,
                      header_bg: tuple[int, int, int], header_title: str,
                      cards: list[dict[str, Any]], pkg: str) -> list[str]:
    """데모용 스마트폰 화면 PNG 와 정확한 bounds 가 일치하는 uiautomator XML 을 함께 생성합니다."""
    img = Image.new("RGB", (w, h), (246, 248, 251))
    draw = ImageDraw.Draw(img)
    f_title = _load_ko_font(18)
    f_body = _load_ko_font(14)
    f_small = _load_ko_font(12)

    # 상단 바
    draw.rectangle([0, 0, w, 66], fill=header_bg)
    draw.text((18, 22), header_title, fill=(255, 255, 255), font=f_title)

    xml_nodes = [
        f'<node index="0" text="{html.escape(header_title)}" class="android.widget.TextView" '
        f'clickable="false" bounds="[14,14][{w-14},56]" />'
    ]
    texts = [header_title]

    for idx, card in enumerate(cards, start=1):
        x1, y1, x2, y2 = card["bounds"]
        bg = card.get("bg", (255, 255, 255))
        fg = card.get("fg", (24, 28, 36))
        border = card.get("border", (222, 228, 236))
        draw.rounded_rectangle([x1, y1, x2, y2], radius=14, fill=bg, outline=border, width=2)
        draw.text((x1 + 14, y1 + 12), card["title"], fill=fg, font=f_body)
        if card.get("sub"):
            draw.text((x1 + 14, y1 + 36), card["sub"], fill=card.get("sub_fg", (95, 105, 120)), font=f_small)
        if card.get("badge"):
            bx1 = max(x1 + 12, x2 - 96)
            draw.rounded_rectangle([bx1, y1 + 10, x2 - 12, y1 + 32], radius=8, fill=card.get("badge_bg", (42, 193, 188)))
            draw.text((bx1 + 8, y1 + 13), card["badge"], fill=(255, 255, 255), font=f_small)

        cls = card.get("cls", "android.widget.Button" if card.get("target") else "android.widget.TextView")
        clickable = "true" if card.get("target") or card.get("clickable") else "false"
        target_attr = f' target-screen="{html.escape(card["target"])}"' if card.get("target") else ""
        label_txt = card["title"] + (f" · {card['sub']}" if card.get("sub") else "")
        xml_nodes.append(
            f'<node index="{idx}" text="{html.escape(card["title"])}" '
            f'content-desc="{html.escape(label_txt)}" class="{cls}" '
            f'clickable="{clickable}"{target_attr} bounds="[{x1},{y1}][{x2},{y2}]" />'
        )
        texts.append(card["title"])
        if card.get("sub"):
            texts.append(card["sub"])

    png_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(png_path, format="PNG")
    xml_doc = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n'
        '<hierarchy rotation="0">\n'
        f'<node index="0" text="" class="android.widget.FrameLayout" package="{pkg}" bounds="[0,0][{w},{h}]">\n'
        + "\n".join(xml_nodes)
        + "\n</node>\n</hierarchy>\n"
    )
    xml_path.write_text(xml_doc, encoding="utf-8")
    return texts


def create_demo_dataset(demo_root: pathlib.Path) -> pathlib.Path:
    """배민 v16.32.0 vs v16.33.0 (타임세일 + AI 리뷰 요약 + 배민클럽 CTA) 2버전 데모 캡처 세트를 생성합니다."""
    w, h = 360, 740
    pkg = "com.sampleapp"
    mint = (42, 193, 188)
    navy = (25, 34, 52)
    amber = (255, 243, 214)

    versions = [
        {
            "day": "android_20261117",
            "run": "run_100000",
            "run_at": "2026-11-17 10:00:00",
            "version_label": "v16.32.0 (2026-11-17 · 개편 전)",
            "note": "개편 전 기준선: 타임세일 미노출, 일반 리뷰 목록, 기본 주문 CTA",
            "screens": [
                ("01_home", "home", "홈", mint, "배달의민족 · 서울시 강남구", [
                    {"bounds": (16, 84, 344, 152), "title": "오늘 뭐 먹지? 검색", "sub": "치킨 · 피자 · 족발 검색", "bg": (255, 255, 255)},
                    {"bounds": (16, 168, 344, 260), "title": "가을 쿠폰팩 3,000원", "sub": "선착순 브랜드 할인 모아보기", "bg": (235, 247, 255), "badge": "이벤트"},
                    {"bounds": (16, 276, 174, 376), "title": "치킨 맛집 보기", "sub": "배달 25~35분", "target": "detail", "badge": "이동"},
                    {"bounds": (186, 276, 344, 376), "title": "리뷰 많은 가게", "sub": "별점 4.8 이상", "target": "review", "badge": "이동"},
                    {"bounds": (16, 392, 344, 480), "title": "우리동네 인기 맛집 1위", "sub": "교촌치킨 역삼점 · 최소주문 16,000원", "target": "detail"},
                    {"bounds": (16, 650, 344, 718), "title": "장바구니 보기 (1)", "sub": "현재 19,000원 담김", "bg": navy, "fg": (255, 255, 255), "sub_fg": (190, 205, 225), "target": "cart"},
                ]),
                ("02_detail", "detail", "가게 상세", navy, "← 교촌치킨 역삼점", [
                    {"bounds": (16, 84, 344, 176), "title": "교촌치킨 역삼점", "sub": "★ 4.8 (리뷰 1,420) · 배달팁 3,000원", "bg": (255, 255, 255)},
                    {"bounds": (16, 192, 344, 268), "title": "리뷰 1,420개 전체 보기", "sub": "최신순 · 별점순 직접 스크롤 탐색", "bg": (248, 250, 252), "target": "review", "badge": "리뷰"},
                    {"bounds": (16, 284, 344, 384), "title": "허니콤보 순살", "sub": "23,000원 · 대표 메뉴", "target": "cart", "badge": "담기"},
                    {"bounds": (16, 400, 344, 492), "title": "레드콤보", "sub": "23,000원 · 인기 메뉴", "target": "cart"},
                    {"bounds": (16, 650, 172, 718), "title": "← 홈으로", "sub": "이전 화면", "bg": (232, 236, 242), "target": "home"},
                    {"bounds": (184, 650, 344, 718), "title": "장바구니 이동", "sub": "23,000원", "bg": mint, "fg": (255, 255, 255), "sub_fg": (235, 255, 253), "target": "cart"},
                ]),
                ("03_review", "review", "리뷰 탭", navy, "← 가게 리뷰 (1,420)", [
                    {"bounds": (16, 84, 344, 154), "title": "최근 리뷰 1,420건", "sub": "평균 ★ 4.8 · 포토리뷰 612건"},
                    {"bounds": (16, 170, 344, 268), "title": "유저A ★★★★★", "sub": "바삭하고 배달 빨라요. 양념이 넉넉합니다."},
                    {"bounds": (16, 284, 344, 382), "title": "유저B ★★★☆☆", "sub": "맛있는데 금요일 저녁엔 50분 걸렸어요."},
                    {"bounds": (16, 398, 344, 496), "title": "유저C ★★★★★", "sub": "허니콤보는 항상 실패 없네요!"},
                    {"bounds": (16, 650, 172, 718), "title": "← 가게 상세", "sub": "메뉴로 돌아가기", "bg": (232, 236, 242), "target": "detail"},
                    {"bounds": (184, 650, 344, 718), "title": "장바구니 보기", "sub": "주문 진행", "bg": mint, "fg": (255, 255, 255), "sub_fg": (235, 255, 253), "target": "cart"},
                ]),
                ("04_cart", "cart", "장바구니", navy, "← 장바구니", [
                    {"bounds": (16, 84, 344, 186), "title": "허니콤보 순살 × 1", "sub": "23,000원 · 교촌치킨 역삼점"},
                    {"bounds": (16, 202, 344, 296), "title": "결제 예정 금액", "sub": "상품 23,000원 + 배달팁 3,000원 = 26,000원"},
                    {"bounds": (16, 560, 344, 628), "title": "← 홈으로 돌아가기", "sub": "메뉴 더 담기", "bg": (236, 240, 246), "target": "home"},
                    {"bounds": (16, 646, 344, 718), "title": "26,000원 주문하기", "sub": "일반 결제 진행", "bg": mint, "fg": (255, 255, 255), "sub_fg": (235, 255, 253)},
                ]),
            ],
        },
        {
            "day": "android_20261128",
            "run": "run_100000",
            "run_at": "2026-11-28 10:00:00",
            "version_label": "v16.33.0 (2026-11-28 · 개편 후)",
            "note": "전국 확대: 홈 15분 타임세일 신설 + 배민실험실 AI 리뷰 요약 + 장바구니 배민클럽 CTA 강화",
            "screens": [
                ("01_home", "home", "홈", mint, "배달의민족 · 서울시 강남구", [
                    {"bounds": (16, 84, 344, 146), "title": "오늘 뭐 먹지? 검색", "sub": "치킨 · 피자 · 족발 검색", "bg": (255, 255, 255)},
                    {"bounds": (16, 160, 344, 266), "title": "⚡ 우리 동네 15분 타임세일", "sub": "지금부터 14:52 남음 · 최대 5,000원 즉시 할인", "bg": amber, "border": (245, 158, 11), "badge": "NEW 15분", "badge_bg": (234, 88, 12), "target": "detail"},
                    {"bounds": (16, 282, 174, 382), "title": "타임세일 치킨", "sub": "즉시 4,000원 할인", "target": "detail", "badge": "할인"},
                    {"bounds": (186, 282, 344, 382), "title": "AI 리뷰 추천", "sub": "핵심만 3줄 요약", "target": "review", "badge": "AI", "badge_bg": (99, 102, 241)},
                    {"bounds": (16, 398, 344, 486), "title": "우리동네 인기 맛집 1위", "sub": "교촌치킨 역삼점 · 배민클럽 무료배달", "target": "detail"},
                    {"bounds": (16, 650, 344, 718), "title": "장바구니 보기 (1)", "sub": "배민클럽 적용 시 3,000원 절약", "bg": navy, "fg": (255, 255, 255), "sub_fg": (125, 240, 232), "target": "cart"},
                ]),
                ("02_detail", "detail", "가게 상세", navy, "← 교촌치킨 역삼점", [
                    {"bounds": (16, 84, 344, 172), "title": "교촌치킨 역삼점 [타임세일 중]", "sub": "★ 4.8 (리뷰 1,420) · 15분 한정 3,000원 할인", "bg": amber, "border": (245, 158, 11)},
                    {"bounds": (16, 186, 344, 276), "title": "✨ AI 리뷰 요약 (배민실험실)", "sub": "장점: 바삭함·빠른배달 / 주의: 금요일 대기 김", "bg": (238, 242, 255), "border": (129, 140, 248), "target": "review", "badge": "AI 요약", "badge_bg": (79, 70, 229)},
                    {"bounds": (16, 292, 344, 388), "title": "허니콤보 순살 (타임세일)", "sub": "23,000원 → 20,000원 · 14분 남음", "target": "cart", "badge": "담기"},
                    {"bounds": (16, 404, 344, 494), "title": "레드콤보", "sub": "23,000원 · 인기 메뉴", "target": "cart"},
                    {"bounds": (16, 650, 172, 718), "title": "← 홈으로", "sub": "이전 화면", "bg": (232, 236, 242), "target": "home"},
                    {"bounds": (184, 650, 344, 718), "title": "장바구니 이동", "sub": "20,000원 (3천원↓)", "bg": mint, "fg": (255, 255, 255), "sub_fg": (235, 255, 253), "target": "cart"},
                ]),
                ("03_review", "review", "리뷰 탭", navy, "← 가게 리뷰 (1,420)", [
                    {"bounds": (16, 84, 344, 204), "title": "✨ 배민실험실 AI 리뷰 요약", "sub": "긍정 89%: 바삭한 식감·빠른 배달 / 아쉬움: 피크 지연", "bg": (238, 242, 255), "border": (99, 102, 241), "badge": "실험실", "badge_bg": (79, 70, 229)},
                    {"bounds": (16, 220, 344, 312), "title": "유저A ★★★★★", "sub": "바삭하고 배달 빨라요. 양념이 넉넉합니다."},
                    {"bounds": (16, 328, 344, 420), "title": "유저B ★★★☆☆", "sub": "맛있는데 금요일 저녁엔 50분 걸렸어요."},
                    {"bounds": (16, 650, 172, 718), "title": "← 가게 상세", "sub": "메뉴로 돌아가기", "bg": (232, 236, 242), "target": "detail"},
                    {"bounds": (184, 650, 344, 718), "title": "장바구니 보기", "sub": "할인가로 주문", "bg": mint, "fg": (255, 255, 255), "sub_fg": (235, 255, 253), "target": "cart"},
                ]),
                ("04_cart", "cart", "장바구니", navy, "← 장바구니", [
                    {"bounds": (16, 84, 344, 182), "title": "허니콤보 순살 × 1 (타임세일)", "sub": "20,000원 (3,000원 할인 적용)"},
                    {"bounds": (16, 198, 344, 294), "title": "배민클럽 무료배달 혜택 적용", "sub": "배달팁 3,000원 → 0원 (첫 달 무료체험)", "bg": (230, 252, 250), "border": mint, "badge": "무료배달"},
                    {"bounds": (16, 310, 344, 396), "title": "결제 예정 금액", "sub": "상품 20,000원 + 배달팁 0원 = 20,000원"},
                    {"bounds": (16, 560, 344, 628), "title": "← 홈으로 돌아가기", "sub": "메뉴 더 담기", "bg": (236, 240, 246), "target": "home"},
                    {"bounds": (16, 646, 344, 718), "title": "배민클럽 무료배달로 주문하기", "sub": "20,000원 (총 6,000원 절약)", "bg": (15, 118, 110), "fg": (255, 255, 255), "sub_fg": (190, 250, 245)},
                ]),
            ],
        },
    ]

    for ver in versions:
        run_dir = demo_root / ver["day"] / ver["run"]
        app_dir = run_dir / "baemin"
        shots = []
        for idx, (stem, label, title, hbg, htitle, cards) in enumerate(ver["screens"], start=1):
            png_path = app_dir / f"{stem}.png"
            xml_path = app_dir / f"{stem}.xml"
            texts = _draw_demo_screen(png_path, xml_path, w, h, hbg, htitle, cards, pkg)
            shots.append({
                "screen": idx,
                "label": label,
                "title": title,
                "png": f"baemin/{stem}.png",
                "xml": f"baemin/{stem}.xml",
                "screen_kind": "OK",
                "width": w,
                "height": h,
                "texts": texts,
            })
        index = {
            "run_at": ver["run_at"],
            "version_label": ver["version_label"],
            "note": ver["note"],
            "device": {"maker": "Samsung", "model": "Demo-ADB", "android": "14"},
            "screen_size": f"{w}x{h}",
            "apps": [{"key": "baemin", "name": "배민 (데모)", "package": pkg, "status": "OK", "shots": shots}],
        }
        (run_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    return demo_root


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>TossTracker — 버전별 앱 UI 인터랙티브 아카이브</title>
<style>
  :root {
    --bg: #0f172a; --panel: #1e293b; --panel-2: #0b1220; --line: #334155;
    --text: #f1f5f9; --muted: #94a3b8; --accent: #2dd4bf; --accent-2: #818cf8;
    --add: #22c55e; --del: #f43f5e;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: "Malgun Gothic", -apple-system, BlinkMacSystemFont, sans-serif;
         background: var(--bg); color: var(--text); min-height: 100vh; }
  header { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; padding: 14px 20px;
           background: var(--panel); border-bottom: 1px solid var(--line); position: sticky; top: 0; z-index: 20; }
  header h1 { font-size: 16px; margin: 0; font-weight: 700; display: flex; align-items: center; gap: 8px; }
  .pill { font-size: 11px; padding: 2px 8px; border-radius: 999px; background: rgba(45,212,191,.15); color: var(--accent); border: 1px solid rgba(45,212,191,.4); }
  .controls { display: flex; flex-wrap: wrap; gap: 8px; margin-left: auto; align-items: center; }
  select, button { background: var(--panel-2); color: var(--text); border: 1px solid var(--line);
                   border-radius: 8px; padding: 7px 11px; font-size: 13px; cursor: pointer; }
  button.active { background: var(--accent); color: #042f2e; font-weight: 700; border-color: var(--accent); }
  button:hover { border-color: var(--accent); }
  .wrap { max-width: 1280px; margin: 0 auto; padding: 20px; display: grid; grid-template-columns: 1fr 340px; gap: 20px; }
  @media (max-width: 960px) { .wrap { grid-template-columns: 1fr; } }
  .stage { background: var(--panel); border: 1px solid var(--line); border-radius: 16px; padding: 20px;
           display: flex; flex-direction: column; align-items: center; gap: 14px; }
  .subbar { width: 100%; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; justify-content: space-between; }
  .screen-tabs { display: flex; flex-wrap: wrap; gap: 6px; }
  .screen-tabs button { font-size: 12px; padding: 5px 10px; }
  .phone-row { display: flex; flex-wrap: wrap; gap: 22px; justify-content: center; align-items: flex-start; width: 100%; }
  .phone-col { display: flex; flex-direction: column; align-items: center; gap: 8px; }
  .phone-cap { font-size: 12px; color: var(--muted); }
  .phone { position: relative; width: 320px; aspect-ratio: 360 / 740; background: #020617;
           border: 8px solid #334155; border-radius: 30px; overflow: hidden; box-shadow: 0 20px 50px rgba(0,0,0,.45); }
  .phone img { width: 100%; height: 100%; object-fit: fill; display: block; user-select: none; }
  .overlay { position: absolute; inset: 0; }
  .hotspot { position: absolute; border: 2px dashed transparent; border-radius: 8px; transition: .15s; cursor: pointer; }
  .show-hotspots .hotspot { border-color: rgba(45,212,191,.85); background: rgba(45,212,191,.13); }
  .hotspot:hover { border-color: #facc15 !important; background: rgba(250,204,21,.22) !important; }
  .hotspot .tip { display: none; position: absolute; left: 0; top: -22px; background: #020617; color: #facc15;
                  font-size: 10px; padding: 2px 6px; border-radius: 4px; white-space: nowrap; pointer-events: none; z-index: 5; }
  .hotspot:hover .tip { display: block; }
  /* 와이어프레임 뷰 */
  .wireframe-canvas { position: absolute; inset: 0; background: #f8fafc; overflow: hidden; }
  .wf-box { position: absolute; border: 1.5px solid #94a3b8; background: rgba(226,232,240,.55); border-radius: 6px;
            padding: 3px 5px; font-size: 10px; color: #0f172a; overflow: hidden; line-height: 1.25; }
  .wf-box.click { border-color: #4f46e5; background: rgba(129,140,248,.16); cursor: pointer; }
  .wf-box.click:hover { background: rgba(79,70,229,.28); }
  .wf-tag { display: inline-block; font-size: 9px; color: #4f46e5; font-weight: 700; margin-right: 4px; }
  /* 슬라이더 비교 */
  .slider-wrap { position: relative; width: 320px; aspect-ratio: 360 / 740; border: 8px solid #334155;
                 border-radius: 30px; overflow: hidden; background: #020617; }
  .slider-wrap img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: fill; }
  .slider-after { position: absolute; inset: 0; overflow: hidden; }
  .slider-line { position: absolute; top: 0; bottom: 0; width: 3px; background: var(--accent); pointer-events: none; }
  .slider-range { width: 320px; accent-color: var(--accent); }
  /* 우측 인스펙터 */
  aside { display: flex; flex-direction: column; gap: 14px; }
  .card { background: var(--panel); border: 1px solid var(--line); border-radius: 14px; padding: 14px 16px; }
  .card h2 { margin: 0 0 10px; font-size: 14px; color: var(--accent); }
  .note { font-size: 12.5px; color: var(--muted); line-height: 1.55; margin: 0; }
  .diff-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 6px; max-height: 260px; overflow: auto; }
  .diff-list li { font-size: 12px; padding: 6px 8px; border-radius: 8px; line-height: 1.4; }
  .diff-add { background: rgba(34,197,94,.14); border-left: 3px solid var(--add); color: #bbf7d0; }
  .diff-del { background: rgba(244,63,94,.14); border-left: 3px solid var(--del); color: #fecdd3; }
  .diff-none { color: var(--muted); font-size: 12px; }
  .node-list { max-height: 220px; overflow: auto; font-size: 11.5px; color: var(--muted); display: flex; flex-direction: column; gap: 4px; }
  .node-row { padding: 4px 6px; border-radius: 6px; background: var(--panel-2); display: flex; justify-content: space-between; gap: 6px; }
  .badge-privacy { font-size: 11px; color: #fcd34d; background: rgba(250,204,21,.12); border: 1px solid rgba(250,204,21,.35); padding: 6px 10px; border-radius: 8px; }
</style>
</head>
<body>
<header>
  <h1>📱 TossTracker 앱 UI 버전 아카이브 <span class="pill" id="metaPill">로컬 전용</span></h1>
  <div class="controls">
    <select id="appSelect"></select>
    <select id="verASelect"></select>
    <select id="verBSelect" style="display:none"></select>
    <button id="btnProto" class="active">📱 프로토타입</button>
    <button id="btnDiff">⚖️ 버전 비교</button>
    <button id="btnSlider">🎚️ 슬라이더</button>
    <button id="btnWire">📐 와이어프레임</button>
    <button id="btnHotspot" class="active">핫스팟 표시</button>
  </div>
</header>

<div class="wrap">
  <main class="stage">
    <div class="subbar">
      <div class="screen-tabs" id="screenTabs"></div>
      <span class="phone-cap" id="flowHint">화면 안 점선 버튼을 클릭하면 연결된 페이지로 이동합니다</span>
    </div>
    <div class="phone-row" id="viewport"></div>
  </main>

  <aside>
    <div class="card">
      <h2>버전 메모</h2>
      <p class="note" id="verNote">-</p>
    </div>
    <div class="card">
      <h2>텍스트 변경점 (A → B)</h2>
      <ul class="diff-list" id="diffList"></ul>
    </div>
    <div class="card">
      <h2>현재 화면 XML 요소</h2>
      <div class="node-list" id="nodeList"></div>
    </div>
    <div class="badge-privacy">
      🔒 <strong>보안 안내</strong>: 실제 캡처가 포함된 HTML은 로컬 연구 전용입니다. 외부 포트폴리오 공유 시에는 <strong>와이어프레임 모드</strong> 또는 <code>--wireframe-only</code> 옵션을 사용하세요.
    </div>
  </aside>
</div>

<script>
const DATA = __ARCHIVE_JSON__;

const state = {
  appIdx: 0,
  verAIdx: 0,
  verBIdx: 0,
  screenLabel: "",
  mode: DATA.wireframe_only ? "wire" : "proto",
  showHotspots: true,
  sliderPct: 50,
};

const $ = (id) => document.getElementById(id);

function currentApp() { return DATA.apps[state.appIdx] || { versions: [] }; }
function verA() { return currentApp().versions[state.verAIdx]; }
function verB() { return currentApp().versions[state.verBIdx]; }
function findShot(ver, label) {
  if (!ver || !ver.shots.length) return null;
  return ver.shots.find(s => s.label === label) || ver.shots[0];
}

function populateSelectors() {
  $("appSelect").innerHTML = DATA.apps.map((a, i) => `<option value="${i}">${a.name} (${a.versions.length}버전)</option>`).join("");
  $("appSelect").value = state.appIdx;

  const vers = currentApp().versions;
  const opts = vers.map((v, i) => `<option value="${i}">${v.label}</option>`).join("");
  $("verASelect").innerHTML = opts;
  $("verBSelect").innerHTML = opts;
  if (state.verAIdx >= vers.length) state.verAIdx = 0;
  if (state.verBIdx >= vers.length) state.verBIdx = Math.max(0, vers.length - 1);
  if (vers.length >= 2 && state.verAIdx === state.verBIdx) {
    state.verAIdx = 0;
    state.verBIdx = vers.length - 1;
  }
  $("verASelect").value = state.verAIdx;
  $("verBSelect").value = state.verBIdx;
  const firstShot = (verB() || verA())?.shots[0];
  if (!state.screenLabel && firstShot) state.screenLabel = firstShot.label;
  $("metaPill").textContent = DATA.wireframe_only ? "와이어프레임 공개안전판" : `로컬 아카이브 · ${DATA.apps.length}앱`;
}

function renderPhone(shot, version, wireframe) {
  const col = document.createElement("div");
  col.className = "phone-col";
  const cap = document.createElement("div");
  cap.className = "phone-cap";
  cap.textContent = `${version.label} · ${shot.title}`;
  col.appendChild(cap);

  const phone = document.createElement("div");
  phone.className = "phone" + (state.showHotspots ? " show-hotspots" : "");
  phone.style.aspectRatio = `${shot.width} / ${shot.height}`;

  if (wireframe || !shot.image) {
    const wf = document.createElement("div");
    wf.className = "wireframe-canvas";
    shot.nodes.forEach(n => {
      const box = document.createElement("div");
      box.className = "wf-box" + (n.target ? " click" : "");
      box.style.left = n.x_pct + "%"; box.style.top = n.y_pct + "%";
      box.style.width = n.w_pct + "%"; box.style.height = n.h_pct + "%";
      box.innerHTML = `<span class="wf-tag">${n.cls}</span>${escapeHtml(n.text || n.res_id || "Box")}`;
      if (n.target) {
        box.title = `클릭 → ${n.target}`;
        box.onclick = () => { state.screenLabel = n.target; render(); };
      }
      wf.appendChild(box);
    });
    phone.appendChild(wf);
  } else {
    const img = document.createElement("img");
    img.src = shot.image; img.alt = shot.title;
    phone.appendChild(img);
    const ov = document.createElement("div");
    ov.className = "overlay";
    shot.nodes.filter(n => n.target).forEach(n => {
      const hs = document.createElement("div");
      hs.className = "hotspot";
      hs.style.left = n.x_pct + "%"; hs.style.top = n.y_pct + "%";
      hs.style.width = n.w_pct + "%"; hs.style.height = n.h_pct + "%";
      hs.innerHTML = `<span class="tip">→ ${escapeHtml(n.target)} (${escapeHtml(n.text)})</span>`;
      hs.onclick = () => { state.screenLabel = n.target; render(); };
      ov.appendChild(hs);
    });
    phone.appendChild(ov);
  }
  col.appendChild(phone);
  return col;
}

function renderSlider(shotA, shotB) {
  const col = document.createElement("div");
  col.className = "phone-col";
  const cap = document.createElement("div");
  cap.className = "phone-cap";
  cap.textContent = `왼쪽: ${verA().label}  ◀══▶  오른쪽: ${verB().label}`;
  col.appendChild(cap);

  const wrap = document.createElement("div");
  wrap.className = "slider-wrap";
  wrap.style.aspectRatio = `${shotB.width} / ${shotB.height}`;

  const imgB = document.createElement("img");
  imgB.src = shotB.image; wrap.appendChild(imgB);

  const after = document.createElement("div");
  after.className = "slider-after";
  after.style.clipPath = `inset(0 ${100 - state.sliderPct}% 0 0)`;
  const imgA = document.createElement("img");
  imgA.src = shotA.image; after.appendChild(imgA);
  wrap.appendChild(after);

  const line = document.createElement("div");
  line.className = "slider-line";
  line.style.left = state.sliderPct + "%";
  wrap.appendChild(line);

  const range = document.createElement("input");
  range.type = "range"; range.min = 0; range.max = 100; range.value = state.sliderPct;
  range.className = "slider-range";
  range.oninput = (e) => {
    state.sliderPct = Number(e.target.value);
    after.style.clipPath = `inset(0 ${100 - state.sliderPct}% 0 0)`;
    line.style.left = state.sliderPct + "%";
  };
  col.appendChild(wrap);
  col.appendChild(range);
  return col;
}

function escapeHtml(s) {
  return String(s || "").replace(/[&<>"']/g, m => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[m]));
}

function renderDiff(shotA, shotB) {
  const list = $("diffList");
  if (!shotA || !shotB || verA() === verB()) {
    list.innerHTML = `<li class="diff-none">비교할 두 버전을 다르게 선택하면 추가/삭제된 UI 문구가 표시됩니다.</li>`;
    return;
  }
  const setA = new Set(shotA.texts || []);
  const setB = new Set(shotB.texts || []);
  const added = [...setB].filter(x => !setA.has(x));
  const removed = [...setA].filter(x => !setB.has(x));
  if (!added.length && !removed.length) {
    list.innerHTML = `<li class="diff-none">텍스트 변경 없음 (동일 화면)</li>`;
    return;
  }
  list.innerHTML =
    added.map(t => `<li class="diff-add">+ ${escapeHtml(t)}</li>`).join("") +
    removed.map(t => `<li class="diff-del">− ${escapeHtml(t)}</li>`).join("");
}

function render() {
  const va = verA(), vb = verB();
  const activeVer = (state.mode === "proto" || state.mode === "wire") ? vb : vb;
  $("verBSelect").style.display = (state.mode === "diff" || state.mode === "slider") ? "inline-block" : "none";
  ["btnProto","btnDiff","btnSlider","btnWire"].forEach(id => $(id).classList.remove("active"));
  ({proto:"btnProto", diff:"btnDiff", slider:"btnSlider", wire:"btnWire"})[state.mode] && $({proto:"btnProto", diff:"btnDiff", slider:"btnSlider", wire:"btnWire"}[state.mode]).classList.add("active");
  $("btnHotspot").classList.toggle("active", state.showHotspots);

  const refVer = (state.mode === "proto" || state.mode === "wire") ? va : vb;
  if (!refVer) { $("viewport").innerHTML = "<p class='note'>캡처 데이터가 없습니다.</p>"; return; }

  $("screenTabs").innerHTML = refVer.shots.map(s =>
    `<button class="${s.label === state.screenLabel ? 'active' : ''}" data-lbl="${escapeHtml(s.label)}">${escapeHtml(s.title)}</button>`
  ).join("");
  $("screenTabs").querySelectorAll("button").forEach(btn => {
    btn.onclick = () => { state.screenLabel = btn.dataset.lbl; render(); };
  });

  const shotA = findShot(va, state.screenLabel);
  const shotB = findShot(vb, state.screenLabel);
  const vp = $("viewport");
  vp.innerHTML = "";

  if (state.mode === "proto") {
    vp.appendChild(renderPhone(shotA, va, false));
  } else if (state.mode === "wire") {
    vp.appendChild(renderPhone(shotA, va, true));
  } else if (state.mode === "diff") {
    vp.appendChild(renderPhone(shotA, va, false));
    vp.appendChild(renderPhone(shotB, vb, false));
  } else if (state.mode === "slider") {
    if (shotA.image && shotB.image) {
      vp.appendChild(renderSlider(shotA, shotB));
    } else {
      vp.appendChild(renderPhone(shotA, va, true));
      vp.appendChild(renderPhone(shotB, vb, true));
    }
  }

  $("verNote").textContent = (state.mode === "diff" || state.mode === "slider")
    ? `[A] ${va.note || va.label}\n[B] ${vb.note || vb.label}`
    : (va.note || `${va.label} · ${va.device}`);
  renderDiff(shotA, shotB);

  const inspectShot = (state.mode === "diff" || state.mode === "slider") ? shotB : shotA;
  $("nodeList").innerHTML = (inspectShot.nodes || []).map(n =>
    `<div class="node-row"><span>${escapeHtml(n.text || n.cls)}</span><span>${n.target ? '→ ' + escapeHtml(n.target) : n.cls}</span></div>`
  ).join("") || `<div class="diff-none">XML 노드 없음</div>`;
}

$("appSelect").onchange = (e) => { state.appIdx = Number(e.target.value); state.verAIdx = 0; state.verBIdx = 0; state.screenLabel = ""; populateSelectors(); render(); };
$("verASelect").onchange = (e) => { state.verAIdx = Number(e.target.value); render(); };
$("verBSelect").onchange = (e) => { state.verBIdx = Number(e.target.value); render(); };
$("btnProto").onclick = () => { state.mode = "proto"; render(); };
$("btnDiff").onclick = () => { state.mode = "diff"; render(); };
$("btnSlider").onclick = () => { state.mode = "slider"; render(); };
$("btnWire").onclick = () => { state.mode = "wire"; render(); };
$("btnHotspot").onclick = () => { state.showHotspots = !state.showHotspots; render(); };

populateSelectors();
render();
</script>
</body>
</html>
"""


def build_html(archive_data: dict[str, Any], out_path: pathlib.Path) -> pathlib.Path:
    payload = json.dumps(archive_data, ensure_ascii=False).replace("</", "<\\/")
    rendered = HTML_TEMPLATE.replace("__ARCHIVE_JSON__", payload)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(rendered, encoding="utf-8")
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ADB 캡처 → 버전별 인터랙티브 HTML 앱 아카이브 생성기")
    parser.add_argument("--input", default=str(ROOT / "output"), help="android_capture.py 출력 폴더")
    parser.add_argument("--out", default=str(ROOT / "output" / "app_archive.html"), help="생성할 HTML 경로")
    parser.add_argument("--blur-top-px", type=int, default=0, help="상단 주소/상태바 자동 블러 높이(px)")
    parser.add_argument("--wireframe-only", action="store_true", help="실제 PNG 제외, XML 와이어프레임만 포함(공개 안전판)")
    parser.add_argument("--demo", action="store_true", help="폰 없이 바로 체험할 2버전 배민 데모 데이터 생성 후 HTML 빌드")
    args = parser.parse_args(argv)

    input_dir = pathlib.Path(args.input)
    if args.demo:
        input_dir = create_demo_dataset(ROOT / "output" / "archive_demo")
        print(f"데모 데이터 생성: {input_dir}")

    data = collect_archive_data(input_dir, blur_top_px=args.blur_top_px, wireframe_only=args.wireframe_only)
    out_path = build_html(data, pathlib.Path(args.out))
    total_vers = sum(len(a["versions"]) for a in data["apps"])
    total_shots = sum(len(v["shots"]) for a in data["apps"] for v in a["versions"])
    print(f"아카이브 HTML 생성 완료: {out_path}")
    print(f"  앱 {len(data['apps'])}개 · 버전 {total_vers}개 · 화면 {total_shots}장 · 크기 {out_path.stat().st_size / 1024:.1f} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
