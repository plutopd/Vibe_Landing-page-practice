"""공식 API가 없거나 승인 전인 플랫폼(자소설닷컴, 잡코리아 등)의 공고를 CSV로 넣는 커넥터.

data/manual_jobs.template.csv 를 복사해 data/manual_jobs.csv 로 저장한 뒤 실행:
    python3 connectors/manual_import.py
사람인 결과(data/saramin_jobs.json)가 있으면 합친 뒤 중복을 제거해 data/all_jobs.json 으로 저장한다.
"""
from __future__ import annotations

import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from common import DATA_DIR, Job, dedupe, save, tag_job  # noqa: E402

FIELDS = [f for f in Job.__dataclass_fields__ if f != "tags"]


def load_csv(path) -> list[Job]:
    with open(path, encoding="utf-8-sig") as f:
        return [tag_job(Job(**{k: (row.get(k) or "").strip() for k in FIELDS})) for row in csv.DictReader(f)]


def main() -> None:
    jobs: list[Job] = []
    manual = DATA_DIR / "manual_jobs.csv"
    if manual.exists():
        jobs += load_csv(manual)
    saramin = DATA_DIR / "saramin_jobs.json"
    if saramin.exists():
        jobs += [Job(**d) for d in json.loads(saramin.read_text(encoding="utf-8"))]
    if not jobs:
        sys.exit("가져올 공고가 없습니다. data/manual_jobs.csv 를 만들거나 saramin.py 를 먼저 실행하세요.")
    merged = dedupe(jobs)
    print(f"{len(merged)}건 (중복 제거 전 {len(jobs)}건) → {save(merged, 'all_jobs.json')}")


if __name__ == "__main__":
    main()
