"""ShowIt(@showit.gmcorp) YouTube 댓글 조회(list) 및 답글 게시(reply, 기본 dry_run=True).

표준 라이브러리만 사용. OAuth 토큰·클라이언트 비밀값은 환경변수로만 받고 절대 출력하지 않음.
인증은 scripts/youtube_upload.py의 access_token(env_prefix="SHOWIT_YT_")을 재사용한다.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import youtube_upload  # noqa: E402

SHOWIT_CHANNEL_ID = "UC5YJI9-LqtowXULE0_wclvg"
SHOWIT_CHANNEL_HANDLE = "@showit.gmcorp"
SHOWIT_ENV_PREFIX = "SHOWIT_YT_"

REQUIRED_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
REQUIRED_SCOPE_SHORT = "youtube.force-ssl"

DEFAULT_LOOKBACK_DAYS = 7
MAX_LIST_PAGES = 10
MAX_REPLIES_PER_RUN = 10
MIN_REPLY_LEN = 1
MAX_REPLY_LEN = 300

TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
YT_API_BASE = "https://www.googleapis.com/youtube/v3"

# http://, https:// 또는 www.domain.tld 형태 링크 차단
_LINK_RE = re.compile(r"(?:https?://|\bwww\.[a-z0-9-]+\.[a-z]{2,})", re.IGNORECASE)


def parse_bool_default_true(value):
    """문자열/불리언 입력을 파싱하되, 명시적 false가 아니면 항상 True(안전 기본값) 반환."""
    if isinstance(value, bool):
        return value
    if value is None:
        return True
    s = str(value).strip().lower()
    if s in ("false", "0", "no", "off"):
        return False
    return True


def parse_iso_utc(ts):
    """YouTube API ISO-8601 UTC 타임스탬프를 aware UTC datetime으로 파싱."""
    if not ts or not isinstance(ts, str):
        return None
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def has_force_ssl_scope(scopes):
    """scope 목록에 youtube.force-ssl 권한이 포함되어 있는지 확인."""
    for s in scopes or ():
        item = str(s).strip()
        if item == REQUIRED_SCOPE or item == REQUIRED_SCOPE_SHORT or item.endswith("/" + REQUIRED_SCOPE_SHORT):
            return True
    return False


def fetch_token_scopes(token):
    """tokeninfo 엔드포인트로 OAuth scope 목록만 조회. 토큰 값/URL은 절대 노출하지 않음."""
    if not token:
        raise RuntimeError("TOKENINFO_ERROR: empty_token")
    query = urllib.parse.urlencode({"access_token": token})
    req = urllib.request.Request(f"{TOKENINFO_URL}?{query}", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            payload = json.load(r)
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        err = youtube_upload._extract_oauth_error_name(body)
        raise RuntimeError(f"TOKENINFO_ERROR: {e.code} {err}") from None
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"TOKENINFO_ERROR: {type(e).__name__}") from None

    raw_scope = payload.get("scope", "")
    if isinstance(raw_scope, str):
        scopes = [s.strip() for s in raw_scope.split() if s.strip()]
    elif isinstance(raw_scope, list):
        scopes = [str(s).strip() for s in raw_scope if str(s).strip()]
    else:
        scopes = []
    return scopes


def check_scope_or_report(token):
    """scope 목록을 출력하고 youtube.force-ssl 보유 여부를 반환. 토큰 값은 출력 금지."""
    scopes = fetch_token_scopes(token)
    print("TOKEN_SCOPES: " + (" ".join(scopes) if scopes else "(none)"))
    has_scope = has_force_ssl_scope(scopes)
    if has_scope:
        print("SCOPE_CHECK_OK: youtube.force-ssl present")
    else:
        print("SCOPE_MISSING force-ssl")
    return {"scopes": scopes, "has_force_ssl": has_scope}


def _yt_api_request(token, path, params=None, method="GET", json_body=None):
    """YouTube Data API v3 호출. 오류 시 토큰·민감정보 없이 HTTP 코드와 API reason만 노출."""
    url = f"{YT_API_BASE}/{path.lstrip('/')}"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=UTF-8"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        reason = youtube_upload._extract_api_error_reason(body)
        raise RuntimeError(f"YT_API_ERROR: {path} {e.code} {reason}") from None
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"YT_API_ERROR: {path} {type(e).__name__}") from None


def _comment_author_channel_id(comment_obj):
    snippet = (comment_obj or {}).get("snippet") or {}
    author_ch = snippet.get("authorChannelId") or {}
    return str(author_ch.get("value") or "").strip()


def fetch_all_replies_for_parent(token, parent_id):
    """답글 수가 인라인 응답보다 많을 때 comments.list로 전체 답글을 조회."""
    replies = []
    page_token = None
    for _ in range(MAX_LIST_PAGES):
        params = {
            "part": "snippet",
            "parentId": parent_id,
            "maxResults": 100,
            "textFormat": "plainText",
        }
        if page_token:
            params["pageToken"] = page_token
        res = _yt_api_request(token, "comments", params=params)
        replies.extend(res.get("items") or [])
        page_token = res.get("nextPageToken")
        if not page_token:
            break
    return replies


def thread_has_channel_reply(token, thread_item, channel_id=SHOWIT_CHANNEL_ID):
    """스레드에 채널 주인의 답글이 이미 존재하는지 확인."""
    snippet = (thread_item or {}).get("snippet") or {}
    total_reply_count = int(snippet.get("totalReplyCount") or 0)
    if total_reply_count <= 0:
        return False

    inline_replies = ((thread_item or {}).get("replies") or {}).get("comments") or []
    for rep in inline_replies:
        if _comment_author_channel_id(rep) == channel_id:
            return True

    if total_reply_count > len(inline_replies):
        top_comment = snippet.get("topLevelComment") or {}
        parent_id = str(top_comment.get("id") or thread_item.get("id") or "").strip()
        if parent_id:
            for rep in fetch_all_replies_for_parent(token, parent_id):
                if _comment_author_channel_id(rep) == channel_id:
                    return True
    return False


def fetch_videos_map(token, video_ids):
    """videos.list로 video_id -> {title, channel_id} 매핑 조회(50개 단위 배치)."""
    unique_ids = []
    seen = set()
    for vid in video_ids:
        v = str(vid or "").strip()
        if v and v not in seen:
            seen.add(v)
            unique_ids.append(v)

    result = {}
    for i in range(0, len(unique_ids), 50):
        batch = unique_ids[i:i + 50]
        res = _yt_api_request(
            token,
            "videos",
            params={"part": "snippet", "id": ",".join(batch)},
        )
        for item in res.get("items") or []:
            vid = str(item.get("id") or "").strip()
            sn = item.get("snippet") or {}
            if vid:
                result[vid] = {
                    "title": str(sn.get("title") or "").strip(),
                    "channel_id": str(sn.get("channelId") or "").strip(),
                }
    return result


def list_unanswered_comments(
    token,
    channel_id=SHOWIT_CHANNEL_ID,
    days=DEFAULT_LOOKBACK_DAYS,
    now_utc=None,
    max_pages=MAX_LIST_PAGES,
):
    """최근 N일 내 채널 주인 답글이 없는 최상위 댓글 목록 반환."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cutoff = now - timedelta(days=days)

    raw_candidates = []
    page_token = None
    scanned_threads = 0
    skipped_old = 0
    skipped_replied = 0
    skipped_own_top_level = 0

    for _ in range(max_pages):
        params = {
            "part": "snippet,replies",
            "allThreadsRelatedToChannelId": channel_id,
            "maxResults": 100,
            "order": "time",
            "textFormat": "plainText",
        }
        if page_token:
            params["pageToken"] = page_token
        res = _yt_api_request(token, "commentThreads", params=params)
        items = res.get("items") or []
        if not items:
            break

        all_older_than_cutoff = True
        for item in items:
            scanned_threads += 1
            snippet = item.get("snippet") or {}
            top = snippet.get("topLevelComment") or {}
            top_sn = top.get("snippet") or {}
            published_at = str(top_sn.get("publishedAt") or "").strip()
            pub_dt = parse_iso_utc(published_at)
            if pub_dt is None or pub_dt < cutoff:
                skipped_old += 1
                continue

            all_older_than_cutoff = False

            # 채널 주인이 직접 쓴 최상위 댓글(고정 댓글 등)은 답글 대상에서 제외
            if _comment_author_channel_id(top) == channel_id:
                skipped_own_top_level += 1
                continue

            if thread_has_channel_reply(token, item, channel_id=channel_id):
                skipped_replied += 1
                continue

            comment_id = str(top.get("id") or item.get("id") or "").strip()
            video_id = str(snippet.get("videoId") or top_sn.get("videoId") or "").strip()
            raw_candidates.append({
                "comment_id": comment_id,
                "video_id": video_id,
                "author": str(top_sn.get("authorDisplayName") or "").strip(),
                "text": str(top_sn.get("textOriginal") or top_sn.get("textDisplay") or ""),
                "published_at": published_at,
            })

        page_token = res.get("nextPageToken")
        if not page_token or all_older_than_cutoff:
            break

    video_map = fetch_videos_map(token, [c["video_id"] for c in raw_candidates])
    comments = []
    for c in raw_candidates:
        vinfo = video_map.get(c["video_id"]) or {}
        comments.append({
            "comment_id": c["comment_id"],
            "video_id": c["video_id"],
            "video_title": vinfo.get("title", ""),
            "author": c["author"],
            "text": c["text"],
            "published_at": c["published_at"],
        })

    return {
        "comments": comments,
        "stats": {
            "scanned_threads": scanned_threads,
            "skipped_old": skipped_old,
            "skipped_replied": skipped_replied,
            "skipped_own_top_level": skipped_own_top_level,
            "unanswered_count": len(comments),
        },
        "cutoff_utc": cutoff.isoformat(),
    }


