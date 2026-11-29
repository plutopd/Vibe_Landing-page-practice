"""사람인 공식 채용공고 API 커넥터.

- 가이드: https://oapi.saramin.co.kr/guide/job-search
- access-key: https://oapi.saramin.co.kr/join 에서 신청 → 승인 → 앱 등록 후 발급
- 한도: 1일 500회 (오류코드 4 = 일일 한도 초과, 2 = 잘못된 키, 1 = 키 없음)

사용:
    SARAMIN_ACCESS_KEY=... python3 connectors/saramin.py --keywords "데이터 분석" --count 50
    python3 connectors/saramin.py --keywords "반도체" --dry-run   # 키 없이 요청 URL만 확인

필드 매핑은 공식 가이드의 응답 구조를 따랐습니다. 첫 실제 호출 결과로 한 번 더 확인해야 합니다.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from common import Job, dedupe, save, tag_job  # noqa: E402

ENDPOINT = "https://oapi.saramin.co.kr/job-search"
ERROR_CODES = {1: "access-key 미입력", 2: "유효하지 않은 access-key", 4: "일일 최대 요청 횟수(500) 초과"}


def build_url(access_key: str, **params) -> str:
    q = {"access-key": access_key, "count": 110, "start": 0, "sort": "pd",
         "fields": "posting-date,expiration-date,keyword-code,count"}
    q.update({k: v for k, v in params.items() if v not in (None, "")})
    return f"{ENDPOINT}?{urllib.parse.urlencode(q)}"


def _ts(v) -> str:
    try:
        return datetime.fromtimestamp(int(v), tz=timezone.utc).isoformat()
    except (TypeError, ValueError):
        return str(v or "")


def _name(d: dict | None, key: str) -> str:
    return ((d or {}).get(key) or {}).get("name", "") if isinstance((d or {}).get(key), dict) else ""


def parse(payload: dict) -> list[Job]:
    if "code" in payload and "jobs" not in payload:
        code = int(payload.get("code", 0))
        raise RuntimeError(f"사람인 API 오류 {code}: {ERROR_CODES.get(code, payload.get('message', '알 수 없음'))}")
    jobs = []
    for item in payload.get("jobs", {}).get("job", []):
        pos = item.get("position", {})
        close = item.get("close-type", {}) or {}
        deadline = _ts(item.get("expiration-timestamp")) if close.get("code") == "1" else close.get("name", "")
        jobs.append(tag_job(Job(
            source="saramin",
            source_id=str(item.get("id", "")),
            title=pos.get("title", ""),
            company=((item.get("company") or {}).get("detail") or {}).get("name", ""),
            url=item.get("url", ""),
            location=_name(pos, "location"),
            job_category=_name(pos, "job-mid-code") or _name(pos, "job-code"),
            industry=_name(pos, "industry"),
            experience=_name(pos, "experience-level"),
            education=_name(pos, "required-education-level"),
            employment_type=_name(pos, "job-type"),
            salary=(item.get("salary") or {}).get("name", ""),
            keywords=item.get("keyword", ""),
            posted_at=_ts(item.get("posting-timestamp")),
            deadline=deadline,
        )))
    return jobs


def fetch(access_key: str, pages: int = 1, **params) -> list[Job]:
    out: list[Job] = []
    for page in range(pages):  # 페이지 1개 = 호출 1회 (일일 500회 한도 주의)
        url = build_url(access_key, start=page, **params)
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            batch = parse(json.load(r))
        out.extend(batch)
        if len(batch) < int(params.get("count", 110)):
            break
    return dedupe(out)


def main() -> None:
    ap = argparse.ArgumentParser(description="사람인 채용공고 수집")
    ap.add_argument("--keywords", default="")
    ap.add_argument("--job-mid-cd", help="직무 대분류 코드 (가이드의 코드표 참고)")
    ap.add_argument("--loc-cd", help="근무지 코드")
    ap.add_argument("--exp-cd", help="경력 코드 (1 신입, 2 경력, 3 신입/경력, 4 경력무관)")
    ap.add_argument("--count", type=int, default=110)
    ap.add_argument("--pages", type=int, default=1)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    params = {"keywords": a.keywords, "job_mid_cd": a.job_mid_cd, "loc_cd": a.loc_cd,
              "exp_cd": a.exp_cd, "count": a.count}
    key = os.environ.get("SARAMIN_ACCESS_KEY", "")
    if a.dry_run:
        print(build_url(key or "<SARAMIN_ACCESS_KEY>", **params))
        return
    if not key:
        sys.exit("SARAMIN_ACCESS_KEY 환경변수가 없습니다. knowledge/data-sources.md 의 발급 절차를 참고하세요.")
    jobs = fetch(key, pages=a.pages, **params)
    path = save(jobs, "saramin_jobs.json")
    print(f"{len(jobs)}건 저장 → {path}")


if __name__ == "__main__":
    main()
