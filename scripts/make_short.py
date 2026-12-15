"""CEO Hub에서 가져온 대본으로 세로 쇼츠를 만들고 구국열사 채널에 비공개 업로드한 뒤 결과를 보고.

장면마다: AI 음성(edge-tts, 실패 시 gTTS) → 배경(Pixabay 영상 + 위키미디어 사진) → 큰 자막·도표 → 장면 영상
장면을 이어 붙여 업로드. 비밀값은 환경변수로만 받고 출력하지 않음.
"""
import json
import math
import os
import random
import re
import subprocess
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
from youtube_upload import upload  # noqa: E402
from visuals import commons_photo, commons_search, still_clip, visual_events, viz_style  # noqa: E402

UA = "Mozilla/5.0 (X11; Linux x86_64) CEO-Shorts/1.0 (+https://alpinu83.github.io/shorts-factory/)"
HUB = os.environ.get("HUB_URL", "https://ai-ceo-hub.onrender.com").rstrip("/")
VOICE = os.environ.get("TTS_VOICE", "ko-KR-InJoonNeural")
FONT = "Noto Sans CJK KR"
W, H = 1080, 1920
WW, WH = 1920, 1080  # 주간 정리(긴 영상) 가로 해상도

# 팀장이 고른 형식마다 색·이름표를 달리해 "같은 틀 반복"으로 보이지 않게 (ASS 색: &HAABBGGRR)
FORMAT_STYLE = {
    "issue": {"name": "오늘의 쟁점", "accent": "&H0000D7FF", "title_bg": "&HD0102080"},
    "numbers": {"name": "숫자로 보는 뉴스", "accent": "&H00FFC83C", "title_bg": "&HD0603A10"},
    "quotes": {"name": "발언 비교", "accent": "&H003C9CFF", "title_bg": "&HD0103A6A"},
    "qa": {"name": "3문 3답", "accent": "&H0078E05A", "title_bg": "&HD0204A18"},
}
VIEW_LABEL = "구국열사의 시각 · 의견"


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} 실패: {p.stderr[-400:]}")
    return p.stdout


def duration(path):
    return float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]).strip())


def tts(text, out, rate):
    try:
        run(["edge-tts", "--voice", VOICE, f"--rate={rate}", "--text", text, "--write-media", out])
        if os.path.getsize(out) > 1000:
            return "edge-tts"
    except Exception as e:  # noqa: BLE001
        print(f"edge-tts 실패 → gTTS로 대체: {str(e)[:120]}")
    from gtts import gTTS
    gTTS(text=text, lang="ko").save(out)
    return "gtts"


class NoBackgroundError(RuntimeError):
    """단색 대체 화면을 막기 위해 배경 확보 실패 시 즉시 중단."""


_bg_cache = {}
_bg_meta = {}
HIST_PATH = os.environ.get("CLIP_HISTORY", "clip_history.json")
try:
    with open(HIST_PATH, encoding="utf-8") as _hf:
        _history = json.load(_hf)
except Exception:  # noqa: BLE001
    _history = []
_blocked = set(_history)  # 이전 영상·이번 실행의 다른 편에서 이미 쓴 배경
_job_used = []  # 현재 편에서 실제로 선택한 배경 ID(순서 유지, 같은 편 중복 방지)
_batch_used = []  # 이번 실행에서 이미 끝난 다른 편들이 쓴 배경 ID(순서 유지)
_run_new = []  # 업로드 성공한 편들이 쓴 배경 ID(이력 끝으로 이동·추가)

PIXABAY_PER_PAGE = 50
PIXABAY_MAX_PAGES = 3
# 대체 검색어는 서울·한국 도시 영상만 (외국 해안 도시 등 오매칭 방지)
FALLBACK_QUERIES = ["seoul city", "seoul night", "seoul", "korea city", "korea"]
KOREA_TAG_RE = re.compile(
    r"\b(seoul|korea|korean|busan|incheon|gangnam|namsan|hangang|yeouido|gwanghwamun|gyeongbokgung|myeongdong|daegu|daejeon|gwangju|jeju|suwon|sejong)\b",
    re.I,
)


def _record_clip_used(cid):
    _used.add(cid)
    if cid not in _job_used:
        _job_used.append(cid)


def _clip_age_rank(cid):
    """이력에서 얼마나 오래됐는지 순위(작을수록 오래됨). 이번 실행 다른 편에서 막 쓴 것은 가장 뒤."""
    if cid in _batch_used:
        return len(_history) + _batch_used.index(cid)
    for idx in range(len(_history) - 1, -1, -1):
        if _history[idx] == cid:
            return idx
    return len(_history) + len(_batch_used)


def save_history():
    # 새로 쓴 배경은 추가하고, 재사용한 옛 배경은 맨 뒤(최근 사용)로 옮겨 다음 순환 때 같은 배경만 반복되지 않게 함
    touched = list(dict.fromkeys(_run_new))
    touched_set = set(touched)
    keep = ([i for i in _history if i not in touched_set] + touched)[-800:]
    with open(HIST_PATH, "w", encoding="utf-8") as f:
        json.dump(keep, f)
    return keep
