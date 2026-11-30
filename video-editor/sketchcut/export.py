"""Exports for finishing in a real NLE + visual storyboard.

- exports/vNNN.otio           : OpenTimelineIO (DaVinci Resolve 18.5+ 가져오기 지원)
- exports/vNNN_premiere.xml   : FCP7 XML → Premiere Pro (파일 > 가져오기)
- exports/vNNN.fcpxml         : Final Cut Pro / DaVinci Resolve
- exports/vNNN.edl            : CMX3600 (범용, 영상 1트랙)
- exports/vNNN.md             : 컷 리스트 표
- renders/<render>_board.jpg  : 실제 렌더에서 뽑은 컷별 스토리보드 (#번호·ID·타임코드)

소스 경로: 기본은 이 서버의 경로라 NLE에서 '미디어 다시 연결'이 필요합니다.
--media-root "D:/행사/원본" 처럼 사용자 PC의 원본 폴더를 주면 그 경로로 써서 바로 열립니다.
"""

from __future__ import annotations

import math
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from PIL import Image, ImageDraw

from .sheets import grab_frame
from .util import log, pil_font, tc
from .workspace import Job

ACT_COLORS = {"hook": "RED", "tease": "RED", "venue": "CYAN", "arrival": "CYAN", "opening": "RED",
              "program": "GREEN", "build": "GREEN", "peak": "ORANGE", "climax": "ORANGE",
              "outro": "PURPLE", "closing": "PURPLE", "title": "PURPLE"}


def _url(path: str) -> str:
    p = path.replace("\\", "/")
    if len(p) > 1 and p[1] == ":":  # Windows drive
        return "file:///" + quote(p, safe=":/")
    return "file://" + quote(p, safe="/")


def to_otio(job: Job, edl: dict, media_root: str | None = None):
    import opentimelineio as otio

    cat = job.catalog()
    fps = float(edl["output"]["fps"])
    RT, TR = otio.opentime.RationalTime, otio.opentime.TimeRange
    tl = otio.schema.Timeline(name=f"{job.name}_v{edl['version']:03d}")
    tl.global_start_time = RT(0, fps)
    v1 = otio.schema.Track(name="V1", kind=otio.schema.TrackKind.Video)
    a1 = otio.schema.Track(name="A1 현장음", kind=otio.schema.TrackKind.Audio)
    a2 = otio.schema.Track(name="A2 음악", kind=otio.schema.TrackKind.Audio)

    def media_ref(cid):
        c = cat["clips"][cid]
        if media_root:
            rel = Path(c["file"]).relative_to("source") if c["file"].startswith("source") else Path(c["name"])
            path = str(PurePosixPath(media_root.replace("\\", "/")) / PurePosixPath(*rel.parts))
        else:
            path = str((job.dir / c["file"]).resolve())
        sfps = float(c.get("fps") or fps)
        return otio.schema.ExternalReference(
            target_url=_url(path),
            available_range=TR(RT(0, sfps), RT(round(c["duration"] * sfps), sfps)),
        ), sfps

    items = edl["items"]
    for i, it in enumerate(items):
        tr_in = it.get("transition_in") or {}
        if i > 0 and tr_in.get("type") == "dissolve":
            d = float(tr_in.get("dur", 0.5))
            for trk in (v1, a1):
                trk.append(otio.schema.Transition(
                    transition_type=otio.schema.TransitionTypes.SMPTE_Dissolve,
                    in_offset=RT(round(d / 2 * fps), fps), out_offset=RT(round(d / 2 * fps), fps)))
        n_frames = int(round(it["rec_out"] * fps)) - int(round(it["rec_in"] * fps))
        for trk in (v1, a1):
            ref, sfps = media_ref(it["clip"])
            sp = float(it.get("speed", 1.0) or 1.0)
            # timeline length in source frames at 100% (speed is noted in a marker + time warp)
            src_frames = round(n_frames / fps * sfps)
            clip = otio.schema.Clip(
                name=f"{it['id']} {cat['clips'][it['clip']]['name']}",
                media_reference=ref,
                source_range=TR(RT(round(it["src_in"] * sfps), sfps), RT(src_frames, sfps)),
            )
            if trk is v1:
                note = it.get("reason", "")
                if sp != 1.0:
                    clip.effects.append(otio.schema.LinearTimeWarp(time_scalar=sp))
                    note += f" | 속도 ×{sp:g} 적용 필요"
                fd = []
                if (it.get("transition_in") or {}).get("type") in ("fade_black", "dip_white"):
                    fd.append(f"IN {it['transition_in']['type']} {it['transition_in']['dur']}s")
                if (it.get("transition_out") or {}).get("type") in ("fade_black", "dip_white"):
                    fd.append(f"OUT {it['transition_out']['type']} {it['transition_out']['dur']}s")
                if fd:
                    note += " | " + ", ".join(fd)
                clip.markers.append(otio.schema.Marker(
                    name=f"#{it['n']:02d} {it['id']} {it.get('act', '')}",
                    marked_range=TR(RT(round(it["src_in"] * sfps), sfps), RT(1, sfps)),
                    color=ACT_COLORS.get(it.get("act", ""), "YELLOW"),
                    metadata={"sketchcut": {"note": note}},
                ))
                clip.metadata["sketchcut"] = {"id": it["id"], "act": it.get("act"), "reason": it.get("reason", ""),
                                              "nat_db": it.get("nat_db"), "speed": sp}
            trk.append(clip)
    mus = edl.get("music")
    if mus:
        from .util import probe

        mpath = str((job.dir / mus["file"]).resolve()) if not media_root else \
            str(PurePosixPath(media_root.replace("\\", "/")) / Path(mus["file"]).name)
        try:
            mdur = float(probe(job.dir / mus["file"])["duration"])
        except Exception:  # noqa: BLE001
            mdur = max(b for _, b in mus["plan"]["segments"])
        for k, (a, b) in enumerate(mus["plan"]["segments"]):
            ref = otio.schema.ExternalReference(target_url=_url(mpath),
                                                available_range=TR(RT(0, fps), RT(round(mdur * fps), fps)))
            a2.append(otio.schema.Clip(name=f"BGM part{k + 1}" + (" (임시)" if mus.get("temp") else ""),
                                       media_reference=ref,
                                       source_range=TR(RT(round(a * fps), fps), RT(round((b - a) * fps), fps))))
    for t in edl.get("titles", []):
        v1.markers.append(otio.schema.Marker(
            name=f"TITLE: {t['text']}" + (f" / {t['sub']}" if t.get("sub") else ""),
            marked_range=TR(RT(round(t["start"] * fps), fps), RT(round((t["end"] - t["start"]) * fps), fps)),
            color="BLUE"))
    tl.tracks.extend([v1, a1, a2])
    return tl


