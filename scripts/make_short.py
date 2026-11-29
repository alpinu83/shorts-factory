"""CEO Hub에서 가져온 대본으로 세로 쇼츠를 만들고 구국열사 채널에 비공개 업로드한 뒤 결과를 보고.

v2 (시청 유지율 중심):
- 첫 화면 "훅": 어두운 배경 위 큰 문구가 튀어나오며 '쿵' 효과음 + 훅 문장 낭독
- 단어 단위 자막: edge-tts 단어 시간에 맞춰 2~3어절씩 팝업, 숫자·강조어는 노란색
- 배경: 장면마다 3초 안팎으로 컷을 나누고 천천히 줌인/줌아웃, 세로·한국 영상 우선
- 숫자 장면: 흐린 배경 위 큰 숫자 카드(예: 41%)
- 팩트/의견 배지(낭독에서 '사실 | ' 같은 머리표 제거), 주제 칩, 진행 바
- 장면 전환 '휙' 효과음, 음량 표준화(-14 LUFS)
대본 형식은 기존(text, keywords)과 새 필드(hook, label, source, emphasis, visual) 모두 지원.
비밀값은 환경변수로만 받고 출력하지 않음. NO_UPLOAD=1이면 업로드·보고 없이 파일만 만든다(시험용).
"""
import asyncio
import bisect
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

UA = "Mozilla/5.0 (X11; Linux x86_64) CEO-Shorts/2.0 (+https://alpinu83.github.io/shorts-factory/)"
HUB = os.environ.get("HUB_URL", "https://ai-ceo-hub.onrender.com").rstrip("/")
VOICE = os.environ.get("TTS_VOICE", "ko-KR-InJoonNeural")
NO_UPLOAD = os.environ.get("NO_UPLOAD", "") == "1"
W, H = 1080, 1920
FPS = 30
SEG_SEC = 3.0  # 배경 컷 길이(초)
GOLD = "&H00D2FF&"  # ASS 인라인 색(BBGGRR) = #FFD200
WHITE = "&HFFFFFF&"
FACT_BGR = "A0501E"  # 파랑
OPINION_BGR = "1E46D2"  # 주황빨강

KOREA_FALLBACKS = [
    "seoul city skyline", "seoul night street", "seoul street crowd", "korean flag",
    "gwanghwamun", "han river seoul", "seoul subway", "seoul traffic night", "korea city aerial",
]
LABEL_RE = re.compile(r"^\s*[\(\[]?\s*(사실|팩트|보도|해설|의견|분석|주장|논평)\s*[\)\]]?\s*[|:：·\-]\s*")
NUM_RE = re.compile(r"\d")


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} 실패: {p.stderr[-600:]}")
    return p.stdout


def duration(path):
    return float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]).strip())


def pick_fonts():
    try:
        names = run(["fc-list", ":", "family"])
    except Exception:  # noqa: BLE001
        names = ""
    heavy = os.environ.get("SHORTS_FONT") or ("Noto Sans CJK KR Black" if "Noto Sans CJK KR Black" in names else "Noto Sans CJK KR")
    return heavy, "Noto Sans CJK KR"


FONT, FONT_REG = pick_fonts()


# ---------------------------------------------------------------- 대본 정리

def clean_scene(sc):
    """'사실 | 연합뉴스 보도: ...' 같은 머리표는 낭독하지 않고 배지로 옮긴다."""
    text = str(sc.get("text") or "").strip()
    label = str(sc.get("label") or "").strip().lower()
    m = LABEL_RE.match(text)
    if m:
        kind = m.group(1)
        text = text[m.end():].strip()
        if not label:
            label = "fact" if kind in ("사실", "팩트", "보도") else "opinion"
    source = str(sc.get("source") or "").strip()
    m2 = re.match(r"^([가-힣A-Za-z0-9]{2,10})\s*보도(?:에 따르면)?\s*[:：,]\s*", text)
    if m2:
        source = source or m2.group(1)
        text = text[m2.end():].strip()
        label = label or "fact"
    if label in ("사실", "팩트"):
        label = "fact"
    if label in ("의견", "해설", "분석"):
        label = "opinion"
    if label not in ("fact", "opinion"):
        label = ""
    emphasis = [str(x).strip() for x in (sc.get("emphasis") or []) if str(x).strip()][:4]
    visual = sc.get("visual") if isinstance(sc.get("visual"), dict) else {}
    return {
        "text": text,
        "label": label,
        "source": source[:10],
        "emphasis": emphasis,
        "visual": {"type": str(visual.get("type") or "").lower(), "value": str(visual.get("value") or "").strip()[:9], "label": str(visual.get("label") or "").strip()[:16]},
        "keywords": str(sc.get("keywords") or "").strip(),
    }