# 뉴스와 안 맞는 배경(그린스크린·동물·만화 등)은 거름
BAD_TAGS = ["green screen", "greenscreen", "chroma", "animal", "lizard", "reptile", "insect", "snake", "cartoon", "animation", "matrix", "binary", "abstract", "fire", "flame", "fireworks", "forest", "snow", "christmas", "beach", "sea waves", "cards", "poker", "casino", "gambling", "dice",
            # 12/3 오매칭 사례(록 공연 무대·빨간 하트 등) 차단
            "concert", "stage", "rock", "music", "festival", "guitar", "band", "dance", "disco", "nightclub",
            "heart", "love", "valentine", "wedding", "black and white", "vintage", "retro", "old film"]
_used = set()
_credits = []
_wc_credits = []  # 위키미디어 사진 출처 (설명란에 파일·작가·이용 조건·주소 표시)
# 한국 장소 검색어면 위키미디어 사진도 섞음 (Pixabay에 한국 장소 영상이 적음)
PLACE_RE = re.compile(r"seoul|korea|gwanghwamun|namsan|han river|yeouido|cheong ?wa ?dae|blue house|yongsan|national assembly", re.I)
BROAD_PLACE_RE = re.compile(r"^(south )?(seoul|korea|korean)( (city|street|streets|night|skyline|traffic|people|crowd|downtown|road))?$", re.I)


def _reuse_commons_photo(query):
    """새 위키미디어 사진이 없을 때 이력에서 가장 오래된 사진(이번 편 미사용)을 재사용."""
    pool = []
    seen = set()
    for q in [x.strip() for x in str(query or "").split(",") if x.strip()]:
        for h in commons_search(q, UA):
            hid = h["id"]
            if hid in _job_used or hid in seen:
                continue
            seen.add(hid)
            pool.append((q, h))
    if not pool:
        return None
    pool.sort(key=lambda item: (_clip_age_rank(item[1]["id"]), -item[1]["score"], item[1]["rank"]))
    for q, h in pool[:3]:
        ext = ".png" if h["url"].lower().endswith(".png") else ".jpg"
        path = f"wc_{h['id'][3:]}{ext}"
        try:
            if not (os.path.exists(path) and os.path.getsize(path) > 1000):
                req = urllib.request.Request(h["url"], headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=120) as r, open(path, "wb") as f:
                    f.write(r.read())
            if os.path.getsize(path) <= 1000:
                os.remove(path)
                continue
            print(f"위키미디어 사진 재사용(가장 오래된 이력, '{q}'): {h['title'][:70]} · 순위 {_clip_age_rank(h['id'])}")
            return path, h
        except Exception as e:  # noqa: BLE001
            print(f"위키미디어 재사용 내려받기 실패({h['title'][:40]}): {type(e).__name__}")
    return None


def commons_clip(query, seg, tag, allow_reuse=False):
    got = commons_photo(query, _used, UA)
    if not got and allow_reuse:
        got = _reuse_commons_photo(query)
    if not got:
        return None
    img, info = got
    try:
        out = still_clip(img, info, seg, f"ph_{tag}.mp4", W, H, run)
    except Exception as e:  # noqa: BLE001
        print(f"사진 장면 실패({info['title'][:40]}): {str(e)[:160]}")
        return None
    _record_clip_used(info["id"])
    _wc_credits.append(info)
    return out


def _has_korea_tag(hit):
    return bool(KOREA_TAG_RE.search(str(hit.get("tags", ""))))


def _pick_video_url(hit):
    vids = hit.get("videos") or {}
    for size in ("medium", "small", "large", "tiny"):
        v = vids.get(size)
        if isinstance(v, dict) and v.get("url"):
            return v["url"]
    return ""


def _pixabay_hits(key, q, target_pages=1):
    """Pixabay 영상 검색 결과를 page 1..target_pages까지 누적 캐시해서 반환."""
    meta = _bg_meta.setdefault(q, {"pages": 0, "exhausted": False})
    hits = _bg_cache.setdefault(q, [])
    seen_ids = {h.get("id") for h in hits}
    while meta["pages"] < target_pages and not meta["exhausted"]:
        next_page = meta["pages"] + 1
        params = {
            "key": key,
            "q": q,
            "per_page": PIXABAY_PER_PAGE,
            "page": next_page,
            "safesearch": "true",
        }
        url = "https://pixabay.com/api/videos/?" + urllib.parse.urlencode(params)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.load(r)
            page_hits = data.get("hits", [])
            total_hits = int(data.get("totalHits") or 0)
        except Exception as e:  # noqa: BLE001
            print(f"pixabay 검색 실패({q} p{next_page}): {type(e).__name__}")
            meta["exhausted"] = True
            break
        meta["pages"] = next_page
        for h in page_hits:
            hid = h.get("id")
            if hid is not None and hid not in seen_ids:
                seen_ids.add(hid)
                hits.append(h)
        if len(page_hits) < PIXABAY_PER_PAGE or (total_hits and next_page * PIXABAY_PER_PAGE >= total_hits):
            meta["exhausted"] = True
    return hits


