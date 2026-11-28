#!/usr/bin/env python3
"""안드로이드 공기계(USB-C + ADB) 앱 자동 캡처 & UI 변화 감지.

  python3 android_capture.py --list             # 설정에 있는 앱·기기 연결 상태만 확인
  python3 android_capture.py                    # android_config.yaml 의 enabled 앱 전부 캡처
  python3 android_capture.py --only toss,baemin # 일부 앱만
  python3 android_capture.py --self-test        # 폰 없이 도는 내장 테스트

필요한 것: adb(platform-tools) + Pillow. 그 외 외부 패키지는 새로 쓰지 않습니다.
(PyYAML 이 있으면 설정을 YAML 로 읽고, 없으면 내장 파서로 같은 파일을 읽습니다.
 픽셀 비교는 기존 lib/diff.py 를 쓰되, numpy 가 없으면 Pillow 만으로 같은 계산을 합니다.)

동작 순서: 화면 깨우기 → 앱 실행 → 홈 캡처(screencap + uiautomator dump) → 아래로 1~2회
스와이프하며 추가 캡처 → 검은 화면(FLAG_SECURE) 판별 → 직전 실행과 픽셀·텍스트 비교 →
output/android_YYYYMMDD/run_HHMMSS/ 아래 PNG·TXT·XML + index.json + 요약 Markdown.
"""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import os
import pathlib
import random
import re
import shlex
import subprocess
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET

KST = dt.timezone(dt.timedelta(hours=9))
ROOT = pathlib.Path(__file__).resolve().parent

# ── 안내 문구(실패 시 그대로 출력) ────────────────────────────────────────────
HINT_ADB_MISSING = """\
adb 실행 파일을 찾지 못했습니다. platform-tools 를 설치하고 PATH 에 추가하세요.
  Windows : https://dl.google.com/android/repository/platform-tools-latest-windows.zip
            압축을 풀고 그 안의 platform-tools 폴더를 PATH 에 추가 → 새 터미널에서 adb version
  macOS   : brew install --cask android-platform-tools
  Linux   : https://dl.google.com/android/repository/platform-tools-latest-linux.zip
            압축을 풀고 platform-tools 폴더를 PATH 에 추가
설치 확인: adb version"""

HINT_NO_DEVICE = """\
폰이 PC에 잡히지 않습니다. 위에서부터 확인하세요.
  1) 폰 설정 → 개발자 옵션 → USB 디버깅 ON
  2) '충전 전용'이 아닌 데이터 케이블인지 확인 (USB 3 포트보다 2.0 포트가 안정적일 때가 있습니다)
  3) 폰 화면의 "USB 디버깅을 허용하시겠습니까?" 팝업에서 [허용] (한 번 허용하면 기억됩니다)
  4) adb kill-server && adb devices  — 목록에 기기번호 + device 가 보여야 정상"""

HINT_UNAUTHORIZED = """\
기기가 'unauthorized' 상태입니다. 폰 잠금을 풀고 뜬 팝업에서 [허용]을 누르세요.
팝업이 다시 뜨지 않으면 개발자 옵션 → "USB 디버깅 승인 취소" 후 케이블을 다시 연결하세요."""

HINT_OFFLINE = """\
기기가 'offline' 상태입니다. adb kill-server 후 다시 연결하거나 케이블을 다시 꽂아 보세요.
다른 PC/프로그램(Android Studio, scrcpy 등)이 같은 기기를 점유 중이면 그쪽을 먼저 닫으세요."""

HINT_SCREENCAP = """\
화면 캡처(screencap)에 실패했습니다. 화면이 꺼져 있지 않은지(자동 깨우기 실패), 폰에 저장 공간이
남아 있는지 확인하세요. 폰을 재부팅하고 USB 를 다시 연결하면 대부분 해결됩니다."""

HINT_UI_DUMP = """\
UI 텍스트 추출(uiautomator dump)이 비어 있습니다. 화면 전환 애니메이션이 끝나기 전이거나
앱이 접근성 트리를 막아 둔 경우입니다. PNG 캡처는 정상이므로 픽셀 비교는 계속 씁니다."""

STATUS_KO = {
    "OK": "정상",
    "FLAG_SECURE_BLOCKED": "보안 화면(검게 가림)",
    "UNIFORM_BLANK": "단색/로딩 화면",
    "ERROR": "오류",
    "TIMEOUT": "시간 초과",
    "NOT_INSTALLED": "미설치",
    "LAUNCH_FAILED": "앱 실행 실패",
}


# ── 설정 ────────────────────────────────────────────────────────────────────
DEFAULTS = {
    "adb": {"binary": "adb", "serial": "", "command_timeout": 30},
    "timing": {
        "jitter_min": 1.8,          # 화면 전환/스크롤 사이 대기(초) — 랜덤 지터
        "jitter_max": 3.5,
        "settle_after_launch": 3.0,  # 앱 실행 직후 첫 캡처 전 대기
        "app_timeout": 180,          # 앱 1개당 최대 소요 시간(초) — 넘으면 중단하고 다음 앱
        "stable_stop": 2,            # 연속 N회 같은 화면이면 스크롤 조기 종료
        "swipe_ms": 320,
        "swipe_fraction": 0.70,
    },
    "scrolls": {"default": 2},
    "output": {"dir": "output", "keep_runs": 3},
    "capture": {"demo_mode": True, "wake": True, "keep_awake": True},
    "detect": {
        "black_mean_max": 12.0,      # 평균 밝기 이하면 '검정'
        "black_std_max": 3.0,        # 표준편차 이하면 '단색'
        "pixel_diff_threshold": 0.005,
    },
    "apps": [],
}

APP_KEYS = ("key", "name", "package", "enabled", "scrolls", "secure_expected", "memo")


def _deep_merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: str | pathlib.Path) -> dict:
    """android_config.yaml 을 읽습니다. PyYAML 이 없으면 내장 최소 파서를 씁니다."""
    text = pathlib.Path(path).read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore

        cfg = yaml.safe_load(text) or {}
    except ImportError:
        cfg = mini_yaml_load(text)
    if not isinstance(cfg, dict):
        raise ValueError(f"설정 형식이 올바르지 않습니다: {path}")
    cfg = _deep_merge(DEFAULTS, cfg)
    cfg["apps"] = [normalize_app(a, i) for i, a in enumerate(cfg.get("apps") or [])]
    return cfg