def hook_text(script):
    h = str(script.get("hook") or "").strip() or str(script.get("title") or "").strip()
    return re.sub(r"\s*#\S+", "", h)[:26]


# ---------------------------------------------------------------- 음성 + 단어 시간

async def _edge(text, out, rate):
    import edge_tts

    try:
        comm = edge_tts.Communicate(text, VOICE, rate=rate, boundary="WordBoundary")
    except TypeError:
        comm = edge_tts.Communicate(text, VOICE, rate=rate)
    words = []
    with open(out, "wb") as f:
        async for ch in comm.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                words.append((ch["offset"] / 1e7, ch["duration"] / 1e7, ch["text"]))
    return words


def tts(text, out, rate):
    try:
        words = asyncio.run(_edge(text, out, rate))
        if os.path.getsize(out) > 1000:
            return "edge-tts", words
    except Exception as e:  # noqa: BLE001
        print(f"edge-tts 실패 → gTTS로 대체: {str(e)[:160]}")
    from gtts import gTTS

    gTTS(text=text, lang="ko").save(out)
    return "gtts", []


def _norm(s):
    return re.sub(r"[^\w]", "", s)


def word_times(text, words, dur):
    """원문 어절마다 (시작, 길이, 어절). edge-tts 단어 경계를 글자 위치로 대응시키고, 없으면 글자 수 비례."""
    toks = text.split()
    if not toks:
        return []
    tok_pos, acc = [], 0
    for t in toks:
        tok_pos.append(acc)
        acc += max(1, len(_norm(t)))
    total_t = acc
    starts = []
    if words:
        w_pos, wacc = [], 0
        for _, _, wt in words:
            w_pos.append(wacc)
            wacc += max(1, len(_norm(wt)))
        scale = wacc / total_t
        for p in tok_pos:
            q = p * scale
            k = max(0, bisect.bisect_right(w_pos, q) - 1)
            ws, wd, wt = words[k]
            frac = (q - w_pos[k]) / max(1, len(_norm(wt)))
            starts.append(ws + min(1.0, frac) * wd)
        end_all = words[-1][0] + words[-1][1]
    else:
        span = max(0.5, dur - 0.15)
        starts = [0.05 + span * p / total_t for p in tok_pos]
        end_all = dur
    out = []
    for i, t in enumerate(toks):
        en = starts[i + 1] if i + 1 < len(toks) else end_all
        out.append((starts[i], max(0.12, en - starts[i]), t))
    return out


def chunk_words(words, max_chars=8, max_words=3):
    chunks, cur = [], []
    for w in words:
        if cur and sum(len(x[2]) for x in cur) + len(w[2]) > max_chars + 2:
            chunks.append(cur)
            cur = []
        cur.append(w)
        if sum(len(x[2]) for x in cur) >= max_chars or len(cur) >= max_words or re.search(r"[.?!,…]$", w[2]):
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    return chunks


# ---------------------------------------------------------------- 배경 영상

_search_cache, _used, _credits = {}, set(), []


def _pixabay(q):
    key = os.environ.get("PIXABAY_API_KEY", "").strip()
    if not key or not q:
        return []
    if q in _search_cache:
        return _search_cache[q]
    url = "https://pixabay.com/api/videos/?" + urllib.parse.urlencode({"key": key, "q": q, "per_page": 40, "safesearch": "true"})
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            hits = json.load(r).get("hits", [])
    except Exception as e:  # noqa: BLE001
        print(f"pixabay 검색 실패({q}): {type(e).__name__}")
        hits = []
    _search_cache[q] = hits
    return hits


def queries_for(keywords):
    kws = [k.strip() for k in re.split(r"[,/]", keywords or "") if k.strip()]
    qs = []
    for k in kws[:3]:
        if not re.search(r"seoul|korea", k, re.I):
            qs.append(f"seoul {k}")
        qs.append(k)
    fb = KOREA_FALLBACKS[:]
    random.shuffle(fb)
    return qs + fb


def _best_file(h):
    vids = h.get("videos", {})
    for k in ("large", "medium", "small"):
        v = vids.get(k) or {}
        if v.get("url") and v.get("width", 0) <= 3840:
            return v
    return None