def _filter_pixabay_hits(hits, q, skip, require_korea=False):
    out = []
    words = [w for w in q.lower().split() if len(w) > 2]
    for h in hits:
        hid = h.get("id")
        if hid is None or hid in skip:
            continue
        if not _pick_video_url(h):
            continue
        tags = str(h.get("tags", "")).lower()
        if any(b in tags for b in BAD_TAGS):
            continue
        if require_korea and not _has_korea_tag(h):
            continue
        if words and not all(w in tags for w in words):
            continue
        out.append(h)
    return out


def _download_pixabay(candidates):
    for h in candidates[:5]:
        url = _pick_video_url(h)
        if not url:
            continue
        path = f"bg_{h['id']}.mp4"
        try:
            if not (os.path.exists(path) and os.path.getsize(path) > 1000):
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=120) as r, open(path, "wb") as f:
                    f.write(r.read())
            if os.path.getsize(path) <= 1000:
                os.remove(path)
                continue
            return h, path
        except Exception as e:  # noqa: BLE001
            print(f"pixabay 내려받기 실패(id={h['id']}): {type(e).__name__}")
            if os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
    return None, None


def _recycle_pixabay(key, queries, min_dur, skip, require_korea=False):
    """새 배경이 고갈됐을 때 이력에서 가장 오래된 배경을 골라 내려받기."""
    pool = []
    seen = set()
    q_of = {}
    for q in queries:
        raw = _pixabay_hits(key, q, target_pages=PIXABAY_MAX_PAGES)
        for h in _filter_pixabay_hits(raw, q, skip, require_korea=require_korea):
            hid = h["id"]
            if hid in seen:
                continue
            seen.add(hid)
            q_of[hid] = q
            pool.append(h)
    if not pool:
        return None, None
    long_enough = [h for h in pool if h.get("duration", 0) >= min_dur] or pool
    long_enough.sort(key=lambda h: (_clip_age_rank(h["id"]), -h.get("views", 0)))
    h, path = _download_pixabay(long_enough)
    if h:
        label = "대체 한국 영상" if require_korea else "원검색어"
        print(f"배경 재사용({label}, 가장 오래된 이력): q='{q_of[h['id']]}' id={h['id']} 순위={_clip_age_rank(h['id'])}")
    return h, path


def pixabay_video(keywords, min_dur, exclude=None):
    key = os.environ.get("PIXABAY_API_KEY", "").strip()
    if not key:
        return None
    primary_qs = []
    for k in str(keywords or "").split(","):
        q = k.strip()
        if q and q not in primary_qs:
            primary_qs.append(q)
    fallback_qs = [q for q in FALLBACK_QUERIES if q not in primary_qs]
    skip = _used if exclude is None else exclude
    # 1단계: 새 배경 찾기 (원검색어 → 서울/한국 대체 검색어, 각 최대 3페이지까지 탐색)
    for q, is_fallback in [(q, False) for q in primary_qs] + [(q, True) for q in fallback_qs]:
        for page in range(1, PIXABAY_MAX_PAGES + 1):
            raw = _pixabay_hits(key, q, target_pages=page)
            hits = _filter_pixabay_hits(raw, q, skip, require_korea=is_fallback)
            if hits:
                long_enough = [h for h in hits if h.get("duration", 0) >= min_dur] or hits
                long_enough.sort(key=lambda h: -h.get("views", 0))
                top = long_enough[:10]
                chosen = random.choice(top)
                ordered = [chosen] + [x for x in top if x is not chosen]
                h, path = _download_pixabay(ordered)
                if h:
                    _record_clip_used(h["id"])
                    _credits.append(h.get("user") or "Pixabay")
                    return path
            if _bg_meta.get(q, {}).get("exhausted"):
                break
    # 2단계: 새 배경이 모두 바닥나면 이력 중 가장 오래된 배경을 재사용 (이번 편에서 이미 쓴 배경은 제외)
    recycle_skip = set(_job_used) if exclude is None else set(exclude)
    for qs, req_kr in ((primary_qs, False), (fallback_qs, True)):
        h, path = _recycle_pixabay(key, qs, min_dur, recycle_skip, require_korea=req_kr)
        if h:
            _record_clip_used(h["id"])
            _credits.append(h.get("user") or "Pixabay")
            return path
    return None


def wrap(text, width=13):
    words, lines, cur = text.split(), [], ""
    for w in words:
        if len(cur) + len(w) + (1 if cur else 0) <= width:
            cur = f"{cur} {w}".strip()
        else:
            if cur:
                lines.append(cur)
            while len(w) > width:
                lines.append(w[:width])
                w = w[width:]
            cur = w
    if cur:
        lines.append(cur)
    return lines


