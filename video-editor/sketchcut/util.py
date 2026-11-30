"""Shared helpers: subprocess, ffprobe, time formatting, JSON/YAML IO, fonts."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any

import yaml

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".mts", ".m2ts", ".mxf", ".webm", ".3gp", ".mpg", ".mpeg", ".wmv", ".insv"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".aiff", ".aif", ".opus"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".heic"}


def log(msg: str) -> None:
    print(f"[sketchcut] {msg}", file=sys.stderr, flush=True)


class CmdError(RuntimeError):
    pass


def run(cmd: list[str], *, capture: bool = False, check: bool = True, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    """Run a command. On failure raise with the tail of stderr (ffmpeg errors are at the end)."""
    proc = subprocess.run(
        [str(c) for c in cmd],
        input=input_bytes,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    if check and proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-25:]
        raise CmdError(f"command failed ({proc.returncode}): {' '.join(map(str, cmd[:8]))} ...\n" + "\n".join(tail))
    return proc


def ffmpeg(*args: Any, capture: bool = False) -> subprocess.CompletedProcess:
    return run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *map(str, args)], capture=capture)


def _frac(s: str | None) -> float:
    if not s or s in ("0/0", "N/A"):
        return 0.0
    try:
        return float(Fraction(s))
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe(path: Path | str) -> dict:
    """Normalized ffprobe info: duration, fps, display w/h (rotation applied), codec, HDR, audio."""
    out = run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture=True,
    ).stdout
    data = json.loads(out or b"{}")
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic", 0) == 0), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    info: dict[str, Any] = {
        "path": str(path),
        "duration": float(fmt.get("duration") or 0.0),
        "size_bytes": int(fmt.get("size") or 0),
        "format": fmt.get("format_name"),
        "creation_time": (fmt.get("tags") or {}).get("creation_time"),
        "has_video": v is not None,
        "has_audio": a is not None,
    }
    tags = {k.lower(): val for k, val in (fmt.get("tags") or {}).items()}
    if "com.apple.quicktime.creationdate" in tags:
        info["apple_creationdate"] = tags["com.apple.quicktime.creationdate"]
    for key in ("com.apple.quicktime.model", "model", "make", "com.apple.quicktime.make", "encoder"):
        if key in tags:
            info.setdefault("device", tags[key])
    if v is not None:
        w, h = int(v.get("width") or 0), int(v.get("height") or 0)
        rot = 0
        vtags = v.get("tags") or {}
        if "rotate" in vtags:
            rot = int(float(vtags["rotate"]))
        for sd in v.get("side_data_list") or []:
            if "rotation" in sd:
                rot = int(float(sd["rotation"]))
        rot = rot % 360
        dw, dh = (h, w) if rot in (90, 270) else (w, h)
        fps = _frac(v.get("avg_frame_rate")) or _frac(v.get("r_frame_rate"))
        if fps > 240 or fps <= 0:
            fps = _frac(v.get("r_frame_rate")) or 30.0
        transfer = v.get("color_transfer") or ""
        info.update(
            {
                "width": dw,
                "height": dh,
                "coded_width": w,
                "coded_height": h,
                "rotation": rot,
                "fps": round(fps, 3),
                "vcodec": v.get("codec_name"),
                "pix_fmt": v.get("pix_fmt"),
                "bit_depth": int(v.get("bits_per_raw_sample") or 0) or (10 if "10" in (v.get("pix_fmt") or "") else 8),
                "color_transfer": transfer,
                "color_primaries": v.get("color_primaries") or "",
                "hdr": transfer in ("arib-std-b67", "smpte2084"),
                "nb_frames": int(v.get("nb_frames") or 0),
            }
        )
        if not info["duration"]:
            info["duration"] = float(v.get("duration") or 0.0)
        if not info.get("creation_time"):
            info["creation_time"] = vtags.get("creation_time")
    if a is not None:
        info.update(
            {
                "acodec": a.get("codec_name"),
                "audio_channels": int(a.get("channels") or 0),
                "audio_rate": int(a.get("sample_rate") or 0),
            }
        )
    return info


def tc(seconds: float, fps: float | None = None) -> str:
    """Human timecode: M:SS.s (or H:MM:SS.s)."""
    if seconds is None:
        return "-"
    sign = "-" if seconds < 0 else ""
    s = abs(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{sign}{int(h)}:{int(m):02d}:{sec:04.1f}"
    return f"{sign}{int(m)}:{sec:04.1f}"


def smpte(seconds: float, fps: float) -> str:
    """HH:MM:SS:FF (non-drop) for NLE-facing text."""
    total = int(round(seconds * fps))
    f = total % max(1, int(round(fps)))
    s = total // max(1, int(round(fps)))
    return f"{s // 3600:02d}:{(s // 60) % 60:02d}:{s % 60:02d}:{f:02d}"


def load_json(path: Path, default: Any = None) -> Any:
    p = Path(path)
    if not p.exists():
        return default
    return json.loads(p.read_text(encoding="utf-8"))


def save_json(path: Path, data: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def load_yaml(path: Path, default: Any = None) -> Any:
    p = Path(path)
    if not p.exists():
        return default
    return yaml.safe_load(p.read_text(encoding="utf-8")) or default


def save_yaml(path: Path, data: Any, header: str = "") -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=120)
    p.write_text((header + "\n" if header else "") + body, encoding="utf-8")


_FONT_CANDIDATES = {
    "bold": [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
        "/System/Library/Fonts/AppleSDGothicNeo.ttc",
        "C:/Windows/Fonts/malgunbd.ttf",
    ],
    "regular": [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/System/Library/Fonts/AppleSDGothicNeo.ttc",
        "C:/Windows/Fonts/malgun.ttf",
    ],
}
# Index of the Korean face inside the Noto CJK collection (JP=0, KR=1, SC=2, TC=3, HK=4).
NOTO_KR_INDEX = 1


def font_path(weight: str = "bold") -> str:
    for cand in _FONT_CANDIDATES.get(weight, []):
        if Path(cand).exists():
            return cand
    found = shutil.which("fc-match")
    if found:
        out = run(["fc-match", "-f", "%{file}", ":lang=ko"], capture=True, check=False).stdout.decode().strip()
        if out:
            return out
    raise FileNotFoundError("한글 폰트를 찾을 수 없습니다. `apt-get install fonts-noto-cjk` 를 실행하세요.")


def pil_font(size: int, weight: str = "bold"):
    from PIL import ImageFont

    path = font_path(weight)
    if path.endswith(".ttc"):
        return ImageFont.truetype(path, size, index=NOTO_KR_INDEX if "Noto" in path else 0)
    return ImageFont.truetype(path, size)


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))
