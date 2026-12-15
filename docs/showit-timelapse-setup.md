# ShowIt (@showit.gmcorp) 글로벌 AI 타임랩스 쇼츠 업로드 설정 안내

이 문서는 `scripts/make_timelapse.py`로 8초 9:16 클립 7개(`clip_0.mp4`~`clip_6.mp4`)를 루프 쇼츠 1편으로 합친 뒤 **ShowIt** 채널에 **비공개(`private`)** 로 업로드하기 위한 설정과 채널 설명 초안을 정리합니다.

---

## 1. 대상 채널 정보 및 안전 원칙

- **채널명**: ShowIt
- **핸들**: `@showit.gmcorp`
- **채널 ID**: `UC5YJI9-LqtowXULE0_wclvg`
- **공개 정책**: 자동 업로드는 **항상 `private`(비공개)** 으로만 실행됩니다 (`youtube_upload.py` 공개 가드 적용, `publishAt` 미사용). 공개 전환은 대표님이 YouTube Studio에서 영상과 AI 표시를 확인한 뒤 직접 진행합니다.
- **영어 내레이션 및 화면 자막**: 편 정보 JSON에 `narration` 배열(8초 구간별 영어 1줄, 총 7줄)을 넣으면 무료·키 없는 영어 음성(`edge-tts` 기본 `en-US-AndrewNeural` → `gTTS` → Windows SAPI / `espeak-ng` 폴백)으로 합성하고, 각 줄을 해당 8초 구간 안에 맞춥니다(넘칠 때만 말 속도를 최대 `1.15`배까지 조정). 내레이션이 나오는 구간에는 Veo 현장 소리를 `-12dB` 안팎으로 부드럽게 낮추고, 같은 문장을 세로 `1080×1920` 하단 3분의 1 위(`MarginV=640`), 굵은 흰 글씨 + 검은 테두리, 한 줄 최대 `32`자 안팎으로 줄바꿈해 자막으로 넣습니다. `narration`을 비우면 자막·내레이션 없이 합칩니다.
- **설명 첫 줄 고정**: 모든 업로드 영상 설명의 첫 줄에 아래 문구가 자동 삽입됩니다.
  ```text
  AI-generated concept timelapse. Not a real construction project.
  ```
- **AI(합성 미디어) 표시**: YouTube Data API v3 `videos.insert` 요청 시 `status.containsSyntheticMedia = true`를 함께 전송합니다.
  - 첫 비공개 업로드 후 YouTube Studio → 동영상 세부정보 → **변형된 콘텐츠(Altered content)** 항목이 **예(Yes)** 로 켜져 있는지 1회 확인하세요.
  - 만약 API 응답에 `containsSyntheticMedia: true`가 반환되지 않거나 Studio에서 꺼져 있다면, 업로드 화면에서 수동으로 켜 주세요.

---

## 2. 채널 설명 초안 (영어, YouTube Studio 채널 맞춤설정용)

대표님 확정(12/12)에 따라 ShowIt(`@showit.gmcorp`) 채널의 **정보(Description)** 란에 넣을 영어 채널 설명 초안입니다.

### 기본 초안 (권장)

```text
Welcome to ShowIt — impossible architecture, futuristic megastructures, and imaginative engineering brought to life through AI-generated concept timelapses.

Disclaimer: Every video on this channel is an AI-generated concept timelapse created for entertainment and visual exploration. These are not real construction projects or real-world engineering footage.

New 9:16 looping concept timelapses uploaded regularly.
```

### 짧은 버전 (모바일 상단 2줄 최적화)

```text
Impossible megastructures & futuristic builds as AI-generated concept timelapses.
All videos are AI-generated concept art for entertainment — not real construction projects.
```

---

## 3. 대표님 설정 할 일 (ShowIt 채널 인증 토큰)

현재 저장소에는 기존 `구국열사` 채널용 토큰(`YT_*`)만 연결되어 있으며, **ShowIt 채널 인증 토큰이 없으면 업로드 단계는 자동으로 `dry-run`으로 동작**합니다(합치기 MP4 생성 및 메타데이터 출력까지만 수행).

ShowIt 비공개 업로드를 실제로 활성화하려면 아래 환경변수(또는 GitHub Actions Secrets)를 설정해 주세요.

| 변수명 | 필수 여부 | 설명 |
|---|---|---|
| `SHOWIT_YT_REFRESH_TOKEN` | **필수** | ShowIt(`@showit.gmcorp`) 계정으로 OAuth 동의 후 발급한 Refresh Token. 기존 `YT_REFRESH_TOKEN`과 **절대 섞어 쓰지 않음**(코드에서도 폴백 차단). |
| `SHOWIT_YT_CLIENT_ID` | 선택 | ShowIt 전용 OAuth Client ID (미설정 시 `YT_CLIENT_ID` 재사용) |
| `SHOWIT_YT_CLIENT_SECRET` | 선택 | ShowIt 전용 OAuth Client Secret (미설정 시 `YT_CLIENT_SECRET` 재사용) |