def ass_time(t):
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def ass_escape(s):
    return s.replace("\\", "").replace("{", "(").replace("}", ")")


def write_ass(path, title, text, dur, subs=None, card=None, title_lines=None, fmt=None, view=False, visual=None):
    style = FORMAT_STYLE.get(fmt or "issue", FORMAT_STYLE["issue"])
    brand = "구국열사" + (f" · {style['name']}" if fmt else "")
    if subs:
        # 대본에서 자막 끊는 위치를 직접 지정: 항목 하나 = 화면 한 번, \n = 줄바꿈
        chunks = [[x.strip() for x in str(s).split("\n") if x.strip()] for s in subs]
        chunks = [c for c in chunks if c] or [[text]]
    else:
        lines = wrap(text)
        chunks = [lines[i:i + 2] for i in range(0, len(lines), 2)] or [[text]]
    total_chars = sum(len("".join(c)) for c in chunks) or 1
    t, events = 0.0, []
    newline = "\\N"
    for c in chunks:
        d = dur * len("".join(c)) / total_chars
        body = newline.join(ass_escape(x) for x in c)
        events.append(f"Dialogue: 0,{ass_time(t)},{ass_time(min(dur, t + d))},Sub,,0,0,0,,{body}")
        t += d
    tl = title_lines if title_lines else wrap(title, 15)[:2]
    title_lines = newline.join(ass_escape(x) for x in tl[:2])
    card_event = ""
    viz = visual_events(visual, dur, style["accent"], ass_time, W) if visual else []
    if viz:
        card = None  # 도표가 화면 가운데를 쓰므로 카드는 생략
        card_event = "\n".join(viz) + "\n"
    if card and card.get("big"):
        big = ass_escape(str(card["big"]))
        small = ass_escape(str(card.get("small", "")))
        body = big + (f"{newline}{{\\fs58}}{small}" if small else "")
        card_event = f"Dialogue: 0,{ass_time(0)},{ass_time(dur)},Card,,0,0,0,,{{\\pos(540,820)}}{body}\n"
    if view:
        card_event += f"Dialogue: 0,{ass_time(0)},{ass_time(dur)},ViewTag,,0,0,0,,{{\\pos(540,{390 if viz else 1150})}}{VIEW_LABEL}\n"
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,{FONT},88,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,2,2,60,60,560,1
Style: Title,{FONT},62,&H00FFFFFF,&H00FFFFFF,&H00000000,{style['title_bg']},-1,0,0,0,100,100,0,0,3,18,0,8,70,70,170,1
Style: Brand,{FONT},44,{style['accent']},{style['accent']},&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,3,0,8,60,60,90,1
Style: Card,{FONT},118,{style['accent']},{style['accent']},&H00000000,&HB4000000,-1,0,0,0,100,100,0,0,3,26,0,5,60,60,0,1
Style: ViewTag,{FONT},52,&H00000000,&H00000000,{style['accent']},{style['accent']},-1,0,0,0,100,100,0,0,3,14,0,5,60,60,0,1
{viz_style(FONT)}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,{ass_time(0)},{ass_time(dur)},Brand,,0,0,0,,{brand}
Dialogue: 0,{ass_time(0)},{ass_time(dur)},Title,,0,0,0,,{title_lines}
"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(header + card_event + "\n".join(events) + "\n")


def trim_silence(src, dst):
    """TTS 앞뒤 무음(-45dB)만 잘라내 장면 사이 늘어짐을 줄임 (실패·과절단 시 원본 유지)."""
    af = (
        "silenceremove=start_periods=1:start_duration=0:start_threshold=-45dB,"
        "areverse,"
        "silenceremove=start_periods=1:start_duration=0:start_threshold=-45dB,"
        "areverse"
    )
    try:
        run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", src, "-af", af, dst])
        if os.path.exists(dst) and duration(dst) >= 0.2:
            return dst
    except Exception as e:  # noqa: BLE001
        print(f"무음 자르기 건너뜀({src}): {str(e)[:120]}")
    return src


def bg_count(dur, visual=None):
    """배경 분할 개수: 도표 장면은 1개 유지, 일반 장면은 약 2.5초마다 교체(최대 3개)."""
    return 1 if visual else max(1, min(3, math.ceil(dur / 2.5)))


def zoom_filter(seg, zoom_in=True):
    """배경마다 1.00↔1.06 느린 줌 적용(장면마다 줌인/줌아웃 번갈아, 자막·제목은 concat 뒤 적용)."""
    frames = max(2, int(round(seg * 30)))
    prog = f"min((in-1)/{frames - 1},1)"
    z = f"1+0.06*{prog}" if zoom_in else f"1.06-0.06*{prog}"
    return f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={W}x{H}:fps=30,setsar=1"


