"""YouTube 업로드 (표준 라이브러리만 사용). 비밀값은 환경변수로만 받고 절대 출력하지 않음."""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


def _resolve_credentials(env_prefix="YT_"):
    """채널별 OAuth 환경변수 조회. 리프레시 토큰은 채널 전용 변수만 허용해 오업로드를 막음."""
    prefix = env_prefix or "YT_"
    refresh_token = os.environ.get(f"{prefix}REFRESH_TOKEN", "").strip()
    client_id = os.environ.get(f"{prefix}CLIENT_ID", "").strip()
    client_secret = os.environ.get(f"{prefix}CLIENT_SECRET", "").strip()
    if prefix != "YT_":
        # OAuth 앱(client_id/secret)은 공유 가능, 단 refresh_token은 절대 YT_로 폴백하지 않음
        client_id = client_id or os.environ.get("YT_CLIENT_ID", "").strip()
        client_secret = client_secret or os.environ.get("YT_CLIENT_SECRET", "").strip()
    return client_id, client_secret, refresh_token


def has_credentials(env_prefix="YT_"):
    """해당 채널 업로드에 필요한 OAuth 인증 환경변수가 모두 설정되었는지 반환."""
    return all(_resolve_credentials(env_prefix))


def _extract_oauth_error_name(raw_body):
    """OAuth 오류 응답에서 오류 이름(예: invalid_client)만 안전하게 추출."""
    text = (raw_body or "").strip()
    if text.startswith("{"):
        try:
            err = json.loads(text).get("error")
            if isinstance(err, str) and err.strip():
                return err.strip()
        except Exception:  # noqa: BLE001
            pass
    return "unknown"


def access_token(env_prefix="YT_"):
    client_id, client_secret, refresh_token = _resolve_credentials(env_prefix)
    if not (client_id and client_secret and refresh_token):
        sys.exit(f"TOKEN_MISSING: {env_prefix}REFRESH_TOKEN 등 채널 인증 환경변수가 없습니다.")
    data = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)["access_token"]
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        err = _extract_oauth_error_name(body)
        sys.exit(f"TOKEN_ERROR: {e.code} {err} (리프레시 토큰·클라이언트 ID·보안 비밀 확인 필요)")
    except Exception as e:  # noqa: BLE001
        sys.exit(f"TOKEN_ERROR: {type(e).__name__}")


def _extract_api_error_reason(raw_body):
    """YouTube API 오류 응답에서 reason/status 이름만 안전하게 추출."""
    text = (raw_body or "").strip()
    if text.startswith("{"):
        try:
            err_obj = json.loads(text).get("error", {})
            if isinstance(err_obj, dict):
                errors = err_obj.get("errors")
                if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                    reason = errors[0].get("reason")
                    if isinstance(reason, str) and reason.strip():
                        return reason.strip()
                status = err_obj.get("status")
                if isinstance(status, str) and status.strip():
                    return status.strip()
        except Exception:  # noqa: BLE001
            pass
    return "unknown"


