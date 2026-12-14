"""글로벌 AI 타임랩스 쇼츠 제작기 (8초 9:16 클립 7개 합치기 + 비트/구간 영어 내레이션·자막·펀치컷·화면 라벨 + ShowIt 비공개 업로드).

입력:
  한 폴더에 clip_0.mp4 ~ clip_6.mp4 + job.json(제목, 설명, 해시태그, 루프 여부, beats 또는 narration 배열 등)

동작:
  1) 7개 클립을 1080x1920(9:16) 30fps로 정규화해 순서대로 합침(소리 포함, 이음새 0~0.2초 크로스페이드)
  2) 루프 옵션이 켜져 있으면 마지막 장면에서 첫 장면으로 자연스럽게 이어지게(기본 0.5초 랩어라운드 크로스페이드)
  3) 총 길이가 60초를 넘으면 60초 이하가 되도록 영상·오디오 속도를 함께 맞춤
  4) job JSON에 beats 배열([{clip, text, callout}])이 있으면(v2 모드):
     - 한 클립 안 비트들을 순서대로 이어 읽기(비트 사이 공백 0.4초 이하), 클립 길이 초과 시 최대 1.15배까지만 가속(그래도 넘치면 자르지 않고 실패)
     - 비트 시작마다 가운데 아래쪽 기준 1.0 ↔ punch_scale(기본 1.12) 하드컷 전환(줌 애니메이션·흔들림 없음)
     - callout(label/arrow)이 있으면 해당 비트 동안 1.5~2초, 위쪽 하늘 자리(25~32%, 기본 0.28)에 흰 대문자 + 아래 대상까지 얇은 지시선/화살표(FFmpeg drawtext/drawbox)
     - 비트 단위 ASS 자막을 위쪽 하늘 자리(기본 subtitle_pos_ratio=0.18, 블록 가운데 기준, 위 8%·아래 20%·오른쪽 12% 회피)에 1줄 우선·최대 2줄·32자 균형 줄바꿈으로 합성
  5) beats가 없고 narration 배열(구간별 영어 1줄)이 있으면 기존 7줄 방식(하위 호환)으로 동작
  6) 내레이션 구간 동안 Veo 현장 소리를 -12dB 안팎으로 부드럽게 낮춤(덕킹)
  7) 기존 youtube_upload.py를 재사용해 ShowIt(@ShowIt-p3f) 채널에 비공개(private) + AI 표시(containsSyntheticMedia=true)로 업로드.
     ShowIt 인증 토큰(SHOWIT_YT_REFRESH_TOKEN 등)이 없거나 --dry-run이면 업로드는 건너뛰고 메타데이터만 출력.
"""
import argparse
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))
import youtube_upload  # noqa: E402

CLIP_COUNT = 7
TARGET_WIDTH = 1080
TARGET_HEIGHT = 1920
TARGET_FPS = 30
TARGET_AUDIO_RATE = 48000

DEFAULT_CROSSFADE_SEC = 0.15
MAX_CROSSFADE_SEC = 0.20
DEFAULT_LOOP_FADE_SEC = 0.50
MAX_DURATION_SEC = 60.0
SPEEDUP_SAFETY_MARGIN_SEC = 0.30

DEFAULT_TTS_VOICE = "en-US-AndrewNeural"
MAX_NARRATION_SPEED = 1.15
DEFAULT_DUCK_DB = -12.0
DUCK_RAMP_SEC = 0.20
SEGMENT_PAD_START_SEC = 0.15
SEGMENT_PAD_END_SEC = 0.15

SUBTITLE_MAX_CHARS = 32
SUBTITLE_MAX_LINES = 2
SUBTITLE_FONT_SIZE = 48  # 기존 56px 대비 약 15% 축소
SUBTITLE_LINE_HEIGHT_RATIO = 1.25
TOP_SAFE_RATIO = 0.08     # 위 8% (유튜브 상단 버튼 자리)
BOTTOM_SAFE_RATIO = 0.20  # 아래 20% (제목·설명 자리)
RIGHT_SAFE_RATIO = 0.12   # 오른쪽 12% (좋아요·댓글 버튼 자리)
SUBTITLE_MARGIN_L = 54
SUBTITLE_MARGIN_R = 140   # 1080 * 0.12 = 129.6px 회피
SUBTITLE_MARGIN_V = 280
DEFAULT_SUBTITLE_POS_RATIO = 0.18  # 위쪽 하늘 자리 (자막 블록 가운데 기준, 위 8% 회피)
MIN_SUBTITLE_POS_RATIO = 0.12
MAX_SUBTITLE_POS_RATIO = 0.76
SUBTITLE_OUTLINE = 5
SUBTITLE_SHADOW = 2

DEFAULT_PUNCH_SCALE = 1.12
MIN_PUNCH_SCALE = 1.0
MAX_PUNCH_SCALE = 1.30

MAX_BEAT_GAP_SEC = 0.40
DEFAULT_BEAT_GAP_MAX_SEC = 0.40
MIN_BEAT_GAP_SEC = 0.08
BEAT_EDGE_PAD_SEC = 0.05

DEFAULT_CALLOUT_X_RATIO = 0.44
DEFAULT_CALLOUT_Y_RATIO = 0.28  # 위쪽 하늘 자리(자막 0.18과 겹치지 않는 25~32% 구간)
DEFAULT_CALLOUT_TARGET_Y_RATIO = 0.56  # 가리키는 대상까지 내려가는 얇은 지시선 끝 높이
DEFAULT_CALLOUT_DURATION_SEC = 1.80
MIN_CALLOUT_DURATION_SEC = 0.50
MAX_CALLOUT_DURATION_SEC = 4.00
CALLOUT_FONT_SIZE = 34


class BeatOverflowError(RuntimeError):
    """비트 내레이션이 최대 배속(1.15배)으로도 클립 길이를 넘길 때 발생(음성 자르지 않음)."""

    def __init__(self, message, overflow_beats=None, tracks=None, metrics=None):
        super().__init__(message)
        self.overflow_beats = overflow_beats or []
        self.tracks = tracks or []
        self.metrics = metrics or {}

SHOWIT_CHANNEL_HANDLE = "@ShowIt-p3f"
SHOWIT_CHANNEL_ID = "UC5YJI9-LqtowXULE0_wclvg"
SHOWIT_ENV_PREFIX = "SHOWIT_YT_"
DEFAULT_CATEGORY_ID = "28"  # Science & Technology
AI_DISCLAIMER_LINE = "AI-generated concept timelapse. Not a real construction project."

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO_RES_RE = re.compile(r"Stream\s+#\d+:\d+.*Video:.*?,\s*(\d{2,5})x(\d{2,5})(?:\s|\[|,|$)")
_AUDIO_STREAM_RE = re.compile(r"Stream\s+#\d+:\d+.*Audio:")


def find_ffmpeg():
    """ffmpeg 실행 파일 경로 반환 (FFMPEG_BIN 환경변수 우선)."""
    env_bin = os.environ.get("FFMPEG_BIN", "").strip()
    if env_bin:
        return env_bin
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise FileNotFoundError("ffmpeg를 찾지 못했습니다. PATH에 추가하거나 FFMPEG_BIN 환경변수를 지정하세요.")


def find_ffprobe():
    """ffprobe 실행 파일 경로 반환 (없으면 None → ffmpeg -i 파싱으로 폴백)."""
    env_bin = os.environ.get("FFPROBE_BIN", "").strip()
    if env_bin:
        return env_bin
    found = shutil.which("ffprobe")
    if found:
        return found
    env_ffmpeg = os.environ.get("FFMPEG_BIN", "").strip()
    if env_ffmpeg:
        sibling = os.path.join(
            os.path.dirname(env_ffmpeg),
            "ffprobe.exe" if env_ffmpeg.lower().endswith(".exe") else "ffprobe",
        )
        if os.path.exists(sibling):
            return sibling
    return None


def parse_ffmpeg_probe_output(stderr_text):
    """ffprobe가 없을 때 `ffmpeg -hide_banner -i <file>` stderr에서 길이·해상도·오디오 유무 추출."""
    dm = _DURATION_RE.search(stderr_text)
    if not dm:
        raise RuntimeError(f"영상 길이를 읽지 못했습니다: {stderr_text[-300:]}")
    dur = int(dm.group(1)) * 3600 + int(dm.group(2)) * 60 + float(dm.group(3))
    vm = _VIDEO_RES_RE.search(stderr_text)
    if not vm:
        raise RuntimeError(f"영상 해상도를 읽지 못했습니다: {stderr_text[-300:]}")
    width, height = int(vm.group(1)), int(vm.group(2))
    has_audio = bool(_AUDIO_STREAM_RE.search(stderr_text))
    return {"duration": dur, "width": width, "height": height, "has_audio": has_audio}


def probe_media(path):
    """영상 파일의 길이(초), 가로/세로 해상도, 오디오 스트림 유무를 반환."""
    ffprobe_bin = find_ffprobe()
    if ffprobe_bin:
        p = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                path,
            ],
            capture_output=True,
            text=True,
        )
        if p.returncode != 0:
            raise RuntimeError(f"ffprobe 실패({path}): {p.stderr[-300:]}")
        data = json.loads(p.stdout)
        streams = data.get("streams", [])
        vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
        if not vstream:
            raise RuntimeError(f"비디오 스트림이 없습니다: {path}")
        has_audio = any(s.get("codec_type") == "audio" for s in streams)
        dur_raw = vstream.get("duration") or data.get("format", {}).get("duration")
        if dur_raw is None:
            raise RuntimeError(f"영상 길이를 읽지 못했습니다: {path}")
        return {
            "duration": float(dur_raw),
            "width": int(vstream["width"]),
            "height": int(vstream["height"]),
            "has_audio": has_audio,
        }
    ffmpeg_bin = find_ffmpeg()
    p = subprocess.run([ffmpeg_bin, "-hide_banner", "-i", path], capture_output=True, text=True)
    return parse_ffmpeg_probe_output(p.stderr)


def probe_audio_duration(path):
    """오디오 파일의 길이(초)를 반환 (ffprobe 우선, 없으면 ffmpeg -i stderr 파싱)."""
    ffprobe_bin = find_ffprobe()
    if ffprobe_bin:
        p = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                path,
            ],
            capture_output=True,
            text=True,
        )
        if p.returncode == 0 and p.stdout.strip():
            return float(p.stdout.strip())
    ffmpeg_bin = find_ffmpeg()
    p = subprocess.run([ffmpeg_bin, "-hide_banner", "-i", path], capture_output=True, text=True)
    dm = _DURATION_RE.search(p.stderr)
    if not dm:
        raise RuntimeError(f"오디오 길이를 읽지 못했습니다({path}): {p.stderr[-300:]}")
    return int(dm.group(1)) * 3600 + int(dm.group(2)) * 60 + float(dm.group(3))


def normalize_hashtags(raw):
    """해시태그 목록을 '#tag' 형태로 정리(중복 제거, 순서 유지)."""
    if not raw:
        return []
    if isinstance(raw, str):
        items = re.split(r"[\s,]+", raw.strip())
    elif isinstance(raw, list):
        items = [str(x).strip() for x in raw]
    else:
        raise ValueError("hashtags는 문자열 또는 문자열 리스트여야 합니다.")
    out, seen = [], set()
    for item in items:
        if not item:
            continue
        tag = item if item.startswith("#") else f"#{item}"
        key = tag.lower()
        if key not in seen:
            seen.add(key)
            out.append(tag)
    return out


