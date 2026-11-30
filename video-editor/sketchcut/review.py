"""review.yaml — the human/Claude judgement layer on top of machine analysis.

분석(점수)은 "기술적으로 쓸 수 있는가"를 알려주고, review.yaml은 "편집자가 쓰고 싶은가"를 기록한다.
Claude는 리뷰 페이지/컨택트시트를 직접 보고 각 클립에 아래 항목을 채운다. 사용자가 직접 고쳐도 된다.

C012:
  keep: true                 # false면 편집에서 제외
  rating: 4                  # 1~5 (5 = 히어로 컷: 오프닝/클라이맥스/엔딩 후보)
  type: close                # wide | medium | close | detail | aerial | crowd
  roles: [reaction, highlight]
  desc: "객석 웃음 리액션, 앞줄 여성 클로즈업"
  best: [[3.2, 6.8]]         # 가장 좋은 구간(초). 비우면 자동 후보구간 사용
  avoid: [[0, 1.0]]          # 쓰면 안 되는 구간 (눈 감음, 가림, 민망한 표정 등)
  motion: "pan_right"        # (선택) static | pan_left | pan_right | tilt | push_in | pull_out | handheld | gimbal
  notes: ""
"""

from __future__ import annotations

from .util import load_yaml, log, save_yaml
from .workspace import Job

ROLES = {
    "hook": "오프닝 훅 — 첫 3초에 쓸 가장 강렬하거나 아름다운 컷",
    "establishing": "장소 설정샷 — 외관, 전경, 간판, 현수막 와이드",
    "arrival": "입장·등록·도착 — 사람들이 들어오는 장면",
    "venue": "공간·분위기 — 실내 전경, 장식, 조명",
    "detail": "디테일 인서트 — 소품, 굿즈, 음식, 명찰, 손",
    "brand": "브랜드 노출 — 로고, 키비주얼, 포토월",
    "program": "프로그램 진행 — 발표, 공연, 세션 진행 장면",
    "stage": "무대 위 인물 — 연사, 공연자, MC",
    "audience": "객석·청중 — 집중해서 보는 사람들",
    "reaction": "리액션 — 웃음, 박수, 놀람, 환호",
    "people": "인물 스냅 — 참가자 표정, 대화, 교류",
    "activity": "참여·체험 — 부스 체험, 게임, 실습",
    "highlight": "하이라이트 — 클라이맥스급 순간 (시상, 퍼포먼스 절정)",
    "crowd": "군중·열기 — 가득 찬 현장, 떼샷",
    "group": "단체 컷 — 단체사진, 기념촬영",
    "interview": "인터뷰·멘트 — 쓸 만한 한마디가 있는 발화",
    "transition": "전환용 — 하늘, 이동, 흐르는 장면 (섹션 연결)",
    "ending": "엔딩 후보 — 퇴장, 여운, 정리, 노을, 뒷모습",
    "party": "실내·파티 블록 (건배, 뽑기, 선물)",
    "game": "메인 게임 블록",
    "night": "밤 놀이·2차 블록",
}
TYPES = ["wide", "medium", "close", "detail", "aerial", "crowd"]

HEADER = """# 클립 리뷰 — Claude가 컨택트시트를 보고 작성합니다. 사용자도 자유롭게 수정 가능.
# keep: 사용 여부 · rating: 1~5(5=히어로) · type: wide|medium|close|detail|aerial|crowd
# roles: hook, establishing, arrival, venue, detail, brand, program, stage, audience, reaction,
#        people, activity, highlight, crowd, group, interview, transition, ending
# best/avoid: [[시작초, 끝초], ...]  (클립 내부 시간)"""


def load_review(job: Job) -> dict:
    data = load_yaml(job.review_path, default={}) or {}
    for cid, r in data.items():
        if not isinstance(r, dict):
            data[cid] = {}
            continue
        bad = [x for x in r.get("roles", []) or [] if x not in ROLES]
        if bad:
            log(f"  ! {cid}: 알 수 없는 role {bad} (무시)")
            r["roles"] = [x for x in r["roles"] if x in ROLES]
        if r.get("type") and r["type"] not in TYPES:
            log(f"  ! {cid}: 알 수 없는 type {r['type']!r} (무시)")
            r["type"] = None
    return data


def review_template(job: Job) -> dict:
    """Add pre-filled entries for clips not yet reviewed. Never overwrites existing judgement."""
    cat = job.catalog()
    data = load_yaml(job.review_path, default={}) or {}
    added = 0
    for cid, c in sorted(cat["clips"].items()):
        if cid in data:
            continue
        wins = c.get("windows", [])
        best = max(wins, key=lambda w: w.get("score", 0)) if wins else None
        verdict = c.get("qc", {}).get("verdict")
        data[cid] = {
            "keep": verdict != "unusable",
            "rating": 0 if not best else min(4, 1 + round(best["score"] * 3)),
            "type": (best or {}).get("auto_type") if (best or {}).get("auto_type") in TYPES else None,
            "roles": [],
            "desc": "",
            "best": [],
            "avoid": [],
            "reviewed": False,
        }
        added += 1
    save_yaml(job.review_path, data, header=HEADER)
    log(f"review.yaml: 신규 {added}개 항목 (총 {len(data)})")
    return data


def update_review(job: Job, updates: dict) -> dict:
    """Merge updates {cid: {field: value}} into review.yaml and mark them reviewed."""
    data = load_yaml(job.review_path, default={}) or {}
    for cid, fields in updates.items():
        entry = data.setdefault(cid, {})
        entry.update(fields)
        entry["reviewed"] = True
    save_yaml(job.review_path, data, header=HEADER)
    return data


def unreviewed(job: Job) -> list[str]:
    data = load_yaml(job.review_path, default={}) or {}
    cat = job.catalog()
    return [cid for cid in sorted(cat["clips"]) if not (data.get(cid) or {}).get("reviewed")]
