"""글로벌 AI 타임랩스 쇼츠(make_timelapse.py) 단위 시험 + 더미 클립 7개 FFmpeg 통합 시험.

실행:
  python -m unittest discover -s tests -v
(Windows 등에서 ffmpeg가 PATH에 없으면 FFMPEG_BIN 환경변수로 지정)
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import make_timelapse  # noqa: E402
import youtube_upload  # noqa: E402


def _has_ffmpeg():
    try:
        make_timelapse.find_ffmpeg()
        return True
    except FileNotFoundError:
        return False


def _make_dummy_clip(path, duration=2.0, width=720, height=1280, color="0x112233", freq=440):
    ffmpeg = make_timelapse.find_ffmpeg()
    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s={width}x{height}:r=30:d={duration}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency={freq}:sample_rate=48000:duration={duration}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-shortest",
        path,
    ]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"더미 클립 생성 실패: {p.stderr[-300:]}")


class TimelapseUnitTest(unittest.TestCase):
    def test_description_always_starts_with_ai_disclaimer(self):
        job = {
            "title": "Floating City Concept",
            "description": "Watch an ocean megastructure rise.",
            "hashtags": ["timelapse", "#Shorts", "#Timelapse"],
        }
        desc = make_timelapse.build_description(job)
        lines = desc.splitlines()
        self.assertEqual(lines[0], make_timelapse.AI_DISCLAIMER_LINE)
        self.assertIn("Watch an ocean megastructure rise.", desc)
        self.assertIn("#timelapse #Shorts", desc)
        # 중복 해시태그 제거 확인
        self.assertEqual(desc.lower().count("#timelapse"), 1)

    def test_description_does_not_duplicate_existing_disclaimer(self):
        job = {
            "title": "Test",
            "description": f"{make_timelapse.AI_DISCLAIMER_LINE}\n\nExtra details.",
            "hashtags": [],
        }
        desc = make_timelapse.build_description(job)
        self.assertEqual(desc.count(make_timelapse.AI_DISCLAIMER_LINE), 1)
        self.assertTrue(desc.startswith(make_timelapse.AI_DISCLAIMER_LINE))

    def test_load_job_and_discover_clips_validation(self):
        with tempfile.TemporaryDirectory() as td:
            # 클립 누락 시 오류
            with self.assertRaises(FileNotFoundError):
                make_timelapse.discover_clips(td)
            for i in range(7):
                with open(os.path.join(td, f"clip_{i}.mp4"), "wb") as f:
                    f.write(b"0")
            clips = make_timelapse.discover_clips(td)
            self.assertEqual(len(clips), 7)
            self.assertEqual([os.path.basename(c) for c in clips], [f"clip_{i}.mp4" for i in range(7)])

            # crossfade 0.2초 초과 시 오류
            bad_job = os.path.join(td, "job.json")
            with open(bad_job, "w", encoding="utf-8") as f:
                json.dump({"title": "Bad", "crossfade_sec": 0.5}, f)
            with self.assertRaises(ValueError):
                make_timelapse.load_job(td)

            # 정상 job.json 로드
            with open(bad_job, "w", encoding="utf-8") as f:
                json.dump({"title": "Good Timelapse", "hashtags": ["#ai", "#Shorts"], "loop": True}, f)
            loaded = make_timelapse.load_job(td)
            self.assertEqual(loaded["title"], "Good Timelapse")
            self.assertTrue(loaded["loop"])
            self.assertEqual(loaded["crossfade_sec"], make_timelapse.DEFAULT_CROSSFADE_SEC)

    def test_filter_complex_7x8s_no_text_and_under_60s(self):
        infos = [{"duration": 8.0, "width": 720, "height": 1280, "has_audio": True} for _ in range(7)]
        plan = make_timelapse.build_filter_complex(infos, crossfade_sec=0.15, loop=True, loop_fade_sec=0.5)
        fc = plan["filter_complex"]
        self.assertEqual(plan["speed_factor"], 1.0)
        self.assertLessEqual(plan["expected_duration_sec"], 60.0)
        self.assertAlmostEqual(plan["expected_duration_sec"], 54.6, places=1)
        self.assertEqual(plan["loop_mode"], "crossfade")
        self.assertIn("scale=720:1280", fc)
        self.assertIn("xfade=transition=fade", fc)
        self.assertIn("acrossfade=", fc)
        # 화면 안 글자 금지
        self.assertNotIn("drawtext", fc)
        self.assertNotIn("subtitles", fc)

    def test_filter_complex_speeds_up_over_60s(self):
        infos = [{"duration": 10.0, "width": 720, "height": 1280, "has_audio": True} for _ in range(7)]
        plan = make_timelapse.build_filter_complex(infos, crossfade_sec=0.15, loop=True, loop_fade_sec=0.5)
        self.assertGreater(plan["speed_factor"], 1.0)
        self.assertLessEqual(plan["expected_duration_sec"], 60.0)
        self.assertIn("setpts=PTS/", plan["filter_complex"])
        self.assertIn("atempo=", plan["filter_complex"])

    def test_filter_complex_hard_cut_and_fade_loop_modes(self):
        infos = [{"duration": 8.0, "width": 720, "height": 1280, "has_audio": True} for _ in range(7)]
        plan = make_timelapse.build_filter_complex(infos, crossfade_sec=0.0, loop=True, loop_fade_sec=0.5, loop_mode="fade")
        self.assertIn("concat=n=7:v=1:a=1", plan["filter_complex"])
        self.assertIn("fade=t=out", plan["filter_complex"])
        self.assertIn("afade=t=out", plan["filter_complex"])
        self.assertEqual(plan["loop_mode"], "fade")

    def test_atempo_chain_handles_high_speed(self):
        self.assertEqual(make_timelapse.atempo_chain(1.0), "")
        self.assertEqual(make_timelapse.atempo_chain(2.5), "atempo=2.0,atempo=1.250000")

    def test_showit_credentials_isolated_and_dry_run_without_token(self):
        # 구국열사(YT_*) 토큰만 있을 때는 ShowIt 업로드 토큰 없음으로 판정하고 dry-run으로 전환
        env = {
            "YT_CLIENT_ID": "cid",
            "YT_CLIENT_SECRET": "csec",
            "YT_REFRESH_TOKEN": "guguk_refresh_only",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertTrue(youtube_upload.has_credentials("YT_"))
            self.assertFalse(youtube_upload.has_credentials("SHOWIT_YT_"))
            job = {"title": "ShowIt Test", "description": "Body", "hashtags": ["#Shorts"]}
            res = make_timelapse.upload_to_showit("dummy.mp4", job, dry_run=False)
            self.assertTrue(res["dryRun"])
            self.assertEqual(res["reason"], "missing_showit_credentials")
            self.assertEqual(res["targetChannelHandle"], "@ShowIt-p3f")
            self.assertEqual(res["targetChannelId"], "UC5YJI9-LqtowXULE0_wclvg")
            self.assertEqual(res["meta"]["status"]["privacyStatus"], "private")
            self.assertTrue(res["meta"]["status"]["containsSyntheticMedia"])
            self.assertNotIn("publishAt", res["meta"]["status"])
            self.assertTrue(res["meta"]["snippet"]["description"].startswith(make_timelapse.AI_DISCLAIMER_LINE))

    def test_showit_upload_reuses_youtube_upload_when_token_present(self):
        env = {
            "YT_CLIENT_ID": "cid",
            "YT_CLIENT_SECRET": "csec",
            "SHOWIT_YT_REFRESH_TOKEN": "showit_refresh",
        }
        fake_res = {
            "videoId": "abc123",
            "url": "https://youtube.com/shorts/abc123",
            "channelId": "UC5YJI9-LqtowXULE0_wclvg",
            "privacy": "private",
            "containsSyntheticMedia": True,
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertTrue(youtube_upload.has_credentials("SHOWIT_YT_"))
            with mock.patch.object(youtube_upload, "upload", return_value=dict(fake_res)) as m_up:
                job = {"title": "Ocean Tower", "description": "Concept", "hashtags": ["#timelapse", "#Shorts"]}
                res = make_timelapse.upload_to_showit("out.mp4", job, dry_run=False)
                self.assertFalse(res["dryRun"])
                m_up.assert_called_once()
                _, kwargs = m_up.call_args
                self.assertEqual(kwargs["privacy"], "private")
                self.assertTrue(kwargs["contains_synthetic_media"])
                self.assertEqual(kwargs["env_prefix"], "SHOWIT_YT_")
                self.assertEqual(kwargs["expected_channel_id"], "UC5YJI9-LqtowXULE0_wclvg")

    def test_make_timelapse_source_guards_privacy_and_no_text(self):
        path = os.path.join(os.path.dirname(__file__), "..", "scripts", "make_timelapse.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("approved=True", src)
        self.assertNotIn('privacy="public"', src)
        self.assertNotIn('privacy="unlisted"', src)
        self.assertNotIn("SHORTS_PUBLISH_APPROVED", src)
        self.assertNotIn("drawtext=", src)
        self.assertNotIn("subtitles=", src)


@unittest.skipUnless(_has_ffmpeg(), "ffmpeg가 설치되어 있지 않아 더미 클립 합치기 시험을 건너뜀")
class TimelapseFFmpegIntegrationTest(unittest.TestCase):
    def test_merge_7_dummy_clips_resolution_duration_and_speedup(self):
        colors = ["0x1a1a2e", "0x16213e", "0x0f3460", "0x533483", "0x2b580c", "0x7c3f00", "0x3a0ca3"]
        freqs = [262, 294, 330, 349, 392, 440, 494]
        with tempfile.TemporaryDirectory() as td:
            for i in range(7):
                _make_dummy_clip(
                    os.path.join(td, f"clip_{i}.mp4"),
                    duration=2.0,
                    width=720,
                    height=1280,
                    color=colors[i],
                    freq=freqs[i],
                )
            with open(os.path.join(td, "job.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "id": "dummy7",
                        "title": "Dummy 7-Clip Timelapse Test",
                        "description": "Automated 7-clip merge verification.",
                        "hashtags": ["#timelapse", "#Shorts"],
                        "loop": True,
                        "crossfade_sec": 0.15,
                        "loop_fade_sec": 0.5,
                    },
                    f,
                )

            # 1) 기본 합치기 (7 × 2.0s - 6×0.15s - 0.5s ≈ 12.6s, 720×1280, 오디오 포함, dry-run)
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SHOWIT_YT_REFRESH_TOKEN", None)
                out_path = os.path.join(td, "merged_default.mp4")
                res = make_timelapse.process_folder(td, output_path=out_path, dry_run=False)

            r = res["render"]
            self.assertTrue(os.path.isfile(out_path))
            self.assertEqual(r["width"], 720)
            self.assertEqual(r["height"], 1280)
            self.assertTrue(r["has_audio"])
            self.assertEqual(r["clip_count"], 7)
            self.assertEqual(r["speed_factor"], 1.0)
            self.assertLessEqual(r["duration_sec"], 60.0)
            self.assertAlmostEqual(r["duration_sec"], 12.6, delta=0.4)
            # 토큰 미설정 자동 dry-run + private + AI 표시 확인
            u = res["upload"]
            self.assertTrue(u["dryRun"])
            self.assertEqual(u["reason"], "missing_showit_credentials")
            self.assertEqual(u["meta"]["status"]["privacyStatus"], "private")
            self.assertTrue(u["meta"]["status"]["containsSyntheticMedia"])
            self.assertTrue(u["meta"]["snippet"]["description"].startswith(make_timelapse.AI_DISCLAIMER_LINE))

            # 2) max_duration_sec 초과 시 자동 배속 맞춤 검증 (12.6s → ≤10.0s)
            out_fast = os.path.join(td, "merged_fast.mp4")
            clips = make_timelapse.discover_clips(td)
            r_fast = make_timelapse.merge_clips(
                clips,
                out_fast,
                crossfade_sec=0.15,
                loop=True,
                loop_fade_sec=0.5,
                max_duration_sec=10.0,
            )
            self.assertEqual(r_fast["width"], 720)
            self.assertEqual(r_fast["height"], 1280)
            self.assertTrue(r_fast["has_audio"])
            self.assertGreater(r_fast["speed_factor"], 1.0)
            self.assertLessEqual(r_fast["duration_sec"], 10.0)
            self.assertGreaterEqual(r_fast["duration_sec"], 9.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