def normalize_narration(raw):
    """편 정보 JSON의 narration 배열(8초 구간별 영어 1줄) 검증 및 정규화."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("narration은 구간별 영어 문장 문자열 리스트(배열)여야 합니다.")
    lines = []
    for idx, item in enumerate(raw):
        if item is None:
            lines.append("")
            continue
        if not isinstance(item, str):
            raise ValueError(f"narration[{idx}]는 문자열이어야 합니다: {type(item).__name__}")
        lines.append(" ".join(item.split()))
    return lines


def normalize_callout(raw, beat_idx=0):
    """비트의 화면 라벨/화살표(callout) 설정 검증 및 정규화."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"beats[{beat_idx}].callout은 null 또는 객체(dict)여야 합니다.")
    text = " ".join(str(raw.get("text") or "").split())
    if not text:
        raise ValueError(f"beats[{beat_idx}].callout.text가 비어 있습니다.")

    kind = str(raw.get("kind") or "label").strip().lower()
    if kind not in ("label", "arrow"):
        raise ValueError(f"beats[{beat_idx}].callout.kind는 'label' 또는 'arrow'여야 합니다: {kind!r}")

    if raw.get("x_ratio") is not None:
        x_ratio = float(raw["x_ratio"])
    elif raw.get("x") is not None:
        x_ratio = float(raw["x"]) / float(TARGET_WIDTH)
    else:
        x_ratio = DEFAULT_CALLOUT_X_RATIO
    if x_ratio < 0.05 or x_ratio > 0.95:
        raise ValueError(f"beats[{beat_idx}].callout.x_ratio는 0.05~0.95 범위여야 합니다: {x_ratio}")

    if raw.get("y_ratio") is not None:
        y_ratio = float(raw["y_ratio"])
    elif raw.get("y") is not None:
        y_ratio = float(raw["y"]) / float(TARGET_HEIGHT)
    else:
        y_ratio = DEFAULT_CALLOUT_Y_RATIO
    if y_ratio < 0.05 or y_ratio > 0.85:
        raise ValueError(f"beats[{beat_idx}].callout.y_ratio는 0.05~0.85 범위여야 합니다: {y_ratio}")

    duration_sec = float(raw.get("duration_sec", DEFAULT_CALLOUT_DURATION_SEC))
    if duration_sec < MIN_CALLOUT_DURATION_SEC or duration_sec > MAX_CALLOUT_DURATION_SEC:
        raise ValueError(
            f"beats[{beat_idx}].callout.duration_sec는 {MIN_CALLOUT_DURATION_SEC}~{MAX_CALLOUT_DURATION_SEC}초 "
            f"범위여야 합니다: {duration_sec}"
        )

    direction = str(raw.get("direction") or "down").strip().lower()
    if direction not in ("down", "up", "left", "right"):
        raise ValueError(
            f"beats[{beat_idx}].callout.direction은 down/up/left/right 중 하나여야 합니다: {direction!r}"
        )

    target_y_ratio = None
    if raw.get("target_y_ratio") is not None:
        target_y_ratio = float(raw["target_y_ratio"])
        if target_y_ratio < 0.15 or target_y_ratio > 0.78:
            raise ValueError(
                f"beats[{beat_idx}].callout.target_y_ratio는 0.15~0.78 범위여야 합니다: {target_y_ratio}"
            )

    return {
        "text": text,
        "display_text": text.upper(),
        "kind": kind,
        "x_ratio": round(x_ratio, 4),
        "y_ratio": round(y_ratio, 4),
        "target_y_ratio": round(target_y_ratio, 4) if target_y_ratio is not None else None,
        "duration_sec": round(duration_sec, 3),
        "direction": direction,
    }


