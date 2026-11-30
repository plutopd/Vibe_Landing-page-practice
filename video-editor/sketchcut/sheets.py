"""Contact sheets — the images Claude actually looks at to judge footage.

- sheets/<clip>.jpg        : 클립 1개 상세 (최대 24프레임, 타임코드, 사용가능 구간 바, 후보구간 표시)
- sheets/review/page_NN.jpg: 리뷰 페이지 (클립 8개 × 6프레임) — 전체 훑어보기용, 토큰 효율 우선
- sheets/overview.jpg      : 클립당 대표 1프레임 그리드 — 전체 구성 파악용
"""

from __future__ import annotations

import math
import subprocess
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

from .util import load_json, log, pil_font, tc
from .workspace import Job

BG = (18, 18, 20)
FG = (235, 235, 235)
DIM = (140, 140, 150)
OK = (60, 190, 90)
BAD = (200, 60, 60)
WIN = (255, 170, 0)


def _to_pil(bgr: np.ndarray) -> Image.Image:
    return Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))


def grab_frame(path: Path, t: float, width: int = 320) -> Image.Image | None:
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-ss", f"{max(0, t):.3f}", "-i", str(path),
           "-frames:v", "1", "-vf", f"scale={width}:-2", "-f", "image2pipe", "-vcodec", "png", "-"]
    raw = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
    if not raw:
        return None
    arr = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    return _to_pil(arr) if arr is not None else None


def _usable_bar(draw: ImageDraw.ImageDraw, x0: int, y0: int, w: int, h: int, ok: list[int], dur: float,
                windows: list[dict], t_from: float = 0.0, t_to: float | None = None) -> None:
    t_to = dur if t_to is None else t_to
    span = max(1e-6, t_to - t_from)
    n = len(ok)
    for k, v in enumerate(ok):
        t = k / 4.0
        if t < t_from or t > t_to:
            continue
        xa = x0 + int((t - t_from) / span * w)
        xb = x0 + int((t + 0.25 - t_from) / span * w) + 1
        draw.rectangle([xa, y0, xb, y0 + h], fill=OK if v else BAD)
    for wdw in windows:
        xa = x0 + int((wdw["start"] - t_from) / span * w)
        xb = x0 + int((wdw["end"] - t_from) / span * w)
        draw.rectangle([xa, y0 - 3, xb, y0 - 1], fill=WIN)
    if n == 0:
        draw.rectangle([x0, y0, x0 + w, y0 + h], fill=DIM)


def clip_sheet(job: Job, cid: str, clip: dict, analysis: dict, frames: dict[int, np.ndarray]) -> Path:
    """Detailed sheet for one clip, built from frames captured during analysis."""
    out = job.sheets / f"{cid}.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    keys = sorted(frames)
    if not keys:
        return out
    tiles = [_to_pil(frames[k]) for k in keys]
    tw, th = tiles[0].size
    cols = 6 if tw >= th else 8
    rows = math.ceil(len(tiles) / cols)
    head, label_h = 56, 20
    W = cols * tw + (cols + 1) * 6
    H = head + rows * (th + label_h + 6) + 6 + 30
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    f_big, f_small = pil_font(22), pil_font(14, "regular")
    qc = analysis.get("qc", {})
    title = f"{cid}  {clip['name']}  ·  {tc(clip['duration'])}  ·  {clip.get('width')}x{clip.get('height')}@{clip.get('fps')}"
    d.text((10, 8), title, font=f_big, fill=FG)
    sub = f"QC: {qc.get('verdict')}  flags: {', '.join(qc.get('flags', [])) or '-'}  usable {int(100 * qc.get('usable_ratio', 0))}%  windows {len(analysis.get('windows', []))}"
    d.text((10, 34), sub, font=f_small, fill=DIM)
    for i, (k, tile) in enumerate(zip(keys, tiles)):
        r, c = divmod(i, cols)
        x = 6 + c * (tw + 6)
        y = head + r * (th + label_h + 6)
        img.paste(tile, (x, y))
        t = k / 4.0
        okv = analysis["series"]["ok"][k] if k < len(analysis["series"]["ok"]) else 0
        d.rectangle([x, y + th, x + tw, y + th + label_h], fill=(30, 30, 34))
        d.text((x + 4, y + th + 2), f"{cid} @{tc(t)}", font=f_small, fill=OK if okv else BAD)
    by = H - 22
    d.text((8, by - 2), "usable", font=f_small, fill=DIM)
    _usable_bar(d, 70, by, W - 80, 12, analysis["series"]["ok"], clip["duration"], analysis.get("windows", []))
    img.save(out, quality=82)
    return out


