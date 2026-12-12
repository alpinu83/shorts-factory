"""글로벌 AI 타임랩스 쇼츠 제작기 (8초 9:16 클립 7개 합치기 + ShowIt 비공개 업로드).

입력:
  한 폴더에 clip_0.mp4 ~ clip_6.mp4 + job.json(제목, 설명, 해시태그, 루프 여부 등)

동작:
  1) 7개 클립을 720x1280(9:16) 30fps로 정규화해 순서대로 합침(소리 포함, 이음새 0~0.2초 크로스페이드)
  2) 화면 위 글자/자막은 넣지 않음
  3) 루프 옵션이 켜져 있으면 마지막 장면에서 첫 장면으로 자연스럽게 이어지게(기본 0.5초 랩어라운드 크로스페이드)
  4) 총 길이가 60초를 넘으면 60초 이하가 되도록 영상·오디오 속도를 함께 맞춤
  5) 기존 youtube_upload.py를 재사용해 ShowIt(@ShowIt-p3f) 채널에 비공개(private) + AI 표시(containsSyntheticMedia=true)로 업로드.
     ShowIt 인증 토큰(SHOWIT_YT_REFRESH_TOKEN 등)이 없거나 --dry-run이면 업로드는 건너뛰고 메타데이터만 출력.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))
import youtube_upload  # noqa: E402

CLIP_COUNT = 7
TARGET_WIDTH = 720
TARGET_HEIGHT = 1280
TARGET_FPS = 30
TARGET_AUDIO_RATE = 48000

DEFAULT_CROSSFADE_SEC = 0.15
MAX_CROSSFADE_SEC = 0.20
DEFAULT_LOOP_FADE_SEC = 0.50
MAX_DURATION_SEC = 60.0
SPEEDUP_SAFETY_MARGIN_SEC = 0.30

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

    return {
        "id": str(raw.get("id") or os.path.splitext(os.path.basename(path))[0]).strip(),
        "title": title,
        "description": str(raw.get("description") or "").strip(),
        "hashtags": normalize_hashtags(raw.get("hashtags")),
        "loop": bool(raw.get("loop", True)),
        "crossfade_sec": crossfade,
        "loop_fade_sec": loop_fade,
        "loop_mode": loop_mode,
        "max_duration_sec": max_dur,
        "category_id": str(raw.get("category_id") or DEFAULT_CATEGORY_ID).strip(),
        "_job_path": path,
    }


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


def build_filter_complex(
    infos,
    crossfade_sec=DEFAULT_CROSSFADE_SEC,
    loop=True,
    loop_fade_sec=DEFAULT_LOOP_FADE_SEC,
    loop_mode="crossfade",
    max_duration_sec=MAX_DURATION_SEC,
):
    """7개 클립 합치기 + 루프 전환 + 60초 이하 속도 맞춤용 FFmpeg filter_complex 문자열 생성.

    화면 안 글자(drawtext/subtitles)는 절대 넣지 않는다.
    """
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
        # 720x1280(9:16) 유지, 30fps + 공통 타임베이스로 xfade 호환성 확보
        parts.append(
            f"[{i}:v]scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={TARGET_WIDTH}:{TARGET_HEIGHT},setsar=1,fps={TARGET_FPS},"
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
    if looped_dur > max_duration_sec:
        target_dur = max(1.0, max_duration_sec - SPEEDUP_SAFETY_MARGIN_SEC)
        speed = looped_dur / target_dur
        parts.append(f"[{cur_v}]setpts=PTS/{speed:.6f},fps={TARGET_FPS},format=yuv420p[vout]")
        parts.append(f"[{cur_a}]{atempo_chain(speed)},aresample={TARGET_AUDIO_RATE}[aout]")
        expected_dur = target_dur
    else:
        speed = 1.0
        parts.append(f"[{cur_v}]format=yuv420p[vout]")
        parts.append(f"[{cur_a}]aresample={TARGET_AUDIO_RATE}[aout]")
        expected_dur = looped_dur

    return {
        "filter_complex": ";".join(parts),
        "crossfade_sec": cf,
        "loop_fade_sec": lf if effective_loop_mode != "none" else 0.0,
        "loop_mode": effective_loop_mode,
        "stitched_duration_sec": round(stitched_dur, 3),
        "speed_factor": round(speed, 4),
        "expected_duration_sec": round(expected_dur, 3),
    }


def merge_clips(
    clips,
    output_path,
    crossfade_sec=DEFAULT_CROSSFADE_SEC,
    loop=True,
    loop_fade_sec=DEFAULT_LOOP_FADE_SEC,
    loop_mode="crossfade",
    max_duration_sec=MAX_DURATION_SEC,
):
    """7개 클립을 합쳐 720x1280 루프 쇼츠 MP4 파일로 저장하고 결과 메타정보를 반환."""
    infos = [probe_media(p) for p in clips]
    plan = build_filter_complex(
        infos,
        crossfade_sec=crossfade_sec,
        loop=loop,
        loop_fade_sec=loop_fade_sec,
        loop_mode=loop_mode,
        max_duration_sec=max_duration_sec,
    )
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    ffmpeg_bin = find_ffmpeg()
    cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error"]
    for p in clips:
        cmd += ["-i", p]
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

    # 공개 금지: 항상 privacy="private", approved 미전달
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
    )
    res["dryRun"] = False
    res["targetChannelHandle"] = SHOWIT_CHANNEL_HANDLE
    res["targetChannelId"] = SHOWIT_CHANNEL_ID
    return res


def process_folder(input_dir, output_path=None, job_path=None, dry_run=False, crossfade_override=None):
    """폴더 1개를 읽어 합치기 + ShowIt 비공개 업로드(또는 dry-run)까지 수행."""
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
    )
    upload_res = upload_to_showit(output_path, job, dry_run=dry_run)
    return {"job": {"id": job["id"], "title": job["title"]}, "render": render_res, "upload": upload_res}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="8초 9:16 타임랩스 클립 7개(clip_0~6.mp4)를 루프 쇼츠 1편으로 합치고 ShowIt 채널에 비공개 업로드합니다."
    )
    parser.add_argument("input_dir", help="clip_0.mp4~clip_6.mp4와 job.json이 들어 있는 폴더 경로")
    parser.add_argument("-o", "--output", help="출력 MP4 파일 경로 (기본: <input_dir>/timelapse_<id>.mp4)")
    parser.add_argument("--job", help="job JSON 파일 경로 (기본: <input_dir>/job.json 또는 유일한 *.json)")
    parser.add_argument("--crossfade", type=float, default=None, help="클립 이음새 크로스페이드 길이(0.0~0.2초)")
    parser.add_argument("--dry-run", action="store_true", help="영상을 합치기만 하고 업로드는 실행하지 않음")
    args = parser.parse_args(argv)

    result = process_folder(
        args.input_dir,
        output_path=args.output,
        job_path=args.job,
        dry_run=args.dry_run,
        crossfade_override=args.crossfade,
    )
    print("TIMELAPSE_RESULT " + json.dumps(result, ensure_ascii=False))
    return result


if __name__ == "__main__":
    main()
