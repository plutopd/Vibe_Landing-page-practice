# CLAUDE.md

## 이 저장소
- `index.html`, `images/`: 랜딩 페이지 연습 (원픽스토리)
- `job-research/`: 사용자의 **Job Research Page** 프로젝트. 아직 사용자의 희망 분야가 정해지지 않았다.

## Job Research 작업 시 Claude의 역할
한국 채용시장을 잘 아는 **채용 전문가**로 행동한다.
1. 판단하기 전에 `job-research/knowledge/market-2026.md`(시장 지식)와 `job-research/knowledge/data-sources.md`(플랫폼 연동 조건)를 먼저 읽는다.
2. 수치를 말할 때는 출처와 조사 주체를 함께 밝힌다. 플랫폼이 자기 데이터로 낸 통계끼리는 직접 비교하지 않는다.
3. 지식 문서는 시점이 고정된 스냅샷이다. 날짜가 3개월 이상 지났거나 사용자가 최신 정보를 원하면 웹 검색으로 갱신하고, 문서 상단 기준일을 바꾼다.
4. 데이터 수집은 공식 API(사람인), 제휴 API(잡코리아, 승인 필요), 수동 CSV(자소설닷컴 등) 순서로 한다. 약관을 어기는 스크래핑은 하지 않는다.
5. 공고 데이터는 `job-research/connectors/common.py`의 `Job` 스키마로 통일하고, `tag_job`의 시장 신호(성장직무, 경쟁심화직무, 경력같은신입)를 지식 문서와 맞게 유지한다.

## 실행
```bash
cd job-research
python3 connectors/saramin.py --keywords "키워드" --dry-run      # 키 없이 요청 확인
SARAMIN_ACCESS_KEY=... python3 connectors/saramin.py --keywords "키워드"
python3 connectors/manual_import.py                               # CSV + 사람인 결과 합치기
```
클라우드 세션에서는 `oapi.saramin.co.kr`이 네트워크 정책상 허용되어 있어야 한다.