def normalize_beats(raw, clip_count=CLIP_COUNT):
    """편 정보 JSON의 beats 배열([{clip, text, callout}]) 검증 및 정규화."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("beats는 비트 객체 리스트(배열)여야 합니다.")
    beats = []
    prev_clip = -1
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"beats[{idx}]는 객체(dict)여야 합니다: {type(item).__name__}")
        clip_raw = item.get("clip")
        if isinstance(clip_raw, bool) or not isinstance(clip_raw, int):
            raise ValueError(f"beats[{idx}].clip은 0~{clip_count - 1} 정수여야 합니다: {clip_raw!r}")
        if clip_raw < 0 or clip_raw >= clip_count:
            raise ValueError(f"beats[{idx}].clip이 범위(0~{clip_count - 1})를 벗어났습니다: {clip_raw}")
        if clip_raw < prev_clip:
            raise ValueError(
                f"beats[{idx}].clip({clip_raw})이 이전 비트의 clip({prev_clip})보다 작습니다. 클립 순서대로 배치하세요."
            )
        prev_clip = clip_raw

        text_raw = item.get("text")
        if not isinstance(text_raw, str):
            raise ValueError(f"beats[{idx}].text는 문자열이어야 합니다: {type(text_raw).__name__}")
        text = " ".join(text_raw.split())
        if not text:
            raise ValueError(f"beats[{idx}].text가 비어 있습니다.")

        callout = normalize_callout(item.get("callout"), beat_idx=idx)
        entry = {
            "beat_index": idx,
            "clip": clip_raw,
            "text": text,
            "callout": callout,
        }
        if item.get("role") is not None:
            entry["role"] = str(item["role"]).strip()
        beats.append(entry)
    return beats


def load_job(input_dir, job_path=None):
    """입력 폴더에서 job JSON 파일을 찾아 읽고 필수/기본 필드를 검증."""
    if job_path:
        path = job_path
    else:
        default_job = os.path.join(input_dir, "job.json")
        if os.path.isfile(default_job):
            path = default_job
        else:
            candidates = sorted(
                os.path.join(input_dir, f)
                for f in os.listdir(input_dir)
                if f.lower().endswith(".json") and os.path.isfile(os.path.join(input_dir, f))
            )
            if len(candidates) == 1:
                path = candidates[0]
            elif not candidates:
                raise FileNotFoundError(f"입력 폴더에 job JSON 파일이 없습니다: {input_dir}")
            else:
                raise ValueError(
                    f"입력 폴더에 JSON 파일이 여러 개입니다({[os.path.basename(c) for c in candidates]}). "
                    "job.json으로 이름을 맞추거나 --job 인자로 지정하세요."
                )
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, dict):
        raise ValueError("job JSON 최상위는 객체(dict)여야 합니다.")
    title = str(raw.get("title") or "").strip()
    if not title:
        raise ValueError("job JSON에 title(제목)이 비어 있습니다.")

    crossfade = float(raw.get("crossfade_sec", DEFAULT_CROSSFADE_SEC))
    if crossfade < 0.0 or crossfade > MAX_CROSSFADE_SEC:
        raise ValueError(f"crossfade_sec는 0.0~{MAX_CROSSFADE_SEC}초 범위여야 합니다: {crossfade}")

    loop_fade = float(raw.get("loop_fade_sec", DEFAULT_LOOP_FADE_SEC))
    if loop_fade < 0.0 or loop_fade > 2.0:
        raise ValueError(f"loop_fade_sec는 0.0~2.0초 범위여야 합니다: {loop_fade}")

    max_dur = float(raw.get("max_duration_sec", MAX_DURATION_SEC))
    if max_dur <= 0.0 or max_dur > MAX_DURATION_SEC:
        raise ValueError(f"max_duration_sec는 0초 초과 {MAX_DURATION_SEC}초 이하여야 합니다: {max_dur}")

    loop_mode = str(raw.get("loop_mode", "crossfade")).strip().lower()
    if loop_mode not in ("crossfade", "fade"):
        raise ValueError("loop_mode는 'crossfade' 또는 'fade'여야 합니다.")

    narration = normalize_narration(raw.get("narration"))
    beats = normalize_beats(raw.get("beats"))
    voice = str(raw.get("voice") or os.environ.get("TIMELAPSE_TTS_VOICE") or DEFAULT_TTS_VOICE).strip()
    duck_db = float(raw.get("duck_db", DEFAULT_DUCK_DB))
    if duck_db < -30.0 or duck_db > 0.0:
        raise ValueError(f"duck_db는 -30.0~0.0 dB 범위여야 합니다: {duck_db}")

    max_narration_speed = float(raw.get("max_narration_speed", MAX_NARRATION_SPEED))
    if max_narration_speed < 1.0 or max_narration_speed > MAX_NARRATION_SPEED:
        raise ValueError(f"max_narration_speed는 1.0~{MAX_NARRATION_SPEED} 범위여야 합니다: {max_narration_speed}")

    subtitle_max_chars = int(raw.get("subtitle_max_chars", SUBTITLE_MAX_CHARS))
    if subtitle_max_chars < 16 or subtitle_max_chars > 48:
        raise ValueError(f"subtitle_max_chars는 16~48 범위여야 합니다: {subtitle_max_chars}")

    subtitle_pos_ratio = float(raw.get("subtitle_pos_ratio", DEFAULT_SUBTITLE_POS_RATIO))
    if subtitle_pos_ratio < MIN_SUBTITLE_POS_RATIO or subtitle_pos_ratio > MAX_SUBTITLE_POS_RATIO:
        raise ValueError(
            f"subtitle_pos_ratio는 {MIN_SUBTITLE_POS_RATIO:.2f}~{MAX_SUBTITLE_POS_RATIO:.2f} 범위여야 합니다: "
            f"{subtitle_pos_ratio}"
        )

    punch_scale = float(raw.get("punch_scale", DEFAULT_PUNCH_SCALE))
    if punch_scale < MIN_PUNCH_SCALE or punch_scale > MAX_PUNCH_SCALE:
        raise ValueError(
            f"punch_scale은 {MIN_PUNCH_SCALE}~{MAX_PUNCH_SCALE} 범위여야 합니다: {punch_scale}"
        )

    raw_gap_max = raw.get("beat_gap_max_sec", raw.get("gap_max_sec", DEFAULT_BEAT_GAP_MAX_SEC))
    beat_gap_max_sec = float(raw_gap_max)
    if beat_gap_max_sec < 0.0 or beat_gap_max_sec > MAX_BEAT_GAP_SEC:
        raise ValueError(f"beat_gap_max_sec는 0.0~{MAX_BEAT_GAP_SEC}초 범위여야 합니다: {beat_gap_max_sec}")

    return {
        "id": str(raw.get("id") or os.path.splitext(os.path.basename(path))[0]).strip(),
        "title": title,
        "description": str(raw.get("description") or "").strip(),
        "hashtags": normalize_hashtags(raw.get("hashtags")),
        "narration": narration,
        "beats": beats,
        "voice": voice,
        "duck_db": duck_db,
        "max_narration_speed": max_narration_speed,
        "subtitle_max_chars": subtitle_max_chars,
        "subtitle_pos_ratio": subtitle_pos_ratio,
        "punch_scale": punch_scale,
        "beat_gap_max_sec": beat_gap_max_sec,
        "loop": bool(raw.get("loop", True)),
        "crossfade_sec": crossfade,
        "loop_fade_sec": loop_fade,
        "loop_mode": loop_mode,
        "max_duration_sec": max_dur,
        "category_id": str(raw.get("category_id") or DEFAULT_CATEGORY_ID).strip(),
        "_job_path": path,
    }


def parse_clip_overrides(raw, count=CLIP_COUNT):
    """'clip_4=clip_4_v2.mp4,clip_2=clip_2_alt.mp4' 형식의 슬롯 덮어쓰기 문자열을 파싱."""
    text = str(raw or "").strip()
    if not text:
        return {}
    overrides = {}
    for token in re.split(r"[,;\r\n]+", text):
        entry = token.strip()
        if not entry:
            continue
        if "=" not in entry:
            raise ValueError(f"clip_overrides 형식이 잘못되었습니다(예: clip_4=clip_4_v2.mp4): {entry!r}")
        slot_raw, src_raw = [x.strip() for x in entry.split("=", 1)]
        m = re.fullmatch(r"clip_(\d+)(?:\.mp4)?", slot_raw, flags=re.IGNORECASE)
        if not m:
            raise ValueError(f"clip_overrides 슬롯 이름이 잘못되었습니다: {slot_raw!r}")
        idx = int(m.group(1))
        if idx < 0 or idx >= count:
            raise ValueError(f"clip_overrides 슬롯 번호가 범위(0~{count - 1})를 벗어났습니다: {slot_raw!r}")
        if not src_raw or "/" in src_raw or "\\" in src_raw or ".." in src_raw:
            raise ValueError(f"clip_overrides 원본 파일 이름이 잘못되었습니다: {src_raw!r}")
        src_name = src_raw if src_raw.lower().endswith(".mp4") else f"{src_raw}.mp4"
        overrides[f"clip_{idx}.mp4"] = src_name
    return overrides


def discover_clips(input_dir, count=CLIP_COUNT):
    """입력 폴더에서 clip_0.mp4 ~ clip_{count-1}.mp4 경로 목록을 순서대로 검증·반환."""
    clips = [os.path.join(input_dir, f"clip_{i}.mp4") for i in range(count)]
    missing = [os.path.basename(p) for p in clips if not os.path.isfile(p)]
    if missing:
        raise FileNotFoundError(f"필수 클립 파일이 없습니다({input_dir}): {', '.join(missing)}")
    return clips


def build_description(job):
    """설명 첫 줄에 AI 타임랩스 고지 문구를 고정하고 본문·해시태그를 이어 붙임."""
    body = str(job.get("description") or "").strip()
    if body.startswith(AI_DISCLAIMER_LINE):
        body = body[len(AI_DISCLAIMER_LINE):].lstrip("\r\n ")
    tags_line = " ".join(normalize_hashtags(job.get("hashtags")))
    parts = [AI_DISCLAIMER_LINE]
    if body:
        parts.append(body)
    if tags_line:
        parts.append(tags_line)
    return "\n\n".join(parts)


def extract_tags(job):
    """YouTube snippet.tags용 문자열 배열(선행 # 제거, 최대 15개)."""
    return [h.lstrip("#") for h in normalize_hashtags(job.get("hashtags")) if h.lstrip("#")][:15]


def atempo_chain(speed):
    """FFmpeg atempo 필터(0.5~2.0 범위 제한) 체인 생성."""
    if abs(speed - 1.0) < 1e-4:
        return ""
    filters = []
    rem = float(speed)
    while rem > 2.0:
        filters.append("atempo=2.0")
        rem /= 2.0
    while rem < 0.5:
        filters.append("atempo=0.5")
        rem /= 0.5
    filters.append(f"atempo={rem:.6f}")
    return ",".join(filters)


def default_subtitle_font():
    """OS별 기본 영어 산세리프 굵은 자막 폰트 반환 (TIMELAPSE_FONT 환경변수 우선)."""
    env_font = os.environ.get("TIMELAPSE_FONT", "").strip()
    if env_font:
        return env_font
    return "Arial" if os.name == "nt" else "DejaVu Sans"


def escape_ffmpeg_filter_path(path):
    """FFmpeg subtitles/drawtext fontfile 필터용 경로 이스케이프 (Windows 드라이브 콜론 및 역슬래시 대응)."""
    norm = os.path.abspath(path).replace("\\", "/")
    return norm.replace(":", "\\:").replace("'", "\\'")


def escape_ffmpeg_drawtext(text):
    """FFmpeg drawtext text 값 특수문자 이스케이프."""
    s = str(text)
    s = s.replace("\\", "\\\\")
    s = s.replace(":", "\\:")
    s = s.replace("'", "\\'")
    s = s.replace("%", "\\%")
    return s


def find_callout_fontfile():
    """화면 라벨(drawtext)용 굵은 산세리프 폰트 파일 경로를 찾고 없으면 None 반환."""
    env_font = os.environ.get("TIMELAPSE_CALLOUT_FONT", "").strip()
    if env_font and os.path.isfile(env_font):
        return env_font
    candidates = (
        [
            "C:/Windows/Fonts/arialbd.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf",
        ]
        if os.name == "nt"
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]
    )
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def ass_time(sec):
    """초 단위를 ASS 자막 타임스탬프(H:MM:SS.cc)로 변환."""
    sec = max(0.0, float(sec))
    total_cs = int(round(sec * 100))
    cs = total_cs % 100
    total_s = total_cs // 100
    h, rem = divmod(total_s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def ass_escape(text):
    """ASS 이벤트 문자열 특수문자 이스케이프."""
    return str(text).replace("\\", "").replace("{", "(").replace("}", ")")


def wrap_subtitle_lines(text, max_chars=SUBTITLE_MAX_CHARS):
    """영어 자막 문장을 한 줄 최대 max_chars(기본 32자) 안팎으로 균형 있게 줄바꿈."""
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    # 단어가 max_chars를 초과하면 단어 단위 분할
    tokens = []
    for word in cleaned.split(" "):
        while len(word) > max_chars:
            tokens.append(word[:max_chars])
            word = word[max_chars:]
        if word:
            tokens.append(word)

    # 동적 계획법으로 최소 줄 수 + 줄 길이 편차 최소(균형 줄바꿈) 계산
    n = len(tokens)
    # dp[i] = (line_count, sum_of_squared_slack, next_index)
    dp = [None] * (n + 1)
    dp[n] = (0, 0, n)
    for i in range(n - 1, -1, -1):
        line_len = 0
        best = None
        for j in range(i, n):
            w_len = len(tokens[j])
            line_len = w_len if j == i else line_len + 1 + w_len
            if line_len > max_chars:
                break
            nxt_lines, nxt_cost, _ = dp[j + 1]
            slack = max_chars - line_len
            cand = (nxt_lines + 1, nxt_cost + slack * slack, j + 1)
            if best is None or cand[:2] < best[:2]:
                best = cand
        dp[i] = best

    lines = []
    idx = 0
    while idx < n:
        nxt = dp[idx][2]
        lines.append(" ".join(tokens[idx:nxt]))
        idx = nxt
    return lines


def compute_subtitle_block_bounds(
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
    subtitle_pos_ratio=DEFAULT_SUBTITLE_POS_RATIO,
    line_count=SUBTITLE_MAX_LINES,
    font_size=SUBTITLE_FONT_SIZE,
    outline=SUBTITLE_OUTLINE,
):
    """자막 블록의 중심·여백·외곽 경계(px) 계산 (위 8%·아래 20%·오른쪽 12% 안전영역 보장)."""
    w = int(width)
    h = int(height)
    ratio = float(DEFAULT_SUBTITLE_POS_RATIO if subtitle_pos_ratio is None else subtitle_pos_ratio)
    if ratio < MIN_SUBTITLE_POS_RATIO or ratio > MAX_SUBTITLE_POS_RATIO:
        raise ValueError(
            f"subtitle_pos_ratio는 {MIN_SUBTITLE_POS_RATIO:.2f}~{MAX_SUBTITLE_POS_RATIO:.2f} 범위여야 합니다: {ratio}"
        )

    lines = max(1, min(SUBTITLE_MAX_LINES, int(line_count)))
    top_safe_px = int(math.ceil(h * TOP_SAFE_RATIO))
    bottom_safe_px = int(math.floor(h * (1.0 - BOTTOM_SAFE_RATIO)))
    right_safe_px = int(math.floor(w * (1.0 - RIGHT_SAFE_RATIO)))

    margin_r = max(SUBTITLE_MARGIN_R if w == TARGET_WIDTH else 0, w - right_safe_px + 10)
    margin_l = max(40, min(SUBTITLE_MARGIN_L, int(round(w * 0.05))))
    avail_w = max(120, w - margin_l - margin_r)
    center_x = margin_l + avail_w // 2

    block_h = int(round(lines * float(font_size) * SUBTITLE_LINE_HEIGHT_RATIO + 2.0 * float(outline)))
    half_h = (block_h + 1) // 2
    center_y = int(round(h * ratio))
    center_y = max(top_safe_px + half_h + 4, min(bottom_safe_px - half_h - 4, center_y))

    return {
        "center_x": center_x,
        "center_y": center_y,
        "margin_l": margin_l,
        "margin_r": margin_r,
        "top_y": center_y - half_h,
        "bottom_y": center_y + half_h,
        "left_x": margin_l,
        "right_x": w - margin_r,
        "block_height": block_h,
        "avail_width": avail_w,
        "top_safe_px": top_safe_px,
        "bottom_safe_px": bottom_safe_px,
        "right_safe_px": right_safe_px,
    }


def write_timelapse_ass(
    ass_path,
    narration_tracks,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
    max_chars=SUBTITLE_MAX_CHARS,
    font_name=None,
    subtitle_pos_ratio=None,
):
    """위쪽 하늘 자리(기본 subtitle_pos_ratio=0.18, 블록 가운데 기준), 1줄 우선·최대 2줄, 굵은 흰 글씨 + 검은 테두리(배경 상자 없음) ASS 자막 생성."""
    font = font_name or default_subtitle_font()
    ratio = DEFAULT_SUBTITLE_POS_RATIO if subtitle_pos_ratio is None else float(subtitle_pos_ratio)
    style_bounds = compute_subtitle_block_bounds(
        width=width,
        height=height,
        subtitle_pos_ratio=ratio,
        line_count=SUBTITLE_MAX_LINES,
        font_size=SUBTITLE_FONT_SIZE,
        outline=SUBTITLE_OUTLINE,
    )
    newline = "\\N"
    events = []
    for t_idx, tr in enumerate(narration_tracks):
        text = str(tr.get("text") or "").strip()
        if not text:
            continue
        lines = wrap_subtitle_lines(text, max_chars=max_chars)
        if not lines:
            continue
        # 한 줄 우선, 한 화면 최대 2줄까지만 표시(3줄 이상은 2줄씩 분할)
        chunks = [lines[i:i + SUBTITLE_MAX_LINES] for i in range(0, len(lines), SUBTITLE_MAX_LINES)]
        start = float(tr["start_sec"])
        win_end = float(tr["window_end_sec"])
        has_next = t_idx + 1 < len(narration_tracks)
        next_start = float(narration_tracks[t_idx + 1]["start_sec"]) if has_next else win_end
        is_beat = "beat_index" in tr
        if is_beat and has_next and (next_start - float(tr["end_sec"])) <= MAX_BEAT_GAP_SEC + 1e-3:
            # 비트 단위 컷 전환 시 자막 깜빡임 없이 다음 비트 시작에 맞춰 깔끔하게 교체
            end = max(start + 0.05, next_start)
        else:
            cap = min(win_end, next_start) if has_next else win_end
            end = min(cap, float(tr["end_sec"]) + 0.12)
        if end <= start + 0.05:
            end = start + 0.05
        dur = end - start
        total_chars = sum(len("".join(c)) for c in chunks) or 1
        cur_t = start
        for idx, chunk in enumerate(chunks):
            c_dur = dur * (len("".join(chunk)) / total_chars)
            next_t = end if idx == len(chunks) - 1 else min(end, cur_t + c_dur)
            chunk_bounds = compute_subtitle_block_bounds(
                width=width,
                height=height,
                subtitle_pos_ratio=ratio,
                line_count=len(chunk),
                font_size=SUBTITLE_FONT_SIZE,
                outline=SUBTITLE_OUTLINE,
            )
            pos_tag = f"{{\\an5\\pos({chunk_bounds['center_x']},{chunk_bounds['center_y']})}}"
            body = newline.join(ass_escape(line) for line in chunk)
            events.append(
                f"Dialogue: 0,{ass_time(cur_t)},{ass_time(next_t)},Sub,,0,0,0,,{pos_tag}{body}"
            )
            cur_t = next_t

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {int(width)}
PlayResY: {int(height)}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,{font},{SUBTITLE_FONT_SIZE},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,{SUBTITLE_OUTLINE},{SUBTITLE_SHADOW},5,{style_bounds['margin_l']},{style_bounds['margin_r']},{style_bounds['top_y']},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    os.makedirs(os.path.dirname(os.path.abspath(ass_path)), exist_ok=True)
    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(header + "\n".join(events) + ("\n" if events else ""))
    return ass_path


def _synthesize_edge_tts(text, out_mp3, voice):
    """저장소 기본 무료 음성(edge-tts)으로 영어 MP3 생성."""
    edge_bin = shutil.which("edge-tts")
    if edge_bin:
        cmd = [edge_bin, "--voice", voice, "--text", text, "--write-media", out_mp3]
    elif importlib.util.find_spec("edge_tts") is not None:
        cmd = [sys.executable, "-m", "edge_tts", "--voice", voice, "--text", text, "--write-media", out_mp3]
    else:
        raise FileNotFoundError("edge-tts가 설치되어 있지 않습니다.")
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if p.returncode != 0 or not os.path.isfile(out_mp3) or os.path.getsize(out_mp3) < 500:
        raise RuntimeError(f"edge-tts 실패: {(p.stderr or p.stdout)[-240:]}")
    return {"path": out_mp3, "engine": "edge-tts", "voice": voice}


def _synthesize_gtts(text, out_mp3):
    """무료·키 없는 대체 음성(gTTS 영어)으로 MP3 생성."""
    from gtts import gTTS  # noqa: PLC0415

    gTTS(text=text, lang="en").save(out_mp3)
    if not os.path.isfile(out_mp3) or os.path.getsize(out_mp3) < 500:
        raise RuntimeError("gTTS 출력 파일이 비어 있습니다.")
    return {"path": out_mp3, "engine": "gtts", "voice": "gTTS (en)"}


def _synthesize_windows_sapi(text, out_wav):
    """Windows 기본 내장 오프라인 영어 음성(System.Speech SAPI) 폴백."""
    if os.name != "nt":
        raise RuntimeError("Windows SAPI는 Windows 환경에서만 사용할 수 있습니다.")
    ps_script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$v = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'en-*' } | Select-Object -First 1; "
        "if ($v) { $s.SelectVoice($v.VoiceInfo.Name); $name = $v.VoiceInfo.Name } else { $name = $s.Voice.Name }; "
        "$s.SetOutputToWaveFile($env:TIMELAPSE_TTS_OUT); "
        "$s.Speak($env:TIMELAPSE_TTS_TEXT); "
        "$s.Dispose(); "
        "Write-Output $name"
    )
    env = dict(os.environ)
    env["TIMELAPSE_TTS_TEXT"] = text
    env["TIMELAPSE_TTS_OUT"] = os.path.abspath(out_wav)
    p = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_script],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    if p.returncode != 0 or not os.path.isfile(out_wav) or os.path.getsize(out_wav) < 500:
        raise RuntimeError(f"Windows SAPI 실패: {(p.stderr or p.stdout)[-240:]}")
    voice_name = (p.stdout or "").strip().splitlines()[-1].strip() if (p.stdout or "").strip() else "Windows SAPI (en-US)"
    return {"path": out_wav, "engine": "windows-sapi", "voice": voice_name}


