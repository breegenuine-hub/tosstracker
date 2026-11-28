"""버전별 인터랙티브 HTML 앱 아카이브 생성기 단위 테스트."""

from __future__ import annotations

import pathlib
import tempfile
import unittest

import build_archive_html as arch


class TestArchiveHtml(unittest.TestCase):
    def test_parse_ui_nodes_extracts_bounds_and_targets(self):
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<hierarchy rotation="0">'
            '<node text="" class="android.widget.FrameLayout" bounds="[0,0][360,740]">'
            '<node text="타임세일" class="android.widget.Button" clickable="true" '
            'target-screen="detail" bounds="[16,160][344,266]" />'
            '</node></hierarchy>'
        )
        nodes = arch.parse_ui_nodes(xml, 360, 740)
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0]["text"], "타임세일")
        self.assertEqual(nodes[0]["target"], "detail")
        self.assertTrue(nodes[0]["clickable"])

    def test_demo_generation_and_html_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            demo_dir = arch.create_demo_dataset(pathlib.Path(tmp) / "demo")
            data = arch.collect_archive_data(demo_dir, blur_top_px=40, wireframe_only=False)
            self.assertEqual(len(data["apps"]), 1)
            self.assertEqual(len(data["apps"][0]["versions"]), 2)
            self.assertEqual(len(data["apps"][0]["versions"][0]["shots"]), 4)
            self.assertTrue(data["apps"][0]["versions"][0]["shots"][0]["image"].startswith("data:image/png;base64,"))

            out_html = arch.build_html(data, pathlib.Path(tmp) / "archive.html")
            text = out_html.read_text(encoding="utf-8")
            self.assertIn("TossTracker", text)
            self.assertIn("우리 동네 15분 타임세일", text)
            self.assertIn("배민실험실 AI 리뷰 요약", text)

    def test_wireframe_only_omits_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            demo_dir = arch.create_demo_dataset(pathlib.Path(tmp) / "demo")
            data = arch.collect_archive_data(demo_dir, wireframe_only=True)
            for ver in data["apps"][0]["versions"]:
                for shot in ver["shots"]:
                    self.assertEqual(shot["image"], "")
                    self.assertGreater(len(shot["nodes"]), 0)


if __name__ == "__main__":
    unittest.main()
