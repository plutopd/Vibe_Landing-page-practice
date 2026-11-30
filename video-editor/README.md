# sketchcut: 스케치영상 자동 편집 파이프라인

Google Drive로 촬영본을 공유하면 Claude가 클립을 **하나하나 보고** 쓸 컷을 고르고, 음악에 맞춰 순서를 배치해 **초안 영상**을 만듭니다. 이후 피드백(순서 / 편집 방식 / 스타일 레퍼런스)을 받으면 버전을 올려 수정합니다.

- 📘 [편집 플레이북](docs/PLAYBOOK.md): 10년차 편집자의 판단 기준 (선별·구조·리듬·사운드·색·피드백 해석)
- 🔁 [작업 흐름](docs/WORKFLOW.md): 무엇을 보내고 어떻게 피드백하는지
- 🔎 [리서치 노트](docs/RESEARCH.md): 레퍼런스 영상, 오픈소스 스킬, 편집 이론에서 무엇을 채택했는지

## 파이프라인

```
Drive/로컬 ─ ingest ─▶ 인벤토리(촬영 시간순 C001…) + 720p 프록시
            analyze ─▶ 초점·흔들림·노출·움직임·얼굴·현장음 이벤트 → 후보 구간 + 리뷰 페이지
       (Claude 리뷰) ─▶ review.yaml: keep / ★ / 샷 크기 / 역할 / 최적 구간
            assemble ─▶ 음악 락(BPM·마디·클라이맥스·백타이밍) → 5막 구조 → 박자 그리드 → 캐스팅 → EDL v001
              render ─▶ 초안 mp4 (번호 번인) + 스토리보드 + QA(길이·LUFS·트루피크)
              revise ─▶ 피드백 → EDL v002… (샷 ID 유지, 변경 이력)
           reference ─▶ 레퍼런스 영상의 컷 리듬·박 싱크·전환·색 → 프리셋 오버라이드
              export ─▶ Premiere XML / FCPXML / OTIO / EDL
```

## 설치

```bash
bash video-editor/setup.sh
```

ffmpeg 6+, Python 3.10+, 한글 폰트(Noto Sans CJK)가 필요합니다. setup.sh가 Python 패키지와 폰트를 설치합니다.

## 사용법

`video-editor/` 폴더에서 실행합니다.

```bash
python3 -m sketchcut new 행사A
python3 -m sketchcut ingest 행사A --drive "https://drive.google.com/drive/folders/..."
python3 -m sketchcut analyze 행사A
# → sheets/review/page_*.jpg 를 보고 review.yaml 작성 (Claude)
python3 -m sketchcut review 행사A --set '{"C001": {"rating": 5, "type": "wide", "roles": ["hook", "establishing"]}}'
python3 -m sketchcut assemble 행사A --style sketch --duration 90
python3 -m sketchcut render 행사A
python3 -m sketchcut revise 행사A "remove #3; swap #5 #8; resnap" --note "고객 피드백 원문" --render
python3 -m sketchcut reference 행사A ref.mp4 --name 레퍼1 && python3 -m sketchcut assemble 행사A --ref 레퍼1
python3 -m sketchcut render 행사A --final
python3 -m sketchcut export 행사A --media-root "D:/행사A/원본"
```

그 밖의 명령:

| 명령 | 하는 일 |
|---|---|
| `status` | 작업 상태 확인 |
| `show` | 컷 리스트 출력 |
| `pages` | 리뷰 페이지 재생성 |
| `drill JOB C012 3.0 7.0` | 구간 확대 |
| `music JOB` | 음악 분석 |
| `music JOB --temp` | 임시 가이드 음악 생성 |

## 스타일 프리셋 (`styles/`)

| 프리셋 | 용도 | 기본 길이 | 특징 |
|---|---|---|---|
| `sketch` | 스케치영상 | 90초 | 5막, 평균 컷 1.5–2.5초, 클라이맥스 정렬, 밝고 화사한 룩 |
| `teaser` | 예고편 | 30초 | 셋업 → 빌드업 → 1–2박 몽타주 → 블랙 → 타이틀, 시네마틱 룩 |
| `recap` | 편집본 | 4분 | 엄격한 시간순, 4–8박 컷, 인터뷰 비중, 디졸브 전환 |

## 작업 폴더 (`jobs/<작업명>/`, git 제외)

```
source/ proxy/ analysis/ sheets/ music/ reference/ edl/ renders/ exports/ cache/
catalog.json  review.yaml  brief.yaml  project.md
```

⚠️ 이 저장소는 **공개(public)**입니다. 촬영본, 리뷰, EDL은 `jobs/`에만 두고 커밋하지 않습니다(.gitignore).

## 테스트

```bash
python3 video-editor/tests/e2e_smoke.py
```

공개 샘플 영상과 인위적인 불량 클립으로 수집 → 분석 → 조립 → 렌더 → 수정 → 내보내기를 끝까지 검증합니다.
