"""쇼츠 배경 고갈 방지(tsk_12c7c9ffc6) 단위 시험:
1) Pixabay 2~3페이지 검색(page 파라미터) 및 조기 종료
2) 대체 검색어는 서울/한국 태그 있는 영상만 허용 (외국 도시 차단)
3) 새 배경 고갈 시 이력에서 가장 오래된 배경 재사용(LRU 회전 + 같은 편 중복 금지)
4) 단색 대체 화면 금지: 배경 0개면 NoBackgroundError로 중단, 업로드 차단 및 실패 보고
5) 내려받기 실패/빈 URL 건너뛰기 및 위키미디어 사진 재사용 폴백
"""
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import make_short  # noqa: E402
import visuals  # noqa: E402


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def make_hit(hid, tags, views=100, duration=12, url=None):
    return {
        "id": hid,
        "tags": tags,
        "views": views,
        "duration": duration,
        "user": f"author_{hid}",
        "videos": {
            "medium": {
                "url": f"https://cdn.pixabay.test/v/{hid}.mp4" if url is None else url,
                "width": 1280,
                "height": 720,
            }
        },
    }


class MakeShortBackgroundTest(unittest.TestCase):
    def setUp(self):
        self._orig_cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        make_short._bg_cache.clear()
        make_short._bg_meta.clear()
        make_short._history[:] = []
        make_short._blocked.clear()
        make_short._used.clear()
        make_short._job_used.clear()
        make_short._batch_used.clear()
        make_short._run_new.clear()
        make_short._credits.clear()
        make_short._wc_credits.clear()
        visuals._cache.clear()
        self._orig_hist_path = make_short.HIST_PATH
        make_short.HIST_PATH = os.path.join(self._tmp.name, "clip_history.json")

    def tearDown(self):
        make_short.HIST_PATH = self._orig_hist_path
        os.chdir(self._orig_cwd)
        self._tmp.cleanup()

    def _mock_urlopen(self, pages_by_query, video_bytes=None, fail_download_ids=()):
        calls = []
        payload = video_bytes if video_bytes is not None else (b"V" * 2048)

        def fake_open(req, timeout=0):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "pixabay.com/api/videos" in url:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                q = qs.get("q", [""])[0]
                page = int(qs.get("page", ["1"])[0])
                calls.append((q, page))
                q_pages = pages_by_query.get(q, {})
                hits = q_pages.get(page, [])
                total = sum(len(v) for v in q_pages.values())
                return FakeResp(json.dumps({"totalHits": total, "hits": hits}).encode())
            for fid in fail_download_ids:
                if f"/{fid}.mp4" in url:
                    raise OSError("download error")
            return FakeResp(payload)

        return fake_open, calls

    def test_source_has_no_solid_color_fallback(self):
        src_path = os.path.join(os.path.dirname(__file__), "..", "scripts", "make_short.py")
        with open(src_path, encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("color=c=0x1a1a2e", src)
        self.assertNotIn('"city skyline"', src)
        self.assertTrue(all("seoul" in q or "korea" in q for q in make_short.FALLBACK_QUERIES))

    def test_pagination_searches_page_2_and_3_when_page_1_exhausted(self):
        p1 = [make_hit(1000 + i, "seoul, city, street", views=500 - i) for i in range(50)]
        p2 = [make_hit(2000 + i, "seoul, city, night", views=500 - i) for i in range(50)]
        p3 = [make_hit(3001, "seoul, city, skyline", views=999)]
        # 1~2페이지 100개 전부 이미 이력에 있음 → 3페이지에서 새 영상(3001) 발견해야 함
        make_short._history[:] = [h["id"] for h in p1 + p2]
        make_short._blocked.update(make_short._history)
        make_short._used.update(make_short._blocked)

        fake_open, calls = self._mock_urlopen({"seoul city": {1: p1, 2: p2, 3: p3}})
        with mock.patch.dict(os.environ, {"PIXABAY_API_KEY": "test-key"}), \
             mock.patch.object(make_short.urllib.request, "urlopen", fake_open):
            path = make_short.pixabay_video("seoul city", 3.0)

        self.assertEqual(path, "bg_3001.mp4")
        self.assertEqual(calls, [("seoul city", 1), ("seoul city", 2), ("seoul city", 3)])
        self.assertIn(3001, make_short._job_used)

    def test_pagination_stops_early_when_page_1_has_fresh_or_fewer_than_50(self):
        p1 = [make_hit(4001, "seoul, city, tower", views=200)]
        fake_open, calls = self._mock_urlopen({"seoul city": {1: p1}})
        with mock.patch.dict(os.environ, {"PIXABAY_API_KEY": "test-key"}), \
             mock.patch.object(make_short.urllib.request, "urlopen", fake_open):
            path = make_short.pixabay_video("seoul city", 3.0)

        self.assertEqual(path, "bg_4001.mp4")
        self.assertEqual(calls, [("seoul city", 1)])

    def test_fallback_rejects_foreign_city_and_accepts_korea_tagged_only(self):
        # 원검색어(gwanghwamun)는 0건 → 대체 검색어(seoul city)에서 외국 도시(태그에 seoul/korea 없음)는 제외되고 한국 영상만 선택
        pages = {
            "gwanghwamun": {1: []},
            "seoul city": {
                1: [
                    make_hit(5001, "city, skyline, coast, miami, ocean", views=99999),
                    make_hit(5002, "tokyo, city, skyline, japan", views=88888),
                    make_hit(5003, "seoul, city, korea, skyline", views=100),
                ]
            },
        }
        fake_open, _ = self._mock_urlopen(pages)
        with mock.patch.dict(os.environ, {"PIXABAY_API_KEY": "test-key"}), \
             mock.patch.object(make_short.urllib.request, "urlopen", fake_open):
            path = make_short.pixabay_video("gwanghwamun", 3.0)

        self.assertEqual(path, "bg_5003.mp4")

    def test_primary_keyword_allows_non_korea_topic_videos(self):
        pages = {"newspaper": {1: [make_hit(6001, "newspaper, press, reading", views=300)]}}
        fake_open, _ = self._mock_urlopen(pages)
        with mock.patch.dict(os.environ, {"PIXABAY_API_KEY": "test-key"}), \
             mock.patch.object(make_short.urllib.request, "urlopen", fake_open):
            path = make_short.pixabay_video("newspaper", 3.0)

        self.assertEqual(path, "bg_6001.mp4")

    def test_recycles_oldest_clip_when_all_fresh_exhausted_and_rotates_lru(self):
        # 528개 이력 모사: 7001(가장 오래됨, 인덱스 0), 7002(인덱스 1), 7003(최신, 인덱스 527)
        filler = list(range(90000, 90525))
        make_short._history[:] = [7001, 7002] + filler + [7003]
        make_short._blocked.update(make_short._history)
        make_short._used.update(make_short._blocked)

        pages = {
            "gwanghwamun": {1: []},
            "seoul city": {
                1: [
                    make_hit(7003, "seoul, city, traffic", views=99999),
                    make_hit(7002, "seoul, city, night", views=50000),
                    make_hit(7001, "seoul, city, skyline", views=10),
                ]
            },
        }
        fake_open, _ = self._mock_urlopen(pages)
        with mock.patch.dict(os.environ, {"PIXABAY_API_KEY": "test-key"}), \
             mock.patch.object(make_short.urllib.request, "urlopen", fake_open):
            # 조회수가 낮아도 가장 오래된 7001부터 재사용
            first = make_short.pixabay_video("gwanghwamun", 3.0)
            # 같은 편 두 번째 슬롯에서는 7001을 중복하지 않고 다음으로 오래된 7002를 선택
            second = make_short.pixabay_video("gwanghwamun", 3.0)

        self.assertEqual(first, "bg_7001.mp4")
        self.assertEqual(second, "bg_7002.mp4")
        self.assertEqual(make_short._job_used, [7001, 7002])

        # 업로드 후 이력 저장 시 재사용한 7001·7002가 맨 뒤(최근 사용)로 이동해 LRU 회전
        make_short._run_new.extend([7001, 7002])
        kept = make_short.save_history()
        self.assertEqual(kept[-2:], [7001, 7002])
        self.assertEqual(kept[0], 90000)
        self.assertEqual(len(kept), 528)

    def test_download_failure_skips_to_next_candidate(self):
        pages = {
            "seoul city": {
                1: [
                    make_hit(8001, "seoul, city, night", views=9000),
                    make_hit(8002, "seoul, city, night", views=8000, url=""),  # 빈 URL
                    make_hit(8003, "seoul, city, night", views=7000),
                ]
            }
        }
        fake_open, _ = self._mock_urlopen(pages, fail_download_ids=(8001,))
        with mock.patch.dict(os.environ, {"PIXABAY_API_KEY": "test-key"}), \
             mock.patch.object(make_short.urllib.request, "urlopen", fake_open), \
             mock.patch.object(make_short.random, "choice", lambda seq: seq[0]):
            path = make_short.pixabay_video("seoul city", 3.0)

        self.assertEqual(path, "bg_8003.mp4")
        self.assertFalse(os.path.exists("bg_8001.mp4"))

    def test_make_scene_raises_no_background_error_instead_of_solid_color(self):
        scene = {"text": "배경이 전혀 없는 장면입니다.", "keywords": "nonexistent_topic"}
        with mock.patch.object(make_short, "tts", return_value="edge-tts"), \
             mock.patch.object(make_short, "trim_silence", side_effect=lambda s, d: s), \
             mock.patch.object(make_short, "duration", return_value=4.0), \
             mock.patch.object(make_short, "write_ass"), \
             mock.patch.object(make_short, "pixabay_video", return_value=None), \
             mock.patch.object(make_short, "commons_clip", return_value=None):
            with self.assertRaises(make_short.NoBackgroundError):
                make_short.make_scene(0, scene, "제목", "+12%")

    def test_make_wide_scene_raises_no_background_error_instead_of_solid_color(self):
        scene = {"text": "주간 정리 배경 없음 테스트", "keywords": "nonexistent_topic"}
        with mock.patch.object(make_short, "tts", return_value="edge-tts"), \
             mock.patch.object(make_short, "duration", return_value=5.0), \
             mock.patch.object(make_short, "write_ass_wide"), \
             mock.patch.object(make_short, "pixabay_video", return_value=None):
            with self.assertRaises(make_short.NoBackgroundError):
                make_short.make_wide_scene(0, scene, "헤딩", "+5%", set())

    def test_main_aborts_upload_and_reports_failure_on_no_background(self):
        job_path = os.path.join(self._tmp.name, "jobs.json")
        jobs = [{"id": "sj_fail_bg", "script": {"title": "단색 금지 시험", "scenes": [{"text": "테스트", "keywords": "x"}]}}]
        with open(job_path, "w", encoding="utf-8") as f:
            json.dump(jobs, f, ensure_ascii=False)

        with mock.patch.object(sys, "argv", ["make_short.py", job_path]), \
             mock.patch.dict(os.environ, {"DRY_RUN": "no"}, clear=False), \
             mock.patch.object(make_short, "render", side_effect=make_short.NoBackgroundError("장면 1 배경 확보 실패(단색 금지)")), \
             mock.patch.object(make_short, "upload") as m_upload, \
             mock.patch.object(make_short, "report") as m_report:
            with self.assertRaises(SystemExit):
                make_short.main()

        m_upload.assert_not_called()
        m_report.assert_called_once()
        rep_id, rep_body = m_report.call_args[0]
        self.assertEqual(rep_id, "sj_fail_bg")
        self.assertFalse(rep_body["ok"])
        self.assertIn("NoBackgroundError", rep_body["error"])
        self.assertIn("단색 금지", rep_body["error"])

    def test_commons_clip_reuses_oldest_photo_when_allowed(self):
        old_hit = {
            "score": 1.0, "rank": 0, "id": "wc:111", "title": "Yeouido 2020.jpg",
            "url": "https://upload.wikimedia.test/111.jpg", "page": "https://commons/111",
            "artist": "tester", "license": "CC BY 4.0", "w": 1600, "h": 1000,
        }
        new_hit = {
            "score": 1.0, "rank": 1, "id": "wc:222", "title": "Yeouido 2024.jpg",
            "url": "https://upload.wikimedia.test/222.jpg", "page": "https://commons/222",
            "artist": "tester", "license": "CC BY 4.0", "w": 1600, "h": 1000,
        }
        make_short._history[:] = ["wc:111", "wc:222"]
        make_short._blocked.update(make_short._history)
        make_short._used.update(make_short._blocked)

        with mock.patch.object(make_short, "commons_photo", return_value=None), \
             mock.patch.object(make_short, "commons_search", return_value=[new_hit, old_hit]), \
             mock.patch.object(make_short.urllib.request, "urlopen", lambda req, timeout=0: FakeResp(b"J" * 2048)), \
             mock.patch.object(make_short, "still_clip", return_value="ph_0_0.mp4"):
            out = make_short.commons_clip("yeouido", 3.0, "0_0", allow_reuse=True)

        self.assertEqual(out, "ph_0_0.mp4")
        self.assertEqual(make_short._job_used, ["wc:111"])
        self.assertEqual(make_short._wc_credits[0]["id"], "wc:111")


if __name__ == "__main__":
    unittest.main(verbosity=2)
