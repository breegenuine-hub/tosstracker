#!/usr/bin/env python3
"""android_capture.py 테스트 — 폰 없이 전부 돕니다.

  python3 tests/test_android_capture.py -v          (또는 python3 android_capture.py --self-test)

1) 검은 화면(FLAG_SECURE) 판별 단위 테스트
2) UI 텍스트 diff 단위 테스트
3) 설정 파일 파서(PyYAML ↔ 내장 파서) 일치 테스트
4) 가짜 adb(tests/fake_adb.py)로 전체 파이프라인 실행 테스트 + 직전 실행 비교
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import android_capture as ac  # noqa: E402

from PIL import Image, ImageDraw  # noqa: E402

FAKE_ADB = ROOT / "tests" / "fake_adb.py"

TEST_CONFIG = """\
adb:
  binary: adb
  serial: ""
  command_timeout: 20
timing:
  jitter_min: 0.01
  jitter_max: 0.02
  settle_after_launch: 0.01
  app_timeout: 30
  stable_stop: 2
  swipe_ms: 50
  swipe_fraction: 0.70
scrolls:
  default: 1
capture:
  demo_mode: false
  wake: true
  keep_awake: false
detect:
  black_mean_max: 12.0
  black_std_max: 3.0
  pixel_diff_threshold: 0.005
output:
  dir: output
  keep_runs: 3
apps:
  - key: baemin
    name: 배민
    package: com.sampleapp
    enabled: true
    scrolls: 1
  - key: toss
    name: 토스
    package: viva.republica.toss
    enabled: true
    scrolls: 0
    secure_expected: true
