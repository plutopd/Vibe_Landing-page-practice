"""Portal zoom-through ("next shot inside the mouth"): shot B already plays small inside a hole of shot A
(an open mouth, a finger frame, the sun...), then the camera dives into the hole until B fills the frame.

Works on the per-unit segments (before titles/letterbox are burned in), so overlays stay still.
EDL: on the outgoing item A
    "portal_out": {"x": .45, "y": .62, "size": .03, "shape": "ellipse"|"rect", "pre": .3, "dur": .5}
x/y = hole centre, size = hole width as a fraction of the frame width (the hole is 16:9 so B fits it exactly),
pre = seconds at the end of A with B visible in the hole, dur = seconds at the start of B for the dive.
"""
from __future__ import annotations

import math
import subprocess
from pathlib import Path

import cv2
import numpy as np

from .util import log

SUB = 12  # sub-frames per frame during the dive → smooth motion blur (the slow pre-roll uses 3)


def _read(path: Path) -> list[np.ndarray]:
    cap = cv2.VideoCapture(str(path))
    out = []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        out.append(f)
    cap.release()
    return out


def _write(frames: list[np.ndarray], src: Path, fps: float, draft: bool) -> None:
    """Re-encode the segment's video with these frames, keeping its audio as is."""
    H, W = frames[0].shape[:2]
    tmp = src.with_suffix(".portal.mkv")
    crf = "20" if draft else "15"
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
                          "-r", f"{fps:.6f}", "-i", "-", "-i", str(src), "-map", "0:v", "-map", "1:a", "-c:v", "libx264",
                          "-preset", "veryfast" if draft else "medium", "-crf", crf, "-pix_fmt", "yuv420p",
                          "-g", str(int(round(fps * 2))), "-c:a", "copy", str(tmp)], stdin=subprocess.PIPE)
    for f in frames:
        p.stdin.write(f.tobytes())
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError(f"portal re-encode failed: {src}")
    tmp.replace(src)


def _hole_mask(W: int, H: int, cx: float, cy: float, rx: float, ry: float, shape: str) -> np.ndarray:
    ys, xs = np.ogrid[:H, :W]
    dx, dy = (xs - cx) / max(rx, 1e-3), (ys - cy) / max(ry, 1e-3)
    if shape == "rect":
        d = np.maximum(np.abs(dx), np.abs(dy))
    else:
        d = np.sqrt(dx * dx + dy * dy)
    feather = 1.5 / max(min(rx, ry), 1.0)  # ~1.5px soft edge
    return np.clip((1.0 - d) / feather, 0.0, 1.0).astype(np.float32)


def _place_b(B: np.ndarray, W: int, H: int, cx: float, cy: float, s: float) -> np.ndarray:
    """B scaled by s (relative to full frame) and centred at (cx, cy) on a W×H canvas."""
    if s >= 0.999:
        M = np.float32([[s, 0, cx - s * W / 2], [0, s, cy - s * H / 2]])
        return cv2.warpAffine(B, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
    w, h = max(2, int(round(W * s))), max(2, int(round(H * s)))
    small = cv2.resize(B, (w, h), interpolation=cv2.INTER_AREA)
    M = np.float32([[1, 0, cx - w / 2], [0, 1, cy - h / 2]])
    return cv2.warpAffine(small, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)


def _vignette_map(W: int, H: int, vf: str | None) -> np.ndarray | None:
    """Gain map of the grade's vignette, so B can be shown un-vignetted while it is small inside the hole
    (otherwise its dark edges draw a ring around the hole)."""
    if not vf:
        return None
    o = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=c=0xC0C0C0:s={W}x{H}", "-vf", vf,
                        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True).stdout
    if len(o) != W * H:
        return None
    return np.clip(np.frombuffer(o, np.uint8).reshape(H, W).astype(np.float32) / 192.0, 0.2, 1.0)


def _frame(A: np.ndarray, B: np.ndarray, spec: dict, s: float, vmap: np.ndarray | None = None) -> np.ndarray:
    """Composite at window progress s ∈ [0, 1]."""
    H, W = A.shape[:2]
    hs = float(spec["size"])
    z_end = 1.0 / hs
    g = s ** 2.6                                  # slow push → violent dive
    z = math.exp(math.log(z_end) * g)
    px, py = float(spec["x"]) * W, float(spec["y"]) * H
    m = (1 - 1 / z) / (1 - 1 / z_end)             # hole centre travels to screen centre as we dive
    cx, cy = px + (W / 2 - px) * m, py + (H / 2 - py) * m
    MA = np.float32([[z, 0, cx - px * z], [0, z, cy - py * z]])
    a = cv2.warpAffine(A, MA, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
    sb = hs * z
    if vmap is not None and sb < 1:  # small B: undo its vignette; full-size B keeps the normal grade
        w = min(1.0, max(0.0, (sb - 0.75) / 0.25)) ** 2
        B = np.clip(B.astype(np.float32) / vmap[..., None] * (1 - w) + B.astype(np.float32) * w, 0, 255).astype(np.uint8)
    b = _place_b(B, W, H, cx, cy, sb)
    rx, ry = sb * W / 2, sb * H / 2
    mask = _hole_mask(W, H, cx, cy, rx, ry, spec.get("shape", "ellipse"))
    fade = min(1.0, max(0.0, (g - 0.82) / 0.18))  # last corners of A dissolve into B
    if fade > 0:
        mask = 1 - (1 - mask) * (1 - fade)
    mask = mask[..., None]
    return (a.astype(np.float32) * (1 - mask) + b.astype(np.float32) * mask)


def apply(seg_a: Path, seg_b: Path, spec: dict, fps: float, draft: bool, vignette: str | None = None) -> None:
    fa, fb = _read(seg_a), _read(seg_b)
    vmap = _vignette_map(fa[0].shape[1], fa[0].shape[0], vignette)
    n_pre = max(1, int(round(float(spec.get("pre", 0.3)) * fps)))
    n_post = max(2, int(round(float(spec.get("dur", 0.5)) * fps)))
    n_pre, n_post = min(n_pre, len(fa) - 1), min(n_post, len(fb) - 1)
    N = n_pre + n_post
    a_last = fa[-1]
    for k in range(N):
        acc = None
        sub = 3 if k < n_pre else SUB
        for j in range(sub):
            s = (k + (j + 0.5) / sub) / N - 0.5 / N  # centre sub-samples on the frame time
            s = min(1.0, max(0.0, s))
            if k < n_pre:
                A, B = fa[len(fa) - n_pre + k], fb[0]
            else:
                A, B = a_last, fb[k - n_pre]
            f = _frame(A, B, spec, s, vmap)
            acc = f if acc is None else acc + f
        out = np.clip(acc / sub + 0.5, 0, 255).astype(np.uint8)
        if k < n_pre:
            fa[len(fa) - n_pre + k] = out
        else:
            fb[k - n_pre] = out
    _write(fa, seg_a, fps, draft)
    _write(fb, seg_b, fps, draft)
    log(f"포털 줌스루: {seg_a.name} → {seg_b.name} ({N} frames)")
