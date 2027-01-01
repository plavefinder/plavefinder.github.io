# PLAVE Live Finder

플레이브 라이브 방송의 한국어 자막에서 "그거 언제 얘기했더라?"를 찾아보는 비공식 팬 페이지입니다.

- 자막 출처: [LiveCap](https://plave.livecap.vlast.com)
- 자막은 AI 음성 인식 기반이고, 주제와 키워드는 자동으로 분석한 결과라 틀릴 수 있습니다.
- PLAVE 및 소속사와 관련 없는 팬 제작물입니다.

## 구성

- `index.html`: 검색 페이지
- `data/subtitles-*.json`: 방송별 자막과 장면 키워드
- `data/topics.json`: 주제별 장면
- `data/related.json`: 연관 키워드
- `data/state.json`: 방송별 자막 버전 기록
- `tools/`: 자동 업데이트 프로그램
- `.github/workflows/update.yml`: 매일 새벽 4시 23분쯤 실행하는 예약 작업

## 자동 업데이트

교정본이 올라왔고 방송이 끝난 지 3일이 지난 라이브를 매일 확인해 추가합니다. 장면 설명 파일(`tools/episodes`)을 먼저 올린 방송은 교정본이 있으면 바로 추가합니다. 기다리는 날짜는 `tools/update.py`의 `WAIT_DAYS`에서 바꿀 수 있습니다.