def fetch_channel_info(token):
    """channels.list(part=id,snippet&mine=true)로 토큰 소유 채널의 ID·이름·핸들 조회."""
    req = urllib.request.Request(
        "https://www.googleapis.com/youtube/v3/channels?part=id,snippet&mine=true",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            items = json.load(r).get("items", [])
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        reason = _extract_api_error_reason(body)
        sys.exit(f"CHANNEL_CHECK_ERROR: {e.code} {reason}")
    except Exception as e:  # noqa: BLE001
        sys.exit(f"CHANNEL_CHECK_ERROR: {type(e).__name__}")
    if not items:
        sys.exit("CHANNEL_CHECK_ERROR: empty_channel_list")
    item = items[0]
    snippet = item.get("snippet") or {}
    return {
        "id": str(item.get("id") or "").strip(),
        "title": str(snippet.get("title") or "").strip(),
        "handle": str(snippet.get("customUrl") or "").strip(),
    }


def verify_channel(env_prefix="YT_", expected_channel_id=None, expected_handle=None, token=None):
    """토큰으로 channels.list(mine=true) 호출 → 채널 이름·핸들·ID를 로그에 남기고 기대 채널 ID가 다르면 즉시 중단.

    expected_channel_id가 일치하면 핸들(customUrl)이 바뀌었더라도 경고만 남기고 통과한다.
    """
    tok = token or access_token(env_prefix=env_prefix)
    info = fetch_channel_info(tok)
    ch_id = info["id"]
    ch_title = info["title"]
    ch_handle = info["handle"]
    print(f"CHANNEL_CHECK: title={ch_title!r} handle={ch_handle!r} id={ch_id!r}")
    if expected_channel_id and ch_id != expected_channel_id:
        sys.exit(
            f"CHANNEL_MISMATCH: expected_id={expected_channel_id} actual_id={ch_id} "
            f"actual_title={ch_title!r} actual_handle={ch_handle!r} → 업로드를 중단합니다."
        )
    if expected_handle and ch_handle and ch_handle.lower() != expected_handle.lower():
        if expected_channel_id:
            print(
                f"CHANNEL_HANDLE_MISMATCH_WARN: expected_handle={expected_handle} actual_handle={ch_handle} "
                f"(channel_id={ch_id} 일치로 통과합니다)"
            )
        else:
            sys.exit(
                f"CHANNEL_MISMATCH: expected_handle={expected_handle} actual_handle={ch_handle} "
                f"actual_id={ch_id} actual_title={ch_title!r} → 업로드를 중단합니다."
            )
    print(f"CHANNEL_CHECK_OK: {ch_title} ({ch_handle or 'no-handle'}, {ch_id})")
    return info


def _verify_expected_channel(token, expected_channel_id, expected_handle=None, strict=False):
    """토큰이 가리키는 채널 ID가 기대값과 다르면 업로드 전에 중단."""
    if strict:
        return verify_channel(
            expected_channel_id=expected_channel_id,
            expected_handle=expected_handle,
            token=token,
        )
    req = urllib.request.Request(
        "https://www.googleapis.com/youtube/v3/channels?part=id,snippet&mine=true",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            items = json.load(r).get("items", [])
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return None
        return None
    except Exception:  # noqa: BLE001
        return None
    if items:
        actual = items[0].get("id")
        if actual and actual != expected_channel_id:
            sys.exit(f"CHANNEL_MISMATCH: 요청 채널 {expected_channel_id} / 토큰 채널 {actual} → 업로드를 중단합니다.")
    return None


# (12/3 OUT-261203-XENU) 검수 전 조기 공개 차단: 업로드는 항상 비공개가 기본.
# 공개(public)·일부공개(unlisted)는 호출할 때 approved=True 와 환경변수 SHORTS_PUBLISH_APPROVED=yes 가 둘 다 있어야만 허용.
# 현재 어떤 워크플로도 이 환경변수를 주지 않으므로 자동 제작기는 공개 업로드를 할 수 없음. 예약 공개(publishAt)도 보내지 않음.
APPROVAL_ENV = "SHORTS_PUBLISH_APPROVED"


def safe_privacy(requested="private", approved=False):
    """실제로 보낼 공개 상태. 승인 표시 없이 public/unlisted 요청이 오면 private로 바꿈"""
    p = str(requested or "private").strip().lower()
    if p not in ("private", "unlisted", "public"):
        p = "private"
    if p != "private":
        env_ok = os.environ.get(APPROVAL_ENV, "").strip().lower() in ("1", "yes", "true")
        if not (approved is True and env_ok):
            print(f"PRIVACY_GUARD: '{p}' 요청이지만 대표님 승인 표시가 없어 비공개(private)로 업로드합니다.")
            return "private"
    return p


def build_meta(title, description="", privacy="private", tags=None, approved=False, category_id="25", contains_synthetic_media=True):
    return {
        "snippet": {"title": title[:100], "description": description[:4900], "tags": tags or [], "categoryId": str(category_id)},
        # publishAt(예약 공개)은 일부러 넣지 않음: 비공개 영상이 정해진 시각에 저절로 공개되는 것 방지
        "status": {
            "privacyStatus": safe_privacy(privacy, approved),
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": bool(contains_synthetic_media),
        },
    }


def upload(
    path,
    title,
    description="",
    privacy="private",
    tags=None,
    approved=False,
    category_id="25",
    contains_synthetic_media=True,
    env_prefix="YT_",
    expected_channel_id=None,
    expected_handle=None,
    strict_channel_check=False,
):
    meta = build_meta(
        title,
        description,
        privacy,
        tags,
        approved,
        category_id=category_id,
        contains_synthetic_media=contains_synthetic_media,
    )
    token = access_token(env_prefix=env_prefix)
    if expected_channel_id or expected_handle or strict_channel_check:
        _verify_expected_channel(
            token,
            expected_channel_id,
            expected_handle=expected_handle,
            strict=strict_channel_check,
        )
    size = os.path.getsize(path)
    init = urllib.request.Request(
        "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
        data=json.dumps(meta).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "video/mp4",
            "X-Upload-Content-Length": str(size),
        },
    )
    try:
        with urllib.request.urlopen(init, timeout=60) as r:
            location = r.headers["Location"]
    except urllib.error.HTTPError as e:
        sys.exit(f"UPLOAD_INIT_ERROR: {e.code} {e.read().decode(errors='replace')[:600]}")
    with open(path, "rb") as f:
        put = urllib.request.Request(location, data=f.read(), method="PUT", headers={"Content-Type": "video/mp4"})
    try:
        with urllib.request.urlopen(put, timeout=600) as r:
            res = json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit(f"UPLOAD_ERROR: {e.code} {e.read().decode(errors='replace')[:600]}")
    out = {
        "videoId": res.get("id"),
        "url": f"https://youtube.com/shorts/{res.get('id')}",
        "channelId": res.get("snippet", {}).get("channelId"),
        "channelTitle": res.get("snippet", {}).get("channelTitle"),
        "privacy": res.get("status", {}).get("privacyStatus"),
        "uploadStatus": res.get("status", {}).get("uploadStatus"),
        "containsSyntheticMedia": res.get("status", {}).get("containsSyntheticMedia"),
    }
    if out["privacy"] != meta["status"]["privacyStatus"]:
        out["privacyMismatch"] = True
        print(f"PRIVACY_MISMATCH: 요청 {meta['status']['privacyStatus']} / 실제 {out['privacy']} → Studio에서 즉시 확인 필요")
    if expected_channel_id and out["channelId"] and out["channelId"] != expected_channel_id:
        out["channelMismatch"] = True
        print(f"CHANNEL_MISMATCH: 기대 {expected_channel_id} / 실제 {out['channelId']} → Studio에서 즉시 확인 필요")
    if meta["status"]["containsSyntheticMedia"] and out.get("containsSyntheticMedia") is not True:
        print("SYNTHETIC_MEDIA_CHECK: API 응답에 containsSyntheticMedia=true가 확인되지 않았습니다 → Studio 업로드 화면에서 수동으로 켜 주세요.")
    print("UPLOAD_RESULT " + json.dumps(out, ensure_ascii=False))
    return out


if __name__ == "__main__":
    upload(sys.argv[1], os.environ.get("VIDEO_TITLE") or "[테스트] 업로드 연결 확인", "CEO Shorts 업로드 연결 테스트 영상입니다.")
