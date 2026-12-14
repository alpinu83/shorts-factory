"""글로벌 AI 타임랩스 쇼츠(make_timelapse.py) 단위 시험 + 더미 클립 7개 FFmpeg 통합 시험.

실행:
  python -m unittest discover -s tests -v
(Windows 등에서 ffmpeg가 PATH에 없으면 FFMPEG_BIN 환경변수로 지정)
"""
import io
import json
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import wave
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


def _make_dummy_speech_wav(path, duration=2.0, freq=660):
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
        f"sine=frequency={freq}:sample_rate=48000:duration={duration}",
        "-ar",
        "48000",
        "-ac",
        "2",
        path,
    ]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"더미 음성 생성 실패: {p.stderr[-300:]}")


def _wav_rms_db(wav_path, start_sec, end_sec):
    with wave.open(wav_path, "rb") as wf:
        sr = wf.getframerate()
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        assert sw == 2
        wf.setpos(int(start_sec * sr))
        nframes = int((end_sec - start_sec) * sr)
        raw = wf.readframes(nframes)
    samples = struct.unpack(f"<{len(raw) // 2}h", raw)
    if not samples:
        return -120.0
    mean_sq = sum(s * s for s in samples) / len(samples)
    rms = math.sqrt(mean_sq) / 32768.0
    return 20.0 * math.log10(max(rms, 1e-9))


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

            # narration이 배열이 아니면 오류
            with open(bad_job, "w", encoding="utf-8") as f:
                json.dump({"title": "Bad Narr", "narration": "not a list"}, f)
            with self.assertRaises(ValueError):
                make_timelapse.load_job(td)

            # max_narration_speed 1.15 초과 시 오류
            with open(bad_job, "w", encoding="utf-8") as f:
                json.dump({"title": "Bad Speed", "max_narration_speed": 1.3}, f)
            with self.assertRaises(ValueError):
                make_timelapse.load_job(td)

            # 정상 job.json 로드 (narration 배열 포함)
            with open(bad_job, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "title": "Good Timelapse",
                        "hashtags": ["#ai", "#Shorts"],
                        "narration": [f"Line {i}" for i in range(7)],
                        "loop": True,
                    },
                    f,
                )
            loaded = make_timelapse.load_job(td)
            self.assertEqual(loaded["title"], "Good Timelapse")
            self.assertTrue(loaded["loop"])
            self.assertEqual(loaded["crossfade_sec"], make_timelapse.DEFAULT_CROSSFADE_SEC)
            self.assertEqual(len(loaded["narration"]), 7)
            self.assertEqual(loaded["duck_db"], -12.0)
            self.assertEqual(loaded["max_narration_speed"], 1.15)
            self.assertEqual(loaded["subtitle_max_chars"], 32)

    def test_ep001_job_file_valid_with_7_narration_lines(self):
        ep001_path = os.path.join(os.path.dirname(__file__), "..", "jobs", "timelapse", "ep001.json")
        self.assertTrue(os.path.isfile(ep001_path))
        with open(ep001_path, encoding="utf-8") as f:
            raw = json.load(f)
        self.assertNotIn("narration_note", raw)
        loaded = make_timelapse.load_job(os.path.dirname(ep001_path), job_path=ep001_path)
        self.assertEqual(loaded["id"], "ep001")
        self.assertIn("AI Concept Timelapse", loaded["title"])
        self.assertTrue(loaded["description"].startswith(make_timelapse.AI_DISCLAIMER_LINE))
        self.assertEqual(loaded["hashtags"], ["#timelapse", "#engineering", "#AIvideo", "#Shorts"])
        self.assertEqual(len(loaded["narration"]), 7)
        for line in loaded["narration"]:
            self.assertTrue(line.strip())
            wrapped = make_timelapse.wrap_subtitle_lines(line, max_chars=loaded["subtitle_max_chars"])
            self.assertGreaterEqual(len(wrapped), 1)
            for seg in wrapped:
                self.assertLessEqual(len(seg), loaded["subtitle_max_chars"])

    def test_wrap_subtitle_lines_respects_32_chars_and_balances(self):
        short = "Ice cliff anchors are set."
        self.assertEqual(make_timelapse.wrap_subtitle_lines(short, 32), [short])

        two_line = "Survey crews anchor to a sheer Arctic ice cliff."
        wrapped = make_timelapse.wrap_subtitle_lines(two_line, 32)
        self.assertEqual(len(wrapped), 2)
        for line in wrapped:
            self.assertLessEqual(len(line), 32)
        # 두 줄 길이가 균형 있게 나뉘어야 함
        self.assertLessEqual(abs(len(wrapped[0]) - len(wrapped[1])), 10)

        long_text = (
            "Thermal borers carve deep tunnels directly into the ancient Arctic glacier "
            "while titanium ribs lock into place."
        )
        wrapped_long = make_timelapse.wrap_subtitle_lines(long_text, 32)
        self.assertGreaterEqual(len(wrapped_long), 3)
        for line in wrapped_long:
            self.assertLessEqual(len(line), 32)

    def test_write_timelapse_ass_style_and_events(self):
        tracks = [
            {
                "index": 0,
                "text": "Survey crews anchor to a sheer Arctic ice cliff before the first cut.",
                "window_start_sec": 0.0,
                "window_end_sec": 7.35,
                "start_sec": 0.15,
                "end_sec": 4.2,
            },
            {
                "index": 1,
                "text": "Thermal borers carve deep entry tunnels.",
                "window_start_sec": 7.35,
                "window_end_sec": 15.2,
                "start_sec": 7.5,
                "end_sec": 10.8,
            },
        ]
        with tempfile.TemporaryDirectory() as td:
            ass_path = os.path.join(td, "test.ass")
            make_timelapse.write_timelapse_ass(ass_path, tracks, width=1080, height=1920, max_chars=32)
            with open(ass_path, encoding="utf-8") as f:
                content = f.read()
        self.assertIn("PlayResX: 1080", content)
        self.assertIn("PlayResY: 1920", content)
        # 굵은(-1) 흰 글씨(&H00FFFFFF) + 검은 테두리(&H00000000) + 하단 3분의 1 위(MarginV=640)
        self.assertIn("&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,", content)
        self.assertIn(",2,60,60,640,1", content)
        dialogue_lines = [ln for ln in content.splitlines() if ln.startswith("Dialogue:")]
        self.assertGreaterEqual(len(dialogue_lines), 2)
        # 모든 자막 줄이 32자 이하인지 확인
        for dl in dialogue_lines:
            body = dl.split(",,", 2)[-1]
            for seg_line in body.split("\\N"):
                self.assertLessEqual(len(seg_line), 32)

    def test_compute_segment_windows_7x8s(self):
        windows = make_timelapse.compute_segment_windows(
            [8.0] * 7,
            crossfade_sec=0.15,
            loop_mode="crossfade",
            loop_fade_sec=0.5,
            speed_factor=1.0,
        )
        self.assertEqual(len(windows), 7)
        self.assertEqual(windows[0][0], 0.0)
        self.assertAlmostEqual(windows[0][1], 7.35, places=2)
        self.assertAlmostEqual(windows[1][0], 7.35, places=2)
        self.assertAlmostEqual(windows[1][1], 15.2, places=2)
        self.assertAlmostEqual(windows[-1][1], 54.6, places=2)
        # 구간이 겹치지 않고 단조 증가해야 함
        for i in range(1, len(windows)):
            self.assertAlmostEqual(windows[i][0], windows[i - 1][1], places=3)

    def test_build_ducking_expression_targets_minus_12db(self):
        expr = make_timelapse.build_ducking_expression([(1.0, 4.0), (8.0, 12.0)], duck_db=-12.0, ramp_sec=0.2)
        # 1 - 10^(-12/20) ≈ 0.7488
        self.assertIn("1-0.7488*min(1,", expr)
        self.assertIn("between(t,1.000,4.000)", expr)
        self.assertIn("between(t,8.000,12.000)", expr)

    def test_filter_complex_7x8s_no_text_when_no_narration_and_under_60s(self):
        infos = [{"duration": 8.0, "width": 720, "height": 1280, "has_audio": True} for _ in range(7)]
        plan = make_timelapse.build_filter_complex(infos, crossfade_sec=0.15, loop=True, loop_fade_sec=0.5)
        fc = plan["filter_complex"]
        self.assertEqual(plan["speed_factor"], 1.0)
        self.assertLessEqual(plan["expected_duration_sec"], 60.0)
        self.assertAlmostEqual(plan["expected_duration_sec"], 54.6, places=1)
        self.assertEqual(plan["loop_mode"], "crossfade")
        self.assertIn("scale=1080:1920", fc)
        self.assertIn("xfade=transition=fade", fc)
        self.assertIn("acrossfade=", fc)
        # narration이 없으면 화면 안 글자 없음
        self.assertNotIn("drawtext", fc)
        self.assertNotIn("subtitles", fc)

    def test_filter_complex_with_narration_and_subtitles(self):
        infos = [{"duration": 8.0, "width": 720, "height": 1280, "has_audio": True} for _ in range(7)]
        tracks = [
            {"index": 0, "start_sec": 0.15, "end_sec": 4.5, "audio_path": "n0.wav"},
            {"index": 1, "start_sec": 7.5, "end_sec": 12.0, "audio_path": "n1.wav"},
        ]
        plan = make_timelapse.build_filter_complex(
            infos,
            crossfade_sec=0.15,
            loop=True,
            loop_fade_sec=0.5,
            narration_tracks=tracks,
            ass_path="/tmp/sub.ass",
            duck_db=-12.0,
        )
        fc = plan["filter_complex"]
        self.assertIn("subtitles=filename=", fc)
        self.assertIn("volume='1-0.7488*min(1,", fc)
        self.assertIn(":eval=frame[abg_ducked]", fc)
        self.assertIn("adelay=150|150", fc)
        self.assertIn("adelay=7500|7500", fc)
        self.assertIn("[abg_ducked][anarr]amix=inputs=2", fc)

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
                self.assertEqual(kwargs["expected_handle"], "@ShowIt-p3f")
                self.assertTrue(kwargs["strict_channel_check"])

    def test_showit_dry_run_skips_upload_even_when_token_present(self):
        env = {
            "YT_CLIENT_ID": "cid",
            "YT_CLIENT_SECRET": "csec",
            "SHOWIT_YT_REFRESH_TOKEN": "showit_refresh",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(youtube_upload, "upload") as m_up:
                job = {"title": "DryRun With Token", "description": "Body", "hashtags": ["#Shorts"]}
                res = make_timelapse.upload_to_showit("out.mp4", job, dry_run=True)
                self.assertTrue(res["dryRun"])
                self.assertEqual(res["reason"], "dry_run_requested")
                self.assertEqual(res["meta"]["status"]["privacyStatus"], "private")
                self.assertNotIn("publishAt", res["meta"]["status"])
                m_up.assert_not_called()

    def test_parse_clip_overrides(self):
        self.assertEqual(make_timelapse.parse_clip_overrides(""), {})
        self.assertEqual(
            make_timelapse.parse_clip_overrides("clip_4=clip_4_v2.mp4"),
            {"clip_4.mp4": "clip_4_v2.mp4"},
        )
        self.assertEqual(
            make_timelapse.parse_clip_overrides("clip_4.mp4=clip_4_v2.mp4, clip_2=clip_2_fix"),
            {"clip_4.mp4": "clip_4_v2.mp4", "clip_2.mp4": "clip_2_fix.mp4"},
        )
        for bad in ("clip_7=foo.mp4", "badslot=foo.mp4", "clip_4=../evil.mp4", "clip_4=a/b.mp4", "no_equals"):
            with self.assertRaises(ValueError):
                make_timelapse.parse_clip_overrides(bad)

    def test_access_token_logs_only_error_name_without_leaking_secrets(self):
        env = {
            "YT_CLIENT_ID": "cid_secret_value",
            "YT_CLIENT_SECRET": "csec_secret_value",
            "SHOWIT_YT_REFRESH_TOKEN": "rtok_secret_value",
        }
        err_body = b'{"error": "invalid_client", "error_description": "Unauthorized client secret details"}'
        http_err = urllib.error.HTTPError(
            "https://oauth2.googleapis.com/token",
            401,
            "Unauthorized",
            {},
            io.BytesIO(err_body),
        )
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(youtube_upload.urllib.request, "urlopen", side_effect=http_err):
                with self.assertRaises(SystemExit) as ctx:
                    youtube_upload.access_token("SHOWIT_YT_")
        msg = str(ctx.exception)
        self.assertIn("TOKEN_ERROR: 401 invalid_client", msg)
        self.assertNotIn("csec_secret_value", msg)
        self.assertNotIn("rtok_secret_value", msg)
        self.assertNotIn("Unauthorized client secret details", msg)

    def test_verify_showit_channel_matches_showit_and_blocks_wrong_channel(self):
        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        env = {
            "YT_CLIENT_ID": "cid",
            "YT_CLIENT_SECRET": "csec",
            "SHOWIT_YT_REFRESH_TOKEN": "showit_rt",
        }
        # 1) ShowIt 채널 정상 통과
        showit_payload = json.dumps({
            "items": [{
                "id": "UC5YJI9-LqtowXULE0_wclvg",
                "snippet": {"title": "ShowIt", "customUrl": "@showit-p3f"},
            }]
        }).encode()
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(youtube_upload, "access_token", return_value="fake_tok"):
                with mock.patch.object(
                    youtube_upload.urllib.request,
                    "urlopen",
                    return_value=_FakeResp(showit_payload),
                ):
                    res = make_timelapse.verify_showit_channel()
        self.assertTrue(res["checked"])
        self.assertEqual(res["channel"]["id"], "UC5YJI9-LqtowXULE0_wclvg")
        self.assertEqual(res["channel"]["title"], "ShowIt")

        # 2) 다른 채널(예: 구국열사)이면 즉시 중단
        wrong_payload = json.dumps({
            "items": [{
                "id": "UC_WRONG_GUGUK_CHANNEL",
                "snippet": {"title": "구국열사", "customUrl": "@guguk"},
            }]
        }).encode()
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(youtube_upload, "access_token", return_value="fake_tok"):
                with mock.patch.object(
                    youtube_upload.urllib.request,
                    "urlopen",
                    return_value=_FakeResp(wrong_payload),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        make_timelapse.verify_showit_channel()
        self.assertIn("CHANNEL_MISMATCH", str(ctx.exception))
        self.assertIn("UC_WRONG_GUGUK_CHANNEL", str(ctx.exception))

        # 3) channels.list 403 오류 시 무시하지 않고 즉시 중단
        http_403 = urllib.error.HTTPError(
            "https://www.googleapis.com/youtube/v3/channels",
            403,
            "Forbidden",
            {},
            io.BytesIO(b'{"error": {"errors": [{"reason": "insufficientPermissions"}]}}'),
        )
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(youtube_upload, "access_token", return_value="fake_tok"):
                with mock.patch.object(youtube_upload.urllib.request, "urlopen", side_effect=http_403):
                    with self.assertRaises(SystemExit) as ctx:
                        make_timelapse.verify_showit_channel()
        self.assertIn("CHANNEL_CHECK_ERROR: 403 insufficientPermissions", str(ctx.exception))

        # 4) 토큰 미설정 시 자동 dry-run으로 통과
        with mock.patch.dict(os.environ, {}, clear=True):
            res_missing = make_timelapse.verify_showit_channel()
        self.assertFalse(res_missing["checked"])
        self.assertEqual(res_missing["reason"], "missing_showit_credentials")

    def test_make_timelapse_workflow_guards(self):
        wf_path = os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "make-timelapse.yml")
        self.assertTrue(os.path.isfile(wf_path))
        with open(wf_path, encoding="utf-8") as f:
            wf = f.read()
        self.assertIn("workflow_dispatch:", wf)
        self.assertNotIn("schedule:", wf)
        self.assertNotIn("\n  push:", wf)
        self.assertNotIn("\n  pull_request:", wf)
        self.assertIn("drive_folder_id:", wf)
        self.assertIn("job_file:", wf)
        self.assertIn("jobs/timelapse/ep001.json", wf)
        self.assertIn("clip_overrides:", wf)
        self.assertIn("dry_run:", wf)
        self.assertIn("--verify-showit-channel", wf)
        # secrets는 SHOWIT_YT_REFRESH_TOKEN, YT_CLIENT_ID, YT_CLIENT_SECRET 3개만 허용
        referenced_secrets = set(re.findall(r"secrets\.([A-Z0-9_]+)", wf))
        self.assertEqual(
            referenced_secrets,
            {"SHOWIT_YT_REFRESH_TOKEN", "YT_CLIENT_ID", "YT_CLIENT_SECRET"},
        )
        self.assertNotIn("YT_REFRESH_TOKEN", wf.replace("SHOWIT_YT_REFRESH_TOKEN", ""))
        self.assertNotIn("SHORTS_PUBLISH_APPROVED", wf)
        self.assertNotIn("publishAt", wf)

    def test_make_timelapse_source_guards_privacy_and_no_paid_tts(self):
        path = os.path.join(os.path.dirname(__file__), "..", "scripts", "make_timelapse.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("approved=True", src)
        self.assertNotIn('privacy="public"', src)
        self.assertNotIn('privacy="unlisted"', src)
        self.assertNotIn("SHORTS_PUBLISH_APPROVED", src)
        # 유료 TTS API 금지 가드
        self.assertNotIn("elevenlabs", src.lower())
        self.assertNotIn("openai.audio", src.lower())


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

            # 1) 기본 합치기 (narration 없음: 1080×1920, 오디오 포함, dry-run)
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SHOWIT_YT_REFRESH_TOKEN", None)
                out_path = os.path.join(td, "merged_default.mp4")
                res = make_timelapse.process_folder(td, output_path=out_path, dry_run=False)

            r = res["render"]
            self.assertTrue(os.path.isfile(out_path))
            self.assertEqual(r["width"], 1080)
            self.assertEqual(r["height"], 1920)
            self.assertTrue(r["has_audio"])
            self.assertFalse(r["has_narration"])
            self.assertFalse(r["has_subtitles"])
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
            self.assertEqual(r_fast["width"], 1080)
            self.assertEqual(r_fast["height"], 1920)
            self.assertTrue(r_fast["has_audio"])
            self.assertGreater(r_fast["speed_factor"], 1.0)
            self.assertLessEqual(r_fast["duration_sec"], 10.0)
            self.assertGreaterEqual(r_fast["duration_sec"], 9.0)

    def test_merge_7_clips_with_narration_speed_cap_subtitles_and_previews(self):
        # 7개 3.0초 검은 화면 클립 + 가변 길이 더미 음성으로
        # 1) 정상 구간(speed=1.0), 2) 약간 넘치는 구간(1.0 < speed <= 1.15), 3) 크게 넘치는 구간(speed=1.15 상한) 검증
        speech_durs = [1.4, 2.75, 4.2, 1.8, 2.65, 1.5, 1.6]
        lines = [
            "Survey crews anchor to a sheer Arctic ice cliff.",
            "Thermal borers carve deep entry tunnels straight into the glacier.",
            "Reinforced titanium ribs lock into the glacier wall to hold back shifting ice.",
            "Heated habitat modules slide into place.",
            "Panoramic thermal glass panels ignite across the frozen cliffside.",
            "Wind turbines crown the ridge.",
            "An impossible Arctic base glows at night.",
        ]
        call_idx = {"i": 0}

        def fake_tts(text, out_prefix, voice):
            idx = call_idx["i"]
            call_idx["i"] += 1
            wav_path = f"{out_prefix}.wav"
            _make_dummy_speech_wav(wav_path, duration=speech_durs[idx], freq=520 + idx * 40)
            return {"path": wav_path, "engine": "mock-tts", "voice": voice}

        with tempfile.TemporaryDirectory() as td:
            for i in range(7):
                _make_dummy_clip(
                    os.path.join(td, f"clip_{i}.mp4"),
                    duration=3.0,
                    width=720,
                    height=1280,
                    color="0x000000",
                    freq=220,
                )
            with open(os.path.join(td, "job.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "id": "narr_test",
                        "title": "Narration Test Timelapse",
                        "description": "Black screen narration & subtitle test.",
                        "hashtags": ["#timelapse", "#Shorts"],
                        "narration": lines,
                        "voice": "en-US-AndrewNeural",
                        "duck_db": -12.0,
                        "max_narration_speed": 1.15,
                        "subtitle_max_chars": 32,
                        "loop": True,
                        "crossfade_sec": 0.15,
                        "loop_fade_sec": 0.5,
                    },
                    f,
                )

            out_path = os.path.join(td, "out_narr.mp4")
            preview_dir = os.path.join(td, "previews")
            res = make_timelapse.process_folder(
                td,
                output_path=out_path,
                dry_run=True,
                preview_dir=preview_dir,
                tts_fn=fake_tts,
            )

            r = res["render"]
            self.assertTrue(os.path.isfile(out_path))
            self.assertEqual(r["width"], 1080)
            self.assertEqual(r["height"], 1920)
            self.assertTrue(r["has_audio"])
            self.assertTrue(r["has_narration"])
            self.assertTrue(r["has_subtitles"])
            self.assertEqual(r["duck_db"], -12.0)
            self.assertEqual(r["tts_engines"], ["mock-tts"])
            self.assertEqual(r["tts_voices"], ["en-US-AndrewNeural"])
            self.assertEqual(len(r["previews"]), 3)
            for p_img in r["previews"]:
                self.assertTrue(os.path.isfile(p_img))
                self.assertGreater(os.path.getsize(p_img), 1000)

            segs = r["narration_segments"]
            self.assertEqual(len(segs), 7)
            # 구간 0(1.4s): 여유 있으므로 배속 1.0 유지
            self.assertEqual(segs[0]["speed_factor"], 1.0)
            self.assertFalse(segs[0]["clamped_at_max_speed"])
            # 구간 1(2.75s > slot ~2.55s): 1.0 초과 1.15 이하로만 살짝 속도 올림
            self.assertGreater(segs[1]["speed_factor"], 1.0)
            self.assertLessEqual(segs[1]["speed_factor"], 1.15)
            self.assertFalse(segs[1]["clamped_at_max_speed"])
            # 구간 2(4.2s): 1.15배 상한에 걸리고 구간 끝을 넘지 않음
            self.assertEqual(segs[2]["speed_factor"], 1.15)
            self.assertTrue(segs[2]["clamped_at_max_speed"])
            for seg in segs:
                self.assertLessEqual(seg["speed_factor"], 1.15)
                self.assertGreaterEqual(seg["start_sec"], seg["window_start_sec"])
                self.assertLessEqual(seg["end_sec"], seg["window_end_sec"])

    def test_ambient_ducking_drops_by_about_12db(self):
        ffmpeg = make_timelapse.find_ffmpeg()
        expr = make_timelapse.build_ducking_expression([(2.0, 5.0)], duck_db=-12.0, ramp_sec=0.2)
        with tempfile.TemporaryDirectory() as td:
            wav_out = os.path.join(td, "ducked.wav")
            cmd = [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=48000:duration=7.0",
                "-af",
                f"volume='{expr}':eval=frame",
                "-ar",
                "48000",
                "-ac",
                "2",
                wav_out,
            ]
            p = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr[-300:])
            db_before = _wav_rms_db(wav_out, 0.3, 1.5)
            db_during = _wav_rms_db(wav_out, 2.3, 4.7)
            db_after = _wav_rms_db(wav_out, 5.5, 6.7)
            drop_before = db_before - db_during
            drop_after = db_after - db_during
            self.assertAlmostEqual(drop_before, 12.0, delta=0.8)
            self.assertAlmostEqual(drop_after, 12.0, delta=0.8)


if __name__ == "__main__":
    unittest.main(verbosity=2)