"""


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="android_capture_test_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


# ── 1) 검은 화면 판별 ────────────────────────────────────────────────────────
class ScreenDetectTest(TempDirCase):
    def _png(self, name: str, color=None, draw=None) -> pathlib.Path:
        path = self.tmp / name
        image = Image.new("RGB", (360, 740), color or (245, 245, 245))
        if draw:
            draw(ImageDraw.Draw(image))
        image.save(path)
        return path

    def test_pure_black_is_flag_secure(self):
        path = self._png("black.png", (0, 0, 0))
        info = ac.analyze_image(path)
        self.assertEqual(info["kind"], "FLAG_SECURE_BLOCKED")
        self.assertEqual(info["mean"], 0.0)
        self.assertLessEqual(info["stddev"], 3.0)

    def test_near_black_with_stray_pixels_is_flag_secure(self):
        def draw(d):
            d.rectangle([0, 0, 8, 8], fill=(40, 40, 40))  # 화면의 0.05% 정도만 밝음

        path = self._png("nearly_black.png", (2, 2, 2), draw)
        self.assertEqual(ac.analyze_image(path)["kind"], "FLAG_SECURE_BLOCKED")

    def test_white_blank_is_uniform_blank(self):
        path = self._png("white.png", (255, 255, 255))
        info = ac.analyze_image(path)
        self.assertEqual(info["kind"], "UNIFORM_BLANK")

    def test_dark_but_textured_is_ok(self):
        def draw(d):
            d.rectangle([20, 40, 330, 120], fill=(90, 90, 110))
            d.rectangle([20, 140, 330, 240], fill=(120, 100, 90))

        path = self._png("dark_ui.png", (16, 16, 20), draw)
        info = ac.analyze_image(path)
        self.assertEqual(info["kind"], "OK")
        self.assertGreater(info["stddev"], 3.0)

    def test_classify_thresholds_are_adjustable(self):
        # 표준편차 2.5 · 평균 40 → 기본값에서는 단색, 임계값을 올리면 보안 화면
        self.assertEqual(ac.classify_screen(40, 2.5), "UNIFORM_BLANK")
        self.assertEqual(ac.classify_screen(40, 2.5, black_std_max=5.0), "UNIFORM_BLANK")
        self.assertEqual(ac.classify_screen(10, 30.0, dark_ratio=0.99), "FLAG_SECURE_BLOCKED")

    def test_pillow_pixel_ratio_matches_lib_diff(self):
        a = self._png("a.png", (240, 240, 240))
        b = self._png("b.png", (0, 0, 0))
        pillow_ratio = ac.pil_pixel_change_ratio(a, b)
        self.assertGreater(pillow_ratio, 0.99)
        same = ac.pil_pixel_change_ratio(a, a)
        self.assertEqual(same, 0.0)


# ── 2) 텍스트 diff ──────────────────────────────────────────────────────────
class TextDiffTest(unittest.TestCase):
    def test_identical(self):
        diff = ac.text_diff(["배민", "치킨", "장바구니"], ["배민", "치킨", "장바구니"])
        self.assertFalse(diff["changed"])
        self.assertEqual(diff["added"], [])
        self.assertEqual(diff["removed"], [])

    def test_added_and_removed(self):
        diff = ac.text_diff(["배민", "치킨", "피자"], ["배민", "치킨", "족발"])
        self.assertTrue(diff["changed"])
        self.assertEqual(diff["added"], ["족발"])
        self.assertEqual(diff["removed"], ["피자"])

    def test_insertion_only(self):
        diff = ac.text_diff(["홈", "장바구니"], ["홈", "쿠폰받기", "장바구니"])
        self.assertTrue(diff["changed"])
        self.assertEqual(diff["added"], ["쿠폰받기"])
        self.assertEqual(diff["removed"], [])

    def test_order_change_detected(self):
        diff = ac.text_diff(["홈", "카테고리", "장바구니"], ["홈", "장바구니", "카테고리"])
        self.assertTrue(diff["order_changed"])
        self.assertTrue(diff["changed"])
        self.assertEqual(diff["added"], [])

    def test_duplicates_and_empty(self):
        self.assertFalse(ac.text_diff([], [])["changed"])
        self.assertTrue(ac.text_diff([], ["새 화면"])["changed"])
        self.assertFalse(ac.text_diff(["쿠폰", "쿠폰"], ["쿠폰", "쿠폰"])["changed"])


# ── 3) 설정 파서 · UI XML ───────────────────────────────────────────────────
class ConfigAndXmlTest(unittest.TestCase):
    def test_mini_yaml_matches_pyyaml_on_shipped_config(self):
        text = (ROOT / "android_config.yaml").read_text(encoding="utf-8")
        mini = ac.mini_yaml_load(text)
        self.assertEqual(len(mini["apps"]), 4)
        self.assertEqual(mini["apps"][3]["package"], "viva.republica.toss")
        self.assertEqual(mini["apps"][0]["scrolls"], 2)
        self.assertIs(mini["apps"][0]["enabled"], True)
        self.assertEqual(mini["timing"]["jitter_min"], 1.8)
        self.assertEqual(mini["capture"]["demo_mode"], True)
        self.assertEqual(mini["adb"]["serial"], "")
        try:
            import yaml
        except ImportError:  # PyYAML 이 없으면 여기까지
            return
        self.assertEqual(mini, yaml.safe_load(text))

    def test_load_config_applies_defaults(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        try:
            path = tmp / "c.yaml"
            path.write_text(TEST_CONFIG, encoding="utf-8")
            cfg = ac.load_config(path)
            self.assertEqual([a["key"] for a in cfg["apps"]], ["baemin", "toss"])
            self.assertEqual(cfg["timing"]["app_timeout"], 30)
            self.assertEqual(cfg["output"]["keep_runs"], 3)  # 기본값 유지
            self.assertNotIn("settle", cfg["timing"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_parse_ui_xml(self):
        xml = ('<?xml version="1.0" encoding="UTF-8"?><hierarchy rotation="0">'
               '<node text="" class="root"><node text="배민" class="t"/>'
               '<node text="" content-desc="닫기" class="b"/><node text="배민" class="t"/>'
               '</node></hierarchy>')
        parsed = ac.parse_ui_xml(xml)
        self.assertEqual(parsed["items"], ["배민", "닫기", "배민"])
        self.assertEqual(parsed["nodes"], 4)
        self.assertEqual(parsed["error"], "")
        self.assertIn("error", ac.parse_ui_xml(""))
        self.assertTrue(ac.parse_ui_xml("<hierarchy><node text='깨진")["error"].startswith("parse_error"))


# ── 4) 가짜 adb 로 전체 실행 ────────────────────────────────────────────────
class EndToEndTest(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.cfg = self.tmp / "cfg.yaml"
        self.cfg.write_text(TEST_CONFIG, encoding="utf-8")
        self.out = self.tmp / "out"
        self.adb_state = self.tmp / "adb_state"
        self.adb_state.mkdir()

    def _env(self, variant: str = "a", device_state: str = "device") -> dict:
        env = dict(os.environ)
        env.update({
            "FAKE_ADB_STATE": str(self.adb_state),
            "FAKE_ADB_VARIANT": variant,
            "FAKE_ADB_DEVICE_STATE": device_state,
            "PYTHONIOENCODING": "utf-8",
        })
        return env

    def _run(self, *extra: str, variant: str = "a", device_state: str = "device"):
        cmd = [sys.executable, str(ROOT / "android_capture.py"),
               "--config", str(self.cfg),
               "--adb", f"{sys.executable} {FAKE_ADB}",
               "--out", str(self.out), "--seed", "7", *extra]
        return subprocess.run(cmd, cwd=str(ROOT), env=self._env(variant, device_state),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)

    def test_full_pipeline_and_previous_run_comparison(self):
        first = self._run(variant="a")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)

        day_dirs = list(self.out.glob("android_*"))
        self.assertEqual(len(day_dirs), 1)
        day = day_dirs[0]
        runs = sorted(day.glob("run_*"))
        self.assertEqual(len(runs), 1)
        index = json.loads((runs[0] / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["device"]["model"], "SM-G950N")
        self.assertEqual(index["screen_size"], "360x740")
        self.assertIsNone(index["comparison"]["compared_with"])

        baemin = next(a for a in index["apps"] if a["key"] == "baemin")
        toss = next(a for a in index["apps"] if a["key"] == "toss")
        self.assertEqual(baemin["status"], "OK")
        self.assertEqual(len(baemin["shots"]), 2)          # 홈 + 스크롤 1회
        self.assertEqual(baemin["shots"][0]["screen_kind"], "OK")
        self.assertIn("치킨", baemin["shots"][0]["texts"])
        self.assertEqual(toss["status"], "OK")
        self.assertEqual(toss["shots"][0]["screen_kind"], "FLAG_SECURE_BLOCKED")

        for shot in baemin["shots"]:
            self.assertTrue((runs[0] / shot["png"]).exists())
            self.assertTrue((runs[0] / shot["text_file"]).exists())
        summary = sorted(day.glob("summary_*.md"))[-1].read_text(encoding="utf-8")
        self.assertIn("기준선", summary)
        self.assertIn("FLAG_SECURE", summary)
        self.assertIn("보안 화면", summary)

        # 두 번째 실행 — 배민 홈 문구가 '피자' → '족발' 로 바뀐 상황
        second = self._run(variant="b")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        runs = sorted(day.glob("run_*"))
        self.assertEqual(len(runs), 2)
        index2 = json.loads((runs[1] / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(index2["comparison"]["compared_with"], index["run_at"])
        self.assertEqual(index2["comparison"]["changed_shots"], 1)
        home = next(a for a in index2["apps"] if a["key"] == "baemin")["shots"][0]
        self.assertTrue(home["vs_previous"]["changed"])
        self.assertEqual(home["vs_previous"]["text_diff"]["added"], ["족발"])
        self.assertEqual(home["vs_previous"]["text_diff"]["removed"], ["피자"])
        toss2 = next(a for a in index2["apps"] if a["key"] == "toss")["shots"][0]
        self.assertIsNone(toss2["vs_previous"]["pixel_ratio"])   # 보안 화면은 비교 제외
        summary2 = sorted(day.glob("summary_*.md"))[-1].read_text(encoding="utf-8")
        self.assertIn("## 바뀐 화면", summary2)
        self.assertIn("족발", summary2)

        # 시트에 붙일 수 있는 행 파일도 바뀐 화면만큼 생겨야 함
        rows_files = sorted(day.glob("rows_*.json"))
        self.assertEqual(len(rows_files), 1)
        rows = json.loads(rows_files[0].read_text(encoding="utf-8"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["channel"], "app_snapshot")
        self.assertEqual(rows[0]["company"], "배민")
        self.assertIn("족발", rows[0]["summary"])
        self.assertTrue(rows[0]["png"].startswith("android_"))

    def test_only_filter_and_list(self):
        listed = self._run("--list")
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        self.assertIn("com.sampleapp", listed.stdout)
        self.assertIn("설치됨", listed.stdout)

        only = self._run("--only", "toss")
        self.assertEqual(only.returncode, 0, only.stdout + only.stderr)
        index = json.loads((sorted(self.out.glob("android_*/run_*/index.json"))[-1])
                           .read_text(encoding="utf-8"))
        self.assertEqual([a["key"] for a in index["apps"]], ["toss"])

    def test_unauthorized_device_exits_with_hint(self):
        result = self._run(device_state="unauthorized")
        self.assertEqual(result.returncode, 1)
        self.assertIn("unauthorized", result.stderr)
        self.assertIn("승인", result.stderr)

    def test_no_device_exits_with_hint(self):
        result = self._run(device_state="none")
        self.assertEqual(result.returncode, 1)
        self.assertIn("기기가 없습니다", result.stderr)
        self.assertIn("USB 디버깅", result.stderr)

    def test_not_installed_app_is_reported_not_fatal(self):
        cfg = TEST_CONFIG.replace("package: viva.republica.toss", "package: com.not.installed")
        self.cfg.write_text(cfg, encoding="utf-8")
        env = self._env("a")
        env["FAKE_ADB_MISSING_PKGS"] = "com.not.installed"
        result = subprocess.run(
            [sys.executable, str(ROOT / "android_capture.py"), "--config", str(self.cfg),
             "--adb", f"{sys.executable} {FAKE_ADB}", "--out", str(self.out), "--only", "toss"],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 2)  # 실패 앱은 있지만 치명적이진 않음
        index = json.loads((sorted(self.out.glob("android_*/run_*/index.json"))[-1])
                           .read_text(encoding="utf-8"))
        self.assertEqual(index["apps"][0]["status"], "NOT_INSTALLED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