def make_scene(i, scene, title, rate, title_lines=None, fmt=None):
    audio = f"s{i}.mp3"
    engine = tts(scene["text"], audio, rate)
    audio = trim_silence(audio, f"s{i}_trim.wav")
    dur = duration(audio) + 0.15
    ass = f"s{i}.ass"
    visual = scene.get("visual") if isinstance(scene.get("visual"), dict) else None
    write_ass(ass, title, scene["text"], dur, subs=scene.get("subs"), card=scene.get("card"), title_lines=title_lines, fmt=fmt, view=bool(scene.get("view")), visual=visual)
    kw = scene.get("keywords") or "seoul city"
    out = f"scene{i}.mp4"
    base = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps=30"
    look = f"eq=brightness=-0.12:saturation=0.85,subtitles={ass}"
    if visual:  # 도표 장면: 배경을 흐리고 어둡게 해서 도표가 잘 보이게
        look = f"boxblur=16:2,eq=brightness=-0.30:saturation=0.6,subtitles={ass}"
    # 약 2.5초마다 배경 교체(최대 3개), 도표 장면은 1개 유지
    n = bg_count(dur, visual)
    seg = dur / n + 0.5
    # 배경 출처 섞기: photo(위키미디어 검색어)가 있으면 첫 칸을 사진으로, 한국 장소 검색어면 둘째 칸을 사진으로
    photo_q = str(scene.get("photo") or "").strip()
    # 한국 장소 검색어 자동 사진은 장소가 구체적일 때만('seoul city'·'korea'처럼 넓은 말은 빼고 Pixabay 영상 사용)
    place = next((k.strip() for k in kw.split(",") if PLACE_RE.search(k) and not BROAD_PLACE_RE.match(k.strip())), "")
    plan = ["pixabay"] * n
    if photo_q and not visual:
        plan[0] = "photo"
    elif place and n >= 2:
        plan[1] = "photo"
    bgs = []
    for k, src in enumerate(plan):
        b = commons_clip(photo_q or place, seg, f"{i}_{k}") if src == "photo" else None
        if not b:
            b = pixabay_video(kw, seg)
        if not b and (photo_q or place):
            b = commons_clip(photo_q or place, seg, f"{i}_{k}", allow_reuse=True)
        if b:
            bgs.append(b)
    if not bgs:
        raise NoBackgroundError(f"장면 {i + 1} 배경 확보 실패(단색 금지): keywords={kw!r}, photo={photo_q!r}")
    print(f"[장면 {i + 1}] 배경 {len(bgs)}개: {', '.join(bgs)}")
    inputs, parts = [], []
    seg = dur / len(bgs)
    zf = zoom_filter(seg, zoom_in=(i % 2 == 0))
    for k, b in enumerate(bgs):
        inputs += ["-stream_loop", "-1", "-i", b]
        parts.append(f"[{k}:v]{base},trim=duration={seg + 0.05:.2f},setpts=PTS-STARTPTS,{zf}[c{k}]")
    nv = max(1, len(bgs))
    joined = "".join(f"[c{k}]" for k in range(nv))
    fc = ";".join(parts) + (f";{joined}concat=n={nv}:v=1:a=0[cv]" if nv > 1 else ";[c0]null[cv]") + f";[cv]{look}[v];[{nv}:a]apad=pad_dur=0.15[a]"
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs, "-i", audio, "-filter_complex", fc, "-map", "[v]", "-map", "[a]", "-t", f"{dur:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", out])
    return out, dur, engine


def render(job):
    script = job["script"]
    title = script["title"]
    for rate in ["+12%", "+28%"]:
        random.seed(str(job.get("id", title)))  # 같은 대본이면 시험·실제 제작 화면이 같도록
        _used.clear()
        _used.update(_blocked)
        _job_used.clear()
        _credits.clear()
        _wc_credits.clear()
        parts, total, engines = [], 0.0, set()
        for i, sc in enumerate(script["scenes"]):
            p, d, eng = make_scene(i, sc, title, rate, script.get("title_lines"), script.get("format"))
            parts.append(p)
            total += d
            engines.add(eng)
        if total <= 58.5:
            break
        print(f"길이 {total:.1f}초 → 더 빠르게 다시 낭독")
    picked = list(dict.fromkeys(_job_used))
    _blocked.update(picked)  # 같은 실행의 다른 편과 겹치지 않게
    for cid in picked:
        if cid in _batch_used:
            _batch_used.remove(cid)
        _batch_used.append(cid)
    job["_new_clips"] = picked  # 업로드에 성공한 편만 배경 기록에 남김
    with open("list.txt", "w") as f:
        f.write("\n".join(f"file '{p}'" for p in parts))
    final = f"short_{job['id']}.mp4"
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", "list.txt", "-c", "copy", "-t", "59", final])
    return final, min(total, 59.0), engines


# ── 주간 정리(긴 영상, 가로 16:9) ──
WEEKLY_ACCENT = "&H0000D7FF"


