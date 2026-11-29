# Job Research — 사전 준비 단계 (Phase 0)

희망 분야를 정하기 전에 **데이터 연동 경로**와 **채용시장 지식**을 먼저 갖춰 두는 단계입니다.

```
job-research/
├── knowledge/
│   ├── data-sources.md   # 사람인·잡코리아·자소설닷컴·고용24 연동 가능성과 조건
│   └── market-2026.md    # 2026 채용시장 지식 베이스 (출처 포함)
├── connectors/
│   ├── common.py         # 공통 공고 스키마 + 시장 신호 태깅 + 중복 제거
│   ├── saramin.py        # 사람인 공식 API (access-key 필요, 하루 500회)
│   └── manual_import.py  # 자소설닷컴·잡코리아 CSV 입력 + 통합
└── data/                 # 수집 결과 (json은 git에서 제외)
```

## 다음 단계
1. **사람인 API 키 신청:** https://oapi.saramin.co.kr/join (사용처 URL과 50자 이상의 이용목적 필요)
2. (선택) 잡코리아 제휴 문의: api@jobkorea.co.kr
3. **희망 분야 정하기:** 직무, 지역, 경력 수준을 정하면 커넥터 필터와 지식 문서의 직무 분석을 그 분야에 맞게 좁힙니다.
4. Job Research Page UI를 만듭니다 (공고 목록, 마감 알림, 시장 신호 배지).
