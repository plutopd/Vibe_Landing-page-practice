"""Photo-chain ending: nested rectangles + stepped pull-back ("Last shot edit ref").

Measured on the reference (two Instagram reels, every step template-matched):
- the outgoing photo turns into a plain rectangle (no border, no shadow) inside the next photo,
  and the camera pulls back about a fixed anchor until the whole next photo is in view
  (reel 2: the anchor stays constant to ±0.01 across steps). The small rectangle stays where
  it landed, so photos nest inside each other (Droste);
- motion is posterized: a new image every 0.15–0.23 s (stop-motion), identical frames between;
- rectangle size per step in one chapter: .80 .65 .48 .36 .28 .24 .20 .18
  = s_end ** E with E = .13 .25 .43 .60 .74 .83 .94 1 (log-linear, easing out);
- final rectangle 16–18 % of the frame, parked on empty sky/ground at alternating corners.

Spec (stored on the EDL item as "chain"):
    photos: [{"src": job-relative path, "box": [x0, y0, x1]}]  16:9 crop (height follows width)
    rects:  [[x, y], ...]   final top-left of the shrunken previous frame, one per chapter
    s_end, lead (first photo hold), step (seconds per step), total (clip length), ease (optional)
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import cv2
import numpy as np

EASE = (0.13, 0.25, 0.43, 0.60, 0.74, 0.83, 0.94, 1.0)


def _resize(img: np.ndarray, w: int, h: int) -> np.ndarray:
    ih, iw = img.shape[:2]
    interp = cv2.INTER_AREA if (w <= iw and h <= ih) else cv2.INTER_CUBIC
    return cv2.resize(img, (w, h), interpolation=interp)


def _plate(job_dir: Path, p: dict) -> np.ndarray:
    """16:9 crop of a photo at full source resolution (RGB uint8)."""
    from .photos import _open

    a = np.asarray(_open(job_dir / p["src"]))
    h, w = a.shape[:2]
    x0, y0, x1 = p["box"]
    cw = (x1 - x0) * w
    ch = cw * 9 / 16
    px0 = int(round(x0 * w))
    py0 = int(round(min(max(0.0, y0 * h), h - ch)))
    return np.ascontiguousarray(a[py0:py0 + int(round(ch)), px0:px0 + int(round(cw))])


def _window(plate: np.ndarray, A: tuple[float, float], w: float, W: int, H: int) -> np.ndarray:
    """View of `plate` with window size w (1 = whole photo), zoomed about anchor A."""
    ph, pw = plate.shape[:2]
    ww, wh = w * pw, w * ph
    x0, y0 = A[0] * (pw - ww), A[1] * (ph - wh)
    X0, Y0 = int(round(x0)), int(round(y0))
    X1, Y1 = min(pw, int(round(x0 + ww))), min(ph, int(round(y0 + wh)))
    return _resize(plate[Y0:Y1, X0:X1], W, H)


def frames(job_dir: Path, spec: dict, W: int = 1920, H: int = 1080):
    """Distinct stop-motion images as [(start_time, RGB image)]."""
    s_end = float(spec.get("s_end", 0.18))
    ease = spec.get("ease") or EASE
    step = float(spec["step"])
    plates = [_plate(job_dir, p) for p in spec["photos"]]
    G = _window(plates[0], (0.5, 0.5), 1.0, W, H)
    out = [(0.0, G)]
    t = float(spec["lead"])
    for c in range(1, len(plates)):
        rx, ry = spec["rects"][c - 1]
        A = (rx / (1 - s_end), ry / (1 - s_end))  # zoom centre that parks the rect at (rx, ry)
        for k, e in enumerate(ease):
            w = s_end ** (1 - e)                  # window of the new photo (pull-back)
            s = s_end / w                         # size of the previous frame on screen
            img = _window(plates[c], A, w, W, H)
            sw, sh = max(2, int(round(s * W))), max(2, int(round(s * H)))
            x, y = int(round(A[0] * (1 - s) * W)), int(round(A[1] * (1 - s) * H))
            img[y:y + sh, x:x + sw] = _resize(G, sw, sh)[: H - y, : W - x]
            out.append((t + k * step, img))
        G = out[-1][1]
        t += len(ease) * step
    return out


def render(job_dir: Path, spec: dict, out_path: Path, W: int = 1920, H: int = 1080,
           fps: float = 30000 / 1001) -> Path:
    imgs = frames(job_dir, spec, W, H)
    n = int(round(float(spec["total"]) * fps))
    tmp = out_path.with_suffix(".tmp.mp4")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{W}x{H}", "-r", f"{fps:.6f}", "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", "14",
           "-pix_fmt", "yuv420p", "-g", "30", "-movflags", "+faststart", str(tmp)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    k = 0
    for i in range(n):
        ti = (i + 0.5) / fps  # a step starts on the frame nearest its time
        while k + 1 < len(imgs) and imgs[k + 1][0] <= ti:
            k += 1
        proc.stdin.write(imgs[k][1].tobytes())
    proc.stdin.close()
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError("photo chain render failed")
    tmp.replace(out_path)
    return out_path


def add_chain_clip(job, spec: dict, name: str = "chain_end", cid: str | None = None) -> str:
    """Render the chain to photo_clips/<name>.mp4 and register (or refresh) it as a clip."""
    from .ingest import probe

    out = job.dir / "photo_clips" / f"{name}.mp4"
    out.parent.mkdir(exist_ok=True)
    render(job.dir, spec, out)
    cat = job.catalog()
    clips = cat["clips"]
    if cid is None:
        cid = next((k for k, c in clips.items() if c.get("orig") == f"chain:{name}"), None)
    if cid is None:
        cid = f"C{max([int(c[1:]) for c in clips] + [0]) + 1:03d}"
    info = probe(out)
    clips[cid] = {"file": str(out.relative_to(job.dir)), "name": f"{name}.mp4", "duration": round(info["duration"], 3),
                  "fps": info["fps"], "width": info["width"], "height": info["height"], "rotation": 0,
                  "vcodec": "h264", "hdr": False, "color_transfer": "", "bit_depth": 8, "has_audio": False,
                  "created": "", "device": "photo", "photo": True, "orig": f"chain:{name}",
                  "proxy": str(out.relative_to(job.dir)), "order": len(clips)}
    job.save_catalog(cat)
    return cid