def _synthesize_espeak(text, out_wav):
    """Linux 오프라인 무료 영어 음성(espeak-ng / espeak) 폴백."""
    espeak_bin = shutil.which("espeak-ng") or shutil.which("espeak")
    if not espeak_bin:
        raise FileNotFoundError("espeak-ng / espeak가 설치되어 있지 않습니다.")
    p = subprocess.run([espeak_bin, "-v", "en-us", "-w", out_wav, text], capture_output=True, text=True, timeout=60)
    if p.returncode != 0 or not os.path.isfile(out_wav) or os.path.getsize(out_wav) < 500:
        raise RuntimeError(f"espeak 실패: {(p.stderr or p.stdout)[-240:]}")
    eng = os.path.basename(espeak_bin)
    return {"path": out_wav, "engine": eng, "voice": f"{eng} (en-us)"}


def synthesize_narration_line(text, out_prefix, voice=DEFAULT_TTS_VOICE):
    """무료·키 없는 영어 음성 합성 (edge-tts → gTTS → Windows SAPI → espeak-ng 순)."""
    errors = []
    mp3_path = f"{out_prefix}.mp3"
    wav_path = f"{out_prefix}.wav"

    try:
        return _synthesize_edge_tts(text, mp3_path, voice)
    except Exception as e:  # noqa: BLE001
        errors.append(f"edge-tts: {e}")

    try:
        return _synthesize_gtts(text, mp3_path)
    except Exception as e:  # noqa: BLE001
        errors.append(f"gtts: {e}")

    if os.name == "nt":
        try:
            return _synthesize_windows_sapi(text, wav_path)
        except Exception as e:  # noqa: BLE001
            errors.append(f"windows-sapi: {e}")
    else:
        try:
            return _synthesize_espeak(text, wav_path)
        except Exception as e:  # noqa: BLE001
            errors.append(f"espeak: {e}")

    raise RuntimeError(
        "무료 영어 TTS 합성에 모두 실패했습니다 (pip install edge-tts gTTS 권장): "
        + " | ".join(errors)
    )


def normalize_and_trim_speech(src_path, dst_wav):
    """TTS 앞뒤 무음(-45dB)을 잘라내고 48kHz 스테레오 WAV로 정규화."""
    ffmpeg_bin = find_ffmpeg()
    af_trim = (
        "silenceremove=start_periods=1:start_duration=0:start_threshold=-45dB,"
        "areverse,"
        "silenceremove=start_periods=1:start_duration=0:start_threshold=-45dB,"
        "areverse,"
        f"aformat=sample_fmts=s16:sample_rates={TARGET_AUDIO_RATE}:channel_layouts=stereo"
    )
    p = subprocess.run(
        [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-i", src_path, "-af", af_trim, dst_wav],
        capture_output=True,
        text=True,
    )
    if p.returncode == 0 and os.path.isfile(dst_wav):
        try:
            if probe_audio_duration(dst_wav) >= 0.15:
                return dst_wav
        except Exception:  # noqa: BLE001
            pass
    # 무음 자르기 실패/과절단 시 원본을 48kHz 스테레오 WAV로만 변환
    p2 = subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            src_path,
            "-ar",
            str(TARGET_AUDIO_RATE),
            "-ac",
            "2",
            dst_wav,
        ],
        capture_output=True,
        text=True,
    )
    if p2.returncode != 0:
        raise RuntimeError(f"음성 WAV 변환 실패({src_path}): {p2.stderr[-300:]}")
    return dst_wav


def fit_speech_to_window(src_wav, dst_wav, raw_dur, slot_dur, max_window_dur, max_speed=MAX_NARRATION_SPEED):
    """내레이션 1줄을 구간 길이에 맞게 최대 max_speed(1.15배)까지만 속도 조정해 저장."""
    if raw_dur <= slot_dur:
        speed = 1.0
        clamped = False
    else:
        needed = raw_dur / slot_dur
        speed = min(float(max_speed), needed)
        clamped = needed > float(max_speed)

    expected_dur = raw_dur / speed
    truncated = expected_dur > max_window_dur
    final_dur = min(expected_dur, max_window_dur)

    filters = []
    if speed > 1.0 + 1e-4:
        filters.append(atempo_chain(speed))
    if truncated:
        fade_d = min(0.08, max_window_dur * 0.2)
        fade_st = max(0.0, max_window_dur - fade_d)
        filters.append(f"atrim=duration={max_window_dur:.4f},asetpts=PTS-STARTPTS,afade=t=out:st={fade_st:.4f}:d={fade_d:.4f}")
    filters.append(f"aresample={TARGET_AUDIO_RATE}")

    if not filters or (speed <= 1.0 + 1e-4 and not truncated):
        shutil.copyfile(src_wav, dst_wav)
    else:
        ffmpeg_bin = find_ffmpeg()
        p = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                src_wav,
                "-af",
                ",".join(filters),
                "-ar",
                str(TARGET_AUDIO_RATE),
                "-ac",
                "2",
                dst_wav,
            ],
            capture_output=True,
            text=True,
        )
        if p.returncode != 0:
            raise RuntimeError(f"내레이션 속도 맞춤 실패: {p.stderr[-300:]}")
    measured = probe_audio_duration(dst_wav)
    return {
        "path": dst_wav,
        "speed_factor": round(speed, 4),
        "clamped_at_max_speed": clamped,
        "truncated": truncated,
        "duration_sec": round(min(measured, max_window_dur), 3),
        "expected_duration_sec": round(final_dur, 3),
    }


def compute_segment_windows(durations, crossfade_sec, loop_mode, loop_fade_sec, speed_factor=1.0):
    """합쳐진 타임라인 상에서 각 클립(구간)의 [시작, 종료] 시각(초) 계산."""
    n = len(durations)
    cf = float(crossfade_sec)
    lf = float(loop_fade_sec) if loop_mode == "crossfade" else 0.0
    inv_speed = 1.0 / float(speed_factor or 1.0)

    raw_starts = []
    acc = 0.0
    for i, d in enumerate(durations):
        st = 0.0 if i == 0 else max(0.0, acc - cf)
        raw_starts.append(st)
        acc = st + float(d)
    stitched_dur = acc
    looped_dur = max(0.1, stitched_dur - lf)

    windows = []
    for i in range(n):
        raw_s = raw_starts[i]
        raw_e = raw_starts[i + 1] if i + 1 < n else stitched_dur
        if loop_mode == "crossfade":
            s = max(0.0, raw_s - lf)
            e = min(looped_dur, raw_e - lf)
        else:
            s = raw_s
            e = raw_e
        windows.append((round(s * inv_speed, 4), round(e * inv_speed, 4)))
    return windows


def prepare_narration_tracks(
    narration_lines,
    windows,
    work_dir,
    voice=DEFAULT_TTS_VOICE,
    max_speed=MAX_NARRATION_SPEED,
    tts_fn=None,
):
    """구간별 영어 내레이션 합성 + 8초 구간 내 속도 맞춤(최대 1.15배) 처리."""
    if not narration_lines:
        return []
    if len(narration_lines) != len(windows):
        raise ValueError(
            f"narration 항목 수({len(narration_lines)})는 클립 수({len(windows)})와 같아야 합니다."
        )
    synth = tts_fn or synthesize_narration_line
    tracks = []
    for i, (line, (win_start, win_end)) in enumerate(zip(narration_lines, windows)):
        text = " ".join(str(line or "").split())
        if not text:
            continue
        win_len = max(0.3, win_end - win_start)
        pad_start = min(SEGMENT_PAD_START_SEC, win_len * 0.05)
        pad_end = min(SEGMENT_PAD_END_SEC, win_len * 0.05)
        slot_dur = max(0.25, win_len - pad_start - pad_end)

        raw_prefix = os.path.join(work_dir, f"narr_{i}_raw")
        tts_res = synth(text, raw_prefix, voice)
        trimmed_wav = os.path.join(work_dir, f"narr_{i}_trim.wav")
        normalize_and_trim_speech(tts_res["path"], trimmed_wav)
        raw_dur = probe_audio_duration(trimmed_wav)

        # 기본은 pad_start에서 시작; 1.15배에서도 slot_dur를 넘기면 pad_start를 줄여 구간 끝 안에 맞춤
        max_window_dur = max(0.25, win_len - 0.08)
        fitted_wav = os.path.join(work_dir, f"narr_{i}_fit.wav")
        fit = fit_speech_to_window(
            trimmed_wav,
            fitted_wav,
            raw_dur=raw_dur,
            slot_dur=slot_dur,
            max_window_dur=max_window_dur,
            max_speed=max_speed,
        )
        dur = fit["duration_sec"]
        if dur <= slot_dur + 0.02:
            start_sec = win_start + pad_start
        else:
            start_sec = win_start + max(0.02, min(pad_start, (win_len - dur) * 0.5))
        end_sec = min(win_end - 0.02, start_sec + dur)
        tracks.append(
            {
                "index": i,
                "text": text,
                "window_start_sec": round(win_start, 3),
                "window_end_sec": round(win_end, 3),
                "start_sec": round(start_sec, 3),
                "end_sec": round(end_sec, 3),
                "raw_duration_sec": round(raw_dur, 3),
                "duration_sec": round(end_sec - start_sec, 3),
                "speed_factor": fit["speed_factor"],
                "clamped_at_max_speed": fit["clamped_at_max_speed"],
                "truncated": fit["truncated"],
                "engine": tts_res["engine"],
                "voice": tts_res["voice"],
                "audio_path": fit["path"],
            }
        )
    return tracks


def fit_beat_audio_no_truncate(src_wav, dst_wav, speed=1.0):
    """비트 음성을 지정 배속(<=1.15배)으로만 조정해 저장(절대 자르지 않음)."""
    speed = float(speed)
    if speed <= 1.0 + 1e-4:
        shutil.copyfile(src_wav, dst_wav)
    else:
        ffmpeg_bin = find_ffmpeg()
        af = f"{atempo_chain(speed)},aresample={TARGET_AUDIO_RATE}"
        p = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                src_wav,
                "-af",
                af,
                "-ar",
                str(TARGET_AUDIO_RATE),
                "-ac",
                "2",
                dst_wav,
            ],
            capture_output=True,
            text=True,
        )
        if p.returncode != 0:
            raise RuntimeError(f"비트 음성 속도 맞춤 실패: {p.stderr[-300:]}")
    measured = probe_audio_duration(dst_wav)
    return {
        "path": dst_wav,
        "speed_factor": round(speed, 4),
        "duration_sec": round(measured, 3),
    }


def schedule_clip_beats(
    raw_durations,
    win_start,
    win_end,
    max_speed=MAX_NARRATION_SPEED,
    max_gap_sec=DEFAULT_BEAT_GAP_MAX_SEC,
):
    """한 클립 구간 [win_start, win_end] 안에서 비트들의 배속·공백(<=0.4초)·시각을 계산.

    규칙:
      - 비트 사이 공백은 항상 max_gap_sec(<=0.4초) 이하
      - 클립 길이를 넘치면 말 속도만 올림(최대 max_speed=1.15배)
      - 1.15배로도 넘치면 자르지 않고 overflow=True(실패)로 표시
    """
    if not raw_durations:
        return {
            "speed_factor": 1.0,
            "needed_speed": 1.0,
            "clamped_at_max_speed": False,
            "overflow": False,
            "overflow_sec": 0.0,
            "gap_sec": 0.0,
            "placements": [],
        }

    k = len(raw_durations)
    win_start = float(win_start)
    win_end = float(win_end)
    win_len = max(0.1, win_end - win_start)
    gap_cap = min(float(max_gap_sec), MAX_BEAT_GAP_SEC)
    min_gap = min(MIN_BEAT_GAP_SEC, gap_cap)
    edge_pad = min(BEAT_EDGE_PAD_SEC, win_len * 0.02)
    total_raw = sum(max(0.05, float(d)) for d in raw_durations)
    max_spd = float(max_speed)

    min_needed_1x = total_raw + max(0, k - 1) * min_gap + 2.0 * edge_pad
    if min_needed_1x <= win_len + 1e-6:
        speed = 1.0
        needed_speed = 1.0
        overflow = False
        clamped = False
        if k > 1:
            ideal_gap = (win_len - total_raw) / float(k)
            max_fitting_gap = (win_len - total_raw - 2.0 * edge_pad) / float(k - 1)
            raw_gap = max(min_gap, min(gap_cap, ideal_gap, max_fitting_gap))
            gap = math.floor(max(0.0, raw_gap) * 1000.0) / 1000.0
            gap = min(gap, gap_cap)
        else:
            gap = 0.0
    else:
        speech_budget = win_len - max(0, k - 1) * min_gap - 2.0 * edge_pad
        if speech_budget <= 0.05:
            speech_budget = max(0.05, win_len - max(0, k - 1) * 0.02)
        needed_speed = total_raw / speech_budget
        if needed_speed <= max_spd + 1e-6:
            speed = min(max_spd, needed_speed)
            overflow = False
            clamped = False
            gap = math.floor(min_gap * 1000.0) / 1000.0
        else:
            speed = max_spd
            overflow = True
            clamped = True
            gap = math.floor(min_gap * 1000.0) / 1000.0

    fitted_durs = [max(0.05, float(d)) / speed for d in raw_durations]
    cur = win_start + edge_pad
    placements = []
    for idx, dur in enumerate(fitted_durs):
        st = round(cur, 3)
        en = round(st + dur, 3)
        placements.append((st, en))
        if idx + 1 < k:
            cur = en + gap

    last_end = placements[-1][1]
    overflow_sec = round(max(0.0, last_end - win_end), 3) if (overflow or last_end > win_end + 0.015) else 0.0
    if last_end > win_end + 0.015 and clamped:
        overflow = True

    return {
        "speed_factor": round(speed, 4),
        "needed_speed": round(needed_speed, 4),
        "clamped_at_max_speed": clamped,
        "overflow": overflow,
        "overflow_sec": overflow_sec,
        "gap_sec": round(gap, 3),
        "placements": placements,
    }