def write_ass_wide(path, heading, text, dur, card=None, view=False):
    lines = wrap(text, 26)
    chunks = [lines[i:i + 2] for i in range(0, len(lines), 2)] or [[text]]
    total_chars = sum(len("".join(c)) for c in chunks) or 1
    t, events = 0.0, []
    newline = "\\N"
    for c in chunks:
        d = dur * len("".join(c)) / total_chars
        events.append(f"Dialogue: 0,{ass_time(t)},{ass_time(min(dur, t + d))},Sub,,0,0,0,,{newline.join(ass_escape(x) for x in c)}")
        t += d
    extra = ""
    if card and card.get("big"):
        big = ass_escape(str(card["big"]))
        small = ass_escape(str(card.get("small", "")))
        body = big + (f"{newline}{{\\fs52}}{small}" if small else "")
        extra += f"Dialogue: 0,{ass_time(0)},{ass_time(dur)},Card,,0,0,0,,{{\\pos(960,460)}}{body}\n"
    if view:
        extra += f"Dialogue: 0,{ass_time(0)},{ass_time(dur)},ViewTag,,0,0,0,,{{\\pos(960,680)}}{VIEW_LABEL}\n"
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {WW}
PlayResY: {WH}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,{FONT},64,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,5,2,2,120,120,80,1
Style: Head,{FONT},46,&H00FFFFFF,&H00FFFFFF,&H00000000,&HD0102080,-1,0,0,0,100,100,0,0,3,14,0,7,60,60,50,1
Style: Brand,{FONT},40,{WEEKLY_ACCENT},{WEEKLY_ACCENT},&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,3,0,9,60,60,50,1
Style: Card,{FONT},104,{WEEKLY_ACCENT},{WEEKLY_ACCENT},&H00000000,&HB4000000,-1,0,0,0,100,100,0,0,3,24,0,5,60,60,0,1
Style: ViewTag,{FONT},48,&H00000000,&H00000000,{WEEKLY_ACCENT},{WEEKLY_ACCENT},-1,0,0,0,100,100,0,0,3,12,0,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,{ass_time(0)},{ass_time(dur)},Brand,,0,0,0,,구국열사 · 이번 주 정리
Dialogue: 0,{ass_time(0)},{ass_time(dur)},Head,,0,0,0,,{ass_escape(heading)}
"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(header + extra + "\n".join(events) + "\n")