def fetch_clip(keywords, min_dur):
    for q in queries_for(keywords):
        hits = [h for h in _pixabay(q) if h["id"] not in _used and h.get("duration", 0) >= min(min_dur, 4)]
        if not hits:
            continue
        # 세로 영상 우선, 그다음 인기순
        def score(h):
            v = h.get("videos", {}).get("medium", {})
            portrait = v.get("height", 0) > v.get("width", 1)
            return (portrait, h.get("views", 0))

        hits.sort(key=score, reverse=True)
        h = random.choice(hits[:4])
        _used.add(h["id"])
        v = _best_file(h)
        if not v:
            continue
        path = f"bg_{h['id']}.mp4"
        if not os.path.exists(path):
            try:
                req = urllib.request.Request(v["url"], headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=180) as r, open(path, "wb") as f:
                    f.write(r.read())
            except Exception as e:  # noqa: BLE001
                print(f"배경 다운로드 실패: {type(e).__name__}")
                continue
        _credits.append(h.get("user") or "Pixabay")
        return path, float(h.get("duration") or 0)
    return None, 0.0


def segment_video(src, src_dur, seg_dur, out, zoom_in=True, blur=False):
    """원본에서 seg_dur초를 잘라 9:16으로 채우고 천천히 줌. 원본이 없으면 어두운 그라데이션."""
    frames = max(1, int(round(seg_dur * FPS)))
    step = 0.12 / frames
    z = f"min(1+{step:.6f}*on,1.12)" if zoom_in else f"max(1.12-{step:.6f}*on,1.0)"
    look = "eq=contrast=1.08:saturation=1.15:brightness=-0.03,vignette=PI/5"
    if blur:
        look = "boxblur=24:2,eq=brightness=-0.25:saturation=0.85"
    sw, sh = int(W * 1.12) // 2 * 2, int(H * 1.12) // 2 * 2
    vf = (
        f"fps={FPS},scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=lanczos,crop={sw}:{sh},"
        f"zoompan=z='{z}':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps={FPS},"
        f"{look},setsar=1,format=yuv420p"
    )
    if src:
        start = random.uniform(0, src_dur - seg_dur - 0.5) if src_dur > seg_dur + 1 else 0.0
        inputs = ["-ss", f"{start:.2f}", "-stream_loop", "-1", "-i", src]
    else:
        inputs = ["-f", "lavfi", "-i", f"gradients=s={W}x{H}:c0=0x0b1026:c1=0x3a0d12:speed=0.01:r={FPS}"]
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs, "-t", f"{seg_dur:.3f}", "-vf", vf, "-an",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-r", str(FPS), out])


# ---------------------------------------------------------------- 자막(ASS)

def ass_time(t):
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def ass_escape(s):
    return str(s).replace("\\", "").replace("{", "(").replace("}", ")")


def colorize(word, emphasis):
    w = ass_escape(word)
    hit = NUM_RE.search(word) or any(e and (e in word or word.strip(".,?!") in e) for e in emphasis)
    return f"{{\\1c{GOLD}}}{w}{{\\1c{WHITE}}}" if hit else w


def text_width(s, fs):
    return sum((1.0 if re.match(r"[가-힣]", ch) else 0.62) for ch in s) * fs


def ass_header():
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{FONT},98,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,8,4,5,40,40,0,1
Style: Hook,{FONT},118,&H00FFFFFF,&H00FFFFFF,&H00000000,&HA0000000,-1,0,0,0,100,100,-2,0,1,10,6,5,50,50,0,1
Style: Topic,{FONT_REG},50,&H00FFFFFF,&H00FFFFFF,&H64000000,&H64000000,-1,0,0,0,100,100,0,0,3,14,0,8,90,90,168,1
Style: Badge,{FONT},50,&H00FFFFFF,&H00FFFFFF,&H00{FACT_BGR},&H00{FACT_BGR},-1,0,0,0,100,100,0,0,3,12,0,8,90,90,268,1
Style: Brand,{FONT},44,&H0000D2FF,&H0000D2FF,&H00000000,&H00000000,-1,0,0,0,100,100,1,0,1,3,0,8,60,60,92,1
Style: Stat,{FONT},240,&H0000D2FF,&H0000D2FF,&H00000000,&H96000000,-1,0,0,0,100,100,-4,0,1,10,8,5,40,40,0,1
Style: StatLabel,{FONT},66,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,7,4,5,40,40,0,1
Style: Bar,{FONT_REG},10,&H0000D2FF,&H0000D2FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