### OAuth 스코프 권장
- 필수: `https://www.googleapis.com/auth/youtube.upload`
- 권장: `https://www.googleapis.com/auth/youtube` (업로드 전 토큰 채널 ID가 `UC5YJI9-LqtowXULE0_wclvg`와 일치하는지 사전 검증 가능)

> **주의**: 토큰·클라이언트 시크릿 등 비밀값은 절대 Git에 커밋하지 말고 환경변수 또는 GitHub Actions Secrets에만 보관하세요.

---

## 4. 입력 폴더 구조 및 실행 방법

### 입력 폴더 구성

폴더 하나에 7개 클립과 `job.json`을 넣습니다.

```text
my-timelapse-01/
├── clip_0.mp4
├── clip_1.mp4
├── clip_2.mp4
├── clip_3.mp4
├── clip_4.mp4
├── clip_5.mp4
├── clip_6.mp4
└── job.json
```

`job.json` 예시는 [jobs/timelapse/ep001.json](../jobs/timelapse/ep001.json) 및 [jobs/timelapse-sample.json](../jobs/timelapse-sample.json)을 참고하세요.

```json
{
  "id": "ep001",
  "title": "Building a Research Station Inside an Arctic Ice Cliff | AI Concept Timelapse",
  "description": "AI-generated concept timelapse. Not a real construction project.\n\nWhy build on legs? ...",
  "hashtags": ["#timelapse", "#engineering", "#AIvideo", "#Shorts"],
  "narration": [
    "Line 1 for clip_0 (0-8s).",
    "Line 2 for clip_1 (8-16s).",
    "Line 3 for clip_2 (16-24s).",
    "Line 4 for clip_3 (24-32s).",
    "Line 5 for clip_4 (32-40s).",
    "Line 6 for clip_5 (40-48s).",
    "Line 7 for clip_6 (48-56s)."
  ],
  "voice": "en-US-AndrewNeural",
  "duck_db": -12.0,
  "max_narration_speed": 1.15,
  "subtitle_max_chars": 32,
  "loop": true,
  "crossfade_sec": 0.15,
  "loop_fade_sec": 0.5,
  "loop_mode": "crossfade",
  "max_duration_sec": 60.0
}
```

### 주요 옵션 설명
- `narration`: 8초 구간별 영어 설명 7줄 배열(선택). 비우면 내레이션·자막 없이 영상만 합침
- `voice`: 무료 영어 음성 이름 (기본 `en-US-AndrewNeural`, `TIMELAPSE_TTS_VOICE` 환경변수·`--voice` 인자로 덮어쓰기 가능; `edge-tts` 실패 시 `gTTS` → Windows SAPI / `espeak-ng` 자동 폴백)
- `duck_db`: 내레이션이 나오는 구간 동안 Veo 현장 소리 감쇠량 (기본 `-12.0` dB)
- `max_narration_speed`: 8초 구간을 넘칠 때 허용하는 최대 말 속도 (기본/상한 `1.15`배)
- `subtitle_max_chars`: 화면 자막 한 줄 최대 글자 수 (기본 `32`자, `1080×1920` 하단 3분의 1 위 굵은 흰 글씨 + 검은 테두리)
- `crossfade_sec`: 클립 이음새 크로스페이드 길이 (`0.0`~`0.2`초, 기본 `0.15`초, `0`이면 하드컷)
- `loop`: `true`이면 마지막 장면에서 첫 장면으로 자연스럽게 연결
  - `loop_mode: "crossfade"`(기본): 첫 `0.5`초를 마지막 `0.5`초와 크로스페이드해 암전 없이 끝↔처음 프레임이 맞물리게 루프
  - `loop_mode: "fade"`: 간단한 끝 `0.5`초 페이드아웃 + 짧은 시작 페이드인
- `max_duration_sec`: 총 길이가 `60.0`초를 넘으면 자동으로 영상·오디오 속도를 함께 높여 `60`초 이하로 맞춤 (60초 이하이면 배속 `1.0` 유지)

### 실행 예시

```bash
# 1) 편 정보 파일 지정 + dry-run + 검수용 캡처 3장 저장
python3 scripts/make_timelapse.py ./ep001-clips --job jobs/timelapse/ep001.json --preview-dir ./previews --dry-run

# 2) 이음새 크로스페이드 0초(하드컷) 또는 0.2초 선택
python3 scripts/make_timelapse.py ./ep001-clips --crossfade 0.2 --dry-run

# 3) ShowIt 채널 비공개 업로드 (SHOWIT_YT_REFRESH_TOKEN 설정 시)
python3 scripts/make_timelapse.py ./ep001-clips --job jobs/timelapse/ep001.json
```
