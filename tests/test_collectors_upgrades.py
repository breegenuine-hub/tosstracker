"""수집기 보완 기능(5개 버그 수정 + R7 리뷰 수집기) 단위 테스트."""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import main as tracker_main
from collectors import github_org, itunes, jobs, news, reviews, snapshot


class TestUpgrades(unittest.TestCase):
    def test_no_personal_email_in_default_ua(self):
        from lib import fetch
        self.assertNotIn("@gmail.com", fetch.DEFAULT_UA)

    def test_itunes_detects_screenshot_and_size_and_rating_changes(self):
        fake_resp = MagicMock()
        fake_resp.json.return_value = {
            "results": [{
                "trackId": 839333328,
                "trackName": "토스",
                "version": "5.287.0",
                "currentVersionReleaseDate": "2026-11-27T00:00:00Z",
                "releaseNotes": "안정성 개선",
                "fileSizeBytes": "240000000",
                "averageUserRating": 4.50,
                "userRatingCount": 120000,
                "minimumOsVersion": "15.0",
                "screenshotUrls": ["https://img/new1.png", "https://img/new2.png"],
                "trackViewUrl": "https://apps.apple.com/kr/app/id839333328",
                "bundleId": "viva.republica.toss",
            }]
        }
        prev = {
            "toss": {
                "version": "5.287.0",
                "bytes": "200000000",
                "shots_hash": "oldhash12345",
                "rating": 4.70,
            }
        }
        nxt = {}
        with patch("collectors.itunes.get", return_value=fake_resp):
            rows = itunes.collect([{"key": "toss", "name": "토스", "itunes_id": 839333328}],
                                  prev_state=prev, next_state=nxt)
        self.assertEqual(len(rows), 2)
        self.assertIn("스크린샷 교체 감지", rows[0]["summary"])
        self.assertIn("용량 급변 +20.0%", rows[0]["summary"])
        self.assertIn("평점 변화 4.70→4.50", rows[0]["summary"])
        self.assertEqual(rows[1]["kind"], "store_asset_change")
        self.assertEqual(nxt["toss"]["version"], "5.287.0")

    def test_news_infers_company_and_applies_when_7d(self):
        fake_feed = MagicMock()
        fake_feed.entries = [{
            "link": "https://news.example/1",
            "title": "토스 신규 실험",
            "summary": "요약",
            "published": "Fri, 27 Nov 2026 09:00:00 GMT",
        }]
        with patch("collectors.news.feedparser.parse", return_value=fake_feed) as mock_parse:
            rows = news.collect(["토스 실험 OR A/B", "이커머스 MAU"], per_query=5, when="7d")
        self.assertEqual(rows[0]["company"], "토스")
        self.assertEqual(rows[1]["company"], "업계")
        called_url = mock_parse.call_args_list[0].args[0]
        self.assertIn("when%3A7d", called_url)

    def test_reviews_summary_and_collect(self):
        fake_reviews = [
            {"rating": 1, "title": "", "content": "배달비도 비싸고 결제 오류나요",
             "version": "16.33.0", "updated": "2026-11-28"},
            {"rating": 5, "title": "", "content": "빠릅니다",
             "version": "16.33.0", "updated": "2026-11-27"},
        ]
        with patch("collectors.reviews._fetch_play_reviews", return_value=fake_reviews), \
             patch.dict("sys.modules", {"google_play_scraper": MagicMock()}):
            rows = reviews.collect([{"key": "baemin", "name": "배민", "play_id": "com.sampleapp"}])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["channel"], "app_reviews")
        self.assertIn("최근 2건", rows[0]["summary"])
        self.assertIn("1~2점 50.0%", rows[0]["summary"])
        self.assertEqual(rows[0]["meta"]["keyword_counts"]["오류/버그"], 1)
        self.assertEqual(rows[0]["meta"]["keyword_counts"]["결제/정산"], 1)

    def test_to_sheet_row_prepends_normalized_publish_date(self):
        row = {
            "company": "토스",
            "channel": "news",
            "kind": "market",
            "title": "기사",
            "summary": "내용",
            "published_at": "Fri, 27 Nov 2026 15:30:00 GMT",
            "source_url": "https://example.com",
            "uid": "news:123",
        }
        sheet_row = tracker_main.to_sheet_row(row, "2026-11-28 19:00", domain_map={"토스": "금융"})
        self.assertEqual(sheet_row[5], "[2026-11-28] 내용")
        self.assertEqual(sheet_row[12], "금융")

    def test_load_android_rows_from_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "rows_20261128-100000.json"
            p.write_text(json.dumps([{"uid": "app:baemin:home:1", "company": "배민"}]), encoding="utf-8")
            rows = tracker_main.load_android_rows(tmp)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["uid"], "app:baemin:home:1")

    def test_snapshot_passes_threshold_to_compare(self):
        with tempfile.TemporaryDirectory() as tmp:
            shot_data = {"png": pathlib.Path(tmp) / "cur.png", "text": "a", "text_hash": "1", "stamp": "20261128-1900"}
            with patch("collectors.snapshot.shoot", return_value=shot_data), \
                 patch("collectors.snapshot._previous", return_value=(pathlib.Path(tmp) / "prev.png", "a")), \
                 patch("collectors.snapshot.compare", return_value={"changed": False, "pixel_ratio": 0.0, "text_changed": False}) as mock_cmp, \
                 patch.dict("sys.modules", {"playwright": MagicMock()}):
                snapshot.collect([{"key": "toss", "name": "토스", "web": ["https://toss.im/"]}],
                                 out_dir=tmp, threshold=0.02)
            self.assertEqual(mock_cmp.call_args.kwargs.get("threshold"), 0.02)

    def test_jobs_collector_summarizes_and_detects_new_roles(self):
        fake_jobs = [
            {"id": "1", "title": "Data Analyst (그로스 실험)", "url": "https://ex/1"},
            {"id": "2", "title": "상품 가격 전략(B마트)", "url": "https://ex/2"},
            {"id": "3", "title": "총무 담당자", "url": "https://ex/3"},
        ]
        prev = {"baemin": {"focus_ids": ["1"]}}
        nxt = {}
        with patch.dict("collectors.jobs.FETCHERS", {"baemin": lambda **kw: (fake_jobs, "https://ex/")}):
            rows = jobs.collect([{"key": "baemin", "name": "배민", "career_source": "baemin"}],
                                prev_state=prev, next_state=nxt)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["channel"], "career_jd")
        self.assertIn("전체 3건 중 데이터·프로덕트·그로스 2건", rows[0]["summary"])
        self.assertIn("신규 핵심 +1건(상품 가격 전략(B마트))", rows[0]["summary"])
        self.assertEqual(nxt["baemin"]["focus_ids"], ["1", "2"])

    def test_github_org_filters_recent_non_fork_repos(self):
        import datetime
        recent = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=2)).strftime("%Y-%m-%dT00:00:00Z")
        fake_resp = MagicMock()
        fake_resp.json.return_value = [
            {"name": "active-sdk", "archived": False, "fork": False, "pushed_at": recent,
             "language": "TypeScript", "stargazers_count": 420, "description": "새 SDK",
             "html_url": "https://github.com/toss/active-sdk"},
            {"name": "old-repo", "archived": False, "fork": False, "pushed_at": "2020-01-01T00:00:00Z",
             "language": "Python", "stargazers_count": 1, "description": "old",
             "html_url": "https://github.com/toss/old-repo"},
            {"name": "forked", "archived": False, "fork": True, "pushed_at": recent,
             "language": "Go", "stargazers_count": 5, "description": "fork",
             "html_url": "https://github.com/toss/forked"},
        ]
        with patch("collectors.github_org.get", return_value=fake_resp):
            rows = github_org.collect([{"key": "toss", "name": "토스", "github_org": "toss"}])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["channel"], "github_org")
        self.assertIn("toss/active-sdk", rows[0]["title"])


if __name__ == "__main__":
    unittest.main()
