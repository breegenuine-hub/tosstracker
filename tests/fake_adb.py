#!/usr/bin/env python3
"""테스트용 가짜 adb — 안드로이드 폰 없이 android_capture.py 전체 흐름을 돌리기 위한 도구.

실제 기기 대신 정해진 화면(PNG)과 UI 트리(XML)를 돌려줍니다.
  - FAKE_ADB_STATE  : 상태(카운터) 저장 폴더 (필수)
  - FAKE_ADB_VARIANT: 화면 문구 버전 "a" | "b" (기본 a)
  - FAKE_ADB_DEVICE_STATE: device | unauthorized | offline (기본 device)
  - FAKE_ADB_SECURE_PKGS : 검은 화면으로 응답할 패키지(콤마) — 기본 viva.republica.toss
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import sys

from PIL import Image, ImageDraw

STATE = pathlib.Path(os.environ.get("FAKE_ADB_STATE", "/tmp/fake_adb_state"))
STATE.mkdir(parents=True, exist_ok=True)
VARIANT = os.environ.get("FAKE_ADB_VARIANT", "a")
DEVICE_STATE = os.environ.get("FAKE_ADB_DEVICE_STATE", "device")
SECURE_PKGS = [p.strip() for p in
               os.environ.get("FAKE_ADB_SECURE_PKGS", "viva.republica.toss").split(",") if p.strip()]
MISSING_PKGS = [p.strip() for p in os.environ.get("FAKE_ADB_MISSING_PKGS", "").split(",") if p.strip()]
SERIAL = "FAKE1234567890"
WIDTH, HEIGHT = 360, 740

TEXTS = {
    "a": {
        "com.sampleapp": [
            ["배민", "오늘 뭐 먹지?", "치킨", "피자", "장바구니"],
            ["배민", "인기 맛집", "주문하기"],
            ["배민", "카테고리", "전체보기"],
        ],
        "com.coupang.mobile": [
            ["쿠팡", "로켓배송", "오늘의 특가"],
            ["쿠팡", "카테고리", "장바구니"],
            ["쿠팡", "추천 상품", "더보기"],
        ],
        "viva.republica.toss": [["토스", "송금", "카드"]],
    },
    "b": {
        "com.sampleapp": [
            ["배민", "오늘 뭐 먹지?", "치킨", "족발", "장바구니"],
            ["배민", "인기 맛집", "주문하기"],
            ["배민", "카테고리", "전체보기"],
        ],
        "com.coupang.mobile": [
            ["쿠팡", "로켓배송", "오늘의 특가"],
            ["쿠팡", "카테고리", "장바구니"],
            ["쿠팡", "추천 상품", "더보기"],
        ],
        "viva.republica.toss": [["토스", "송금", "카드"]],
    },
}


def _state_file() -> pathlib.Path:
    return STATE / "state.json"


def load_state() -> dict:
    path = _state_file()
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"counter": 0, "app": ""}


def save_state(state: dict) -> None:
    _state_file().write_text(json.dumps(state), encoding="utf-8")


def app_texts(package: str, index: int) -> list[str]:
    table = TEXTS.get(VARIANT, TEXTS["a"]).get(package)
    if not table:
        return ["알 수 없는 앱", f"화면 {index}"]
    return table[min(index, len(table) - 1)]


def build_png(package: str, index: int) -> bytes:
    if package in SECURE_PKGS:
        image = Image.new("RGB", (WIDTH, HEIGHT), (0, 0, 0))
    else:
        image = Image.new("RGB", (WIDTH, HEIGHT), (245, 246, 248))
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, WIDTH, 56], fill=(30, 30, 40))
        for i, text in enumerate(app_texts(package, index)):
            top = 70 + i * 90
            draw.rectangle([12, top, WIDTH - 12, top + 70], fill=(200, 210 - i * 12, 230))
            draw.text((24, top + 26), text, fill=(20, 20, 20))
        if VARIANT == "b" and index == 0:
            draw.rectangle([12, 70, WIDTH - 12, 140], fill=(250, 190, 80))  # 배너 교체 흉내
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def build_xml(package: str, index: int) -> str:
    nodes = []
    for i, text in enumerate(app_texts(package, index)):
        nodes.append(
            f'<node index="{i}" text="{text}" resource-id="fake:id/{i}" class="android.widget.TextView" '
            f'content-desc="" bounds="[12,{70 + i * 90}][348,{140 + i * 90}]" />')
    nodes.append('<node index="99" text="닫기" resource-id="" class="android.widget.ImageButton" '
                 'content-desc="닫기" bounds="[300,10][350,60]" />')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n'
            '<hierarchy rotation="0">\n<node index="0" text="" class="android.widget.FrameLayout" '
            f'package="{package}" bounds="[0,0][{WIDTH},{HEIGHT}]">\n' + "\n".join(nodes) +
            "\n</node>\n</hierarchy>\n")


def emit_shell(args: list[str]) -> int:
    state = load_state()
    joined = " ".join(args)
    if args[:2] == ["getprop", "ro.product.model"]:
        sys.stdout.write("SM-G950N\n")
    elif args[:2] == ["getprop", "ro.product.manufacturer"]:
        sys.stdout.write("samsung\n")
    elif args[:2] == ["getprop", "ro.build.version.release"]:
        sys.stdout.write("9\n")
    elif args[:2] == ["getprop", "ro.build.version.sdk"]:
        sys.stdout.write("28\n")
    elif args[:2] == ["getprop", "ro.product.brand"]:
        sys.stdout.write("samsung\n")
    elif args[:2] == ["wm", "size"]:
        sys.stdout.write(f"Physical size: {WIDTH}x{HEIGHT}\n")
    elif args[:2] == ["dumpsys", "power"]:
        sys.stdout.write("POWER MANAGER (dumpsys power)\n  mWakefulness=Awake\n"
                         "  Display Power: state=ON\n")
    elif args[:3] == ["pm", "list", "packages"]:
        pkg = args[3] if len(args) > 3 else ""
        if pkg and pkg not in MISSING_PKGS:
            sys.stdout.write(f"package:{pkg}\n")
        else:
            sys.stdout.write("package:android\npackage:com.android.settings\n")
    elif args and args[0] == "monkey":
        pkg = ""
        for i, arg in enumerate(args):
            if arg == "-p" and i + 1 < len(args):
                pkg = args[i + 1]
        if pkg:
            state["app"] = pkg
            state["counter"] = 0
            save_state(state)
            sys.stdout.write("Events injected: 1\n")
        else:
            sys.stdout.write("Events injected: 0\n")
    elif args[:2] == ["uiautomator", "dump"]:
        remote = args[-1]
        if remote == "/dev/tty":
            sys.stdout.write(build_xml(state.get("app", ""), max(0, state.get("counter", 1) - 1)))
        else:
            sys.stdout.write(f"UI hierchary dumped to: {remote}\n")
    elif args and args[0] == "cat":
        index = max(0, int(state.get("counter", 1)) - 1)
        sys.stdout.write(build_xml(state.get("app", ""), index))
    elif args and args[0] in ("rm", "svc", "settings", "am", "input", "wm", "screencap"):
        if args[0] == "screencap":
            target = args[-1] if args[-1] != "-p" else ""
            if target.startswith("/sdcard"):
                (STATE / pathlib.Path(target).name).write_bytes(
                    build_png(state.get("app", ""), state.get("counter", 0)))
        sys.stdout.write("")
    else:
        sys.stdout.write("")
        sys.stderr.write(f"fake_adb: 알 수 없는 shell 명령: {joined}\n")
    return 0


def emit_exec_out(args: list[str]) -> int:
    state = load_state()
    if args[:2] == ["screencap", "-p"]:
        index = int(state.get("counter", 0))
        sys.stdout.buffer.write(build_png(state.get("app", ""), index))
        state["counter"] = index + 1
        save_state(state)
        return 0
    if args and args[0] == "cat":
        source = STATE / pathlib.Path(args[1]).name
        if source.exists():
            sys.stdout.buffer.write(source.read_bytes())
        else:
            sys.stdout.write(build_xml(state.get("app", ""), max(0, int(state.get("counter", 1)) - 1)))
        return 0
    if args[:2] == ["screencap", "-p"]:
        return 0
    sys.stdout.write("")
    return 0


def main() -> int:
    args = sys.argv[1:]
    if args[:1] == ["-s"] and len(args) >= 3:
        args = args[2:]
    if not args:
        return 1
    cmd = args[0]
    if cmd == "version":
        sys.stdout.write("Android Debug Bridge version 1.0.41 (fake)\n")
        return 0
    if cmd in ("start-server", "kill-server", "wait-for-device"):
        return 0
    if cmd == "devices":
        sys.stdout.write("List of devices attached\n")
        if DEVICE_STATE != "none":
            sys.stdout.write(f"{SERIAL}\t{DEVICE_STATE}\n")
        return 0
    if cmd == "shell":
        return emit_shell(args[1:])
    if cmd == "exec-out":
        return emit_exec_out(args[1:])
    sys.stderr.write(f"fake_adb: 지원하지 않는 명령: {cmd}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