def normalize_app(app: dict, index: int = 0) -> dict:
    pkg = str(app.get("package") or "").strip()
    key = str(app.get("key") or pkg.split(".")[-1] or f"app{index}").strip()
    return {
        "key": re.sub(r"[^a-z0-9_]+", "_", key.lower()) or f"app{index}",
        "name": str(app.get("name") or key).strip(),
        "package": pkg,
        "enabled": bool(app.get("enabled", True)),
        "scrolls": app.get("scrolls"),
        "secure_expected": bool(app.get("secure_expected", False)),
        "memo": str(app.get("memo") or "").strip(),
    }


# ── 내장 YAML 파서(PyYAML 없이 동작하기 위한 최소 구현) ─────────────────────
def _strip_comment(line: str) -> str:
    out, quote = [], ""
    for i, ch in enumerate(line):
        if quote:
            out.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
            out.append(ch)
            continue
        if ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _scalar(token: str):
    text = token.strip()
    if not text:
        return ""
    if (text[0] == text[-1]) and text[0] in "\"'" and len(text) >= 2:
        return text[1:-1]
    low = text.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        return [_scalar(part) for part in inner.split(",")] if inner else []
    return text


def _split_kv(content: str) -> tuple[str, str]:
    if ":" not in content:
        return content.strip(), ""
    key, _, value = content.partition(":")
    return key.strip(), value.strip()


def mini_yaml_load(text: str):
    """이 설정 파일에 쓰인 YAML 하위집합만 읽는 파서(중첩 dict · '- ' list · 스칼라)."""
    lines: list[tuple[int, str]] = []
    for raw in text.splitlines():
        stripped = _strip_comment(raw)
        if not stripped.strip():
            continue
        lines.append((len(stripped) - len(stripped.lstrip(" ")), stripped.strip()))
    if not lines:
        return {}
    value, _ = _parse_block(lines, 0, lines[0][0])
    return value


def _parse_block(lines: list[tuple[int, str]], i: int, indent: int):
    if i >= len(lines) or lines[i][0] < indent:
        return None, i
    if lines[i][1].startswith("- "):
        items = []
        while i < len(lines) and lines[i][0] == indent and lines[i][1].startswith("- "):
            content = lines[i][1][2:].strip()
            if not content:
                child, i = _parse_block(lines, i + 1, lines[i + 1][0])
                items.append(child)
                continue
            if ":" in content and not content.startswith(("\"", "'")):
                item: dict = {}
                key, value = _split_kv(content)
                i += 1
                if value:
                    item[key] = _scalar(value)
                else:
                    child, i = _parse_block(lines, i, lines[i][0] if i < len(lines) else indent)
                    item[key] = child
                while i < len(lines) and lines[i][0] > indent:
                    key2, value2 = _split_kv(lines[i][1])
                    sub_indent = lines[i][0]
                    i += 1
                    if value2:
                        item[key2] = _scalar(value2)
                    else:
                        child, i = _parse_block(lines, i, sub_indent + 2)
                        item[key2] = child
                items.append(item)
            else:
                items.append(_scalar(content))
                i += 1
        return items, i
    block: dict = {}
    while i < len(lines) and lines[i][0] == indent:
        key, value = _split_kv(lines[i][1])
        i += 1
        if value:
            block[key] = _scalar(value)
        elif i < len(lines) and lines[i][0] > indent:
            child, i = _parse_block(lines, i, lines[i][0])
            block[key] = child
        else:
            block[key] = ""
    return block, i


# ── adb 래퍼 ────────────────────────────────────────────────────────────────
class AdbError(RuntimeError):
    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.message = message
        self.hint = hint

    def __str__(self) -> str:  # pragma: no cover - 표시용
        return f"{self.message}\n\n{self.hint}" if self.hint else self.message


