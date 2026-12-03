"""YouTube 업로드 (표준 라이브러리만 사용). 비밀값은 환경변수로만 받고 절대 출력하지 않음."""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


def access_token():
    data = urllib.parse.urlencode({
        "client_id": os.environ["YT_CLIENT_ID"].strip(),
        "client_secret": os.environ["YT_CLIENT_SECRET"].strip(),
        "refresh_token": os.environ["YT_REFRESH_TOKEN"].strip(),
        "grant_type": "refresh_token",
    }).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)["access_token"]
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        err = json.loads(body).get("error", "unknown") if body.startswith("{") else "unknown"
        sys.exit(f"TOKEN_ERROR: {e.code} {err} (리프레시 토큰·클라이언트 ID·보안 비밀 확인 필요)")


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


def build_meta(title, description="", privacy="private", tags=None, approved=False):
    return {
        "snippet": {"title": title[:100], "description": description[:4900], "tags": tags or [], "categoryId": "25"},
        # publishAt(예약 공개)은 일부러 넣지 않음: 비공개 영상이 정해진 시각에 저절로 공개되는 것 방지
        "status": {"privacyStatus": safe_privacy(privacy, approved), "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True},
    }


def upload(path, title, description="", privacy="private", tags=None, approved=False):
    meta = build_meta(title, description, privacy, tags, approved)
    token = access_token()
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
    }
    if out["privacy"] != meta["status"]["privacyStatus"]:
        out["privacyMismatch"] = True
        print(f"PRIVACY_MISMATCH: 요청 {meta['status']['privacyStatus']} / 실제 {out['privacy']} → Studio에서 즉시 확인 필요")
    print("UPLOAD_RESULT " + json.dumps(out, ensure_ascii=False))
    return out


if __name__ == "__main__":
    upload(sys.argv[1], os.environ.get("VIDEO_TITLE") or "[테스트] 업로드 연결 확인", "CEO Shorts 업로드 연결 테스트 영상입니다.")
