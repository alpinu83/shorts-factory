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
  7) 기존 youtube_upload.py를 재사용해 ShowIt(@showit.gmcorp) 채널에 비공개(private) + AI 표시(containsSyntheticMedia=true)로 업로드.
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
DEFAULT_TTS_RATE = "+0%"
MIN_TTS_RATE_PCT = -30
MAX_TTS_RATE_PCT = 30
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
DEFAULT_ZOOM_TIERS = (1.00, 1.18, 1.30)
DEFAULT_ANCHOR_Y_TIERS = (0.50, 0.58, 0.66)
MIN_ANCHOR_Y = 0.20
MAX_ANCHOR_Y = 0.85
MAX_MOTION_RATE_PER_SEC = 0.12
MOTION_TYPES = ("push_in", "pull_out", "pan_left", "pan_right", "hold")
DEFAULT_PAN_RATE_PER_SEC = 0.04
MIN_PAN_SCALE = 1.12

DEFAULT_OPENING = "ground"
OPENING_MODES = ("ground", "preview_end")
OPENING_PREVIEW_SEC = 1.0
VARIETY_WARN_THRESHOLD = 2

DEFAULT_SUBTITLE_MAX_CHUNK_SEC = 2.0
MIN_SUBTITLE_MAX_CHUNK_SEC = 0.8
MAX_SUBTITLE_MAX_CHUNK_SEC = 10.0

MAX_BEAT_GAP_SEC = 0.40
DEFAULT_BEAT_GAP_MAX_SEC = 0.40
MIN_BEAT_GAP_SEC = 0.08
BEAT_EDGE_PAD_SEC = 0.05
DEFAULT_TAIL_SILENCE_MAX_SEC = 1.15
MIN_TAIL_SILENCE_MAX_SEC = 0.10
MAX_TAIL_SILENCE_MAX_SEC = 2.00
MAX_CLIP_TIMELAPSE_SPEED = 1.45
DEFAULT_DIAGRAM_DURATION_SEC = 3.0
DEFAULT_DIAGRAM_BG_ALPHA = 212
DEFAULT_OVERLAY_LAYOUT = "full"
OVERLAY_LAYOUTS = ("full", "inset", "split", "reveal_end")
DEFAULT_INSET_POSITION = "top_right"
INSET_POSITIONS = ("top_right", "top_left", "mid_left")
DEFAULT_SPLIT_AXIS = "vertical"
SPLIT_AXES = ("vertical", "horizontal")
INSET_WIDTH_RATIO = 0.42
REVEAL_END_SLIDE_SEC = 0.45
DIAGRAM_LABEL_FONT_SIZE = 34
DIAGRAM_LABELS = ("GAP", "STEEL LEGS", "BEDROCK", "ICE CLIFF")
DIAGRAM_VARIANT_ARCTIC = "arctic_air_gap"
DIAGRAM_VARIANT_WINDCATCHER = "desert_windcatcher"
DIAGRAM_VARIANT_AIRFORM_DOME = "airform_dome"
DIAGRAM_VARIANT_LAVA_BARRIER = "lava_barrier"
DIAGRAM_VARIANTS = (
    DIAGRAM_VARIANT_ARCTIC,
    DIAGRAM_VARIANT_WINDCATCHER,
    DIAGRAM_VARIANT_AIRFORM_DOME,
    DIAGRAM_VARIANT_LAVA_BARRIER,
)
DIAGRAM_LABELS_BY_VARIANT = {
    DIAGRAM_VARIANT_ARCTIC: DIAGRAM_LABELS,
    DIAGRAM_VARIANT_WINDCATCHER: ("WIND", "EARTH", "SHADE", "AIRFLOW"),
    DIAGRAM_VARIANT_AIRFORM_DOME: ("FABRIC", "FOAM", "STEEL", "CONCRETE"),
    DIAGRAM_VARIANT_LAVA_BARRIER: ("LAVA", "BARRIER", "ASH", "ROOF"),
}

DEFAULT_CALLOUT_X_RATIO = 0.44
DEFAULT_CALLOUT_Y_RATIO = 0.28  # 위쪽 하늘 자리(자막 0.18과 겹치지 않는 25~32% 구간)
DEFAULT_CALLOUT_TARGET_Y_RATIO = 0.56  # 가리키는 대상까지 내려가는 얇은 지시선 끝 높이
DEFAULT_CALLOUT_DURATION_SEC = 1.80
MIN_CALLOUT_DURATION_SEC = 0.50
MAX_CALLOUT_DURATION_SEC = 4.00
CALLOUT_FONT_SIZE = 34
LABEL_BOX_FILL_RGBA = (10, 22, 40, 236)
LABEL_BOX_BORDER_RGBA = (248, 252, 255, 245)
LABEL_BOX_FILL_FFMPEG = "0x0A1628@0.92"
LABEL_BOX_BORDER_FFMPEG = "white@0.95"


class BeatOverflowError(RuntimeError):
    """비트 내레이션이 최대 배속(1.15배)으로도 클립 길이를 넘길 때 발생(음성 자르지 않음)."""

    def __init__(self, message, overflow_beats=None, tracks=None, metrics=None):
        super().__init__(message)
        self.overflow_beats = overflow_beats or []
        self.tracks = tracks or []
        self.metrics = metrics or {}

SHOWIT_CHANNEL_HANDLE = "@showit.gmcorp"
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


def normalize_tts_rate(raw):
    """edge-tts 말 속도(tts_rate: '-8%', '+0%' 또는 배율 0.92 등) 검증 및 정규화."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        mult = float(raw)
        if mult < 0.70 or mult > 1.30:
            raise ValueError(f"tts_rate 배율은 0.70~1.30 범위여야 합니다: {mult}")
        pct = int(round((mult - 1.0) * 100.0))
        return f"{pct:+d}%"
    text = str(raw).strip()
    if not text:
        return None
    m = re.fullmatch(r"([+-]?\d+)%", text)
    if not m:
        raise ValueError(f"tts_rate는 '-8%' 형식의 퍼센트 문자열 또는 0.70~1.30 배율이어야 합니다: {raw!r}")
    pct = int(m.group(1))
    if pct < MIN_TTS_RATE_PCT or pct > MAX_TTS_RATE_PCT:
        raise ValueError(f"tts_rate는 {MIN_TTS_RATE_PCT:+d}%~{MAX_TTS_RATE_PCT:+d}% 범위여야 합니다: {raw!r}")
    return f"{pct:+d}%"


def tts_rate_to_multiplier(rate):
    """'-8%' 같은 edge-tts rate 문자열을 배율(0.92 등)로 변환."""
    norm = normalize_tts_rate(rate)
    if not norm:
        return 1.0
    return round(1.0 + int(norm[:-1]) / 100.0, 4)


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


def normalize_motion(raw, beat_idx=0):
    """사건 비트용 카메라 움직임(push_in/pull_out/pan_left/pan_right/hold) 설정 검증 및 정규화."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"beats[{beat_idx}].motion은 null 또는 객체(dict)여야 합니다.")
    mtype = str(raw.get("type") or "none").strip().lower()
    if mtype in ("", "none", "static"):
        return None
    if mtype not in MOTION_TYPES:
        raise ValueError(
            f"beats[{beat_idx}].motion.type은 {', '.join(MOTION_TYPES)}, 'none' 중 하나여야 합니다: {mtype!r}"
        )
    if mtype == "hold":
        if raw.get("rate_per_sec") is not None:
            rate_val = float(raw["rate_per_sec"])
            if abs(rate_val) > 1e-6:
                raise ValueError(
                    f"beats[{beat_idx}].motion.type='hold'는 rate_per_sec가 0이어야 합니다: {rate_val}"
                )
        return {"type": "hold", "rate_per_sec": 0.0}
    if mtype in ("pan_left", "pan_right"):
        default_rate = DEFAULT_PAN_RATE_PER_SEC
    else:
        default_rate = 0.06 if mtype == "push_in" else 0.03
    rate = float(raw.get("rate_per_sec", default_rate))
    if rate <= 0.0 or rate > MAX_MOTION_RATE_PER_SEC:
        raise ValueError(
            f"beats[{beat_idx}].motion.rate_per_sec는 0 초과 {MAX_MOTION_RATE_PER_SEC} 이하여야 합니다: {rate}"
        )
    return {"type": mtype, "rate_per_sec": round(rate, 4)}


def normalize_source_name(raw, beat_idx=0):
    """비트 화면 교체용 source 이름('clip_N', 'alt_low' 등) 검증 및 정규화."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if "/" in text or "\\" in text or ".." in text:
        raise ValueError(f"beats[{beat_idx}].source 경로에 허용되지 않는 문자가 있습니다: {raw!r}")
    if text.lower().endswith(".mp4"):
        text = text[:-4]
    if not re.fullmatch(r"[A-Za-z0-9._-]+", text):
        raise ValueError(f"beats[{beat_idx}].source 이름이 잘못되었습니다: {raw!r}")
    return text


def normalize_overlays(raw, beat_count=0):
    """단면 도해 등 코드 생성 오버레이 목록 검증 및 정규화 (layout: full/inset/split/reveal_end)."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("overlays는 오버레이 객체 리스트(배열)여야 합니다.")
    out = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"overlays[{idx}]는 객체(dict)여야 합니다.")
        otype = str(item.get("type") or "cross_section").strip().lower()
        if otype not in ("cross_section",):
            raise ValueError(f"overlays[{idx}].type이 지원되지 않습니다: {otype!r}")
        layout = str(item.get("layout") or DEFAULT_OVERLAY_LAYOUT).strip().lower()
        if layout not in OVERLAY_LAYOUTS:
            raise ValueError(
                f"overlays[{idx}].layout은 {', '.join(OVERLAY_LAYOUTS)} 중 하나여야 합니다: {layout!r}"
            )
        position = str(item.get("position") or DEFAULT_INSET_POSITION).strip().lower()
        if position not in INSET_POSITIONS:
            raise ValueError(
                f"overlays[{idx}].position은 {', '.join(INSET_POSITIONS)} 중 하나여야 합니다: {position!r}"
            )
        raw_axis = str(item.get("split_axis") or item.get("direction") or DEFAULT_SPLIT_AXIS).strip().lower()
        axis_aliases = {"top_bottom": "vertical", "left_right": "horizontal"}
        split_axis = axis_aliases.get(raw_axis, raw_axis)
        if split_axis not in SPLIT_AXES:
            raise ValueError(
                f"overlays[{idx}].split_axis는 {', '.join(SPLIT_AXES)} 중 하나여야 합니다: {raw_axis!r}"
            )
        oid = str(item.get("id") or f"{otype}_{idx + 1}").strip()
        start_beat = item.get("start_beat")
        end_beat = item.get("end_beat", start_beat)
        if layout == "reveal_end" and start_beat is None:
            start_beat = None
            end_beat = None
        else:
            if isinstance(start_beat, bool) or not isinstance(start_beat, int):
                raise ValueError(f"overlays[{idx}].start_beat는 정수여야 합니다: {start_beat!r}")
            if isinstance(end_beat, bool) or not isinstance(end_beat, int):
                raise ValueError(f"overlays[{idx}].end_beat는 정수여야 합니다: {end_beat!r}")
            if beat_count > 0 and (start_beat < 0 or end_beat >= beat_count or end_beat < start_beat):
                raise ValueError(
                    f"overlays[{idx}] beat 범위({start_beat}~{end_beat})가 beats 수({beat_count})를 벗어났습니다."
                )
        dur = float(item.get("duration_sec", DEFAULT_DIAGRAM_DURATION_SEC))
        if dur < 0.5 or dur > 10.0:
            raise ValueError(f"overlays[{idx}].duration_sec는 0.5~10.0초 범위여야 합니다: {dur}")
        bg_alpha = int(item.get("bg_alpha", DEFAULT_DIAGRAM_BG_ALPHA))
        if bg_alpha < 100 or bg_alpha > 250:
            raise ValueError(f"overlays[{idx}].bg_alpha는 100~250 범위여야 합니다: {bg_alpha}")
        variant = str(item.get("variant") or DIAGRAM_VARIANT_ARCTIC).strip().lower()
        if variant not in DIAGRAM_VARIANTS:
            raise ValueError(
                f"overlays[{idx}].variant는 {', '.join(DIAGRAM_VARIANTS)} 중 하나여야 합니다: {variant!r}"
            )
        raw_labels = item.get("labels")
        if raw_labels is not None:
            if not isinstance(raw_labels, list) or len(raw_labels) != 4:
                raise ValueError(f"overlays[{idx}].labels는 4개 문자열 리스트여야 합니다: {raw_labels!r}")
            norm_labels = []
            for li, lval in enumerate(raw_labels):
                ltxt = " ".join(str(lval or "").split()).upper()
                if not ltxt:
                    raise ValueError(f"overlays[{idx}].labels[{li}]가 비어 있습니다.")
                norm_labels.append(ltxt)
        else:
            norm_labels = list(DIAGRAM_LABELS_BY_VARIANT[variant])
        out.append(
            {
                "id": oid,
                "type": otype,
                "layout": layout,
                "position": position,
                "split_axis": split_axis,
                "variant": variant,
                "labels": norm_labels,
                "start_beat": start_beat,
                "end_beat": end_beat,
                "duration_sec": round(dur, 3),
                "bg_alpha": bg_alpha,
            }
        )
    return out


def normalize_beats(raw, clip_count=CLIP_COUNT):
    """편 정보 JSON의 beats 배열([{clip, text, callout, scale, anchor_y, motion, source, source_start}]) 검증 및 정규화."""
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
        scale_val = None
        if item.get("scale") is not None:
            scale_val = round(float(item["scale"]), 4)
            if scale_val < MIN_PUNCH_SCALE or scale_val > MAX_PUNCH_SCALE:
                raise ValueError(
                    f"beats[{idx}].scale은 {MIN_PUNCH_SCALE}~{MAX_PUNCH_SCALE} 범위여야 합니다(720p 화질 상한 1.30): {scale_val}"
                )

        anchor_y = None
        if item.get("anchor_y") is not None:
            anchor_y = round(float(item["anchor_y"]), 4)
            if anchor_y < MIN_ANCHOR_Y or anchor_y > MAX_ANCHOR_Y:
                raise ValueError(
                    f"beats[{idx}].anchor_y는 {MIN_ANCHOR_Y}~{MAX_ANCHOR_Y} 범위여야 합니다: {anchor_y}"
                )

        motion = normalize_motion(item.get("motion"), beat_idx=idx)
        source = normalize_source_name(item.get("source"), beat_idx=idx)
        source_start = None
        if item.get("source_start") is not None:
            source_start = round(float(item["source_start"]), 3)
            if source_start < 0.0:
                raise ValueError(f"beats[{idx}].source_start는 0 이상이어야 합니다: {source_start}")

        entry = {
            "beat_index": idx,
            "clip": clip_raw,
            "text": text,
            "callout": callout,
            "scale": scale_val,
            "anchor_y": anchor_y,
            "motion": motion,
            "source": source,
            "source_start": source_start,
        }
        if item.get("role") is not None:
            entry["role"] = str(item["role"]).strip()
        beats.append(entry)
    return beats


def assign_beat_framing(
    norm_beats,
    punch_scale=DEFAULT_PUNCH_SCALE,
    zoom_tiers=None,
    anchor_y_tiers=None,
):
    """비트별 (scale, anchor_y, motion) 배치 확정.

    - zoom_tiers가 지정되었거나 비트에 개별 scale/anchor_y가 있으면 3단계(기본 1.00/1.18/1.30 + 50/58/66%) 모드로 동작하며
      연속된 두 비트가 같은 배율 단계를 쓰지 못하도록 엄격 검증.
    - 그 외(레거시 2단계 모드)는 1.0 ↔ punch_scale(가운데 아래쪽 기준) 하위 호환 유지.
    """
    has_v2_framing = bool(zoom_tiers) or any(
        b.get("scale") is not None or b.get("anchor_y") is not None for b in norm_beats
    )
    if not has_v2_framing:
        out = []
        for b in norm_beats:
            bi = b["beat_index"]
            sc = 1.0 if (bi % 2 == 0) else float(punch_scale)
            out.append({"scale": round(sc, 4), "anchor_y": None, "motion": b.get("motion")})
        return out

    tiers = [round(float(x), 4) for x in (zoom_tiers or DEFAULT_ZOOM_TIERS)]
    if len(tiers) < 2:
        raise ValueError("zoom_tiers는 최소 2개 이상의 배율 단계를 포함해야 합니다.")
    for sc in tiers:
        if sc < MIN_PUNCH_SCALE or sc > MAX_PUNCH_SCALE:
            raise ValueError(f"zoom_tiers 배율은 {MIN_PUNCH_SCALE}~{MAX_PUNCH_SCALE} 범위여야 합니다: {sc}")
    anchors = [round(float(x), 4) for x in (anchor_y_tiers or DEFAULT_ANCHOR_Y_TIERS)]
    for ay in anchors:
        if ay < MIN_ANCHOR_Y or ay > MAX_ANCHOR_Y:
            raise ValueError(f"anchor_y_tiers 값은 {MIN_ANCHOR_Y}~{MAX_ANCHOR_Y} 범위여야 합니다: {ay}")

    out = []
    prev_scale = None
    for idx, b in enumerate(norm_beats):
        if b.get("scale") is not None:
            sc = round(float(b["scale"]), 4)
            if prev_scale is not None and abs(sc - prev_scale) < 1e-3:
                raise ValueError(
                    f"beats[{idx}]와 beats[{idx - 1}]의 확대 배율({sc})이 연속으로 같습니다(같은 단계 연속 금지)."
                )
        else:
            cand = tiers[idx % len(tiers)]
            if prev_scale is not None and abs(cand - prev_scale) < 1e-3:
                cand = tiers[(idx + 1) % len(tiers)]
            sc = cand

        if b.get("anchor_y") is not None:
            ay = round(float(b["anchor_y"]), 4)
        elif sc <= 1.0 + 1e-4:
            ay = anchors[0]
        else:
            ay = anchors[idx % len(anchors)]

        out.append({"scale": sc, "anchor_y": ay, "motion": b.get("motion")})
        prev_scale = sc
    return out


def discover_extra_sources(input_dir, norm_beats, clip_count=CLIP_COUNT):
    """beats[].source에 지정된 대체 클립(alt_low.mp4 또는 다른 슬롯 clip_N.mp4)을 별도 입력으로 검증·수집."""
    seen = set()
    extras = []
    for b in norm_beats or []:
        src = b.get("source")
        if not src:
            continue
        default_slot = f"clip_{b['clip']}"
        if src == default_slot and b.get("source_start") is None:
            continue
        if src in seen:
            continue
        seen.add(src)
        path = os.path.join(input_dir, f"{src}.mp4")
        if not os.path.isfile(path):
            raise FileNotFoundError(
                f"beats[{b['beat_index']}].source={src!r}에 해당하는 클립 파일이 없습니다: {path}"
            )
        extras.append({"name": src, "path": path})
    return extras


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

    opening = str(raw.get("opening") or DEFAULT_OPENING).strip().lower()
    if opening not in OPENING_MODES:
        raise ValueError(f"opening은 {', '.join(OPENING_MODES)} 중 하나여야 합니다: {opening!r}")

    prev_episode = normalize_prev_episode(raw.get("prev_episode"))

    narration = normalize_narration(raw.get("narration"))
    beats = normalize_beats(raw.get("beats"))
    overlays = normalize_overlays(raw.get("overlays"), beat_count=len(beats))
    voice = str(raw.get("voice") or os.environ.get("TIMELAPSE_TTS_VOICE") or DEFAULT_TTS_VOICE).strip()
    tts_rate = normalize_tts_rate(raw.get("tts_rate"))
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

    subtitle_max_chunk_sec = None
    if raw.get("subtitle_max_chunk_sec") is not None:
        subtitle_max_chunk_sec = float(raw["subtitle_max_chunk_sec"])
        if subtitle_max_chunk_sec < MIN_SUBTITLE_MAX_CHUNK_SEC or subtitle_max_chunk_sec > MAX_SUBTITLE_MAX_CHUNK_SEC:
            raise ValueError(
                f"subtitle_max_chunk_sec는 {MIN_SUBTITLE_MAX_CHUNK_SEC}~{MAX_SUBTITLE_MAX_CHUNK_SEC}초 범위여야 합니다: "
                f"{subtitle_max_chunk_sec}"
            )

    punch_scale = float(raw.get("punch_scale", DEFAULT_PUNCH_SCALE))
    if punch_scale < MIN_PUNCH_SCALE or punch_scale > MAX_PUNCH_SCALE:
        raise ValueError(
            f"punch_scale은 {MIN_PUNCH_SCALE}~{MAX_PUNCH_SCALE} 범위여야 합니다: {punch_scale}"
        )

    zoom_tiers = None
    if raw.get("zoom_tiers") is not None:
        if not isinstance(raw["zoom_tiers"], list) or len(raw["zoom_tiers"]) < 2:
            raise ValueError("zoom_tiers는 2개 이상의 배율 숫자 리스트여야 합니다.")
        zoom_tiers = [round(float(x), 4) for x in raw["zoom_tiers"]]
        for sc in zoom_tiers:
            if sc < MIN_PUNCH_SCALE or sc > MAX_PUNCH_SCALE:
                raise ValueError(f"zoom_tiers 배율은 {MIN_PUNCH_SCALE}~{MAX_PUNCH_SCALE} 범위여야 합니다: {sc}")

    anchor_y_tiers = None
    if raw.get("anchor_y_tiers") is not None:
        if not isinstance(raw["anchor_y_tiers"], list) or not raw["anchor_y_tiers"]:
            raise ValueError("anchor_y_tiers는 비어 있지 않은 기준점 비율 리스트여야 합니다.")
        anchor_y_tiers = [round(float(x), 4) for x in raw["anchor_y_tiers"]]
        for ay in anchor_y_tiers:
            if ay < MIN_ANCHOR_Y or ay > MAX_ANCHOR_Y:
                raise ValueError(f"anchor_y_tiers 값은 {MIN_ANCHOR_Y}~{MAX_ANCHOR_Y} 범위여야 합니다: {ay}")

    if beats:
        # 연속 동일 단계 금지 등 사전 검증
        assign_beat_framing(
            beats,
            punch_scale=punch_scale,
            zoom_tiers=zoom_tiers,
            anchor_y_tiers=anchor_y_tiers,
        )

    raw_gap_max = raw.get("beat_gap_max_sec", raw.get("gap_max_sec", DEFAULT_BEAT_GAP_MAX_SEC))
    beat_gap_max_sec = float(raw_gap_max)
    if beat_gap_max_sec < 0.0 or beat_gap_max_sec > MAX_BEAT_GAP_SEC:
        raise ValueError(f"beat_gap_max_sec는 0.0~{MAX_BEAT_GAP_SEC}초 범위여야 합니다: {beat_gap_max_sec}")

    clip_boundary_gap_max_sec = None
    if raw.get("clip_boundary_gap_max_sec") is not None:
        clip_boundary_gap_max_sec = float(raw["clip_boundary_gap_max_sec"])
        if clip_boundary_gap_max_sec < 0.10 or clip_boundary_gap_max_sec > 2.0:
            raise ValueError(
                f"clip_boundary_gap_max_sec는 0.10~2.0초 범위여야 합니다: {clip_boundary_gap_max_sec}"
            )

    tail_silence_max_sec = None
    if raw.get("tail_silence_max_sec") is not None:
        tail_silence_max_sec = float(raw["tail_silence_max_sec"])
        if tail_silence_max_sec < MIN_TAIL_SILENCE_MAX_SEC or tail_silence_max_sec > MAX_TAIL_SILENCE_MAX_SEC:
            raise ValueError(
                f"tail_silence_max_sec는 {MIN_TAIL_SILENCE_MAX_SEC:.2f}~{MAX_TAIL_SILENCE_MAX_SEC:.2f}초 "
                f"범위여야 합니다: {tail_silence_max_sec}"
            )

    return {
        "id": str(raw.get("id") or os.path.splitext(os.path.basename(path))[0]).strip(),
        "title": title,
        "description": str(raw.get("description") or "").strip(),
        "hashtags": normalize_hashtags(raw.get("hashtags")),
        "narration": narration,
        "beats": beats,
        "overlays": overlays,
        "sound_cues": list(raw.get("sound_cues")) if isinstance(raw.get("sound_cues"), list) else [],
        "voice": voice,
        "tts_rate": tts_rate,
        "duck_db": duck_db,
        "max_narration_speed": max_narration_speed,
        "subtitle_max_chars": subtitle_max_chars,
        "subtitle_pos_ratio": subtitle_pos_ratio,
        "subtitle_max_chunk_sec": subtitle_max_chunk_sec,
        "punch_scale": punch_scale,
        "zoom_tiers": zoom_tiers,
        "anchor_y_tiers": anchor_y_tiers,
        "beat_gap_max_sec": beat_gap_max_sec,
        "clip_boundary_gap_max_sec": clip_boundary_gap_max_sec,
        "tail_silence_max_sec": tail_silence_max_sec,
        "loop": bool(raw.get("loop", True)),
        "opening": opening,
        "prev_episode": prev_episode,
        "crossfade_sec": crossfade,
        "loop_fade_sec": loop_fade,
        "loop_mode": loop_mode,
        "max_duration_sec": max_dur,
        "category_id": str(raw.get("category_id") or DEFAULT_CATEGORY_ID).strip(),
        "_job_path": path,
    }


