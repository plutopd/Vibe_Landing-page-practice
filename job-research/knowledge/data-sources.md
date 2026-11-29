# 취업 사이트 연동 가능성 조사 (2026-11-29 기준)

Job Research Page에 넣을 데이터를 **어떤 경로로, 합법적으로** 가져올 수 있는지 정리한 문서입니다.
원칙: 공식 API 먼저 → 제휴 신청 → 사용자가 직접 내보낸 파일(수동 입력). 약관에 어긋나는 무단 스크래핑은 쓰지 않습니다.

| 플랫폼 | 공식 API | 접근 조건 | 한도·제약 | 이 프로젝트에서의 방식 |
|---|---|---|---|---|
| **사람인** | 있음 (`oapi.saramin.co.kr/job-search`) | 이용신청 → 승인 메일 → 앱 등록 후 access-key 발급. 신청할 때 사용처 URL과 50자 이상의 이용목적이 필요함 | **하루 500회 호출**, 재판매·파생 서비스 금지 | `connectors/saramin.py`로 바로 연동 (키만 있으면 됨) |
| **잡코리아** | 있음 (제휴형) | 공공기관·학교 우선. 기업·개인은 내부 검토로 결정. 신청서에 서버 IP를 적으면 IP 등록 후 고유 호출 링크 발급 (api@jobkorea.co.kr) | 조건 없이 호출하면 최대 100건, 신입 API는 개수 제한 없음 | 개인 프로젝트는 승인이 불확실함 → 우선 수동 CSV, 승인되면 커넥터 추가 |
| **자소설닷컴** | 없음 (공개 API 미확인) | — | 공고별 조회수, 자소서 작성 수, 지원자 스펙 분석이 강점 (대기업 공채 달력 중심) | 수동 CSV 입력 (`data/manual_jobs.csv`) |
| **고용24 (구 워크넷)** | 있음 (공공 Open-API, 인증키) | 고용24 Open-API 메뉴에서 신청 | 공공데이터라 이용 조건이 가장 관대함 | 2단계 후보 (공공·중견 공고 보완용) |
| 로켓펀치 | 있음 | 승인 절차 없이 바로 사용 가능 (공식 문서 기준) | 스타트업 공고 중심 | 필요하면 추가 |

## 현재 세션의 제약
- 클라우드 환경의 네트워크 정책이 위 도메인을 모두 차단함 (프록시 403 응답).
- 실제 호출하려면 두 가지가 필요함: ① 사람인 access-key 발급, ② 환경에서 `oapi.saramin.co.kr` 허용.
  키를 Claude 보안 입력창으로 저장하면 해당 호스트가 자동으로 허용됩니다.

## 출처
- 사람인 API 가이드: https://oapi.saramin.co.kr/guide/info , https://oapi.saramin.co.kr/guide/1 , https://oapi.saramin.co.kr/guide/job-search
- 잡코리아 API 안내: https://www.jobkorea.co.kr/service/api
- 로켓펀치 Open API: https://docs.rocketpunch.com/en/openapi/start-quickstart
- 고용24: https://m.work24.go.kr/
