"""쇼츠 화면 다양화 도구 (12/2 대표님 지시: Pixabay만 쓰니 단조로움)

1) 위키미디어 공용(Wikimedia Commons) 사진: 국회의사당·대법원·광화문 같은 한국 장소 사진.
   키 없이 쓰는 공개 API. 출처 표시만 하면 되는 이용 조건(퍼블릭 도메인, CC0, CC BY, 공공누리 제1유형)만 사용.
   CC BY-SA(동일조건), NC(비영리), ND(변경금지), GFDL은 쓰지 않음. 인물 사진으로 보이는 파일은 거름.
   (12/3 OUT-261203-XENU) 본문 전체 검색에 걸린 엉뚱한 사진(1904 선교 보고서·한국전쟁기 사진·방송사 사옥 등)이
   무작위로 뽑히던 문제 수정: 검색어 단어가 파일 제목·분류에 실제로 있어야 하고(관련성 검사), 한국 관련 사진이어야 하며,
   1990년 이전 사진·흑백·스캔 문서·지도·그림은 뺌. 점수가 가장 높은 사진을 고르고, 맞는 사진이 없으면 None → Pixabay 영상으로 대체.
2) 제작기가 직접 그리는 도표 장면(visual): 막대(bar) · 발언 비교(compare) · 일정(timeline).
   ASS 자막 그리기 기능으로 배경 영상 위에 애니메이션으로 그림. 저작권·비용 없음.
"""
import html
import json
import random
import re
import urllib.parse
import urllib.request

COMMONS_API = "https://commons.wikimedia.org/w/api.php"

# 사람이 주인공인 사진(정치인 얼굴 + 다른 사람 이름 자막 = 오해)은 거름
PEOPLE_RE = re.compile(
    r"portrait|headshot|cropped|official photo|profile|speech|speaking|meeting|visit|ceremony|conference|rally|campaign|"
    r"candidate|president|minister|chairman|chairperson|mayor|governor|leader|lawmaker|senator|ambassador|selfie|wedding|"
    r"family|people|crowd|protest|demonstrat|signing|talks|summit|award|interview|actor|actress|singer|idol|player|"
    r"commemorative|group photo|inauguration|sworn|swearing|opening of the|"
    r"magazine|marie claire|photoshoot|pictorial|fansign|fan meeting|concert|showcase|red carpet|"
    r"\b\d{6}[_ ][A-Z][a-z]+",  # 12/5: "052920_Jang_Won-young_for_Marie_Claire" 같은 연예인 화보가 경제 쇼츠에 섞임
    re.I,
)
# 분류(카테고리)로 인물 사진 거름: 제목이 이름뿐인 사진(예: 역대 대법원장 사진)도 잡힘
PEOPLE_CAT_RE = re.compile(
    r"births|deaths|portrait|people|\bmen\b|women|politician|justices|judges|members of|presidents of|prime ministers|ministers of|"
    r"officials|lawyers|actors|actresses|singers|athletes|personnel|faces|families|living people|"
    r"musicians|entertainers|models|celebrit|television personalities|k-pop|girl groups|boy groups|idols",
    re.I,
)


# 옛 퍼블릭 도메인 자료(스캔 문서·흑백·전쟁기 사진·지도·그림 등)는 현재 뉴스 배경으로 부적합 → 제목·분류에 보이면 뺌
OLD_RE = re.compile(
    r"black[ -]and[ -]white|b&w|monochrome|grayscale|greyscale|sepia|historical|history of|old photo|vintage|archive|archival|"
    r"\bscan|\bbook|page \d|\bp\. ?\d|\breport\b|magazine|newspaper|journal|document|manuscript|\bletter\b|postcard|stamp|\bcoin|banknote|"
    r"\bmap\b|\bmaps\b|diagram|\bchart|drawing|illustration|painting|engraving|lithograph|poster|logo|emblem|flag of|seal of|"
    r"korean war|world war|japanese occupation|japanese rule|government-general|joseon|korean empire|colonial|\bmission\b|missionar|"
    r"u\.s\. army|\bus army|united states army|u\.s\. navy|u\.s\. air force|usfk|dvids|soldiers|troops|\bnara\b|library of congress|"
    r"broadcasting|broadcaster|\btbs\b|\bkbs\b|\bmbc\b|\bsbs\b|concert|\bstage\b|festival",
    re.I,
)
# 제목·분류에 1990년 이전 연도(예: 1904, 1950s in Seoul)가 보이면 옛 사진으로 봄
OLD_YEAR_RE = re.compile(r"(?<!\d)(18\d\d|19[0-8]\d)(?:s)?(?!\d)")
# 분류는 '1950s in Seoul', 'Photographs taken in 1972'처럼 촬영 시기를 뜻하는 형태만 봄 ('Buildings completed in 1975'는 허용)
OLD_CAT_RE = re.compile(r"(?<!\d)(18\d\d|19[0-8]\d)s? in\b|(?:photographs|photos|images|taken) (?:taken )?(?:in|from) (18\d\d|19[0-8]\d)")
# 이 채널 배경은 한국 장소 사진만 씀: 제목·분류에 한국 맥락이 있어야 함
KOREA_RE = re.compile(
    r"korea|seoul|busan|incheon|gyeonggi|sejong|gwanghwamun|yeouido|yongsan|jongno|gangnam|han river|hangang|namsan|"
    r"cheong ?wa ?dae|blue house|gyeongbokgung|deoksugung|[\uac00-\ud7a3]",
    re.I,
)
# 관련성 계산에서 빼는 흔한 단어
STOP = {"of", "the", "in", "and", "at", "on", "for", "to", "a", "an", "south", "republic", "photo", "view", "filetype", "bitmap"}
MIN_YEAR = 1990