def validate_reply_text(text):
    """답글 본문 안전장치 검사: 1~300자, http/https/www 링크 금지."""
    if not isinstance(text, str):
        return False, "text_not_string", ""
    cleaned = text.strip()
    if len(cleaned) < MIN_REPLY_LEN:
        return False, "text_empty", cleaned
    if len(cleaned) > MAX_REPLY_LEN:
        return False, f"text_too_long({len(cleaned)}>{MAX_REPLY_LEN})", cleaned
    if _LINK_RE.search(cleaned):
        return False, "http_link_forbidden", cleaned
    return True, "ok", cleaned


def parse_replies_json(raw_json):
    """replies_json 문자열 파싱 및 배치 크기(최대 10개) 검증."""
    if raw_json is None or str(raw_json).strip() == "":
        return []
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError as e:
        raise ValueError(f"INVALID_REPLIES_JSON: {e.msg}") from None
    if not isinstance(parsed, list):
        raise ValueError("INVALID_REPLIES_JSON: expected JSON array [{comment_id, text}]")
    if len(parsed) > MAX_REPLIES_PER_RUN:
        raise ValueError(
            f"BATCH_LIMIT_EXCEEDED: max {MAX_REPLIES_PER_RUN} replies per run, got {len(parsed)}"
        )
    return parsed