def _place_measured_clip_beats(
    measured_durs,
    win_start,
    win_end,
    plan,
    max_gap_sec=DEFAULT_BEAT_GAP_MAX_SEC,
):
    """실측된 fitted WAV 길이로 클립 내 비트 시작·종료 시각을 확정(자르지 않음)."""
    k = len(measured_durs)
    win_start = float(win_start)
    win_end = float(win_end)
    win_len = max(0.1, win_end - win_start)
    gap_cap = min(float(max_gap_sec), MAX_BEAT_GAP_SEC)
    edge_pad = min(BEAT_EDGE_PAD_SEC, win_len * 0.02)
    total_meas = sum(float(d) for d in measured_durs)

    gap = float(plan["gap_sec"])
    lead_pad = edge_pad
    overflow = bool(plan["overflow"])

    if not overflow:
        used = lead_pad + total_meas + max(0, k - 1) * gap + edge_pad
        if used > win_len:
            # FFmpeg atempo 프레임 반올림 오차(수~수십 ms)는 공백·패딩 미세 축소로 흡수
            if k > 1:
                slack = win_len - total_meas - 2.0 * edge_pad
                if slack >= 0.0:
                    gap = math.floor(min(gap_cap, slack / float(k - 1)) * 1000.0) / 1000.0
                else:
                    lead_pad = max(0.0, (win_len - total_meas) * 0.25)
                    rem = max(0.0, win_len - total_meas - 2.0 * lead_pad)
                    gap = math.floor(min(gap_cap, rem / float(k - 1)) * 1000.0) / 1000.0
            else:
                lead_pad = max(0.0, min(edge_pad, (win_len - total_meas) * 0.5))

    gap = min(gap, gap_cap)
    cur = win_start + lead_pad
    placements = []
    for idx, dur in enumerate(measured_durs):
        st = round(cur, 3)
        en = round(st + float(dur), 3)
        placements.append((st, en))
        if idx + 1 < k:
            cur = en + gap

    last_end = placements[-1][1]
    overflow_sec = round(max(0.0, last_end - win_end), 3)
    if overflow_sec > 0.02:
        overflow = True

    return {
        "placements": placements,
        "gap_sec": round(gap, 3),
        "overflow": overflow,
        "overflow_sec": overflow_sec if overflow else 0.0,
    }


def compute_beat_metrics(tracks, total_duration_sec):
    """비트별 음성 길이·공백·무음 합계·1.15배 초과 비트를 집계."""
    total_dur = max(0.0, float(total_duration_sec))
    rows = []
    intervals = []
    intra_gaps = []
    all_gaps = []
    overflow_beats = []
    overflow_clips = set()

    prev_end = None
    prev_clip = None
    for idx, tr in enumerate(tracks):
        st = float(tr["start_sec"])
        en = float(tr["end_sec"])
        clip = tr.get("clip", tr.get("index", idx))
        if prev_end is None:
            gap_before = round(max(0.0, st), 3)
            gap_type = "start"
        else:
            gap_before = round(max(0.0, st - prev_end), 3)
            gap_type = "intra_clip" if clip == prev_clip else "clip_boundary"
            all_gaps.append(gap_before)
            if gap_type == "intra_clip":
                intra_gaps.append(gap_before)

        clamped_st = max(0.0, min(total_dur, st))
        clamped_en = max(clamped_st, min(total_dur, en))
        if clamped_en > clamped_st:
            intervals.append((clamped_st, clamped_en))

        is_overflow = bool(tr.get("overflow"))
        if is_overflow:
            overflow_beats.append(
                {
                    "beat_index": tr.get("beat_index", idx),
                    "clip": clip,
                    "text": tr.get("text", ""),
                    "raw_duration_sec": tr.get("raw_duration_sec"),
                    "duration_sec": tr.get("duration_sec"),
                    "speed_factor": tr.get("speed_factor"),
                    "needed_speed": tr.get("needed_speed"),
                    "overflow_sec": tr.get("overflow_sec", 0.0),
                    "exceeds_window_end": bool(tr.get("exceeds_window_end")),
                }
            )
            overflow_clips.add(clip)

        rows.append(
            {
                "beat_index": tr.get("beat_index", idx),
                "clip": clip,
                "start_sec": round(st, 3),
                "end_sec": round(en, 3),
                "raw_duration_sec": tr.get("raw_duration_sec"),
                "duration_sec": round(en - st, 3),
                "speed_factor": tr.get("speed_factor", 1.0),
                "gap_before_sec": gap_before,
                "gap_type": gap_type,
                "punch_scale": tr.get("punch_scale", 1.0),
                "callout": tr.get("callout", {}).get("display_text") if tr.get("callout") else None,
                "callout_kind": tr.get("callout", {}).get("kind") if tr.get("callout") else None,
                "overflow": is_overflow,
                "fit_status": "failed" if is_overflow else "pass",
                "text": tr.get("text", ""),
            }
        )
        prev_end = en
        prev_clip = clip

    # 겹치지 않게 합집합 길이 계산 → 전체 영상 대비 무음 합계 산출
    speech_sec = 0.0
    if intervals:
        intervals.sort()
        merged = [list(intervals[0])]
        for a, b in intervals[1:]:
            if a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        speech_sec = sum(b - a for a, b in merged)

    silence_sec = round(max(0.0, total_dur - speech_sec), 3)
    silence_pct = round((100.0 * silence_sec / total_dur), 1) if total_dur > 0 else 0.0
    tail_silence = round(max(0.0, total_dur - prev_end), 3) if prev_end is not None else round(total_dur, 3)

    return {
        "total_duration_sec": round(total_dur, 3),
        "beat_count": len(rows),
        "total_speech_sec": round(speech_sec, 3),
        "total_silence_sec": silence_sec,
        "silence_ratio_pct": silence_pct,
        "tail_silence_sec": tail_silence,
        "max_intra_clip_gap_sec": round(max(intra_gaps), 3) if intra_gaps else 0.0,
        "max_all_gap_sec": round(max(all_gaps), 3) if all_gaps else 0.0,
        "intra_gaps_over_0_4s": sum(1 for g in intra_gaps if g > MAX_BEAT_GAP_SEC + 1e-3),
        "all_gaps_over_0_4s": sum(1 for g in all_gaps if g > MAX_BEAT_GAP_SEC + 1e-3),
        "overflow_beat_count": len(overflow_beats),
        "overflow_clips": sorted(overflow_clips),
        "overflow_beats": overflow_beats,
        "fit_status": "failed" if overflow_beats else "pass",
        "beats": rows,
    }


def format_beat_metrics_markdown(metrics):
    """비트별 음성 길이·공백·배속·라벨 표를 마크다운으로 포맷."""
    ov_clips = metrics.get("overflow_clips") or []
    ov_desc = (
        ", ".join(
            f"beat {b['beat_index']} (clip {b['clip']}, needed {b.get('needed_speed')}x, +{b.get('overflow_sec')}s)"
            for b in (metrics.get("overflow_beats") or [])
        )
        if ov_clips
        else "없음 (0개)"
    )
    lines = [
        "## Beat Audio & Gap Metrics",
        "",
        f"- **Total Duration**: `{metrics.get('total_duration_sec')}s`",
        f"- **Total Speech / Silence**: `{metrics.get('total_speech_sec')}s` / `{metrics.get('total_silence_sec')}s` ({metrics.get('silence_ratio_pct')}%)",
        f"- **Max Intra-clip Gap**: `{metrics.get('max_intra_clip_gap_sec')}s` (over 0.4s: `{metrics.get('intra_gaps_over_0_4s')}`)",
        f"- **Max Inter-beat Gap (all)**: `{metrics.get('max_all_gap_sec')}s` (over 0.4s: `{metrics.get('all_gaps_over_0_4s')}`)",
        f"- **1.15x Overflow Beats**: {ov_desc} (status: `{metrics.get('fit_status')}`)",
        "",
        "| Beat | Clip | Start (s) | End (s) | Raw (s) | Fit (s) | Speed | Gap Before (s) | Gap Type | Scale | Callout | Status | Text |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---|---|",
    ]
    for row in metrics.get("beats") or []:
        co = f"{row['callout']} ({row['callout_kind']})" if row.get("callout") else "-"
        txt = str(row.get("text") or "").replace("|", "\\|")
        lines.append(
            f"| {row['beat_index']} | {row['clip']} | {row['start_sec']:.3f} | {row['end_sec']:.3f} | "
            f"{row.get('raw_duration_sec', 0.0):.3f} | {row['duration_sec']:.3f} | {row['speed_factor']:.2f}x | "
            f"{row['gap_before_sec']:.3f} | {row['gap_type']} | {row['punch_scale']:.2f}x | {co} | {row['fit_status']} | {txt} |"
        )
    return "\n".join(lines) + "\n"


def prepare_beat_tracks(
    beats,
    windows,
    work_dir,
    voice=DEFAULT_TTS_VOICE,
    max_speed=MAX_NARRATION_SPEED,
    max_gap_sec=DEFAULT_BEAT_GAP_MAX_SEC,
    punch_scale=DEFAULT_PUNCH_SCALE,
    tts_fn=None,
    fail_on_overflow=True,
):
    """비트 배열을 클립별 8초 구간 안에 순서대로 합성·배치(공백 <=0.4s, 최대 1.15배, 초과 시 자르지 않고 실패)."""
    if not beats:
        return []
    norm_beats = normalize_beats(beats, clip_count=len(windows))
    synth = tts_fn or synthesize_narration_line

    by_clip = {i: [] for i in range(len(windows))}
    for b in norm_beats:
        by_clip[b["clip"]].append(b)

    tracks = []
    for clip_idx, (win_start, win_end) in enumerate(windows):
        clip_beats = by_clip.get(clip_idx) or []
        if not clip_beats:
            continue

        raw_items = []
        for b in clip_beats:
            bi = b["beat_index"]
            raw_prefix = os.path.join(work_dir, f"beat_{bi}_raw")
            tts_res = synth(b["text"], raw_prefix, voice)
            trimmed_wav = os.path.join(work_dir, f"beat_{bi}_trim.wav")
            normalize_and_trim_speech(tts_res["path"], trimmed_wav)
            raw_dur = probe_audio_duration(trimmed_wav)
            raw_items.append(
                {
                    "beat": b,
                    "trimmed_wav": trimmed_wav,
                    "raw_dur": raw_dur,
                    "engine": tts_res["engine"],
                    "voice": tts_res["voice"],
                }
            )

        plan = schedule_clip_beats(
            [x["raw_dur"] for x in raw_items],
            win_start=win_start,
            win_end=win_end,
            max_speed=max_speed,
            max_gap_sec=max_gap_sec,
        )

        fitted_items = []
        for item in raw_items:
            bi = item["beat"]["beat_index"]
            fitted_wav = os.path.join(work_dir, f"beat_{bi}_fit.wav")
            fit = fit_beat_audio_no_truncate(item["trimmed_wav"], fitted_wav, speed=plan["speed_factor"])
            fitted_items.append((item, fit))

        placed = _place_measured_clip_beats(
            [fit["duration_sec"] for _, fit in fitted_items],
            win_start=win_start,
            win_end=win_end,
            plan=plan,
            max_gap_sec=max_gap_sec,
        )

        clip_overflow = bool(plan["overflow"] or placed["overflow"])
        clip_overflow_sec = max(float(plan["overflow_sec"]), float(placed["overflow_sec"]))

        for (item, fit), (st, en) in zip(fitted_items, placed["placements"]):
            b = item["beat"]
            bi = b["beat_index"]
            beat_punch = 1.0 if (bi % 2 == 0) else float(punch_scale)
            callout_copy = dict(b["callout"]) if b["callout"] else None
            tracks.append(
                {
                    "index": bi,
                    "beat_index": bi,
                    "clip": clip_idx,
                    "text": b["text"],
                    "callout": callout_copy,
                    "punch_scale": round(beat_punch, 4),
                    "window_start_sec": round(float(win_start), 3),
                    "window_end_sec": round(float(win_end), 3),
                    "start_sec": round(st, 3),
                    "end_sec": round(en, 3),
                    "raw_duration_sec": round(item["raw_dur"], 3),
                    "duration_sec": round(en - st, 3),
                    "speed_factor": fit["speed_factor"],
                    "needed_speed": plan["needed_speed"],
                    "clamped_at_max_speed": bool(plan["clamped_at_max_speed"]),
                    "truncated": False,
                    "overflow": clip_overflow,
                    "exceeds_window_end": bool(en > float(win_end) + 0.015),
                    "overflow_sec": round(clip_overflow_sec, 3) if clip_overflow else 0.0,
                    "fit_status": "failed" if clip_overflow else "pass",
                    "engine": item["engine"],
                    "voice": item["voice"],
                    "audio_path": fit["path"],
                }
            )

    total_timeline_end = windows[-1][1] if windows else 0.0
    metrics = compute_beat_metrics(tracks, total_timeline_end)
    if fail_on_overflow and metrics["overflow_beat_count"] > 0:
        bad_desc = ", ".join(
            f"beat {b['beat_index']}(clip {b['clip']}, needed {b['needed_speed']}x, +{b['overflow_sec']}s)"
            for b in metrics["overflow_beats"]
        )
        raise BeatOverflowError(
            f"비트 내레이션이 최대 배속({max_speed}x)으로도 클립 길이를 넘쳤습니다(자르지 않음): {bad_desc}",
            overflow_beats=metrics["overflow_beats"],
            tracks=tracks,
            metrics=metrics,
        )
    return tracks


