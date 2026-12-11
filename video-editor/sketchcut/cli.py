"""Command line: python -m sketchcut <command> ...

전형적인 흐름
  new      행사A                                  # 작업 폴더 생성
  ingest   행사A --drive "<Drive 폴더 링크>"       # 다운로드 → 인벤토리 → 프록시
  analyze  행사A                                  # 품질/움직임/소리 분석 + 리뷰 페이지 + review.yaml 템플릿
  (Claude가 sheets/review/page_*.jpg 를 보고 review.yaml 작성)
  assemble 행사A --style sketch --duration 90     # 초안 EDL v001
  render   행사A                                  # 초안 영상 (번호 번인)
  revise   행사A "swap #3 #5; remove S09; resnap" --note "고객 피드백 원문" --render
  reference 행사A ref.mp4 --name 레퍼1            # 레퍼런스 스타일 프로파일
  assemble 행사A --ref 레퍼1                      # 레퍼런스 스타일로 재구성
  upscale  행사A source/chat/photo.webp           # 저화질 사진 ×4 (Real-ESRGAN, CPU) → source/enhanced/
  upscale  행사A C114 --long-edge 2592             # 사진 클립을 업스케일본으로 교체(같은 움직임, 같은 ID)
  render   행사A --final ; export 행사A --media-root "D:/행사A/원본"
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .util import load_yaml, log, tc
from .workspace import Job, list_jobs


def _job(name: str, must_exist: bool = True) -> Job:
    j = Job(name)
    if must_exist and not j.exists():
        sys.exit(f"작업 '{name}' 이 없습니다. 먼저: python -m sketchcut new {name}")
    return j


def cmd_new(a):
    j = Job(a.job).create()
    log(f"작업 생성: {j.dir}")


def cmd_ingest(a):
    from .ingest import download_drive, import_local, inventory, make_proxies

    j = Job(a.job).create()
    if a.drive:
        for url in a.drive:
            got = download_drive(url, j.source)
            log(f"다운로드 {len(got)}개")
    if a.local:
        got = import_local(j, Path(a.local), link=not a.copy)
        log(f"가져오기 {len(got)}개")
    inventory(j)
    if not a.no_proxy:
        make_proxies(j, workers=a.workers)


def cmd_analyze(a):
    from .analyze import analyze_job
    from .review import review_template
    from .sheets import overview, review_pages

    j = _job(a.job)
    analyze_job(j, workers=a.workers, force=a.force)
    review_template(j)
    pages = review_pages(j)
    ov = overview(j)
    cat = j.catalog()
    verdicts = {}
    for c in cat["clips"].values():
        v = c.get("qc", {}).get("verdict", "?")
        verdicts[v] = verdicts.get(v, 0) + 1
    print(json.dumps({"clips": len(cat["clips"]), "verdicts": verdicts,
                      "review_pages": [str(p.relative_to(j.dir)) for p in pages],
                      "overview": str(ov.relative_to(j.dir))}, ensure_ascii=False, indent=2))


def cmd_pages(a):
    from .sheets import review_pages

    j = _job(a.job)
    only = [x.strip().upper() for x in a.clips.split(",")] if a.clips else None
    for p in review_pages(j, per_page=a.per_page, only=only):
        print(p)


def cmd_drill(a):
    from .sheets import range_strip

    j = _job(a.job)
    print(range_strip(j, a.clip.upper(), a.start, a.end, n=a.n))


def cmd_review(a):
    from .review import unreviewed, update_review

    j = _job(a.job)
    if a.set:
        s = a.set.strip()
        upd = json.loads(s) if s.startswith("{") else load_yaml(Path(s))
        update_review(j, upd)
        log(f"review.yaml 갱신: {len(upd)}개 클립")
    left = unreviewed(j)
    print(json.dumps({"unreviewed": left, "count": len(left)}, ensure_ascii=False))


def cmd_music(a):
    from .music import analyze_music, make_temp_music

    j = _job(a.job)
    if a.temp:
        p = make_temp_music(j.music_dir / f"_temp_guide_{int(a.bpm)}bpm_{int(a.dur)}s.wav", bpm=a.bpm, duration=a.dur)
        print(p)
        return
    files = [j.music_dir / a.file] if a.file else sorted(p for p in j.music_dir.iterdir() if p.suffix.lower() in
                                                          (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"))
    for f in files:
        m = analyze_music(f, cache=j.music_dir / f"{f.stem}.beats.json", force=a.force)
        secs = ", ".join(f"{tc(s['start'])}-{tc(s['end'])} {s['level']}" for s in m["sections"])
        print(f"{f.name}: {m['tempo']} BPM, {tc(m['duration'])}, 클라이맥스 {tc(m['climax'])}\n  섹션: {secs}")


def cmd_assemble(a):
    from .assemble import assemble, describe

    j = _job(a.job)
    v = assemble(j, style_name=a.style, duration=a.duration, music=a.music, ref=a.ref, seed=a.seed,
                 aspect=a.aspect, temp_music=not a.no_temp_music)
    print(describe(j, v))


def cmd_render(a):
    from .render import render

    j = _job(a.job)
    out = render(j, version=a.version, draft=not a.final, vertical_fill=a.vertical_fill, keep_cache=a.keep_cache,
                 until=a.until)
    print(out)


def cmd_revise(a):
    from .edl import apply_ops, load, parse_ops, save_version, summary, validate

    j = _job(a.job)
    edl = load(j, a.version)
    ops = parse_ops(a.ops) if not Path(a.ops).exists() else json.loads(Path(a.ops).read_text(encoding="utf-8"))
    new, changes = apply_ops(edl, ops, j.catalog())
    errs = validate(new, j.catalog())
    if errs:
        sys.exit("수정 실패:\n" + "\n".join(errs))
    if a.note:
        changes.insert(0, f"피드백: {a.note}")
    v = save_version(j, new, changes, parent=edl["version"])
    print(f"v{edl['version']:03d} → v{v:03d}\n" + "\n".join(f"- {c}" for c in changes))
    print(summary(load(j, v)))
    if a.render:
        from .render import render
        print(render(j, version=v, draft=True))


def cmd_export(a):
    from .edl import load
    from .export import export_all

    j = _job(a.job)
    edl = load(j, a.version)
    for p in export_all(j, edl, media_root=a.media_root, formats=a.formats.split(",") if a.formats else None):
        print(p)


def cmd_reference(a):
    from .reference import analyze_reference

    j = _job(a.job)
    print(analyze_reference(j, a.src, name=a.name, base_style=a.base_style))


def cmd_upscale(a):
    from .upscale import enhance_photo_clip, upscale_file

    j = _job(a.job)
    if a.src.upper().startswith("C") and a.src[1:].isdigit():  # a photo clip id: upscale + swap the clip in place
        print(enhance_photo_clip(j, a.src.upper(), long_edge=a.long_edge, model=a.model, ai=not a.no_ai))
        return
    src = Path(a.src)
    dst = j.dir / "source" / "enhanced" / f"{src.stem}_x4.png"
    log(f"업스케일 ({a.model}) {src.name} → {dst.relative_to(j.dir)}")
    print(upscale_file(j.dir / src, dst, a.model))


def cmd_show(a):
    from .edl import load, summary

    j = _job(a.job)
    edl = load(j, a.version)
    print(f"v{edl['version']:03d} {edl.get('style_label')} {tc(edl['duration'])} — {edl.get('changes')}")
    print(summary(edl))


def cmd_status(a):
    if not a.job:
        for n in list_jobs():
            print(n)
        return
    j = _job(a.job)
    cat = j.catalog()
    from .review import unreviewed

    clips = cat.get("clips", {})
    verdicts = {}
    for c in clips.values():
        v = c.get("qc", {}).get("verdict", "미분석")
        verdicts[v] = verdicts.get(v, 0) + 1
    renders = sorted(p.name for p in j.renders.glob("*.mp4"))
    print(json.dumps({
        "job": j.name, "clips": len(clips), "total_min": round(sum(c["duration"] for c in clips.values()) / 60, 1),
        "verdicts": verdicts, "unreviewed": len(unreviewed(j)) if j.review_path.exists() else None,
        "edl_versions": j.edl_versions(), "renders": renders,
        "music": sorted(p.name for p in j.music_dir.glob("*") if not p.name.endswith(".json")),
        "brief": j.brief(),
    }, ensure_ascii=False, indent=2))


def main(argv=None):
    p = argparse.ArgumentParser(prog="sketchcut", description="스케치영상 자동 편집 파이프라인")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("new"); s.add_argument("job"); s.set_defaults(f=cmd_new)
    s = sub.add_parser("ingest"); s.add_argument("job"); s.add_argument("--drive", action="append")
    s.add_argument("--local"); s.add_argument("--copy", action="store_true"); s.add_argument("--no-proxy", action="store_true")
    s.add_argument("--workers", type=int, default=2); s.set_defaults(f=cmd_ingest)
    s = sub.add_parser("analyze"); s.add_argument("job"); s.add_argument("--force", action="store_true")
    s.add_argument("--workers", type=int, default=3); s.set_defaults(f=cmd_analyze)
    s = sub.add_parser("pages"); s.add_argument("job"); s.add_argument("--clips"); s.add_argument("--per-page", type=int, default=8)
    s.set_defaults(f=cmd_pages)
    s = sub.add_parser("drill"); s.add_argument("job"); s.add_argument("clip"); s.add_argument("start", type=float)
    s.add_argument("end", type=float); s.add_argument("--n", type=int, default=8); s.set_defaults(f=cmd_drill)
    s = sub.add_parser("review"); s.add_argument("job"); s.add_argument("--set", help="YAML 파일 또는 JSON 문자열")
    s.set_defaults(f=cmd_review)
    s = sub.add_parser("music"); s.add_argument("job"); s.add_argument("file", nargs="?")
    s.add_argument("--temp", action="store_true"); s.add_argument("--bpm", type=float, default=116)
    s.add_argument("--dur", type=float, default=90); s.add_argument("--force", action="store_true"); s.set_defaults(f=cmd_music)
    s = sub.add_parser("assemble"); s.add_argument("job"); s.add_argument("--style"); s.add_argument("--duration", type=float)
    s.add_argument("--music"); s.add_argument("--ref"); s.add_argument("--seed", type=int); s.add_argument("--aspect")
    s.add_argument("--no-temp-music", action="store_true"); s.set_defaults(f=cmd_assemble)
    s = sub.add_parser("render"); s.add_argument("job"); s.add_argument("--version", type=int)
    s.add_argument("--final", action="store_true"); s.add_argument("--vertical-fill", default="blur", choices=["blur", "crop"])
    s.add_argument("--keep-cache", action="store_true"); s.add_argument("--until", help="이 샷 ID까지만 미리보기 렌더")
    s.set_defaults(f=cmd_render)
    s = sub.add_parser("revise"); s.add_argument("job"); s.add_argument("ops", help="수정 명령 문자열 또는 ops JSON 파일")
    s.add_argument("--version", type=int); s.add_argument("--note"); s.add_argument("--render", action="store_true")
    s.set_defaults(f=cmd_revise)
    s = sub.add_parser("export"); s.add_argument("job"); s.add_argument("--version", type=int)
    s.add_argument("--media-root"); s.add_argument("--formats"); s.set_defaults(f=cmd_export)
    s = sub.add_parser("reference"); s.add_argument("job"); s.add_argument("src"); s.add_argument("--name")
    s.add_argument("--base-style", default="sketch"); s.set_defaults(f=cmd_reference)
    s = sub.add_parser("upscale"); s.add_argument("job"); s.add_argument("src", help="작업 폴더 기준 사진 경로, 또는 사진 클립 ID(C114)")
    s.add_argument("--model", default="general", choices=["general", "x4plus"])
    s.add_argument("--long-edge", type=int, default=1920, help="클립 ID일 때: 새 켄번스 클립 긴 변(편집에서 크롭해 쓰면 키움)")
    s.add_argument("--no-ai", action="store_true", help="클립 ID일 때: AI 없이 원본에서 더 크게만 재생성")
    s.set_defaults(f=cmd_upscale)
    s = sub.add_parser("show"); s.add_argument("job"); s.add_argument("--version", type=int); s.set_defaults(f=cmd_show)
    s = sub.add_parser("status"); s.add_argument("job", nargs="?"); s.set_defaults(f=cmd_status)

    a = p.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    main()
