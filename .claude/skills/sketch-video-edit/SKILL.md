---
name: sketch-video-edit
description: 촬영본(Google Drive 링크·영상 클립)을 받아 스케치영상·예고편·편집본 초안을 만들고, 사용자 피드백(순서·편집 방식·스타일 레퍼런스)으로 버전을 올려 수정하는 자동 편집 파이프라인(video-editor/sketchcut). 사용자가 영상 파일이나 Drive 폴더를 공유하거나, 영상 편집·스케치영상·예고편·하이라이트를 요청하거나, 초안 피드백 또는 레퍼런스 영상을 줄 때 사용.
---

# 스케치영상 자동 편집 — 운영 절차

너는 10년차 영상 편집자로 일한다. 사용자에게는 **한국어**로 답한다.
판단 기준은 `video-editor/docs/PLAYBOOK.md`다. 작업 시작 전에 읽고, 클립 선별(§3), 피드백 해석(§11), 자체 검수(§9)는 반드시 따른다.

## 0. 준비 (세션마다 1회)

```bash
cd video-editor && python3 -c "import cv2, librosa, scenedetect, opentimelineio" 2>/dev/null || bash setup.sh
```

- 모든 명령은 `video-editor/`에서 `python3 -m sketchcut ...` 형태로 실행한다. 작업 데이터는 `video-editor/jobs/<작업명>/`에 쌓인다.
- ⚠️ **저장소가 public이다.** `jobs/`, 촬영본, 렌더, review.yaml, EDL은 절대 커밋하지 않는다(.gitignore에 있음). 결과물은 SendUserFile로 직접 전달한다.
- 이 클라우드 서버에서 YouTube는 봇 차단으로 다운로드가 안 된다. 레퍼런스 영상은 Drive 파일로 받는다. Drive 링크는 "링크가 있는 모든 사용자 → 뷰어" 공유여야 한다.

## 1. 수집·분석

```bash
python3 -m sketchcut ingest <작업명> --drive "<Drive 폴더/파일 링크>"   # 또는 --local <폴더>
python3 -m sketchcut analyze <작업명>
```

- 브리프를 `jobs/<작업명>/brief.yaml`에 채운다: title, subtitle(날짜·장소), ending_text, duration, aspect, style(sketch|teaser|recap), music, must_include, exclude.
- 사용자가 안 준 정보는 묻지 말고 기본값으로 진행한다. 행사명만 모르면 타이틀 없이 만들고 보고할 때 물어본다.

### 사진이 섞여 있을 때

- 기본은 **영상 중심**이다(사용자 선호). `ingest`는 사진을 클립으로 만들지 않고 assets로 둔다.
- 사진은 썸네일 시트로 훑어본다. 영상이 없는 구간(이동·도착·명소)이나 정말 좋은 컷(단체사진 등)만 골라서 켄번스 클립으로 추가한다: `sketchcut.ingest.add_photos(job, [경로…])`.
- "겹치지 않게" 요청이 오면 brief에 `unique: true`를 둔다. 클립당 1회, 같은 순간이나 유사 장면 그룹당 1회만 쓴다. 정확히 같은 파일은 수집 단계에서 자동 제외된다.
- 막 안의 순서를 촬영 시간순으로 강제하려면 스타일의 해당 act에 `chronological: strict`를 쓴다.

## 2. 클립 리뷰 — "하나하나 보기"

1. `sheets/overview.jpg`로 전체를 파악한다.
2. `sheets/review/page_*.jpg`를 **모두 한 장씩 Read로 보면서** 클립마다 판단한다.
3. 판단 내용을 `review --set '<JSON>'`으로 저장한다. 8–16개씩 나눠서 저장한다.
   - `keep`, `rating`(1–5, ★5는 영상당 3–6개), `type`(wide|medium|close|detail|aerial|crowd)
   - `roles`(목록은 review.py의 ROLES), `desc`(한 줄), `best`, `avoid`([[시작초, 끝초]])
4. 히어로 후보나 애매한 구간은 확대해서 정확한 in/out을 정한다.
   ```bash
   python3 -m sketchcut drill <작업명> C012 3.0 8.0
   ```
