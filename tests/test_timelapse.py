"""글로벌 AI 타임랩스 쇼츠(make_timelapse.py) 단위 시험 + 더미 클립 7개 FFmpeg 통합 시험.

실행:
  python -m unittest discover -s tests -v
(Windows 등에서 ffmpeg가 PATH에 없으면 FFMPEG_BIN 환경변수로 지정)
"""
import contextlib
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

    def test_ep001_job_file_valid_with_21_beats_and_4_callouts(self):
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
        self.assertGreaterEqual(loaded["subtitle_pos_ratio"], 0.14)
        self.assertLessEqual(loaded["subtitle_pos_ratio"], 0.20)
        self.assertEqual(loaded["subtitle_max_chunk_sec"], 2.0)
        self.assertEqual(loaded["zoom_tiers"], [1.0, 1.18, 1.3])
        self.assertEqual(loaded["anchor_y_tiers"], [0.35, 0.5, 0.62])
        self.assertLessEqual(loaded["beat_gap_max_sec"], 0.15)
        self.assertLessEqual(loaded["clip_boundary_gap_max_sec"], 0.20)
        self.assertIsNotNone(loaded["tail_silence_max_sec"])
        self.assertLessEqual(loaded["tail_silence_max_sec"], 0.40)

        beats = loaded["beats"]
        self.assertEqual(len(beats), 21)
        # 클립 0~6 각 3비트씩 배치 확인
        for c in range(7):
            clip_beats = [b for b in beats if b["clip"] == c]
            self.assertEqual(len(clip_beats), 3)
        self.assertEqual(beats[0]["text"], "This research station is built inside a cliff of ice.")
        self.assertEqual(beats[-1]["text"], "Would you spend a winter here?")

        # A: 3단계 확대(1.00/1.18/1.30, <=1.30) + 기준점 + 같은 단계 연속 금지
        prev_scale = None
        for b in beats:
            self.assertIn(b["scale"], (1.0, 1.18, 1.3))
            self.assertLessEqual(b["scale"], 1.30)
            self.assertIn(b["anchor_y"], (0.35, 0.5, 0.58, 0.62, 0.66))
            if prev_scale is not None:
                self.assertNotEqual(b["scale"], prev_scale)
            prev_scale = b["scale"]

        # v3: b12~b17 시점 다양화(1.00/1.18/1.30 × 35/50/62%, 연속 같은 조합 금지, 연속 5비트 안 3개 이상 조합)
        b12_17 = [(b["scale"], b["anchor_y"]) for b in beats[12:18]]
        for sc, ay in b12_17:
            self.assertIn(sc, (1.0, 1.18, 1.3))
            self.assertIn(ay, (0.35, 0.5, 0.62))
        for i in range(1, len(b12_17)):
            self.assertNotEqual(b12_17[i], b12_17[i - 1])
        for start_i in range(len(b12_17) - 4):
            self.assertGreaterEqual(len(set(b12_17[start_i:start_i + 5])), 3)

        # B: 사건 비트 움직임(clip_3 [1] beat 9 push_in 6%/s; clip_6 [2]~[3]은 alt_orbit 움직임으로 대체)
        motion_beats = [(b["beat_index"], b["motion"]) for b in beats if b["motion"]]
        self.assertEqual(
            motion_beats,
            [
                (9, {"type": "push_in", "rate_per_sec": 0.06}),
            ],
        )
        # 2단계 업그레이드 클립 배치 (alt_low, alt_top, alt_orbit)
        alt_beats = [(b["beat_index"], b["source"]) for b in beats if b.get("source")]
        self.assertEqual(
            alt_beats,
            [
                (8, "alt_low"),
                (11, "alt_top"),
                (19, "alt_orbit"),
                (20, "alt_orbit"),
            ],
        )

        # C: 단면 도해 1장(clip_3 [2] beat 10, 약 2.8초 — beat 9 GAP 영상 라벨과 겹치지 않음)
        self.assertEqual(len(loaded["overlays"]), 1)
        ov = loaded["overlays"][0]
        self.assertEqual(ov["type"], "cross_section")
        self.assertEqual((ov["start_beat"], ov["end_beat"]), (10, 10))
        self.assertAlmostEqual(ov["duration_sec"], 2.8, delta=0.3)

        # 모든 비트가 32자 이하, 1~2줄 이내로 줄바꿈되는지 확인
        for b in beats:
            self.assertTrue(b["text"].strip())
            wrapped = make_timelapse.wrap_subtitle_lines(b["text"], max_chars=loaded["subtitle_max_chars"])
            self.assertGreaterEqual(len(wrapped), 1)
            self.assertLessEqual(len(wrapped), 2)
            for seg in wrapped:
                self.assertLessEqual(len(seg), loaded["subtitle_max_chars"])

        # D: 한 단어/짧은 라벨 4개 (ICE CLIFF, LEGS, GAP, MODULE, 각 1.5~2.5초)
        callouts = [(b["clip"], b["beat_index"], b["callout"]) for b in beats if b["callout"]]
        self.assertEqual(len(callouts), 4)
        self.assertEqual(
            [(c, co["display_text"], co["kind"]) for c, _, co in callouts],
            [
                (0, "ICE CLIFF", "label"),
                (2, "LEGS", "label"),
                (3, "GAP", "label"),
                (3, "MODULE", "label"),
            ],
        )
        sub_bounds = make_timelapse.compute_subtitle_block_bounds(
            subtitle_pos_ratio=loaded["subtitle_pos_ratio"], line_count=2
        )
        for _, _, co in callouts:
            self.assertGreaterEqual(co["duration_sec"], 1.5)
            self.assertLessEqual(co["duration_sec"], 2.5)
            self.assertGreaterEqual(co["y_ratio"], 0.25)
            self.assertLessEqual(co["y_ratio"], 0.32)
            # 라벨 글자가 자막 블록과 겹치지 않음
            self.assertGreater(int(round(1920 * co["y_ratio"])), sub_bounds["bottom_y"] + 20)
            self.assertIsNotNone(co["target_y_ratio"])
            self.assertGreater(co["target_y_ratio"], co["y_ratio"])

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
        # 기존 56px 대비 약 15% 축소(48px) + 굵은(-1) 흰 글씨 + 검은 테두리 + 배경 상자 없음(BorderStyle=1)
        self.assertEqual(make_timelapse.SUBTITLE_FONT_SIZE, 48)
        self.assertIn(",48,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,", content)
        self.assertIn(",1,5,2,5,54,140,", content)
        dialogue_lines = [ln for ln in content.splitlines() if ln.startswith("Dialogue:")]
        self.assertGreaterEqual(len(dialogue_lines), 2)
        # 모든 자막 이벤트는 최대 2줄, 각 줄 32자 이하, 위쪽 하늘 자리(y=346) 중앙 정렬
        for dl in dialogue_lines:
            body_raw = dl.split(",,", 2)[-1]
            self.assertIn("{\\an5\\pos(497,346)}", body_raw)
            body = re.sub(r"\{[^}]*\}", "", body_raw)
            seg_lines = body.split("\\N")
            self.assertLessEqual(len(seg_lines), 2)
            for seg_line in seg_lines:
                self.assertLessEqual(len(seg_line), 32)

    def test_subtitle_block_avoids_top_8_bottom_20_and_right_12_percent(self):
        # 위 8%(154px), 아래 20%(1536px~1920px), 오른쪽 12%(950px~1080px) 안전영역 검증
        w, h = 1080, 1920
        top_limit = math.ceil(h * 0.08)
        bottom_limit = math.floor(h * 0.80)
        right_limit = math.floor(w * 0.88)

        self.assertEqual(make_timelapse.DEFAULT_SUBTITLE_POS_RATIO, 0.18)
        for ratio in (0.12, 0.18, 0.22, 0.65, 0.76):
            for line_cnt in (1, 2):
                with self.subTest(ratio=ratio, line_cnt=line_cnt):
                    b = make_timelapse.compute_subtitle_block_bounds(
                        width=w, height=h, subtitle_pos_ratio=ratio, line_count=line_cnt
                    )
                    self.assertGreaterEqual(b["top_y"], top_limit)
                    self.assertLessEqual(b["bottom_y"], bottom_limit)
                    self.assertLessEqual(b["right_x"], right_limit)
                    self.assertGreaterEqual(b["left_x"], 0)
                    # 가운데 기준 위치가 안전영역 내에서 정확히 유지되는지 확인
                    self.assertAlmostEqual((b["top_y"] + b["bottom_y"]) / 2.0, b["center_y"], delta=1.0)

        # 실제 생성된 ASS 파일에서 \pos(cx, cy)와 MarginR이 안전영역을 지키는지 검증
        tracks = [
            {
                "beat_index": 0,
                "clip": 0,
                "text": "This research station is built inside a cliff of ice.",
                "window_start_sec": 0.0,
                "window_end_sec": 7.35,
                "start_sec": 0.05,
                "end_sec": 2.40,
            }
        ]
        with tempfile.TemporaryDirectory() as td:
            ass_path = os.path.join(td, "safe.ass")
            make_timelapse.write_timelapse_ass(ass_path, tracks, width=w, height=h, subtitle_pos_ratio=0.18)
            with open(ass_path, encoding="utf-8") as f:
                content = f.read()
        style_m = re.search(r"^Style: Sub,([^\r\n]+)$", content, flags=re.M)
        self.assertIsNotNone(style_m)
        fields = style_m.group(1).split(",")
        # Format: Fontname(0), Fontsize(1), ..., BorderStyle(14), ..., MarginL(18), MarginR(19), MarginV(20)
        self.assertEqual(int(fields[1]), 48)
        self.assertEqual(int(fields[14]), 1)  # 배경 상자 없음
        margin_l = int(fields[18])
        margin_r = int(fields[19])
        self.assertLessEqual(w - margin_r, right_limit)
        self.assertGreaterEqual(margin_l, 40)

        pos_m = re.search(r"\\pos\((\d+),(\d+)\)", content)
        self.assertIsNotNone(pos_m)
        cx, cy = int(pos_m.group(1)), int(pos_m.group(2))
        self.assertAlmostEqual(cy, round(h * 0.18), delta=2)
        half_w = (w - margin_l - margin_r) // 2
        self.assertLessEqual(cx + half_w, right_limit)
        half_h = make_timelapse.compute_subtitle_block_bounds(w, h, 0.18, line_count=2)["block_height"] // 2
        self.assertGreaterEqual(cy - half_h, top_limit)
        self.assertLessEqual(cy + half_h, bottom_limit)

        # 안전영역 밖 비율(예: 위 8% 안쪽 0.05, 아래 20% 안쪽 0.85)은 거부
        for bad_ratio in (0.05, 0.85):
            with self.assertRaises(ValueError):
                make_timelapse.compute_subtitle_block_bounds(w, h, subtitle_pos_ratio=bad_ratio)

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
            self.assertEqual(res["targetChannelHandle"], "@showit.gmcorp")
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
                self.assertEqual(kwargs["expected_handle"], "@showit.gmcorp")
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
                "snippet": {"title": "ShowIt", "customUrl": "@showit.gmcorp"},
            }]
        }).encode()
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(youtube_upload, "access_token", return_value="fake_tok"):
                with mock.patch.object(
                    youtube_upload.urllib.request,
                    "urlopen",
                    return_value=_FakeResp(showit_payload),
                ):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        res = make_timelapse.verify_showit_channel()
        self.assertTrue(res["checked"])
        self.assertEqual(res["channel"]["id"], "UC5YJI9-LqtowXULE0_wclvg")
        self.assertEqual(res["channel"]["title"], "ShowIt")
        self.assertEqual(res["channel"]["handle"], "@showit.gmcorp")
        self.assertIn("CHANNEL_CHECK_OK", buf.getvalue())
        self.assertNotIn("CHANNEL_HANDLE_MISMATCH_WARN", buf.getvalue())

        # 1-b) 채널 ID가 일치하면 핸들이 바뀌었더라도 경고만 남기고 통과
        renamed_handle_payload = json.dumps({
            "items": [{
                "id": "UC5YJI9-LqtowXULE0_wclvg",
                "snippet": {"title": "ShowIt", "customUrl": "@showit.future"},
            }]
        }).encode()
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(youtube_upload, "access_token", return_value="fake_tok"):
                with mock.patch.object(
                    youtube_upload.urllib.request,
                    "urlopen",
                    return_value=_FakeResp(renamed_handle_payload),
                ):
                    buf_warn = io.StringIO()
                    with contextlib.redirect_stdout(buf_warn):
                        res_renamed = make_timelapse.verify_showit_channel()
        self.assertTrue(res_renamed["checked"])
        self.assertEqual(res_renamed["channel"]["id"], "UC5YJI9-LqtowXULE0_wclvg")
        self.assertEqual(res_renamed["channel"]["handle"], "@showit.future")
        self.assertIn("CHANNEL_HANDLE_MISMATCH_WARN", buf_warn.getvalue())
        self.assertIn("CHANNEL_CHECK_OK", buf_warn.getvalue())

        # 2) 다른 채널(예: 구국열사)이면 핸들이 같아도 ID 기준으로 즉시 중단
        wrong_payload = json.dumps({
            "items": [{
                "id": "UC_WRONG_GUGUK_CHANNEL",
                "snippet": {"title": "구국열사", "customUrl": "@showit.gmcorp"},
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
        self.assertIn("required: false", wf)
        self.assertIn("extra_clips_repo_dir", wf)
        self.assertIn("job_file:", wf)
        self.assertIn("jobs/timelapse/ep001.json", wf)
        self.assertIn("clip_overrides:", wf)
        self.assertIn("dry_run:", wf)
        self.assertIn("--verify-showit-channel", wf)
        self.assertIn("capture_0s.png", wf)
        self.assertIn("capture_10s.png", wf)
        self.assertIn("capture_24s.png", wf)
        self.assertIn("capture_40s.png", wf)
        self.assertIn("capture_end.png", wf)
        self.assertIn("beat_metrics.md", wf)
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

    def test_beats_gap_never_exceeds_0_4_sec(self):
        # 짧은 비트, 보통 비트, 빡빡한 비트, 1.15배 이내 가속 비트 모두 클립 내 비트 간 공백 <= 0.4초
        scenarios = [
            ("short", [0.8, 0.9, 0.7], 0.0, 7.85),
            ("medium", [2.1, 2.3, 2.2], 7.35, 15.20),
            ("tight", [2.5, 2.5, 2.45], 15.20, 23.05),
            ("speedup_needed", [2.7, 2.8, 2.7], 23.05, 30.90),
        ]
        for label, durs, ws, we in scenarios:
            with self.subTest(scenario=label):
                plan = make_timelapse.schedule_clip_beats(durs, ws, we, max_speed=1.15, max_gap_sec=0.40)
                self.assertFalse(plan["overflow"])
                self.assertLessEqual(plan["gap_sec"], 0.40)
                self.assertGreaterEqual(plan["gap_sec"], 0.0)
                self.assertLessEqual(plan["speed_factor"], 1.15)
                placements = plan["placements"]
                self.assertEqual(len(placements), len(durs))
                self.assertGreaterEqual(placements[0][0], ws)
                self.assertLessEqual(placements[-1][1], we + 0.005)
                for i in range(1, len(placements)):
                    gap = round(placements[i][0] - placements[i - 1][1], 3)
                    self.assertGreaterEqual(gap, 0.0)
                    self.assertLessEqual(gap, 0.40)

        # beat_gap_max_sec 0.4초 초과 설정은 오류
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "job.json"), "w", encoding="utf-8") as f:
                json.dump({"title": "Bad Gap", "beat_gap_max_sec": 0.55}, f)
            with self.assertRaises(ValueError):
                make_timelapse.load_job(td)

    def test_beats_1_15x_cap_and_overflow_fails_without_truncation(self):
        # 1) 1.15배 이내에서 해결 가능한 경우: 속도만 올리고(<=1.15) 통과
        plan_fit = make_timelapse.schedule_clip_beats([2.8, 2.8, 2.7], 7.35, 15.20, max_speed=1.15)
        self.assertGreater(plan_fit["speed_factor"], 1.0)
        self.assertLessEqual(plan_fit["speed_factor"], 1.15)
        self.assertFalse(plan_fit["clamped_at_max_speed"])
        self.assertFalse(plan_fit["overflow"])
        self.assertLessEqual(plan_fit["placements"][-1][1], 15.20 + 0.005)

        # 2) 1.15배로도 8초를 넘치는 경우: 1.15배 상한 유지 + 자르지 않고 overflow=True(실패)
        plan_ov = make_timelapse.schedule_clip_beats([3.4, 3.4, 3.4], 7.35, 15.20, max_speed=1.15)
        self.assertEqual(plan_ov["speed_factor"], 1.15)
        self.assertGreater(plan_ov["needed_speed"], 1.15)
        self.assertTrue(plan_ov["clamped_at_max_speed"])
        self.assertTrue(plan_ov["overflow"])
        self.assertGreater(plan_ov["overflow_sec"], 0.5)
        # 자르지 않았으므로 마지막 비트 종료 시각이 클립 끝(15.20)을 그대로 넘김
        self.assertGreater(plan_ov["placements"][-1][1], 15.20)

        # 3) prepare_beat_tracks: fail_on_overflow=True 시 BeatOverflowError 발생, 음성은 절대 자르지 않음
        beats = [
            {"clip": 0, "text": "Beat one of clip zero.", "callout": None},
            {"clip": 0, "text": "Beat two of clip zero.", "callout": None},
            {"clip": 0, "text": "Beat three of clip zero.", "callout": None},
        ]
        windows = [(0.0, 7.35)] + [(7.35 + i * 7.85, 7.35 + (i + 1) * 7.85) for i in range(6)]
        raw_durs = [3.2, 3.2, 3.2]  # 9.6s / 1.15 = 8.35s > 7.35s

        def fake_tts(text, out_prefix, voice):
            path = f"{out_prefix}.wav"
            with open(path, "wb") as f:
                f.write(b"RIFF")
            return {"path": path, "engine": "mock-tts", "voice": voice}

        dur_iter = iter(raw_durs)

        def fake_norm(src, dst):
            with open(dst, "wb") as f:
                f.write(b"RIFF")
            return dst

        def fake_fit(src, dst, speed=1.0):
            with open(dst, "wb") as f:
                f.write(b"RIFF")
            # 자르지 않고 원 길이 / speed 그대로 반환
            return {"path": dst, "speed_factor": round(speed, 4), "duration_sec": round(3.2 / speed, 3)}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(make_timelapse, "normalize_and_trim_speech", side_effect=fake_norm), \
                 mock.patch.object(make_timelapse, "probe_audio_duration", side_effect=lambda _: next(dur_iter)), \
                 mock.patch.object(make_timelapse, "fit_beat_audio_no_truncate", side_effect=fake_fit):
                with self.assertRaises(make_timelapse.BeatOverflowError) as ctx:
                    make_timelapse.prepare_beat_tracks(
                        beats,
                        windows,
                        work_dir=td,
                        max_speed=1.15,
                        tts_fn=fake_tts,
                        fail_on_overflow=True,
                    )
        err = ctx.exception
        self.assertEqual(len(err.overflow_beats), 3)
        self.assertEqual(err.metrics["fit_status"], "failed")
        for tr in err.tracks:
            self.assertEqual(tr["speed_factor"], 1.15)
            self.assertFalse(tr["truncated"])
            self.assertTrue(tr["overflow"])
            self.assertAlmostEqual(tr["duration_sec"], round(3.2 / 1.15, 3), delta=0.01)

    def test_legacy_7_line_narration_backward_compatibility(self):
        # 기존 narration 7줄만 있는 JSON은 beats 없이도 기존대로 동작해야 함
        with tempfile.TemporaryDirectory() as td:
            job_path = os.path.join(td, "job.json")
            with open(job_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "id": "legacy7",
                        "title": "Legacy 7-Line Timelapse",
                        "description": "Legacy test.",
                        "hashtags": ["#timelapse", "#Shorts"],
                        "narration": [f"Legacy sentence number {i + 1}." for i in range(7)],
                    },
                    f,
                )
            loaded = make_timelapse.load_job(td)
            self.assertEqual(loaded["beats"], [])
            self.assertEqual(len(loaded["narration"]), 7)
            self.assertEqual(loaded["subtitle_pos_ratio"], 0.18)
            self.assertEqual(loaded["punch_scale"], 1.12)

        # 레거시 트랙(punch_scale/callout 없음)은 펀치컷·drawtext 없이 기존 필터 구조 유지
        infos = [{"duration": 8.0, "width": 720, "height": 1280, "has_audio": True} for _ in range(7)]
        legacy_tracks = [
            {"index": i, "start_sec": i * 7.5 + 0.15, "end_sec": i * 7.5 + 4.0, "audio_path": f"n{i}.wav"}
            for i in range(7)
        ]
        plan = make_timelapse.build_filter_complex(
            infos,
            narration_tracks=legacy_tracks,
            ass_path="/tmp/legacy.ass",
            punch_scale=1.0,
        )
        self.assertFalse(plan["has_punch_cuts"])
        self.assertEqual(plan["callout_count"], 0)
        self.assertNotIn("drawtext", plan["filter_complex"])
        self.assertNotIn("drawbox", plan["filter_complex"])
        self.assertNotIn("overlay=", plan["filter_complex"])
        self.assertIn("subtitles=filename=", plan["filter_complex"])

        # narration과 beats가 함께 있어도 정상 로드
        with tempfile.TemporaryDirectory() as td:
            job_path = os.path.join(td, "both.json")
            with open(job_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "title": "Both Mode",
                        "narration": [f"Legacy {i}" for i in range(7)],
                        "beats": [
                            {"clip": 0, "text": "Beat A.", "callout": None},
                            {"clip": 1, "text": "Beat B.", "callout": {"text": "ICE WALL", "kind": "label"}},
                        ],
                    },
                    f,
                )
            loaded = make_timelapse.load_job(td, job_path=job_path)
            self.assertEqual(len(loaded["narration"]), 7)
            self.assertEqual(len(loaded["beats"]), 2)
            self.assertEqual(loaded["beats"][1]["callout"]["display_text"], "ICE WALL")

    def test_subtitle_pos_ratio_18_percent_and_beat_no_overlap(self):
        tracks = [
            {
                "index": 0,
                "beat_index": 0,
                "clip": 0,
                "text": "First short beat.",
                "window_start_sec": 0.0,
                "window_end_sec": 7.35,
                "start_sec": 0.05,
                "end_sec": 2.10,
            },
            {
                "index": 1,
                "beat_index": 1,
                "clip": 0,
                "text": "Second short beat right after.",
                "window_start_sec": 0.0,
                "window_end_sec": 7.35,
                "start_sec": 2.35,
                "end_sec": 4.50,
            },
        ]
        with tempfile.TemporaryDirectory() as td:
            ass_path = os.path.join(td, "beats.ass")
            make_timelapse.write_timelapse_ass(
                ass_path,
                tracks,
                width=1080,
                height=1920,
                max_chars=32,
                subtitle_pos_ratio=0.18,
            )
            with open(ass_path, encoding="utf-8") as f:
                content = f.read()
        # 1920 * 0.18 = 346 (블록 가운데 기준, 오른쪽 12% 회피 MarginR=140)
        self.assertIn("{\\an5\\pos(497,346)}", content)
        self.assertIn(",5,54,140,", content)
        dlines = [ln for ln in content.splitlines() if ln.startswith("Dialogue:")]
        self.assertEqual(len(dlines), 2)
        # 첫 자막 종료가 두 번째 자막 시작(0:00:02.35)과 겹치지 않음
        self.assertIn("0:00:00.05,0:00:02.35,", dlines[0])
        self.assertIn("0:00:02.35,", dlines[1])

    def test_punch_cut_filters_alternate_bottom_center_no_zoompan(self):
        tracks = [
            {"beat_index": 0, "start_sec": 0.05, "end_sec": 2.0, "punch_scale": 1.0, "audio_path": "b0.wav"},
            {"beat_index": 1, "start_sec": 2.25, "end_sec": 4.4, "punch_scale": 1.12, "audio_path": "b1.wav"},
            {"beat_index": 2, "start_sec": 4.65, "end_sec": 6.8, "punch_scale": 1.0, "audio_path": "b2.wav"},
            {"beat_index": 3, "start_sec": 7.40, "end_sec": 9.5, "punch_scale": 1.12, "audio_path": "b3.wav"},
        ]
        infos = [{"duration": 8.0, "width": 720, "height": 1280, "has_audio": True} for _ in range(7)]
        plan = make_timelapse.build_filter_complex(
            infos,
            narration_tracks=tracks,
            ass_path="/tmp/b.ass",
            punch_scale=1.12,
        )
        fc = plan["filter_complex"]
        self.assertTrue(plan["has_punch_cuts"])
        # 가운데 아래쪽 기준(bottom-center) 1.12x 크롭 + 하드컷 overlay, 줌 애니메이션 없음
        self.assertIn("scale=1210:2150:flags=lanczos,crop=1080:1920:(iw-1080)/2:ih-1920[vzoom]", fc)
        self.assertIn("overlay=0:0:shortest=1:enable='gte(t,2.250)*lt(t,4.650)+gte(t,7.400)*lt(t,54.600)'", fc)
        self.assertNotIn("zoompan", fc)

    def test_callout_filters_label_and_arrow_with_json_position(self):
        raw_beats = [
            {
                "clip": 0,
                "text": "Beat with label.",
                "callout": {
                    "text": "ice pocket",
                    "kind": "label",
                    "x_ratio": 0.42,
                    "y_ratio": 0.28,
                    "target_y_ratio": 0.62,
                    "duration_sec": 1.8,
                },
            },
            {
                "clip": 1,
                "text": "Beat with arrow.",
                "callout": {
                    "text": "WIND →",
                    "kind": "arrow",
                    "x_ratio": 0.36,
                    "y_ratio": 0.30,
                    "target_y_ratio": 0.66,
                    "duration_sec": 1.9,
                    "direction": "right",
                },
            },
        ]
        norm = make_timelapse.normalize_beats(raw_beats)
        self.assertEqual(norm[0]["callout"]["display_text"], "ICE POCKET")
        self.assertEqual(norm[1]["callout"]["display_text"], "WIND →")
        tracks = [
            {"beat_index": 0, "start_sec": 0.05, "end_sec": 2.4, "callout": norm[0]["callout"]},
            {"beat_index": 1, "start_sec": 7.40, "end_sec": 9.8, "callout": norm[1]["callout"]},
        ]
        filters = make_timelapse.build_callout_filters(tracks, expected_dur=54.6, fontfile="")
        joined = ",".join(filters)
        self.assertIn("text='ICE POCKET'", joined)
        self.assertIn("text='WIND →'", joined)
        self.assertIn("fontcolor=white", joined)
        self.assertIn("between(t,0.050,1.850)", joined)
        self.assertIn("between(t,7.400,9.300)", joined)
        # y_ratio=0.28 → 538, y_ratio=0.30 → 576 (위쪽 하늘 자리 25~32%)
        self.assertIn(":y=538:", joined)
        self.assertIn(":y=576:", joined)
        # 아래 가리키는 대상까지 얇은 세로 지시선(drawbox w=3, h>400) 생성 확인
        stem_heights = [int(m.group(1)) for m in re.finditer(r"drawbox=x=\d+:y=\d+:w=3:h=(\d+):", joined)]
        self.assertTrue(any(h >= 400 for h in stem_heights), f"expected downward leader line, got {stem_heights}")

    def test_compute_beat_metrics_and_markdown_table(self):
        tracks = [
            {"beat_index": 0, "clip": 0, "start_sec": 0.05, "end_sec": 2.25, "raw_duration_sec": 2.2, "duration_sec": 2.2, "speed_factor": 1.0, "punch_scale": 1.0, "callout": None, "overflow": False, "text": "One."},
            {"beat_index": 1, "clip": 0, "start_sec": 2.55, "end_sec": 4.85, "raw_duration_sec": 2.3, "duration_sec": 2.3, "speed_factor": 1.0, "punch_scale": 1.12, "callout": {"display_text": "TEST", "kind": "label"}, "overflow": False, "text": "Two."},
        ]
        metrics = make_timelapse.compute_beat_metrics(tracks, total_duration_sec=5.0)
        self.assertEqual(metrics["beat_count"], 2)
        self.assertAlmostEqual(metrics["total_speech_sec"], 4.5, places=2)
        self.assertAlmostEqual(metrics["total_silence_sec"], 0.5, places=2)
        self.assertAlmostEqual(metrics["max_intra_clip_gap_sec"], 0.3, places=2)
        self.assertEqual(metrics["intra_gaps_over_0_4s"], 0)
        self.assertEqual(metrics["fit_status"], "pass")
        md = make_timelapse.format_beat_metrics_markdown(metrics)
        self.assertIn("Beat Audio & Gap Metrics", md)
        self.assertIn("TEST (label)", md)

    def test_three_tier_zoom_framing_no_consecutive_same_and_1_30_cap(self):
        # 3단계(1.00/1.18/1.30) + 기준점(50/58/66%) 자동 배치 및 연속 동일 배율 금지 검증
        raw_beats = [
            {"clip": i // 3, "text": f"Beat {i}."} for i in range(9)
        ]
        norm = make_timelapse.normalize_beats(raw_beats)
        framed = make_timelapse.assign_beat_framing(
            norm,
            zoom_tiers=[1.0, 1.18, 1.3],
            anchor_y_tiers=[0.5, 0.58, 0.66],
        )
        self.assertEqual(len(framed), 9)
        for idx in range(1, len(framed)):
            self.assertNotEqual(framed[idx]["scale"], framed[idx - 1]["scale"])
            self.assertLessEqual(framed[idx]["scale"], 1.30)
            self.assertIn(framed[idx]["anchor_y"], (0.5, 0.58, 0.66))

        # 연속 동일 배율 명시 시 ValueError
        dup_beats = make_timelapse.normalize_beats(
            [
                {"clip": 0, "text": "One.", "scale": 1.18, "anchor_y": 0.58},
                {"clip": 0, "text": "Two.", "scale": 1.18, "anchor_y": 0.66},
            ]
        )
        with self.assertRaises(ValueError):
            make_timelapse.assign_beat_framing(dup_beats, zoom_tiers=[1.0, 1.18, 1.3])

        # 720p 화질 상한 1.30 초과(예: 1.36) 거부
        with self.assertRaises(ValueError):
            make_timelapse.normalize_beats([{"clip": 0, "text": "Too zoomed.", "scale": 1.36}])

    def test_v2_zoom_tiers_and_event_motion_filters_without_zoompan(self):
        tracks = [
            {"beat_index": 0, "clip": 0, "start_sec": 0.05, "end_sec": 2.0, "punch_scale": 1.0, "anchor_y": 0.50, "motion": None, "audio_path": "b0.wav"},
            {"beat_index": 1, "clip": 0, "start_sec": 2.30, "end_sec": 4.2, "punch_scale": 1.18, "anchor_y": 0.58, "motion": None, "audio_path": "b1.wav"},
            {"beat_index": 2, "clip": 0, "start_sec": 4.50, "end_sec": 6.5, "punch_scale": 1.30, "anchor_y": 0.66, "motion": None, "audio_path": "b2.wav"},
            {"beat_index": 3, "clip": 1, "start_sec": 7.40, "end_sec": 9.0, "punch_scale": 1.18, "anchor_y": 0.58, "motion": {"type": "push_in", "rate_per_sec": 0.06}, "audio_path": "b3.wav"},
            {"beat_index": 4, "clip": 1, "start_sec": 9.40, "end_sec": 11.2, "punch_scale": 1.18, "anchor_y": 0.50, "motion": {"type": "pull_out", "rate_per_sec": 0.03}, "audio_path": "b4.wav"},
        ]
        infos = [{"duration": 8.0, "width": 720, "height": 1280, "has_audio": True} for _ in range(7)]
        plan = make_timelapse.build_filter_complex(
            infos,
            narration_tracks=tracks,
            ass_path="/tmp/b.ass",
            punch_scale=1.18,
        )
        fc = plan["filter_complex"]
        self.assertTrue(plan["has_punch_cuts"])
        self.assertNotIn("zoompan", fc)
        # 단일 패스 3단계(1.18x +0.18, 1.30x +0.30) + 기준점(0.58, 0.66) 확인
        self.assertIn("0.1800*gte(t,2.300)*lt(t,4.500)", fc)
        self.assertIn("0.3000*gte(t,4.500)*lt(t,7.400)", fc)
        self.assertIn("0.5800*gte(t,2.300)*lt(t,4.500)", fc)
        self.assertIn("0.6600*gte(t,4.500)*lt(t,7.400)", fc)
        # 사건 비트 2개 느린 당기기(+0.06*(t-s)) / 느린 물러나기(-0.03*(t-s)) 확인
        self.assertIn("0.1800+0.0600*(t-7.400)", fc)
        self.assertIn("0.1800-0.0300*(t-9.400)", fc)

    def test_subtitle_splits_only_over_2s_at_natural_break(self):
        # 2초 이하 문장은 나누지 않음
        self.assertEqual(
            make_timelapse.split_subtitle_at_natural_break("Why would anyone build here?", 1.1, max_chunk_sec=2.0),
            ["Why would anyone build here?"],
        )
        # 2초 넘는 문장은 자연스러운 끊는 곳에서 2개로 분할
        p0 = make_timelapse.split_subtitle_at_natural_break(
            "This research station is built inside a cliff of ice.", 2.75, max_chunk_sec=2.0
        )
        self.assertEqual(p0, ["This research station is built", "inside a cliff of ice."])
        p10 = make_timelapse.split_subtitle_at_natural_break(
            "Wind sweeps snow underneath instead of piling it up.", 2.44, max_chunk_sec=2.0
        )
        self.assertEqual(p10, ["Wind sweeps snow underneath", "instead of piling it up."])
        p17 = make_timelapse.split_subtitle_at_natural_break(
            "The antenna rises. Warm air starts to flow.", 2.81, max_chunk_sec=2.0
        )
        self.assertEqual(p17, ["The antenna rises.", "Warm air starts to flow."])

        # ASS 생성 시 2초 넘는 비트만 2개 이벤트로 나뉘고 모든 이벤트가 2.0초 이하
        tracks = [
            {"beat_index": 0, "clip": 0, "text": "Why would anyone build here?", "window_start_sec": 0.0, "window_end_sec": 7.35, "start_sec": 0.05, "end_sec": 1.15},
            {"beat_index": 1, "clip": 0, "text": "The antenna rises. Warm air starts to flow.", "window_start_sec": 0.0, "window_end_sec": 7.35, "start_sec": 1.50, "end_sec": 4.30},
        ]
        with tempfile.TemporaryDirectory() as td:
            ass_path = os.path.join(td, "split.ass")
            make_timelapse.write_timelapse_ass(
                ass_path, tracks, subtitle_pos_ratio=0.15, max_subtitle_chunk_sec=2.0
            )
            with open(ass_path, encoding="utf-8") as f:
                dlines = [ln for ln in f.read().splitlines() if ln.startswith("Dialogue:")]
        # 비트 0(1.45s)은 1개, 비트 1(2.92s)은 2개 → 총 3개 이벤트
        self.assertEqual(len(dlines), 3)

        def _parse_ass_sec(ts):
            h, m, s = ts.split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)

        for dl in dlines:
            parts = dl.split(",")
            dur = _parse_ass_sec(parts[2]) - _parse_ass_sec(parts[1])
            self.assertLessEqual(dur, 2.02)

    def test_render_cross_section_diagram_and_overlay_timing(self):
        with tempfile.TemporaryDirectory() as td:
            out_png = os.path.join(td, "diagram.png")
            make_timelapse.render_cross_section_diagram(out_png, width=1080, height=1920, bg_alpha=212)
            self.assertTrue(os.path.isfile(out_png))
            self.assertGreater(os.path.getsize(out_png), 10000)
            from PIL import Image

            with Image.open(out_png) as im:
                self.assertEqual(im.size, (1080, 1920))
                self.assertEqual(im.mode, "RGBA")
                # 상단 반투명 어두운 바탕 알파(212) 확인
                self.assertEqual(im.getpixel((50, 50))[3], 212)

        tracks = [
            {"beat_index": 8, "start_sec": 19.0, "end_sec": 21.0},
            {"beat_index": 9, "start_sec": 21.5, "end_sec": 22.6},
            {"beat_index": 10, "start_sec": 23.0, "end_sec": 25.4},
            {"beat_index": 11, "start_sec": 25.8, "end_sec": 27.5},
        ]
        resolved = make_timelapse.resolve_overlay_timings(
            [{"id": "air_gap", "type": "cross_section", "start_beat": 9, "end_beat": 10, "duration_sec": 3.0}],
            tracks,
            expected_dur=50.0,
        )
        self.assertEqual(len(resolved), 1)
        self.assertAlmostEqual(resolved[0]["start_sec"], 21.5, places=2)
        self.assertAlmostEqual(resolved[0]["end_sec"], 24.5, places=2)
        self.assertAlmostEqual(resolved[0]["duration_sec"], 3.0, places=2)

    def test_alt_source_beat_splicing_filter_and_validation(self):
        norm = make_timelapse.normalize_beats(
            [
                {"clip": 0, "text": "Base clip.", "scale": 1.0, "anchor_y": 0.5},
                {"clip": 0, "text": "Alt low view.", "scale": 1.18, "anchor_y": 0.58, "source": "alt_low", "source_start": 1.2},
            ]
        )
        self.assertEqual(norm[1]["source"], "alt_low")
        self.assertEqual(norm[1]["source_start"], 1.2)
        with self.assertRaises(ValueError):
            make_timelapse.normalize_beats([{"clip": 0, "text": "Bad.", "source": "../evil"}])

        tracks = [
            {"beat_index": 0, "clip": 0, "start_sec": 0.05, "end_sec": 2.0, "punch_scale": 1.0, "anchor_y": 0.5, "source": None, "source_start": None, "audio_path": "b0.wav"},
            {"beat_index": 1, "clip": 0, "start_sec": 2.35, "end_sec": 4.4, "punch_scale": 1.18, "anchor_y": 0.58, "source": "alt_low", "source_start": 1.2, "audio_path": "b1.wav"},
        ]
        infos = [{"duration": 8.0, "width": 720, "height": 1280, "has_audio": True} for _ in range(7)]
        plan = make_timelapse.build_filter_complex(
            infos,
            narration_tracks=tracks,
            extra_sources=[{"name": "alt_low", "path": "/tmp/alt_low.mp4"}],
            punch_scale=1.18,
        )
        self.assertTrue(plan["has_alt_sources"])
        # 7 base clips (0..6) + 2 narration WAVs (7..8) → alt_low is input 9
        self.assertIn("[9:v]", plan["filter_complex"])
        self.assertIn("trim=start=1.200", plan["filter_complex"])

    def test_v3_tts_rate_and_tightened_boundary_tail_speeds(self):
        # tts_rate 검증 및 edge-tts --rate=-8% 전달 확인
        self.assertEqual(make_timelapse.normalize_tts_rate("-8%"), "-8%")
        self.assertEqual(make_timelapse.normalize_tts_rate(0.92), "-8%")
        self.assertAlmostEqual(make_timelapse.tts_rate_to_multiplier("-8%"), 0.92, places=3)
        with self.assertRaises(ValueError):
            make_timelapse.normalize_tts_rate("-50%")
        with self.assertRaises(ValueError):
            make_timelapse.normalize_tts_rate("fast")

        captured_cmds = []

        def fake_run(cmd, **kwargs):
            captured_cmds.append(cmd)
            out_idx = cmd.index("--write-media") + 1
            with open(cmd[out_idx], "wb") as f:
                f.write(b"0" * 1024)
            return mock.Mock(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as td:
            out_mp3 = os.path.join(td, "test.mp3")
            with mock.patch.object(make_timelapse.shutil, "which", return_value="/usr/bin/edge-tts"), \
                 mock.patch.object(make_timelapse.subprocess, "run", side_effect=fake_run):
                res = make_timelapse._synthesize_edge_tts("Hello world.", out_mp3, "en-US-AndrewNeural", rate="-8%")
            self.assertEqual(res["rate"], "-8%")
            self.assertIn("--rate=-8%", captured_cmds[0])

        # 클립 경계 <=0.20s, 끝 꼬리 <=0.40s 설정값에 따라 클립 배속이 계산되는지 확인
        raw_durs = [8.0] * 7
        base_wins = make_timelapse.compute_segment_windows(
            raw_durs, crossfade_sec=0.15, loop_mode="crossfade", loop_fade_sec=0.5
        )
        raw_items_by_clip = {
            i: [{"raw_dur": 1.8}, {"raw_dur": 1.9}, {"raw_dur": 1.8}]
            for i in range(7)
        }
        speeds = make_timelapse.compute_tightened_clip_speeds(
            raw_durs,
            raw_items_by_clip=raw_items_by_clip,
            base_windows=base_wins,
            max_gap_sec=0.15,
            boundary_gap_max_sec=0.20,
            tail_silence_max_sec=0.40,
        )
        self.assertEqual(len(speeds), 7)
        for s in speeds:
            self.assertGreater(s, 1.0)
            self.assertLessEqual(s, make_timelapse.MAX_CLIP_TIMELAPSE_SPEED)
        tight_wins = make_timelapse.compute_segment_windows(
            [d / s for d, s in zip(raw_durs, speeds)],
            crossfade_sec=0.15,
            loop_mode="crossfade",
            loop_fade_sec=0.5,
        )
        # 각 클립의 끝 꼬리 + 다음 클립 시작 패딩(0.05) <= 0.20s, 마지막 클립 끝 꼬리 <= 0.40s
        for i in range(7):
            win_len = tight_wins[i][1] - tight_wins[i][0]
            used = 0.05 + 5.5 + 2 * 0.15
            tail = win_len - used
            if i < 6:
                self.assertLessEqual(tail + 0.05, 0.205)
            else:
                self.assertLessEqual(tail, 0.40)

    def test_v3_unified_callout_box_style_and_diagram_4_labels(self):
        # 도해 라벨 4개 + 글자 >=32px 상수 확인
        self.assertEqual(make_timelapse.DIAGRAM_LABELS, ("GAP", "STEEL LEGS", "BEDROCK", "ICE CLIFF"))
        self.assertGreaterEqual(make_timelapse.DIAGRAM_LABEL_FONT_SIZE, 32)
        # 영상 라벨 4개가 동일한 박스 색·테두리 스타일을 공유하는지 확인
        tracks = [
            {"beat_index": 0, "start_sec": 0.05, "end_sec": 2.5, "callout": {"display_text": "ICE CLIFF", "kind": "label", "x_ratio": 0.54, "y_ratio": 0.25, "target_y_ratio": 0.38, "duration_sec": 2.0}},
            {"beat_index": 8, "start_sec": 18.0, "end_sec": 20.0, "callout": {"display_text": "LEGS", "kind": "label", "x_ratio": 0.33, "y_ratio": 0.25, "target_y_ratio": 0.75, "duration_sec": 1.8}},
            {"beat_index": 9, "start_sec": 20.2, "end_sec": 21.4, "callout": {"display_text": "GAP", "kind": "label", "x_ratio": 0.68, "y_ratio": 0.25, "target_y_ratio": 0.76, "duration_sec": 1.5}},
            {"beat_index": 11, "start_sec": 24.4, "end_sec": 26.2, "callout": {"display_text": "MODULE", "kind": "label", "x_ratio": 0.68, "y_ratio": 0.25, "target_y_ratio": 0.64, "duration_sec": 1.8}},
        ]
        filters = make_timelapse.build_callout_filters(tracks, expected_dur=46.0, fontfile="")
        joined = ",".join(filters)
        self.assertEqual(joined.count(f"color={make_timelapse.LABEL_BOX_FILL_FFMPEG}:t=fill"), 4)
        self.assertEqual(joined.count(f"color={make_timelapse.LABEL_BOX_BORDER_FFMPEG}:t=2"), 4)

    def test_ep002_job_file_valid_with_21_beats_4_callouts_alt_clips_and_diagram(self):
        ep002_path = os.path.join(os.path.dirname(__file__), "..", "jobs", "timelapse", "ep002.json")
        self.assertTrue(os.path.isfile(ep002_path))
        loaded = make_timelapse.load_job(os.path.dirname(ep002_path), job_path=ep002_path)
        self.assertEqual(loaded["id"], "ep002")
        self.assertEqual(loaded["title"], "Building a School From Desert Dirt | AI Concept Timelapse")
        self.assertTrue(loaded["description"].startswith(make_timelapse.AI_DISCLAIMER_LINE))
        self.assertIn("Rammed earth:", loaded["description"])
        self.assertEqual(loaded["hashtags"], ["#timelapse", "#engineering", "#AIvideo", "#rammedearth"])
        self.assertEqual(len(loaded["sound_cues"]), 6)
        self.assertGreaterEqual(loaded["subtitle_pos_ratio"], 0.14)
        self.assertLessEqual(loaded["subtitle_pos_ratio"], 0.20)
        self.assertEqual(loaded["subtitle_max_chunk_sec"], 2.0)

        beats = loaded["beats"]
        self.assertEqual(len(beats), 21)
        for c in range(7):
            self.assertEqual(len([b for b in beats if b["clip"] == c]), 3)
        self.assertEqual(beats[0]["text"], "These school walls are made of desert dirt.")
        # 바람탑 위치 반영: clip_4 [1] (beat 12) 문장 교체 확인
        self.assertEqual(beats[12]["text"], "Then a tall tower rises above the rooms.")
        self.assertEqual(beats[-1]["text"], "Would you study in a classroom made of earth?")

        # 3단계 배율 + 연속 동일 배율 금지 + 1.30 상한 확인
        prev_scale = None
        for b in beats:
            self.assertIn(b["scale"], (1.0, 1.18, 1.3))
            self.assertLessEqual(b["scale"], 1.30)
            if prev_scale is not None:
                self.assertNotEqual(b["scale"], prev_scale)
            prev_scale = b["scale"]
            wrapped = make_timelapse.wrap_subtitle_lines(b["text"], max_chars=loaded["subtitle_max_chars"])
            self.assertGreaterEqual(len(wrapped), 1)
            self.assertLessEqual(len(wrapped), 2)

        # alt_low → clip_2 [3] (beat 8), alt_top → clip_4 [2] (beat 13), 둘 다 앞 구간(source_start=0.0)
        alt_beats = [(b["beat_index"], b["source"], b["source_start"]) for b in beats if b.get("source")]
        self.assertEqual(
            alt_beats,
            [
                (8, "alt_low", 0.0),
                (13, "alt_top", 0.0),
            ],
        )

        # 화면 라벨 4개 (RAMMED EARTH, WALL ≈ 50 CM (CONCEPT), WINDCATCHER, AIR ↓)
        callouts = [(b["clip"], b["beat_index"], b["callout"]) for b in beats if b["callout"]]
        self.assertEqual(len(callouts), 4)
        self.assertEqual(
            [(c, co["display_text"], co["kind"]) for c, _, co in callouts],
            [
                (2, "RAMMED EARTH", "label"),
                (3, "WALL ≈ 50 CM (CONCEPT)", "label"),
                (4, "WINDCATCHER", "label"),
                (4, "AIR ↓", "arrow"),
            ],
        )
        sub_bounds = make_timelapse.compute_subtitle_block_bounds(
            subtitle_pos_ratio=loaded["subtitle_pos_ratio"], line_count=2
        )
        for _, _, co in callouts:
            self.assertGreaterEqual(co["duration_sec"], 1.5)
            self.assertLessEqual(co["duration_sec"], 2.5)
            self.assertGreaterEqual(co["y_ratio"], 0.25)
            self.assertLessEqual(co["y_ratio"], 0.32)
            self.assertGreater(int(round(1920 * co["y_ratio"])), sub_bounds["bottom_y"] + 20)
            self.assertIsNotNone(co["target_y_ratio"])
            self.assertGreater(co["target_y_ratio"], co["y_ratio"])

        # 단면 도해 1장 (job JSON variant + labels)
        self.assertEqual(len(loaded["overlays"]), 1)
        ov = loaded["overlays"][0]
        self.assertEqual(ov["type"], "cross_section")
        self.assertEqual(ov["variant"], "desert_windcatcher")
        self.assertEqual(ov["labels"], ["WIND", "EARTH", "SHADE", "AIRFLOW"])

    def test_render_desert_windcatcher_diagram_from_job_config(self):
        with tempfile.TemporaryDirectory() as td:
            out_png = os.path.join(td, "ep002_diagram.png")
            make_timelapse.render_cross_section_diagram(
                out_png,
                width=1080,
                height=1920,
                bg_alpha=212,
                variant="desert_windcatcher",
                labels=["WIND", "EARTH", "SHADE", "AIRFLOW"],
            )
            self.assertTrue(os.path.isfile(out_png))
            self.assertGreater(os.path.getsize(out_png), 10000)
            from PIL import Image

            with Image.open(out_png) as im:
                self.assertEqual(im.size, (1080, 1920))
                self.assertEqual(im.mode, "RGBA")
                self.assertEqual(im.getpixel((50, 50))[3], 212)

        with self.assertRaises(ValueError):
            make_timelapse.normalize_overlays(
                [{"type": "cross_section", "variant": "unknown_variant", "start_beat": 0}],
                beat_count=5,
            )
        with self.assertRaises(ValueError):
            make_timelapse.normalize_overlays(
                [{"type": "cross_section", "variant": "desert_windcatcher", "labels": ["ONLY", "TWO"], "start_beat": 0}],
                beat_count=5,
            )

    def test_render_airform_dome_diagram_from_ep008_config(self):
        # EP-008 job의 airform_dome + reveal_end + 4개 라벨 정규화 및 기본 라벨 확인
        norm_ep008 = make_timelapse.normalize_overlays(
            [
                {
                    "id": "airform_shell_diagram",
                    "type": "cross_section",
                    "layout": "reveal_end",
                    "variant": "airform_dome",
                    "labels": ["FABRIC", "FOAM", "STEEL", "CONCRETE"],
                    "duration_sec": 2.8,
                    "bg_alpha": 212,
                }
            ],
            beat_count=21,
        )
        self.assertEqual(len(norm_ep008), 1)
        ov = norm_ep008[0]
        self.assertEqual(ov["variant"], "airform_dome")
        self.assertEqual(ov["layout"], "reveal_end")
        self.assertEqual(ov["labels"], ["FABRIC", "FOAM", "STEEL", "CONCRETE"])
        self.assertIsNone(ov["start_beat"])

        norm_default_labels = make_timelapse.normalize_overlays(
            [{"type": "cross_section", "layout": "reveal_end", "variant": "airform_dome"}],
            beat_count=5,
        )
        self.assertEqual(norm_default_labels[0]["labels"], ["FABRIC", "FOAM", "STEEL", "CONCRETE"])

        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            out_png = os.path.join(td, "ep008_airform_dome.png")
            make_timelapse.render_cross_section_diagram(
                out_png,
                width=1080,
                height=1920,
                bg_alpha=212,
                variant="airform_dome",
                labels=["FABRIC", "FOAM", "STEEL", "CONCRETE"],
            )
            self.assertTrue(os.path.isfile(out_png))
            self.assertGreater(os.path.getsize(out_png), 10000)

            with Image.open(out_png) as im:
                self.assertEqual(im.size, (1080, 1920))
                self.assertEqual(im.mode, "RGBA")
                # 자막 자리(위)·오른쪽 12%·아래 20% 안전영역은 도해가 침범하지 않아 바탕 alpha(212) 유지
                for safe_xy in ((50, 50), (540, 280), (1020, 1000), (540, 1700)):
                    self.assertEqual(im.getpixel(safe_xy)[3], 212)

                # 반구 4층(바깥→안쪽: 흰 천 → 노란 폼 → 철근 → 회색 콘크리트) 색상 구분 확인
                # 각도 115도 지점은 바람 화살표·지시선과 겹치지 않는 순수 4층 단면 구간
                cx_dome, ground_y = 474, 1270
                rad = math.radians(115.0)
                p_fabric = im.getpixel((int(round(cx_dome + 318 * math.cos(rad))), int(round(ground_y - 318 * math.sin(rad)))))
                p_foam = im.getpixel((int(round(cx_dome + 291 * math.cos(rad))), int(round(ground_y - 291 * math.sin(rad)))))
                p_steel = im.getpixel((int(round(cx_dome + 255 * math.cos(rad))), int(round(ground_y - 255 * math.sin(rad)))))
                p_concrete = im.getpixel((int(round(cx_dome + 206 * math.cos(rad))), int(round(ground_y - 206 * math.sin(rad)))))

                self.assertGreater(p_fabric[0], 180)
                self.assertGreater(p_fabric[1], 185)
                self.assertGreater(p_fabric[2], 190)
                self.assertGreater(p_foam[0], 170)
                self.assertGreater(p_foam[1], 140)
                self.assertGreater(p_foam[0] - p_foam[2], 60)
                self.assertGreaterEqual(p_steel[2], p_steel[0])
                self.assertLess(abs(p_concrete[0] - p_concrete[2]), 40)

            reveal_png = os.path.join(td, "ep008_airform_reveal_end.png")
            make_timelapse.render_overlay_diagram_for_layout(
                reveal_png,
                layout="reveal_end",
                variant="airform_dome",
                labels=["FABRIC", "FOAM", "STEEL", "CONCRETE"],
                bg_alpha=212,
                subtitle_pos_ratio=0.15,
            )
            self.assertTrue(os.path.isfile(reveal_png))
            with Image.open(reveal_png) as rim:
                self.assertEqual(rim.size, (1080, 1920))
                self.assertEqual(rim.mode, "RGBA")
                # reveal_end 왼쪽 시안 악센트 바 확인
                self.assertGreater(rim.getpixel((1, 960))[2], 200)

    def test_render_lava_barrier_diagram_inset_full_and_reveal_end(self):
        # EP-006용 lava_barrier 2칸 도해 정규화, 기본 4개 한 단어 라벨(LAVA·BARRIER·ASH·ROOF), inset/full/reveal_end 검증
        norm_ep006 = make_timelapse.normalize_overlays(
            [
                {
                    "id": "lava_barrier_inset",
                    "type": "cross_section",
                    "layout": "inset",
                    "position": "top_right",
                    "variant": "lava_barrier",
                    "labels": ["LAVA", "BARRIER", "ASH", "ROOF"],
                    "start_beat": 6,
                    "end_beat": 8,
                    "duration_sec": 3.0,
                    "bg_alpha": 212,
                }
            ],
            beat_count=21,
        )
        self.assertEqual(len(norm_ep006), 1)
        ov = norm_ep006[0]
        self.assertEqual(ov["variant"], "lava_barrier")
        self.assertEqual(ov["layout"], "inset")
        self.assertEqual(ov["position"], "top_right")
        self.assertEqual(ov["labels"], ["LAVA", "BARRIER", "ASH", "ROOF"])

        # labels 생략 시 기본값 LAVA·BARRIER·ASH·ROOF 자동 적용
        norm_default = make_timelapse.normalize_overlays(
            [{"type": "cross_section", "layout": "full", "variant": "lava_barrier", "start_beat": 0}],
            beat_count=5,
        )
        self.assertEqual(norm_default[0]["labels"], ["LAVA", "BARRIER", "ASH", "ROOF"])

        # 라벨 개수 오류 거부
        with self.assertRaises(ValueError):
            make_timelapse.normalize_overlays(
                [{"type": "cross_section", "variant": "lava_barrier", "labels": ["LAVA", "BARRIER"], "start_beat": 0}],
                beat_count=5,
            )

        # inset 배치가 9:16 위 자막 자리(subtitle_pos_ratio=0.15/0.18)와 오른쪽 12%·아래 20%를 가리지 않는지 확인
        for sub_ratio in (0.15, 0.18):
            sub_bounds = make_timelapse.compute_subtitle_block_bounds(1080, 1920, subtitle_pos_ratio=sub_ratio, line_count=2)
            for pos in ("top_right", "top_left", "mid_left"):
                geom = make_timelapse.compute_overlay_layout_geometry(
                    layout="inset", width=1080, height=1920, subtitle_pos_ratio=sub_ratio, position=pos
                )
                cx0, cy0, cx1, cy1 = geom["content_box"]
                self.assertGreater(cy0, sub_bounds["bottom_y"] + 15)
                self.assertLessEqual(cx1, math.floor(1080 * 0.88))
                self.assertLessEqual(cy1, math.floor(1920 * 0.80))

        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            # 1) full 레이아웃 렌더링 + 안전영역 + 좌/우 2칸 핵심 요소 색상 검증
            full_png = os.path.join(td, "ep006_lava_barrier_full.png")
            make_timelapse.render_overlay_diagram_for_layout(
                full_png,
                layout="full",
                variant="lava_barrier",
                labels=["LAVA", "BARRIER", "ASH", "ROOF"],
                bg_alpha=212,
                subtitle_pos_ratio=0.15,
            )
            self.assertTrue(os.path.isfile(full_png))
            self.assertGreater(os.path.getsize(full_png), 10000)

            with Image.open(full_png) as im:
                self.assertEqual(im.size, (1080, 1920))
                self.assertEqual(im.mode, "RGBA")
                # 위 자막 자리(0~520)·오른쪽 12%(>=950)·아래 20%(>=1536) 안전영역 비침범 확인
                for safe_xy in ((50, 50), (540, 280), (540, 480), (1020, 1000), (540, 1700)):
                    self.assertEqual(im.getpixel(safe_xy)[3], 212)

                # 왼쪽 칸 상류 용암 흐름(주황-빨강: R > B + 60)
                p_lava = im.getpixel((358, 690))
                self.assertGreater(p_lava[0], 140)
                self.assertGreater(p_lava[0] - p_lava[2], 60)

                # 왼쪽 칸 방벽 뒤 건물 창문(따뜻한 노랑: R, G 높음)
                p_bldg_win = im.getpixel((325, 1188))
                self.assertGreater(p_bldg_win[0], 150)
                self.assertGreater(p_bldg_win[1], 130)

                # 오른쪽 칸 위 완만한 지붕 위 화산재 더미(회색 균형 톤)
                p_ash = im.getpixel((680, 804))
                self.assertGreater(p_ash[0], 110)
                self.assertLess(abs(p_ash[0] - p_ash[2]), 35)

                # 오른쪽 칸 아래 가파른 지붕 미끄러짐 시안 화살표(B > R + 60)
                p_slide = im.getpixel((611, 1156))
                self.assertGreater(p_slide[2], 170)
                self.assertGreater(p_slide[2] - p_slide[0], 50)

            # 2) inset 레이아웃 렌더링 크기·테두리 확인
            inset_png = os.path.join(td, "ep006_lava_barrier_inset.png")
            make_timelapse.render_overlay_diagram_for_layout(
                inset_png,
                layout="inset",
                variant="lava_barrier",
                labels=["LAVA", "BARRIER", "ASH", "ROOF"],
                bg_alpha=212,
                subtitle_pos_ratio=0.15,
                position="top_right",
            )
            self.assertTrue(os.path.isfile(inset_png))
            self.assertGreater(os.path.getsize(inset_png), 5000)
            with Image.open(inset_png) as iim:
                self.assertEqual(iim.size, (454, 490))
                self.assertEqual(iim.mode, "RGBA")
                # inset 시안 외곽선 확인
                self.assertGreater(iim.getpixel((1, 245))[2], 200)

            # 3) reveal_end 레이아웃 렌더링 크기·시안 악센트 바 확인
            rev_png = os.path.join(td, "ep006_lava_barrier_reveal_end.png")
            make_timelapse.render_overlay_diagram_for_layout(
                rev_png,
                layout="reveal_end",
                variant="lava_barrier",
                labels=["LAVA", "BARRIER", "ASH", "ROOF"],
                bg_alpha=212,
                subtitle_pos_ratio=0.15,
            )
            self.assertTrue(os.path.isfile(rev_png))
            with Image.open(rev_png) as rim:
                self.assertEqual(rim.size, (1080, 1920))
                self.assertEqual(rim.mode, "RGBA")
                self.assertGreater(rim.getpixel((1, 960))[2], 200)

        # build_filter_complex에서 EP-006 기준(subtitle_pos_ratio=0.15) inset 필터가 정상 생성되는지 확인
        infos = [{"duration": 8.0, "width": 720, "height": 1280, "has_audio": True} for _ in range(7)]
        tracks = [
            {"beat_index": 0, "clip": 0, "start_sec": 0.1, "end_sec": 2.0, "punch_scale": 1.0, "anchor_y": 0.5, "audio_path": "b0.wav"},
            {"beat_index": 1, "clip": 2, "start_sec": 16.0, "end_sec": 19.0, "punch_scale": 1.18, "anchor_y": 0.58, "audio_path": "b1.wav"},
        ]
        plan = make_timelapse.build_filter_complex(
            infos,
            narration_tracks=tracks,
            overlay_inputs=[
                {
                    "id": "lava_barrier_inset",
                    "type": "cross_section",
                    "layout": "inset",
                    "position": "top_right",
                    "variant": "lava_barrier",
                    "start_sec": 16.0,
                    "end_sec": 19.0,
                }
            ],
            subtitle_pos_ratio=0.15,
        )
        self.assertIn("overlay=486:432:", plan["filter_complex"])

    def test_overlay_layouts_validation_geometry_safe_zones_and_rendering(self):
        # 기본 layout은 full, ep001/ep002 하위 호환 확인
        norm_def = make_timelapse.normalize_overlays(
            [{"type": "cross_section", "start_beat": 2, "end_beat": 3}],
            beat_count=6,
        )
        self.assertEqual(norm_def[0]["layout"], "full")

        # inset / split(vertical, horizontal) / reveal_end(start_beat 생략 포함) 정규화
        norm_all = make_timelapse.normalize_overlays(
            [
                {"id": "ov_in", "type": "cross_section", "layout": "inset", "start_beat": 1},
                {"id": "ov_sp_v", "type": "cross_section", "layout": "split", "start_beat": 2},
                {"id": "ov_sp_h", "type": "cross_section", "layout": "split", "split_axis": "left_right", "start_beat": 3},
                {"id": "ov_rev", "type": "cross_section", "layout": "reveal_end", "duration_sec": 2.5},
            ],
            beat_count=6,
        )
        self.assertEqual([o["layout"] for o in norm_all], ["full" if False else x for x in ("inset", "split", "split", "reveal_end")])
        self.assertEqual(norm_all[1]["split_axis"], "vertical")
        self.assertEqual(norm_all[2]["split_axis"], "horizontal")
        self.assertIsNone(norm_all[3]["start_beat"])

        with self.assertRaises(ValueError):
            make_timelapse.normalize_overlays([{"type": "cross_section", "layout": "floating", "start_beat": 0}], beat_count=5)
        with self.assertRaises(ValueError):
            make_timelapse.normalize_overlays([{"type": "cross_section", "layout": "split", "split_axis": "diagonal", "start_beat": 0}], beat_count=5)

        # 모든 layout이 자막 자리(위 0.15~0.18)·오른쪽 12%(<=950)·아래 20%(<=1536) 안전영역 규칙을 지키는지 검증
        w, h = 1080, 1920
        right_limit = math.floor(w * 0.88)
        bottom_limit = math.floor(h * 0.80)
        for sub_ratio in (0.15, 0.18):
            sub_bounds = make_timelapse.compute_subtitle_block_bounds(w, h, subtitle_pos_ratio=sub_ratio, line_count=2)
            for layout, axis in (
                ("full", "vertical"),
                ("inset", "vertical"),
                ("split", "vertical"),
                ("split", "horizontal"),
                ("reveal_end", "vertical"),
            ):
                with self.subTest(sub_ratio=sub_ratio, layout=layout, axis=axis):
                    geom = make_timelapse.compute_overlay_layout_geometry(
                        layout=layout, width=w, height=h, subtitle_pos_ratio=sub_ratio, split_axis=axis
                    )
                    cx0, cy0, cx1, cy1 = geom["content_box"]
                    self.assertGreaterEqual(cx0, 0)
                    self.assertLessEqual(cx1, right_limit)
                    self.assertLessEqual(cy1, bottom_limit)
                    self.assertGreater(cy0, sub_bounds["bottom_y"] + 15)
                    if layout == "inset":
                        # 화면 오른쪽 위 약 40% 작은 창
                        self.assertGreaterEqual(geom["panel_w"] / float(w), 0.38)
                        self.assertLessEqual(geom["panel_w"] / float(w), 0.45)
                        self.assertGreater(geom["x"], w * 0.40)
                    elif layout == "split" and axis == "vertical":
                        self.assertEqual(geom["video_h"], h // 2)
                        self.assertEqual(geom["panel_h"], h // 2)
                    elif layout == "split" and axis == "horizontal":
                        self.assertEqual(geom["video_w"], w // 2)
                        self.assertEqual(geom["panel_w"], w // 2)

        # PNG 렌더링 크기 검증
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            for layout, axis, exp_size in (
                ("full", "vertical", (1080, 1920)),
                ("inset", "vertical", (454, 490)),
                ("split", "vertical", (1080, 960)),
                ("split", "horizontal", (540, 1920)),
                ("reveal_end", "vertical", (1080, 1920)),
            ):
                out_png = os.path.join(td, f"{layout}_{axis}.png")
                make_timelapse.render_overlay_diagram_for_layout(
                    out_png,
                    layout=layout,
                    variant="desert_windcatcher",
                    subtitle_pos_ratio=0.18,
                    split_axis=axis,
                )
                self.assertTrue(os.path.isfile(out_png))
                with Image.open(out_png) as im:
                    self.assertEqual(im.size, exp_size)
                    self.assertEqual(im.mode, "RGBA")

        # reveal_end(start_beat 생략)은 마지막 클립 끝 구간에 자동 배치 + 슬라이드인 필터 생성 확인
        tracks = [
            {"beat_index": 0, "clip": 0, "start_sec": 0.1, "end_sec": 2.0, "punch_scale": 1.0, "anchor_y": 0.5, "audio_path": "b0.wav"},
            {"beat_index": 1, "clip": 6, "start_sec": 48.0, "end_sec": 50.5, "punch_scale": 1.18, "anchor_y": 0.5, "audio_path": "b1.wav"},
            {"beat_index": 2, "clip": 6, "start_sec": 50.8, "end_sec": 53.6, "punch_scale": 1.3, "anchor_y": 0.62, "audio_path": "b2.wav"},
        ]
        resolved_rev = make_timelapse.resolve_overlay_timings(
            [{"id": "rev1", "type": "cross_section", "layout": "reveal_end", "start_beat": None, "end_beat": None, "duration_sec": 2.8}],
            tracks,
            expected_dur=54.6,
            segment_windows=[(0.0, 7.35)] * 6 + [(47.0, 54.6)],
        )
        self.assertEqual(len(resolved_rev), 1)
        self.assertAlmostEqual(resolved_rev[0]["start_sec"], 51.8, places=2)
        self.assertAlmostEqual(resolved_rev[0]["end_sec"], 54.6, places=2)

        infos = [{"duration": 8.0, "width": 720, "height": 1280, "has_audio": True} for _ in range(7)]
        for ov_cfg, expected_token in (
            ({"id": "in1", "type": "cross_section", "layout": "inset", "start_sec": 10.0, "end_sec": 12.8}, "overlay=486:435:"),
            ({"id": "sp1", "type": "cross_section", "layout": "split", "split_axis": "vertical", "start_sec": 10.0, "end_sec": 12.8}, "crop=1080:960:0:360"),
            ({"id": "sp2", "type": "cross_section", "layout": "split", "split_axis": "horizontal", "start_sec": 10.0, "end_sec": 12.8}, "crop=540:1920:270:0"),
            ({"id": "rv1", "type": "cross_section", "layout": "reveal_end", "start_sec": 51.8, "end_sec": 54.6}, "overlay=x='W*(1-min(1,max(0,(t-51.800)/"),
        ):
            plan = make_timelapse.build_filter_complex(
                infos,
                narration_tracks=tracks,
                overlay_inputs=[ov_cfg],
                subtitle_pos_ratio=0.18,
            )
            self.assertIn(expected_token, plan["filter_complex"])

    def test_motion_pan_left_pan_right_and_hold_filters_and_metrics(self):
        self.assertEqual(
            make_timelapse.normalize_motion({"type": "pan_left"}),
            {"type": "pan_left", "rate_per_sec": make_timelapse.DEFAULT_PAN_RATE_PER_SEC},
        )
        self.assertEqual(
            make_timelapse.normalize_motion({"type": "pan_right", "rate_per_sec": 0.05}),
            {"type": "pan_right", "rate_per_sec": 0.05},
        )
        self.assertEqual(
            make_timelapse.normalize_motion({"type": "hold"}),
            {"type": "hold", "rate_per_sec": 0.0},
        )
        with self.assertRaises(ValueError):
            make_timelapse.normalize_motion({"type": "hold", "rate_per_sec": 0.05})
        with self.assertRaises(ValueError):
            make_timelapse.normalize_motion({"type": "spin"})

        tracks = [
            {"beat_index": 0, "clip": 0, "start_sec": 0.05, "end_sec": 2.2, "punch_scale": 1.0, "anchor_y": 0.50, "motion": {"type": "pan_left", "rate_per_sec": 0.04}, "audio_path": "b0.wav"},
            {"beat_index": 1, "clip": 0, "start_sec": 2.40, "end_sec": 4.6, "punch_scale": 1.18, "anchor_y": 0.58, "motion": {"type": "pan_right", "rate_per_sec": 0.05}, "audio_path": "b1.wav"},
            {"beat_index": 2, "clip": 0, "start_sec": 4.80, "end_sec": 6.8, "punch_scale": 1.30, "anchor_y": 0.62, "motion": {"type": "hold", "rate_per_sec": 0.0}, "audio_path": "b2.wav"},
        ]
        parts, out_lbl = make_timelapse.build_punch_cut_filters("vbase", "vpunch", tracks, expected_dur=7.35)
        self.assertEqual(out_lbl, "vpunch")
        joined = ";".join(parts)
        self.assertNotIn("zoompan", joined)
        # scale=1.0인 pan_left 비트도 검은 여백 없이 최소 1.12x(delta 0.1200) 오버캔 확보 + 동적 가로 crop
        self.assertIn("0.1200*gte(t,0.000)*lt(t,2.400)", joined)
        self.assertIn("'(iw-1080)*(", joined)
        # pan_left는 감소(-), pan_right는 증가(+)
        self.assertRegex(joined, r"max\(0\.0000,0\.\d+-\d+\.\d+\*\(t-0\.000\)\)")
        self.assertRegex(joined, r"max\(0\.0000,0\.\d+\+\d+\.\d+\*\(t-2\.400\)\)")
        # hold 비트는 시간 변화 없이 고정 배율(0.3000) 유지
        self.assertIn("0.3000*gte(t,4.800)", joined)

        metrics = make_timelapse.compute_beat_metrics(tracks, total_duration_sec=7.35)
        self.assertIn("pan_left", metrics["beats"][0]["motion"])
        self.assertIn("pan_right", metrics["beats"][1]["motion"])
        self.assertEqual(metrics["beats"][2]["motion"], "hold")

    def test_opening_ground_default_and_preview_end_timeline_and_filters(self):
        # ep001/ep002 기본값 opening="ground"
        for ep in ("ep001.json", "ep002.json"):
            ep_path = os.path.join(os.path.dirname(__file__), "..", "jobs", "timelapse", ep)
            loaded = make_timelapse.load_job(os.path.dirname(ep_path), job_path=ep_path)
            self.assertEqual(loaded["opening"], "ground")

        with tempfile.TemporaryDirectory() as td:
            bad_path = os.path.join(td, "bad_open.json")
            with open(bad_path, "w", encoding="utf-8") as f:
                json.dump({"title": "Bad Opening", "opening": "flashback"}, f)
            with self.assertRaises(ValueError):
                make_timelapse.load_job(td, job_path=bad_path)

        infos = [{"duration": 8.0, "width": 720, "height": 1280, "has_audio": True} for _ in range(7)]
        plan_ground = make_timelapse.build_filter_complex(infos, opening="ground")
        plan_prev = make_timelapse.build_filter_complex(infos, opening="preview_end")
        self.assertEqual(plan_ground["opening"], "ground")
        self.assertEqual(plan_ground["opening_preview_sec"], 0.0)
        self.assertEqual(plan_ground["segment_windows"][0][0], 0.0)

        self.assertEqual(plan_prev["opening"], "preview_end")
        self.assertAlmostEqual(plan_prev["opening_preview_sec"], 1.0, places=2)
        self.assertAlmostEqual(plan_prev["expected_duration_sec"], plan_ground["expected_duration_sec"] + 1.0, places=2)
        self.assertAlmostEqual(plan_prev["segment_windows"][0][0], 1.0, places=2)
        self.assertIn("[v6_raw]split=2[v6][vopen_src]", plan_prev["filter_complex"])
        self.assertIn("[vopen][aopen][vbody_open][abody_open]concat=n=2:v=1:a=1[vopened][aopened]", plan_prev["filter_complex"])

        # opening_preview_sec=1.0일 때 첫 비트 펀치컷은 t>=1.000부터 시작해 앞 1초 미리보기를 건드리지 않음
        tracks = [
            {"beat_index": 0, "clip": 0, "start_sec": 1.05, "end_sec": 3.0, "punch_scale": 1.18, "anchor_y": 0.58, "motion": None, "audio_path": "b0.wav"},
            {"beat_index": 1, "clip": 0, "start_sec": 3.20, "end_sec": 5.2, "punch_scale": 1.0, "anchor_y": 0.50, "motion": None, "audio_path": "b1.wav"},
        ]
        plan_prev_beats = make_timelapse.build_filter_complex(infos, narration_tracks=tracks, opening="preview_end")
        self.assertIn("0.1800*gte(t,1.000)*lt(t,3.200)", plan_prev_beats["filter_complex"])

    def test_variety_check_warns_only_when_more_than_2_match_previous_episode(self):
        # 실제 ep001 vs ep002: overlay_layout(full) + opening(ground) 2개만 같고 clip/source가 달라 경고 없음
        ep002_path = os.path.join(os.path.dirname(__file__), "..", "jobs", "timelapse", "ep002.json")
        ep002 = make_timelapse.load_job(os.path.dirname(ep002_path), job_path=ep002_path)
        res_real = make_timelapse.check_episode_variety(ep002, job_path=ep002_path)
        self.assertTrue(res_real["checked"])
        self.assertEqual(res_real["prev_id"], "ep001")
        self.assertEqual(res_real["match_count"], 2)
        self.assertFalse(res_real["warn"])

        def _make_ep(ep_id, layout="full", ov_clip=3, src_clips=(2, 4), opening="ground"):
            beats = []
            for c in range(7):
                entry = {"clip": c, "text": f"Clip {c} beat."}
                if c in src_clips:
                    entry["source"] = "alt_low"
                beats.append(entry)
            return {
                "id": ep_id,
                "title": f"Episode {ep_id}",
                "opening": opening,
                "overlays": [{"id": "d1", "type": "cross_section", "layout": layout, "start_beat": ov_clip, "end_beat": ov_clip}],
                "beats": beats,
            }

        with tempfile.TemporaryDirectory() as td:
            p1 = os.path.join(td, "ep001.json")
            p2 = os.path.join(td, "ep002.json")
            p3 = os.path.join(td, "ep003.json")
            p4 = os.path.join(td, "ep004.json")
            with open(p1, "w", encoding="utf-8") as f:
                json.dump(_make_ep("ep001", layout="full", ov_clip=3, src_clips=(2, 4), opening="ground"), f)
            # ep002: ep001과 3개 일치(layout, ov_clip, opening) -> VARIETY WARN
            with open(p2, "w", encoding="utf-8") as f:
                json.dump(_make_ep("ep002", layout="full", ov_clip=3, src_clips=(1, 5), opening="ground"), f)
            # ep003: ep002와 4개 모두 일치 -> VARIETY WARN
            with open(p3, "w", encoding="utf-8") as f:
                json.dump(_make_ep("ep003", layout="full", ov_clip=3, src_clips=(1, 5), opening="ground"), f)
            # ep004: ep003과 1개만 일치(ov_clip만 같음) -> 경고 없음
            with open(p4, "w", encoding="utf-8") as f:
                json.dump(_make_ep("ep004", layout="inset", ov_clip=3, src_clips=(0, 6), opening="preview_end"), f)

            j1 = make_timelapse.load_job(td, job_path=p1)
            j2 = make_timelapse.load_job(td, job_path=p2)
            j3 = make_timelapse.load_job(td, job_path=p3)
            j4 = make_timelapse.load_job(td, job_path=p4)

            c1 = make_timelapse.check_episode_variety(j1, job_path=p1)
            self.assertFalse(c1["checked"])
            self.assertFalse(c1["warn"])

            c2 = make_timelapse.check_episode_variety(j2, job_path=p2)
            self.assertTrue(c2["checked"])
            self.assertEqual(c2["prev_id"], "ep001")
            self.assertEqual(c2["match_count"], 3)
            self.assertTrue(c2["warn"])
            self.assertIn("VARIETY WARN", c2["message"])

            c3 = make_timelapse.check_episode_variety(j3, job_path=p3)
            self.assertEqual(c3["prev_id"], "ep002")
            self.assertEqual(c3["match_count"], 4)
            self.assertTrue(c3["warn"])
            self.assertIn("VARIETY WARN", c3["message"])

            c4 = make_timelapse.check_episode_variety(j4, job_path=p4)
            self.assertEqual(c4["prev_id"], "ep003")
            self.assertLessEqual(c4["match_count"], 2)
            self.assertFalse(c4["warn"])

    def test_variety_check_uses_explicit_prev_episode_before_filename_order(self):
        # 실제 공개 순서(EP-002→EP-008→EP-006→EP-005...)처럼 파일명 순과 다를 때 prev_episode 우선 비교 검증
        def _make_ep(ep_id, layout="full", ov_clip=3, src_clips=(2, 4), opening="ground", prev_episode=None):
            beats = []
            for c in range(7):
                entry = {"clip": c, "text": f"Clip {c} beat."}
                if c in src_clips:
                    entry["source"] = "alt_low"
                beats.append(entry)
            obj = {
                "id": ep_id,
                "title": f"Episode {ep_id}",
                "opening": opening,
                "overlays": [{"id": "d1", "type": "cross_section", "layout": layout, "start_beat": ov_clip, "end_beat": ov_clip}],
                "beats": beats,
            }
            if prev_episode is not None:
                obj["prev_episode"] = prev_episode
            return obj

        with tempfile.TemporaryDirectory() as td:
            p2 = os.path.join(td, "ep002.json")
            p5 = os.path.join(td, "ep005.json")
            p6 = os.path.join(td, "ep006.json")
            p7 = os.path.join(td, "ep007.json")
            p8 = os.path.join(td, "ep008.json")
            p_missing = os.path.join(td, "ep009.json")

            # ep002: full, clip 3, src (2,4), ground
            with open(p2, "w", encoding="utf-8") as f:
                json.dump(_make_ep("ep002", layout="full", ov_clip=3, src_clips=(2, 4), opening="ground"), f)
            # ep005: ep006과 4개 일치하지만 prev_episode 미지정(파일명 순으로 ep002와 비교)
            with open(p5, "w", encoding="utf-8") as f:
                json.dump(_make_ep("ep005", layout="split", ov_clip=5, src_clips=(1, 5), opening="preview_end"), f)
            # ep006: 공개 순서상 직전 편이 ep008(파일명상 뒤쪽) — ep005와 4개 일치해도 ep008과 비교해 경고 없음
            with open(p6, "w", encoding="utf-8") as f:
                json.dump(_make_ep("ep006", layout="split", ov_clip=5, src_clips=(1, 5), opening="preview_end", prev_episode="ep008.json"), f)
            # ep007: ep008과 0개 일치(파일명상 직전)
            with open(p7, "w", encoding="utf-8") as f:
                json.dump(_make_ep("ep007", layout="inset", ov_clip=1, src_clips=(0, 6), opening="preview_end"), f)
            # ep008: prev_episode="ep002" 지정 -> ep007 대신 ep002와 비교해 3개 일치 VARIETY WARN
            with open(p8, "w", encoding="utf-8") as f:
                json.dump(_make_ep("ep008", layout="full", ov_clip=3, src_clips=(1, 4), opening="ground", prev_episode="ep002"), f)
            # 존재하지 않는 prev_episode 지정 시 파일명 순으로 폴백하지 않고 미점검 반환
            with open(p_missing, "w", encoding="utf-8") as f:
                json.dump(_make_ep("ep009", layout="full", ov_clip=3, src_clips=(1, 4), opening="ground", prev_episode="ep999"), f)

            j5 = make_timelapse.load_job(td, job_path=p5)
            j6 = make_timelapse.load_job(td, job_path=p6)
            j8 = make_timelapse.load_job(td, job_path=p8)
            j9 = make_timelapse.load_job(td, job_path=p_missing)

            self.assertIsNone(j5["prev_episode"])
            self.assertEqual(j6["prev_episode"], "ep008")
            self.assertEqual(j8["prev_episode"], "ep002")

            c8 = make_timelapse.check_episode_variety(j8, job_path=p8)
            self.assertTrue(c8["checked"])
            self.assertEqual(c8["prev_id"], "ep002")
            self.assertEqual(c8["match_count"], 3)
            self.assertTrue(c8["warn"])
            self.assertIn("VARIETY WARN", c8["message"])

            c6 = make_timelapse.check_episode_variety(j6, job_path=p6)
            self.assertTrue(c6["checked"])
            self.assertEqual(c6["prev_id"], "ep008")
            self.assertEqual(c6["match_count"], 0)
            self.assertFalse(c6["warn"])

            # prev_episode 생략 시 기존 파일명 순(ep005 -> ep002) 유지
            c5 = make_timelapse.check_episode_variety(j5, job_path=p5)
            self.assertTrue(c5["checked"])
            self.assertEqual(c5["prev_id"], "ep002")

            # 지정한 prev_episode 파일이 없으면 엉뚱한 파일명 직전 편과 비교하지 않음
            c9 = make_timelapse.check_episode_variety(j9, job_path=p_missing)
            self.assertFalse(c9["checked"])
            self.assertFalse(c9["warn"])

            # 경로 이탈 prev_episode 거부
            bad_prev = os.path.join(td, "bad_prev.json")
            with open(bad_prev, "w", encoding="utf-8") as f:
                json.dump(_make_ep("bad", prev_episode="../ep002"), f)
            with self.assertRaises(ValueError):
                make_timelapse.load_job(td, job_path=bad_prev)

    def test_inset_overlay_positions_safe_zones_and_filter_coords(self):
        # overlays[].position 기본값 top_right, top_left/mid_left 정규화 및 잘못된 값 거부
        norm = make_timelapse.normalize_overlays(
            [
                {"id": "ov_def", "type": "cross_section", "layout": "inset", "start_beat": 1},
                {"id": "ov_tl", "type": "cross_section", "layout": "inset", "position": "top_left", "start_beat": 2},
                {"id": "ov_ml", "type": "cross_section", "layout": "inset", "position": "mid_left", "start_beat": 3},
            ],
            beat_count=6,
        )
        self.assertEqual([o["position"] for o in norm], ["top_right", "top_left", "mid_left"])

        with self.assertRaises(ValueError):
            make_timelapse.normalize_overlays(
                [{"type": "cross_section", "layout": "inset", "position": "bottom_right", "start_beat": 1}],
                beat_count=6,
            )

        w, h = 1080, 1920
        right_limit = math.floor(w * 0.88)
        bottom_limit = math.floor(h * 0.80)
        for sub_ratio in (0.15, 0.18):
            sub_bounds = make_timelapse.compute_subtitle_block_bounds(w, h, subtitle_pos_ratio=sub_ratio, line_count=2)
            geoms = {}
            for pos in ("top_right", "top_left", "mid_left"):
                geom = make_timelapse.compute_overlay_layout_geometry(
                    layout="inset", width=w, height=h, subtitle_pos_ratio=sub_ratio, position=pos
                )
                geoms[pos] = geom
                cx0, cy0, cx1, cy1 = geom["content_box"]
                self.assertEqual(geom["position"], pos)
                self.assertGreaterEqual(cx0, 0)
                self.assertLessEqual(cx1, right_limit)
                self.assertLessEqual(cy1, bottom_limit)
                self.assertGreater(cy0, sub_bounds["bottom_y"] + 15)

            # top_left는 왼쪽 절반(바람탑 중앙-우측 회피), top_right와 같은 상단 y
            self.assertLess(geoms["top_left"]["x"], w * 0.10)
            self.assertLess(geoms["top_left"]["content_box"][2], w * 0.50)
            self.assertEqual(geoms["top_left"]["y"], geoms["top_right"]["y"])
            self.assertGreater(geoms["top_right"]["x"], w * 0.40)
            # mid_left는 왼쪽 정렬 + top_left보다 아래 중앙 안전영역에 위치
            self.assertEqual(geoms["mid_left"]["x"], geoms["top_left"]["x"])
            self.assertGreater(geoms["mid_left"]["y"], geoms["top_left"]["y"] + 200)

        # resolve_overlay_timings 및 build_filter_complex에 position 좌표가 그대로 반영되는지 확인
        tracks = [
            {"beat_index": 0, "clip": 0, "start_sec": 0.1, "end_sec": 2.0, "punch_scale": 1.0, "anchor_y": 0.5, "audio_path": "b0.wav"},
            {"beat_index": 1, "clip": 1, "start_sec": 8.0, "end_sec": 11.0, "punch_scale": 1.18, "anchor_y": 0.5, "audio_path": "b1.wav"},
        ]
        resolved = make_timelapse.resolve_overlay_timings(
            [{"id": "tl1", "type": "cross_section", "layout": "inset", "position": "top_left", "start_beat": 1, "end_beat": 1, "duration_sec": 2.5}],
            tracks,
            expected_dur=54.6,
        )
        self.assertEqual(resolved[0]["position"], "top_left")

        infos = [{"duration": 8.0, "width": 720, "height": 1280, "has_audio": True} for _ in range(7)]
        for pos in ("top_right", "top_left", "mid_left"):
            expected_geom = make_timelapse.compute_overlay_layout_geometry(
                layout="inset", width=w, height=h, subtitle_pos_ratio=0.15, position=pos
            )
            plan = make_timelapse.build_filter_complex(
                infos,
                narration_tracks=tracks,
                overlay_inputs=[
                    {"id": f"in_{pos}", "type": "cross_section", "layout": "inset", "position": pos, "start_sec": 8.0, "end_sec": 10.5}
                ],
                subtitle_pos_ratio=0.15,
            )
            self.assertIn(f"overlay={expected_geom['x']}:{expected_geom['y']}:", plan["filter_complex"])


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

    def test_merge_7_clips_with_beats_punch_callouts_and_overflow_guard(self):
        # 7개 4.0초 더미 클립 + 14비트(클립당 2비트) + callout 2개(label/arrow) + 1.15배 초과 실패 검증
        beats = []
        speech_durs = []
        for c in range(7):
            co = None
            if c == 1:
                co = {"text": "ice pocket", "kind": "label", "x_ratio": 0.44, "y_ratio": 0.28, "target_y_ratio": 0.60, "duration_sec": 1.5}
            elif c == 3:
                co = {"text": "wind →", "kind": "arrow", "x_ratio": 0.36, "y_ratio": 0.28, "target_y_ratio": 0.66, "duration_sec": 1.5, "direction": "right"}
            beats.append({"clip": c, "text": f"Clip {c} beat one.", "callout": co})
            beats.append({"clip": c, "text": f"Clip {c} beat two.", "callout": None})
            # 클립 2는 약간 넘겨 1.0 < speed <= 1.15 가속 검증, 나머지는 1.0배
            if c == 2:
                speech_durs.extend([1.95, 1.95])
            else:
                speech_durs.extend([1.3, 1.3])

        call_idx = {"i": 0}

        def fake_tts(text, out_prefix, voice):
            idx = call_idx["i"]
            call_idx["i"] += 1
            wav_path = f"{out_prefix}.wav"
            _make_dummy_speech_wav(wav_path, duration=speech_durs[idx], freq=500 + (idx % 7) * 40)
            return {"path": wav_path, "engine": "mock-tts", "voice": voice}

        with tempfile.TemporaryDirectory() as td:
            for i in range(7):
                _make_dummy_clip(
                    os.path.join(td, f"clip_{i}.mp4"),
                    duration=4.0,
                    width=720,
                    height=1280,
                    color="0x112233",
                    freq=220,
                )
            with open(os.path.join(td, "job.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "id": "beats_test",
                        "title": "Beats v2 Integration Test",
                        "description": "Beat-level narration, punch-cut, callout test.",
                        "hashtags": ["#timelapse", "#Shorts"],
                        "beats": beats,
                        "subtitle_pos_ratio": 0.18,
                        "punch_scale": 1.12,
                        "beat_gap_max_sec": 0.40,
                        "loop": True,
                        "crossfade_sec": 0.15,
                        "loop_fade_sec": 0.5,
                    },
                    f,
                )

            out_path = os.path.join(td, "out_beats.mp4")
            res = make_timelapse.process_folder(td, output_path=out_path, dry_run=True, tts_fn=fake_tts)
            r = res["render"]
            self.assertTrue(os.path.isfile(out_path))
            self.assertEqual(r["width"], 1080)
            self.assertEqual(r["height"], 1920)
            self.assertEqual(r["narration_mode"], "beats")
            self.assertTrue(r["has_punch_cuts"])
            self.assertEqual(r["callout_count"], 2)
            self.assertEqual(r["subtitle_pos_ratio"], 0.18)
            bm = r["beat_metrics"]
            self.assertEqual(bm["beat_count"], 14)
            self.assertEqual(bm["fit_status"], "pass")
            self.assertLessEqual(bm["max_intra_clip_gap_sec"], 0.40)
            self.assertEqual(bm["intra_gaps_over_0_4s"], 0)
            # 클립 2의 비트들(4, 5)은 1.0 초과 1.15 이하로 가속
            self.assertGreater(r["narration_segments"][4]["speed_factor"], 1.0)
            self.assertLessEqual(r["narration_segments"][4]["speed_factor"], 1.15)
            # 배율 1.0 ↔ 1.12 번갈아 적용 확인
            self.assertEqual(r["narration_segments"][0]["punch_scale"], 1.0)
            self.assertEqual(r["narration_segments"][1]["punch_scale"], 1.12)
            self.assertEqual(r["narration_segments"][2]["punch_scale"], 1.0)

            # 1.15배로도 넘치는 비트 → 자르지 않고 BeatOverflowError 실패
            overflow_idx = {"i": 0}

            def overflow_tts(text, out_prefix, voice):
                overflow_idx["i"] += 1
                wav_path = f"{out_prefix}.wav"
                _make_dummy_speech_wav(wav_path, duration=3.0, freq=600)
                return {"path": wav_path, "engine": "mock-tts", "voice": voice}

            with self.assertRaises(make_timelapse.BeatOverflowError):
                make_timelapse.process_folder(
                    td,
                    output_path=os.path.join(td, "should_fail.mp4"),
                    dry_run=True,
                    tts_fn=overflow_tts,
                )

    def test_merge_7_clips_v2_3tier_motion_diagram_alt_source_and_boundary_tightening(self):
        # 7개 5.0초 더미 클립 + alt_low.mp4 대체 클립 + 3단계 확대 + 사건 비트 움직임 + 단면 도해 + >2s 자막 분할 + 클립 경계 <=0.6s
        beats = []
        speech_durs = []
        scales = [1.0, 1.18, 1.3]
        anchors = [0.5, 0.58, 0.66]
        for c in range(7):
            for j in range(2):
                bi = c * 2 + j
                entry = {
                    "clip": c,
                    "text": (
                        "Wind sweeps snow underneath instead of piling it up."
                        if bi == 6
                        else f"Clip {c} beat {j + 1} short line."
                    ),
                    "scale": scales[bi % 3],
                    "anchor_y": anchors[bi % 3],
                    "callout": None,
                }
                if bi == 0:
                    entry["callout"] = {"text": "ICE CLIFF", "kind": "label", "x_ratio": 0.54, "y_ratio": 0.25, "target_y_ratio": 0.40, "duration_sec": 1.6}
                elif bi == 5:
                    entry["source"] = "alt_low"
                    entry["source_start"] = 0.4
                elif bi == 6:
                    entry["motion"] = {"type": "push_in", "rate_per_sec": 0.06}
                    entry["callout"] = {"text": "GAP", "kind": "label", "x_ratio": 0.44, "y_ratio": 0.25, "target_y_ratio": 0.58, "duration_sec": 1.8}
                elif bi == 13:
                    entry["motion"] = {"type": "pull_out", "rate_per_sec": 0.03}
                beats.append(entry)
                speech_durs.append(2.25 if bi == 6 else 1.45)

        call_idx = {"i": 0}

        def fake_tts(text, out_prefix, voice):
            idx = call_idx["i"]
            call_idx["i"] += 1
            wav_path = f"{out_prefix}.wav"
            _make_dummy_speech_wav(wav_path, duration=speech_durs[idx], freq=520 + (idx % 5) * 35)
            return {"path": wav_path, "engine": "mock-tts", "voice": voice}

        with tempfile.TemporaryDirectory() as td:
            for i in range(7):
                _make_dummy_clip(
                    os.path.join(td, f"clip_{i}.mp4"),
                    duration=5.0,
                    width=720,
                    height=1280,
                    color="0x112233",
                    freq=220,
                )
            _make_dummy_clip(
                os.path.join(td, "alt_low.mp4"),
                duration=4.0,
                width=720,
                height=1280,
                color="0x224466",
                freq=330,
            )
            with open(os.path.join(td, "job.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "id": "v2_full",
                        "title": "V2 Full Features Integration Test",
                        "description": "3-tier zoom, motion, cross-section diagram, alt source, boundary tightening.",
                        "hashtags": ["#timelapse", "#Shorts"],
                        "zoom_tiers": [1.0, 1.18, 1.3],
                        "anchor_y_tiers": [0.5, 0.58, 0.66],
                        "overlays": [
                            {"id": "gap_diag", "type": "cross_section", "start_beat": 6, "end_beat": 7, "duration_sec": 2.8}
                        ],
                        "beats": beats,
                        "subtitle_pos_ratio": 0.15,
                        "subtitle_max_chunk_sec": 2.0,
                        "beat_gap_max_sec": 0.40,
                        "clip_boundary_gap_max_sec": 0.60,
                        "loop": True,
                        "crossfade_sec": 0.15,
                        "loop_fade_sec": 0.5,
                    },
                    f,
                )

            out_path = os.path.join(td, "out_v2_full.mp4")
            res = make_timelapse.process_folder(td, output_path=out_path, dry_run=True, tts_fn=fake_tts)
            r = res["render"]
            self.assertTrue(os.path.isfile(out_path))
            self.assertEqual(r["width"], 1080)
            self.assertEqual(r["height"], 1920)
            self.assertTrue(r["has_alt_sources"])
            self.assertTrue(r["has_punch_cuts"])
            self.assertEqual(r["overlay_count"], 1)
            self.assertEqual(r["callout_count"], 2)
            bm = r["beat_metrics"]
            self.assertEqual(bm["fit_status"], "pass")
            self.assertLessEqual(bm["max_intra_clip_gap_sec"], 0.40)
            # 클립 경계 공백이 완만한 배속 맞춤으로 크게 줄어듦
            self.assertLessEqual(bm["max_boundary_gap_sec"], 0.70)
            self.assertIn("Anchor Y", make_timelapse.format_beat_metrics_markdown(bm))

    def test_merge_7_clips_variety_layouts_pan_hold_and_preview_end(self):
        # 새 연출 옵션(opening=preview_end, layout=inset/split/reveal_end, motion=pan_left/pan_right/hold, VARIETY WARN) FFmpeg 통합 검증
        beats = []
        scales = [1.0, 1.18, 1.3]
        anchors = [0.5, 0.58, 0.62]
        for c in range(7):
            for j in range(2):
                bi = c * 2 + j
                entry = {
                    "clip": c,
                    "text": f"Clip {c} beat {j + 1} line.",
                    "scale": scales[bi % 3],
                    "anchor_y": anchors[bi % 3],
                    "callout": None,
                }
                if bi == 2:
                    entry["motion"] = {"type": "pan_left", "rate_per_sec": 0.05}
                elif bi == 4:
                    entry["motion"] = {"type": "pan_right", "rate_per_sec": 0.05}
                elif bi == 6:
                    entry["motion"] = {"type": "hold"}
                beats.append(entry)

        def fake_tts(text, out_prefix, voice):
            wav_path = f"{out_prefix}.wav"
            _make_dummy_speech_wav(wav_path, duration=1.2, freq=540)
            return {"path": wav_path, "engine": "mock-tts", "voice": voice}

        colors = ["0x102040", "0x203050", "0x304060", "0x405070", "0x506080", "0x607090", "0xcc3322"]
        with tempfile.TemporaryDirectory() as td:
            for i in range(7):
                _make_dummy_clip(
                    os.path.join(td, f"clip_{i}.mp4"),
                    duration=3.5,
                    width=720,
                    height=1280,
                    color=colors[i],
                    freq=220 + i * 30,
                )
            # 직전 편(ep001.json)과 3개 일치시켜 VARIETY WARN 로그 출력(경고만, 렌더 정상 통과) 검증
            job_prev = {
                "id": "ep001",
                "title": "Previous Episode",
                "opening": "preview_end",
                "overlays": [
                    {"id": "ov_in", "type": "cross_section", "layout": "inset", "variant": "desert_windcatcher", "start_beat": 2, "end_beat": 3, "duration_sec": 2.0},
                    {"id": "ov_sp", "type": "cross_section", "layout": "split", "variant": "desert_windcatcher", "start_beat": 6, "end_beat": 7, "duration_sec": 2.0},
                    {"id": "ov_rv", "type": "cross_section", "layout": "reveal_end", "variant": "desert_windcatcher", "duration_sec": 2.0},
                ],
                "beats": beats,
            }
            job_cur = dict(job_prev, id="ep002", title="Current Variety Episode")
            p1 = os.path.join(td, "ep001.json")
            p2 = os.path.join(td, "ep002.json")
            with open(p1, "w", encoding="utf-8") as f:
                json.dump(job_prev, f)
            with open(p2, "w", encoding="utf-8") as f:
                json.dump(job_cur, f)

            out_path = os.path.join(td, "out_variety.mp4")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                res = make_timelapse.process_folder(td, output_path=out_path, job_path=p2, dry_run=True, tts_fn=fake_tts)

            self.assertIn("VARIETY WARN", buf.getvalue())
            self.assertTrue(res["variety_check"]["warn"])
            r = res["render"]
            self.assertTrue(os.path.isfile(out_path))
            self.assertEqual(r["width"], 1080)
            self.assertEqual(r["height"], 1920)
            self.assertEqual(r["opening"], "preview_end")
            self.assertAlmostEqual(r["opening_preview_sec"], 1.0, delta=0.05)
            self.assertEqual(r["overlay_count"], 3)
            self.assertEqual([ov["layout"] for ov in r["overlays"]], ["inset", "split", "reveal_end"])
            self.assertEqual(r["beat_metrics"]["fit_status"], "pass")

            # t=0.25s 첫 화면이 마지막 클립(clip_6, 빨간색 0xcc3322)이고, t=1.35s는 clip_0(파란색 0x102040)인지 픽셀 검증
            ffmpeg = make_timelapse.find_ffmpeg()
            from PIL import Image

            f_open = os.path.join(td, "frame_open.png")
            f_body = os.path.join(td, "frame_body.png")
            for ts, dst in ((0.25, f_open), (1.35, f_body)):
                p = subprocess.run(
                    [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{ts:.2f}", "-i", out_path, "-frames:v", "1", dst],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(p.returncode, 0, p.stderr[-200:])
            with Image.open(f_open) as im_open, Image.open(f_body) as im_body:
                r0, g0, b0 = im_open.convert("RGB").getpixel((540, 1200))
                r1, g1, b1 = im_body.convert("RGB").getpixel((540, 1200))
                # clip_6(붉은색)은 R > B, clip_0(푸른색)은 B > R
                self.assertGreater(r0, b0 + 60, f"expected preview_end red frame at 0.25s, got {(r0, g0, b0)}")
                self.assertGreater(b1, r1 + 15, f"expected clip_0 blue frame at 1.35s, got {(r1, g1, b1)}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
