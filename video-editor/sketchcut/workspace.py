"""Job workspace layout.

jobs/<job>/
├── source/            원본(수정 금지). Drive에서 받은 파일명 그대로
├── proxy/             분석·초안용 720p 프록시
├── analysis/          클립별 분석 JSON
├── sheets/            컨택트시트(클립별), review/ 리뷰 페이지
├── music/             BGM 원본 + beats.json
├── reference/         레퍼런스 영상 + 스타일 프로파일
├── edl/               edl_v001.json, edl_v002.json ... (버전 = 수정 라운드)
├── renders/           draft_v001.mp4, final_v003.mp4 ...
├── exports/           v001_premiere.xml, v001.fcpxml, v001.edl, v001.otio
├── cache/             세그먼트 중간 파일 등 (삭제 가능)
├── catalog.json       인벤토리 + 분석 요약 (기계가 씀)
├── review.yaml        클립 리뷰/주석 (Claude가 보고 씀, 사용자도 수정 가능)
├── brief.yaml         작업 브리프: 행사명, 길이, 비율, 스타일, 필수 컷 등
└── project.md         세션 로그 — 결정, 피드백, 버전 변경 내역
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path

from .util import load_json, load_yaml, save_json, save_yaml

PKG_ROOT = Path(__file__).resolve().parents[1]  # video-editor/
JOBS_ROOT = Path(os.environ.get("SKETCHCUT_JOBS", PKG_ROOT / "jobs"))
STYLES_DIR = PKG_ROOT / "styles"

DEFAULT_BRIEF = {
    "title": "",            # 오프닝 타이틀 (예: "2026 OO 페스티벌")
    "subtitle": "",         # 날짜·장소 (예: "2026.11.28 · 코엑스")
    "ending_text": "",      # 엔딩 카드 문구 (예: "See you next year")
    "logo": "",             # 엔딩 로고 이미지 경로 (job 폴더 기준)
    "style": "sketch",      # styles/<name>.yaml
    "duration": 90,         # 목표 길이(초). 음악이 있으면 프레이즈 경계에 맞춰 조정
    "aspect": "16:9",       # 16:9 | 9:16 | 1:1 | 4:5
    "fps": "auto",          # auto = 소스 다수 fps에 맞춤 (24/25/29.97/30). 60fps 소스는 30 타임라인 + 슬로모션 활용
    "music": "",            # music/ 아래 파일명
    "must_include": [],     # 반드시 넣을 클립 ID 또는 [clip, start, end]
    "exclude": [],          # 쓰지 말 클립 ID
    "unique": False,        # True = 겹침 없이 (클립당 1회, 같은 순간·유사 장면 그룹당 1회)
    "notes": "",            # 고객 요청 메모
}


class Job:
    def __init__(self, name: str, root: Path | None = None):
        if not re.fullmatch(r"[\w.\-가-힣 ]+", name):
            raise ValueError(f"잘못된 작업 이름: {name!r}")
        self.name = name
        self.dir = (root or JOBS_ROOT) / name

    # folders -------------------------------------------------------------
    @property
    def source(self) -> Path: return self.dir / "source"
    @property
    def proxy(self) -> Path: return self.dir / "proxy"
    @property
    def analysis(self) -> Path: return self.dir / "analysis"
    @property
    def sheets(self) -> Path: return self.dir / "sheets"
    @property
    def music_dir(self) -> Path: return self.dir / "music"
    @property
    def reference_dir(self) -> Path: return self.dir / "reference"
    @property
    def edl_dir(self) -> Path: return self.dir / "edl"
    @property
    def renders(self) -> Path: return self.dir / "renders"
    @property
    def exports(self) -> Path: return self.dir / "exports"
    @property
    def cache(self) -> Path: return self.dir / "cache"

    # files ---------------------------------------------------------------
    @property
    def catalog_path(self) -> Path: return self.dir / "catalog.json"
    @property
    def review_path(self) -> Path: return self.dir / "review.yaml"
    @property
    def brief_path(self) -> Path: return self.dir / "brief.yaml"
    @property
    def project_md(self) -> Path: return self.dir / "project.md"

    def create(self) -> "Job":
        for d in (self.source, self.proxy, self.analysis, self.sheets, self.music_dir, self.reference_dir,
                  self.edl_dir, self.renders, self.exports, self.cache):
            d.mkdir(parents=True, exist_ok=True)
        if not self.brief_path.exists():
            save_yaml(self.brief_path, dict(DEFAULT_BRIEF), header="# 작업 브리프 — 비워둔 항목은 기본값/자동으로 처리됩니다.")
        if not self.project_md.exists():
            self.project_md.write_text(
                f"# {self.name} — 편집 로그\n\n- 생성: {datetime.now():%Y-%m-%d %H:%M}\n", encoding="utf-8"
            )
        return self

    def exists(self) -> bool:
        return self.dir.exists()

    # catalog / brief -----------------------------------------------------
    def catalog(self) -> dict:
        return load_json(self.catalog_path, default={"job": self.name, "clips": {}})

    def save_catalog(self, cat: dict) -> None:
        save_json(self.catalog_path, cat)

    def brief(self) -> dict:
        b = dict(DEFAULT_BRIEF)
        b.update(load_yaml(self.brief_path, default={}) or {})
        return b

    def log(self, text: str) -> None:
        with self.project_md.open("a", encoding="utf-8") as f:
            f.write(text.rstrip() + "\n")

    # EDL versions --------------------------------------------------------
    def edl_versions(self) -> list[int]:
        out = []
        for p in self.edl_dir.glob("edl_v*.json"):
            m = re.fullmatch(r"edl_v(\d+)\.json", p.name)
            if m:
                out.append(int(m.group(1)))
        return sorted(out)

    def edl_path(self, version: int) -> Path:
        return self.edl_dir / f"edl_v{version:03d}.json"

    def latest_edl_version(self) -> int | None:
        v = self.edl_versions()
        return v[-1] if v else None


def list_jobs() -> list[str]:
    if not JOBS_ROOT.exists():
        return []
    return sorted(p.name for p in JOBS_ROOT.iterdir() if p.is_dir())
