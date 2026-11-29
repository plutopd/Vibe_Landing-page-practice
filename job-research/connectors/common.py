"""모든 출처(사람인/잡코리아/자소설닷컴/수동입력)를 하나로 묶는 공통 공고 스키마와 시장지식 기반 태깅."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# knowledge/market-2026.md 의 직무 온도차를 코드로 옮긴 것 (근거는 해당 문서 3절)
SECTOR_SIGNALS = {
    "hot": ["반도체", "디스플레이", "AI", "인공지능", "머신러닝", "LLM", "공정엔지니어"],
    "cold": ["웹퍼블리셔", "퍼블리셔", "게임 개발", "앱 개발", "도소매", "유통"],
}
EXPERIENCE_PREFERRED = ["경력 우대", "경력우대", "유경험자", "관련 경험", "인턴 경험", "실무 경험"]


@dataclass
class Job:
    source: str                  # saramin | jobkorea | jasoseol | manual
    source_id: str
    title: str
    company: str
    url: str
    location: str = ""
    job_category: str = ""
    industry: str = ""
    experience: str = ""         # 신입 / 경력 / 신입·경력 / 경력무관
    education: str = ""
    employment_type: str = ""
    salary: str = ""
    keywords: str = ""
    posted_at: str = ""          # ISO8601
    deadline: str = ""           # ISO8601 또는 "상시채용"/"채용시"
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def tag_job(job: Job) -> Job:
    """시장 지식으로 공고에 해석 태그를 붙인다."""
    text = " ".join([job.title, job.job_category, job.industry, job.keywords])
    if any(k.lower() in text.lower() for k in SECTOR_SIGNALS["hot"]):
        job.tags.append("성장직무")
    if any(k.lower() in text.lower() for k in SECTOR_SIGNALS["cold"]):
        job.tags.append("경쟁심화직무")
    if "신입" in job.experience and any(k in text for k in EXPERIENCE_PREFERRED):
        job.tags.append("경력같은신입")
    return job


def dedupe(jobs: list[Job]) -> list[Job]:
    """여러 플랫폼에 같은 공고가 올라온 경우 (회사명+제목) 기준으로 하나만 남긴다."""
    seen: dict[tuple[str, str], Job] = {}
    for j in jobs:
        key = (j.company.replace("(주)", "").replace("㈜", "").strip(), j.title.strip())
        if key not in seen:
            seen[key] = j
    return list(seen.values())


def save(jobs: list[Job], name: str) -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / name
    path.write_text(json.dumps([j.to_dict() for j in jobs], ensure_ascii=False, indent=2), encoding="utf-8")
    return path