def make_wide_scene(i, scene, heading, rate, used_local):
    audio = f"w{i}.mp3"
    engine = tts(scene["text"], audio, rate)
    dur = duration(audio) + 0.4
    ass = f"w{i}.ass"
    write_ass_wide(ass, heading, scene["text"], dur, card=scene.get("card"), view=bool(scene.get("view")))
    out = f"wscene{i}.mp4"
    base = f"scale={WW}:{WH}:force_original_aspect_ratio=increase,crop={WW}:{WH},setsar=1,fps=30"
    look = f"eq=brightness=-0.15:saturation=0.85,subtitles={ass}"
    n = max(1, min(4, int(dur // 7) + 1))  # 약 7초마다 배경 교체
    bgs = []
    for _ in range(n):
        b = pixabay_video(scene.get("keywords") or "seoul city", dur / n + 0.5)
        if not b:  # 이전 영상에서 쓴 배경도 허용(이번 영상 안에서만 안 겹치게)
            b = pixabay_video(scene.get("keywords") or "seoul city", dur / n + 0.5, exclude=used_local)
        if b:
            bgs.append(b)
            m = re.search(r"bg_(\d+)", b)
            if m:
                used_local.add(int(m.group(1)))
    if not bgs:
        raise NoBackgroundError(f"주간 정리 장면 {i + 1} 배경 확보 실패(단색 금지): keywords={scene.get('keywords')!r}")
    print(f"[주간 장면 {i + 1}] 배경 {len(bgs)}개: {', '.join(bgs)}")
    inputs, parts = [], []
    seg = dur / len(bgs)
    for k, b in enumerate(bgs):
        inputs += ["-stream_loop", "-1", "-i", b]
        parts.append(f"[{k}:v]{base},trim=duration={seg + 0.05:.2f},setpts=PTS-STARTPTS[c{k}]")
    nv = max(1, len(bgs))
    joined = "".join(f"[c{k}]" for k in range(nv))
    fc = ";".join(parts) + (f";{joined}concat=n={nv}:v=1:a=0[cv]" if nv > 1 else ";[c0]null[cv]") + f";[cv]{look}[v];[{nv}:a]apad=pad_dur=0.4[a]"
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs, "-i", audio, "-filter_complex", fc, "-map", "[v]", "-map", "[a]", "-t", f"{dur:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", out])
    return out, dur, engine


def render_weekly(job):
    script = job["script"]
    random.seed(str(job.get("id", script["title"])))
    _used.clear()
    _used.update(_blocked)
    _job_used.clear()
    _credits.clear()
    used_local = set()
    parts, chapters, total, engines, i = [], [], 0.0, set(), 0
    for ch in script.get("chapters", []):
        chapters.append((total, ch.get("heading") or "이번 주 이슈"))
        for sc in ch.get("scenes", []):
            p, d, eng = make_wide_scene(i, sc, ch.get("heading") or "", "+5%", used_local)
            parts.append(p)
            total += d
            engines.add(eng)
            i += 1
    picked = list(dict.fromkeys(_job_used))
    _blocked.update(picked)
    for cid in picked:
        if cid in _batch_used:
            _batch_used.remove(cid)
        _batch_used.append(cid)
    job["_new_clips"] = picked
    with open("wlist.txt", "w") as f:
        f.write("\n".join(f"file '{p}'" for p in parts))
    final = f"weekly_{job['id']}.mp4"
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", "wlist.txt", "-c", "copy", final])
    return final, total, engines, chapters


# 설명란 출처: 기사 주소를 그대로 넣지 않고 언론사 이름만 적는다.
# 12/5 유튜브가 설명란의 기사 링크(mt.co.kr)를 "스팸·현혹 행위" 정책 위반으로 보고 삭제 조치함.
# 외부 링크가 위반 판정을 받으면 영상 전체가 내려가고 반복 시 채널 경고(스트라이크)가 될 수 있어 링크 자체를 없앤다.
OUTLETS = {
    "yna.co.kr": "연합뉴스", "newsis.com": "뉴시스", "news1.kr": "뉴스1", "mt.co.kr": "머니투데이",
    "khan.co.kr": "경향신문", "hani.co.kr": "한겨레", "joongang.co.kr": "중앙일보", "donga.com": "동아일보",
    "chosun.com": "조선일보", "hankookilbo.com": "한국일보", "segye.com": "세계일보", "kmib.co.kr": "국민일보",
    "mk.co.kr": "매일경제", "hankyung.com": "한국경제", "fnnews.com": "파이낸셜뉴스", "etoday.co.kr": "이투데이",
    "ajunews.com": "아주경제", "dailian.co.kr": "데일리안", "newdaily.co.kr": "뉴데일리", "pennmike.com": "펜앤드마이크",
    "ytn.co.kr": "YTN", "kbs.co.kr": "KBS", "sbs.co.kr": "SBS", "imbc.com": "MBC", "tvchosun.com": "TV조선",
    "jtbc.co.kr": "JTBC", "mbn.co.kr": "MBN", "korea.kr": "대한민국 정책브리핑", "businesspost.co.kr": "비즈니스포스트",
    "bizwatch.co.kr": "비즈워치", "einfomax.co.kr": "연합인포맥스", "newspim.com": "뉴스핌", "lawtimes.co.kr": "법률신문",
    "aptn.co.kr": "아파트관리신문", "vop.co.kr": "민중의소리", "koreadaily.com": "미주중앙일보", "edaily.co.kr": "이데일리",
    "heraldcorp.com": "헤럴드경제", "seoul.co.kr": "서울신문", "munhwa.com": "문화일보", "sedaily.com": "서울경제",
}


def source_lines(sources):
    names = []
    for u in sources or []:
        host = urllib.parse.urlparse(u if "://" in u else "https://" + u).hostname or ""
        host = host.lower()
        name = next((v for k, v in OUTLETS.items() if host == k or host.endswith("." + k)), None)
        if not name:
            # 모르는 언론사는 주소 대신 "언론 보도"로만 적는다(점(.)이 있으면 유튜브가 링크로 바꿀 수 있음)
            name = "언론 보도"
        if name not in names:
            names.append(name)
    return "\n".join(f"- {n}" for n in names) or "- (출처 없음)"


def stamp(sec):
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}" if sec < 3600 else f"{sec // 3600}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"


def describe_weekly(job, chapters):
    s = job["script"]
    src = source_lines(s.get("sources", []))
    credits = ", ".join(dict.fromkeys(_credits)) or "Pixabay"
    # 유튜브 챕터: 첫 항목 0:00, 3개 이상, 각 10초 이상일 때 표시됨
    marks = []
    for start, heading in chapters:
        if marks and start - marks[-1][0] < 10:
            continue
        marks.append((0 if not marks else start, heading))
    chap = "\n".join(f"{stamp(t)} {h}" for t, h in marks) if len(marks) >= 3 else ""
    tags = " ".join(h if h.startswith("#") else f"#{h}" for h in s.get("hashtags", []))
    return f"""{s['title']}

{chap}

[출처]
{src}

[배경 영상] Pixabay (https://pixabay.com) — {credits}
[안내] 이 영상은 AI 음성으로 제작되었습니다. 해설은 채널의 의견입니다.

{tags}""".replace("\n\n\n", "\n\n")


def media_credits():
    lines = []
    if _credits or not _wc_credits:
        lines.append(f"[배경 영상] Pixabay (https://pixabay.com) — {', '.join(dict.fromkeys(_credits)) or 'Pixabay'}")
    if _wc_credits:
        lines.append("[사진] Wikimedia Commons")
        seen = set()
        for c in _wc_credits:
            if c["id"] in seen:
                continue
            seen.add(c["id"])
            lines.append(f"- {c['artist']}, {c['license']} · {c['page']}")
    return "\n".join(lines)


def describe(job):
    s = job["script"]
    src = source_lines(s.get("sources", []))
    tags = " ".join(["#Shorts", *[h if h.startswith("#") else f"#{h}" for h in s.get("hashtags", [])]])
    q = str(s.get("question") or "").strip()
    head = f"{q}\n\n{s['title']}" if q else s["title"]
    return f"""{head}

[출처]
{src}

{media_credits()}
[안내] 이 영상은 AI 음성으로 제작되었습니다. 해설은 채널의 의견입니다.

{tags}"""


def report(job_id, body):
    token = os.environ.get("SHORTS_HOOK_TOKEN", "").strip()
    req = urllib.request.Request(f"{HUB}/api/shorts/hook/jobs/{job_id}/result", data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json", "x-shorts-token": token, "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            print("HUB_RESULT " + r.read().decode()[:200])
    except Exception as e:  # noqa: BLE001
        print(f"HUB 보고 실패: {type(e).__name__}")


def main():
    with open(sys.argv[1], encoding="utf-8") as _jf:
        jobs = json.load(_jf)
    run_url = f"{os.environ.get('GITHUB_SERVER_URL', '')}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
    failed = 0
    for job in jobs:
        try:
            s = job["script"]
            if job.get("kind") == "weekly" or s.get("kind") == "weekly":
                final, dur, engines, chapters = render_weekly(job)
                if os.environ.get("DRY_RUN", "").strip() in ("1", "yes", "true"):
                    print(f"[시험 모드] 주간 정리 업로드 생략: {final} {dur:.1f}초 챕터={len(chapters)}")
                    continue
                # 공개 전환은 대표님이 Studio에서 직접 (제작기는 항상 비공개, approved 미전달)
                res = upload(final, s["title"][:100], describe_weekly(job, chapters), privacy="private", tags=[h.lstrip("#") for h in s.get("hashtags", [])][:10])
                _run_new.extend(job.get("_new_clips", []))
                report(job["id"], {"ok": True, "videoId": res["videoId"], "url": f"https://youtu.be/{res['videoId']}", "channelTitle": res.get("channelTitle"), "privacy": res.get("privacy"), "durationSec": round(dur, 1), "runUrl": run_url, "tts": sorted(engines)})
                continue
            final, dur, engines = render(job)
            if os.environ.get("DRY_RUN", "").strip() in ("1", "yes", "true"):
                print(f"[시험 모드] 업로드 생략: {final} {dur:.1f}초 배경={_credits} 사진={[c['title'][:30] for c in _wc_credits]}")
                print(describe(job))
                # 장면마다 끝나기 직전 화면을 미리보기로 남김 (도표 애니메이션이 다 그려진 상태 확인용)
                os.makedirs("previews", exist_ok=True)
                k = 0
                while os.path.exists(f"scene{k}.mp4"):
                    try:
                        d = duration(f"scene{k}.mp4")
                        run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.1, d - 0.6):.2f}", "-i", f"scene{k}.mp4", "-frames:v", "1", "-vf", "scale=360:-1", f"previews/scene{k}.jpg"])
                        run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", "0.8", "-i", f"scene{k}.mp4", "-frames:v", "1", "-vf", "scale=360:-1", f"previews/scene{k}_start.jpg"])
                    except Exception as e:  # noqa: BLE001
                        print(f"미리보기 실패 scene{k}: {e}")
                    k += 1
                continue
            # 공개 전환은 대표님이 검수 후 Studio에서 직접 (제작기는 항상 비공개, approved 미전달 → public 요청도 private로 강제)
            res = upload(final, s["title"][:100], describe(job), privacy="private", tags=[h.lstrip("#") for h in s.get("hashtags", [])][:10])
            _run_new.extend(job.get("_new_clips", []))
            print(f"[업로드] {job['id']} → {res.get('url')} ({res.get('privacy')})")
            report(job["id"], {"ok": True, "videoId": res["videoId"], "url": res["url"], "channelTitle": res.get("channelTitle"), "privacy": res.get("privacy"), "privacyMismatch": bool(res.get("privacyMismatch")), "durationSec": round(dur, 1), "runUrl": run_url, "tts": sorted(engines)})
        except SystemExit as e:
            failed += 1
            print(f"[실패] {job.get('id')}: {str(e)[:300]}")
            report(job["id"], {"ok": False, "error": str(e)[:300], "runUrl": run_url})
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"[실패] {job.get('id')}: {type(e).__name__}: {str(e)[:300]}")
            report(job["id"], {"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}", "runUrl": run_url})
    if os.environ.get("DRY_RUN", "").strip() not in ("1", "yes", "true"):
        kept = save_history()
        print(f"배경 기록 저장: 이번 사용 {len(_run_new)}개, 누적 {len(kept)}개")
    if failed:
        sys.exit(f"{failed}건 실패")


if __name__ == "__main__":
    main()