def build_punch_cut_filters(
    in_label,
    out_label,
    tracks,
    expected_dur,
    punch_scale=DEFAULT_PUNCH_SCALE,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
):
    """비트 시작마다 배율 1.0 ↔ punch_scale(가운데 아래쪽 기준)을 뚝 바뀌는 컷으로 적용하는 FFmpeg 필터 생성."""
    scale_val = float(punch_scale)
    if scale_val <= 1.0 + 1e-4 or not tracks:
        return [], in_label

    intervals = []
    for idx, tr in enumerate(tracks):
        if float(tr.get("punch_scale", 1.0)) <= 1.0 + 1e-4:
            continue
        cut_start = 0.0 if idx == 0 else float(tr["start_sec"])
        cut_end = float(tracks[idx + 1]["start_sec"]) if idx + 1 < len(tracks) else float(expected_dur)
        if cut_end > cut_start + 1e-3:
            intervals.append((cut_start, cut_end))

    if not intervals:
        return [], in_label

    w = int(width)
    h = int(height)
    sw = max(w, int(round(w * scale_val / 2.0)) * 2)
    sh = max(h, int(round(h * scale_val / 2.0)) * 2)
    enable_expr = "+".join(f"gte(t,{s:.3f})*lt(t,{e:.3f})" for s, e in intervals)
    parts = [
        f"[{in_label}]split=2[v1x][vzoom_in]",
        # 가운데 아래쪽(bottom-center) 기준 크롭: 가로 중앙, 세로 바닥 고정 → 삼각대 고정 느낌 유지, 줌/흔들림 없음
        f"[vzoom_in]scale={sw}:{sh}:flags=lanczos,crop={w}:{h}:(iw-{w})/2:ih-{h}[vzoom]",
        f"[v1x][vzoom]overlay=0:0:shortest=1:enable='{enable_expr}',format=yuv420p[{out_label}]",
    ]
    return parts, out_label