def export_all(job: Job, edl: dict, media_root: str | None = None, formats: list[str] | None = None) -> list[Path]:
    import opentimelineio as otio

    from .edl import summary

    formats = formats or ["otio", "premiere", "fcpx", "edl", "md"]
    v = edl["version"]
    job.exports.mkdir(parents=True, exist_ok=True)
    out = []
    tl = to_otio(job, edl, media_root)
    targets = {
        "otio": (job.exports / f"v{v:03d}.otio", "otio_json"),
        "premiere": (job.exports / f"v{v:03d}_premiere.xml", "fcp_xml"),
        "fcpx": (job.exports / f"v{v:03d}.fcpxml", "fcpx_xml"),
        "edl": (job.exports / f"v{v:03d}.edl", "cmx_3600"),
    }
    for f in formats:
        if f == "md":
            p = job.exports / f"v{v:03d}.md"
            p.write_text(f"# {job.name} v{v:03d} — {edl.get('style_label')}  ({tc(edl['duration'])})\n\n"
                         + summary(edl) + "\n", encoding="utf-8")
            out.append(p)
            continue
        path, adapter = targets[f]
        try:
            if f == "edl":
                vt = otio.schema.Timeline(name=tl.name)
                vt.tracks.append(tl.tracks[0].deepcopy())
                otio.adapters.write_to_file(vt, str(path), adapter_name=adapter)
            else:
                otio.adapters.write_to_file(tl, str(path), adapter_name=adapter)
            out.append(path)
        except Exception as e:  # noqa: BLE001
            log(f"  ! {f} 내보내기 실패: {e}")
    log("내보내기: " + ", ".join(p.name for p in out))
    return out


def render_board(job: Job, edl: dict, video: Path, cols: int = 6) -> Path:
    """Storyboard from the RENDERED file (what the viewer will actually see), with feedback handles."""
    items = edl["items"]
    tw = 320
    frames = []
    for it in items:
        t = (it["rec_in"] + it["rec_out"]) / 2
        fr = grab_frame(video, t, tw)
        frames.append(fr)
    th = next((f.size[1] for f in frames if f is not None), 180)
    f_id, f_small = pil_font(17), pil_font(13, "regular")
    rows = math.ceil(len(items) / cols)
    head = 44
    cell_h = th + 46
    W = cols * (tw + 6) + 6
    img = Image.new("RGB", (W, head + rows * cell_h + 6), (18, 18, 20))
    d = ImageDraw.Draw(img)
    mus = edl.get("music") or {}
    d.text((10, 10), f"{job.name} · v{edl['version']:03d} · {edl.get('style_label')} · {tc(edl['duration'])} · "
                     f"{len(items)}컷 · {mus.get('tempo', '-')} BPM" + (" (임시음악)" if mus.get("temp") else ""),
           font=f_id, fill=(235, 235, 235))
    for i, (it, fr) in enumerate(zip(items, frames)):
        r, c = divmod(i, cols)
        x, y = 6 + c * (tw + 6), head + r * cell_h
        if fr is not None:
            img.paste(fr, (x, y))
        d.text((x + 2, y + th + 3), f"#{it['n']:02d} {it['id']} · {it['clip']} · {it['dur']:.1f}s", font=f_id,
               fill=(255, 190, 60))
        tr = (it.get("transition_in") or {}).get("type", "cut")
        d.text((x + 2, y + th + 24), f"{tc(it['rec_in'])} {it.get('act', '')}" + (f" [{tr}]" if tr != "cut" else ""),
               font=f_small, fill=(160, 160, 170))
    out = video.with_name(video.stem + "_board.jpg")
    img.save(out, quality=82)
    return out