_UNSET = object()


def normalize_prev_episode(raw):
    """job 최상위 prev_episode('ep002' 또는 'ep002.json') 검증 및 정규화."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"prev_episode는 문자열이어야 합니다: {type(raw).__name__}")
    text = raw.strip()
    if not text:
        return None
    if "/" in text or "\\" in text or ".." in text:
        raise ValueError(f"prev_episode 경로에 허용되지 않는 문자가 있습니다: {raw!r}")
    if text.lower().endswith(".json"):
        text = text[:-5]
    if not re.fullmatch(r"[A-Za-z0-9._-]+", text):
        raise ValueError(f"prev_episode 이름이 잘못되었습니다: {raw!r}")
    return text


def _natural_sort_key(text):
    """파일명 자연 정렬 키 (ep009.json < ep010.json)."""
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", str(text))]


def find_previous_episode_json(job_path, prev_episode=_UNSET):
    """같은 폴더의 타임랩스 job JSON 중 직전 편 JSON 경로를 찾아 반환(없으면 None).

    - prev_episode(예: 'ep002')가 지정되면 같은 폴더에서 해당 파일(<prev_episode>.json 또는 id 일치 파일)을 찾음.
    - prev_episode가 없을 때만 파일명 자연 정렬 기준 직전 편을 찾음.
    """
    if not job_path:
        return None
    abs_target = os.path.abspath(job_path)
    folder = os.path.dirname(abs_target)
    if not os.path.isdir(folder):
        return None

    if prev_episode is _UNSET:
        prev_episode = None
        if os.path.isfile(abs_target):
            try:
                with open(abs_target, encoding="utf-8") as f:
                    target_raw = json.load(f)
                if isinstance(target_raw, dict):
                    prev_episode = target_raw.get("prev_episode")
            except Exception:  # noqa: BLE001
                prev_episode = None

    norm_prev = normalize_prev_episode(prev_episode)
    if norm_prev:
        target_fname = f"{norm_prev}.json".lower()
        id_match = None
        for fname in sorted(os.listdir(folder), key=_natural_sort_key):
            if not fname.lower().endswith(".json"):
                continue
            full = os.path.abspath(os.path.join(folder, fname))
            if full == abs_target or not os.path.isfile(full):
                continue
            if fname.lower() == target_fname:
                return full
            if id_match is None:
                try:
                    with open(full, encoding="utf-8") as f:
                        data = json.load(f)
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(data, dict) and str(data.get("id") or "").strip().lower() == norm_prev.lower():
                    id_match = full
        return id_match

    candidates = []
    for fname in os.listdir(folder):
        if not fname.lower().endswith(".json"):
            continue
        full = os.path.abspath(os.path.join(folder, fname))
        if not os.path.isfile(full):
            continue
        if full == abs_target:
            candidates.append(full)
            continue
        try:
            with open(full, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(data, dict) and data.get("title") and (
            isinstance(data.get("beats"), list) or isinstance(data.get("narration"), list)
        ):
            candidates.append(full)

    candidates.sort(key=lambda p: _natural_sort_key(os.path.basename(p)))
    try:
        idx = candidates.index(abs_target)
    except ValueError:
        return None
    return candidates[idx - 1] if idx > 0 else None


def extract_variety_signature(job):
    """다양성 점검용 4개 연출 지표(도해 layout, 도해 시작 clip, 시점 클립 자리, opening) 추출."""
    beats = job.get("beats") or []
    overlays = job.get("overlays") or []

    overlay_layouts = tuple(
        str(ov.get("layout") or DEFAULT_OVERLAY_LAYOUT).strip().lower()
        for ov in overlays
    )

    overlay_start_clips = []
    max_clip = max((int(b["clip"]) for b in beats if isinstance(b.get("clip"), int)), default=CLIP_COUNT - 1)
    for ov in overlays:
        sb = ov.get("start_beat")
        if isinstance(sb, int) and 0 <= sb < len(beats):
            overlay_start_clips.append(int(beats[sb]["clip"]))
        elif str(ov.get("layout") or DEFAULT_OVERLAY_LAYOUT).strip().lower() == "reveal_end":
            overlay_start_clips.append(max_clip)
    overlay_start_clips_t = tuple(overlay_start_clips)

    source_positions = tuple(
        sorted(
            {
                int(b["clip"])
                for b in beats
                if b.get("source")
                and isinstance(b.get("clip"), int)
                and str(b.get("source")) != f"clip_{b['clip']}"
            }
        )
    )

    opening = str(job.get("opening") or DEFAULT_OPENING).strip().lower()
    return {
        "overlay_layout": overlay_layouts,
        "overlay_start_clip": overlay_start_clips_t,
        "source_positions": source_positions,
        "opening": opening,
    }


def check_episode_variety(job, prev_job=None, job_path=None):
    """직전 편 JSON과 비교해 도해 layout·시작 clip, 시점 클립(source) 자리, opening 중 2개 넘게 같으면 VARIETY WARN 반환(경고만)."""
    resolved_prev_path = None
    if prev_job is None:
        resolved_prev_path = find_previous_episode_json(
            job_path or job.get("_job_path"),
            prev_episode=job.get("prev_episode"),
        )
        if resolved_prev_path:
            try:
                prev_job = load_job(os.path.dirname(resolved_prev_path), job_path=resolved_prev_path)
            except Exception:  # noqa: BLE001
                prev_job = None

    if not prev_job:
        return {
            "checked": False,
            "warn": False,
            "match_count": 0,
            "matched_fields": [],
            "prev_id": None,
            "prev_path": None,
            "message": None,
        }

    cur_sig = extract_variety_signature(job)
    prev_sig = extract_variety_signature(prev_job)

    matched_fields = []
    if cur_sig["overlay_layout"] and cur_sig["overlay_layout"] == prev_sig["overlay_layout"]:
        matched_fields.append("overlay_layout")
    if cur_sig["overlay_start_clip"] and cur_sig["overlay_start_clip"] == prev_sig["overlay_start_clip"]:
        matched_fields.append("overlay_start_clip")
    if cur_sig["source_positions"] and cur_sig["source_positions"] == prev_sig["source_positions"]:
        matched_fields.append("source_positions")
    if cur_sig["opening"] == prev_sig["opening"]:
        matched_fields.append("opening")

    match_count = len(matched_fields)
    warn = match_count > VARIETY_WARN_THRESHOLD
    cur_id = str(job.get("id") or "current")
    prev_id = str(prev_job.get("id") or (os.path.basename(resolved_prev_path) if resolved_prev_path else "previous"))
    message = (
        f"VARIETY WARN: {cur_id} matches {prev_id} on {match_count}/4 checks "
        f"({', '.join(matched_fields)}) — consider varying overlay layout/clip, source positions, or opening."
        if warn
        else None
    )
    return {
        "checked": True,
        "warn": warn,
        "match_count": match_count,
        "matched_fields": matched_fields,
        "prev_id": prev_id,
        "prev_path": resolved_prev_path,
        "current": cur_sig,
        "previous": prev_sig,
        "message": message,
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


_SUBTITLE_PHRASE_STARTERS = frozenset(
    {
        "inside", "into", "under", "underneath", "instead", "before", "after",
        "through", "over", "without", "while", "where", "when", "because",
        "although", "until", "so", "but", "and", "or", "to", "for", "with", "from",
    }
)
_SUBTITLE_WEAK_ENDINGS = frozenset(
    {
        "a", "an", "the", "of", "in", "on", "at", "to", "for", "by", "from",
        "with", "as", "is", "are", "was", "were", "will", "would", "can",
        "could", "their", "its", "my", "our", "this", "that", "these", "those", "only",
    }
)


def split_subtitle_at_natural_break(
    text,
    duration_sec,
    max_chunk_sec=DEFAULT_SUBTITLE_MAX_CHUNK_SEC,
    max_chars=SUBTITLE_MAX_CHARS,
):
    """2초를 넘는 문장만 자연스러운 끊는 곳에서 자막을 2개(필요 시 재귀 분할)로 나눔. 내레이션 원문은 그대로 유지."""
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return []
    dur = float(duration_sec)
    cap = float(max_chunk_sec)
    words = cleaned.split(" ")
    if dur <= cap + 1e-3 or len(words) < 2:
        return [cleaned]

    best_k = None
    best_cost = None
    for k in range(1, len(words)):
        left = " ".join(words[:k])
        right = " ".join(words[k:])
        total = max(1, len(left) + len(right))
        t_left = dur * (len(left) / total)
        t_right = dur * (len(right) / total)

        cost = 0.0
        overflow = max(0.0, t_left - cap) + max(0.0, t_right - cap)
        if overflow > 0.0:
            cost += 1000.0 * overflow
        if left[-1] in ".?!":
            cost -= 60.0
        elif left[-1] in ",;:—":
            cost -= 35.0
        nxt_word = words[k].lower().strip(",.;:?!\"'()")
        prev_word = words[k - 1].lower().strip(",.;:?!\"'()")
        if nxt_word in _SUBTITLE_PHRASE_STARTERS:
            cost -= 22.0
        if prev_word in _SUBTITLE_WEAK_ENDINGS and left[-1] not in ",.;:?!":
            cost += 30.0
        if len(left) <= max_chars and len(right) <= max_chars:
            cost -= 18.0
        cost += 25.0 * abs((len(left) / total) - 0.5)

        if best_cost is None or cost < best_cost:
            best_cost = cost
            best_k = k

    left = " ".join(words[:best_k])
    right = " ".join(words[best_k:])
    total = max(1, len(left) + len(right))
    t_left = dur * (len(left) / total)
    t_right = dur * (len(right) / total)

    parts = []
    if t_left > cap + 0.05 and len(left.split(" ")) >= 2:
        parts.extend(split_subtitle_at_natural_break(left, t_left, max_chunk_sec=cap, max_chars=max_chars))
    else:
        parts.append(left)
    if t_right > cap + 0.05 and len(right.split(" ")) >= 2:
        parts.extend(split_subtitle_at_natural_break(right, t_right, max_chunk_sec=cap, max_chars=max_chars))
    else:
        parts.append(right)
    return parts


def _load_pil_font(size):
    """Pillow 도해 렌더링용 굵은 산세리프 폰트 로드(OS별 기본 폰트 자동 탐색)."""
    from PIL import ImageFont  # noqa: PLC0415

    fontfile = find_callout_fontfile()
    if fontfile:
        try:
            return ImageFont.truetype(fontfile, int(size))
        except Exception:  # noqa: BLE001
            pass
    return ImageFont.load_default()


def _segment_intersects_rect(x1, y1, x2, y2, rect):
    """선분 (x1,y1)-(x2,y2)가 사각형 (rx0, ry0, rx1, ry1)과 교차하는지(Liang-Barsky) 검사."""
    rx0, ry0, rx1, ry1 = rect
    dx = x2 - x1
    dy = y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in (
        (-dx, x1 - rx0),
        (dx, rx1 - x1),
        (-dy, y1 - ry0),
        (dy, ry1 - y1),
    ):
        if p == 0:
            if q < 0:
                return False
        else:
            r = q / float(p)
            if p < 0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def _render_desert_windcatcher_diagram(
    out_png,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
    bg_alpha=DEFAULT_DIAGRAM_BG_ALPHA,
    labels=None,
):
    """EP-002 사막 다짐흙 학교 + 바람탑(windcatcher) 9:16 단면 도해.

    바람탑 꼭대기 열린 구멍으로 들어온 바람이 방을 지나 반대쪽 작은 창으로 나가는 화살표,
    두꺼운 흙벽이 낮에 열을 머금는 표시, 넓은 지붕 그늘, 4개 한 단어 라벨(WIND·EARTH·SHADE·AIRFLOW)을 그린다.
    """
    from PIL import Image, ImageDraw  # noqa: PLC0415

    w = int(width)
    h = int(height)
    sx = w / 1080.0
    sy = h / 1920.0

    def px(x):
        return int(round(x * sx))

    def py(y):
        return int(round(y * sy))

    def pt(x, y):
        return (px(x), py(y))

    resolved_labels = [str(x).strip().upper() for x in (labels or DIAGRAM_LABELS_BY_VARIANT[DIAGRAM_VARIANT_WINDCATCHER])]
    if len(resolved_labels) != 4:
        resolved_labels = list(DIAGRAM_LABELS_BY_VARIANT[DIAGRAM_VARIANT_WINDCATCHER])
    lbl_wind, lbl_earth, lbl_shade, lbl_airflow = resolved_labels

    base = Image.new("RGBA", (w, h), (8, 16, 28, int(bg_alpha)))
    fill_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    line_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    label_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fdraw = ImageDraw.Draw(fill_layer, "RGBA")
    ldraw = ImageDraw.Draw(line_layer, "RGBA")
    tdraw = ImageDraw.Draw(label_layer, "RGBA")

    white = (248, 252, 255, 255)
    white_soft = (225, 238, 250, 175)
    grid_col = (190, 220, 245, 32)
    cyan_line = (115, 224, 255, 255)
    cool_room_fill = (115, 205, 245, 28)
    earth_bands = (
        (196, 132, 84, 92),
        (166, 98, 62, 96),
        (214, 162, 110, 82),
        (180, 114, 72, 92),
    )
    desert_fill = (188, 138, 88, 42)
    desert_hatch = (218, 172, 122, 76)
    stone_fill = (176, 188, 202, 110)
    roof_fill = (208, 172, 126, 86)
    shade_fill = (15, 28, 48, 112)
    sun_col = (255, 208, 92, 235)
    heat_glow = (255, 148, 56, 118)
    heat_line = (255, 178, 86, 242)

    label_font_px = max(32, py(DIAGRAM_LABEL_FONT_SIZE))
    label_font = _load_pil_font(label_font_px)
    box_h_px = max(56, py(58))
    pad_x_px = px(18)

    # 안전영역(위 자막 0~520, 오른쪽 12% >=950, 아래 20% >=1536) 안쪽 도해 캔버스: x=68..912, y=560..1480
    x0, y0, x1, y1 = 68, 560, 912, 1480

    # 주요 건축 단면 좌표 (1080x1920 기준)
    ground_y = 1316
    footing_bot_y = 1344
    soil_bot_y = 1364
    roof_top_y, roof_bot_y = 944, 978
    roof_x0, roof_x1 = 104, 650

    # 왼쪽 두꺼운 다짐흙 벽(열 저장 + 반대쪽 작은 깊은 창)
    wall_l_x0, wall_l_x1 = 192, 262  # 70px 두께(약 50cm 개념)
    win_y0, win_y1 = 1104, 1168      # 작고 깊은 반대쪽 창문

    # 오른쪽 바람탑(windcatcher) + 오른쪽 두꺼운 흙벽
    tower_l_x0, tower_l_x1 = 648, 684
    tower_r_x0, tower_r_x1 = 762, 814
    tower_cap_y0, tower_cap_y1 = 646, 668
    tower_open_y0, tower_open_y1 = 668, 760  # 꼭대기 열린 바람 구멍

    # 4개 라벨 배치 (어떤 선·화살표·구조물도 지나가지 않는 깨끗한 자리)
    label_specs = [
        (lbl_wind, 774, 598),
        (lbl_shade, 224, 814),
        (lbl_airflow, 466, 1052),
        (lbl_earth, 227, 1424),
    ]

    label_boxes = []
    padded_exclude_rects = []
    margin_px = px(12)
    for text, lx, ly in label_specs:
        cx, cy = pt(lx, ly)
        tb = tdraw.textbbox((cx, cy), text, font=label_font, anchor="mm")
        bw = max(px(124), (tb[2] - tb[0]) + 2 * pad_x_px)
        half_w = bw // 2
        half_h = box_h_px // 2
        rect = (cx - half_w, cy - half_h, cx + half_w, cy + half_h)
        label_boxes.append((text, cx, cy, rect))
        padded_exclude_rects.append(
            (rect[0] - margin_px, rect[1] - margin_px, rect[2] + margin_px, rect[3] + margin_px)
        )

    def _hits_any_label(ax, ay, bx, by):
        return any(_segment_intersects_rect(ax, ay, bx, by, r) for r in padded_exclude_rects)

    def _draw_striped_earth_rect(rx0, ry0, rx1, ry1, stripe_h=16):
        y_cur = ry0
        idx_s = 0
        while y_cur < ry1:
            y_nxt = min(ry1, y_cur + stripe_h)
            fdraw.rectangle([pt(rx0, y_cur), pt(rx1, y_nxt)], fill=earth_bands[idx_s % len(earth_bands)])
            if y_cur > ry0:
                ldraw.line([pt(rx0 + 2, y_cur), pt(rx1 - 2, y_cur)], fill=(235, 198, 160, 120), width=max(1, px(1)))
            y_cur = y_nxt
            idx_s += 1
        ldraw.rectangle([pt(rx0, ry0), pt(rx1, ry1)], outline=white, width=max(3, px(4)))

    # 0) 배경 격자(라벨 상자 뒤 회피) + 모서리 브래킷
    for gx in range(x0 + 60, x1, 60):
        a, b = pt(gx, y0 + 16), pt(gx, y1 - 16)
        if not _hits_any_label(a[0], a[1], b[0], b[1]):
            fdraw.line([a, b], fill=grid_col, width=1)
    for gy in range(y0 + 60, y1, 60):
        a, b = pt(x0 + 16, gy), pt(x1 - 16, gy)
        if not _hits_any_label(a[0], a[1], b[0], b[1]):
            fdraw.line([a, b], fill=grid_col, width=1)
    bracket = 26
    for bx, by, dx, dy in (
        (x0, y0, 1, 1),
        (x1, y0, -1, 1),
        (x0, y1, 1, -1),
        (x1, y1, -1, -1),
    ):
        ldraw.line([pt(bx, by), pt(bx + dx * bracket, by)], fill=white_soft, width=max(2, px(3)))
        ldraw.line([pt(bx, by), pt(bx, by + dy * bracket)], fill=white_soft, width=max(2, px(3)))

    # 1) 사막 지반 + 돌/콘크리트 기초(footing)
    fdraw.rectangle([pt(92, ground_y), pt(892, soil_bot_y)], fill=desert_fill)
    for rx in range(118, 886, 44):
        a, b = pt(rx, ground_y + 6), pt(max(96, rx - 24), soil_bot_y - 4)
        if not _hits_any_label(a[0], a[1], b[0], b[1]):
            fdraw.line([a, b], fill=desert_hatch, width=max(1, px(2)))
    ldraw.line([pt(92, ground_y), pt(892, ground_y)], fill=white, width=max(3, px(4)))
    for fx0, fx1 in ((wall_l_x0 - 12, wall_l_x1 + 12), (tower_r_x0 - 12, tower_r_x1 + 12)):
        fdraw.rectangle([pt(fx0, ground_y), pt(fx1, footing_bot_y)], fill=stone_fill)
        ldraw.rectangle([pt(fx0, ground_y), pt(fx1, footing_bot_y)], outline=white_soft, width=max(2, px(3)))

    # 2) 시원한 교실 실내 공간 + 간단한 책상 윤곽
    fdraw.rectangle([pt(wall_l_x1, roof_bot_y), pt(tower_r_x0, ground_y)], fill=cool_room_fill)
    # 책상 2개 실루엣(교실 인지용, 라벨·화살표와 무관한 바닥 구간)
    for dx0 in (350, 490):
        ldraw.line([pt(dx0, 1272), pt(dx0 + 84, 1272)], fill=white_soft, width=max(2, px(3)))
        ldraw.line([pt(dx0 + 10, 1272), pt(dx0 + 10, ground_y)], fill=white_soft, width=max(2, px(2)))
        ldraw.line([pt(dx0 + 74, 1272), pt(dx0 + 74, ground_y)], fill=white_soft, width=max(2, px(2)))

    # 3) 넓은 지붕(SHADE) + 처마 아래 그늘 + 햇빛 차단 화살표
    shade_poly = [pt(roof_x0, roof_bot_y), pt(wall_l_x0, roof_bot_y), pt(wall_l_x0, 1094), pt(122, 1068)]
    fdraw.polygon(shade_poly, fill=shade_fill)
    for sh_y in range(roof_bot_y + 16, 1082, 22):
        ldraw.line([pt(roof_x0 + 14, sh_y), pt(wall_l_x0 - 6, min(1090, sh_y + 18))], fill=(140, 185, 225, 76), width=max(1, px(2)))

    fdraw.rectangle([pt(roof_x0, roof_top_y), pt(roof_x1, roof_bot_y)], fill=roof_fill)
    ldraw.rectangle([pt(roof_x0, roof_top_y), pt(roof_x1, roof_bot_y)], outline=white, width=max(3, px(4)))
    for rx in range(roof_x0 + 28, roof_x1 - 16, 40):
        ldraw.line([pt(rx, roof_top_y), pt(rx, roof_bot_y)], fill=white_soft, width=max(1, px(2)))

    # 지붕이 막아주는 낮 햇빛 화살표 3줄 (SHADE 라벨 아래쪽에서 지붕 윗면까지만)
    for sun_x in (148, 228, 308):
        sx0_r, sy0_r = sun_x - 36, 868
        sx1_r, sy1_r = sun_x + 10, roof_top_y - 10
        ldraw.line([pt(sx0_r, sy0_r), pt(sx1_r, sy1_r)], fill=sun_col, width=max(3, px(4)))
        ldraw.polygon(
            [pt(sx1_r + 4, sy1_r + 6), pt(sx1_r - 12, sy1_r + 1), pt(sx1_r + 1, sy1_r - 12)],
            fill=sun_col,
        )

    # 4) 왼쪽 두꺼운 다짐흙 벽(위/아래 분리, 가운데 작고 깊은 반대쪽 창문)
    _draw_striped_earth_rect(wall_l_x0, roof_bot_y, wall_l_x1, win_y0)
    _draw_striped_earth_rect(wall_l_x0, win_y1, wall_l_x1, ground_y)
    # 창틀 선
    ldraw.line([pt(wall_l_x0, win_y0), pt(wall_l_x1, win_y0)], fill=white, width=max(2, px(3)))
    ldraw.line([pt(wall_l_x0, win_y1), pt(wall_l_x1, win_y1)], fill=white, width=max(2, px(3)))

    # 두꺼운 흙벽 낮 열 저장 표시 (외벽 쪽 흙벽 내부에 머금은 따뜻한 주황 열 파동)
    fdraw.rectangle([pt(wall_l_x0 + 6, win_y1 + 14), pt(wall_l_x0 + 42, ground_y - 14)], fill=heat_glow)
    for hy in (1198, 1242, 1286):
        # 흙벽 바깥쪽에서 들어와 벽 안쪽에 저장되는 열 파동 표시
        wave_pts = [
            pt(wall_l_x0 + 10, hy),
            pt(wall_l_x0 + 19, hy - 8),
            pt(wall_l_x0 + 28, hy + 8),
            pt(wall_l_x0 + 37, hy),
        ]
        ldraw.line(wave_pts, fill=heat_line, width=max(3, px(4)))
    # 상단 벽 내부에도 작은 열 저장 글로우
    fdraw.rectangle([pt(wall_l_x0 + 6, roof_bot_y + 18), pt(wall_l_x0 + 38, win_y0 - 18)], fill=heat_glow)
    for hy in (1020, 1062):
        wave_pts = [
            pt(wall_l_x0 + 10, hy),
            pt(wall_l_x0 + 18, hy - 7),
            pt(wall_l_x0 + 26, hy + 7),
            pt(wall_l_x0 + 34, hy),
        ]
        ldraw.line(wave_pts, fill=heat_line, width=max(2, px(3)))

    # 5) 오른쪽 바람탑(windcatcher): 꼭대기 열린 입구 + 수직 통로 + 두꺼운 오른쪽 흙벽
    _draw_striped_earth_rect(tower_l_x0, tower_cap_y1, tower_l_x1, roof_bot_y)
    _draw_striped_earth_rect(tower_r_x0, tower_open_y1, tower_r_x1, ground_y)
    # 바람탑 지붕 덮개(캡)
    fdraw.rectangle([pt(tower_l_x0 - 14, tower_cap_y0), pt(tower_r_x1 + 12, tower_cap_y1)], fill=roof_fill)
    ldraw.rectangle([pt(tower_l_x0 - 14, tower_cap_y0), pt(tower_r_x1 + 12, tower_cap_y1)], outline=white, width=max(3, px(4)))
    # 열린 입구 루버 표시(점선/얇은 세로 살)
    for lx_s in (772, 794):
        ldraw.line([pt(lx_s, tower_open_y0 + 6), pt(lx_s, tower_open_y1 - 6)], fill=white_soft, width=max(1, px(2)))

    # 6) 바람 흐름 화살표 (바람탑 꼭대기 열린 구멍 → 수직 통로 아래로 → 방 가로질러 → 반대쪽 작은 창 밖으로)
    arrow_w = max(4, px(5))

    def _arrow_head_left(tip_x, tip_y, size=14):
        ldraw.polygon(
            [pt(tip_x, tip_y), pt(tip_x + size + 8, tip_y - size), pt(tip_x + size + 8, tip_y + size)],
            fill=cyan_line,
        )

    def _arrow_head_down(tip_x, tip_y, size=14):
        ldraw.polygon(
            [pt(tip_x, tip_y), pt(tip_x - size, tip_y - size - 8), pt(tip_x + size, tip_y - size - 8)],
            fill=cyan_line,
        )

    # 6a) 바람탑 꼭대기 열린 구멍으로 들어오는 바람 2줄
    for wy in (698, 734):
        ldraw.line([pt(892, wy), pt(752, wy)], fill=cyan_line, width=arrow_w)
        _arrow_head_left(734, wy, size=11)

    # 6b) 바람탑 수직 통로를 따라 아래로 내려오는 바람
    shaft_x = (tower_l_x1 + tower_r_x0) // 2  # 723
    ldraw.line([pt(shaft_x, 738), pt(shaft_x, 960)], fill=cyan_line, width=arrow_w)
    _arrow_head_down(shaft_x, 976, size=12)
    ldraw.line([pt(shaft_x, 996), pt(shaft_x, 1132)], fill=cyan_line, width=arrow_w)
    # 부드러운 꺾임 → 실내 가로 흐름
    ldraw.line([pt(shaft_x, 1132), pt(706, 1152), pt(676, 1158)], fill=cyan_line, width=arrow_w)

    # 6c) 방을 가로지르는 주 공기 흐름 2줄 (AIRFLOW 라벨 아래 y=1142, y=1208)
    ldraw.line([pt(676, 1158), pt(302, 1138)], fill=cyan_line, width=arrow_w)
    _arrow_head_left(282, 1137, size=12)
    ldraw.line([pt(698, 1178), pt(646, 1212), pt(354, 1212)], fill=cyan_line, width=arrow_w)
    _arrow_head_left(332, 1212, size=11)

    # 6d) 반대쪽 작은 창문을 통과해 바깥으로 나가는 화살표
    win_mid_y = (win_y0 + win_y1) // 2  # 1136
    ldraw.line([pt(wall_l_x1 + 6, win_mid_y), pt(124, win_mid_y)], fill=cyan_line, width=arrow_w)
    _arrow_head_left(100, win_mid_y, size=13)

    # EARTH 라벨 윗변에서 왼쪽 두꺼운 흙벽 밑면까지만 짧은 수직 지시선 연결(관통 없음)
    earth_rect = label_boxes[3][3]
    earth_cx = label_boxes[3][1]
    wall_bot_px = py(ground_y)
    if earth_rect[1] > wall_bot_px + px(8):
        ldraw.line([(earth_cx, earth_rect[1] - px(2)), (earth_cx, wall_bot_px + px(2))], fill=white, width=max(2, px(3)))
        dot_r = max(3, px(5))
        ldraw.rectangle(
            [(earth_cx - dot_r, wall_bot_px - dot_r // 2), (earth_cx + dot_r, wall_bot_px + dot_r)],
            fill=white,
        )

    # 7) 최상단 레이어: 통일된 박스 스타일·단일 글자 크기(>=32px) 라벨 4개만 표시
    border_w = max(2, px(2))
    for text, cx, cy, rect in label_boxes:
        tdraw.rectangle(
            [(rect[0], rect[1]), (rect[2], rect[3])],
            fill=LABEL_BOX_FILL_RGBA,
            outline=LABEL_BOX_BORDER_RGBA,
            width=border_w,
        )
        tdraw.text((cx, cy), text, fill=white, font=label_font, anchor="mm")

    out_img = Image.alpha_composite(
        Image.alpha_composite(Image.alpha_composite(base, fill_layer), line_layer),
        label_layer,
    )
    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    out_img.save(out_png, format="PNG")
    return out_png


def _render_airform_dome_diagram(
    out_png,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
    bg_alpha=DEFAULT_DIAGRAM_BG_ALPHA,
    labels=None,
):
    """EP-008 에어폼 돔(airform dome) 9:16 반구 단면 도해.

    반구 돔 가운데 단면의 4개 층(바깥→안쪽: FABRIC 얇은 흰 막 → FOAM 노란 단열 → STEEL 철근 격자 점·선 →
    CONCRETE 두꺼운 회색 분사 콘크리트), 아래 원형 콘크리트 링 기초, 바깥 둥근 면을 따라 미끄러지는 바람 화살표 2개,
    겹치지 않는 4개 라벨을 기존 단면 도해와 동일한 스타일·안전영역 규칙으로 그린다.
    """
    from PIL import Image, ImageDraw  # noqa: PLC0415

    w = int(width)
    h = int(height)
    sx = w / 1080.0
    sy = h / 1920.0

    def px(x):
        return int(round(x * sx))

    def py(y):
        return int(round(y * sy))

    def pt(x, y):
        return (px(x), py(y))

    resolved_labels = [str(x).strip().upper() for x in (labels or DIAGRAM_LABELS_BY_VARIANT[DIAGRAM_VARIANT_AIRFORM_DOME])]
    if len(resolved_labels) != 4:
        resolved_labels = list(DIAGRAM_LABELS_BY_VARIANT[DIAGRAM_VARIANT_AIRFORM_DOME])
    lbl_fabric, lbl_foam, lbl_steel, lbl_concrete = resolved_labels

    base = Image.new("RGBA", (w, h), (8, 16, 28, int(bg_alpha)))
    fill_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    line_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    label_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fdraw = ImageDraw.Draw(fill_layer, "RGBA")
    ldraw = ImageDraw.Draw(line_layer, "RGBA")
    tdraw = ImageDraw.Draw(label_layer, "RGBA")

    white = (248, 252, 255, 255)
    white_soft = (225, 238, 250, 175)
    grid_col = (190, 220, 245, 32)
    cyan_line = (115, 224, 255, 255)
    dark_halo = (8, 16, 28, 220)

    fabric_fill = (246, 251, 255, 214)
    foam_fill = (255, 212, 64, 192)
    foam_cell_col = (255, 238, 162, 138)
    steel_band_fill = (128, 164, 204, 108)
    steel_wire_col = (218, 235, 250, 232)
    steel_tie_col = (196, 218, 242, 178)
    steel_dot_fill = (244, 250, 255, 255)
    steel_dot_ring = (24, 42, 64, 235)
    concrete_fill = (146, 158, 174, 182)
    concrete_speck = (214, 226, 240, 84)
    concrete_dark_speck = (78, 90, 106, 86)
    interior_fill = (115, 205, 245, 24)
    footing_fill = (164, 176, 192, 202)
    ring_arc_fill = (154, 168, 184, 114)
    ring_arc_edge = (236, 246, 255, 208)
    soil_fill = (148, 166, 184, 40)
    soil_hatch = (192, 212, 232, 76)

    label_font_px = max(32, py(DIAGRAM_LABEL_FONT_SIZE))
    label_font = _load_pil_font(label_font_px)
    box_h_px = max(56, py(58))
    pad_x_px = px(18)

    # 안전영역(위 자막 0~520, 오른쪽 12% >=950, 아래 20% >=1536) 안쪽 도해 캔버스: x=68..912, y=560..1480
    x0, y0, x1, y1 = 68, 560, 912, 1480

    # 반구 돔 중심 및 동심 4층 반지름 (1080x1920 기준)
    cx_dome = 474
    ground_y = 1270
    r_fabric_out = 326
    r_fabric_in = 310   # FABRIC: 얇은 흰 막 (16px)
    r_foam_in = 272     # FOAM: 노란 폼 단열 (38px)
    r_steel_in = 238    # STEEL: 철근 격자 점·선 (34px)
    r_concrete_in = 174  # CONCRETE: 두꺼운 회색 분사 콘크리트 (64px)

    r_fabric_mid = (r_fabric_out + r_fabric_in) * 0.5
    r_foam_mid = (r_fabric_in + r_foam_in) * 0.5
    r_steel_mid = (r_foam_in + r_steel_in) * 0.5
    r_concrete_mid = (r_steel_in + r_concrete_in) * 0.5

    def _dome_pt(radius, deg):
        rad = math.radians(deg)
        return (cx_dome + radius * math.cos(rad), ground_y - radius * math.sin(rad))

    def _arc_pts(radius, deg_start=0.0, deg_end=180.0, steps=96):
        pts = []
        for i in range(steps + 1):
            deg = deg_start + (deg_end - deg_start) * (i / float(steps))
            x_v, y_v = _dome_pt(radius, deg)
            pts.append(pt(x_v, y_v))
        return pts

    def _annulus_poly(r_in, r_out, deg_start=0.0, deg_end=180.0, steps=96):
        outer = _arc_pts(r_out, deg_start, deg_end, steps=steps)
        inner = _arc_pts(r_in, deg_end, deg_start, steps=steps)
        return outer + inner

    # 4개 라벨 배치: 바깥→안쪽(FABRIC·FOAM·STEEL·CONCRETE) 각 층을 겹침 없이 직접 지시
    label_specs = [
        (lbl_fabric, 668, 706),
        (lbl_foam, 784, 822),
        (lbl_steel, 810, 956),
        (lbl_concrete, cx_dome, 1200),
    ]

    min_box_x = px(x0 + 14)
    max_box_x = px(x1 - 14)
    label_boxes = []
    padded_exclude_rects = []
    margin_px = px(12)
    for text, lx, ly in label_specs:
        cx, cy = pt(lx, ly)
        tb = tdraw.textbbox((cx, cy), text, font=label_font, anchor="mm")
        bw = max(px(124), (tb[2] - tb[0]) + 2 * pad_x_px)
        half_w = bw // 2
        half_h = box_h_px // 2
        if cx + half_w > max_box_x:
            cx = max_box_x - half_w
        if cx - half_w < min_box_x:
            cx = min_box_x + half_w
        rect = (cx - half_w, cy - half_h, cx + half_w, cy + half_h)
        label_boxes.append((text, cx, cy, rect))
        padded_exclude_rects.append(
            (rect[0] - margin_px, rect[1] - margin_px, rect[2] + margin_px, rect[3] + margin_px)
        )

    def _hits_any_label(ax, ay, bx, by):
        return any(_segment_intersects_rect(ax, ay, bx, by, r) for r in padded_exclude_rects)

    # 0) 배경 격자(라벨 상자 뒤 회피) + 모서리 브래킷
    for gx in range(x0 + 60, x1, 60):
        a, b = pt(gx, y0 + 16), pt(gx, y1 - 16)
        if not _hits_any_label(a[0], a[1], b[0], b[1]):
            fdraw.line([a, b], fill=grid_col, width=1)
    for gy in range(y0 + 60, y1, 60):
        a, b = pt(x0 + 16, gy), pt(x1 - 16, gy)
        if not _hits_any_label(a[0], a[1], b[0], b[1]):
            fdraw.line([a, b], fill=grid_col, width=1)
    bracket = 26
    for bx, by, dx, dy in (
        (x0, y0, 1, 1),
        (x1, y0, -1, 1),
        (x0, y1, 1, -1),
        (x1, y1, -1, -1),
    ):
        ldraw.line([pt(bx, by), pt(bx + dx * bracket, by)], fill=white_soft, width=max(2, px(3)))
        ldraw.line([pt(bx, by), pt(bx, by + dy * bracket)], fill=white_soft, width=max(2, px(3)))

    # 1) 지반 + 원형 콘크리트 링 기초(circular concrete ring foundation)
    foot_l_x0 = cx_dome - r_fabric_out - 14   # 134
    foot_l_x1 = cx_dome - r_concrete_in + 12  # 312
    foot_r_x0 = cx_dome + r_concrete_in - 12  # 636
    foot_r_x1 = cx_dome + r_fabric_out + 14   # 814
    foot_bot_y = ground_y + 64                # 1334
    slab_bot_y = ground_y + 26                # 1296
    soil_bot_y = ground_y + 92                # 1362

    # 지반 채우기 및 해칭(양쪽 외곽)
    fdraw.rectangle([pt(92, ground_y), pt(888, soil_bot_y)], fill=soil_fill)
    for rx in range(114, 886, 42):
        # 링 기초 영역 안쪽은 지반 해칭을 약하게 생략해 콘크리트 링이 돋보이게 유지
        if foot_l_x0 + 8 <= rx <= foot_r_x1 + 12:
            continue
        a, b = pt(rx, ground_y + 8), pt(max(94, rx - 28), soil_bot_y - 6)
        if not _hits_any_label(a[0], a[1], b[0], b[1]):
            fdraw.line([a, b], fill=soil_hatch, width=max(1, px(2)))
    ldraw.line([pt(92, ground_y), pt(foot_l_x0, ground_y)], fill=white_soft, width=max(2, px(3)))
    ldraw.line([pt(foot_r_x1, ground_y), pt(888, ground_y)], fill=white_soft, width=max(2, px(3)))

    # 원형 링 기초의 앞쪽 반원 링 투영(원형 링 형태 강조, y<=1410으로 하단 안전영역 확보)
    ring_rx_out = (foot_r_x1 - foot_l_x0) * 0.5  # 340
    ring_ry_out = 74.0
    ring_rx_in = (foot_r_x0 - foot_l_x1) * 0.5   # 162
    ring_ry_in = 36.0
    ring_outer_pts = []
    ring_inner_pts = []
    for i in range(65):
        rad = math.pi * (i / 64.0)  # 0(오른쪽) → pi(왼쪽), 아래쪽으로 볼록
        ring_outer_pts.append(pt(cx_dome + ring_rx_out * math.cos(rad), foot_bot_y + ring_ry_out * math.sin(rad)))
        ring_inner_pts.append(pt(cx_dome + ring_rx_in * math.cos(rad), foot_bot_y + ring_ry_in * math.sin(rad)))
    fdraw.polygon(ring_outer_pts + list(reversed(ring_inner_pts)), fill=ring_arc_fill)
    ldraw.line(ring_outer_pts, fill=ring_arc_edge, width=max(2, px(3)))
    ldraw.line(ring_inner_pts, fill=white_soft, width=max(1, px(2)))

    # 실내 바닥 콘크리트 슬래브
    fdraw.rectangle([pt(foot_l_x1, ground_y), pt(foot_r_x0, slab_bot_y)], fill=concrete_fill)
    ldraw.rectangle([pt(foot_l_x1, ground_y), pt(foot_r_x0, slab_bot_y)], outline=white_soft, width=max(2, px(2)))

    # 좌·우 원형 콘크리트 링 기초 단면 블록 + 기초 철근 점
    for fx0, fx1 in ((foot_l_x0, foot_l_x1), (foot_r_x0, foot_r_x1)):
        fdraw.rectangle([pt(fx0, ground_y), pt(fx1, foot_bot_y)], fill=footing_fill)
        ldraw.rectangle([pt(fx0, ground_y), pt(fx1, foot_bot_y)], outline=white, width=max(3, px(4)))
        # 기초 내부 가로 철근선 + 단면 점 3개
        bar_y = foot_bot_y - 18
        ldraw.line([pt(fx0 + 18, bar_y), pt(fx1 - 18, bar_y)], fill=steel_wire_col, width=max(1, px(2)))
        for frac in (0.24, 0.50, 0.76):
            bx_d = fx0 + (fx1 - fx0) * frac
            r_d = max(2, px(4))
            cx_d, cy_d = pt(bx_d, bar_y)
            ldraw.ellipse([(cx_d - r_d, cy_d - r_d), (cx_d + r_d, cy_d + r_d)], fill=steel_dot_fill, outline=steel_dot_ring, width=1)

    # 2) 실내 공간 채우기(반구 내부) + 바닥선
    interior_poly = _arc_pts(r_concrete_in, 0.0, 180.0, steps=80)
    fdraw.polygon(interior_poly, fill=interior_fill)
    ldraw.line([pt(cx_dome - r_concrete_in, ground_y), pt(cx_dome + r_concrete_in, ground_y)], fill=white, width=max(3, px(3)))

    # 3) 바깥 → 안쪽 4개 동심 반구 층 그리기
    # 3a) 4층(안쪽): 분사 콘크리트(CONCRETE, 두꺼운 회색 층)
    fdraw.polygon(_annulus_poly(r_concrete_in, r_steel_in), fill=concrete_fill)
    # 콘크리트 골재/분사 질감 점·짧은 대각선 (가운데 CONCRETE 지시선 84~96도 구간은 깨끗하게 비움)
    for deg in range(6, 176, 8):
        if 82 <= deg <= 98:
            continue
        for r_off, is_dark in ((-16, False), (0, True), (16, False)):
            r_s = r_concrete_mid + r_off + ((deg % 3) - 1) * 3
            sx_c, sy_c = _dome_pt(r_s, deg + (2 if is_dark else 0))
            cx_s, cy_s = pt(sx_c, sy_c)
            sr = max(1, px(2))
            col = concrete_dark_speck if is_dark else concrete_speck
            fdraw.ellipse([(cx_s - sr, cy_s - sr), (cx_s + sr, cy_s + sr)], fill=col)
    ldraw.line(_arc_pts(r_concrete_in), fill=white, width=max(3, px(4)))

    # 3b) 3층: 철근 격자(STEEL, 점·선)
    fdraw.polygon(_annulus_poly(r_steel_in, r_foam_in), fill=steel_band_fill)
    # 동심 철근 선 2줄
    ldraw.line(_arc_pts(r_steel_mid - 7), fill=steel_wire_col, width=max(1, px(2)))
    ldraw.line(_arc_pts(r_steel_mid + 7), fill=steel_wire_col, width=max(1, px(2)))
    # 방사형 결속선(격자)
    for deg in range(8, 176, 12):
        p_in = pt(*_dome_pt(r_steel_in + 4, deg))
        p_out = pt(*_dome_pt(r_foam_in - 4, deg))
        ldraw.line([p_in, p_out], fill=steel_tie_col, width=max(1, px(2)))
    # 수직 단면 철근 점(원형 도트)
    dot_r = max(3, px(4.5))
    for deg in range(5, 178, 10):
        dx_s, dy_s = pt(*_dome_pt(r_steel_mid, deg))
        ldraw.ellipse(
            [(dx_s - dot_r, dy_s - dot_r), (dx_s + dot_r, dy_s + dot_r)],
            fill=steel_dot_fill,
            outline=steel_dot_ring,
            width=max(1, px(1)),
        )
    ldraw.line(_arc_pts(r_steel_in), fill=white_soft, width=max(2, px(2)))

    # 3c) 2층: 폼 단열(FOAM, 노란색)
    fdraw.polygon(_annulus_poly(r_foam_in, r_fabric_in), fill=foam_fill)
    cell_r = max(2, px(3))
    for idx_f, deg in enumerate(range(5, 178, 9)):
        r_cell = r_foam_mid + (-8 if idx_f % 2 == 0 else 8)
        fx_c, fy_c = pt(*_dome_pt(r_cell, deg))
        fdraw.ellipse(
            [(fx_c - cell_r, fy_c - cell_r), (fx_c + cell_r, fy_c + cell_r)],
            outline=foam_cell_col,
            width=max(1, px(1)),
        )
    ldraw.line(_arc_pts(r_foam_in), fill=white_soft, width=max(2, px(2)))

    # 3d) 1층(바깥): 천 막(FABRIC, 얇은 흰 막)
    fdraw.polygon(_annulus_poly(r_fabric_in, r_fabric_out), fill=fabric_fill)
    ldraw.line(_arc_pts(r_fabric_in), fill=(210, 224, 240, 215), width=max(1, px(2)))
    ldraw.line(_arc_pts(r_fabric_out), fill=white, width=max(3, px(4)))

    # 돔 바닥 양끝 4층 단면 절단선 마감
    ldraw.line([pt(cx_dome - r_fabric_out, ground_y), pt(cx_dome - r_concrete_in, ground_y)], fill=white, width=max(3, px(3)))
    ldraw.line([pt(cx_dome + r_concrete_in, ground_y), pt(cx_dome + r_fabric_out, ground_y)], fill=white, width=max(3, px(3)))

    # 4) 바깥 둥근 면을 따라 부드럽게 미끄러지는 바람 화살표 2개 (모서리 없음 강조)
    arrow_w = max(4, px(5))

    def _draw_streamline(pts_logical, head_len=24.0, head_half_w=12.0):
        if len(pts_logical) < 2:
            return
        tx, ty = pts_logical[-1]
        px_prev, py_prev = pts_logical[-2]
        vx, vy = tx - px_prev, ty - py_prev
        vlen = math.hypot(vx, vy) or 1.0
        ux, uy = vx / vlen, vy / vlen
        nx, ny = -uy, ux

        # 선 끝을 화살촉 밑면 안쪽까지만 그려 뾰족한 끝이 깔끔하게 보이도록 정리
        base_x = tx - ux * (head_len * 0.72)
        base_y = ty - uy * (head_len * 0.72)
        shaft_pts = [pt(x, y) for x, y in pts_logical[:-1]] + [pt(base_x, base_y)]
        ldraw.line(shaft_pts, fill=cyan_line, width=arrow_w, joint="curve")

        wing1 = pt(tx - ux * head_len + nx * head_half_w, ty - uy * head_len + ny * head_half_w)
        wing2 = pt(tx - ux * head_len - nx * head_half_w, ty - uy * head_len - ny * head_half_w)
        ldraw.polygon([pt(tx, ty), wing1, wing2], fill=cyan_line)

    def _build_smooth_wind_curve(r_wind, deg_join, deg_end, x_start, lead_t, arc_steps=44):
        """왼쪽 수평 접근에서 돔 곡면 원호로 꺾임 없이(C1 연속) 미끄러져 올라가는 바람 곡선 생성."""
        p2x, p2y = _dome_pt(r_wind, deg_join)
        rad_j = math.radians(deg_join)
        # 원호 진행 방향(각도 감소 방향) 단위 접선 벡터: (sin(a), cos(a))
        tx_u, ty_u = math.sin(rad_j), math.cos(rad_j)
        p1x = p2x - tx_u * lead_t
        p1y = p2y - ty_u * lead_t
        p0x = float(x_start)
        p0y = p1y + 10.0

        pts = []
        bez_steps = 16
        for i in range(bez_steps):
            u = i / float(bez_steps)
            inv = 1.0 - u
            bx = inv * inv * p0x + 2.0 * inv * u * p1x + u * u * p2x
            by = inv * inv * p0y + 2.0 * inv * u * p1y + u * u * p2y
            pts.append((bx, by))
        for i in range(arc_steps + 1):
            deg = deg_join - (deg_join - deg_end) * (i / float(arc_steps))
            pts.append(_dome_pt(r_wind, deg))
        return pts

    # 안쪽 바람 흐름: 왼쪽 수평 접근 → 둥근 돔 곡면을 따라 위로 미끄러져 꼭대기를 넘어감
    r_wind_1 = r_fabric_out + 32  # 358
    wind_1 = _build_smooth_wind_curve(r_wind_1, deg_join=156.0, deg_end=78.0, x_start=88.0, lead_t=48.0, arc_steps=44)
    _draw_streamline(wind_1, head_len=24.0, head_half_w=12.0)

    # 바깥쪽 바람 흐름: 더 넓은 반지름으로 부드럽게 꼭대기를 스쳐 지나감
    r_wind_2 = r_fabric_out + 70  # 396
    wind_2 = _build_smooth_wind_curve(r_wind_2, deg_join=148.0, deg_end=88.0, x_start=88.0, lead_t=56.0, arc_steps=40)
    _draw_streamline(wind_2, head_len=24.0, head_half_w=12.0)

    # 5) 각 라벨에서 해당 층 중심까지 겹치지 않는 지시선 + 타깃 점
    def _draw_leader(start_px, target_logical):
        tx_p, ty_p = pt(*target_logical)
        # 밝은 천/노란 폼 위에서도 선명하게 보이도록 얇은 어두운 외곽선 + 흰 지시선
        ldraw.line([start_px, (tx_p, ty_p)], fill=dark_halo, width=max(5, px(6)))
        ldraw.line([start_px, (tx_p, ty_p)], fill=white, width=max(2, px(3)))
        outer_r = max(5, px(7))
        inner_r = max(3, px(4))
        ldraw.ellipse([(tx_p - outer_r, ty_p - outer_r), (tx_p + outer_r, ty_p + outer_r)], fill=dark_halo)
        ldraw.ellipse([(tx_p - inner_r, ty_p - inner_r), (tx_p + inner_r, ty_p + inner_r)], fill=white)

    # FABRIC: 아래쪽 변에서 얇은 흰 막(62도)으로
    fab_cx, fab_rect = label_boxes[0][1], label_boxes[0][3]
    _draw_leader((fab_cx - px(24), fab_rect[3] + px(2)), _dome_pt(r_fabric_mid, 62.0))

    # FOAM: 아래쪽 변에서 노란 폼 층(45도)으로
    foam_cx, foam_rect = label_boxes[1][1], label_boxes[1][3]
    _draw_leader((foam_cx - px(32), foam_rect[3] + px(2)), _dome_pt(r_foam_mid, 45.0))

    # STEEL: 아래쪽 변에서 철근 격자 층(26도)으로
    steel_cx, steel_rect = label_boxes[2][1], label_boxes[2][3]
    _draw_leader((steel_cx - px(30), steel_rect[3] + px(2)), _dome_pt(r_steel_mid, 26.0))

    # CONCRETE: 실내 중앙 라벨 윗변에서 회색 두꺼운 콘크리트 천장 중앙(90도)으로 수직 지시
    conc_cx, conc_rect = label_boxes[3][1], label_boxes[3][3]
    _draw_leader((conc_cx, conc_rect[1] - px(2)), _dome_pt(r_concrete_mid, 90.0))

    # 6) 최상단 레이어: 통일된 박스 스타일·단일 글자 크기(>=32px) 라벨 4개
    border_w = max(2, px(2))
    for text, cx, cy, rect in label_boxes:
        tdraw.rectangle(
            [(rect[0], rect[1]), (rect[2], rect[3])],
            fill=LABEL_BOX_FILL_RGBA,
            outline=LABEL_BOX_BORDER_RGBA,
            width=border_w,
        )
        tdraw.text((cx, cy), text, fill=white, font=label_font, anchor="mm")

    out_img = Image.alpha_composite(
        Image.alpha_composite(Image.alpha_composite(base, fill_layer), line_layer),
        label_layer,
    )
    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    out_img.save(out_png, format="PNG")
    return out_png


def _render_lava_barrier_diagram(
    out_png,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
    bg_alpha=DEFAULT_DIAGRAM_BG_ALPHA,
    labels=None,
):
    """EP-006 화산 용암 방벽 연구소(lava_barrier) 9:16 2칸 도해.

    왼쪽 평면도(비스듬한 긴 방벽 + 위쪽에서 내려온 용암 화살표가 벽을 따라 옆으로 꺾여 지나감 + 벽 뒤 건물),
    오른쪽 지붕 단면(완만한 지붕은 재가 쌓임 / 가파른 지붕은 재가 미끄러짐),
    한 단어 라벨 4개(LAVA·BARRIER·ASH·ROOF)를 inset(구석 창)·full·reveal_end 모두에서 선명하게 읽히도록 그린다.
    """
    from PIL import Image, ImageDraw  # noqa: PLC0415

    w = int(width)
    h = int(height)
    sx = w / 1080.0
    sy = h / 1920.0

    def px(x):
        return int(round(x * sx))

    def py(y):
        return int(round(y * sy))

    def pt(x, y):
        return (px(x), py(y))

    resolved_labels = [
        str(x).strip().upper()
        for x in (labels or DIAGRAM_LABELS_BY_VARIANT[DIAGRAM_VARIANT_LAVA_BARRIER])
    ]
    if len(resolved_labels) != 4:
        resolved_labels = list(DIAGRAM_LABELS_BY_VARIANT[DIAGRAM_VARIANT_LAVA_BARRIER])
    lbl_lava, lbl_barrier, lbl_ash, lbl_roof = resolved_labels

    base = Image.new("RGBA", (w, h), (8, 16, 28, int(bg_alpha)))
    fill_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    line_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    label_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fdraw = ImageDraw.Draw(fill_layer, "RGBA")
    ldraw = ImageDraw.Draw(line_layer, "RGBA")
    tdraw = ImageDraw.Draw(label_layer, "RGBA")

    white = (248, 252, 255, 255)
    white_soft = (225, 238, 250, 175)
    grid_col = (190, 220, 245, 30)
    divider_col = (182, 212, 238, 130)
    dark_halo = (8, 16, 28, 230)
    cyan_line = (115, 224, 255, 255)
    cyan_soft = (115, 224, 255, 165)

    lava_glow = (255, 76, 22, 86)
    lava_body = (255, 108, 34, 178)
    lava_arrow = (255, 152, 46, 255)
    lava_core = (255, 220, 104, 255)
    warn_col = (255, 110, 66, 255)

    barrier_lit = (176, 152, 132, 236)
    barrier_shade = (122, 114, 112, 238)
    barrier_ridge = (232, 220, 206, 210)
    barrier_heat = (255, 148, 62, 210)

    pad_fill = (76, 192, 236, 36)
    building_fill = (42, 66, 94, 220)
    building_roof_a = (146, 176, 206, 218)
    building_roof_b = (112, 144, 176, 218)
    warm_win_fill = (255, 214, 108, 185)
    warm_win_edge = (255, 232, 154, 250)

    ash_fill = (168, 176, 188, 236)
    ash_top = (206, 214, 226, 200)
    ash_speck = (92, 98, 108, 155)
    ash_light_speck = (232, 238, 246, 170)
    gentle_roof_fill = (158, 174, 194, 224)
    steep_roof_fill = (174, 210, 240, 228)
    ground_fill = (138, 154, 172, 64)
    badge_bg = (12, 24, 42, 236)

    # inset(약 0.5배 축소)에서도 한 단어 라벨 4개가 또렷이 읽히도록 38px 굵은 폰트 사용
    label_font_px = max(36, py(38))
    label_font = _load_pil_font(label_font_px)
    box_h_px = max(60, py(62))
    pad_x_px = px(18)

    # 안전영역(위 자막 0~520, 오른쪽 12% >=950, 아래 20% >=1536) 안쪽 도해 캔버스: x=68..912, y=560..1480
    x0, y0, x1, y1 = 68, 560, 912, 1480
    div_x = 490  # 2칸 가운데 경계 (왼쪽 84..474 평면도 / 오른쪽 506..896 지붕 단면)

    # 4개 한 단어 라벨: 왼쪽(LAVA, BARRIER), 오른쪽(ASH, ROOF) — 패널별 경계 안쪽으로 클램핑
    label_specs = [
        (lbl_lava, 186, 646, x0 + 14, div_x - 14),
        (lbl_barrier, 206, 1392, x0 + 14, div_x - 14),
        (lbl_ash, 701, 646, div_x + 14, x1 - 14),
        (lbl_roof, 701, 1392, div_x + 14, x1 - 14),
    ]

    label_boxes = []
    padded_exclude_rects = []
    margin_px = px(12)
    for text, lx, ly, panel_min_x, panel_max_x in label_specs:
        cx, cy = pt(lx, ly)
        tb = tdraw.textbbox((cx, cy), text, font=label_font, anchor="mm")
        bw = max(px(124), (tb[2] - tb[0]) + 2 * pad_x_px)
        half_w = bw // 2
        half_h = box_h_px // 2
        min_bx = px(panel_min_x)
        max_bx = px(panel_max_x)
        if cx + half_w > max_bx:
            cx = max_bx - half_w
        if cx - half_w < min_bx:
            cx = min_bx + half_w
        rect = (cx - half_w, cy - half_h, cx + half_w, cy + half_h)
        label_boxes.append((text, cx, cy, rect))
        padded_exclude_rects.append(
            (rect[0] - margin_px, rect[1] - margin_px, rect[2] + margin_px, rect[3] + margin_px)
        )

    def _hits_any_label(ax, ay, bx, by):
        return any(_segment_intersects_rect(ax, ay, bx, by, r) for r in padded_exclude_rects)

    def _draw_bold_arrow(pts_logical, fill_col, width_logical=9, head_len=28.0, head_half_w=15.0, core_col=None):
        if len(pts_logical) < 2:
            return
        tx, ty = pts_logical[-1]
        px_prev, py_prev = pts_logical[-2]
        vx, vy = tx - px_prev, ty - py_prev
        vlen = math.hypot(vx, vy) or 1.0
        ux, uy = vx / vlen, vy / vlen
        nx, ny = -uy, ux

        base_x = tx - ux * (head_len * 0.72)
        base_y = ty - uy * (head_len * 0.72)
        shaft_pts = [pt(x, y) for x, y in pts_logical[:-1]] + [pt(base_x, base_y)]
        wing1 = pt(tx - ux * head_len + nx * head_half_w, ty - uy * head_len + ny * head_half_w)
        wing2 = pt(tx - ux * head_len - nx * head_half_w, ty - uy * head_len - ny * head_half_w)
        tip_pt = pt(tx, ty)

        # 어두운 외곽 후광으로 inset 축소 시에도 화살표 윤곽이 또렷하게 유지
        ldraw.line(shaft_pts, fill=dark_halo, width=max(5, px(width_logical + 5)), joint="curve")
        ldraw.line(shaft_pts, fill=fill_col, width=max(4, px(width_logical)), joint="curve")
        ldraw.polygon([tip_pt, wing1, wing2], fill=fill_col, outline=dark_halo)
        if core_col is not None:
            ldraw.line(shaft_pts, fill=core_col, width=max(2, px(max(3, width_logical // 2 - 1))), joint="curve")

    def _draw_leader(pts_px, target_logical):
        tx_p, ty_p = pt(*target_logical)
        full_pts = list(pts_px) + [(tx_p, ty_p)]
        ldraw.line(full_pts, fill=dark_halo, width=max(5, px(7)), joint="curve")
        ldraw.line(full_pts, fill=white, width=max(2, px(3)), joint="curve")
        outer_r = max(5, px(8))
        inner_r = max(3, px(4))
        ldraw.ellipse([(tx_p - outer_r, ty_p - outer_r), (tx_p + outer_r, ty_p + outer_r)], fill=dark_halo)
        ldraw.ellipse([(tx_p - inner_r, ty_p - inner_r), (tx_p + inner_r, ty_p + inner_r)], fill=white)

    # 0) 배경 격자(라벨 뒤 회피) + 외곽 모서리 브래킷 + 2칸 세로 경계선
    for gx in range(x0 + 60, x1, 60):
        a, b = pt(gx, y0 + 16), pt(gx, y1 - 16)
        if not _hits_any_label(a[0], a[1], b[0], b[1]):
            fdraw.line([a, b], fill=grid_col, width=1)
    for gy in range(y0 + 60, y1, 60):
        a, b = pt(x0 + 16, gy), pt(x1 - 16, gy)
        if not _hits_any_label(a[0], a[1], b[0], b[1]):
            fdraw.line([a, b], fill=grid_col, width=1)

    bracket = 26
    for bx, by, dx, dy in (
        (x0, y0, 1, 1),
        (x1, y0, -1, 1),
        (x0, y1, 1, -1),
        (x1, y1, -1, -1),
    ):
        ldraw.line([pt(bx, by), pt(bx + dx * bracket, by)], fill=white_soft, width=max(2, px(3)))
        ldraw.line([pt(bx, by), pt(bx, by + dy * bracket)], fill=white_soft, width=max(2, px(3)))

    # 가운데 2칸 구분 점선 (왼쪽 평면도 | 오른쪽 지붕 단면)
    for dy_dash in range(588, 1452, 26):
        ldraw.line([pt(div_x, dy_dash), pt(div_x, min(1452, dy_dash + 14))], fill=divider_col, width=max(2, px(3)))

    # =========================================================================
    # 왼쪽 칸 (x=84..474, y=584..1456): 평면도 — 비스듬한 긴 방벽 + 용암 꺾임 + 벽 뒤 건물
    # =========================================================================
    # 1a) 화산 경사 등고선(위쪽 상류에서 아래로 내려오는 지형 암시)
    contour_col = (195, 210, 230, 46)
    for cy_arc, rad_x, rad_y in ((602, 165, 58), (602, 230, 96), (602, 295, 138)):
        c_pts = []
        for i in range(25):
            ang = math.radians(15.0 + 150.0 * (i / 24.0))
            cx_a = 356.0 + rad_x * math.cos(ang)
            cy_a = cy_arc + rad_y * math.sin(ang)
            if 96 <= cx_a <= 468 and 592 <= cy_a <= 825:
                c_pts.append(pt(cx_a, cy_a))
        if len(c_pts) >= 2:
            fdraw.line(c_pts, fill=contour_col, width=max(1, px(2)))

    # 1b) 비스듬한 긴 방벽 중심선 및 양측 면 좌표 계산
    bx_tr, by_tr = 452.0, 846.0   # 방벽 우상단 끝
    bx_bl, by_bl = 112.0, 1138.0  # 방벽 좌하단 끝
    b_vx, b_vy = bx_bl - bx_tr, by_bl - by_tr
    b_len = math.hypot(b_vx, b_vy)
    b_ux, b_uy = b_vx / b_len, b_vy / b_len
    # 상류(좌상) 법선, 하류(우하 보호 구역) 법선
    n_up_x, n_up_y = -b_uy, b_ux
    n_dn_x, n_dn_y = b_uy, -b_ux
    if n_up_y > 0:
        n_up_x, n_up_y = -n_up_x, -n_up_y
        n_dn_x, n_dn_y = -n_dn_x, -n_dn_y

    half_thick_up = 22.0
    half_thick_dn = 24.0
    wall_up_tr = (bx_tr + n_up_x * half_thick_up, by_tr + n_up_y * half_thick_up)
    wall_up_bl = (bx_bl + n_up_x * half_thick_up, by_bl + n_up_y * half_thick_up)
    wall_dn_tr = (bx_tr + n_dn_x * half_thick_dn, by_tr + n_dn_y * half_thick_dn)
    wall_dn_bl = (bx_bl + n_dn_x * half_thick_dn, by_bl + n_dn_y * half_thick_dn)

    # 1c) 위에서 내려와 방벽 상류 면을 따라 왼쪽 아래로 꺾여 흘러가는 용암 띠(glow + body)
    lava_outer_poly = [
        pt(276, 598),
        pt(438, 598),
        pt(436, 796),
        pt(wall_up_tr[0] - 8, wall_up_tr[1] - 4),
        pt(wall_up_bl[0] - 4, wall_up_bl[1] - 6),
        pt(92, 1084),
        pt(92, 926),
        pt(254, 788),
        pt(274, 718),
    ]
    lava_inner_poly = [
        pt(296, 602),
        pt(418, 602),
        pt(416, 788),
        pt(wall_up_tr[0] - 24, wall_up_tr[1] + 2),
        pt(wall_up_bl[0] + 6, wall_up_bl[1] - 18),
        pt(98, 1054),
        pt(98, 954),
        pt(272, 804),
        pt(294, 724),
    ]
    fdraw.polygon(lava_outer_poly, fill=lava_glow)
    fdraw.polygon(lava_inner_poly, fill=lava_body)

    # 1d) 비스듬한 긴 방벽 본체 (상류 경사면 + 하류 경사면 + 흙/돌 질감 선 + 외곽선)
    wall_up_poly = [pt(*wall_up_tr), pt(bx_tr, by_tr), pt(bx_bl, by_bl), pt(*wall_up_bl)]
    wall_dn_poly = [pt(bx_tr, by_tr), pt(*wall_dn_tr), pt(*wall_dn_bl), pt(bx_bl, by_bl)]
    wall_outline = [pt(*wall_up_tr), pt(*wall_dn_tr), pt(*wall_dn_bl), pt(*wall_up_bl)]
    fdraw.polygon(wall_up_poly, fill=barrier_lit)
    fdraw.polygon(wall_dn_poly, fill=barrier_shade)
    # 방벽 사면 해칭(흙·돌 제방 입체감)
    for i in range(1, 12):
        frac = i / 12.0
        cx_w = bx_tr + b_vx * frac
        cy_w = by_tr + b_vy * frac
        p_a = pt(cx_w + n_up_x * (half_thick_up - 3), cy_w + n_up_y * (half_thick_up - 3))
        p_b = pt(cx_w + n_dn_x * (half_thick_dn - 3), cy_w + n_dn_y * (half_thick_dn - 3))
        ldraw.line([p_a, p_b], fill=(84, 76, 72, 145), width=max(1, px(2)))
    # 방벽 마루(중앙 능선) 및 상류 열기 강조선
    ldraw.line([pt(bx_tr, by_tr), pt(bx_bl, by_bl)], fill=barrier_ridge, width=max(2, px(3)))
    ldraw.line([pt(*wall_up_tr), pt(*wall_up_bl)], fill=barrier_heat, width=max(3, px(4)))
    ldraw.line(wall_outline + [wall_outline[0]], fill=white, width=max(3, px(4)))

    # 1e) 위에서 내려와 방벽을 따라 옆(좌하)으로 꺾여 지나가는 용암 화살표 2줄
    def _build_deflected_lava_arrow(x_top, y_top, y_bend, wall_offset_up, exit_frac):
        """위에서 수직 하강 → 방벽 앞 곡선 전환 → 방벽과 나란히 좌하단으로 빠져나가는 경로."""
        # 방벽과 나란한 목표 직선: wall_up + wall_offset_up * n_up
        # 직선 위 x = x_top 교점 y 계산
        ox_tr = wall_up_tr[0] + n_up_x * wall_offset_up
        oy_tr = wall_up_tr[1] + n_up_y * wall_offset_up
        t_hit = (x_top - ox_tr) / b_vx
        y_hit = oy_tr + t_hit * b_vy
        p_start = (x_top, y_top)
        p_b0 = (x_top, min(y_bend, y_hit - 68.0))
        p_ctrl = (x_top, y_hit)
        # 곡선 합류 지점: 교점에서 방벽 진행 방향으로 68px 내려간 지점
        p_b2 = (x_top + b_ux * 68.0, y_hit + b_uy * 68.0)
        p_end = (ox_tr + b_vx * exit_frac, oy_tr + b_vy * exit_frac)

        pts = [p_start, p_b0]
        steps = 16
        for i in range(1, steps + 1):
            u = i / float(steps)
            inv = 1.0 - u
            qx = inv * inv * p_b0[0] + 2.0 * inv * u * p_ctrl[0] + u * u * p_b2[0]
            qy = inv * inv * p_b0[1] + 2.0 * inv * u * p_ctrl[1] + u * u * p_b2[1]
            pts.append((qx, qy))
        pts.append(p_end)
        return pts

    lava_arrow_1 = _build_deflected_lava_arrow(x_top=396.0, y_top=618.0, y_bend=724.0, wall_offset_up=34.0, exit_frac=0.88)
    lava_arrow_2 = _build_deflected_lava_arrow(x_top=322.0, y_top=618.0, y_bend=730.0, wall_offset_up=86.0, exit_frac=0.81)
    _draw_bold_arrow(lava_arrow_1, fill_col=lava_arrow, width_logical=9, head_len=28.0, head_half_w=15.0, core_col=lava_core)
    _draw_bold_arrow(lava_arrow_2, fill_col=lava_arrow, width_logical=9, head_len=28.0, head_half_w=15.0, core_col=lava_core)

    # 1f) 방벽 뒤 보호 구역의 연구소 건물(평면도: 안전 부지 + 박공 지붕 연구동 + 관측 돔)
    pad_x0, pad_y0, pad_x1, pad_y1 = 274, 1112, 448, 1308
    fdraw.rectangle([pt(pad_x0, pad_y0), pt(pad_x1, pad_y1)], fill=pad_fill)
    ldraw.rectangle([pt(pad_x0, pad_y0), pt(pad_x1, pad_y1)], outline=cyan_soft, width=max(2, px(2)))

    # 연구동 지붕 평면 (좌·우 경사면 + 중앙 용마루선)
    b_x0, b_y0, b_x1, b_y1 = 296, 1138, 426, 1236
    b_mid_x = (b_x0 + b_x1) // 2
    fdraw.rectangle([pt(b_x0, b_y0), pt(b_mid_x, b_y1)], fill=building_roof_a)
    fdraw.rectangle([pt(b_mid_x, b_y0), pt(b_x1, b_y1)], fill=building_roof_b)
    ldraw.rectangle([pt(b_x0, b_y0), pt(b_x1, b_y1)], outline=white, width=max(3, px(4)))
    ldraw.line([pt(b_mid_x, b_y0), pt(b_mid_x, b_y1)], fill=white, width=max(3, px(3)))
    # 지붕 채광창(따뜻한 실내 불빛 암시)
    for sx_w in (312, 384):
        fdraw.rectangle([pt(sx_w, 1166), pt(sx_w + 26, 1208)], fill=warm_win_fill)
        ldraw.rectangle([pt(sx_w, 1166), pt(sx_w + 26, 1208)], outline=warm_win_edge, width=max(2, px(2)))

    # 관측 돔(원형) + 계측 마스트(작은 십자 원)
    dome_cx, dome_cy, dome_r = 392, 1272, 22
    fdraw.ellipse([pt(dome_cx - dome_r, dome_cy - dome_r), pt(dome_cx + dome_r, dome_cy + dome_r)], fill=building_roof_a)
    ldraw.ellipse([pt(dome_cx - dome_r, dome_cy - dome_r), pt(dome_cx + dome_r, dome_cy + dome_r)], outline=white, width=max(2, px(3)))
    ldraw.line([pt(dome_cx, dome_cy - dome_r + 3), pt(dome_cx, dome_cy + dome_r - 3)], fill=dark_halo, width=max(3, px(5)))
    ldraw.line([pt(dome_cx, dome_cy - dome_r + 3), pt(dome_cx, dome_cy + dome_r - 3)], fill=white_soft, width=max(1, px(2)))

    mast_cx, mast_cy, mast_r = 324, 1274, 10
    fdraw.ellipse([pt(mast_cx - mast_r, mast_cy - mast_r), pt(mast_cx + mast_r, mast_cy + mast_r)], fill=building_fill)
    ldraw.ellipse([pt(mast_cx - mast_r, mast_cy - mast_r), pt(mast_cx + mast_r, mast_cy + mast_r)], outline=cyan_line, width=max(2, px(2)))
    ldraw.line([pt(mast_cx - 16, mast_cy), pt(mast_cx + 16, mast_cy)], fill=cyan_soft, width=max(1, px(2)))
    ldraw.line([pt(mast_cx, mast_cy - 16), pt(mast_cx, mast_cy + 16)], fill=cyan_soft, width=max(1, px(2)))

    # =========================================================================
    # 오른쪽 칸 (x=506..896, y=584..1456): 지붕 단면 비교 (위 완만=재 쌓임 / 아래 가파름=재 미끄러짐)
    # =========================================================================
    cx_r = 701
    # 위/아래 지붕 단면 사이 얇은 수평 구분선
    ldraw.line([pt(522, 1014), pt(880, 1014)], fill=divider_col, width=max(2, px(2)))

    # 2a) 위쪽 단면: 완만한 지붕 — 무거운 화산재가 두껍게 쌓임
    g1_y = 972
    fdraw.rectangle([pt(522, g1_y), pt(880, g1_y + 18)], fill=ground_fill)
    ldraw.line([pt(522, g1_y), pt(880, g1_y)], fill=white_soft, width=max(2, px(3)))

    # 완만한 지붕 건물 벽·창문
    w1_x0, w1_x1, w1_y0 = 594, 808, 876
    fdraw.rectangle([pt(w1_x0, w1_y0), pt(w1_x1, g1_y)], fill=building_fill)
    ldraw.rectangle([pt(w1_x0, w1_y0), pt(w1_x1, g1_y)], outline=white, width=max(3, px(4)))
    for wx in (622, 734):
        fdraw.rectangle([pt(wx, 902), pt(wx + 48, 942)], fill=warm_win_fill)
        ldraw.rectangle([pt(wx, 902), pt(wx + 48, 942)], outline=warm_win_edge, width=max(2, px(2)))

    # 완만한 지붕 판(약 13도)
    r1_l_x, r1_r_x = 568, 834
    r1_eave_y, r1_peak_y = 876, 846
    r1_thick = 14
    gentle_roof_poly = [
        pt(r1_l_x, r1_eave_y - r1_thick),
        pt(cx_r, r1_peak_y - r1_thick),
        pt(r1_r_x, r1_eave_y - r1_thick),
        pt(r1_r_x, r1_eave_y),
        pt(cx_r, r1_peak_y),
        pt(r1_l_x, r1_eave_y),
    ]
    fdraw.polygon(gentle_roof_poly, fill=gentle_roof_fill)
    ldraw.line(gentle_roof_poly + [gentle_roof_poly[0]], fill=white, width=max(3, px(4)))

    # 두껍게 쌓인 젖은 화산재 더미(완만한 지붕 위)
    ash_mound_pts = [
        pt(r1_l_x + 4, r1_eave_y - r1_thick),
        pt(592, 818),
        pt(628, 788),
        pt(668, 774),
        pt(cx_r, 766),
        pt(736, 774),
        pt(776, 790),
        pt(810, 818),
        pt(r1_r_x - 4, r1_eave_y - r1_thick),
        pt(cx_r, r1_peak_y - r1_thick),
    ]
    fdraw.polygon(ash_mound_pts, fill=ash_fill)
    # 윗층 밝은 재 띠 + 입자 점(질감)
    ash_crest_pts = ash_mound_pts[:9]
    ldraw.line(ash_crest_pts, fill=ash_top, width=max(3, px(4)), joint="curve")
    for ax_d, ay_d, is_light in (
        (612, 832, False), (642, 808, True), (674, 814, False),
        (701, 800, True), (728, 812, False), (762, 808, True),
        (790, 830, False), (660, 828, True), (744, 826, True),
    ):
        sr = max(2, px(3))
        cx_s, cy_s = pt(ax_d, ay_d)
        fdraw.ellipse([(cx_s - sr, cy_s - sr), (cx_s + sr, cy_s + sr)], fill=ash_light_speck if is_light else ash_speck)

    # 떨어지는 화산재 입자(ASH 라벨 좌우 아래)
    for fx_a, fy_a in (
        (560, 718), (588, 738), (618, 716), (646, 734),
        (756, 732), (784, 716), (814, 742), (836, 720),
    ):
        r_a = max(2, px(3.5))
        cx_a, cy_a = pt(fx_a, fy_a)
        fdraw.ellipse([(cx_a - r_a, cy_a - r_a), (cx_a + r_a, cy_a + r_a)], fill=ash_top)

    # 무거운 하중 경고 아래 화살표 2개 (완만한 지붕을 아래로 누르는 힘)
    _draw_bold_arrow([(644, 742), (644, 834)], fill_col=warn_col, width_logical=7, head_len=20.0, head_half_w=11.0)
    _draw_bold_arrow([(758, 742), (758, 834)], fill_col=warn_col, width_logical=7, head_len=20.0, head_half_w=11.0)

    # 작은 경고 배지 (✕ — 추가 단어 없이 직관적 표시)
    b1_cx, b1_cy, b_r = 858, 746, 22
    fdraw.ellipse([pt(b1_cx - b_r, b1_cy - b_r), pt(b1_cx + b_r, b1_cy + b_r)], fill=badge_bg)
    ldraw.ellipse([pt(b1_cx - b_r, b1_cy - b_r), pt(b1_cx + b_r, b1_cy + b_r)], outline=warn_col, width=max(2, px(3)))
    ldraw.line([pt(b1_cx - 9, b1_cy - 9), pt(b1_cx + 9, b1_cy + 9)], fill=warn_col, width=max(3, px(4)))
    ldraw.line([pt(b1_cx + 9, b1_cy - 9), pt(b1_cx - 9, b1_cy + 9)], fill=warn_col, width=max(3, px(4)))

    # 2b) 아래쪽 단면: 가파른 지붕 — 재가 양옆으로 깔끔하게 미끄러져 떨어짐
    g2_y = 1326
    fdraw.rectangle([pt(522, g2_y), pt(880, g2_y + 18)], fill=ground_fill)
    ldraw.line([pt(522, g2_y), pt(880, g2_y)], fill=white_soft, width=max(2, px(3)))

    # 가파른 지붕 건물 벽·창문
    w2_x0, w2_x1, w2_y0 = 616, 786, 1234
    fdraw.rectangle([pt(w2_x0, w2_y0), pt(w2_x1, g2_y)], fill=building_fill)
    ldraw.rectangle([pt(w2_x0, w2_y0), pt(w2_x1, g2_y)], outline=white, width=max(3, px(4)))
    for wx in (638, 722):
        fdraw.rectangle([pt(wx, 1260), pt(wx + 42, 1298)], fill=warm_win_fill)
        ldraw.rectangle([pt(wx, 1260), pt(wx + 42, 1298)], outline=warm_win_edge, width=max(2, px(2)))

    # 가파른 지붕 삼각 내부(박공) + 두꺼운 매끈한 지붕 경사판(약 53도)
    r2_l_x, r2_r_x = 574, 828
    r2_eave_y, r2_peak_y = 1234, 1062
    r2_thick = 18
    fdraw.polygon([pt(w2_x0, w2_y0), pt(cx_r, r2_peak_y + r2_thick), pt(w2_x1, w2_y0)], fill=(30, 48, 70, 185))
    ldraw.line([pt(w2_x0, w2_y0), pt(cx_r, r2_peak_y + r2_thick), pt(w2_x1, w2_y0)], fill=white_soft, width=max(2, px(2)))

    steep_roof_poly = [
        pt(r2_l_x, r2_eave_y),
        pt(cx_r, r2_peak_y),
        pt(r2_r_x, r2_eave_y),
        pt(r2_r_x - 16, r2_eave_y),
        pt(cx_r, r2_peak_y + r2_thick + 6),
        pt(r2_l_x + 16, r2_eave_y),
    ]
    fdraw.polygon(steep_roof_poly, fill=steep_roof_fill)
    ldraw.line(steep_roof_poly + [steep_roof_poly[0]], fill=white, width=max(3, px(4)))

    # 가파른 지붕 양옆으로 미끄러져 바닥 바깥에 쌓인 작은 재 더미
    left_shed_ash = [pt(514, g2_y), pt(530, g2_y - 24), pt(554, g2_y - 18), pt(572, g2_y)]
    right_shed_ash = [pt(830, g2_y), pt(848, g2_y - 18), pt(872, g2_y - 24), pt(888, g2_y)]
    fdraw.polygon(left_shed_ash, fill=ash_fill)
    fdraw.polygon(right_shed_ash, fill=ash_fill)
    ldraw.line(left_shed_ash, fill=ash_top, width=max(2, px(2)))
    ldraw.line(right_shed_ash, fill=ash_top, width=max(2, px(2)))

    # 양쪽 가파른 경사를 따라 미끄러져 내려가는 시안 화살표 2개 + 떨어지는 작은 재 조각
    _draw_bold_arrow([(676, 1068), (546, 1244)], fill_col=cyan_line, width_logical=8, head_len=24.0, head_half_w=13.0)
    _draw_bold_arrow([(726, 1068), (856, 1244)], fill_col=cyan_line, width_logical=8, head_len=24.0, head_half_w=13.0)
    for fx_s, fy_s in ((544, 1266), (558, 1280), (858, 1266), (844, 1280)):
        r_s = max(2, px(3.5))
        cx_s, cy_s = pt(fx_s, fy_s)
        fdraw.ellipse([(cx_s - r_s, cy_s - r_s), (cx_s + r_s, cy_s + r_s)], fill=ash_top)

    # 작은 통과 배지 (✓ — 추가 단어 없이 직관적 표시)
    b2_cx, b2_cy = 858, 1080
    fdraw.ellipse([pt(b2_cx - b_r, b2_cy - b_r), pt(b2_cx + b_r, b2_cy + b_r)], fill=badge_bg)
    ldraw.ellipse([pt(b2_cx - b_r, b2_cy - b_r), pt(b2_cx + b_r, b2_cy + b_r)], outline=cyan_line, width=max(2, px(3)))
    ldraw.line(
        [pt(b2_cx - 10, b2_cy + 1), pt(b2_cx - 3, b2_cy + 9), pt(b2_cx + 11, b2_cy - 8)],
        fill=cyan_line,
        width=max(3, px(4)),
        joint="curve",
    )

    # 3) 4개 라벨 → 대상 지시선 (겹침·관통 없음)
    # LAVA: 오른쪽 변에서 상류 용암 흐름으로
    lava_cy, lava_rect = label_boxes[0][2], label_boxes[0][3]
    _draw_leader([(lava_rect[2] + px(2), lava_cy)], (304, 668))

    # BARRIER: 윗변 중앙에서 비스듬한 방벽 중앙부로 수직 연결(건물 왼쪽 여유 공간 통과)
    bar_cx, bar_rect = label_boxes[1][1], label_boxes[1][3]
    t_bar = (bx_tr - (bar_cx / sx)) / (bx_tr - bx_bl)
    t_bar = max(0.15, min(0.85, t_bar))
    bar_target_x = bx_tr + b_vx * t_bar
    bar_target_y = by_tr + b_vy * t_bar
    _draw_leader([(bar_cx, bar_rect[1] - px(2))], (bar_target_x, bar_target_y))

    # ASH: 아랫변 중앙에서 완만한 지붕 위 두꺼운 재 더미 중앙으로
    ash_cx, ash_rect = label_boxes[2][1], label_boxes[2][3]
    _draw_leader([(ash_cx, ash_rect[3] + px(2))], (cx_r, 792))

    # ROOF: 왼쪽 변에서 건물 벽 왼쪽을 돌아 가파른 지붕 경사판 단면으로
    roof_cy, roof_rect = label_boxes[3][2], label_boxes[3][3]
    elbow_x_px = min(px(596), roof_rect[0] - px(14))
    _draw_leader([(roof_rect[0] - px(2), roof_cy), (elbow_x_px, roof_cy)], (596, 1212))

    # 4) 최상단 레이어: 통일된 박스 스타일·단일 큰 글자 크기(>=36px) 한 단어 라벨 4개
    border_w = max(2, px(3))
    for text, cx, cy, rect in label_boxes:
        tdraw.rectangle(
            [(rect[0], rect[1]), (rect[2], rect[3])],
            fill=LABEL_BOX_FILL_RGBA,
            outline=LABEL_BOX_BORDER_RGBA,
            width=border_w,
        )
        tdraw.text((cx, cy), text, fill=white, font=label_font, anchor="mm")

    out_img = Image.alpha_composite(
        Image.alpha_composite(Image.alpha_composite(base, fill_layer), line_layer),
        label_layer,
    )
    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    out_img.save(out_png, format="PNG")
    return out_png


def render_cross_section_diagram(
    out_png,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
    bg_alpha=DEFAULT_DIAGRAM_BG_ALPHA,
    variant=DIAGRAM_VARIANT_ARCTIC,
    labels=None,
):
    """크레딧 0, 코드로 그리는 9:16 단면 도해.

    variant:
      - 'arctic_air_gap' (기본, EP-001): GAP·STEEL LEGS·BEDROCK·ICE CLIFF + 세로 브래킷 + 바람 화살표
      - 'desert_windcatcher' (EP-002): WIND·EARTH·SHADE·AIRFLOW + 바람탑 공기 흐름 + 두꺼운 흙벽 열 저장
      - 'airform_dome' (EP-008): FABRIC·FOAM·STEEL·CONCRETE 4층 반구 단면 + 원형 콘크리트 링 기초 + 곡면 바람 화살표
      - 'lava_barrier' (EP-006): LAVA·BARRIER·ASH·ROOF 2칸 도해(왼쪽 방벽 평면도 + 오른쪽 지붕 단면 비교)
    선·화살표·해칭이 어떤 라벨 상자도 지나가지 않도록 사전에 경계를 계산해 회피한다.
    """
    norm_variant = str(variant or DIAGRAM_VARIANT_ARCTIC).strip().lower()
    if norm_variant not in DIAGRAM_VARIANTS:
        raise ValueError(f"지원하지 않는 단면 도해 variant입니다: {variant!r}")
    if norm_variant == DIAGRAM_VARIANT_WINDCATCHER:
        return _render_desert_windcatcher_diagram(
            out_png,
            width=width,
            height=height,
            bg_alpha=bg_alpha,
            labels=labels,
        )
    if norm_variant == DIAGRAM_VARIANT_AIRFORM_DOME:
        return _render_airform_dome_diagram(
            out_png,
            width=width,
            height=height,
            bg_alpha=bg_alpha,
            labels=labels,
        )
    if norm_variant == DIAGRAM_VARIANT_LAVA_BARRIER:
        return _render_lava_barrier_diagram(
            out_png,
            width=width,
            height=height,
            bg_alpha=bg_alpha,
            labels=labels,
        )

    from PIL import Image, ImageDraw  # noqa: PLC0415

    resolved_labels = [str(x).strip().upper() for x in (labels or DIAGRAM_LABELS)]
    if len(resolved_labels) != 4:
        resolved_labels = list(DIAGRAM_LABELS)
    lbl_gap, lbl_legs, lbl_bedrock, lbl_cliff = resolved_labels

    w = int(width)
    h = int(height)
    sx = w / 1080.0
    sy = h / 1920.0

    def px(x):
        return int(round(x * sx))

    def py(y):
        return int(round(y * sy))

    def pt(x, y):
        return (px(x), py(y))

    # 반투명 어두운 바탕 + 별도 레이어 알파 합성(채우기 → 선 → 라벨 순)
    base = Image.new("RGBA", (w, h), (8, 16, 28, int(bg_alpha)))
    fill_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    line_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    label_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fdraw = ImageDraw.Draw(fill_layer, "RGBA")
    ldraw = ImageDraw.Draw(line_layer, "RGBA")
    tdraw = ImageDraw.Draw(label_layer, "RGBA")

    white = (248, 252, 255, 255)
    white_soft = (225, 238, 250, 170)
    grid_col = (190, 220, 245, 32)
    cyan_line = (125, 220, 255, 255)
    ice_fill = (120, 200, 245, 44)
    ice_hatch = (175, 228, 255, 92)
    rock_fill = (145, 165, 190, 44)
    rock_hatch = (195, 212, 232, 82)
    steel_fill = (210, 228, 248, 72)
    mod_fill = (230, 242, 255, 26)
    warm_win_fill = (255, 214, 110, 115)
    warm_win_edge = (255, 228, 145, 245)

    # 단일 크기(>=32px) 폰트 + 동일 박스 모양/색(어두운 남색 바탕 + 2px 흰 테두리)
    label_font_px = max(32, py(DIAGRAM_LABEL_FONT_SIZE))
    label_font = _load_pil_font(label_font_px)
    box_h_px = max(56, py(58))
    pad_x_px = px(18)

    # 안전영역(위 자막 0~520, 오른쪽 12% >=950, 아래 20% >=1536) 안쪽 도해 캔버스: x=68..912, y=560..1480
    x0, y0, x1, y1 = 68, 560, 912, 1480

    # 주요 구조 좌표 (1080x1920 기준)
    deck_x0, deck_x1 = 338, 714
    deck_top_y, deck_bot_y = 992, 1028
    mod_x0, mod_y0, mod_x1, mod_y1 = 362, 792, 694, deck_top_y
    leg_xs = [382, 482, 582, 682]
    ground_y = 1196
    bedrock_y = 1244
    leg_foot_y = 1326
    bedrock_bot_y = 1460
    dim_x = 290

    # 라벨 4개 배치(GAP·STEEL LEGS·BEDROCK·ICE CLIFF) — 어떤 선·화살표·구조물도 지나가지 않는 깨끗한 위치
    label_specs = [
        (lbl_cliff, 742, 680),
        (lbl_gap, 180, (deck_bot_y + ground_y) // 2),
        (lbl_legs, 218, 1298),
        (lbl_bedrock, 564, 1404),
    ]

    # 4개 라벨의 실제 박스 경계(px) 및 회피 여유 영역을 먼저 계산
    label_boxes = []
    padded_exclude_rects = []
    margin_px = px(12)
    for text, lx, ly in label_specs:
        cx, cy = pt(lx, ly)
        tb = tdraw.textbbox((cx, cy), text, font=label_font, anchor="mm")
        bw = max(px(124), (tb[2] - tb[0]) + 2 * pad_x_px)
        half_w = bw // 2
        half_h = box_h_px // 2
        rect = (cx - half_w, cy - half_h, cx + half_w, cy + half_h)
        label_boxes.append((text, cx, cy, rect))
        padded_exclude_rects.append(
            (rect[0] - margin_px, rect[1] - margin_px, rect[2] + margin_px, rect[3] + margin_px)
        )

    def _hits_any_label(ax, ay, bx, by):
        return any(_segment_intersects_rect(ax, ay, bx, by, r) for r in padded_exclude_rects)

    # 배경 격자(라벨 상자 뒤는 통과하지 않게 생략) + 모서리 브래킷
    for gx in range(x0 + 60, x1, 60):
        a, b = pt(gx, y0 + 16), pt(gx, y1 - 16)
        if not _hits_any_label(a[0], a[1], b[0], b[1]):
            fdraw.line([a, b], fill=grid_col, width=1)
    for gy in range(y0 + 60, y1, 60):
        a, b = pt(x0 + 16, gy), pt(x1 - 16, gy)
        if not _hits_any_label(a[0], a[1], b[0], b[1]):
            fdraw.line([a, b], fill=grid_col, width=1)
    bracket = 26
    for bx, by, dx, dy in (
        (x0, y0, 1, 1),
        (x1, y0, -1, 1),
        (x0, y1, 1, -1),
        (x1, y1, -1, -1),
    ):
        ldraw.line([pt(bx, by), pt(bx + dx * bracket, by)], fill=white_soft, width=max(2, px(3)))
        ldraw.line([pt(bx, by), pt(bx, by + dy * bracket)], fill=white_soft, width=max(2, px(3)))

    # 1) 오른쪽 얼음 절벽(ICE CLIFF) + 파낸 홈(pocket)
    ice_poly = [
        pt(586, 616),
        pt(654, 602),
        pt(764, 594),
        pt(892, 590),
        pt(892, ground_y),
        pt(732, ground_y),
        pt(732, 766),
        pt(574, 766),
        pt(562, 694),
    ]
    fdraw.polygon(ice_poly, fill=ice_fill)
    for hx in range(596, 886, 32):
        a, b = pt(hx, 616), pt(min(888, hx + 22), 758)
        if not _hits_any_label(a[0], a[1], b[0], b[1]):
            fdraw.line([a, b], fill=ice_hatch, width=max(1, px(2)))
    for hy in range(792, ground_y - 6, 36):
        a, b = pt(740, hy), pt(886, max(774, hy - 42))
        if not _hits_any_label(a[0], a[1], b[0], b[1]):
            fdraw.line([a, b], fill=ice_hatch, width=max(1, px(2)))
    ldraw.line(ice_poly + [ice_poly[0]], fill=white, width=max(3, px(4)))

    # 2) 지면선(눈/얼음 지표) + 아래 암반층(BEDROCK)
    snow_pts = [pt(92, ground_y - 4), pt(220, ground_y), pt(348, ground_y), pt(732, ground_y)]
    ldraw.line(snow_pts, fill=white_soft, width=max(2, px(3)))
    bedrock_top = [
        pt(92, bedrock_y),
        pt(230, bedrock_y - 6),
        pt(368, bedrock_y + 4),
        pt(510, bedrock_y - 6),
        pt(650, bedrock_y + 4),
        pt(780, bedrock_y - 4),
        pt(892, bedrock_y),
    ]
    bedrock_poly = bedrock_top + [pt(892, bedrock_bot_y), pt(92, bedrock_bot_y)]
    fdraw.polygon(bedrock_poly, fill=rock_fill)
    for rx in range(118, 888, 44):
        a, b = pt(rx, bedrock_y + 8), pt(max(96, rx - 34), bedrock_bot_y - 6)
        if not _hits_any_label(a[0], a[1], b[0], b[1]):
            fdraw.line([a, b], fill=rock_hatch, width=max(1, px(2)))
    ldraw.line(bedrock_top, fill=white, width=max(3, px(4)))
    ldraw.line([pt(92, bedrock_bot_y), pt(892, bedrock_bot_y)], fill=white_soft, width=max(2, px(2)))

    # 3) 쇠기둥(STEEL LEGS): 바닥판 아래에서 빈 공간을 지나 암반 깊숙이 고정
    leg_half_w = 10
    for lx in leg_xs:
        fdraw.rectangle([pt(lx - leg_half_w, deck_bot_y), pt(lx + leg_half_w, leg_foot_y)], fill=steel_fill)
        ldraw.rectangle([pt(lx - leg_half_w, deck_bot_y), pt(lx + leg_half_w, leg_foot_y)], outline=white, width=max(2, px(3)))
        fdraw.rectangle([pt(lx - 20, leg_foot_y - 6), pt(lx + 20, leg_foot_y + 12)], fill=(235, 245, 255, 195))
        ldraw.rectangle([pt(lx - 20, leg_foot_y - 6), pt(lx + 20, leg_foot_y + 12)], outline=white, width=max(2, px(2)))

    # 4) 바닥판(데크): 쇠기둥 위 수평 구조판 + 트러스 대각선 (글자 라벨 없음)
    fdraw.rectangle([pt(deck_x0, deck_top_y), pt(deck_x1, deck_bot_y)], fill=steel_fill)
    for tx in range(deck_x0 + 18, deck_x1 - 24, 36):
        ldraw.line([pt(tx, deck_top_y), pt(tx + 18, deck_bot_y)], fill=white_soft, width=max(1, px(2)))
        ldraw.line([pt(tx + 18, deck_bot_y), pt(tx + 36, deck_top_y)], fill=white_soft, width=max(1, px(2)))
    ldraw.rectangle([pt(deck_x0, deck_top_y), pt(deck_x1, deck_bot_y)], outline=white, width=max(3, px(4)))

    # 5) 기지 모듈: 데크 위 연구동 + 창문 (글자 라벨 없음)
    fdraw.rectangle([pt(mod_x0, mod_y0), pt(mod_x1, mod_y1)], fill=mod_fill)
    ldraw.rectangle([pt(mod_x0, mod_y0), pt(mod_x1, mod_y1)], outline=white, width=max(3, px(4)))
    ldraw.line([pt((mod_x0 + mod_x1) // 2, mod_y0), pt((mod_x0 + mod_x1) // 2, mod_y1)], fill=white_soft, width=max(2, px(2)))
    ldraw.line([pt(mod_x0 - 10, mod_y0), pt(mod_x1 + 10, mod_y0)], fill=white, width=max(3, px(4)))
    for wx in (384, 448, 548, 612):
        fdraw.rectangle([pt(wx, 852), pt(wx + 44, 910)], fill=warm_win_fill)
        ldraw.rectangle([pt(wx, 852), pt(wx + 44, 910)], outline=warm_win_edge, width=max(2, px(3)))

    # 6) 데크 밑면~지면 사이 세로 브래킷 1개 (GAP 치수 표시, 라벨·화살표와 겹침 없음)
    gap_y0 = deck_bot_y + 2
    gap_y1 = ground_y - 2
    bracket_tick = 18
    ldraw.line([pt(dim_x, gap_y0), pt(dim_x, gap_y1)], fill=cyan_line, width=max(3, px(4)))
    ldraw.line([pt(dim_x, gap_y0), pt(dim_x + bracket_tick, gap_y0)], fill=cyan_line, width=max(3, px(4)))
    ldraw.line([pt(dim_x, gap_y1), pt(dim_x + bracket_tick, gap_y1)], fill=cyan_line, width=max(3, px(4)))

    # 바람 화살표 3줄(글자 없음): 브래킷 오른쪽(x=304)에서 시작해 빈 공간·쇠기둥 사이를 통과
    arrow_ys = (
        deck_bot_y + int((ground_y - deck_bot_y) * 0.26),
        deck_bot_y + int((ground_y - deck_bot_y) * 0.50),
        deck_bot_y + int((ground_y - deck_bot_y) * 0.74),
    )
    for idx_a, ay in enumerate(arrow_ys):
        ax0 = 316
        ax1 = 710 if idx_a == 1 else 656
        ldraw.line([pt(ax0, ay), pt(ax1 - 20, ay)], fill=cyan_line, width=max(3, px(5)))
        ldraw.polygon(
            [pt(ax1, ay), pt(ax1 - 26, ay - 12), pt(ax1 - 26, ay + 12)],
            fill=cyan_line,
        )

    # STEEL LEGS 라벨 오른쪽 끝에서 가장 가까운 수직 기둥(leg_xs[0]) 외곽까지만 짧은 수평 지시선 연결(관통 없음)
    legs_rect = label_boxes[2][3]
    legs_cy = label_boxes[2][2]
    leg0_left_px = px(leg_xs[0] - leg_half_w)
    if leg0_left_px > legs_rect[2] + px(6):
        ldraw.line([(legs_rect[2] + px(2), legs_cy), (leg0_left_px - px(2), legs_cy)], fill=white, width=max(2, px(3)))
        dot_r = max(3, px(5))
        ldraw.rectangle(
            [(leg0_left_px - dot_r, legs_cy - dot_r), (leg0_left_px + dot_r // 2, legs_cy + dot_r)],
            fill=white,
        )

    # 7) 최상단 레이어: 통일된 박스 모양·색·단일 글자 크기(>=32px) 라벨 4개만 표시
    border_w = max(2, px(2))
    for text, cx, cy, rect in label_boxes:
        tdraw.rectangle(
            [(rect[0], rect[1]), (rect[2], rect[3])],
            fill=LABEL_BOX_FILL_RGBA,
            outline=LABEL_BOX_BORDER_RGBA,
            width=border_w,
        )
        tdraw.text((cx, cy), text, fill=white, font=label_font, anchor="mm")

    out_img = Image.alpha_composite(
        Image.alpha_composite(Image.alpha_composite(base, fill_layer), line_layer),
        label_layer,
    )
    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    out_img.save(out_png, format="PNG")
    return out_png


def compute_overlay_layout_geometry(
    layout=DEFAULT_OVERLAY_LAYOUT,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
    subtitle_pos_ratio=DEFAULT_SUBTITLE_POS_RATIO,
    split_axis=DEFAULT_SPLIT_AXIS,
    position=DEFAULT_INSET_POSITION,
):
    """오버레이 layout(full/inset/split/reveal_end)별 배치 좌표와 안전영역 내 도해 콘텐츠 영역을 계산."""
    w = int(width)
    h = int(height)
    norm_layout = str(layout or DEFAULT_OVERLAY_LAYOUT).strip().lower()
    if norm_layout not in OVERLAY_LAYOUTS:
        raise ValueError(f"지원하지 않는 overlay layout입니다: {layout!r}")
    norm_axis = str(split_axis or DEFAULT_SPLIT_AXIS).strip().lower()
    if norm_axis not in SPLIT_AXES:
        raise ValueError(f"지원하지 않는 split_axis입니다: {split_axis!r}")
    norm_pos = str(position or DEFAULT_INSET_POSITION).strip().lower()
    if norm_pos not in INSET_POSITIONS:
        raise ValueError(f"지원하지 않는 overlay position입니다: {position!r}")

    sub_bounds = compute_subtitle_block_bounds(
        width=w,
        height=h,
        subtitle_pos_ratio=DEFAULT_SUBTITLE_POS_RATIO if subtitle_pos_ratio is None else float(subtitle_pos_ratio),
        line_count=SUBTITLE_MAX_LINES,
    )
    top_safe_px = int(math.ceil(h * TOP_SAFE_RATIO))
    bottom_safe_px = int(math.floor(h * (1.0 - BOTTOM_SAFE_RATIO)))
    right_safe_px = int(math.floor(w * (1.0 - RIGHT_SAFE_RATIO)))

    # full/reveal_end 도해 내부 콘텐츠 영역 (render_cross_section_diagram 안전 캔버스 x=68..912, y=560..1480)
    full_content = (
        int(round(68 * w / 1080.0)),
        int(round(560 * h / 1920.0)),
        int(round(912 * w / 1080.0)),
        int(round(1480 * h / 1920.0)),
    )

    if norm_layout in ("full", "reveal_end"):
        return {
            "layout": norm_layout,
            "x": 0,
            "y": 0,
            "panel_w": w,
            "panel_h": h,
            "content_box": full_content,
            "top_safe_px": top_safe_px,
            "bottom_safe_px": bottom_safe_px,
            "right_safe_px": right_safe_px,
            "subtitle_bottom_y": sub_bounds["bottom_y"],
        }

    if norm_layout == "inset":
        # 작은 도해 창(약 42% 폭): position(top_right/top_left/mid_left) 배치, 자막 아래·오른쪽 12%·아래 20% 회피
        inset_w = max(120, int(round(w * INSET_WIDTH_RATIO / 2.0)) * 2)
        inset_w = min(inset_w, (right_safe_px - 40) // 2 * 2)
        inset_h = max(120, int(round(inset_w * 1.08 / 2.0)) * 2)
        right_x = max(24, right_safe_px - 10 - inset_w)
        left_x = min(right_x, max(24, (int(round(w * 0.04)) // 2) * 2))
        min_y = max(int(round(h * 0.225)), sub_bounds["bottom_y"] + 24)
        max_y = max(min_y, bottom_safe_px - 16 - inset_h)
        if norm_pos == "top_left":
            x = left_x
            y = min(min_y, max_y)
        elif norm_pos == "mid_left":
            x = left_x
            y = min(max_y, max(min_y, (min_y + max_y) // 2))
        else:
            x = right_x
            y = min(min_y, max_y)
        if y + inset_h > bottom_safe_px - 12:
            inset_h = max(120, ((bottom_safe_px - 12 - y) // 2) * 2)
        return {
            "layout": "inset",
            "position": norm_pos,
            "x": x,
            "y": y,
            "panel_w": inset_w,
            "panel_h": inset_h,
            "content_box": (x, y, x + inset_w, y + inset_h),
            "top_safe_px": top_safe_px,
            "bottom_safe_px": bottom_safe_px,
            "right_safe_px": right_safe_px,
            "subtitle_bottom_y": sub_bounds["bottom_y"],
        }

    # split: vertical(위 영상 / 아래 도해) 또는 horizontal(왼쪽 영상 / 오른쪽 도해)
    if norm_axis == "vertical":
        split_y = (h // 4) * 2
        panel_h = h - split_y
        safe_x0 = max(36, int(round(w * 0.04)))
        safe_x1 = right_safe_px - 16
        safe_y0_abs = split_y + 20
        safe_y1_abs = bottom_safe_px - 16
        avail_w = max(80, safe_x1 - safe_x0)
        avail_h = max(80, safe_y1_abs - safe_y0_abs)
        src_aspect = 876.0 / 952.0
        if avail_w / float(avail_h) > src_aspect:
            diag_h = avail_h
            diag_w = int(round(diag_h * src_aspect))
        else:
            diag_w = avail_w
            diag_h = int(round(diag_w / src_aspect))
        cx0 = safe_x0 + (avail_w - diag_w) // 2
        cy0_abs = safe_y0_abs + (avail_h - diag_h) // 2
        video_crop_y = int(round((h - split_y) * 0.375))
        return {
            "layout": "split",
            "split_axis": "vertical",
            "x": 0,
            "y": split_y,
            "panel_w": w,
            "panel_h": panel_h,
            "video_x": 0,
            "video_y": 0,
            "video_w": w,
            "video_h": split_y,
            "video_crop_x": 0,
            "video_crop_y": video_crop_y,
            "content_box": (cx0, cy0_abs, cx0 + diag_w, cy0_abs + diag_h),
            "panel_content_box": (cx0, cy0_abs - split_y, cx0 + diag_w, cy0_abs - split_y + diag_h),
            "top_safe_px": top_safe_px,
            "bottom_safe_px": bottom_safe_px,
            "right_safe_px": right_safe_px,
            "subtitle_bottom_y": sub_bounds["bottom_y"],
        }

    # horizontal split: 왼쪽 영상(0..w/2), 오른쪽 도해(w/2..w) — 오른쪽 12%·위 자막·아래 20% 회피
    split_x = (w // 4) * 2
    panel_w = w - split_x
    safe_x0_abs = split_x + 14
    safe_x1_abs = right_safe_px - 10
    safe_y0_abs = max(int(round(h * 0.23)), sub_bounds["bottom_y"] + 28)
    safe_y1_abs = bottom_safe_px - 24
    avail_w = max(80, safe_x1_abs - safe_x0_abs)
    avail_h = max(80, safe_y1_abs - safe_y0_abs)
    src_aspect = 876.0 / 952.0
    if avail_w / float(avail_h) > src_aspect:
        diag_h = avail_h
        diag_w = int(round(diag_h * src_aspect))
    else:
        diag_w = avail_w
        diag_h = int(round(diag_w / src_aspect))
    cx0_abs = safe_x0_abs + (avail_w - diag_w) // 2
    cy0_abs = safe_y0_abs + (avail_h - diag_h) // 2
    video_crop_x = (w - split_x) // 2
    return {
        "layout": "split",
        "split_axis": "horizontal",
        "x": split_x,
        "y": 0,
        "panel_w": panel_w,
        "panel_h": h,
        "video_x": 0,
        "video_y": 0,
        "video_w": split_x,
        "video_h": h,
        "video_crop_x": video_crop_x,
        "video_crop_y": 0,
        "content_box": (cx0_abs, cy0_abs, cx0_abs + diag_w, cy0_abs + diag_h),
        "panel_content_box": (cx0_abs - split_x, cy0_abs, cx0_abs - split_x + diag_w, cy0_abs + diag_h),
        "top_safe_px": top_safe_px,
        "bottom_safe_px": bottom_safe_px,
        "right_safe_px": right_safe_px,
        "subtitle_bottom_y": sub_bounds["bottom_y"],
    }


def render_overlay_diagram_for_layout(
    out_png,
    layout=DEFAULT_OVERLAY_LAYOUT,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
    bg_alpha=DEFAULT_DIAGRAM_BG_ALPHA,
    variant=DIAGRAM_VARIANT_ARCTIC,
    labels=None,
    subtitle_pos_ratio=DEFAULT_SUBTITLE_POS_RATIO,
    split_axis=DEFAULT_SPLIT_AXIS,
    position=DEFAULT_INSET_POSITION,
):
    """layout(full/inset/split/reveal_end)에 맞는 도해 PNG 생성."""
    norm_layout = str(layout or DEFAULT_OVERLAY_LAYOUT).strip().lower()
    if norm_layout == "full":
        return render_cross_section_diagram(
            out_png,
            width=width,
            height=height,
            bg_alpha=bg_alpha,
            variant=variant,
            labels=labels,
        )

    from PIL import Image, ImageDraw  # noqa: PLC0415

    resampling = getattr(Image, "Resampling", Image).LANCZOS
    geom = compute_overlay_layout_geometry(
        layout=norm_layout,
        width=width,
        height=height,
        subtitle_pos_ratio=subtitle_pos_ratio,
        split_axis=split_axis,
        position=position,
    )

    if norm_layout == "reveal_end":
        render_cross_section_diagram(
            out_png,
            width=width,
            height=height,
            bg_alpha=bg_alpha,
            variant=variant,
            labels=labels,
        )
        with Image.open(out_png) as im:
            canvas = im.convert("RGBA")
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.rectangle([(0, 0), (max(3, int(round(width * 0.004))), int(height))], fill=(125, 220, 255, 235))
        canvas.save(out_png, format="PNG")
        return out_png

    # inset / split: 고해상도 단면 도해를 생성한 뒤 도해 핵심 캔버스(52..928, 544..1496)를 잘라 배치
    panel_alpha = min(250, max(int(bg_alpha), 236))
    with tempfile.TemporaryDirectory(prefix="diagram_layout_") as td:
        full_png = os.path.join(td, "full.png")
        render_cross_section_diagram(
            full_png,
            width=TARGET_WIDTH,
            height=TARGET_HEIGHT,
            bg_alpha=panel_alpha,
            variant=variant,
            labels=labels,
        )
        with Image.open(full_png) as full_im:
            cropped = full_im.convert("RGBA").crop((52, 544, 928, 1496))

    pw = geom["panel_w"]
    ph = geom["panel_h"]
    panel = Image.new("RGBA", (pw, ph), (8, 16, 28, panel_alpha))
    draw = ImageDraw.Draw(panel, "RGBA")

    if norm_layout == "inset":
        pad = 6
        inner_w = max(32, pw - 2 * pad)
        inner_h = max(32, ph - 2 * pad)
        resized = cropped.resize((inner_w, inner_h), resampling)
        panel.paste(resized, (pad, pad), resized)
        draw.rectangle([(0, 0), (pw - 1, ph - 1)], outline=(125, 220, 255, 245), width=3)
        draw.rectangle([(3, 3), (pw - 4, ph - 4)], outline=(248, 252, 255, 210), width=1)
    else:
        # split
        pcx0, pcy0, pcx1, pcy1 = geom["panel_content_box"]
        dw = max(32, pcx1 - pcx0)
        dh = max(32, pcy1 - pcy0)
        resized = cropped.resize((dw, dh), resampling)
        panel.paste(resized, (pcx0, pcy0), resized)
        if geom.get("split_axis") == "horizontal":
            draw.rectangle([(0, 0), (3, ph - 1)], fill=(248, 252, 255, 240))
        else:
            draw.rectangle([(0, 0), (pw - 1, 3)], fill=(248, 252, 255, 240))

    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    panel.save(out_png, format="PNG")
    return out_png


def write_timelapse_ass(
    ass_path,
    narration_tracks,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
    max_chars=SUBTITLE_MAX_CHARS,
    font_name=None,
    subtitle_pos_ratio=None,
    max_subtitle_chunk_sec=None,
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

        # E: 2초 넘는 자막만 자연스러운 끊는 곳에서 2개로 분할(내레이션 문장은 그대로 유지)
        if max_subtitle_chunk_sec is not None and dur > float(max_subtitle_chunk_sec) + 1e-3:
            phrases = split_subtitle_at_natural_break(
                text,
                duration_sec=dur,
                max_chunk_sec=float(max_subtitle_chunk_sec),
                max_chars=max_chars,
            )
            chunks = []
            for ph in phrases:
                ph_lines = wrap_subtitle_lines(ph, max_chars=max_chars)
                for i in range(0, len(ph_lines), SUBTITLE_MAX_LINES):
                    chunks.append(ph_lines[i:i + SUBTITLE_MAX_LINES])
        else:
            lines = wrap_subtitle_lines(text, max_chars=max_chars)
            if not lines:
                continue
            # 한 줄 우선, 한 화면 최대 2줄까지만 표시(3줄 이상은 2줄씩 분할)
            chunks = [lines[i:i + SUBTITLE_MAX_LINES] for i in range(0, len(lines), SUBTITLE_MAX_LINES)]
        if not chunks:
            continue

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


def _synthesize_edge_tts(text, out_mp3, voice, rate=None):
    """저장소 기본 무료 음성(edge-tts)으로 영어 MP3 생성 (rate 예: '-8%')."""
    edge_bin = shutil.which("edge-tts")
    norm_rate = normalize_tts_rate(rate) if rate is not None else None
    rate_args = [f"--rate={norm_rate}"] if norm_rate and norm_rate not in ("+0%", "-0%", "0%") else []
    if edge_bin:
        cmd = [edge_bin, "--voice", voice, *rate_args, "--text", text, "--write-media", out_mp3]
    elif importlib.util.find_spec("edge_tts") is not None:
        cmd = [sys.executable, "-m", "edge_tts", "--voice", voice, *rate_args, "--text", text, "--write-media", out_mp3]
    else:
        raise FileNotFoundError("edge-tts가 설치되어 있지 않습니다.")
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if p.returncode != 0 or not os.path.isfile(out_mp3) or os.path.getsize(out_mp3) < 500:
        raise RuntimeError(f"edge-tts 실패: {(p.stderr or p.stdout)[-240:]}")
    return {"path": out_mp3, "engine": "edge-tts", "voice": voice, "rate": norm_rate or DEFAULT_TTS_RATE}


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


def synthesize_narration_line(text, out_prefix, voice=DEFAULT_TTS_VOICE, rate=None):
    """무료·키 없는 영어 음성 합성 (edge-tts → gTTS → Windows SAPI → espeak-ng 순)."""
    errors = []
    mp3_path = f"{out_prefix}.mp3"
    wav_path = f"{out_prefix}.wav"

    try:
        return _synthesize_edge_tts(text, mp3_path, voice, rate=rate)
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


def compute_segment_windows(
    durations,
    crossfade_sec,
    loop_mode,
    loop_fade_sec,
    speed_factor=1.0,
    opening_offset_sec=0.0,
):
    """합쳐진 타임라인 상에서 각 클립(구간)의 [시작, 종료] 시각(초) 계산."""
    n = len(durations)
    cf = float(crossfade_sec)
    lf = float(loop_fade_sec) if loop_mode == "crossfade" else 0.0
    inv_speed = 1.0 / float(speed_factor or 1.0)
    open_off = max(0.0, float(opening_offset_sec or 0.0))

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
        windows.append((round((s + open_off) * inv_speed, 4), round((e + open_off) * inv_speed, 4)))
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


def compute_beat_metrics(tracks, total_duration_sec, resolved_overlays=None):
    """비트별 음성 길이·공백·무음 합계·배율/기준점/움직임·1.15배 초과 비트를 집계."""
    total_dur = max(0.0, float(total_duration_sec))
    rows = []
    intervals = []
    intra_gaps = []
    boundary_gaps = []
    all_gaps = []
    overflow_beats = []
    overflow_clips = set()
    ov_list = list(resolved_overlays or [])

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
            else:
                boundary_gaps.append(gap_before)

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

        bi = tr.get("beat_index", idx)
        mot = tr.get("motion")
        if mot:
            mtype = mot.get("type")
            mrate = float(mot.get("rate_per_sec", 0.0))
            if mtype == "hold":
                mot_desc = "hold"
            elif mtype == "push_in":
                mot_desc = f"push_in (+{mrate * 100:.0f}%/s)"
            elif mtype == "pull_out":
                mot_desc = f"pull_out (-{mrate * 100:.0f}%/s)"
            elif mtype == "pan_left":
                mot_desc = f"pan_left (←{mrate * 100:.0f}%/s)"
            elif mtype == "pan_right":
                mot_desc = f"pan_right (→{mrate * 100:.0f}%/s)"
            else:
                mot_desc = str(mtype)
        else:
            mot_desc = None
        matched_ov = [
            (
                f"{ov.get('type') or ov.get('id')}:{ov.get('layout')}"
                if ov.get("layout") and ov.get("layout") != DEFAULT_OVERLAY_LAYOUT
                else (ov.get("type") or ov.get("id"))
            )
            for ov in ov_list
            if ov.get("start_beat") is not None and ov.get("end_beat") is not None and ov["start_beat"] <= bi <= ov["end_beat"]
        ]

        rows.append(
            {
                "beat_index": bi,
                "clip": clip,
                "start_sec": round(st, 3),
                "end_sec": round(en, 3),
                "raw_duration_sec": tr.get("raw_duration_sec"),
                "duration_sec": round(en - st, 3),
                "speed_factor": tr.get("speed_factor", 1.0),
                "gap_before_sec": gap_before,
                "gap_type": gap_type,
                "punch_scale": tr.get("punch_scale", 1.0),
                "anchor_y": tr.get("anchor_y"),
                "motion": mot_desc,
                "source": tr.get("source"),
                "overlay": ",".join(matched_ov) if matched_ov else None,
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
        "max_boundary_gap_sec": round(max(boundary_gaps), 3) if boundary_gaps else 0.0,
        "max_all_gap_sec": round(max(all_gaps), 3) if all_gaps else 0.0,
        "intra_gaps_over_0_4s": sum(1 for g in intra_gaps if g > MAX_BEAT_GAP_SEC + 1e-3),
        "boundary_gaps_over_0_6s": sum(1 for g in boundary_gaps if g > 0.60 + 1e-3),
        "all_gaps_over_0_4s": sum(1 for g in all_gaps if g > MAX_BEAT_GAP_SEC + 1e-3),
        "overflow_beat_count": len(overflow_beats),
        "overflow_clips": sorted(overflow_clips),
        "overflow_beats": overflow_beats,
        "fit_status": "failed" if overflow_beats else "pass",
        "beats": rows,
    }


def format_beat_metrics_markdown(metrics):
    """비트별 음성 길이·공백·배속·배율·기준점·움직임·라벨 표를 마크다운으로 포맷."""
    ov_clips = metrics.get("overflow_clips") or []
    ov_desc = (
        ", ".join(
            f"beat {b['beat_index']} (clip {b['clip']}, needed {b.get('needed_speed')}x, +{b.get('overflow_sec')}s)"
            for b in (metrics.get("overflow_beats") or [])
        )
        if ov_clips
        else "없음 (0개)"
    )
    tts_rate = metrics.get("tts_rate")
    tts_rate_line = (
        f"- **TTS Rate**: `{tts_rate}` ({tts_rate_to_multiplier(tts_rate):.2f}x)"
        if tts_rate
        else "- **TTS Rate**: `+0%` (1.00x)"
    )
    lines = [
        "## Beat Audio & Gap Metrics",
        "",
        f"- **Total Duration**: `{metrics.get('total_duration_sec')}s`",
        f"- **Total Speech / Silence**: `{metrics.get('total_speech_sec')}s` / `{metrics.get('total_silence_sec')}s` ({metrics.get('silence_ratio_pct')}%)",
        f"- **Tail Silence**: `{metrics.get('tail_silence_sec', 0.0)}s`",
        tts_rate_line,
        f"- **Max Intra-clip Gap**: `{metrics.get('max_intra_clip_gap_sec')}s` (over 0.4s: `{metrics.get('intra_gaps_over_0_4s')}`)",
        f"- **Max Clip-Boundary Gap**: `{metrics.get('max_boundary_gap_sec', 0.0)}s` (over 0.6s: `{metrics.get('boundary_gaps_over_0_6s', 0)}`)",
        f"- **Max Inter-beat Gap (all)**: `{metrics.get('max_all_gap_sec')}s` (over 0.4s: `{metrics.get('all_gaps_over_0_4s')}`)",
        f"- **1.15x Overflow Beats**: {ov_desc} (status: `{metrics.get('fit_status')}`)",
        "",
        "| Beat | Clip | Start (s) | End (s) | Raw (s) | Fit (s) | Speed | Gap Before (s) | Gap Type | Scale | Anchor Y | Motion | Source/Overlay | Callout | Status | Text |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---|---|---|---|---|",
    ]
    for row in metrics.get("beats") or []:
        co = f"{row['callout']} ({row['callout_kind']})" if row.get("callout") else "-"
        ay = f"{int(round(row['anchor_y'] * 100))}%" if row.get("anchor_y") is not None else "bottom"
        mot = row.get("motion") or "static"
        src_parts = [x for x in (row.get("source"), row.get("overlay")) if x]
        src_ov = " + ".join(src_parts) if src_parts else "-"
        txt = str(row.get("text") or "").replace("|", "\\|")
        lines.append(
            f"| {row['beat_index']} | {row['clip']} | {row['start_sec']:.3f} | {row['end_sec']:.3f} | "
            f"{row.get('raw_duration_sec', 0.0):.3f} | {row['duration_sec']:.3f} | {row['speed_factor']:.2f}x | "
            f"{row['gap_before_sec']:.3f} | {row['gap_type']} | {row['punch_scale']:.2f}x | {ay} | {mot} | {src_ov} | {co} | {row['fit_status']} | {txt} |"
        )
    return "\n".join(lines) + "\n"


def synthesize_raw_beat_items(norm_beats, work_dir, voice=DEFAULT_TTS_VOICE, tts_fn=None, tts_rate=None):
    """모든 비트의 음성을 1회 합성·무음 제거·길이 측정해 클립별로 묶어 반환."""
    by_clip = {}
    for b in norm_beats:
        bi = b["beat_index"]
        raw_prefix = os.path.join(work_dir, f"beat_{bi}_raw")
        if tts_fn is not None:
            tts_res = tts_fn(b["text"], raw_prefix, voice)
        else:
            tts_res = synthesize_narration_line(b["text"], raw_prefix, voice, rate=tts_rate)
        trimmed_wav = os.path.join(work_dir, f"beat_{bi}_trim.wav")
        normalize_and_trim_speech(tts_res["path"], trimmed_wav)
        raw_dur = probe_audio_duration(trimmed_wav)
        by_clip.setdefault(b["clip"], []).append(
            {
                "beat": b,
                "trimmed_wav": trimmed_wav,
                "raw_dur": raw_dur,
                "engine": tts_res["engine"],
                "voice": tts_res["voice"],
            }
        )
    return by_clip


def compute_tightened_clip_speeds(
    raw_durations,
    raw_items_by_clip,
    base_windows,
    max_gap_sec=DEFAULT_BEAT_GAP_MAX_SEC,
    boundary_gap_max_sec=0.60,
    tail_silence_max_sec=None,
    max_clip_speed=MAX_CLIP_TIMELAPSE_SPEED,
):
    """클립 경계 무음 공백과 끝 꼬리 무음을 설정 상한 이하로 줄이기 위한 클립별 완만한 타임랩스 배속(1.0~max_clip_speed) 계산."""
    n = len(raw_durations)
    speeds = [1.0] * n
    if (not boundary_gap_max_sec and tail_silence_max_sec is None) or not raw_items_by_clip:
        return speeds

    gap_cap = min(float(max_gap_sec), MAX_BEAT_GAP_SEC)
    b_cap = float(boundary_gap_max_sec) if boundary_gap_max_sec is not None else 0.60
    # 다음 클립 시작 패딩(0.05s) + FFmpeg 프레임 반올림 여유(0.04s)를 감안해 클립 끝 꼬리 목표 설정
    target_tail_mid = max(0.05, b_cap - BEAT_EDGE_PAD_SEC - 0.04)
    if tail_silence_max_sec is not None:
        # 끝 프레임 인코딩 패딩(약 0.03~0.05s)을 감안해 설정 상한 이하 보장
        target_tail_last = max(0.05, float(tail_silence_max_sec) - 0.06)
    else:
        target_tail_last = DEFAULT_TAIL_SILENCE_MAX_SEC

    for i in range(n):
        items = raw_items_by_clip.get(i) or []
        if not items:
            continue
        k = len(items)
        speech_sum = sum(float(x["raw_dur"]) for x in items)
        intra_sum = max(0, k - 1) * gap_cap
        win_len = max(0.1, float(base_windows[i][1]) - float(base_windows[i][0]))
        tail_pad = target_tail_last if i == n - 1 else target_tail_mid
        needed_win = BEAT_EDGE_PAD_SEC + speech_sum + intra_sum + tail_pad
        excess = win_len - needed_win
        if excess > 0.02:
            orig_d = float(raw_durations[i])
            min_d = orig_d / float(max_clip_speed)
            target_d = max(min_d, orig_d - excess)
            speeds[i] = round(min(float(max_clip_speed), orig_d / max(0.5, target_d)), 4)
    return speeds


def prepare_beat_tracks(
    beats,
    windows,
    work_dir,
    voice=DEFAULT_TTS_VOICE,
    max_speed=MAX_NARRATION_SPEED,
    max_gap_sec=DEFAULT_BEAT_GAP_MAX_SEC,
    punch_scale=DEFAULT_PUNCH_SCALE,
    zoom_tiers=None,
    anchor_y_tiers=None,
    tts_fn=None,
    tts_rate=None,
    fail_on_overflow=True,
    raw_items_by_clip=None,
):
    """비트 배열을 클립별 구간 안에 순서대로 합성·배치(공백 <=max_gap_sec, 최대 1.15배, 초과 시 자르지 않고 실패)."""
    if not beats:
        return []
    norm_beats = normalize_beats(beats, clip_count=len(windows))
    framings = assign_beat_framing(
        norm_beats,
        punch_scale=punch_scale,
        zoom_tiers=zoom_tiers,
        anchor_y_tiers=anchor_y_tiers,
    )
    framing_by_idx = {b["beat_index"]: fr for b, fr in zip(norm_beats, framings)}

    if raw_items_by_clip is None:
        raw_items_by_clip = synthesize_raw_beat_items(
            norm_beats, work_dir, voice=voice, tts_fn=tts_fn, tts_rate=tts_rate
        )

    tracks = []
    for clip_idx, (win_start, win_end) in enumerate(windows):
        raw_items = raw_items_by_clip.get(clip_idx) or []
        if not raw_items:
            continue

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
            fr = framing_by_idx[bi]
            callout_copy = dict(b["callout"]) if b["callout"] else None
            motion_copy = dict(fr["motion"]) if fr.get("motion") else None
            tracks.append(
                {
                    "index": bi,
                    "beat_index": bi,
                    "clip": clip_idx,
                    "text": b["text"],
                    "callout": callout_copy,
                    "punch_scale": round(float(fr["scale"]), 4),
                    "anchor_y": fr["anchor_y"],
                    "motion": motion_copy,
                    "source": b.get("source"),
                    "source_start": b.get("source_start"),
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


def resolve_overlay_timings(overlays, tracks, expected_dur, segment_windows=None):
    """overlays 설정(start_beat~end_beat, duration_sec, layout)을 실제 타임라인 [start_sec, end_sec]로 확정."""
    if not overlays or not tracks:
        return []
    by_bi = {tr.get("beat_index", idx): idx for idx, tr in enumerate(tracks)}
    resolved = []
    for ov in overlays:
        layout = str(ov.get("layout") or DEFAULT_OVERLAY_LAYOUT).strip().lower()
        position = str(ov.get("position") or DEFAULT_INSET_POSITION).strip().lower()
        split_axis = str(ov.get("split_axis") or DEFAULT_SPLIT_AXIS).strip().lower()
        sb = ov.get("start_beat")
        eb = ov.get("end_beat")
        dur_req = float(ov.get("duration_sec", DEFAULT_DIAGRAM_DURATION_SEC))

        if layout == "reveal_end" and sb is None:
            # 마지막 클립 끝 구간에서 도해가 밀려 들어오도록 자동 배치
            if segment_windows:
                last_clip_start = float(segment_windows[-1][0])
            else:
                max_clip = max((tr.get("clip", 0) for tr in tracks), default=0)
                last_clip_tracks = [tr for tr in tracks if tr.get("clip", 0) == max_clip]
                last_clip_start = (
                    float(last_clip_tracks[0]["start_sec"])
                    if last_clip_tracks
                    else max(0.0, float(expected_dur) - dur_req)
                )
            end_sec = float(expected_dur)
            start_sec = max(last_clip_start, end_sec - dur_req)
            if end_sec <= start_sec + 0.1:
                continue
            overlapping_bis = [
                tr.get("beat_index", idx)
                for idx, tr in enumerate(tracks)
                if float(tr["end_sec"]) > start_sec and float(tr["start_sec"]) < end_sec
            ]
            resolved_sb = overlapping_bis[0] if overlapping_bis else tracks[-1].get("beat_index", len(tracks) - 1)
            resolved_eb = overlapping_bis[-1] if overlapping_bis else tracks[-1].get("beat_index", len(tracks) - 1)
        else:
            if sb not in by_bi or eb not in by_bi:
                continue
            s_idx = by_bi[sb]
            e_idx = by_bi[eb]
            start_sec = float(tracks[s_idx]["start_sec"])
            next_after_end = (
                float(tracks[e_idx + 1]["start_sec"])
                if e_idx + 1 < len(tracks)
                else float(expected_dur)
            )
            max_span_end = min(float(expected_dur), next_after_end)
            end_sec = min(max_span_end, start_sec + dur_req)
            if end_sec <= start_sec + 0.1:
                continue
            resolved_sb = sb
            resolved_eb = eb

        resolved.append(
            {
                "id": ov["id"],
                "type": ov["type"],
                "layout": layout,
                "position": position,
                "split_axis": split_axis,
                "variant": ov.get("variant", DIAGRAM_VARIANT_ARCTIC),
                "labels": list(ov.get("labels") or DIAGRAM_LABELS_BY_VARIANT.get(ov.get("variant", DIAGRAM_VARIANT_ARCTIC), DIAGRAM_LABELS)),
                "start_beat": resolved_sb,
                "end_beat": resolved_eb,
                "start_sec": round(start_sec, 3),
                "end_sec": round(end_sec, 3),
                "duration_sec": round(end_sec - start_sec, 3),
                "bg_alpha": ov.get("bg_alpha", DEFAULT_DIAGRAM_BG_ALPHA),
            }
        )
    return resolved


def build_alt_source_filters(
    in_label,
    out_label,
    tracks,
    expected_dur,
    source_input_map,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
    opening_offset_sec=0.0,
):
    """beats[].source('clip_N' 또는 'alt_low' 등) + source_start로 해당 비트 화면만 교체하는 FFmpeg 필터 생성."""
    if not tracks or not source_input_map:
        return [], in_label

    splices = []
    running_offsets = {}
    open_off = max(0.0, float(opening_offset_sec or 0.0))
    for idx, tr in enumerate(tracks):
        src = tr.get("source")
        if not src:
            continue
        default_slot = f"clip_{tr.get('clip')}"
        explicit_start = tr.get("source_start")
        if src == default_slot and explicit_start is None:
            continue
        if src not in source_input_map:
            raise ValueError(f"beats[{tr.get('beat_index', idx)}].source={src!r} 입력을 찾지 못했습니다.")

        cut_start = open_off if idx == 0 else float(tr["start_sec"])
        cut_end = float(tracks[idx + 1]["start_sec"]) if idx + 1 < len(tracks) else float(expected_dur)
        slot_dur = cut_end - cut_start
        if slot_dur <= 1e-3:
            continue

        if explicit_start is not None:
            src_start = float(explicit_start)
        elif idx > 0 and tracks[idx - 1].get("source") == src and src in running_offsets:
            # 연속된 비트가 같은 alt 소스를 쓰면 이어서 재생
            src_start = running_offsets[src]
        else:
            src_start = 0.0
        running_offsets[src] = round(src_start + slot_dur, 3)

        splices.append(
            {
                "idx": idx,
                "source": src,
                "in_idx": source_input_map[src],
                "cut_start": cut_start,
                "cut_end": cut_end,
                "slot_dur": slot_dur,
                "src_start": src_start,
            }
        )

    if not splices:
        return [], in_label

    # 동일 입력을 여러 비트에서 재사용할 경우 split으로 안전 분기
    usage_counts = {}
    for sp in splices:
        usage_counts[sp["in_idx"]] = usage_counts.get(sp["in_idx"], 0) + 1

    parts = []
    split_cursors = {}
    for in_idx, cnt in sorted(usage_counts.items()):
        if cnt > 1:
            pads = "".join(f"[valt_in_{in_idx}_{k}]" for k in range(cnt))
            parts.append(f"[{in_idx}:v]split={cnt}{pads}")
            split_cursors[in_idx] = 0

    w = int(width)
    h = int(height)
    cur_v = in_label
    for k, sp in enumerate(splices):
        in_idx = sp["in_idx"]
        if usage_counts[in_idx] > 1:
            c = split_cursors[in_idx]
            split_cursors[in_idx] = c + 1
            src_pad = f"[valt_in_{in_idx}_{c}]"
        else:
            src_pad = f"[{in_idx}:v]"

        seg_lbl = f"valt_seg_{k}"
        next_v = out_label if k == len(splices) - 1 else f"valt_ov_{k}"
        src_end = sp["src_start"] + sp["slot_dur"]
        parts.append(
            f"{src_pad}scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={w}:{h},setsar=1,fps={TARGET_FPS},format=yuv420p,"
            f"trim=start={sp['src_start']:.3f}:end={src_end:.3f},setpts=PTS-STARTPTS,"
            f"tpad=stop_mode=clone:stop_duration={sp['slot_dur']:.3f},"
            f"trim=duration={sp['slot_dur']:.3f},setpts=PTS+{sp['cut_start']:.3f}/TB[{seg_lbl}]"
        )
        parts.append(
            f"[{cur_v}][{seg_lbl}]overlay=0:0:eof_action=pass:"
            f"enable='gte(t,{sp['cut_start']:.3f})*lt(t,{sp['cut_end']:.3f})',format=yuv420p[{next_v}]"
        )
        cur_v = next_v

    return parts, cur_v


def build_punch_cut_filters(
    in_label,
    out_label,
    tracks,
    expected_dur,
    punch_scale=DEFAULT_PUNCH_SCALE,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
    opening_offset_sec=0.0,
):
    """비트별 3단계 확대(1.00/1.18/1.30 + 기준점 50/58/66%) 하드컷 + 카메라 움직임(push_in/pull_out/pan_left/pan_right/hold) FFmpeg 필터 생성.

    레거시 2단계 모드(anchor_y=None, motion=None)는 기존 가운데 아래쪽 기준 1.0 ↔ punch_scale 필터를 그대로 유지.
    """
    if not tracks:
        return [], in_label

    w = int(width)
    h = int(height)
    open_off = max(0.0, float(opening_offset_sec or 0.0))

    # 레거시 2단계 하위 호환: anchor_y와 motion이 모두 없는 경우
    is_legacy = all(tr.get("anchor_y") is None and not tr.get("motion") for tr in tracks)
    if is_legacy:
        scale_val = float(punch_scale)
        if scale_val <= 1.0 + 1e-4:
            return [], in_label
        intervals = []
        for idx, tr in enumerate(tracks):
            if float(tr.get("punch_scale", 1.0)) <= 1.0 + 1e-4:
                continue
            cut_start = open_off if idx == 0 else float(tr["start_sec"])
            cut_end = float(tracks[idx + 1]["start_sec"]) if idx + 1 < len(tracks) else float(expected_dur)
            if cut_end > cut_start + 1e-3:
                intervals.append((cut_start, cut_end))
        if not intervals:
            return [], in_label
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

    # v2 3단계 확대 + 기준점(anchor_y) + 사건 비트 움직임(push_in/pull_out/pan_left/pan_right/hold)
    # 단일 패스 선형 필터(split/overlay 데드락 없음, zoompan 없음, 프레임당 1회 lanczos 스케일)
    delta_terms = []
    anchor_terms = []
    ax_terms = []
    has_effect = False
    has_pan = False

    valid_slots = []
    for idx, tr in enumerate(tracks):
        cut_start = open_off if idx == 0 else float(tr["start_sec"])
        cut_end = float(tracks[idx + 1]["start_sec"]) if idx + 1 < len(tracks) else float(expected_dur)
        if cut_end <= cut_start + 1e-3:
            continue
        valid_slots.append((idx, tr, cut_start, cut_end))

    for slot_pos, (_, tr, cut_start, cut_end) in enumerate(valid_slots):
        is_last = slot_pos == len(valid_slots) - 1
        gate = f"gte(t,{cut_start:.3f})" if is_last else f"gte(t,{cut_start:.3f})*lt(t,{cut_end:.3f})"
        sc = min(MAX_PUNCH_SCALE, max(1.0, float(tr.get("punch_scale", 1.0))))
        ay = float(tr["anchor_y"]) if tr.get("anchor_y") is not None else 0.50
        mot = tr.get("motion")
        mtype = mot.get("type") if isinstance(mot, dict) else None
        max_delta = round(MAX_PUNCH_SCALE - 1.0, 4)
        base_delta = round(sc - 1.0, 4)
        slot_dur = max(0.05, cut_end - cut_start)

        if mtype in ("push_in", "pull_out"):
            has_effect = True
            rate = float(mot.get("rate_per_sec", 0.06 if mtype == "push_in" else 0.03))
            sign = "+" if mtype == "push_in" else "-"
            d_expr = f"min({max_delta:.4f},max(0.0000,{base_delta:.4f}{sign}{rate:.4f}*(t-{cut_start:.3f})))"
            delta_terms.append(f"{d_expr}*{gate}")
            anchor_terms.append(f"{ay:.4f}*{gate}")
            ax_terms.append(f"0.5000*{gate}")
        elif mtype in ("pan_left", "pan_right"):
            has_effect = True
            has_pan = True
            rate = float(mot.get("rate_per_sec", DEFAULT_PAN_RATE_PER_SEC))
            # 9:16 안에서 검은 여백 없이 천천히 옆 이동하도록 최소 1.12x 오버캔 보장
            pan_delta = min(max_delta, max(base_delta, round(MIN_PAN_SCALE - 1.0, 4)))
            span = min(1.0, (rate * slot_dur) / max(1e-4, pan_delta))
            vel = span / slot_dur
            if mtype == "pan_right":
                ax_start = round(0.5 - span * 0.5, 4)
                ax_slot = f"min(1.0000,max(0.0000,{ax_start:.4f}+{vel:.4f}*(t-{cut_start:.3f})))"
            else:
                ax_start = round(0.5 + span * 0.5, 4)
                ax_slot = f"min(1.0000,max(0.0000,{ax_start:.4f}-{vel:.4f}*(t-{cut_start:.3f})))"
            delta_terms.append(f"{pan_delta:.4f}*{gate}")
            anchor_terms.append(f"{ay:.4f}*{gate}")
            ax_terms.append(f"{ax_slot}*{gate}")
        elif sc > 1.0 + 1e-4:
            # hold 또는 static(움직임 없음): 배율·기준점 고정 유지
            has_effect = True
            delta_terms.append(f"{base_delta:.4f}*{gate}")
            anchor_terms.append(f"{ay:.4f}*{gate}")
            ax_terms.append(f"0.5000*{gate}")

    if not has_effect:
        return [], in_label

    scale_expr = f"1.0000+{'+'.join(delta_terms)}"
    w_expr = f"max({w},trunc({w}*({scale_expr})/2)*2)"
    h_expr = f"max({h},trunc({h}*({scale_expr})/2)*2)"
    ay_expr = "+".join(anchor_terms) if anchor_terms else "0.5000"
    x_crop_expr = f"'(iw-{w})*({'+'.join(ax_terms)})'" if has_pan else f"'(iw-{w})/2'"
    parts = [
        f"[{in_label}]scale=w='{w_expr}':h='{h_expr}':eval=frame:flags=lanczos,"
        f"crop={w}:{h}:{x_crop_expr}:'(ih-{h})*({ay_expr})',format=yuv420p[{out_label}]"
    ]
    return parts, out_label


def build_callout_filters(
    tracks,
    expected_dur,
    width=TARGET_WIDTH,
    height=TARGET_HEIGHT,
    fontfile=None,
    resolved_overlays=None,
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

    ov_end_by_beat = {}
    for ov in resolved_overlays or []:
        sb = ov.get("start_beat")
        eb = ov.get("end_beat")
        if sb is not None and eb is not None:
            for bi in range(sb, eb + 1):
                ov_end_by_beat[bi] = max(ov_end_by_beat.get(bi, 0.0), float(ov["end_sec"]))

    filters = []
    for idx, tr in enumerate(tracks):
        co = tr.get("callout")
        if not co:
            continue
        c_start = float(tr["start_sec"])
        beat_end = float(tracks[idx + 1]["start_sec"]) if idx + 1 < len(tracks) else float(expected_dur)
        bi = tr.get("beat_index", idx)
        if bi in ov_end_by_beat:
            # 도해 위 라벨(예: clip_3 [1] GAP)은 도해가 이어지는 범위 안에서 duration_sec(1.5~2.5초)을 온전히 표시
            beat_end = max(beat_end, ov_end_by_beat[bi])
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

        est_w = max(144, min(int(w * 0.72), int(round(len(display_text) * CALLOUT_FONT_SIZE * 0.72)) + 48))
        left_min = 44 + est_w // 2
        right_max = max(left_min, right_safe_px - 10 - est_w // 2)
        cx = int(round(w * x_ratio))
        cx = max(left_min, min(right_max, cx))
        cy = int(round(h * y_ratio))
        cy = max(top_safe_px + 12, min(bottom_safe_px - CALLOUT_FONT_SIZE - 40, cy))

        enable = f"between(t,{c_start:.3f},{c_end:.3f})"
        box_w = max(136, min(est_w, right_safe_px - 60))
        box_x = max(36, min(right_safe_px - box_w - 10, cx - box_w // 2))
        box_y = max(top_safe_px + 4, cy - 12)
        box_h = CALLOUT_FONT_SIZE + 22
        line_y = box_y + box_h

        default_target_ratio = max(y_ratio + 0.16, DEFAULT_CALLOUT_TARGET_Y_RATIO)
        eff_target_ratio = float(target_y_ratio) if target_y_ratio is not None else default_target_ratio
        target_y = min(bottom_safe_px - 24, max(line_y + 44, int(round(h * eff_target_ratio))))

        # 1) 통일된 라벨 박스(어두운 남색 바탕 + 2px 흰 테두리, 도해 라벨과 동일 스타일)
        filters.append(
            f"drawbox=x={box_x}:y={box_y}:w={box_w}:h={box_h}:color={LABEL_BOX_FILL_FFMPEG}:t=fill:enable='{enable}'"
        )
        filters.append(
            f"drawbox=x={box_x}:y={box_y}:w={box_w}:h={box_h}:color={LABEL_BOX_BORDER_FFMPEG}:t=2:enable='{enable}'"
        )
        # 2) 위쪽 하늘 자리 흰 대문자 라벨 텍스트 (오른쪽 12%·아래 20%·위 8% 회피)
        filters.append(
            f"drawtext={font_spec}:text='{escape_ffmpeg_drawtext(display_text)}':"
            f"fontcolor=white:fontsize={CALLOUT_FONT_SIZE}:borderw=0:box=0:"
            f"x={cx}-text_w/2:y={cy}:enable='{enable}'"
        )

        # 3) 종류별 지시선/화살표 (글자 상자는 하늘에 두고 얇은 선만 아래 대상까지 내림)
        if kind == "label":
            stem_h = max(24, target_y - line_y)
            filters.append(
                f"drawbox=x={cx - 1}:y={line_y}:w=3:h={stem_h}:color=white@0.95:t=fill:enable='{enable}'"
            )
            filters.append(
                f"drawbox=x={cx - 5}:y={line_y + stem_h - 5}:w=11:h=11:color=white@0.98:t=fill:enable='{enable}'"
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
    clip_speeds=None,
    extra_sources=None,
    overlay_inputs=None,
    opening=DEFAULT_OPENING,
    subtitle_pos_ratio=DEFAULT_SUBTITLE_POS_RATIO,
):
    """7개 클립 합치기 + 루프 전환 + 오프닝(ground/preview_end) + 60초 이하 속도 맞춤 + (선택) 비트 화면 교체·3단계 확대/움직임·단면 도해(full/inset/split/reveal_end)·라벨·덕킹·자막 FFmpeg filter_complex 생성."""
    if not infos:
        raise ValueError("합칠 클립 정보가 비어 있습니다.")
    norm_opening = str(opening or DEFAULT_OPENING).strip().lower()
    if norm_opening not in OPENING_MODES:
        raise ValueError(f"opening은 {', '.join(OPENING_MODES)} 중 하나여야 합니다: {opening!r}")
    use_preview_end = norm_opening == "preview_end"
    n = len(infos)
    raw_durations = [float(x["duration"]) for x in infos]
    if min(raw_durations) <= 0:
        raise ValueError("길이가 0 이하인 클립이 있습니다.")

    speeds = [float(s) for s in clip_speeds] if clip_speeds is not None else [1.0] * n
    if len(speeds) != n:
        raise ValueError(f"clip_speeds 길이({len(speeds)})는 클립 수({n})와 같아야 합니다.")
    durations = [raw_durations[i] / max(0.5, speeds[i]) for i in range(n)]
    min_dur = min(durations)

    # 이음새 크로스페이드(0~0.2초). 아주 짧은 테스트 클립에서도 안전하게 40% 이내로 제한
    cf = min(float(crossfade_sec), MAX_CROSSFADE_SEC, min_dur * 0.4)
    cf = round(cf, 3) if cf >= 0.02 else 0.0

    parts = []
    for i, info in enumerate(infos):
        d = durations[i]
        cs = speeds[i]
        v_lbl = f"v{i}_raw" if (use_preview_end and i == n - 1) else f"v{i}"
        a_lbl = f"a{i}_raw" if (use_preview_end and i == n - 1) else f"a{i}"
        # 1080x1920(9:16) 정규화, 30fps + 공통 타임베이스로 xfade 호환성 확보
        if cs > 1.0 + 1e-4:
            parts.append(
                f"[{i}:v]scale={int(width)}:{int(height)}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={int(width)}:{int(height)},setsar=1,setpts=(PTS-STARTPTS)/{cs:.6f},fps={TARGET_FPS},"
                f"format=yuv420p,trim=duration={d:.4f},settb=AVTB,setpts=PTS-STARTPTS[{v_lbl}]"
            )
            if info.get("has_audio"):
                parts.append(
                    f"[{i}:a]aformat=sample_fmts=fltp:sample_rates={TARGET_AUDIO_RATE}:channel_layouts=stereo,"
                    f"aresample={TARGET_AUDIO_RATE}:async=1,{atempo_chain(cs)},apad,atrim=duration={d:.4f},asetpts=PTS-STARTPTS[{a_lbl}]"
                )
            else:
                parts.append(
                    f"anullsrc=r={TARGET_AUDIO_RATE}:cl=stereo,"
                    f"aformat=sample_fmts=fltp:sample_rates={TARGET_AUDIO_RATE}:channel_layouts=stereo,"
                    f"atrim=duration={d:.4f},asetpts=PTS-STARTPTS[{a_lbl}]"
                )
        else:
            parts.append(
                f"[{i}:v]scale={int(width)}:{int(height)}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={int(width)}:{int(height)},setsar=1,fps={TARGET_FPS},"
                f"format=yuv420p,trim=duration={d:.4f},settb=AVTB,setpts=PTS-STARTPTS[{v_lbl}]"
            )
            if info.get("has_audio"):
                parts.append(
                    f"[{i}:a]aformat=sample_fmts=fltp:sample_rates={TARGET_AUDIO_RATE}:channel_layouts=stereo,"
                    f"aresample={TARGET_AUDIO_RATE}:async=1,apad,atrim=duration={d:.4f},asetpts=PTS-STARTPTS[{a_lbl}]"
                )
            else:
                parts.append(
                    f"anullsrc=r={TARGET_AUDIO_RATE}:cl=stereo,"
                    f"aformat=sample_fmts=fltp:sample_rates={TARGET_AUDIO_RATE}:channel_layouts=stereo,"
                    f"atrim=duration={d:.4f},asetpts=PTS-STARTPTS[{a_lbl}]"
                )
        if use_preview_end and i == n - 1:
            parts.append(f"[{v_lbl}]split=2[v{i}][vopen_src]")
            parts.append(f"[{a_lbl}]asplit=2[a{i}][aopen_src]")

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

    # 2b) 선택: opening="preview_end" — 마지막 클립 끝 화면 1초를 먼저 보여 준 뒤 처음으로 하드컷
    opening_preview_sec = 0.0
    if use_preview_end:
        opening_preview_sec = round(min(OPENING_PREVIEW_SEC, durations[-1] * 0.4), 3)
        prev_start = max(0.0, durations[-1] - opening_preview_sec)
        parts.append(
            f"[vopen_src]trim=start={prev_start:.4f}:duration={opening_preview_sec:.4f},"
            f"format=yuv420p,setsar=1,settb=AVTB,setpts=PTS-STARTPTS[vopen]"
        )
        parts.append(
            f"[aopen_src]atrim=start={prev_start:.4f}:duration={opening_preview_sec:.4f},"
            f"aformat=sample_fmts=fltp:sample_rates={TARGET_AUDIO_RATE}:channel_layouts=stereo,"
            f"asetpts=PTS-STARTPTS[aopen]"
        )
        parts.append(f"[{cur_v}]format=yuv420p,setsar=1,settb=AVTB,setpts=PTS-STARTPTS[vbody_open]")
        parts.append(
            f"[{cur_a}]aformat=sample_fmts=fltp:sample_rates={TARGET_AUDIO_RATE}:channel_layouts=stereo,"
            f"asetpts=PTS-STARTPTS[abody_open]"
        )
        parts.append("[vopen][aopen][vbody_open][abody_open]concat=n=2:v=1:a=1[vopened][aopened]")
        cur_v, cur_a = "vopened", "aopened"

    # 3) 총 길이 60초 이하로 속도 맞추기 (60초 이하면 배속 1.0 유지)
    tracks_list = list(narration_tracks or [])
    extra_list = list(extra_sources or [])
    ov_list = list(overlay_inputs or [])
    has_narration = bool(tracks_list)
    has_subtitles = bool(ass_path)
    pre_speed_dur = looped_dur + opening_preview_sec
    if pre_speed_dur > max_duration_sec:
        target_dur = max(1.0, max_duration_sec - SPEEDUP_SAFETY_MARGIN_SEC)
        speed = pre_speed_dur / target_dur
        expected_dur = target_dur
    else:
        speed = 1.0
        expected_dur = pre_speed_dur
    opening_offset_sec = round(opening_preview_sec / speed, 4) if opening_preview_sec > 0.0 else 0.0

    # 입력 인덱스 매핑: [0..n-1] 기본 클립, [n..n+m-1] 내레이션 음성, [n+m..n+m+e-1] 대체 클립, [n+m+e..] 도해 PNG
    m = len(tracks_list)
    source_input_map = {f"clip_{i}": i for i in range(n)}
    for e_idx, es in enumerate(extra_list):
        source_input_map[es["name"]] = n + m + e_idx
    ov_input_base = n + m + len(extra_list)

    alt_probe, _ = build_alt_source_filters(
        "vbase",
        "valt",
        tracks_list,
        expected_dur=expected_dur,
        source_input_map=source_input_map,
        width=width,
        height=height,
        opening_offset_sec=opening_offset_sec,
    )
    punch_parts, _ = build_punch_cut_filters(
        "vbase",
        "vpunch",
        tracks_list,
        expected_dur=expected_dur,
        punch_scale=punch_scale,
        width=width,
        height=height,
        opening_offset_sec=opening_offset_sec,
    )
    callout_filters = build_callout_filters(
        tracks_list,
        expected_dur=expected_dur,
        width=width,
        height=height,
        resolved_overlays=ov_list,
    )
    has_alt_sources = bool(alt_probe)
    has_punch = bool(punch_parts)
    has_overlays = bool(ov_list)
    has_callouts = bool(callout_filters)
    needs_video_post = has_alt_sources or has_punch or has_overlays or has_callouts or has_subtitles

    v_stage = "vbase" if needs_video_post else "vout"
    a_stage = "abg" if has_narration else "aout"
    if speed > 1.0 + 1e-6:
        parts.append(f"[{cur_v}]setpts=PTS/{speed:.6f},fps={TARGET_FPS},format=yuv420p[{v_stage}]")
        parts.append(f"[{cur_a}]{atempo_chain(speed)},aresample={TARGET_AUDIO_RATE}[{a_stage}]")
    else:
        parts.append(f"[{cur_v}]format=yuv420p[{v_stage}]")
        parts.append(f"[{cur_a}]aresample={TARGET_AUDIO_RATE}[{a_stage}]")

    v_cur = v_stage

    # 3a) 선택: 비트별 대체 클립 끼워 넣기 (beats[].source + source_start, 총 길이·오디오 유지)
    if has_alt_sources:
        next_v = "valt" if (has_punch or has_overlays or has_callouts or has_subtitles) else "vout"
        alt_final, v_cur = build_alt_source_filters(
            v_cur,
            next_v,
            tracks_list,
            expected_dur=expected_dur,
            source_input_map=source_input_map,
            width=width,
            height=height,
            opening_offset_sec=opening_offset_sec,
        )
        parts.extend(alt_final)

    # 3b) 선택: 비트별 3단계 확대(1.00/1.18/1.30 + 기준점 50/58/66%) + 사건 비트 움직임(push_in/pull_out/pan_left/pan_right/hold)
    if has_punch:
        next_v = "vpunch" if (has_overlays or has_callouts or has_subtitles) else "vout"
        punch_parts_final, v_cur = build_punch_cut_filters(
            v_cur,
            next_v,
            tracks_list,
            expected_dur=expected_dur,
            punch_scale=punch_scale,
            width=width,
            height=height,
            opening_offset_sec=opening_offset_sec,
        )
        parts.extend(punch_parts_final)

    # 3c) 선택: 코드 생성 단면 도해 오버레이 (layout: full / inset / split / reveal_end)
    if has_overlays:
        for k, ov in enumerate(ov_list):
            ov_in = ov_input_base + k
            is_last_ov = k == len(ov_list) - 1
            next_v = (
                ("vdiag" if (has_callouts or has_subtitles) else "vout")
                if is_last_ov
                else f"vdiag_{k}"
            )
            ov_s = float(ov["start_sec"])
            ov_e = float(ov["end_sec"])
            layout = str(ov.get("layout") or DEFAULT_OVERLAY_LAYOUT).strip().lower()
            position = str(ov.get("position") or DEFAULT_INSET_POSITION).strip().lower()
            split_axis = str(ov.get("split_axis") or DEFAULT_SPLIT_AXIS).strip().lower()
            geom = compute_overlay_layout_geometry(
                layout=layout,
                width=width,
                height=height,
                subtitle_pos_ratio=subtitle_pos_ratio,
                split_axis=split_axis,
                position=position,
            )
            if layout == "inset":
                parts.append(f"[{ov_in}:v]scale={geom['panel_w']}:{geom['panel_h']},format=rgba[vov_{k}]")
                parts.append(
                    f"[{v_cur}][vov_{k}]overlay={geom['x']}:{geom['y']}:"
                    f"enable='between(t,{ov_s:.3f},{ov_e:.3f})',format=yuv420p[{next_v}]"
                )
            elif layout == "split":
                parts.append(f"[{v_cur}]split=2[vsp_bg_{k}][vsp_vid_in_{k}]")
                parts.append(
                    f"[vsp_vid_in_{k}]crop={geom['video_w']}:{geom['video_h']}:"
                    f"{geom['video_crop_x']}:{geom['video_crop_y']}[vsp_vid_{k}]"
                )
                parts.append(
                    f"[vsp_bg_{k}][vsp_vid_{k}]overlay={geom['video_x']}:{geom['video_y']}:shortest=1:"
                    f"enable='between(t,{ov_s:.3f},{ov_e:.3f})'[vsp_half_{k}]"
                )
                parts.append(f"[{ov_in}:v]scale={geom['panel_w']}:{geom['panel_h']},format=rgba[vov_{k}]")
                parts.append(
                    f"[vsp_half_{k}][vov_{k}]overlay={geom['x']}:{geom['y']}:"
                    f"enable='between(t,{ov_s:.3f},{ov_e:.3f})',format=yuv420p[{next_v}]"
                )
            elif layout == "reveal_end":
                slide_dur = round(min(REVEAL_END_SLIDE_SEC, max(0.15, (ov_e - ov_s) * 0.35)), 3)
                rem = f"(1-min(1,max(0,(t-{ov_s:.3f})/{slide_dur:.3f})))"
                x_expr = f"W*{rem}*{rem}"
                parts.append(f"[{ov_in}:v]scale={int(width)}:{int(height)},format=rgba[vov_{k}]")
                parts.append(
                    f"[{v_cur}][vov_{k}]overlay=x='{x_expr}':y=0:"
                    f"enable='between(t,{ov_s:.3f},{ov_e:.3f})',format=yuv420p[{next_v}]"
                )
            else:
                parts.append(f"[{ov_in}:v]scale={int(width)}:{int(height)},format=rgba[vov_{k}]")
                parts.append(
                    f"[{v_cur}][vov_{k}]overlay=0:0:enable='between(t,{ov_s:.3f},{ov_e:.3f})',format=yuv420p[{next_v}]"
                )
            v_cur = next_v

    # 3d) 선택: 비트 화면 라벨/화살표(callout, 도해 위 + 하늘 자리)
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
            [(tr["start_sec"], tr["end_sec"]) for tr in tracks_list],
            duck_db=duck_db,
        )
        parts.append(f"[abg]volume='{duck_expr}':eval=frame[abg_ducked]")
        narr_labels = []
        for k, tr in enumerate(tracks_list):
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
        opening_offset_sec=opening_preview_sec,
    )

    return {
        "filter_complex": ";".join(parts),
        "crossfade_sec": cf,
        "loop_fade_sec": lf if effective_loop_mode != "none" else 0.0,
        "loop_mode": effective_loop_mode,
        "opening": norm_opening,
        "opening_preview_sec": round(opening_offset_sec, 3),
        "stitched_duration_sec": round(stitched_dur, 3),
        "speed_factor": round(speed, 4),
        "clip_speeds": [round(s, 4) for s in speeds],
        "expected_duration_sec": round(expected_dur, 3),
        "segment_windows": segment_windows,
        "duck_expression": duck_expr,
        "has_alt_sources": has_alt_sources,
        "has_punch_cuts": has_punch,
        "overlay_count": len(ov_list),
        "callout_count": sum(1 for tr in tracks_list if tr.get("callout")),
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
    overlays=None,
    voice=DEFAULT_TTS_VOICE,
    tts_rate=None,
    duck_db=DEFAULT_DUCK_DB,
    max_narration_speed=MAX_NARRATION_SPEED,
    subtitle_max_chars=SUBTITLE_MAX_CHARS,
    subtitle_pos_ratio=None,
    subtitle_max_chunk_sec=None,
    punch_scale=DEFAULT_PUNCH_SCALE,
    zoom_tiers=None,
    anchor_y_tiers=None,
    beat_gap_max_sec=DEFAULT_BEAT_GAP_MAX_SEC,
    clip_boundary_gap_max_sec=None,
    tail_silence_max_sec=None,
    extra_sources=None,
    fail_on_beat_overflow=True,
    tts_fn=None,
    preview_dir=None,
    opening=DEFAULT_OPENING,
):
    """7개 클립을 합쳐 1080x1920 루프 쇼츠(+선택 비트/레거시 내레이션·자막·3단계 확대·단면 도해·라벨·오프닝) MP4 파일로 저장."""
    norm_opening = str(opening or DEFAULT_OPENING).strip().lower()
    if norm_opening not in OPENING_MODES:
        raise ValueError(f"opening은 {', '.join(OPENING_MODES)} 중 하나여야 합니다: {opening!r}")
    infos = [probe_media(p) for p in clips]
    norm_beats = normalize_beats(beats, clip_count=len(clips)) if beats else []
    norm_overlays = normalize_overlays(overlays, beat_count=len(norm_beats)) if overlays else []
    narration_lines = normalize_narration(narration)
    use_beats = bool(norm_beats)
    if not use_beats and narration_lines and len(narration_lines) != len(clips):
        raise ValueError(
            f"narration 항목 수({len(narration_lines)})는 클립 수({len(clips)})와 같아야 합니다."
        )

    extra_src_list = list(extra_sources or [])
    for es in extra_src_list:
        probe_media(es["path"])

    base_plan = build_filter_complex(
        infos,
        crossfade_sec=crossfade_sec,
        loop=loop,
        loop_fade_sec=loop_fade_sec,
        loop_mode=loop_mode,
        max_duration_sec=max_duration_sec,
        opening=norm_opening,
    )

    with tempfile.TemporaryDirectory(prefix="timelapse_narr_") as work_dir:
        narration_tracks = []
        ass_path = None
        resolved_overlays = []
        clip_speeds = [1.0] * len(clips)
        effective_punch_scale = float(punch_scale) if use_beats else 1.0
        effective_sub_ratio = (
            float(subtitle_pos_ratio)
            if subtitle_pos_ratio is not None
            else DEFAULT_SUBTITLE_POS_RATIO
        )
        active_windows = base_plan["segment_windows"]
        active_expected_dur = base_plan["expected_duration_sec"]

        if use_beats:
            raw_items_by_clip = synthesize_raw_beat_items(
                norm_beats, work_dir, voice=voice, tts_fn=tts_fn, tts_rate=tts_rate
            )
            if clip_boundary_gap_max_sec is not None or tail_silence_max_sec is not None:
                clip_speeds = compute_tightened_clip_speeds(
                    [float(x["duration"]) for x in infos],
                    raw_items_by_clip=raw_items_by_clip,
                    base_windows=base_plan["segment_windows"],
                    max_gap_sec=beat_gap_max_sec,
                    boundary_gap_max_sec=clip_boundary_gap_max_sec,
                    tail_silence_max_sec=tail_silence_max_sec,
                )
                tightened_plan = build_filter_complex(
                    infos,
                    crossfade_sec=crossfade_sec,
                    loop=loop,
                    loop_fade_sec=loop_fade_sec,
                    loop_mode=loop_mode,
                    max_duration_sec=max_duration_sec,
                    clip_speeds=clip_speeds,
                    opening=norm_opening,
                )
                active_windows = tightened_plan["segment_windows"]
                active_expected_dur = tightened_plan["expected_duration_sec"]

            narration_tracks = prepare_beat_tracks(
                norm_beats,
                active_windows,
                work_dir=work_dir,
                voice=voice,
                max_speed=max_narration_speed,
                max_gap_sec=beat_gap_max_sec,
                punch_scale=effective_punch_scale,
                zoom_tiers=zoom_tiers,
                anchor_y_tiers=anchor_y_tiers,
                tts_fn=tts_fn,
                tts_rate=tts_rate,
                fail_on_overflow=fail_on_beat_overflow,
                raw_items_by_clip=raw_items_by_clip,
            )
            if norm_overlays:
                resolved_overlays = resolve_overlay_timings(
                    norm_overlays,
                    narration_tracks,
                    expected_dur=active_expected_dur,
                    segment_windows=active_windows,
                )
                for idx_ov, ov in enumerate(resolved_overlays):
                    ov_png = os.path.join(work_dir, f"overlay_{idx_ov}_{ov['id']}.png")
                    if ov["type"] == "cross_section":
                        render_overlay_diagram_for_layout(
                            ov_png,
                            layout=ov.get("layout", DEFAULT_OVERLAY_LAYOUT),
                            width=TARGET_WIDTH,
                            height=TARGET_HEIGHT,
                            bg_alpha=ov.get("bg_alpha", DEFAULT_DIAGRAM_BG_ALPHA),
                            variant=ov.get("variant", DIAGRAM_VARIANT_ARCTIC),
                            labels=ov.get("labels"),
                            subtitle_pos_ratio=effective_sub_ratio,
                            split_axis=ov.get("split_axis", DEFAULT_SPLIT_AXIS),
                            position=ov.get("position", DEFAULT_INSET_POSITION),
                        )
                    ov["path"] = ov_png
        elif any(line.strip() for line in narration_lines):
            narration_tracks = prepare_narration_tracks(
                narration_lines,
                active_windows,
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
                max_subtitle_chunk_sec=subtitle_max_chunk_sec if use_beats else None,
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
            clip_speeds=clip_speeds,
            extra_sources=extra_src_list,
            overlay_inputs=resolved_overlays,
            opening=norm_opening,
            subtitle_pos_ratio=effective_sub_ratio,
        )

        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        ffmpeg_bin = find_ffmpeg()
        cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error"]
        for p in clips:
            cmd += ["-i", p]
        for tr in narration_tracks:
            cmd += ["-i", tr["audio_path"]]
        for es in extra_src_list:
            cmd += ["-i", es["path"]]
        for ov in resolved_overlays:
            cmd += ["-i", ov["path"]]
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
    overlays_summary = [
        {k: v for k, v in ov.items() if k != "path"}
        for ov in resolved_overlays
    ]
    beat_metrics = (
        compute_beat_metrics(narration_tracks, out_info["duration"], resolved_overlays=overlays_summary)
        if narration_tracks
        else None
    )
    if beat_metrics is not None:
        beat_metrics["tts_rate"] = tts_rate or DEFAULT_TTS_RATE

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
        "opening": plan["opening"],
        "opening_preview_sec": plan["opening_preview_sec"],
        "speed_factor": plan["speed_factor"],
        "clip_speeds": plan.get("clip_speeds"),
        "narration_mode": "beats" if use_beats else ("narration" if narration_tracks else "none"),
        "has_narration": bool(narration_tracks),
        "has_subtitles": bool(ass_path),
        "subtitle_pos_ratio": effective_sub_ratio,
        "subtitle_max_chunk_sec": subtitle_max_chunk_sec if use_beats else None,
        "punch_scale": effective_punch_scale if use_beats else 1.0,
        "zoom_tiers": list(zoom_tiers) if zoom_tiers else None,
        "anchor_y_tiers": list(anchor_y_tiers) if anchor_y_tiers else None,
        "has_alt_sources": bool(plan.get("has_alt_sources")),
        "has_punch_cuts": bool(plan.get("has_punch_cuts")),
        "overlay_count": len(overlays_summary),
        "overlays": overlays_summary,
        "callout_count": int(plan.get("callout_count", 0)),
        "duck_db": float(duck_db) if narration_tracks else None,
        "tts_engines": engines,
        "tts_voices": voices,
        "tts_rate": tts_rate or DEFAULT_TTS_RATE,
        "tail_silence_max_sec": tail_silence_max_sec,
        "narration_segments": narr_summary,
        "beat_metrics": beat_metrics,
        "previews": previews,
    }


def verify_showit_channel():
    """업로드 전 ShowIt(@showit.gmcorp) 채널 토큰 검증 (토큰 없으면 dry-run 안내만 남기고 통과)."""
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
    """ShowIt(@showit.gmcorp) 채널에 비공개(private) + AI 표시로 업로드. 토큰이 없으면 자동 dry-run."""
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
    variety_check = check_episode_variety(job, job_path=job.get("_job_path"))
    if variety_check.get("warn") and variety_check.get("message"):
        print(variety_check["message"])
    crossfade = job["crossfade_sec"] if crossfade_override is None else float(crossfade_override)
    if crossfade < 0.0 or crossfade > MAX_CROSSFADE_SEC:
        raise ValueError(f"crossfade는 0.0~{MAX_CROSSFADE_SEC}초 범위여야 합니다: {crossfade}")

    if not output_path:
        safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", job["id"]).strip("_") or "timelapse"
        output_path = os.path.join(input_dir, f"timelapse_{safe_id}.mp4")

    extra_sources = discover_extra_sources(input_dir, job.get("beats"), clip_count=len(clips))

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
        overlays=job.get("overlays"),
        voice=voice_override or job.get("voice") or DEFAULT_TTS_VOICE,
        tts_rate=job.get("tts_rate"),
        duck_db=job.get("duck_db", DEFAULT_DUCK_DB),
        max_narration_speed=job.get("max_narration_speed", MAX_NARRATION_SPEED),
        subtitle_max_chars=job.get("subtitle_max_chars", SUBTITLE_MAX_CHARS),
        subtitle_pos_ratio=job.get("subtitle_pos_ratio"),
        subtitle_max_chunk_sec=job.get("subtitle_max_chunk_sec"),
        punch_scale=job.get("punch_scale", DEFAULT_PUNCH_SCALE),
        zoom_tiers=job.get("zoom_tiers"),
        anchor_y_tiers=job.get("anchor_y_tiers"),
        beat_gap_max_sec=job.get("beat_gap_max_sec", DEFAULT_BEAT_GAP_MAX_SEC),
        clip_boundary_gap_max_sec=job.get("clip_boundary_gap_max_sec"),
        tail_silence_max_sec=job.get("tail_silence_max_sec"),
        extra_sources=extra_sources,
        tts_fn=tts_fn,
        preview_dir=preview_dir,
        opening=job.get("opening", DEFAULT_OPENING),
    )
    upload_res = upload_to_showit(output_path, job, dry_run=dry_run)
    return {
        "job": {"id": job["id"], "title": job["title"]},
        "variety_check": variety_check,
        "render": render_res,
        "upload": upload_res,
    }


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
        help="업로드 없이 SHOWIT_YT_REFRESH_TOKEN으로 channels.list(mine=true)를 호출해 ShowIt(@showit.gmcorp) 채널인지 검증",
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