def _tokens(q):
    out = []
    for t in re.findall(r"[a-z0-9\uac00-\ud7a3]+", str(q or "").lower()):
        if t in STOP or len(t) < 2:
            continue
        t = "korea" if t in ("korean", "koreas") else t
        if len(t) > 4 and t.endswith("s") and not t.endswith("ss"):
            t = t[:-1]  # buildings → building
        if t not in out:
            out.append(t)
    return out


def _year(meta_date):
    m = re.search(r"(?<!\d)(1[89]\d\d|20\d\d)(?!\d)", _plain(meta_date))
    return int(m.group(1)) if m else None


def relevance(query, title, cats, date=""):
    """검색어와 사진의 관련성 점수(0~1)와 탈락 사유. 사유가 있으면 쓰지 않음.
    - 검색어 단어 중 제목·분류에 실제로 있는 비율(제목 1점, 분류만 0.7점)
    - 한국 맥락 없음 / 옛 자료·흑백·문서 / 1990년 이전 촬영 → 탈락"""
    toks = _tokens(query)
    t_low = str(title or "").lower()
    c_low = str(cats or "").lower()
    hay_t = " ".join(_tokens(t_low))
    hay_c = " ".join(_tokens(c_low))
    if OLD_RE.search(t_low) or OLD_RE.search(c_low):
        return 0.0, "옛 자료·문서·흑백·무관 주제"
    if OLD_YEAR_RE.search(t_low) or OLD_CAT_RE.search(c_low):
        return 0.0, "1990년 이전 연도 표기"
    y = _year(date)
    if y and y < MIN_YEAR:
        return 0.0, f"촬영 {y}년"
    if not KOREA_RE.search(t_low + " " + c_low):
        return 0.0, "한국 관련 아님"
    if not toks:
        return 0.0, "검색어 없음"
    got = 0.0
    for tk in toks:
        if re.search(rf"\b{re.escape(tk)}", hay_t):
            got += 1.0
        elif re.search(rf"\b{re.escape(tk)}", hay_c):
            got += 0.7
    score = got / len(toks)
    # 단어가 하나뿐인 흔한 검색어(assembly, traffic 등)는 제목에 직접 있어야 함
    need = 0.99 if len(toks) == 1 else 0.6
    if score < need:
        return round(score, 2), "검색어와 무관(제목·분류 불일치)"
    return round(score, 2), ""


def commons_license_ok(lic):
    """출처 표시만 하면 상업적 이용·편집이 되는 조건만 True"""
    l = (lic or "").strip().lower()
    if not l:
        return False
    if re.search(r"\b(sa|nc|nd)\b|share ?alike|non-?commercial|no ?deriv|gfdl|fair use|non-free|copyrighted", l):
        return False
    return bool(re.match(r"(public domain|pd\b|pd-|cc0|cc[ -]?zero|cc[ -]?by[ -]?\d|cc[ -]?by$|kogl type ?1|attribution$|no restrictions)", l))


def _plain(s):
    s = re.sub(r"<[^>]+>", " ", str(s or ""))
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


_cache = {}