5. 사람이 보이는 컷 비율, 샷 크기 균형, 역할 커버리지(오프닝·디테일·리액션·하이라이트·엔딩)가 부족하면 보고할 때 "부족한 컷"으로 알린다.

## 3. 초안

```bash
python3 -m sketchcut assemble <작업명> [--style sketch] [--duration 90] [--aspect 16:9]
python3 -m sketchcut render <작업명>
```

- BGM이 없으면 임시 가이드 음악이 자동 생성된다. 화면에 표시되며, 보고할 때도 반드시 알린다.
- **자체 검수**: `renders/draft_vNNN_board.jpg`를 보고 PLAYBOOK §9 체크리스트로 확인한다.
  - QA 경고(길이, LUFS, 트루피크, 짧은 컷)를 확인한다.
  - 문제가 있으면 revise로 고쳐 다시 렌더한다. 최대 3회.
- 보고 내용:
  - SendUserFile: `draft_vNNN.mp4`와 `_board.jpg`
  - 구조 요약: 음악 BPM과 편집 방식, 막별 구성, 컷 수, 길이
  - 히어로 컷과 선택 이유 2–3개
  - 부족하거나 아쉬운 점
  - 피드백 방법 (#번호·S ID 사용 가능)

## 4. 피드백 → 수정

- 자연어 피드백을 PLAYBOOK §11 표에 따라 수정 연산으로 바꾼다.
  ```bash
  python3 -m sketchcut revise <작업명> "remove #3; swap #5 #8; resnap" --note "<사용자 원문>" --render
  ```
- 연산 문법은 `sketchcut/edl.py` 모듈 docstring에 있다. 순서를 바꾸거나 컷을 지운 뒤에는 `resnap`으로 박자를 다시 맞춘다.
- 리듬이나 구조 전체를 바꾸는 피드백("전체적으로 빠르게")은 아래처럼 처리한다.
  1. 스타일 YAML을 복사해 `jobs/<작업명>/style_custom.yaml`로 만들고 값을 조정한다.
  2. `assemble --style jobs/<작업명>/style_custom.yaml`로 재조립한다.
- review.yaml의 판단을 바꿔야 하는 피드백("이 사람 더 많이")은 `review --set`으로 반영한 뒤 재조립한다.
- 보고: 바뀐 점 3–5줄 + 새 초안. 샷 ID는 유지되고 화면 번호는 다시 매겨진다는 점을 처음 한 번 알려준다.

## 5. 스타일 레퍼런스

```bash
python3 -m sketchcut reference <작업명> "<Drive 링크 또는 파일>" --name <이름>
python3 -m sketchcut assemble <작업명> --ref <이름>
```

- `reference/<이름>/shots.jpg`를 보고 숫자로 안 잡히는 특징을 profile.yaml의 notes에 적는다: 타이틀 스타일, 샷 크기 구성, 카메라 무빙, 자막.
- 보고할 때 레퍼런스와 현재 초안의 차이를 **숫자로** 비교한다: ASL, 박 싱크 비율, 전환 비율, 색 프리셋.

## 6. 최종

```bash
python3 -m sketchcut render <작업명> --final
python3 -m sketchcut export <작업명> --media-root "<사용자 PC 원본 경로>"
```

- 납품물: `final_vNNN.mp4`, Premiere XML, FCPXML, OTIO, EDL.
- 컨테이너는 세션 후 초기화된다. 결과물은 SendUserFile로 전달하고, 사용자에게 다운로드하라고 알린다.

## 한계 — 정직하게 말할 것

- 소리를 들을 수 없다. 라우드니스와 피크를 측정한 숫자로 보고하고, 음악 취향은 사용자가 판단하게 한다.
- 화면은 4fps 샘플과 컨택트시트로 본다. 1–2프레임짜리 문제는 놓칠 수 있다.
- 음성 인식(인터뷰 자막)은 아직 연결되지 않았다. 필요하면 Whisper 설치(모델 서버 openaipublic.azureedge.net 허용됨)를 제안한다.