POP = "{\\fscx80\\fscy80\\t(0,110,\\fscx105\\fscy105)\\t(110,180,\\fscx100\\fscy100)}"


def wrap_hook(text, width=8):
    lines, cur = [], ""
    for w in text.split():
        if not cur or len(cur) + len(w) + 1 <= width:
            cur = f"{cur} {w}".strip()
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines[:3]


def write_scene_ass(path, sc, words, dur, title, hook, lead):
    ev = [f"Dialogue: 0,{ass_time(0)},{ass_time(dur)},Brand,,0,0,0,,구국열사"]
    if lead > 0:
        body = "\\N".join(colorize(x, sc["emphasis"]) for x in wrap_hook(hook))
        ev.append(f"Dialogue: 3,{ass_time(0)},{ass_time(lead)},Hook,,0,0,0,,{{\\pos({W//2},{int(H*0.44)})\\fscx65\\fscy65\\t(0,170,\\fscx108\\fscy108)\\t(170,260,\\fscx100\\fscy100)}}{body}")
    topic = ass_escape(re.sub(r"\s*#\S+", "", title)[:17])
    ev.append(f"Dialogue: 0,{ass_time(lead)},{ass_time(dur)},Topic,,0,0,0,,{topic}")
    if sc["label"]:
        if sc["label"] == "fact":
            txt, bgr = (f"팩트 · {sc['source']} 보도" if sc["source"] else "팩트"), FACT_BGR
        else:
            txt, bgr = "해설 · 의견", OPINION_BGR
        ev.append(f"Dialogue: 1,{ass_time(lead)},{ass_time(dur)},Badge,,0,0,0,,{{\\3c&H{bgr}&\\4c&H{bgr}&}}{ass_escape(txt)}")
    if sc["visual"]["type"] == "stat" and sc["visual"]["value"]:
        val = sc["visual"]["value"]
        fs = int(min(240, 960 / max(1.0, text_width(val, 1))))
        ev.append(f"Dialogue: 2,{ass_time(lead + 0.05)},{ass_time(dur)},Stat,,0,0,0,,{{\\pos({W//2},{int(H*0.37)})\\fs{fs}}}{POP}{ass_escape(val)}")
        lab = sc["visual"]["label"]
        if lab:
            lfs = int(min(66, 960 / max(1.0, text_width(lab, 1))))
            ev.append(f"Dialogue: 2,{ass_time(lead + 0.2)},{ass_time(dur)},StatLabel,,0,0,0,,{{\\pos({W//2},{int(H*0.37) + fs//2 + 70})\\fs{lfs}}}{ass_escape(lab)}")
    chunks = chunk_words(words)
    for ci, c in enumerate(chunks):
        st = c[0][0]
        nxt = chunks[ci + 1][0][0] if ci + 1 < len(chunks) else dur
        en = max(st + 0.3, min(dur, nxt))
        line = " ".join(w[2] for w in c)
        fs = int(min(98, 980 / max(1.0, text_width(line, 1))))
        body = " ".join(colorize(w[2], sc["emphasis"]) for w in c)
        ev.append(f"Dialogue: 1,{ass_time(st)},{ass_time(en)},Cap,,0,0,0,,{{\\pos({W//2},{int(H*0.635)})\\fs{fs}}}{POP}{body}")
    with open(path, "w", encoding="utf-8") as f:
        f.write(ass_header() + "\n".join(ev) + "\n")


def write_progress_ass(path, total):
    ms = int(total * 1000)
    with open(path, "w", encoding="utf-8") as f:
        f.write(ass_header())
        f.write(f"Dialogue: 0,{ass_time(0)},{ass_time(total + 1)},Bar,,0,0,0,,{{\\an7\\pos(0,{H - 14})\\bord0\\shad0\\1c{GOLD}\\fscx0\\t(0,{ms},\\fscx100)\\p1}}m 0 0 l {W} 0 l {W} 14 l 0 14{{\\p0}}\n")


# ---------------------------------------------------------------- 장면 / 합치기

def auto_stat(sc):
    m = re.search(r"\d[\d,\.]*\s?(?:%p|%|퍼센트|조|억)", sc["text"])
    if m:
        sc["visual"] = {"type": "stat", "value": m.group(0).replace(" ", "").replace("퍼센트", "%")[:8], "label": sc["visual"].get("label") or ""}
        return True
    return False


TRIM_END = "areverse,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.08,areverse"
TRIM_START = "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.03"


