# shorts-factory
CEO Office 유튜브 쇼츠 자동 제작 (GitHub Actions + FFmpeg + YouTube API). 키는 환경변수/Actions Secrets에만 보관.

## 파이프라인
- **뉴스 쇼츠 / 주간 정리 (`scripts/make_short.py`)**: 대본 + TTS + 배경 영상/사진 → 구국열사 채널 비공개 업로드
- **글로벌 AI 타임랩스 루프 쇼츠 (`scripts/make_timelapse.py`)**: 8초 9:16 클립 7개(`clip_0.mp4`~`clip_6.mp4`) + 편 정보 JSON(예: `jobs/timelapse/ep001.json`, 구간별 `narration` 배열 포함) → 1080×1920 영어 내레이션·자막·덕킹 포함 루프 쇼츠 1편 합치기 → ShowIt(`@showit.gmcorp`) 채널 비공개 업로드(AI 표시). 설정·채널 설명 초안은 [docs/showit-timelapse-setup.md](docs/showit-timelapse-setup.md) 참고.

## 테스트
```bash
python3 -m unittest discover -s tests -v
```