def fetch_comment_thread_by_id(token, comment_id):
    """commentThreads.list?id=<comment_id>로 대상 최상위 댓글 스레드 단건 조회."""
    res = _yt_api_request(
        token,
        "commentThreads",
        params={
            "part": "snippet,replies",
            "id": comment_id,
            "textFormat": "plainText",
        },
    )
    items = res.get("items") or []
    return items[0] if items else None


def post_comment_reply(token, parent_id, text):
    """comments.insert(part=snippet)로 최상위 댓글에 답글 게시."""
    return _yt_api_request(
        token,
        "comments",
        params={"part": "snippet"},
        method="POST",
        json_body={
            "snippet": {
                "parentId": parent_id,
                "textOriginal": text,
            }
        },
    )


def process_replies(
    token,
    replies_items,
    channel_id=SHOWIT_CHANNEL_ID,
    dry_run=True,
):
    """안전장치를 모두 적용해 답글 처리(dry_run=True면 게시 없이 검증·계획만 반환)."""
    if not isinstance(replies_items, list):
        raise ValueError("INVALID_REPLIES_JSON: expected list")
    if len(replies_items) > MAX_REPLIES_PER_RUN:
        raise ValueError(
            f"BATCH_LIMIT_EXCEEDED: max {MAX_REPLIES_PER_RUN} replies per run, got {len(replies_items)}"
        )

    dry = parse_bool_default_true(dry_run)
    results = []
    seen_ids = set()
    video_cache = {}

    for idx, entry in enumerate(replies_items):
        if not isinstance(entry, dict):
            results.append({
                "index": idx,
                "comment_id": "",
                "status": "rejected",
                "reason": "entry_not_object",
            })
            continue

        comment_id = str(entry.get("comment_id") or "").strip()
        raw_text = entry.get("text")

        if not comment_id:
            results.append({
                "index": idx,
                "comment_id": "",
                "status": "rejected",
                "reason": "missing_comment_id",
            })
            continue

        if comment_id in seen_ids:
            results.append({
                "index": idx,
                "comment_id": comment_id,
                "status": "skipped",
                "reason": "duplicate_comment_id_in_batch",
            })
            continue
        seen_ids.add(comment_id)

        ok_text, reason_text, cleaned_text = validate_reply_text(raw_text)
        if not ok_text:
            results.append({
                "index": idx,
                "comment_id": comment_id,
                "status": "rejected",
                "reason": reason_text,
            })
            continue

        # 대상 댓글 존재 및 최상위 스레드 확인
        thread = fetch_comment_thread_by_id(token, comment_id)
        if not thread:
            results.append({
                "index": idx,
                "comment_id": comment_id,
                "status": "rejected",
                "reason": "comment_not_found_or_not_top_level",
            })
            continue

        t_snippet = thread.get("snippet") or {}
        top_comment = t_snippet.get("topLevelComment") or {}
        top_id = str(top_comment.get("id") or thread.get("id") or "").strip()
        video_id = str(t_snippet.get("videoId") or (top_comment.get("snippet") or {}).get("videoId") or "").strip()
        thread_channel_id = str(t_snippet.get("channelId") or "").strip()

        if not video_id:
            results.append({
                "index": idx,
                "comment_id": comment_id,
                "status": "rejected",
                "reason": "comment_has_no_video_id",
            })
            continue

        if thread_channel_id and thread_channel_id != channel_id:
            results.append({
                "index": idx,
                "comment_id": comment_id,
                "video_id": video_id,
                "status": "rejected",
                "reason": f"thread_channel_mismatch({thread_channel_id})",
            })
            continue

        # 대상 영상이 실제 ShowIt 채널 소유인지 videos.list로 재확인
        if video_id not in video_cache:
            video_cache.update(fetch_videos_map(token, [video_id]))
        vinfo = video_cache.get(video_id)
        if not vinfo:
            results.append({
                "index": idx,
                "comment_id": comment_id,
                "video_id": video_id,
                "status": "rejected",
                "reason": "video_not_found",
            })
            continue
        if vinfo.get("channel_id") != channel_id:
            results.append({
                "index": idx,
                "comment_id": comment_id,
                "video_id": video_id,
                "video_title": vinfo.get("title", ""),
                "status": "rejected",
                "reason": f"video_channel_mismatch({vinfo.get('channel_id')})",
            })
            continue

        # 이미 채널 주인 답글이 있는지 확인
        if thread_has_channel_reply(token, thread, channel_id=channel_id):
            results.append({
                "index": idx,
                "comment_id": top_id or comment_id,
                "video_id": video_id,
                "video_title": vinfo.get("title", ""),
                "status": "skipped",
                "reason": "already_replied_by_channel",
            })
            continue

        if dry:
            results.append({
                "index": idx,
                "comment_id": top_id or comment_id,
                "video_id": video_id,
                "video_title": vinfo.get("title", ""),
                "text": cleaned_text,
                "status": "dry_run_ok",
                "reason": "dry_run_enabled",
            })
        else:
            posted = post_comment_reply(token, top_id or comment_id, cleaned_text)
            results.append({
                "index": idx,
                "comment_id": top_id or comment_id,
                "video_id": video_id,
                "video_title": vinfo.get("title", ""),
                "text": cleaned_text,
                "status": "posted",
                "reply_id": str(posted.get("id") or "").strip(),
            })

    summary = {
        "dry_run": dry,
        "requested": len(replies_items),
        "posted": sum(1 for r in results if r["status"] == "posted"),
        "dry_run_ok": sum(1 for r in results if r["status"] == "dry_run_ok"),
        "skipped": sum(1 for r in results if r["status"] == "skipped"),
        "rejected": sum(1 for r in results if r["status"] == "rejected"),
    }
    return {"summary": summary, "results": results}