def trim_audio(src, out, start=False):
    """TTS 앞뒤 무음 줄이기(장면은 뒤쪽만 잘라 단어 시간 유지, 훅은 앞뒤 모두)."""
    af = f"{TRIM_START},{TRIM_END}" if start else TRIM_END
    try:
        run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", src, "-af", af, "-ar", "44100", "-ac", "2", out])
        if duration(out) > 0.3:
            return out
    except Exception as e:  # noqa: BLE001
        print(f"무음 정리 생략: {str(e)[:120]}")
    return src


def make_scene(i, sc, title, hook, rate, stat_budget):
    engine, raw = tts(sc["text"], f"s{i}.mp3", rate)
    audio = trim_audio(f"s{i}.mp3", f"s{i}.wav")
    voice_dur = duration(audio)
    lead = 0.0
    if i == 0:
        tts(hook, "hook_raw.mp3", "+22%")
        hook_audio = trim_audio("hook_raw.mp3", "hook.wav", start=True)
        lead = max(1.3, duration(hook_audio) + 0.12)
    dur = lead + voice_dur + 0.12
    words = [(s + lead, d, t) for s, d, t in word_times(sc["text"], raw, voice_dur)]
    if i > 0 and stat_budget[0] > 0 and sc["visual"]["type"] != "stat" and auto_stat(sc):
        stat_budget[0] -= 1
    is_stat = sc["visual"]["type"] == "stat" and bool(sc["visual"]["value"])
    n = 1 if is_stat else max(1, math.ceil((dur - 0.6) / SEG_SEC))
    seg = dur / n
    parts = []
    for k in range(n):
        src, sdur = fetch_clip(sc["keywords"], seg)
        out = f"bg{i}_{k}.mp4"
        segment_video(src, sdur, seg, out, zoom_in=(k + i) % 2 == 0, blur=is_stat)
        parts.append(out)
    with open(f"bg{i}.txt", "w") as f:
        f.write("\n".join(f"file '{p}'" for p in parts))
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", f"bg{i}.txt", "-c", "copy", f"bg{i}.mp4"])
    ass = f"s{i}.ass"
    write_scene_ass(ass, sc, words, dur, title, hook, lead)
    vf = f"subtitles={ass}"
    inputs = ["-i", f"bg{i}.mp4", "-i", audio]
    ms = int(lead * 1000)
    if i == 0:
        vf = f"drawbox=x=0:y=0:w=iw:h=ih:color=black@0.38:t=fill:enable='lt(t,{lead:.2f})',{vf}"
        inputs += ["-i", hook_audio]
        af = f"[1:a]adelay={ms}|{ms}[s];[2:a]aresample=44100[h];[h][s]amix=inputs=2:duration=longest:normalize=0,apad[a]"
    else:
        af = "[1:a]apad[a]"
    out = f"scene{i}.mp4"
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs,
         "-filter_complex", f"[0:v]{vf},format=yuv420p[v];{af}",
         "-map", "[v]", "-map", "[a]", "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
         "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2", out])
    return out, dur, engine


def make_sfx():
    """저작권 걱정 없는 합성 효과음: 장면 전환 '휙', 훅 '쿵'."""
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anoisesrc=d=0.42:c=pink:a=0.5:r=44100",
         "-af", "highpass=f=600,lowpass=f=6000,afade=t=in:d=0.24,afade=t=out:st=0.24:d=0.18,volume=0.45", "-ac", "2", "whoosh.wav"])
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=55:d=0.7:r=44100",
         "-f", "lavfi", "-i", "anoisesrc=d=0.09:c=brown:a=0.8:r=44100",
         "-filter_complex", "[0]afade=t=out:st=0.03:d=0.65,volume=1.8[a];[1]afade=t=out:d=0.09,volume=0.6[b];[a][b]amix=inputs=2:duration=longest:normalize=0,aformat=channel_layouts=stereo",
         "impact.wav"])


