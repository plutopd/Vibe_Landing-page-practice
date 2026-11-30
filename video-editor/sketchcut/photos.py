"""Still photos → short Ken Burns clips, so photos can be cut like footage.

- EXIF 회전 보정, HEIC(아이폰) 지원(pillow-heif)
- 서브픽셀 어파인 변환으로 프레임마다 렌더 → ffmpeg 정수 크롭의 '떨림' 없음
- 은은한 움직임(줌 1.00↔1.07 + 약한 패닝), 사진마다 방향을 바꿔 단조로움 방지
"""

from __future__ import annotations

import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

PHOTO_EXTS = {".jpg", ".jpeg", ".heic", ".heif", ".webp"}
DEFAULT_TZ = timezone(timedelta(hours=9))  # EXIF without offset → assume KST


def _open(path: Path) -> Image.Image:
    if path.suffix.lower() in (".heic", ".heif"):
        import pillow_heif

        pillow_heif.register_heif_opener()
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)
    return im.convert("RGB")


def exif_datetime(path: Path) -> str | None:
    """DateTimeOriginal (+OffsetTimeOriginal) as ISO8601 UTC."""
    try:
        if path.suffix.lower() in (".heic", ".heif"):
            import pillow_heif

            pillow_heif.register_heif_opener()
        im = Image.open(path)
        ex = im.getexif()
        sub = ex.get_ifd(0x8769) if ex else {}
        dt = sub.get(36867) or ex.get(306)  # DateTimeOriginal / DateTime
        off = sub.get(36881)                # OffsetTimeOriginal "+09:00"
        if not dt:
            return None
        d = datetime.strptime(str(dt).strip(), "%Y:%m:%d %H:%M:%S")
        tz = DEFAULT_TZ
        if off and len(str(off)) >= 6:
            sign = 1 if str(off)[0] == "+" else -1
            hh, mm = int(str(off)[1:3]), int(str(off)[4:6])
            tz = timezone(sign * timedelta(hours=hh, minutes=mm))
        return d.replace(tzinfo=tz).astimezone(timezone.utc).isoformat()
    except Exception:  # noqa: BLE001
        return None


def photo_to_clip(src: Path, out: Path, index: int, duration: float = 5.0, fps: float = 30.0,
                  long_edge: int = 1920) -> dict:
    im = _open(src)
    w, h = im.size
    k = long_edge / max(w, h)
    W, H = int(round(w * k / 2)) * 2, int(round(h * k / 2)) * 2
    # work image slightly larger than output so zoom/pan never shows edges
    import cv2

    base_im = im.resize((int(W * 1.12), int(H * 1.12)), Image.LANCZOS)
    bw, bh = base_im.size
    base = np.asarray(base_im, dtype=np.uint8)
    mode = index % 4  # 0 push-in, 1 pull-out, 2 push-in + pan right, 3 pull-out + pan left
    z0, z1 = (1.0, 1.07) if mode in (0, 2) else (1.07, 1.0)
    px = {0: 0.0, 1: 0.0, 2: 0.03, 3: -0.03}[mode]
    n = int(round(duration * fps))
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{W}x{H}", "-r", f"{fps}", "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
           "-pix_fmt", "yuv420p", "-g", str(int(fps)), "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for i in range(n):
        t = i / max(1, n - 1)
        e = t * t * (3 - 2 * t)  # smoothstep — no robotic linear motion
        z = z0 + (z1 - z0) * e
        # visible window in base coords (centered + pan), sub-pixel
        vw, vh = bw / 1.12 / z, bh / 1.12 / z
        cx = bw / 2 + px * bw * (e - 0.5)
        cy = bh / 2
        x0, y0 = cx - vw / 2, cy - vh / 2
        sx, sy = vw / W, vh / H
        M = np.array([[sx, 0, x0], [0, sy, y0]], dtype=np.float64)  # output → input (sub-pixel)
        frame = cv2.warpAffine(base, M, (W, H), flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
                               borderMode=cv2.BORDER_REFLECT)
        proc.stdin.write(frame.tobytes())
    proc.stdin.close()
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(f"photo clip failed: {src.name}")
    return {"width": W, "height": H, "fps": fps, "duration": n / fps}