def build_callout_filters(
    tracks,
    expected_dur,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
    fontfile=None,
):
    """비트별 callout(위쪽 하늘 자리 25~32% 흰 대문자 + 가리키는 곳까지 아래로 가는 얇은 선/화살표) 필터 목록 생성."""
    if not tracks:
        return []

    w = int(width)
    h = int(height)
    top_safe_px = int(math.ceil(h * TOP_SAFE_RATIO))
    bottom_safe_px = int(math.floor(h * (1.0 - BOTTOM_SAFE_RATIO)))
    right_safe_px = int(math.floor(w * (1.0 - RIGHT_SAFE_RATIO)))

    resolved_fontfile = fontfile if fontfile is not None else find_callout_fontfile()
    if resolved_fontfile:
        font_spec = f"fontfile='{escape_ffmpeg_filter_path(resolved_fontfile)}'"
    else:
        font_spec = f"font='{escape_ffmpeg_drawtext(default_subtitle_font())}'"

    filters = []
    for idx, tr in enumerate(tracks):
        co = tr.get("callout")
        if not co:
            continue
        c_start = float(tr["start_sec"])
        beat_end = float(tracks[idx + 1]["start_sec"]) if idx + 1 < len(tracks) else float(expected_dur)
        beat_span = max(0.3, beat_end - c_start)
        c_dur = min(float(co.get("duration_sec", DEFAULT_CALLOUT_DURATION_SEC)), beat_span)
        c_end = round(c_start + c_dur, 3)
        if c_end <= c_start + 0.05:
            continue

        display_text = str(co.get("display_text") or co.get("text") or "").strip().upper()
        if not display_text:
            continue
        kind = str(co.get("kind") or "label").strip().lower()
        direction = str(co.get("direction") or "down").strip().lower()
        x_ratio = float(co.get("x_ratio", DEFAULT_CALLOUT_X_RATIO))
        y_ratio = float(co.get("y_ratio", DEFAULT_CALLOUT_Y_RATIO))
        target_y_ratio = co.get("target_y_ratio")

        est_w = max(140, min(int(w * 0.72), int(round(len(display_text) * CALLOUT_FONT_SIZE * 0.68)) + 36))
        left_min = 44 + est_w // 2
        right_max = max(left_min, right_safe_px - 10 - est_w // 2)
        cx = int(round(w * x_ratio))
        cx = max(left_min, min(right_max, cx))
        cy = int(round(h * y_ratio))
        cy = max(top_safe_px + 12, min(bottom_safe_px - CALLOUT_FONT_SIZE - 40, cy))

        enable = f"between(t,{c_start:.3f},{c_end:.3f})"
        line_w = max(120, min(est_w, right_safe_px - 60))
        line_x = max(36, min(right_safe_px - line_w - 10, cx - line_w // 2))
        line_y = cy + CALLOUT_FONT_SIZE + 12

        default_target_ratio = max(y_ratio + 0.16, DEFAULT_CALLOUT_TARGET_Y_RATIO)
        eff_target_ratio = float(target_y_ratio) if target_y_ratio is not None else default_target_ratio
        target_y = min(bottom_safe_px - 24, max(line_y + 44, int(round(h * eff_target_ratio))))

        # 1) 위쪽 하늘 자리 흰 대문자 라벨 텍스트 (오른쪽 12%·아래 20%·위 8% 회피)
        filters.append(
            f"drawtext={font_spec}:text='{escape_ffmpeg_drawtext(display_text)}':"
            f"fontcolor=white:fontsize={CALLOUT_FONT_SIZE}:borderw=2:bordercolor=black@0.80:"
            f"box=1:boxcolor=black@0.42:boxborderw=8:"
            f"x={cx}-text_w/2:y={cy}:enable='{enable}'"
        )
        # 2) 얇은 흰 밑줄
        filters.append(
            f"drawbox=x={line_x}:y={line_y}:w={line_w}:h=3:color=white@0.95:t=fill:enable='{enable}'"
        )

        # 3) 종류별 지시선/화살표 (글자 상자는 하늘에 두고 얇은 선만 아래 대상까지 내림)
        if kind == "label":
            stem_h = max(24, target_y - (line_y + 3))
            filters.append(
                f"drawbox=x={cx - 1}:y={line_y + 3}:w=3:h={stem_h}:color=white@0.92:t=fill:enable='{enable}'"
            )
            filters.append(
                f"drawbox=x={cx - 5}:y={line_y + 3 + stem_h}:w=11:h=11:color=white@0.95:t=fill:enable='{enable}'"
            )
        elif kind == "arrow":
            if direction == "up":
                y_top = max(top_safe_px + 8, cy - 82)
                filters.append(
                    f"drawbox=x={cx - 1}:y={y_top + 12}:w=3:h={max(20, cy - y_top - 22)}:color=white@0.95:t=fill:enable='{enable}'"
                )
                for step, bw in enumerate((3, 9, 15, 21)):
                    filters.append(
                        f"drawbox=x={cx - bw // 2}:y={y_top + step * 3}:w={bw}:h=3:color=white@0.95:t=fill:enable='{enable}'"
                    )
            elif direction == "right":
                stem_h = max(24, target_y - (line_y + 3))
                filters.append(
                    f"drawbox=x={cx - 1}:y={line_y + 3}:w=3:h={stem_h}:color=white@0.90:t=fill:enable='{enable}'"
                )
                arrow_y = line_y + 3 + stem_h
                max_arrow_len = max(48, right_safe_px - 24 - cx)
                arrow_len = min(96, max_arrow_len)
                filters.append(
                    f"drawbox=x={cx - 1}:y={arrow_y}:w={arrow_len}:h=3:color=white@0.95:t=fill:enable='{enable}'"
                )
                for step, bh in enumerate((21, 15, 9, 3)):
                    filters.append(
                        f"drawbox=x={cx - 1 + arrow_len + step * 3}:y={arrow_y + 1 - bh // 2}:w=3:h={bh}:color=white@0.95:t=fill:enable='{enable}'"
                    )
            elif direction == "left":
                stem_h = max(24, target_y - (line_y + 3))
                filters.append(
                    f"drawbox=x={cx - 1}:y={line_y + 3}:w=3:h={stem_h}:color=white@0.90:t=fill:enable='{enable}'"
                )
                arrow_y = line_y + 3 + stem_h
                arrow_len = min(96, max(48, cx - 44))
                x_l = max(28, cx - arrow_len - 12)
                filters.append(
                    f"drawbox=x={x_l + 12}:y={arrow_y}:w={arrow_len}:h=3:color=white@0.95:t=fill:enable='{enable}'"
                )
                for step, bh in enumerate((3, 9, 15, 21)):
                    filters.append(
                        f"drawbox=x={x_l + step * 3}:y={arrow_y + 1 - bh // 2}:w=3:h={bh}:color=white@0.95:t=fill:enable='{enable}'"
                    )
            else:
                # default: down
                stem_h = max(36, target_y - (line_y + 3))
                filters.append(
                    f"drawbox=x={cx - 1}:y={line_y + 3}:w=3:h={stem_h}:color=white@0.95:t=fill:enable='{enable}'"
                )
                y_tip = line_y + 3 + stem_h
                for step, bw in enumerate((21, 15, 9, 3)):
                    filters.append(
                        f"drawbox=x={cx - bw // 2}:y={y_tip - 9 + step * 3}:w={bw}:h=3:color=white@0.95:t=fill:enable='{enable}'"
                    )
    return filters


def build_ducking_expression(intervals, duck_db=DEFAULT_DUCK_DB, ramp_sec=DUCK_RAMP_SEC):
    """내레이션 구간 동안 Veo 현장 소리를 duck_db(-12dB 안팎)로 부드럽게 낮추는 FFmpeg volume 표현식 생성."""
    clean = sorted((float(a), float(b)) for a, b in intervals if float(b) > float(a))
    if not clean or float(duck_db) >= -0.05:
        return "1"

    # 가까운 구간(간격 <= 2*ramp)은 하나로 합쳐 음량 펌핑 방지
    merged = [list(clean[0])]
    for a, b in clean[1:]:
        if a - merged[-1][1] <= 2.0 * ramp_sec:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])

    duck_gain = 10.0 ** (float(duck_db) / 20.0)
    reduction = 1.0 - duck_gain

    terms = []
    for a, b in merged:
        a0 = max(0.0, a - ramp_sec)
        b1 = b + ramp_sec
        seg_terms = [f"between(t,{a:.3f},{b:.3f})"]
        if a > a0 + 1e-3:
            seg_terms.append(f"between(t,{a0:.3f},{a:.3f})*(t-{a0:.3f})/{(a - a0):.3f}")
        if b1 > b + 1e-3:
            seg_terms.append(f"between(t,{b:.3f},{b1:.3f})*({b1:.3f}-t)/{(b1 - b):.3f}")
        terms.append("+".join(seg_terms))

    combined = "+".join(terms)
    return f"1-{reduction:.4f}*min(1,{combined})"


def build_filter_complex(
    infos,
    crossfade_sec=DEFAULT_CROSSFADE_SEC,
    loop=True,
    loop_fade_sec=DEFAULT_LOOP_FADE_SEC,
    loop_mode="crossfade",
    max_duration_sec=MAX_DURATION_SEC,
    narration_tracks=None,
    ass_path=None,
    duck_db=DEFAULT_DUCK_DB,
    punch_scale=1.0,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
):
    """7개 클립 합치기 + 루프 전환 + 60초 이하 속도 맞춤 + (선택) 비트 펀치컷·화면 라벨·내레이션 덕킹·자막 FFmpeg filter_complex 생성."""
    if not infos:
        raise ValueError("합칠 클립 정보가 비어 있습니다.")
    n = len(infos)
    durations = [float(x["duration"]) for x in infos]
    min_dur = min(durations)
    if min_dur <= 0:
        raise ValueError("길이가 0 이하인 클립이 있습니다.")

    # 이음새 크로스페이드(0~0.2초). 아주 짧은 테스트 클립에서도 안전하게 40% 이내로 제한
    cf = min(float(crossfade_sec), MAX_CROSSFADE_SEC, min_dur * 0.4)
    cf = round(cf, 3) if cf >= 0.02 else 0.0

    parts = []
    for i, info in enumerate(infos):
        d = durations[i]
        # 1080x1920(9:16) 정규화, 30fps + 공통 타임베이스로 xfade 호환성 확보
        parts.append(
            f"[{i}:v]scale={int(width)}:{int(height)}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={int(width)}:{int(height)},setsar=1,fps={TARGET_FPS},"
            f"format=yuv420p,trim=duration={d:.4f},settb=AVTB,setpts=PTS-STARTPTS[v{i}]"
        )
        if info.get("has_audio"):
            parts.append(
                f"[{i}:a]aformat=sample_fmts=fltp:sample_rates={TARGET_AUDIO_RATE}:channel_layouts=stereo,"
                f"aresample={TARGET_AUDIO_RATE}:async=1,apad,atrim=duration={d:.4f},asetpts=PTS-STARTPTS[a{i}]"
            )
        else:
            parts.append(
                f"anullsrc=r={TARGET_AUDIO_RATE}:cl=stereo,"
                f"aformat=sample_fmts=fltp:sample_rates={TARGET_AUDIO_RATE}:channel_layouts=stereo,"
                f"atrim=duration={d:.4f},asetpts=PTS-STARTPTS[a{i}]"
            )

    # 1) 순서대로 이어 붙이기 (하드컷 또는 0.2초 이내 짧은 크로스페이드)
    if n == 1:
        parts.append("[v0]null[vm]")
        parts.append("[a0]anull[am]")
        stitched_dur = durations[0]
    elif cf == 0.0:
        joined = "".join(f"[v{i}][a{i}]" for i in range(n))
        parts.append(f"{joined}concat=n={n}:v=1:a=1[vm][am]")
        stitched_dur = sum(durations)
    else:
        acc = durations[0]
        cur_v, cur_a = "v0", "a0"
        for i in range(1, n):
            offset = max(0.0, acc - cf)
            next_v = "vm" if i == n - 1 else f"vx{i}"
            next_a = "am" if i == n - 1 else f"ax{i}"
            parts.append(f"[{cur_v}][v{i}]xfade=transition=fade:duration={cf:.3f}:offset={offset:.4f}[{next_v}]")
            parts.append(f"[{cur_a}][a{i}]acrossfade=d={cf:.3f}:c1=tri:c2=tri[{next_a}]")
            acc = offset + durations[i]
            cur_v, cur_a = next_v, next_a
        stitched_dur = acc

    # 2) 루프 처리: 마지막 장면에서 첫 장면으로 자연스럽게 이어지게
    cur_v, cur_a = "vm", "am"
    looped_dur = stitched_dur
    effective_loop_mode = "none"
    lf = round(min(float(loop_fade_sec), stitched_dur * 0.2), 3) if loop else 0.0
    if loop and lf >= 0.05:
        if loop_mode == "crossfade" and stitched_dur > (2.0 * lf + 0.5):
            # 첫 lf초를 떼어내 마지막 lf초와 크로스페이드 → 끝 프레임이 시작 프레임과 그대로 맞물리는 무음/무암전 루프
            loop_offset = max(0.0, stitched_dur - 2.0 * lf)
            parts.append("[vm]split=2[vh_src][vb_src]")
            parts.append(f"[vh_src]trim=start=0:duration={lf:.3f},settb=AVTB,setpts=PTS-STARTPTS[vh]")
            parts.append(f"[vb_src]trim=start={lf:.3f},settb=AVTB,setpts=PTS-STARTPTS[vb]")
            parts.append(f"[vb][vh]xfade=transition=fade:duration={lf:.3f}:offset={loop_offset:.4f}[vl]")
            parts.append("[am]asplit=2[ah_src][ab_src]")
            parts.append(f"[ah_src]atrim=start=0:duration={lf:.3f},asetpts=PTS-STARTPTS[ah]")
            parts.append(f"[ab_src]atrim=start={lf:.3f},asetpts=PTS-STARTPTS[ab]")
            parts.append(f"[ab][ah]acrossfade=d={lf:.3f}:c1=tri:c2=tri[al]")
            cur_v, cur_a = "vl", "al"
            looped_dur = stitched_dur - lf
            effective_loop_mode = "crossfade"
        else:
            # 간단한 끝 0.5초 페이드아웃 + 짧은 시작 페이드인
            fade_in = min(lf, 0.25)
            fade_out_start = max(0.0, stitched_dur - lf)
            parts.append(f"[vm]fade=t=in:st=0:d={fade_in:.3f},fade=t=out:st={fade_out_start:.4f}:d={lf:.3f}[vl]")
            parts.append(f"[am]afade=t=in:st=0:d={fade_in:.3f},afade=t=out:st={fade_out_start:.4f}:d={lf:.3f}[al]")
            cur_v, cur_a = "vl", "al"
            looped_dur = stitched_dur
            effective_loop_mode = "fade"

    # 3) 총 길이 60초 이하로 속도 맞추기 (60초 이하면 배속 1.0 유지)
    has_narration = bool(narration_tracks)
    has_subtitles = bool(ass_path)
    if looped_dur > max_duration_sec:
        target_dur = max(1.0, max_duration_sec - SPEEDUP_SAFETY_MARGIN_SEC)
        speed = looped_dur / target_dur
        expected_dur = target_dur
    else:
        speed = 1.0
        expected_dur = looped_dur

    punch_parts, _ = build_punch_cut_filters(
        "vbase",
        "vpunch",
        narration_tracks or [],
        expected_dur=expected_dur,
        punch_scale=punch_scale,
        width=width,
        height=height,
    )
    callout_filters = build_callout_filters(
        narration_tracks or [],
        expected_dur=expected_dur,
        width=width,
        height=height,
    )
    has_punch = bool(punch_parts)
    has_callouts = bool(callout_filters)
    needs_video_post = has_punch or has_callouts or has_subtitles

    v_stage = "vbase" if needs_video_post else "vout"
    a_stage = "abg" if has_narration else "aout"
    if speed > 1.0 + 1e-6:
        parts.append(f"[{cur_v}]setpts=PTS/{speed:.6f},fps={TARGET_FPS},format=yuv420p[{v_stage}]")
        parts.append(f"[{cur_a}]{atempo_chain(speed)},aresample={TARGET_AUDIO_RATE}[{a_stage}]")
    else:
        parts.append(f"[{cur_v}]format=yuv420p[{v_stage}]")
        parts.append(f"[{cur_a}]aresample={TARGET_AUDIO_RATE}[{a_stage}]")

    # 3b) 선택: 비트 시작 펀치-인 컷 (1.0 ↔ punch_scale, 가운데 아래쪽 기준, 줌/흔들림 없음)
    v_cur = v_stage
    if has_punch:
        next_v = "vpunch" if (has_callouts or has_subtitles) else "vout"
        punch_parts_final, v_cur = build_punch_cut_filters(
            v_cur,
            next_v,
            narration_tracks or [],
            expected_dur=expected_dur,
            punch_scale=punch_scale,
            width=width,
            height=height,
        )
        parts.extend(punch_parts_final)

    # 3c) 선택: 비트 화면 라벨/화살표(callout, FFmpeg drawtext/drawbox)
    if has_callouts:
        next_v = "vcall" if has_subtitles else "vout"
        parts.append(f"[{v_cur}]{','.join(callout_filters)},format=yuv420p[{next_v}]")
        v_cur = next_v

    # 4) 선택: 화면 자막(ASS) 합성
    if has_subtitles:
        escaped_ass = escape_ffmpeg_filter_path(ass_path)
        parts.append(f"[{v_cur}]subtitles=filename='{escaped_ass}',format=yuv420p[vout]")

    # 5) 선택: 영어 내레이션 믹싱 + Veo 현장 소리 덕킹(-12dB 안팎)
    duck_expr = None
    if has_narration:
        duck_expr = build_ducking_expression(
            [(tr["start_sec"], tr["end_sec"]) for tr in narration_tracks],
            duck_db=duck_db,
        )
        parts.append(f"[abg]volume='{duck_expr}':eval=frame[abg_ducked]")
        narr_labels = []
        for k, tr in enumerate(narration_tracks):
            in_idx = n + k
            delay_ms = max(0, int(round(float(tr["start_sec"]) * 1000)))
            lbl = f"narr{k}"
            parts.append(
                f"[{in_idx}:a]aformat=sample_fmts=fltp:sample_rates={TARGET_AUDIO_RATE}:channel_layouts=stereo,"
                f"adelay={delay_ms}|{delay_ms}[{lbl}]"
            )
            narr_labels.append(f"[{lbl}]")
        if len(narr_labels) == 1:
            parts.append(f"{narr_labels[0]}anull[anarr]")
        else:
            parts.append(
                f"{''.join(narr_labels)}amix=inputs={len(narr_labels)}:duration=longest:dropout_transition=0:normalize=0[anarr]"
            )
        parts.append(
            "[abg_ducked][anarr]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
            f"alimiter=limit=0.95,aresample={TARGET_AUDIO_RATE}[aout]"
        )

    segment_windows = compute_segment_windows(
        durations,
        crossfade_sec=cf,
        loop_mode=effective_loop_mode,
        loop_fade_sec=lf if effective_loop_mode != "none" else 0.0,
        speed_factor=speed,
    )

    return {
        "filter_complex": ";".join(parts),
        "crossfade_sec": cf,
        "loop_fade_sec": lf if effective_loop_mode != "none" else 0.0,
        "loop_mode": effective_loop_mode,
        "stitched_duration_sec": round(stitched_dur, 3),
        "speed_factor": round(speed, 4),
        "expected_duration_sec": round(expected_dur, 3),
        "segment_windows": segment_windows,
        "duck_expression": duck_expr,
        "has_punch_cuts": has_punch,
        "callout_count": sum(1 for tr in (narration_tracks or []) if tr.get("callout")),
    }


def extract_preview_frames(video_path, preview_dir, narration_tracks=None, count=3):
    """검수용 미리보기 캡처 이미지(기본 3장) 추출."""
    os.makedirs(preview_dir, exist_ok=True)
    ffmpeg_bin = find_ffmpeg()
    info = probe_media(video_path)
    total_dur = max(0.5, float(info["duration"]))

    timestamps = []
    if narration_tracks:
        picks = sorted({0, len(narration_tracks) // 2, len(narration_tracks) - 1})[:count]
        for idx in picks:
            tr = narration_tracks[idx]
            mid = (float(tr["start_sec"]) + float(tr["end_sec"])) * 0.5
            timestamps.append(max(0.1, min(total_dur - 0.1, mid)))
    while len(timestamps) < count:
        frac = (len(timestamps) + 1) / (count + 1)
        timestamps.append(round(total_dur * frac, 2))

    saved = []
    for k, ts in enumerate(timestamps[:count], start=1):
        out_png = os.path.join(preview_dir, f"preview_{k}.png")
        p = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{ts:.2f}",
                "-i",
                video_path,
                "-frames:v",
                "1",
                out_png,
            ],
            capture_output=True,
            text=True,
        )
        if p.returncode != 0:
            raise RuntimeError(f"미리보기 캡처 실패({ts:.2f}s): {p.stderr[-300:]}")
        saved.append(out_png)
    return saved


def merge_clips(
    clips,
    output_path,
    crossfade_sec=DEFAULT_CROSSFADE_SEC,
    loop=True,
    loop_fade_sec=DEFAULT_LOOP_FADE_SEC,
    loop_mode="crossfade",
    max_duration_sec=MAX_DURATION_SEC,
    narration=None,
    beats=None,
    voice=DEFAULT_TTS_VOICE,
    duck_db=DEFAULT_DUCK_DB,
    max_narration_speed=MAX_NARRATION_SPEED,
    subtitle_max_chars=SUBTITLE_MAX_CHARS,
    subtitle_pos_ratio=None,
    punch_scale=DEFAULT_PUNCH_SCALE,
    beat_gap_max_sec=DEFAULT_BEAT_GAP_MAX_SEC,
    fail_on_beat_overflow=True,
    tts_fn=None,
    preview_dir=None,
):
    """7개 클립을 합쳐 1080x1920 루프 쇼츠(+선택 비트/레거시 내레이션·자막·펀치컷·라벨) MP4 파일로 저장."""
    infos = [probe_media(p) for p in clips]
    norm_beats = normalize_beats(beats, clip_count=len(clips)) if beats else []
    narration_lines = normalize_narration(narration)
    use_beats = bool(norm_beats)
    if not use_beats and narration_lines and len(narration_lines) != len(clips):
        raise ValueError(
            f"narration 항목 수({len(narration_lines)})는 클립 수({len(clips)})와 같아야 합니다."
        )

    base_plan = build_filter_complex(
        infos,
        crossfade_sec=crossfade_sec,
        loop=loop,
        loop_fade_sec=loop_fade_sec,
        loop_mode=loop_mode,
        max_duration_sec=max_duration_sec,
    )

    with tempfile.TemporaryDirectory(prefix="timelapse_narr_") as work_dir:
        narration_tracks = []
        ass_path = None
        effective_punch_scale = float(punch_scale) if use_beats else 1.0
        effective_sub_ratio = (
            float(subtitle_pos_ratio)
            if subtitle_pos_ratio is not None
            else DEFAULT_SUBTITLE_POS_RATIO
        )

        if use_beats:
            narration_tracks = prepare_beat_tracks(
                norm_beats,
                base_plan["segment_windows"],
                work_dir=work_dir,
                voice=voice,
                max_speed=max_narration_speed,
                max_gap_sec=beat_gap_max_sec,
                punch_scale=effective_punch_scale,
                tts_fn=tts_fn,
                fail_on_overflow=fail_on_beat_overflow,
            )
        elif any(line.strip() for line in narration_lines):
            narration_tracks = prepare_narration_tracks(
                narration_lines,
                base_plan["segment_windows"],
                work_dir=work_dir,
                voice=voice,
                max_speed=max_narration_speed,
                tts_fn=tts_fn,
            )

        if narration_tracks:
            ass_path = os.path.join(work_dir, "timelapse_subtitles.ass")
            write_timelapse_ass(
                ass_path,
                narration_tracks,
                width=TARGET_WIDTH,
                height=TARGET_HEIGHT,
                max_chars=subtitle_max_chars,
                subtitle_pos_ratio=effective_sub_ratio,
            )

        plan = build_filter_complex(
            infos,
            crossfade_sec=crossfade_sec,
            loop=loop,
            loop_fade_sec=loop_fade_sec,
            loop_mode=loop_mode,
            max_duration_sec=max_duration_sec,
            narration_tracks=narration_tracks,
            ass_path=ass_path,
            duck_db=duck_db,
            punch_scale=effective_punch_scale,
        )

        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        ffmpeg_bin = find_ffmpeg()
        cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error"]
        for p in clips:
            cmd += ["-i", p]
        for tr in narration_tracks:
            cmd += ["-i", tr["audio_path"]]
        cmd += [
            "-filter_complex",
            plan["filter_complex"],
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-t",
            f"{max_duration_sec:.2f}",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            str(TARGET_AUDIO_RATE),
            "-ac",
            "2",
            output_path,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg 합치기 실패: {proc.stderr[-600:]}")

    out_info = probe_media(output_path)
    previews = []
    if preview_dir:
        previews = extract_preview_frames(output_path, preview_dir, narration_tracks=narration_tracks)

    engines = sorted({tr["engine"] for tr in narration_tracks})
    voices = sorted({tr["voice"] for tr in narration_tracks})
    narr_summary = [
        {k: v for k, v in tr.items() if k != "audio_path"}
        for tr in narration_tracks
    ]
    beat_metrics = compute_beat_metrics(narration_tracks, out_info["duration"]) if narration_tracks else None

    return {
        "output": output_path,
        "width": out_info["width"],
        "height": out_info["height"],
        "duration_sec": round(out_info["duration"], 2),
        "has_audio": out_info["has_audio"],
        "clip_count": len(clips),
        "crossfade_sec": plan["crossfade_sec"],
        "loop": bool(loop),
        "loop_mode": plan["loop_mode"],
        "loop_fade_sec": plan["loop_fade_sec"],
        "speed_factor": plan["speed_factor"],
        "narration_mode": "beats" if use_beats else ("narration" if narration_tracks else "none"),
        "has_narration": bool(narration_tracks),
        "has_subtitles": bool(ass_path),
        "subtitle_pos_ratio": effective_sub_ratio,
        "punch_scale": effective_punch_scale if use_beats else 1.0,
        "has_punch_cuts": bool(plan.get("has_punch_cuts")),
        "callout_count": int(plan.get("callout_count", 0)),
        "duck_db": float(duck_db) if narration_tracks else None,
        "tts_engines": engines,
        "tts_voices": voices,
        "narration_segments": narr_summary,
        "beat_metrics": beat_metrics,
        "previews": previews,
    }


def verify_showit_channel():
    """업로드 전 ShowIt(@ShowIt-p3f) 채널 토큰 검증 (토큰 없으면 dry-run 안내만 남기고 통과)."""
    if not youtube_upload.has_credentials(SHOWIT_ENV_PREFIX):
        print(
            f"[DRY-RUN] {SHOWIT_ENV_PREFIX}REFRESH_TOKEN 등 ShowIt({SHOWIT_CHANNEL_HANDLE}) 채널 인증 토큰이 없어 "
            "채널 확인을 건너뜁니다(자동 dry-run)."
        )
        return {
            "checked": False,
            "reason": "missing_showit_credentials",
            "targetChannelHandle": SHOWIT_CHANNEL_HANDLE,
            "targetChannelId": SHOWIT_CHANNEL_ID,
        }
    info = youtube_upload.verify_channel(
        env_prefix=SHOWIT_ENV_PREFIX,
        expected_channel_id=SHOWIT_CHANNEL_ID,
        expected_handle=SHOWIT_CHANNEL_HANDLE,
    )
    return {
        "checked": True,
        "channel": info,
        "targetChannelHandle": SHOWIT_CHANNEL_HANDLE,
        "targetChannelId": SHOWIT_CHANNEL_ID,
    }


def upload_to_showit(video_path, job, dry_run=False):
    """ShowIt(@ShowIt-p3f) 채널에 비공개(private) + AI 표시로 업로드. 토큰이 없으면 자동 dry-run."""
    title = job["title"][:100]
    description = build_description(job)
    tags = extract_tags(job)
    category_id = job.get("category_id") or DEFAULT_CATEGORY_ID
    meta = youtube_upload.build_meta(
        title,
        description,
        privacy="private",
        tags=tags,
        category_id=category_id,
        contains_synthetic_media=True,
    )

    env_dry = os.environ.get("DRY_RUN", "").strip().lower() in ("1", "yes", "true")
    has_creds = youtube_upload.has_credentials(SHOWIT_ENV_PREFIX)
    if dry_run or env_dry or not has_creds:
        reason = "dry_run_requested" if (dry_run or env_dry) else "missing_showit_credentials"
        if reason == "missing_showit_credentials":
            print(
                f"[DRY-RUN] {SHOWIT_ENV_PREFIX}REFRESH_TOKEN 등 ShowIt({SHOWIT_CHANNEL_HANDLE}) 채널 인증 토큰이 없어 "
                "업로드를 건너뜁니다. (대표님 설정 안내: docs/showit-timelapse-setup.md)"
            )
        else:
            print(f"[DRY-RUN] ShowIt({SHOWIT_CHANNEL_HANDLE}) 업로드 생략")
        return {
            "dryRun": True,
            "reason": reason,
            "targetChannelHandle": SHOWIT_CHANNEL_HANDLE,
            "targetChannelId": SHOWIT_CHANNEL_ID,
            "meta": meta,
        }

    # 공개 금지: 항상 privacy="private", approved 미전달, 업로드 전 ShowIt 채널 엄격 검증
    res = youtube_upload.upload(
        video_path,
        title,
        description,
        privacy="private",
        tags=tags,
        category_id=category_id,
        contains_synthetic_media=True,
        env_prefix=SHOWIT_ENV_PREFIX,
        expected_channel_id=SHOWIT_CHANNEL_ID,
        expected_handle=SHOWIT_CHANNEL_HANDLE,
        strict_channel_check=True,
    )
    res["dryRun"] = False
    res["targetChannelHandle"] = SHOWIT_CHANNEL_HANDLE
    res["targetChannelId"] = SHOWIT_CHANNEL_ID
    return res


def process_folder(
    input_dir,
    output_path=None,
    job_path=None,
    dry_run=False,
    crossfade_override=None,
    voice_override=None,
    preview_dir=None,
    tts_fn=None,
):
    """폴더 1개를 읽어 합치기(+영어 내레이션·자막) + ShowIt 비공개 업로드(또는 dry-run)까지 수행."""
    clips = discover_clips(input_dir)
    job = load_job(input_dir, job_path=job_path)
    crossfade = job["crossfade_sec"] if crossfade_override is None else float(crossfade_override)
    if crossfade < 0.0 or crossfade > MAX_CROSSFADE_SEC:
        raise ValueError(f"crossfade는 0.0~{MAX_CROSSFADE_SEC}초 범위여야 합니다: {crossfade}")

    if not output_path:
        safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", job["id"]).strip("_") or "timelapse"
        output_path = os.path.join(input_dir, f"timelapse_{safe_id}.mp4")

    render_res = merge_clips(
        clips,
        output_path,
        crossfade_sec=crossfade,
        loop=job["loop"],
        loop_fade_sec=job["loop_fade_sec"],
        loop_mode=job["loop_mode"],
        max_duration_sec=job["max_duration_sec"],
        narration=job.get("narration"),
        beats=job.get("beats"),
        voice=voice_override or job.get("voice") or DEFAULT_TTS_VOICE,
        duck_db=job.get("duck_db", DEFAULT_DUCK_DB),
        max_narration_speed=job.get("max_narration_speed", MAX_NARRATION_SPEED),
        subtitle_max_chars=job.get("subtitle_max_chars", SUBTITLE_MAX_CHARS),
        subtitle_pos_ratio=job.get("subtitle_pos_ratio"),
        punch_scale=job.get("punch_scale", DEFAULT_PUNCH_SCALE),
        beat_gap_max_sec=job.get("beat_gap_max_sec", DEFAULT_BEAT_GAP_MAX_SEC),
        tts_fn=tts_fn,
        preview_dir=preview_dir,
    )
    upload_res = upload_to_showit(output_path, job, dry_run=dry_run)
    return {"job": {"id": job["id"], "title": job["title"]}, "render": render_res, "upload": upload_res}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="8초 9:16 타임랩스 클립 7개(clip_0~6.mp4)를 영어 내레이션·자막 포함 1080x1920 루프 쇼츠로 합치고 ShowIt 채널에 비공개 업로드합니다."
    )
    parser.add_argument("input_dir", nargs="?", help="clip_0.mp4~clip_6.mp4와 job.json이 들어 있는 폴더 경로")
    parser.add_argument("-o", "--output", help="출력 MP4 파일 경로 (기본: <input_dir>/timelapse_<id>.mp4)")
    parser.add_argument("--job", help="job JSON 파일 경로 (기본: <input_dir>/job.json 또는 유일한 *.json)")
    parser.add_argument("--crossfade", type=float, default=None, help="클립 이음새 크로스페이드 길이(0.0~0.2초)")
    parser.add_argument("--voice", default=None, help=f"영어 TTS 음성 이름 (기본: {DEFAULT_TTS_VOICE})")
    parser.add_argument("--preview-dir", default=None, help="검수용 미리보기 캡처 3장을 저장할 폴더 경로")
    parser.add_argument("--dry-run", action="store_true", help="영상을 합치기만 하고 업로드는 실행하지 않음")
    parser.add_argument(
        "--verify-showit-channel",
        action="store_true",
        help="업로드 없이 SHOWIT_YT_REFRESH_TOKEN으로 channels.list(mine=true)를 호출해 ShowIt(@ShowIt-p3f) 채널인지 검증",
    )
    args = parser.parse_args(argv)

    if args.verify_showit_channel:
        check_res = verify_showit_channel()
        print("SHOWIT_CHANNEL_CHECK " + json.dumps(check_res, ensure_ascii=False))
        return check_res

    if not args.input_dir:
        parser.error("input_dir 인자가 필요합니다 (또는 --verify-showit-channel 사용).")

    try:
        result = process_folder(
            args.input_dir,
            output_path=args.output,
            job_path=args.job,
            dry_run=args.dry_run,
            crossfade_override=args.crossfade,
            voice_override=args.voice,
            preview_dir=args.preview_dir,
        )
    except BeatOverflowError as exc:
        print("BEAT_OVERFLOW_REPORT " + json.dumps(exc.metrics, ensure_ascii=False))
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(2)
    print("TIMELAPSE_RESULT " + json.dumps(result, ensure_ascii=False))
    return result


if __name__ == "__main__":
    main()
