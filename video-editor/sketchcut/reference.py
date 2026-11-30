"""Reference video → measurable style profile (편집 DNA).

"이 레퍼런스처럼 해줘"를 숫자로 바꾼다:
- 컷 리듬: 샷 수, 평균/중앙 샷 길이(ASL), 분포, 구간별 페이싱 곡선
- 음악 싱크: BPM, 컷이 박에 맞는 비율, 컷이 박보다 앞/뒤에 오는 평균 오프셋, 샷당 박 수 분포
- 전환: 컷 / 디졸브 / 페이드(블랙) / 화이트 플래시 비율과 길이
- 색: 밝기, 대비, 채도, 웜/쿨, 블랙·화이트 레벨, 레터박스
→ profile.yaml 의 style_overrides 가 assemble --ref 로 프리셋을 덮어쓴다.
시각적 특징(타이틀 폰트, 샷 크기 구성, 무빙)은 shots.jpg 를 Claude가 보고 notes 에 추가한다.
"""

from __future__ import annotations

import math
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from . import music as music_mod
from .sheets import grab_frame
from .util import CmdError, ffmpeg, load_yaml, log, pil_font, probe, save_yaml, tc
from .workspace import STYLES_DIR, Job


def _fetch(job: Job, src: str, name: str) -> Path:
    d = job.reference_dir / name
    d.mkdir(parents=True, exist_ok=True)
    if re.match(r"https?://", src):
        if "drive.google.com" in src or "docs.google.com" in src:
            from .ingest import download_drive
            got = download_drive(src, d)
            vids = [p for p in got if p.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm", ".m4v")]
            if not vids:
                raise RuntimeError("Drive 링크에서 영상 파일을 찾지 못했습니다.")
            return vids[0]
        out = d / "ref.%(ext)s"
        proc = subprocess.run(["python3", "-m", "yt_dlp", "-f", "bv*[height<=720]+ba/b[height<=720]/b", "-o", str(out),
                               "--merge-output-format", "mp4", "--no-playlist", src],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        got = sorted(d.glob("ref.*"))
        if proc.returncode != 0 or not got:
            err = proc.stderr.decode("utf-8", "replace")
            hint = ("YouTube가 이 서버(데이터센터 IP)를 봇으로 차단했습니다. 레퍼런스 영상을 다운로드해 "
                    "Drive에 올리고 그 링크를 주세요.") if ("bot" in err or "Sign in" in err) else err.strip().splitlines()[-1:]
            raise RuntimeError(f"레퍼런스 다운로드 실패: {hint}")
        return got[0]
    p = Path(src).expanduser()
    if not p.exists():
        raise FileNotFoundError(p)
    dst = d / ("ref" + p.suffix.lower())
    if not dst.exists():
        shutil.copy2(p, dst)
    return dst


def _frames_small(path: Path, fps: float = 10.0, width: int = 160):
    info = probe(path)
    w, h = info["width"], info["height"]
    hh = max(2, int(round(width * h / w / 2)) * 2)
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path), "-vf",
           f"fps={fps},scale={width}:{hh}:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    raw = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
    n = len(raw) // (width * hh * 3)
    return np.frombuffer(raw[: n * width * hh * 3], np.uint8).reshape(n, hh, width, 3), info


def _detect_cuts(path: Path) -> list[float]:
    from scenedetect import AdaptiveDetector, detect

    scenes = detect(str(path), AdaptiveDetector(adaptive_threshold=3.0, min_scene_len=6), show_progress=False)
    return [round(s[0].get_seconds(), 3) for s in scenes[1:]]


def _blend_ratio(F: np.ndarray, i: int, k: int) -> tuple[float, float]:
    a, b, m = F[max(0, i - k)], F[min(len(F) - 1, i + k)], F[i]
    ab = np.abs(a - b).mean()
    res = np.abs(m - (a + b) / 2).mean()
    return float(res / (ab + 1e-6)), float(ab)


def analyze_reference(job: Job, src: str, name: str | None = None, base_style: str = "sketch") -> Path:
    name = name or re.sub(r"[^\w가-힣-]+", "_", Path(src).stem if not src.startswith("http") else "ref")[:40] or "ref"
    path = _fetch(job, src, name)
    out_dir = job.reference_dir / name
    log(f"레퍼런스 분석: {path.name}")
    frames, info = _frames_small(path)
    fps_s = 10.0
    dur = float(info["duration"])
    vfps = float(info.get("fps") or 30)
    gray = frames.astype(np.float32).mean(axis=3)
    luma = gray.mean(axis=(1, 2))

    cuts = _detect_cuts(path)
    # transition classification around each detected cut
    trans = []
    for c in cuts:
        i = int(round(c * fps_s))
        lo, hi = max(0, i - 6), min(len(luma), i + 7)
        win = luma[lo:hi]
        kind = "cut"
        if len(win):
            if win.min() < 14 and luma[max(0, lo - 3):lo + 1].mean() > 35 and luma[hi - 1:hi + 3].mean() > 35:
                kind = "fade_black"
            elif win.max() > 200 and win.max() - np.median(win) > 50:
                kind = "dip_white"
            else:
                r, ab = _blend_ratio(gray, i, 3)
                if ab > 10 and r < 0.28:
                    kind = "dissolve"
        trans.append(kind)
    # gradual transitions the cut detector missed
    extra = []
    for i in range(4, len(gray) - 4, 2):
        r, ab = _blend_ratio(gray, i, 4)
        t = i / fps_s
        if ab > 14 and r < 0.2 and all(abs(t - c) > 0.6 for c in cuts + [e for e, _ in extra]):
            extra.append((t, "dissolve"))
    # flashes / dips that no cut detector fires on: luma spikes vs. the surrounding second
    for i in range(5, len(luma) - 5):
        t = i / fps_s
        ctx = np.median(np.r_[luma[max(0, i - 10):i - 2], luma[i + 3:i + 11]])
        if luma[i] == luma[max(0, i - 3):i + 4].max() and luma[i] > 200 and luma[i] - ctx > 50:
            kind = "dip_white"
        elif luma[i] == luma[max(0, i - 3):i + 4].min() and luma[i] < 14 and ctx > 35:
            kind = "fade_black"
        else:
            continue
        near = [k for k, c in enumerate(cuts) if abs(c - t) <= 0.35]
        if near:
            trans[near[0]] = kind
        elif all(abs(t - e) > 0.35 for e, _ in extra):
            extra.append((t, kind))
    for t, k in extra:
        cuts.append(round(t, 3))
        trans.append(k)
    order = np.argsort(cuts)
    cuts = [cuts[k] for k in order]
    trans = [trans[k] for k in order]

    bounds = [0.0] + cuts + [dur]
    shots = np.diff(bounds)
    shots = shots[shots > 0.05]
    asl = float(shots.mean()) if len(shots) else dur
    hist_edges = [0, 0.5, 1, 2, 3, 5, 8, 1e9]
    hist_labels = ["<0.5", "0.5-1", "1-2", "2-3", "3-5", "5-8", "8+"]
    hist = np.histogram(shots, bins=hist_edges)[0].tolist()
    pacing = []
    for k in range(10):
        a, b = dur * k / 10, dur * (k + 1) / 10
        n = sum(1 for c in cuts if a <= c < b)
        pacing.append(round((b - a) / max(1, n), 2))

    # music sync
    sync = {}
    wav = out_dir / "audio.wav"
    beats_per_shot = None
    try:
        ffmpeg("-i", path, "-vn", "-ac", "1", "-ar", "22050", wav)
        m = music_mod.analyze_music(wav)
        beats = np.array(m["beats"])
        period = m["beat_period"]
        tol = max(1.5 / vfps, 0.06)
        errs = np.array([c - beats[np.argmin(np.abs(beats - c))] for c in cuts]) if cuts else np.zeros(0)
        on = float((np.abs(errs) <= tol).mean()) if len(errs) else 0.0
        near = errs[np.abs(errs) <= period / 3]
        offset = float(np.median(near)) if len(near) else 0.0
        bps = np.clip(np.round(shots / period), 1, 16).astype(int)
        beats_per_shot = bps
        sync = {"tempo": m["tempo"], "beat_period": period, "cut_on_beat_ratio": round(on, 3),
                "median_offset_s": round(offset, 4), "median_offset_frames": round(offset * vfps, 2),
                "beats_per_shot_hist": {int(k): int(v) for k, v in zip(*np.unique(bps, return_counts=True))}}
    except Exception as e:  # noqa: BLE001
        log(f"  음악 분석 생략: {e}")

    # color
    sel = frames[:: max(1, int(fps_s // 2))].astype(np.float32) / 255.0
    r, g, b = sel[..., 0], sel[..., 1], sel[..., 2]
    L = 0.2126 * r + 0.7152 * g + 0.0722 * b
    mx, mn = sel.max(axis=3), sel.min(axis=3)
    sat = np.where(mx > 0, (mx - mn) / (mx + 1e-6), 0)
    rows_dark = (L.mean(axis=2) < 0.05).mean(axis=0)  # per row, fraction of frames
    top = int(np.argmax(rows_dark < 0.9)) if (rows_dark < 0.9).any() else 0
    bot = int(np.argmax(rows_dark[::-1] < 0.9)) if (rows_dark[::-1] < 0.9).any() else 0
    letterbox = round((top + bot) / L.shape[1], 3) if min(top, bot) >= 2 else 0.0
    # colour cast is measured on near-neutral pixels only (green grass ≠ warm grade)
    neutral = sat < 0.22
    if neutral.mean() < 0.02:
        neutral = sat < np.percentile(sat, 20)
    shadows = neutral & (L < np.percentile(L, 25))
    highs = neutral & (L > np.percentile(L, 75))

    def _rb(mask):
        return round(float((r[mask] - b[mask]).mean()), 3) if mask.any() else 0.0

    color = {
        "luma_mean": round(float(L.mean()), 3),
        "contrast": round(float(L.std()), 3),
        "saturation": round(float(sat.mean()), 3),
        "warmth": _rb(neutral),
        "shadow_tint_rb": _rb(shadows),
        "highlight_tint_rb": _rb(highs),
        "black_level": round(float(np.percentile(L, 2)), 3),
        "white_level": round(float(np.percentile(L, 98)), 3),
        "letterbox_ratio": letterbox,
    }
    if color["saturation"] < 0.08:
        preset = "mono"
    elif color["shadow_tint_rb"] < -0.02 and color["highlight_tint_rb"] > 0.03:
        preset = "cinematic"
    elif color["warmth"] > 0.06 and color["black_level"] > 0.04:
        preset = "warm_film"
    elif color["luma_mean"] > 0.45 and color["saturation"] > 0.22:
        preset = "bright_clean"
    else:
        preset = "clean"

    # style overrides mapped onto the base style's acts
    base = load_yaml(STYLES_DIR / f"{base_style}.yaml")
    ov: dict = {"min_shot": round(max(0.35, float(np.percentile(shots, 10)) * 0.9), 2) if len(shots) else None,
                "max_shot": round(float(np.percentile(shots, 92)) * 1.1, 2) if len(shots) else None,
                "grade": {"preset": preset}}
    if sync and sync["cut_on_beat_ratio"] >= 0.45:
        ov["beat_offset_frames"] = int(max(-3, min(1, round(sync["median_offset_frames"]))))
    if beats_per_shot is not None and base:
        acts_ov = []
        tot = sum(a["share"] for a in base["acts"])
        acc = 0.0
        starts = np.array(bounds[:-1])[: len(beats_per_shot)]
        for act in base["acts"]:
            a, b_ = acc * dur, (acc + act["share"] / tot) * dur
            acc += act["share"] / tot
            sel_b = beats_per_shot[(starts >= a) & (starts < b_)] if len(starts) == len(beats_per_shot) else beats_per_shot
            if len(sel_b) == 0:
                acts_ov.append({"id": act["id"]})
                continue
            buckets = {1: 0, 2: 0, 4: 0, 8: 0}
            for x in sel_b:
                k = min(buckets, key=lambda q: abs(math.log2(q) - math.log2(max(1, x))))
                buckets[k] += 1
            total = sum(buckets.values())
            acts_ov.append({"id": act["id"], "beats_per_shot": {k: round(v / total, 2) for k, v in buckets.items() if v}})
        # merge per-act overrides by id
        merged = []
        for act in base["acts"]:
            o = next((x for x in acts_ov if x["id"] == act["id"]), {})
            merged.append({**act, **{k: v for k, v in o.items() if k != "id"}})
        ov["acts"] = merged
    n_tr = len(trans) or 1
    tr_stats = {k: round(trans.count(k) / n_tr, 3) for k in ("cut", "dissolve", "fade_black", "dip_white")}
    if tr_stats["dissolve"] >= 0.15:
        ov["transitions"] = {"act_change": {"type": "dissolve", "dur": 0.5}}
    elif tr_stats["dip_white"] >= 0.08:
        ov["transitions"] = {"act_change": {"type": "dip_white", "dur": 0.3}}
    ov = {k: v for k, v in ov.items() if v is not None}

    # one frame per shot (first 60) for Claude's visual read
    sheet = out_dir / "shots.jpg"
    _shots_sheet(path, bounds, sheet)

    profile = {
        "name": name,
        "source": src,
        "file": str(path.relative_to(job.dir)),
        "duration": round(dur, 2),
        "fps": vfps,
        "size": f"{info['width']}x{info['height']}",
        "shots": int(len(shots)),
        "asl": round(asl, 2),
        "median_shot": round(float(np.median(shots)), 2) if len(shots) else None,
        "p10_shot": round(float(np.percentile(shots, 10)), 2) if len(shots) else None,
        "p90_shot": round(float(np.percentile(shots, 90)), 2) if len(shots) else None,
        "shot_hist": dict(zip(hist_labels, hist)),
        "pacing_asl_by_10pct": pacing,
        "transitions": tr_stats,
        "music_sync": sync,
        "color": color,
        "style_overrides": ov,
        "notes": "시각적 특징(타이틀 스타일, 샷 크기 구성, 카메라 무빙, 자막)은 shots.jpg 를 보고 기록",
        "cuts": cuts,
    }
    out = out_dir / "profile.yaml"
    save_yaml(out, profile, header=f"# 레퍼런스 스타일 프로파일 — {name}")
    log(f"  샷 {len(shots)}개, ASL {asl:.2f}s, 박 싱크 {sync.get('cut_on_beat_ratio', '-')}, "
        f"전환 {tr_stats}, 색 프리셋 추정 {preset}")
    return out


def _shots_sheet(path: Path, bounds: list[float], out: Path, limit: int = 60, cols: int = 8) -> None:
    mids = [(a + b) / 2 for a, b in zip(bounds[:-1], bounds[1:])][:limit]
    tw = 200
    frames = [grab_frame(path, t, tw) for t in mids]
    frames = [(t, f) for t, f in zip(mids, frames) if f is not None]
    if not frames:
        return
    th = frames[0][1].size[1]
    f_small = pil_font(12, "regular")
    rows = math.ceil(len(frames) / cols)
    img = Image.new("RGB", (cols * (tw + 4) + 4, rows * (th + 18) + 4), (18, 18, 20))
    d = ImageDraw.Draw(img)
    for i, (t, fr) in enumerate(frames):
        r, c = divmod(i, cols)
        x, y = 4 + c * (tw + 4), 4 + r * (th + 18)
        img.paste(fr, (x, y))
        d.text((x + 2, y + th + 2), f"shot {i + 1} @{tc(t)}", font=f_small, fill=(200, 200, 200))
    img.save(out, quality=80)