class Adb:
    """adb CLI 호출을 감싸는 얇은 래퍼. 폰 없이 테스트할 때는 binary 에 가짜 adb 를 넘깁니다."""

    def __init__(self, binary: str = "adb", serial: str | None = None, command_timeout: int = 30):
        self.binary = binary or "adb"
        self.serial = serial or None
        self.command_timeout = int(command_timeout)
        self._size: tuple[int, int] | None = None

    # 하위 호출 -------------------------------------------------------------
    def _base(self) -> list[str]:
        if os.path.exists(self.binary):
            base = [self.binary]
        else:
            base = shlex.split(self.binary, posix=(os.name != "nt"))
            base = [tok.strip('"').strip("'") for tok in base]
        if self.serial:
            base += ["-s", self.serial]
        return base

    def run(self, args: list[str], *, binary: bool = False, timeout: float | None = None,
            check: bool = True) -> str | bytes:
        cmd = self._base() + [str(a) for a in args]
        limit = timeout or self.command_timeout
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=limit)
        except FileNotFoundError as exc:
            raise AdbError(f"adb 를 실행하지 못했습니다: {self._base()[0]}", HINT_ADB_MISSING) from exc
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"adb 명령이 {limit}초 안에 끝나지 않았습니다: adb {' '.join(args)}",
                           "폰이 잠겨 있거나 응답이 멈춘 상태입니다. 화면을 켜고 다시 실행해 보세요.") from exc
        if check and proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()
            raise AdbError(f"adb {' '.join(args)} 실패(코드 {proc.returncode}): {err[:300]}")
        return proc.stdout if binary else proc.stdout.decode("utf-8", "replace")

    def shell(self, *args, check: bool = False, timeout: float | None = None) -> str:
        return self.run(["shell", *args], check=check, timeout=timeout)  # type: ignore[return-value]

    def exec_out(self, *args, timeout: float | None = None, check: bool = False) -> bytes:
        return self.run(["exec-out", *args], binary=True, timeout=timeout, check=check)  # type: ignore[return-value]

    # 기기 확인 ------------------------------------------------------------
    def devices(self) -> list[tuple[str, str]]:
        out = self.run(["devices"], timeout=20)  # type: ignore[arg-type]
        found = []
        for line in str(out).splitlines():
            line = line.strip()
            if not line or line.startswith("List of devices") or line.startswith("*"):
                continue
            parts = line.split()
            if len(parts) >= 2:
                found.append((parts[0], parts[1]))
        return found

    def check_ready(self) -> str:
        found = self.devices()
        if not found:
            raise AdbError("연결된 안드로이드 기기가 없습니다.", HINT_NO_DEVICE)
        states = {state for _, state in found}
        if self.serial:
            state = dict(found).get(self.serial)
            if state is None:
                raise AdbError(f"지정한 기기({self.serial})가 연결되어 있지 않습니다. 지금 보이는 기기: "
                               + ", ".join(s for s, _ in found), HINT_NO_DEVICE)
            if state != "device":
                raise AdbError(f"기기({self.serial}) 상태가 '{state}' 입니다.",
                               HINT_UNAUTHORIZED if state == "unauthorized" else HINT_OFFLINE)
            return self.serial
        ready = [s for s, state in found if state == "device"]
        if len(ready) > 1:
            raise AdbError("기기가 여러 대 연결되어 있습니다. --serial 로 하나를 지정하세요.\n  "
                           + "\n  ".join(ready),
                           "예: python3 android_capture.py --serial " + ready[0])
        if not ready:
            if "unauthorized" in states:
                raise AdbError("기기가 'unauthorized' 상태입니다.", HINT_UNAUTHORIZED)
            raise AdbError("기기가 있지만 사용할 수 없는 상태입니다: " + ", ".join(sorted(states)), HINT_OFFLINE)
        self.serial = ready[0]
        return ready[0]

    def device_info(self) -> dict:
        info = {}
        for prop, key in (("ro.product.model", "model"), ("ro.product.manufacturer", "maker"),
                          ("ro.build.version.release", "android"), ("ro.build.version.sdk", "sdk")):
            info[key] = self.shell("getprop", prop).strip()
        return info

    def screen_size(self) -> tuple[int, int]:
        if self._size:
            return self._size
        out = self.shell("wm", "size")
        override = re.search(r"Override size:\s*(\d+)x(\d+)", out)
        physical = re.search(r"Physical size:\s*(\d+)x(\d+)", out)
        match = override or physical
        self._size = (int(match.group(1)), int(match.group(2))) if match else (1080, 2280)
        return self._size

    # 화면/입력 ------------------------------------------------------------
    def ensure_awake(self, keep_awake: bool = True) -> dict:
        out = self.shell("dumpsys", "power", timeout=40)
        state = "unknown"
        match = re.search(r"mWakefulness=(\w+)", out)
        if match:
            state = match.group(1).lower()
        elif re.search(r"Display Power:\s*state=OFF", out):
            state = "asleep"
        woke = False
        if state in ("asleep", "dozing", "dreaming"):
            self.shell("input", "keyevent", "KEYCODE_WAKEUP")
            time.sleep(0.6)
            self.shell("wm", "dismiss-keyguard")
            woke = True
        if keep_awake:
            # 충전 중에는 화면이 꺼지지 않게 (개발자 옵션의 "화면 켜짐 유지"와 같은 설정)
            self.shell("svc", "power", "stayon", "true")
        return {"state": state, "woke": woke}

    def launch(self, package: str) -> None:
        out = self.shell("monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1", timeout=40)
        if "Events injected: 1" in out or "injected: 1" in out:
            return
        out = self.shell("monkey", "-p", package, "1", timeout=40)
        if "Events injected: 1" in out or "injected: 1" in out:
            return
        raise AdbError(f"{package} 앱을 실행하지 못했습니다. 출력: {out.strip()[:200]}",
                       f"폰에 앱이 설치되어 있는지 확인하세요: adb shell pm list packages | grep {package}")

    def is_installed(self, package: str) -> bool:
        out = self.shell("pm", "list", "packages", package)
        return any(line.strip() == f"package:{package}" for line in out.splitlines())

    def swipe_up(self, duration_ms: int = 320, fraction: float = 0.70) -> None:
        width, height = self.screen_size()
        x = width // 2
        start = int(height * 0.78)
        end = int(start - height * fraction)
        self.shell("input", "swipe", x, start, x, max(end, 1), duration_ms, timeout=40)

    def demo_mode(self, on: bool = True, clock: str = "1015") -> None:
        """상태바를 고정(시계·배터리·알림 숨김)해 캡처 흔들림을 줄입니다. 실패해도 무시합니다."""
        self.shell("settings", "put", "global", "sysui_demo_allowed", "1")
        if not on:
            self.shell("am", "broadcast", "-a", "com.android.systemui.demo", "-e", "command", "exit")
            return
        self.shell("am", "broadcast", "-a", "com.android.systemui.demo", "-e", "command", "enter")
        self.shell("am", "broadcast", "-a", "com.android.systemui.demo",
                   "-e", "command", "clock", "-e", "hhmm", clock)
        self.shell("am", "broadcast", "-a", "com.android.systemui.demo",
                   "-e", "command", "battery", "-e", "level", "100", "-e", "plugged", "false")
        self.shell("am", "broadcast", "-a", "com.android.systemui.demo",
                   "-e", "command", "notifications", "-e", "visible", "false")

    # 캡처 ----------------------------------------------------------------
    def screencap_png(self, timeout: float = 45) -> bytes:
        # 1) exec-out(빠르고 바이너리 안전) → 2) shell(구형 기기) → 3) 폰에 저장 후 cat
        try:
            data = self.exec_out("screencap", "-p", timeout=timeout)
            if data.startswith(b"\x89PNG"):
                return data
        except AdbError:
            pass
        try:
            data = self.run(["shell", "screencap", "-p"], binary=True, timeout=timeout, check=False)
            if isinstance(data, bytes) and data.startswith(b"\x89PNG"):
                return data
        except AdbError:
            pass
        remote = "/sdcard/tosstracker_shot.png"
        self.shell("screencap", "-p", remote, timeout=timeout)
        data = self.exec_out("cat", remote, timeout=timeout)
        self.shell("rm", "-f", remote)
        if isinstance(data, bytes) and data.startswith(b"\x89PNG"):
            return data
        raise AdbError("화면 캡처(screencap)에 실패했습니다.", HINT_SCREENCAP)

    def ui_dump(self, timeout: float = 90) -> str:
        """uiautomator dump 로 화면 UI 트리(XML)를 가져옵니다.

        주의: `uiautomator dump` 는 실패해도 exit code 가 0 이고, 실패 시 이전에 저장된
        파일을 그대로 돌려줄 수 있습니다(다른 화면 트리를 지금 화면처럼 착각). 그래서
        dump 전에 항상 파일을 지우고, <hierarchy> 가 실제로 들어왔는지 확인합니다.
        """
        remote = "/sdcard/tosstracker_ui.xml"
        for args in (["uiautomator", "dump", remote],
                     ["uiautomator", "dump", "--compressed", remote]):
            self.shell("rm", "-f", remote)
            out = self.shell(*args, timeout=timeout)
            if "could not get idle state" in out:
                continue  # 애니메이션이 계속 도는 화면 — 다음 시도로
            xml = self.shell("cat", remote)
            if "<hierarchy" in xml:
                self.shell("rm", "-f", remote)
                return xml
        out = self.shell("uiautomator", "dump", "/dev/tty", timeout=timeout)
        idx = out.find("<hierarchy")
        return out[idx:] if idx >= 0 else ""