def format_markdown_summary(report):
    """GitHub Actions GITHUB_STEP_SUMMARY용 마크다운 요약 생성."""
    mode = report.get("mode", "")
    scopes = report.get("scopes") or []
    has_scope = report.get("has_force_ssl", False)
    lines = [
        f"## ShowIt Comments (`mode={mode}`)",
        "",
        f"- **Channel**: `{report.get('channel_handle', SHOWIT_CHANNEL_HANDLE)}` (`{report.get('channel_id', SHOWIT_CHANNEL_ID)}`)",
        f"- **Scope Check (`youtube.force-ssl`)**: `{'OK (present)' if has_scope else 'SCOPE_MISSING force-ssl'}`",
        f"- **Token Scopes**: `{', '.join(scopes) if scopes else '(none)'}`",
    ]
    if not has_scope:
        lines.append("")
        lines.append("> `SCOPE_MISSING force-ssl` — OAuth 리프레시 토큰에 `https://www.googleapis.com/auth/youtube.force-ssl` 권한이 없어 실행을 중단했습니다.")
        return "\n".join(lines) + "\n"

    if mode == "list":
        stats = report.get("stats") or {}
        comments = report.get("comments") or []
        lines.append(f"- **Lookback Window**: last `{report.get('days', DEFAULT_LOOKBACK_DAYS)}` days (since `{report.get('cutoff_utc', '')}`)")
        lines.append(
            f"- **Counts**: unanswered=`{len(comments)}`, scanned=`{stats.get('scanned_threads', 0)}`, "
            f"skipped_replied=`{stats.get('skipped_replied', 0)}`, skipped_old=`{stats.get('skipped_old', 0)}`, "
            f"skipped_own=`{stats.get('skipped_own_top_level', 0)}`"
        )
        lines.append("")
        lines.append("### Unanswered Top-Level Comments (JSON)")
        lines.append("```json")
        lines.append(json.dumps(comments, ensure_ascii=False, indent=2))
        lines.append("```")
    elif mode == "reply":
        s = report.get("summary") or {}
        lines.append(f"- **Dry Run**: `{s.get('dry_run', True)}`")
        lines.append(
            f"- **Counts**: requested=`{s.get('requested', 0)}`, dry_run_ok=`{s.get('dry_run_ok', 0)}`, "
            f"posted=`{s.get('posted', 0)}`, skipped=`{s.get('skipped', 0)}`, rejected=`{s.get('rejected', 0)}`"
        )
        lines.append("")
        lines.append("### Reply Results (JSON)")
        lines.append("```json")
        lines.append(json.dumps(report.get("results") or [], ensure_ascii=False, indent=2))
        lines.append("```")
    return "\n".join(lines) + "\n"