def finalize(parts, durs, out):
    with open("list.txt", "w") as f:
        f.write("\n".join(f"file '{p}'" for p in parts))
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", "list.txt", "-c", "copy", "body.mp4"])
    total = min(sum(durs), 59.0)
    write_progress_ass("bar.ass", total)
    make_sfx()
    cuts, t = [], 0.0
    for d in durs[:-1]:
        t += d
        cuts.append(t)
    inputs = ["-i", "body.mp4", "-i", "impact.wav", "-i", "whoosh.wav"]
    fc, mix = [], ["[0:a]", "[1:a]"]
    if cuts:
        fc.append(f"[2:a]asplit={len(cuts)}" + "".join(f"[w{k}]" for k in range(len(cuts))))
        for k, c in enumerate(cuts):
            ms = max(0, int((c - 0.2) * 1000))
            fc.append(f"[w{k}]adelay={ms}|{ms}[wd{k}]")
            mix.append(f"[wd{k}]")
    bgm_dir = os.path.join(os.path.dirname(__file__), "..", "assets", "bgm")
    tracks = [os.path.join(bgm_dir, x) for x in os.listdir(bgm_dir)] if os.path.isdir(bgm_dir) else []
    tracks = [x for x in tracks if x.lower().endswith((".mp3", ".m4a", ".wav"))]
    if tracks:
        inputs += ["-stream_loop", "-1", "-i", random.choice(tracks)]
        fc.append(f"[3:a]volume=0.07,atrim=0:{total:.2f}[bg]")
        mix.append("[bg]")
    fc.append("".join(mix) + f"amix=inputs={len(mix)}:duration=first:dropout_transition=0:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11,aresample=44100[aout]")
    fc.append("[0:v]subtitles=bar.ass,format=yuv420p[vout]")
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", ";".join(fc),
         "-map", "[vout]", "-map", "[aout]", "-t", f"{total:.2f}", "-c:v", "libx264", "-preset", "medium", "-crf", "19",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-movflags", "+faststart", out])
    return total, bool(tracks)


def render(job):
    script = job["script"]
    title = script["title"]
    scenes = [clean_scene(s) for s in script["scenes"] if str(s.get("text") or "").strip()]
    scenes = [s for s in scenes if len(s["text"]) >= 2]
    hook = hook_text(script)
    final = f"short_{job['id']}.mp4"
    for rate in ["+10%", "+18%", "+26%"]:
        _used.clear()
        _credits.clear()
        stat_budget = [1 if any(s["visual"]["type"] == "stat" for s in scenes) else 2]
        parts, durs, engines = [], [], set()
        for i, sc in enumerate(scenes):
            p, d, eng = make_scene(i, dict(sc, visual=dict(sc["visual"])), title, hook, rate, stat_budget)
            parts.append(p)
            durs.append(d)
            engines.add(eng)
        if sum(durs) <= 58.5:
            break
        print(f"길이 {sum(durs):.1f}초 → 더 빠르게 다시 낭독")
    total, has_bgm = finalize(parts, durs, final)
    n_cuts = sum(1 for x in os.listdir(".") if re.match(r"bg\d+_\d+\.mp4$", x))
    print(f"FONT {FONT} / scenes {len(scenes)} / cuts {n_cuts}")
    return final, total, engines, has_bgm


def describe(job):
    s = job["script"]
    src = "\n".join(f"- {u}" for u in s.get("sources", [])) or "- (출처 없음)"
    credits = ", ".join(dict.fromkeys(_credits)) or "Pixabay"
    tags = " ".join(["#Shorts", *[h if h.startswith("#") else f"#{h}" for h in s.get("hashtags", [])]])
    return f"""{s['title']}

[출처]
{src}

[배경 영상] Pixabay (https://pixabay.com) — {credits}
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
    jobs = json.load(open(sys.argv[1], encoding="utf-8"))
    run_url = f"{os.environ.get('GITHUB_SERVER_URL', '')}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
    failed = 0
    for job in jobs:
        try:
            final, dur, engines, has_bgm = render(job)
            print(f"RENDERED {final} {dur:.1f}s tts={sorted(engines)} bgm={has_bgm}")
            if NO_UPLOAD:
                continue
            from youtube_upload import upload  # noqa: E402

            s = job["script"]
            res = upload(final, f"{s['title']} #Shorts"[:100], describe(job), privacy="private", tags=[h.lstrip("#") for h in s.get("hashtags", [])][:10])
            report(job["id"], {"ok": True, "videoId": res["videoId"], "url": res["url"], "channelTitle": res.get("channelTitle"), "privacy": res.get("privacy"), "durationSec": round(dur, 1), "runUrl": run_url, "tts": sorted(engines)})
        except BaseException as e:  # noqa: BLE001
            if isinstance(e, KeyboardInterrupt):
                raise
            failed += 1
            msg = str(e)[:300] if isinstance(e, SystemExit) else f"{type(e).__name__}: {str(e)[:300]}"
            print(f"FAILED {msg}")
            if not NO_UPLOAD:
                report(job["id"], {"ok": False, "error": msg, "runUrl": run_url})
    if failed:
        sys.exit(f"{failed}건 실패")


if __name__ == "__main__":
    main()