def commons_search(query, ua):
    if query in _cache:
        return _cache[query]
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": f"{query} filetype:bitmap",
        "gsrnamespace": 6,
        "gsrlimit": 40,
        "prop": "imageinfo|categories",
        "clshow": "!hidden",
        "cllimit": "max",
        "iiprop": "url|size|mime|extmetadata",
        "iiextmetadatafilter": "LicenseShortName|Artist|ObjectName|DateTimeOriginal",
        "iiurlheight": 2200,
    }
    out, rejected = [], []
    try:
        req = urllib.request.Request(COMMONS_API + "?" + urllib.parse.urlencode(params), headers={"User-Agent": ua, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            pages = (json.load(r).get("query") or {}).get("pages") or {}
        for p in sorted(pages.values(), key=lambda x: x.get("index", 99)):
            ii = (p.get("imageinfo") or [{}])[0]
            meta = ii.get("extmetadata") or {}
            lic = _plain((meta.get("LicenseShortName") or {}).get("value"))
            title = str(p.get("title", "")).replace("File:", "")
            if ii.get("mime") not in ("image/jpeg", "image/png"):
                continue
            if int(ii.get("width") or 0) < 1200 or int(ii.get("height") or 0) < 700:
                continue
            if int(ii.get("height") or 0) > int(ii.get("width") or 0):  # 세로 사진은 인물 사진일 가능성이 높아 제외
                continue
            cats = " | ".join(str(c.get("title", "")) for c in (p.get("categories") or []))
            if not commons_license_ok(lic) or PEOPLE_RE.search(title) or PEOPLE_CAT_RE.search(cats):
                continue
            score, why = relevance(query, title, cats, (meta.get("DateTimeOriginal") or {}).get("value"))
            if why:
                rejected.append(f"{title[:60]} ({why})")
                continue
            out.append({
                "score": score,
                "rank": len(out),
                "id": f"wc:{p.get('pageid')}",
                "title": title,
                "url": ii.get("thumburl") or ii.get("url"),
                "page": ii.get("descriptionurl") or f"https://commons.wikimedia.org/wiki/File:{urllib.parse.quote(title)}",
                "artist": _plain((meta.get("Artist") or {}).get("value"))[:80] or "Wikimedia Commons",
                "license": lic,
                "w": int(ii.get("thumbwidth") or ii.get("width") or 0),
                "h": int(ii.get("thumbheight") or ii.get("height") or 0),
            })
    except Exception as e:  # noqa: BLE001
        print(f"위키미디어 검색 실패({query}): {type(e).__name__}")
    # 관련성 점수 높은 순 → 같으면 검색 순위 순
    out.sort(key=lambda h: (-h["score"], h["rank"]))
    print(f"위키미디어 '{query}': 통과 {len(out)}장, 제외 {len(rejected)}장" + (f" (예: {'; '.join(rejected[:3])})" if rejected else ""))
    _cache[query] = out
    return out


def pick_photo(hits):
    """관련성 최고점 사진 중에서만 고름(무작위로 하위권 사진을 고르지 않음). 최고점이 여러 장이면 상위 3장 중 하나"""
    top = hits[0]["score"]
    best = [h for h in hits if h["score"] >= top][:3]
    return random.choice(best)


def commons_photo(query, used, ua):
    """검색어로 아직 안 쓴 사진 1장 내려받기 → (파일 경로, 출처 정보) 또는 None"""
    for q in [x.strip() for x in str(query or "").split(",") if x.strip()]:
        hits = [h for h in commons_search(q, ua) if h["id"] not in used]
        if not hits:
            continue
        h = pick_photo(hits)
        used.add(h["id"])
        print(f"위키미디어 사진 선택('{q}'): {h['title'][:70]} · 관련성 {h['score']}")
        ext = ".png" if h["url"].lower().endswith(".png") else ".jpg"
        path = f"wc_{h['id'][3:]}{ext}"
        req = urllib.request.Request(h["url"], headers={"User-Agent": ua})
        with urllib.request.urlopen(req, timeout=120) as r, open(path, "wb") as f:
            f.write(r.read())
        return path, h
    return None


def still_clip(img, info, dur, out, w, h, run):
    """사진 → 움직이는 장면. 가로 사진은 흐린 배경 위에 사진 전체를 두고 천천히 확대, 세로 사진은 화면을 채우고 확대"""
    frames = max(2, int(dur * 30) + 2)
    iw, ih = info.get("w") or 1600, info.get("h") or 1000
    zoom = "1+0.10*on/%d" % frames
    if iw / max(1, ih) > (w / h) * 1.25:
        fh = int(w * ih / iw) // 2 * 2
        fh = min(fh, h)
        fc = (
            f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=28:2,eq=brightness=-0.28:saturation=0.7,setsar=1[bg];"
            f"[1:v]scale={w * 2}:-2,zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{fh}:fps=30,setsar=1[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2-40:shortest=1,fps=30[v]"
        )
        inputs = ["-loop", "1", "-framerate", "30", "-t", f"{dur:.2f}", "-i", img, "-i", img]
    else:
        fc = (
            f"[0:v]scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
            f"zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps=30,setsar=1[v]"
        )
        inputs = ["-i", img]
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", fc, "-map", "[v]", "-t", f"{dur:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", out])
    return out


# ── 도표 장면 (ASS 그리기) ──
GRAY = "&H9A9A9A&"
WHITE = "&HFFFFFF&"


def _c(accent):
    """스타일 색(&HAABBGGRR) → 인라인 색(&HBBGGRR&)"""
    a = accent.replace("&H", "")
    return f"&H{a[-6:]}&"


def _esc(s):
    return str(s or "").replace("\\", "").replace("{", "(").replace("}", ")").strip()


def _wrap(text, width):
    words, lines, cur = _esc(text).split(), [], ""
    for wd in words:
        if len(cur) + len(wd) + (1 if cur else 0) <= width:
            cur = f"{cur} {wd}".strip()
        else:
            if cur:
                lines.append(cur)
            while len(wd) > width:
                lines.append(wd[:width])
                wd = wd[width:]
            cur = wd
    if cur:
        lines.append(cur)
    return lines


def _num(v):
    try:
        return float(re.sub(r"[^\d.\-]", "", str(v)) or 0)
    except ValueError:
        return 0.0


def _rect(x, y, wd, ht, tags=""):
    return f"{{\\an7\\pos({x},{y})\\bord0\\shad0{tags}\\p1}}m 0 0 l {wd} 0 {wd} {ht} 0 {ht}{{\\p0}}"


def _line(t0, t1, body, layer=1):
    return f"Dialogue: {layer},{t0},{t1},Viz,,0,0,0,,{body}"


def _bar(v, ts, te, dur, accent, W):
    items = [i for i in (v.get("items") or []) if isinstance(i, dict) and str(i.get("label", "")).strip()][:4]
    if len(items) < 2:
        return []
    vals = [abs(_num(i.get("value"))) for i in items]
    top = max(vals) or 1
    n = len(items)
    bw = 170 if n >= 4 else 200
    margin = 90
    gap = (W - 2 * margin - n * bw) / (n - 1)
    base, maxh = 1020, 460
    ev = []
    if v.get("title"):
        ev.append(_line(ts, te, f"{{\\an8\\pos({W // 2},450)\\fs50\\1c{WHITE}\\fad(250,0)}}{_esc(v['title'])[:16]}"))
    ev.append(_line(ts, te, _rect(margin - 20, base, W - 2 * margin + 40, 5, f"\\1c{GRAY}")))
    hi = next((k for k, i in enumerate(items) if i.get("hi")), n - 1)
    step = min(0.45, max(0.2, dur * 0.5 / n))
    for k, it in enumerate(items):
        x = int(margin + k * (bw + gap))
        hgt = max(14, int(maxh * vals[k] / top))
        st = int((0.2 + k * step) * 1000)
        col = _c(accent) if k == hi else GRAY
        # 아래에서 위로 자라는 막대: 바닥 기준(\an1)으로 세로 배율 0→100
        ev.append(_line(ts, te, f"{{\\an1\\pos({x},{base})\\bord0\\shad0\\1c{col}\\fscy0\\t({st},{st + 600},\\fscy100)\\p1}}m 0 0 l {bw} 0 {bw} {hgt} 0 {hgt}{{\\p0}}"))
        shown = _esc(it.get("text") or it.get("value"))[:8]
        ev.append(_line(ts, te, f"{{\\an2\\pos({x + bw // 2},{base - hgt - 12})\\fs58\\1c{col if k == hi else WHITE}\\alpha&HFF&\\t({st + 450},{st + 700},\\alpha&H00&)}}{shown}"))
        ev.append(_line(ts, te, f"{{\\an8\\pos({x + bw // 2},{base + 18})\\fs42\\1c{WHITE}\\alpha&HFF&\\t({st},{st + 300},\\alpha&H00&)}}{_esc(it['label'])[:7]}"))
    return ev


def _compare(v, ts, te, dur, accent, W):
    sides = [v.get("left") or {}, v.get("right") or {}]
    if not all(isinstance(s, dict) and str(s.get("say", "")).strip() for s in sides):
        return []
    ev = []
    y0, bh = 450, 600
    bw = (W - 3 * 40) // 2
    cols = [_c(accent), "&HE0E0E0&"]
    delay = [0, int(min(dur * 0.4, 2.2) * 1000)]
    for k, s in enumerate(sides):
        x = 40 + k * (bw + 40)
        dx = -W if k == 0 else W
        st = delay[k]
        mv = lambda px, py: f"\\move({px + dx},{py},{px},{py},{st},{st + 450})"  # noqa: E731
        ev.append(_line(ts, te, f"{{\\an7{mv(x, y0)}\\bord5\\3c{cols[k]}\\shad0\\1c&H101010&\\1a&H30&\\p1}}m 0 0 l {bw} 0 {bw} {bh} 0 {bh}{{\\p0}}"))
        cx = x + bw // 2
        ev.append(_line(ts, te, f"{{\\an8{mv(cx, y0 + 30)}\\fs54\\1c{cols[k]}}}{_esc(s.get('who'))[:8]}"))
        say = "\\N".join(_wrap(f"“{_esc(s.get('say'))}”", 9)[:6])
        ev.append(_line(ts, te, f"{{\\an8{mv(cx, y0 + 120)}\\fs50\\1c{WHITE}}}{say}"))
        if s.get("when"):
            ev.append(_line(ts, te, f"{{\\an2{mv(cx, y0 + bh - 24)}\\fs38\\1c{GRAY}}}{_esc(s['when'])[:10]}"))
    vs_at = delay[1]
    ev.append(_line(ts, te, f"{{\\an5\\pos({W // 2},{y0 + bh // 2})\\fs64\\1c{_c(accent)}\\bord6\\alpha&HFF&\\t({vs_at},{vs_at + 300},\\alpha&H00&)}}VS", layer=2))
    return ev


def _timeline(v, ts, te, dur, accent, W):
    steps = [s for s in (v.get("steps") or []) if isinstance(s, dict) and str(s.get("what", "")).strip()][:4]
    if len(steps) < 2:
        return []
    n = len(steps)
    y_top, y_bot, x = 500, 1000, 150
    ev = [_line(ts, te, _rect(x - 3, y_top, 6, y_bot - y_top, f"\\1c{GRAY}"))]
    hi = next((k for k, s in enumerate(steps) if s.get("hi")), n - 1)
    step = min(1.2, max(0.35, dur * 0.7 / n))
    for k, s in enumerate(steps):
        y = int(y_top + k * (y_bot - y_top) / (n - 1))
        st = int((0.15 + k * step) * 1000)
        col = _c(accent) if k == hi else WHITE
        r = 22 if k == hi else 16
        a = f"\\alpha&HFF&\\t({st},{st + 300},\\alpha&H00&)"
        circle = f"m {r} 0 b {r * 1.55:.0f} 0 {r * 2} {r * 0.45:.0f} {r * 2} {r} b {r * 2} {r * 1.55:.0f} {r * 1.55:.0f} {r * 2} {r} {r * 2} b {r * 0.45:.0f} {r * 2} 0 {r * 1.55:.0f} 0 {r} b 0 {r * 0.45:.0f} {r * 0.45:.0f} 0 {r} 0"
        ev.append(_line(ts, te, f"{{\\an5\\pos({x},{y})\\bord0\\shad0\\1c{col}{a}\\p1}}{circle}{{\\p0}}", layer=2))
        ev.append(_line(ts, te, f"{{\\an4\\pos({x + 50},{y - 30})\\fs46\\1c{_c(accent)}{a}}}{_esc(s.get('when'))[:10]}"))
        ev.append(_line(ts, te, f"{{\\an4\\pos({x + 50},{y + 28})\\fs50\\1c{col}{a}}}{_esc(s['what'])[:15]}"))
    return ev


def visual_events(v, dur, accent, ass_time, W=1080):
    """visual 객체 → ASS Dialogue 줄 목록 (그릴 수 없으면 빈 목록 → 기존 card로 대체)"""
    if not isinstance(v, dict):
        return []
    ts, te = ass_time(0), ass_time(dur)
    kind = str(v.get("type", "")).lower()
    fn = {"bar": _bar, "compare": _compare, "timeline": _timeline}.get(kind)
    try:
        return fn(v, ts, te, dur, accent, W) if fn else []
    except Exception as e:  # noqa: BLE001
        print(f"도표 장면 실패({kind}): {type(e).__name__}: {e}")
        return []


def viz_style(font):
    return f"Style: Viz,{font},56,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,4,0,5,0,0,0,1"
