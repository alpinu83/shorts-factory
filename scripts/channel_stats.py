"""구국열사 채널 통계(구독자·조회수·영상 수)를 YouTube Data API(공개 통계)로 읽어 CEO Hub에 보냄.

CEO Hub 팀장이 수익화 1단계 목표(구독자 500명 · 90일 조회수 300만 회) 진행률을 계산하는 데 씀.
비밀값(YT_API_KEY, SHORTS_HOOK_TOKEN)은 환경변수로만 받고 출력하지 않음.
"""
import json
import os
import urllib.parse
import urllib.request

HUB = os.environ.get("HUB_URL", "https://ai-ceo-hub.onrender.com").rstrip("/")
CHANNEL_ID = os.environ.get("CHANNEL_ID", "UCVz53WEz_cvd5fJl3rs1Uww")
UA = "CEO-Shorts/1.0 (+https://alpinu83.github.io/shorts-factory/)"


def main():
    key = os.environ.get("YT_API_KEY", "").strip()
    token = os.environ.get("SHORTS_HOOK_TOKEN", "").strip()
    if not key or not token:
        print("YT_API_KEY 또는 SHORTS_HOOK_TOKEN 없음 → 건너뜀")
        return
    url = "https://www.googleapis.com/youtube/v3/channels?" + urllib.parse.urlencode({"part": "statistics", "id": CHANNEL_ID, "key": key})
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=30) as r:
            items = json.load(r).get("items", [])
    except Exception as e:  # noqa: BLE001
        print(f"채널 통계 조회 실패: {type(e).__name__}")
        return
    if not items:
        print("채널을 찾지 못함")
        return
    st = items[0].get("statistics", {})
    body = {
        "subscriberCount": int(st.get("subscriberCount", 0) or 0),
        "viewCount": int(st.get("viewCount", 0) or 0),
        "videoCount": int(st.get("videoCount", 0) or 0),
        "hiddenSubscriberCount": bool(st.get("hiddenSubscriberCount", False)),
    }
    print("채널 통계:", body)
    req = urllib.request.Request(f"{HUB}/api/shorts/hook/stats", data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json", "x-shorts-token": token, "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            print("HUB_STATS " + r.read().decode()[:300])
    except Exception as e:  # noqa: BLE001
        print(f"HUB 보고 실패: {type(e).__name__}")


if __name__ == "__main__":
    main()