def review_pages(job: Job, per_page: int = 8, frames_per_clip: int = 6, only: list[str] | None = None) -> list[Path]:
    """Compact pages: one row per clip, N frames spread over its candidate windows (or whole clip)."""
    cat = job.catalog()
    clips = [(cid, c) for cid, c in sorted(cat["clips"].items()) if not only or cid in only]
    out_dir = job.sheets / "review"
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("page_*.jpg"):
        old.unlink()
    tw, th = 240, 135
    label_w = 230
    row_h = th + 26
    f_id, f_small = pil_font(20), pil_font(13, "regular")
    pages = []
    for p in range(math.ceil(len(clips) / per_page)):
        chunk = clips[p * per_page:(p + 1) * per_page]
        W = label_w + frames_per_clip * (tw + 4) + 8
        H = len(chunk) * row_h + 8
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)
        for r, (cid, c) in enumerate(chunk):
            y = 4 + r * row_h
            a = load_json(job.analysis / f"{cid}.json", default={}) or {}
            wins = c.get("windows", [])
            qc = c.get("qc", {})
            d.text((8, y + 2), cid, font=f_id, fill=FG)
            d.text((8, y + 28), f"{tc(c['duration'])}  {c.get('width')}x{c.get('height')}", font=f_small, fill=DIM)
            d.text((8, y + 46), f"QC {qc.get('verdict', '?')}", font=f_small, fill=OK if qc.get("verdict") == "ok" else BAD)
            d.text((8, y + 64), ", ".join(qc.get("flags", [])[:3]) or "-", font=f_small, fill=DIM)
            d.text((8, y + 82), f"best {c.get('best_score', 0):.2f}  win {len(wins)}", font=f_small, fill=DIM)
            if c.get("audio_events"):
                d.text((8, y + 100), f"소리이벤트 {len(c['audio_events'])}", font=f_small, fill=WIN)
            src = job.dir / (c.get("proxy") or c["file"])
            if wins:
                ts = []
                for wdw in sorted(wins, key=lambda w: -w.get("score", 0))[:frames_per_clip]:
                    ts.append(wdw["peak"])
                extra = frames_per_clip - len(ts)
                if extra > 0:
                    ts += [c["duration"] * (i + 0.5) / extra for i in range(extra)]
                ts = sorted(ts)[:frames_per_clip]
            else:
                ts = [c["duration"] * (i + 0.5) / frames_per_clip for i in range(frames_per_clip)]
            for k, t in enumerate(ts):
                fr = grab_frame(src, t, tw)
                x = label_w + k * (tw + 4)
                if fr is not None:
                    if fr.size[1] > th:  # vertical footage: letterbox into the tile
                        fr = fr.resize((int(fr.size[0] * th / fr.size[1]), th))
                    img.paste(fr, (x + (tw - fr.size[0]) // 2, y))
                in_win = any(w["start"] <= t <= w["end"] for w in wins)
                d.text((x + 3, y + th + 3), f"@{tc(t)}", font=f_small, fill=WIN if in_win else DIM)
            if a.get("series"):
                _usable_bar(d, label_w, y + th + 20, frames_per_clip * (tw + 4) - 4, 3, a["series"]["ok"], c["duration"], [])
        out = out_dir / f"page_{p + 1:02d}.jpg"
        img.save(out, quality=80)
        pages.append(out)
    log(f"리뷰 페이지 {len(pages)}장 → {out_dir}")
    return pages


def overview(job: Job, cols: int = 8) -> Path:
    cat = job.catalog()
    clips = sorted(cat["clips"].items())
    tw, th = 200, 112
    f_small = pil_font(13, "regular")
    rows = math.ceil(len(clips) / cols)
    img = Image.new("RGB", (cols * (tw + 4) + 4, rows * (th + 22) + 4), BG)
    d = ImageDraw.Draw(img)
    for i, (cid, c) in enumerate(clips):
        r, k = divmod(i, cols)
        x, y = 4 + k * (tw + 4), 4 + r * (th + 22)
        wins = c.get("windows", [])
        t = max(wins, key=lambda w: w.get("score", 0))["peak"] if wins else c["duration"] / 2
        fr = grab_frame(job.dir / (c.get("proxy") or c["file"]), t, tw)
        if fr is not None:
            if fr.size[1] > th:
                fr = fr.resize((int(fr.size[0] * th / fr.size[1]), th))
            img.paste(fr, (x + (tw - fr.size[0]) // 2, y))
        col = OK if c.get("qc", {}).get("verdict") == "ok" else BAD
        d.text((x + 2, y + th + 3), f"{cid} {tc(c['duration'])} {c.get('best_score', 0):.2f}", font=f_small, fill=col)
    out = job.sheets / "overview.jpg"
    img.save(out, quality=80)
    return out


def range_strip(job: Job, cid: str, start: float, end: float, n: int = 8, width: int = 240) -> Path:
    """On-demand drill-down: N frames across [start, end] of one clip (for picking exact in/out)."""
    cat = job.catalog()
    c = cat["clips"][cid]
    src = job.dir / (c.get("proxy") or c["file"])
    ts = [start + (end - start) * i / max(1, n - 1) for i in range(n)]
    frames = [grab_frame(src, t, width) for t in ts]
    frames = [f for f in frames if f is not None]
    if not frames:
        raise RuntimeError("프레임 추출 실패")
    fw, fh = frames[0].size
    f_small = pil_font(13, "regular")
    img = Image.new("RGB", (len(frames) * (fw + 4) + 4, fh + 24), BG)
    d = ImageDraw.Draw(img)
    for i, (t, fr) in enumerate(zip(ts, frames)):
        img.paste(fr, (4 + i * (fw + 4), 4))
        d.text((6 + i * (fw + 4), fh + 6), f"{cid} @{t:.2f}s", font=f_small, fill=FG)
    out = job.sheets / "drill" / f"{cid}_{start:.1f}-{end:.1f}.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, quality=85)
    return out