# ── 화면 판별 · 텍스트 추출 ─────────────────────────────────────────────────
def classify_screen(mean: float, stddev: float, dark_ratio: float = 0.0,
                    black_mean_max: float = 12.0, black_std_max: float = 3.0) -> str:
    """검은 화면(FLAG_SECURE) / 단색 화면 / 정상 판정."""
    if dark_ratio >= 0.985 and mean <= black_mean_max:
        return "FLAG_SECURE_BLOCKED"
    if stddev <= black_std_max:
        return "FLAG_SECURE_BLOCKED" if mean <= black_mean_max else "UNIFORM_BLANK"
    return "OK"


def analyze_image(path: str | pathlib.Path, black_mean_max: float = 12.0,
                  black_std_max: float = 3.0) -> dict:
    """PNG 의 밝기 평균·표준편차로 단색(보안 화면) 여부를 판단합니다. numpy 불필요."""
    from PIL import Image, ImageStat  # 지연 import: --self-test 외에는 Pillow 필수

    with Image.open(path) as img:
        gray = img.convert("L")
        width, height = gray.size
        if max(width, height) > 1080:
            gray = gray.resize((max(1, width // 2), max(1, height // 2)))
        stat = ImageStat.Stat(gray)
        mean = float(stat.mean[0])
        stddev = float(stat.stddev[0])
        hist = gray.histogram()
        total = sum(hist) or 1
        dark_ratio = sum(hist[:8]) / total
    return {
        "width": width,
        "height": height,
        "mean": round(mean, 2),
        "stddev": round(stddev, 2),
        "dark_ratio": round(dark_ratio, 4),
        "kind": classify_screen(mean, stddev, dark_ratio, black_mean_max, black_std_max),
    }


def parse_ui_xml(xml_text: str, max_items: int = 400) -> dict:
    """uiautomator dump XML → 화면에 보이는 텍스트·버튼 라벨 목록(문서 순서 유지)."""
    result = {"items": [], "nodes": 0, "error": ""}
    if not xml_text or "<hierarchy" not in xml_text:
        result["error"] = "empty_dump"
        return result
    start = xml_text.find("<hierarchy")
    try:
        root = ET.fromstring(xml_text[start:])
    except ET.ParseError as exc:
        result["error"] = f"parse_error: {exc}"
        return result
    items: list[str] = []
    nodes = 0
    for node in root.iter("node"):
        nodes += 1
        for attr in ("text", "content-desc"):
            value = (node.get(attr) or "").strip()
            if len(value) >= 1 and (not items or items[-1] != value):
                items.append(value)
    result["nodes"] = nodes
    result["items"] = items[:max_items]
    return result


def pil_pixel_change_ratio(a_path, b_path, threshold: int = 12) -> float:
    """lib/diff.py 와 같은 의미(밝기차 > threshold 픽셀 비율)를 Pillow 만으로 계산."""
    from PIL import Image, ImageChops, ImageStat

    with Image.open(a_path) as ia, Image.open(b_path) as ib:
        a = ia.convert("L")
        b = ib.convert("L")
        if a.size != b.size:
            width = min(a.width, b.width)
            height = min(a.height, b.height)
            a = a.crop((0, 0, width, height))
            b = b.crop((0, 0, width, height))
        diff = ImageChops.difference(a, b).point(lambda v: 255 if v > threshold else 0)
        return float(ImageStat.Stat(diff).mean[0]) / 255.0


def pixel_change_ratio(a_path, b_path) -> float:
    """기존 lib/diff.py 를 우선 사용하고, numpy 가 없으면 Pillow 구현으로 대체."""
    try:
        from lib.diff import pixel_change_ratio as ratio  # type: ignore

        return float(ratio(a_path, b_path))
    except Exception:  # numpy 미설치·Pillow 미설치·파일 손상
        try:
            return pil_pixel_change_ratio(a_path, b_path)
        except Exception:
            return 0.0


def text_diff(prev_items: list[str], cur_items: list[str]) -> dict:
    """직전 실행 대비 텍스트 set/순서 변화.

    'added/removed' 는 집합 기준(새로 생긴 문구·사라진 문구)이라 같은 문구가 자리만 옮긴 경우는
    added/removed 에 나오지 않고 order_changed 로만 표시됩니다. UI 캡처에서는 이 쪽이 훨씬 읽기 쉽습니다.
    """
    prev_items = [t for t in (prev_items or []) if t]
    cur_items = [t for t in (cur_items or []) if t]
    prev_set, cur_set = set(prev_items), set(cur_items)
    added, removed = [], []
    for text in cur_items:
        if text not in prev_set and text not in added:
            added.append(text)
    for text in prev_items:
        if text not in cur_set and text not in removed:
            removed.append(text)
    common = prev_set & cur_set
    prev_order = [t for t in prev_items if t in common]
    cur_order = [t for t in cur_items if t in common]
    union = prev_set | cur_set
    return {
        "added": added,
        "removed": removed,
        "order_changed": prev_order != cur_order and len(common) > 1,
        "common": len(common),
        "similarity": round(len(common) / len(union), 3) if union else 1.0,
        "changed": bool(added or removed) or (prev_order != cur_order and len(common) > 1),
    }


def text_diff_difflib(prev_items: list[str], cur_items: list[str]) -> dict:
    """(보조) difflib 기반 위치 단위 비교 — 같은 문구의 개수 변화까지 보고 싶을 때."""
    prev_items = [t for t in (prev_items or []) if t]
    cur_items = [t for t in (cur_items or []) if t]
    matcher = difflib.SequenceMatcher(a=prev_items, b=cur_items, autojunk=False)
    added, removed = [], []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("replace", "insert"):
            added.extend(cur_items[j1:j2])
        if tag in ("replace", "delete"):
            removed.extend(prev_items[i1:i2])
    return {"added": added, "removed": removed}


# ── 실행 1회 ────────────────────────────────────────────────────────────────
def now_kst() -> dt.datetime:
    return dt.datetime.now(KST)


def jitter(rng: random.Random, low: float, high: float, log=None) -> float:
    """고정 대기 대신 짧은 랜덤 대기 — 사람 손 속도에 가깝게, 서버·배터리 부담도 줄입니다."""
    wait = rng.uniform(float(low), float(high))
    if log:
        log(f"    · {wait:.1f}초 대기")
    time.sleep(wait)
    return wait


def select_apps(cfg: dict, only: str | None) -> list[dict]:
    apps = cfg["apps"]
    if not apps:
        raise SystemExit("설정에 apps 가 비어 있습니다. android_config.yaml 을 확인하세요.")
    if not only:
        return [a for a in apps if a["enabled"]]
    wanted = [t.strip().lower() for t in only.split(",") if t.strip()]
    picked = []
    for token in wanted:
        for app in apps:
            if token in (app["key"].lower(), app["name"].lower(), app["package"].lower()):
                if app not in picked:
                    picked.append(app)
                break
        else:
            raise SystemExit(f"--only 에 없는 앱입니다: {token} (가능: "
                             + ", ".join(a["key"] for a in apps) + ")")
    return picked


def capture_app(adb: Adb, app: dict, run_dir: pathlib.Path, cfg: dict, rng: random.Random,
                verbose: bool) -> dict:
    """앱 하나 캡처. 오류가 나도 예외를 밖으로 던지지 않고 결과 dict 에 담아 돌려줍니다."""
    def log(msg: str) -> None:
        if verbose:
            print(msg)

    timing = cfg["timing"]
    detect = cfg["detect"]
    scrolls = app["scrolls"] if app["scrolls"] is not None else cfg["scrolls"]["default"]
    scrolls = max(0, int(scrolls))
    app_dir = run_dir / app["key"]
    app_dir.mkdir(parents=True, exist_ok=True)

    record = {
        "key": app["key"], "name": app["name"], "package": app["package"],
        "status": "OK", "error": "", "took_sec": 0.0, "shots": [],
    }
    started = time.monotonic()
    deadline = started + float(timing["app_timeout"])

    print(f"  ▸ {app['name']} ({app['package']}) — 스크롤 {scrolls}회")
    if not adb.is_installed(app["package"]):
        record.update(status="NOT_INSTALLED",
                      error="폰에 앱이 설치되어 있지 않습니다: " + app["package"])
        print("    ! 미설치 — 건너뜀")
        return record
    try:
        adb.launch(app["package"])
    except AdbError as exc:
        record.update(status="LAUNCH_FAILED", error=exc.message)
        print(f"    ! 실행 실패: {exc.message}")
        return record

    jitter(rng, float(timing["settle_after_launch"]),
           max(float(timing["settle_after_launch"]), float(timing["settle_after_launch"]) * 1.3), log)

    prev_items: list[str] = []
    prev_png: pathlib.Path | None = None
    stable = 0
    for index in range(scrolls + 1):
        if time.monotonic() > deadline:
            record.update(status="TIMEOUT",
                          error=f"앱 1개 제한 시간({timing['app_timeout']}초)을 넘겨 중단했습니다.")
            print(f"    ! 시간 초과 — {index}번째 화면에서 중단")
            break
        label = "home" if index == 0 else f"scroll{index}"
        stem = f"{index + 1:02d}_{label}"
        png_path = app_dir / f"{stem}.png"
        try:
            png_path.write_bytes(adb.screencap_png())
        except AdbError as exc:
            record.update(status="ERROR", error=exc.message)
            print(f"    ! 캡처 실패: {exc.message}")
            break

        shot_started = time.monotonic()
        xml_text = adb.ui_dump() if time.monotonic() < deadline else ""
        parsed = parse_ui_xml(xml_text)
        (app_dir / f"{stem}.xml").write_text(xml_text, encoding="utf-8")
        (app_dir / f"{stem}.txt").write_text("\n".join(parsed["items"]), encoding="utf-8")
        image = analyze_image(png_path, float(detect["black_mean_max"]), float(detect["black_std_max"]))

        ratio = None
        if prev_png is not None:
            ratio = pixel_change_ratio(prev_png, png_path)
        shot = {
            "screen": index + 1, "label": label,
            "png": png_path.relative_to(run_dir).as_posix(),
            "xml": (app_dir / f"{stem}.xml").relative_to(run_dir).as_posix(),
            "text_file": (app_dir / f"{stem}.txt").relative_to(run_dir).as_posix(),
            "screen_kind": image["kind"],
            "width": image["width"], "height": image["height"],
            "mean": image["mean"], "stddev": image["stddev"], "dark_ratio": image["dark_ratio"],
            "ui_nodes": parsed["nodes"], "text_count": len(parsed["items"]),
            "texts": parsed["items"],
            "core_texts": parsed["items"][:25],
            "ui_error": parsed["error"],
            "pixel_ratio_in_app": round(ratio, 5) if ratio is not None else None,
            "text_diff_in_app": text_diff(prev_items, parsed["items"]) if prev_png else None,
            "took_sec": round(time.monotonic() - shot_started, 2),
        }
        record["shots"].append(shot)
        state = STATUS_KO.get(image["kind"], image["kind"])
        extra = ""
        if ratio is not None:
            extra = f", 직전 화면 대비 {ratio * 100:.2f}%"
        print(f"    - {stem} · {state} · 텍스트 {len(parsed['items'])}개{extra}")
        if parsed["error"]:
            print(f"      (UI 텍스트 추출 실패: {parsed['error']} — 픽셀 비교만 사용)")

        # 같은 화면이 반복되면(스크롤 끝) 더 찍지 않습니다 — 시간·용량 절약
        if prev_png is not None and parsed["items"] and parsed["items"] == prev_items \
                and (ratio or 0.0) < float(detect["pixel_diff_threshold"]):
            stable += 1
            if stable >= int(timing["stable_stop"]):
                log(f"    · 화면이 더 안 바뀜 → 스크롤 종료")
                break
        else:
            stable = 0

        prev_items = parsed["items"]
        prev_png = png_path

        if index < scrolls and time.monotonic() < deadline:
            adb.swipe_up(int(timing["swipe_ms"]), float(timing["swipe_fraction"]))
            jitter(rng, float(timing["jitter_min"]), float(timing["jitter_max"]), log)

    record["took_sec"] = round(time.monotonic() - started, 2)
    if not record["shots"] and record["status"] == "OK":
        record.update(status="ERROR", error="캡처된 화면이 없습니다.")
    return record


def find_previous_run(day_root: pathlib.Path, current: pathlib.Path) -> pathlib.Path | None:
    runs = sorted(p for p in day_root.glob("run_*") if p.is_dir() and p.resolve() != current.resolve())
    if runs:
        return runs[-1]
    older_days = sorted(p for p in day_root.parent.glob("android_*") if p.is_dir() and p != day_root)
    for day in reversed(older_days):
        runs = sorted(p for p in day.glob("run_*") if p.is_dir())
        if runs:
            return runs[-1]
    return None


def load_index(run_dir: pathlib.Path | None) -> dict | None:
    if not run_dir:
        return None
    path = run_dir / "index.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def compare_with_previous(records: list[dict], prev: dict | None, prev_dir: pathlib.Path | None,
                          cur_dir: pathlib.Path, threshold: float) -> dict:
    """이번 실행 결과를 직전 실행 index.json 과 비교해 각 화면에 변화 유무를 붙입니다."""
    summary = {"compared_with": None, "changed_shots": 0, "new_shots": 0, "unchanged": 0}
    if not prev or not prev_dir:
        return summary
    summary["compared_with"] = prev.get("run_at", "")
    prev_shots: dict[tuple[str, str], dict] = {}
    prev_by_index: dict[tuple[str, int], dict] = {}
    for app in prev.get("apps", []):
        for shot in app.get("shots", []):
            prev_shots[(app["key"], shot["label"])] = shot
            prev_by_index[(app["key"], shot["screen"])] = shot
    for app in records:
        for shot in app.get("shots", []):
            old = prev_shots.get((app["key"], shot["label"])) or prev_by_index.get((app["key"], shot["screen"]))
            if not old:
                shot["vs_previous"] = {"pixel_ratio": None, "text_diff": None, "changed": True,
                                       "reason": "직전 실행에 같은 화면 없음"}
                summary["new_shots"] += 1
                continue
            blocked = shot["screen_kind"] != "OK" or old.get("screen_kind", "OK") != "OK"
            diff = text_diff(old.get("texts", []), shot["texts"])
            ratio = None if blocked else pixel_change_ratio(prev_dir / old["png"],
                                                            cur_dir / shot["png"])
            changed = (not blocked) and ((ratio or 0.0) >= threshold or diff["changed"])
            shot["vs_previous"] = {
                "pixel_ratio": round(ratio, 5) if ratio is not None else None,
                "text_diff": diff,
                "changed": bool(changed),
                "reason": "보안/단색 화면이라 비교 제외" if blocked else "",
            }
            if changed:
                summary["changed_shots"] += 1
            else:
                summary["unchanged"] += 1
    return summary


def write_summary(run_dir: pathlib.Path, run_at: dt.datetime, info: dict, records: list[dict],
                  comp: dict, argv: list[str]) -> pathlib.Path:
    lines: list[str] = []
    ok_apps = [r for r in records if r["status"] == "OK"]
    failed = [r for r in records if r["status"] != "OK"]
    shots = [s for r in records for s in r.get("shots", [])]
    secured = [s for s in shots if s["screen_kind"] == "FLAG_SECURE_BLOCKED"]
    changed = [s for s in shots if (s.get("vs_previous") or {}).get("changed")]

    lines.append(f"# 안드로이드 앱 캡처 — {run_at:%Y-%m-%d %H:%M}")
    lines.append("")
    device = info.get("device") or {}
    model = " ".join(x for x in (device.get("maker"), device.get("model")) if x) or "알 수 없음"
    lines.append(f"- 기기: **{model}** (Android {device.get('android', '?')} / API {device.get('sdk', '?')})"
                 f" · 화면 {info.get('screen_size', '?')}")
    lines.append(f"- 실행: 앱 {len(records)}개 중 성공 {len(ok_apps)}개"
                 + (f", 실패 {len(failed)}개" if failed else "")
                 + f" · 캡처 {len(shots)}장")
    if comp.get("compared_with"):
        lines.append(f"- 직전 실행: {comp['compared_with']} → 변경 {comp['changed_shots']}장"
                     f" · 그대로 {comp['unchanged']}장 · 새 화면 {comp['new_shots']}장")
    else:
        lines.append("- 직전 실행: 없음(이번이 기준선)")
    if secured:
        names = ", ".join(sorted({s.get("app_name", "") for s in secured if s.get("app_name")}))
        who = f" ({names})" if names else ""
        lines.append(f"- ⚠️ 보안 화면(FLAG_SECURE)으로 검게 나온 캡처 {len(secured)}장{who}"
                     " — 정상 동작이고 비교에서 제외했습니다.")
    lines.append("")

    if changed:
        lines.append("## 바뀐 화면")
        lines.append("")
        lines.append("| 앱 | 화면 | 픽셀 변화 | 텍스트 추가 | 텍스트 삭제 |")
        lines.append("|---|---|---|---|---|")
        for shot in changed:
            vs = shot["vs_previous"]
            ratio = f"{vs['pixel_ratio'] * 100:.2f}%" if vs.get("pixel_ratio") is not None else "—"
            added = ", ".join(vs["text_diff"]["added"][:4]) or "—"
            removed = ", ".join(vs["text_diff"]["removed"][:4]) or "—"
            app_name = next((r["name"] for r in records if r["key"] == shot.get("app_key")), "")
            lines.append(f"| {app_name} | {shot['label']} | {ratio} | {added} | {removed} |")
        lines.append("")

    lines.append("## 앱별 상세")
    for rec in records:
        mark = "✅" if rec["status"] == "OK" else "⚠️"
        lines.append("")
        lines.append(f"### {mark} {rec['name']} — `{rec['package']}` · "
                     f"{STATUS_KO.get(rec['status'], rec['status'])} · {rec['took_sec']}초")
        if rec["error"]:
            lines.append(f"> {rec['error']}")
        if rec.get("shots"):
            lines.append("")
            lines.append("| 화면 | 판정 | 밝기(평균/표준편차) | 텍스트 | 직전 대비 |")
            lines.append("|---|---|---|---|---|")
            for shot in rec["shots"]:
                vs = shot.get("vs_previous") or {}
                if shot["screen_kind"] != "OK":
                    compare_txt = "비교 제외"
                elif not vs:
                    compare_txt = "기준선"
                elif vs.get("changed"):
                    parts = []
                    if vs.get("pixel_ratio") is not None:
                        parts.append(f"픽셀 {vs['pixel_ratio'] * 100:.2f}%")
                    diff = vs.get("text_diff") or {}
                    if diff.get("added"):
                        parts.append(f"+{len(diff['added'])}")
                    if diff.get("removed"):
                        parts.append(f"-{len(diff['removed'])}")
                    if diff.get("order_changed"):
                        parts.append("순서변경")
                    compare_txt = "**변경** " + " ".join(parts)
                else:
                    compare_txt = "그대로"
                lines.append(f"| {shot['label']} | {STATUS_KO.get(shot['screen_kind'], shot['screen_kind'])} "
                             f"| {shot['mean']:.1f}/{shot['stddev']:.1f} | {shot['text_count']}개 | {compare_txt} |")
        elif rec["status"] != "OK":
            hint = ""
            if rec["status"] == "NOT_INSTALLED":
                hint = " 앱을 폰에 설치한 뒤 다시 실행하세요."
            lines.append(f"- (캡처 없음){hint}")

    lines.append("")
    lines.append("## 다음에 볼 것")
    lines.append("")
    if changed:
        lines.append("- 위 '바뀐 화면'의 PNG 를 열어 무엇이 바뀌었는지 확인 → `추정 가설` 한 줄로 적기")
    if secured:
        lines.append("- 보안 화면 앱은 캡처 대신 웹·스토어 릴리즈 노트로 보완 (가이드 7장)")
    if failed:
        lines.append("- ⚠️ 실패한 앱: " + ", ".join(f"{r['name']}({r['status']})" for r in failed))
    if not changed and not failed:
        lines.append("- 큰 변화 없음 — 이번 주는 넘어가도 됩니다.")
    lines.append("")
    lines.append(f"<sub>명령: `{' '.join(['python3', 'android_capture.py', *argv])}`</sub>")

    path = run_dir.parent / f"summary_{run_at:%Y%m%d-%H%M%S}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def build_sheet_rows(records: list[dict], run_at: dt.datetime, run_dir: pathlib.Path) -> list[dict]:
    """바뀐 화면만 main.py 와 같은 행 구조로 뽑아 둡니다(시트에 붙여 넣거나 합칠 때 사용)."""
    base = run_dir.parent.parent          # output/
    rows = []
    for app in records:
        for shot in app.get("shots", []):
            vs = shot.get("vs_previous") or {}
            if not vs.get("changed"):
                continue
            diff = vs.get("text_diff") or {}
            parts = []
            if vs.get("pixel_ratio") is not None:
                parts.append(f"픽셀 변화 {vs['pixel_ratio'] * 100:.2f}%")
            if diff.get("added"):
                parts.append(f"+{len(diff['added'])} ({', '.join(diff['added'][:5])})")
            if diff.get("removed"):
                parts.append(f"-{len(diff['removed'])} ({', '.join(diff['removed'][:5])})")
            if diff.get("order_changed"):
                parts.append("순서 변경")
            rows.append({
                "uid": f"app:{app['key']}:{shot['label']}:{run_at:%Y%m%d-%H%M}",
                "company": app["name"],
                "channel": "app_snapshot",
                "kind": "ui_change",
                "title": f"{app['name']} {shot['label']} 화면 변경",
                "summary": ", ".join(parts) or "변경 감지",
                "source_url": f"android://{app['package']}/{shot['label']}",
                "published_at": f"{run_at:%Y-%m-%d %H:%M}",
                "confidence": "하",
                "png": str((run_dir / shot["png"]).relative_to(base)),
                "meta": {"screen_kind": shot["screen_kind"], "texts": shot.get("core_texts", [])},
            })
    return rows


def notify_slack(text: str) -> None:
    webhook = os.environ.get("SLACK_WEBHOOK", "").strip()
    if not webhook:
        return
    try:
        payload = json.dumps({"text": text}).encode("utf-8")
        req = urllib.request.Request(webhook, data=payload,
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as exc:  # noqa: BLE001 - 알림 실패는 본 작업을 막지 않음
        print(f"  (Slack 알림 실패: {exc})", file=sys.stderr)


def prune_runs(day_root: pathlib.Path, keep: int) -> None:
    if keep <= 0:
        return
    runs = sorted(p for p in day_root.glob("run_*") if p.is_dir())
    for old in runs[:-keep]:
        for item in sorted(old.rglob("*"), reverse=True):
            try:
                item.unlink() if item.is_file() else item.rmdir()
            except OSError:
                pass
        try:
            old.rmdir()
        except OSError:
            pass


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="안드로이드 공기계 ADB 앱 자동 캡처 & UI 변화 감지",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="예) python3 android_capture.py --only toss,baemin --scrolls 1")
    parser.add_argument("--config", default=str(ROOT / "android_config.yaml"))
    parser.add_argument("--adb", default=None, help="adb 실행 파일 경로(기본: 설정값 또는 adb)")
    parser.add_argument("--serial", default=None, help="기기 여러 대일 때 지정 (adb devices 의 앞 열)")
    parser.add_argument("--only", default="", help="앱 key/이름을 콤마로 (예: toss,baemin)")
    parser.add_argument("--scrolls", type=int, default=None, help="앱당 스크롤 횟수(0~3)")
    parser.add_argument("--out", default=None, help="출력 루트(기본: output)")
    parser.add_argument("--no-demo-mode", action="store_true", help="상태바 고정(데모 모드) 끄기")
    parser.add_argument("--no-wake", action="store_true", help="화면 자동 깨우기 끄기")
    parser.add_argument("--no-diff", action="store_true", help="직전 실행 비교 생략")
    parser.add_argument("--no-notify", action="store_true", help="Slack 알림 생략")
    parser.add_argument("--seed", type=int, default=None, help="랜덤 지터 시드(테스트용)")
    parser.add_argument("--list", action="store_true", help="설정된 앱과 기기 연결 상태만 출력")
    parser.add_argument("--self-test", action="store_true", help="폰 없이 내장 테스트만 실행")
    parser.add_argument("--verbose", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.self_test:
        return run_self_test()

    try:
        cfg = load_config(args.config)
    except FileNotFoundError:
        print(f"설정 파일이 없습니다: {args.config}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"설정 파일을 읽지 못했습니다({args.config}): {exc}", file=sys.stderr)
        return 2

    adb_cfg = cfg["adb"]
    adb = Adb(binary=args.adb or adb_cfg["binary"], serial=args.serial or adb_cfg["serial"],
              command_timeout=adb_cfg["command_timeout"])
    try:
        apps = select_apps(cfg, args.only)
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return 2

    if args.scrolls is not None:
        for app in apps:
            app["scrolls"] = max(0, min(3, args.scrolls))

    # --list: 앱 목록 + 연결 상태만
    if args.list:
        try:
            serial = adb.check_ready()
        except AdbError as exc:
            print(f"[기기] 연결 안 됨 — {exc.message}", file=sys.stderr)
            print(exc.hint, file=sys.stderr)
            print("\n[설정된 앱]")
            for app in cfg["apps"]:
                print(f"  - {app['name']:8s} {app['package']:28s} enabled={app['enabled']}")
            return 1
        info = adb.device_info()
        print(f"[기기] {serial} · {info.get('maker')} {info.get('model')} · Android "
              f"{info.get('android')} (API {info.get('sdk')})")
        width, height = adb.screen_size()
        print(f"[화면] {width}x{height}")
        print("[앱]")
        for app in cfg["apps"]:
            installed = adb.is_installed(app["package"])
            flag = "enabled" if app["enabled"] else "disabled"
            secure = " · 보안화면 예상" if app["secure_expected"] else ""
            print(f"  - {app['name']:8s} {app['package']:28s} {flag:8s}"
                  f" {'설치됨' if installed else '미설치'}{secure}")
        return 0

    try:
        serial = adb.check_ready()
    except AdbError as exc:
        print(f"✗ {exc.message}", file=sys.stderr)
        if exc.hint:
            print(exc.hint, file=sys.stderr)
        notify_slack(f"[android_capture] 기기 연결 실패: {exc.message}")
        return 1

    run_at = now_kst()
    out_root = pathlib.Path(args.out or cfg["output"]["dir"]) / f"android_{run_at:%Y%m%d}"
    run_dir = out_root / f"run_{run_at:%H%M%S}"
    run_dir.mkdir(parents=True, exist_ok=True)

    rng = random.Random(args.seed)
    device_info = {"serial": serial, **adb.device_info()}
    width, height = adb.screen_size()
    print(f"기기 {device_info.get('maker')} {device_info.get('model')} · Android "
          f"{device_info.get('android')} · {width}x{height} · {len(apps)}개 앱 캡처 시작")

    if cfg["capture"]["wake"] and not args.no_wake:
        try:
            awake = adb.ensure_awake(bool(cfg["capture"]["keep_awake"]))
            if awake["woke"]:
                print("  · 꺼진 화면을 깨웠습니다")
        except AdbError as exc:
            print(f"  ! 화면 깨우기 실패: {exc.message}", file=sys.stderr)

    demo = bool(cfg["capture"]["demo_mode"]) and not args.no_demo_mode
    if demo:
        try:
            adb.demo_mode(True, clock=f"{run_at:%H%M}")
        except AdbError:
            demo = False

    records: list[dict] = []
    exit_code = 0
    try:
        for app in apps:
            try:
                record = capture_app(adb, app, run_dir, cfg, rng, args.verbose)
            except AdbError as exc:
                # 캡처 도중 기기가 빠지거나 adb가 죽은 경우 — 남은 앱까지 헛돌지 않게 정리
                record = {"key": app["key"], "name": app["name"], "package": app["package"],
                          "status": "ERROR", "error": exc.message, "took_sec": 0.0, "shots": []}
                print(f"  ! {app['name']}: {exc.message}")
                if exc.hint:
                    print("    " + exc.hint.replace("\n", "\n    "))
                records.append(record)
                exit_code = 2
                try:
                    adb.check_ready()
                except AdbError as lost:
                    print(f"  ✗ 기기 연결이 끊겼습니다 — 남은 앱은 건너뜁니다. ({lost.message})")
                    break
                continue
            records.append(record)
            if record["status"] != "OK":
                exit_code = 2
    except KeyboardInterrupt:
        print("\n중단했습니다(캡처한 것까지는 저장합니다).")
        exit_code = 130

    prev_dir = None if args.no_diff else find_previous_run(out_root, run_dir)
    prev = load_index(prev_dir)
    comp = compare_with_previous(records, prev, prev_dir, run_dir,
                                 float(cfg["detect"]["pixel_diff_threshold"]))

    for record in records:
        for shot in record["shots"]:
            shot["app_key"] = record["key"]
            shot["app_name"] = record["name"]

    index = {
        "run_at": f"{run_at:%Y-%m-%d %H:%M:%S}",
        "run_dir": str(run_dir),
        "device": device_info,
        "screen_size": f"{width}x{height}",
        "demo_mode": demo,
        "apps": records,
        "comparison": comp,
    }
    (run_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    summary_path = write_summary(run_dir, run_at, index, records, comp, argv or sys.argv[1:])
    sheet_rows = build_sheet_rows(records, run_at, run_dir)
    if sheet_rows:
        (run_dir.parent / f"rows_{run_at:%Y%m%d-%H%M%S}.json").write_text(
            json.dumps(sheet_rows, ensure_ascii=False, indent=2), encoding="utf-8")
    prune_runs(out_root, int(cfg["output"]["keep_runs"]))

    shots = [s for r in records for s in r.get("shots", [])]
    print(f"\n완료: 캡처 {len(shots)}장 · 앱 {len(records)}개"
          f" (성공 {sum(1 for r in records if r['status'] == 'OK')})")
    print(f"  결과 폴더 : {run_dir}")
    print(f"  요약      : {summary_path}")
    if sheet_rows:
        print(f"  시트용 행 : {run_dir.parent / f'rows_{run_at:%Y%m%d-%H%M%S}.json'} ({len(sheet_rows)}건)")

    if not args.no_notify:
        failed = [r for r in records if r["status"] != "OK"]
        if failed or exit_code != 0:
            notify_slack("[android_capture] 실패: " + ", ".join(f"{r['name']}({r['status']})"
                                                               for r in failed))
    return exit_code


# ── 내장 테스트 ─────────────────────────────────────────────────────────────
def run_self_test() -> int:
    test_file = ROOT / "tests" / "test_android_capture.py"
    if not test_file.exists():
        print(f"테스트 파일이 없습니다: {test_file}", file=sys.stderr)
        return 2
    proc = subprocess.run([sys.executable, str(test_file), "-v"], cwd=str(ROOT))
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