def write_outputs(report, output_dir=None, summary_path=None):
    """artifact JSON + summary.md 및 GITHUB_STEP_SUMMARY 기록."""
    md = format_markdown_summary(report)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
        mode = report.get("mode", "result")
        report_path = os.path.join(output_dir, f"showit_comments_{mode}.json")
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        if mode == "list" and "comments" in report:
            with open(os.path.join(output_dir, "comments.json"), "w", encoding="utf-8") as f:
                json.dump(report["comments"], f, ensure_ascii=False, indent=2)
        with open(os.path.join(output_dir, "summary.md"), "w", encoding="utf-8") as f:
            f.write(md)
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write(md + "\n")
    return md


def run_cli(argv=None):
    parser = argparse.ArgumentParser(description="ShowIt YouTube comment list & reply tool")
    parser.add_argument("--mode", choices=["list", "reply", "scope"], default=os.environ.get("MODE", "list"))
    parser.add_argument("--days", type=int, default=DEFAULT_LOOKBACK_DAYS)
    parser.add_argument("--replies-json", default=os.environ.get("REPLIES_JSON", "[]"))
    parser.add_argument("--dry-run", default=os.environ.get("DRY_RUN", "true"))
    parser.add_argument("--output-dir", default=os.environ.get("OUTPUT_DIR", ""))
    parser.add_argument("--channel-id", default=SHOWIT_CHANNEL_ID)
    parser.add_argument("--channel-handle", default=SHOWIT_CHANNEL_HANDLE)
    parser.add_argument("--env-prefix", default=SHOWIT_ENV_PREFIX)
    args = parser.parse_args(argv)

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip() or None
    output_dir = (args.output_dir or "").strip() or None
    now_iso = datetime.now(timezone.utc).isoformat()

    # 1) 인증: youtube_upload.access_token(env_prefix="SHOWIT_YT_") 재사용
    token = youtube_upload.access_token(env_prefix=args.env_prefix)

    # 2) 기능 1: scope 확인 (토큰 값 출력 금지, youtube.force-ssl 없으면 종료)
    try:
        scope_info = check_scope_or_report(token)
    except RuntimeError as e:
        sys.exit(str(e))

    report = {
        "mode": args.mode,
        "channel_id": args.channel_id,
        "channel_handle": args.channel_handle,
        "checked_at": now_iso,
        "scopes": scope_info["scopes"],
        "has_force_ssl": scope_info["has_force_ssl"],
    }

    if not scope_info["has_force_ssl"]:
        report["error"] = "SCOPE_MISSING force-ssl"
        write_outputs(report, output_dir=output_dir, summary_path=summary_path)
        sys.exit(1)

    if args.mode == "scope":
        write_outputs(report, output_dir=output_dir, summary_path=summary_path)
        return 0

    # 토큰이 실제 ShowIt 채널 소유인지 확인 (타 채널 오조작 방지)
    ch_info = youtube_upload.verify_channel(
        env_prefix=args.env_prefix,
        expected_channel_id=args.channel_id,
        expected_handle=args.channel_handle,
        token=token,
    )
    report["verified_channel"] = ch_info

    if args.mode == "list":
        try:
            listed = list_unanswered_comments(
                token,
                channel_id=args.channel_id,
                days=max(1, int(args.days)),
            )
        except RuntimeError as e:
            report["error"] = str(e)
            write_outputs(report, output_dir=output_dir, summary_path=summary_path)
            sys.exit(str(e))

        report["days"] = max(1, int(args.days))
        report["cutoff_utc"] = listed["cutoff_utc"]
        report["stats"] = listed["stats"]
        report["count"] = len(listed["comments"])
        report["comments"] = listed["comments"]
        write_outputs(report, output_dir=output_dir, summary_path=summary_path)
        print("COMMENTS_LIST_RESULT " + json.dumps(listed["stats"], ensure_ascii=False))
        return 0

    if args.mode == "reply":
        dry_run = parse_bool_default_true(args.dry_run)
        try:
            replies_items = parse_replies_json(args.replies_json)
            processed = process_replies(
                token,
                replies_items,
                channel_id=args.channel_id,
                dry_run=dry_run,
            )
        except (ValueError, RuntimeError) as e:
            report["dry_run"] = dry_run
            report["error"] = str(e)
            write_outputs(report, output_dir=output_dir, summary_path=summary_path)
            sys.exit(str(e))

        report["dry_run"] = processed["summary"]["dry_run"]
        report["summary"] = processed["summary"]
        report["results"] = processed["results"]
        write_outputs(report, output_dir=output_dir, summary_path=summary_path)
        print("COMMENTS_REPLY_RESULT " + json.dumps(processed["summary"], ensure_ascii=False))
        if processed["summary"]["rejected"] > 0:
            sys.exit(f"REPLY_REJECTED: {processed['summary']['rejected']} item(s) rejected by safety guard")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli())
