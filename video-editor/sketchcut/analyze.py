"""Per-clip analysis: technical QC + "interest" signals + candidate windows.

설계 원칙 (10년차 편집자 관점)
- 기계는 "못 쓰는 것"을 확실히 걸러내고(초점·흔들림·노출·녹화 시작/끝), "좋은 것"의 후보를 넓게 제시한다.
- 무엇이 좋은 컷인지(감정·의미·스토리)는 Claude가 컨택트시트를 직접 보고 review.yaml에 판단을 적는다.
  점수는 우선순위 힌트일 뿐, 최종 선택 기준이 아니다.

신호 (4fps 샘플링)
- sharp     : Laplacian 분산 (초점/모션블러)
- luma/clip : 평균 밝기, 화이트·블랙 클리핑 비율
- act       : 프레임 간 차이 (피사체+카메라 움직임 = 화면 에너지)
- jit / pan : 위상상관 전역 이동량 → 고주파 성분(손떨림) / 저주파 성분(패닝 속도)
- faces     : 얼굴 수·최대 얼굴 면적 (사람 컷, 샷 크기 힌트)
- audio_db  : 현장음 레벨 → 박수·환호·웃음 같은 이벤트 후보
"""

from __future__ import annotations

import math
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from .util import load_json, log, save_json
from .workspace import Job

SAMPLE_FPS = 4.0
LONG_EDGE = 640          # analysis frame size (long edge)
SMALL_W = 160            # motion / phase-correlation size
EDGE_TRIM = 0.6          # 녹화 시작/끝 흔들림 구간 제외(초)
MIN_WINDOW = 1.2         # 후보 구간 최소 길이(초)
MAX_WINDOW = 6.0         # 한 구간 최대 길이(초) — 더 길면 여러 개로 분할
SHARP_FLOOR = 18.0       # 절대 초점 하한 (Laplacian var @640px)
SHARP_REL = 0.35         # 클립 내 p90 대비 상대 하한
JITTER_MAX = 2.6         # 손떨림 한계 (% of width per 0.25s)
PAN_MAX = 7.5            # 휩팬 한계 (% of width per 0.25s)

_TLS = threading.local()


def _face_detector():
    # CascadeClassifier is not thread-safe → one instance per worker thread
    det = getattr(_TLS, "face", None)
    if det is None:
        det = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        _TLS.face = det
    return det


def _frame_size(w: int, h: int) -> tuple[int, int]:
    if w >= h:
        nw, nh = LONG_EDGE, int(round(LONG_EDGE * h / w / 2)) * 2
    else:
        nh, nw = LONG_EDGE, int(round(LONG_EDGE * w / h / 2)) * 2
    return max(2, nw), max(2, nh)


def iter_frames(path: Path, w: int, h: int, fps: float = SAMPLE_FPS):
    """Yield BGR frames sampled at `fps` via an ffmpeg pipe (fast C-side decode + scale)."""
    nw, nh = _frame_size(w, h)
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path),
           "-vf", f"fps={fps},scale={nw}:{nh}:flags=area", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    size = nw * nh * 3
    try:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            yield np.frombuffer(buf, np.uint8).reshape(nh, nw, 3)
    finally:
        proc.stdout.close()
        proc.wait()


def audio_envelope(path: Path, hop: float = 0.1) -> np.ndarray:
    """RMS level (dBFS) per `hop` seconds; empty if no audio."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path), "-vn",
           "-ac", "1", "-ar", "16000", "-f", "s16le", "-"]
    raw = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
    if not raw:
        return np.zeros(0)
    x = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    n = int(16000 * hop)
    k = len(x) // n
    if k == 0:
        return np.zeros(0)
    rms = np.sqrt(np.mean(x[: k * n].reshape(k, n) ** 2, axis=1) + 1e-12)
    return 20 * np.log10(rms + 1e-9)


def _moving_avg(x: np.ndarray, k: int) -> np.ndarray:
    if len(x) == 0 or k <= 1:
        return x.copy()
    pad = k // 2
    xp = np.pad(x, (pad, pad), mode="edge")
    return np.convolve(xp, np.ones(k) / k, mode="valid")[: len(x)]


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """[(start_idx, end_idx_exclusive)] of True runs."""
    out, start = [], None
    for i, v in enumerate(mask):
        if v and start is None:
            start = i
        elif not v and start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(mask)))
    return out


def _close_open(mask: np.ndarray) -> np.ndarray:
    m = mask.copy()
    # close 1-sample holes, then drop isolated single samples
    for i in range(1, len(m) - 1):
        if not m[i] and m[i - 1] and m[i + 1]:
            m[i] = True
    for i in range(len(m)):
        if m[i] and (i == 0 or not m[i - 1]) and (i == len(m) - 1 or not m[i + 1]):
            m[i] = False
    return m


def analyze_clip(job: Job, cid: str, clip: dict, force: bool = False) -> dict:
    out_path = job.analysis / f"{cid}.json"
    src = job.dir / (clip.get("proxy") or clip["file"])
    if out_path.exists() and not force and out_path.stat().st_mtime >= src.stat().st_mtime:
        return load_json(out_path)

    w, h = int(clip["width"]), int(clip["height"])
    if clip.get("proxy"):
        w, h = (1280, int(round(1280 * h / w / 2)) * 2) if w >= h else (int(round(1280 * w / h / 2)) * 2, 1280)
    face = _face_detector()
    hann = None
    prev_small = None
    rows = []
    sheet_frames: dict[int, np.ndarray] = {}
    dur = float(clip["duration"])
    n_tiles = int(min(24, max(6, math.ceil(dur / 2.0))))
    tile_idx = {int(round((dur * (i + 0.5) / n_tiles) * SAMPLE_FPS)) for i in range(n_tiles)}

    for i, bgr in enumerate(iter_frames(src, w, h)):
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        hh, ww = gray.shape
        lap = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        sw, sh = SMALL_W, max(2, int(round(SMALL_W * hh / ww)))
        small = cv2.resize(gray, (sw, sh), interpolation=cv2.INTER_AREA).astype(np.float32)
        small_bgr = cv2.resize(bgr, (sw, sh), interpolation=cv2.INTER_AREA)
        hsv = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2HSV)
        act = jit_dx = jit_dy = 0.0
        resp = 1.0
        cx = cy = -1.0
        if prev_small is not None:
            d = np.abs(small - prev_small)
            act = float(d.mean())
            if hann is None or hann.shape != small.shape[::-1]:
                hann = cv2.createHanningWindow((sw, sh), cv2.CV_32F)
            (jit_dx, jit_dy), resp = cv2.phaseCorrelate(prev_small, small, hann)
            mov = d > 22
            if mov.mean() > 0.01:
                ys, xs = np.nonzero(mov)
                cx, cy = float(xs.mean() / sw), float(ys.mean() / sh)
        prev_small = small
        g320 = cv2.resize(gray, (320, max(2, int(round(320 * hh / ww)))), interpolation=cv2.INTER_AREA)
        faces = face.detectMultiScale(g320, scaleFactor=1.15, minNeighbors=6, minSize=(16, 16))
        fa, fcx, fcy = 0.0, -1.0, -1.0
        if len(faces):
            areas = [fw * fh for (_, _, fw, fh) in faces]
            j = int(np.argmax(areas))
            fx, fy, fw, fh = faces[j]
            fa = float(areas[j] / (g320.shape[0] * g320.shape[1]))
            fcx, fcy = (fx + fw / 2) / g320.shape[1], (fy + fh / 2) / g320.shape[0]
        b, g, r = (float(v) for v in small_bgr.reshape(-1, 3).mean(axis=0))
        rows.append([i / SAMPLE_FPS, lap, float(gray.mean()), float(gray.std()), float((gray >= 250).mean()),
                     float((gray <= 6).mean()), float(hsv[..., 1].mean() / 255.0), act,
                     float(jit_dx), float(jit_dy), float(resp), len(faces), fa, fcx, fcy, cx, cy, r, g, b])
        if i in tile_idx:
            th = int(round(320 * hh / ww / 2)) * 2
            sheet_frames[i] = cv2.resize(bgr, (320, th), interpolation=cv2.INTER_AREA)

    if not rows:
        res = {"clip": cid, "error": "no frames decoded", "windows": [], "qc": {"verdict": "unusable", "flags": ["decode_error"]}}
        save_json(out_path, res)
        return res

    A = np.array(rows, dtype=np.float64)
    t, lap, luma, lstd, chi, clo, sat, act = (A[:, k] for k in range(8))
    jdx, jdy, resp, nfaces, farea = A[:, 8], A[:, 9], A[:, 10], A[:, 11], A[:, 12]
    fcx, fcy, mcx, mcy = A[:, 13], A[:, 14], A[:, 15], A[:, 16]
    rgb = A[:, 17:20]
    n = len(t)
    sw = SMALL_W

    # camera motion: low-pass = intentional pan, high-pass = hand shake
    reliable = resp > 0.04
    dx = np.where(reliable, jdx, 0.0)
    dy = np.where(reliable, jdy, 0.0)
    smx, smy = _moving_avg(dx, 5), _moving_avg(dy, 5)
    jit = np.hypot(dx - smx, dy - smy) / sw * 100
    pan = np.hypot(smx, smy) / sw * 100

    # audio aligned to samples
    env = audio_envelope(job.dir / (clip.get("proxy") or clip["file"])) if clip.get("has_audio") else np.zeros(0)
    if len(env):
        idx = np.clip((t * 10).astype(int), 0, len(env) - 1)
        adb = np.array([env[max(0, k - 1): k + 2].max() for k in idx])
    else:
        adb = np.full(n, -90.0)

    p90 = float(np.percentile(lap, 90))
    sharp_ok = lap >= max(SHARP_FLOOR, SHARP_REL * p90)
    expo_ok = (luma >= 22) & (luma <= 236) & (chi < 0.30) & (clo < 0.45)
    stable_ok = (jit <= JITTER_MAX) & (pan <= PAN_MAX)
    black = (luma < 10) & (lstd < 6)
    edge_ok = (t >= EDGE_TRIM) & (t <= dur - EDGE_TRIM)
    ok = _close_open(sharp_ok & expo_ok & stable_ok & ~black & edge_ok)

    # internal cuts (already-edited material or stop/start inside one file)
    cuts = []
    for k in range(1, n):
        if act[k] > 38 and not reliable[k]:
            cuts.append(round(float(t[k]), 2))
            ok[k] = False

    # audio events: loud moments relative to the clip's own bed
    events = []
    if len(env):
        med = float(np.median(env))
        loud = (env > med + 9) & (env > -32)
        for s, e in _runs(loud):
            if (e - s) >= 3:
                events.append([round(s / 10, 2), round(e / 10, 2), round(float(env[s:e].max()), 1)])

    # candidate windows inside usable spans
    windows = []
    min_len = int(MIN_WINDOW * SAMPLE_FPS)
    for s, e in _runs(ok):
        if e - s < min_len:
            continue
        span_len = (e - s) / SAMPLE_FPS
        if span_len <= MAX_WINDOW:
            picks = [(s, e)]
        else:
            L = int(5.0 * SAMPLE_FPS)
            cands = []
            for a in range(s, e - L + 1, int(SAMPLE_FPS)):
                seg = slice(a, a + L)
                q = np.log1p(lap[seg]).mean() - 0.3 * jit[seg].mean() + 0.02 * act[seg].mean() + 0.5 * (nfaces[seg] > 0).mean()
                cands.append((q, a, a + L))
            cands.sort(reverse=True)
            picks, taken = [], []
            limit = max(1, int(math.ceil(span_len / 8.0)))
            for q, a, b in cands:
                if all(b + SAMPLE_FPS <= x or a >= y + SAMPLE_FPS for x, y in taken):
                    picks.append((a, b))
                    taken.append((a, b))
                if len(picks) >= limit:
                    break
            picks.sort()
        for a, b in picks:
            seg = slice(a, b)
            interest = act[seg] / (act[seg].max() + 1e-6) + (nfaces[seg] > 0) * 0.5 + np.clip((adb[seg] + 40) / 30, 0, 1) * 0.5
            peak_i = a + int(np.argmax(_moving_avg(interest, 3)))
            ev_in = [ev for ev in events if ev[0] < t[b - 1] and ev[1] > t[a]]
            face_xy = [(fcx[k], fcy[k]) for k in range(a, b) if fcx[k] >= 0]
            mot_xy = [(mcx[k], mcy[k]) for k in range(a, b) if mcx[k] >= 0]
            focus = (np.median([p[0] for p in face_xy]), np.median([p[1] for p in face_xy])) if face_xy else \
                    (np.median([p[0] for p in mot_xy]), np.median([p[1] for p in mot_xy])) if mot_xy else (0.5, 0.5)
            windows.append({
                "start": round(float(t[a]), 2),
                "end": round(float(min(dur - EDGE_TRIM, t[b - 1] + 1 / SAMPLE_FPS)), 2),
                "peak": round(float(t[peak_i]), 2),
                "sharp": round(float(np.median(np.log1p(lap[seg]))), 3),
                "jitter": round(float(np.median(jit[seg])), 3),
                "pan": round(float(np.median(pan[seg])), 3),
                "act": round(float(np.median(act[seg])), 3),
                "act_max": round(float(act[seg].max()), 3),
                "faces": int(nfaces[seg].max()),
                "face_area": round(float(farea[seg].max()), 4),
                "luma": round(float(np.median(luma[seg])), 1),
                "sat": round(float(np.median(sat[seg])), 3),
                "audio_peak": round(float(adb[seg].max()), 1),
                "audio_event": bool(ev_in),
                "focus": [round(float(focus[0]), 3), round(float(focus[1]), 3)],
                "rgb": [round(float(v), 1) for v in rgb[seg].mean(axis=0)],
            })

    inner = edge_ok.sum() or 1
    flags = []
    if (~sharp_ok & edge_ok).sum() / inner > 0.5:
        flags.append("blurry")
    if np.median(luma) < 40:
        flags.append("dark")
    if np.median(chi) > 0.2:
        flags.append("overexposed")
    if (~stable_ok & edge_ok).sum() / inner > 0.4:
        flags.append("shaky")
    if dur < 1.8:
        flags.append("short")
    if not clip.get("has_audio"):
        flags.append("no_audio")
    usable_ratio = float(ok.sum() / inner)
    verdict = "unusable" if not windows else ("weak" if usable_ratio < 0.3 else "ok")

    def r3(x):
        return [round(float(v), 3) for v in x]

    res = {
        "clip": cid,
        "sample_fps": SAMPLE_FPS,
        "duration": dur,
        "series": {
            "t": r3(t), "sharp": r3(np.log1p(lap)), "luma": r3(luma), "sat": r3(sat), "act": r3(act),
            "jit": r3(jit), "pan": r3(pan), "faces": [int(v) for v in nfaces], "face_area": r3(farea),
            "audio_db": r3(adb), "ok": [int(v) for v in ok],
            "r": r3(rgb[:, 0]), "g": r3(rgb[:, 1]), "b": r3(rgb[:, 2]),
        },
        "cuts": cuts,
        "audio_events": events,
        "windows": windows,
        "qc": {"verdict": verdict, "flags": flags, "usable_ratio": round(usable_ratio, 3),
               "luma_median": round(float(np.median(luma)), 1), "sharp_p90": round(p90, 1)},
    }
    save_json(out_path, res)

    # per-clip contact sheet from frames already in memory
    from .sheets import clip_sheet
    clip_sheet(job, cid, clip, res, sheet_frames)
    return res


def score_windows(job: Job) -> dict:
    """Job-level normalization: percentile-rank window features across ALL clips, write scores to catalog."""
    cat = job.catalog()
    allw = []
    for cid, c in cat["clips"].items():
        a = load_json(job.analysis / f"{cid}.json", default=None)
        if not a:
            continue
        for k, wdw in enumerate(a.get("windows", [])):
            allw.append((cid, k, wdw))
    if not allw:
        return cat

    def rank(vals):
        v = np.asarray(vals, dtype=float)
        order = v.argsort().argsort()
        return order / max(1, len(v) - 1)

    sharp_r = rank([w["sharp"] for _, _, w in allw])
    jit_r = rank([w["jitter"] for _, _, w in allw])
    act_r = rank([w["act"] for _, _, w in allw])
    for i, (cid, k, w) in enumerate(allw):
        interest = act_r[i] if act_r[i] < 0.92 else 0.75
        face = 1.0 if w["face_area"] > 0.02 else (0.5 if w["faces"] else 0.0)
        expo = 1 - min(1.0, abs(w["luma"] - 118) / 118)
        score = 0.30 * sharp_r[i] + 0.20 * (1 - jit_r[i]) + 0.20 * interest + 0.12 * face + \
            0.08 * float(w["audio_event"]) + 0.10 * expo
        w["score"] = round(float(score), 3)
        w["id"] = f"{cid}w{k + 1}"
        w["dur"] = round(w["end"] - w["start"], 2)
        fa, nf = w["face_area"], w["faces"]
        w["auto_type"] = "close" if fa > 0.06 else "medium" if fa > 0.012 else ("crowd" if nf >= 4 else "?")
    by_clip: dict[str, list] = {}
    for cid, k, w in allw:
        by_clip.setdefault(cid, []).append(w)
    for cid, c in cat["clips"].items():
        a = load_json(job.analysis / f"{cid}.json", default={})
        c["qc"] = a.get("qc", {"verdict": "unusable", "flags": ["not_analyzed"]})
        c["windows"] = by_clip.get(cid, [])
        c["audio_events"] = a.get("audio_events", [])
        c["best_score"] = max([w["score"] for w in c["windows"]], default=0.0)
        c["sheet"] = f"sheets/{cid}.jpg"
    job.save_catalog(cat)
    return cat


def _dhash(img_bgr: np.ndarray, n: int = 16) -> np.ndarray:
    g = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    g = cv2.resize(g, (n + 1, n), interpolation=cv2.INTER_AREA).astype(np.int16)
    return (g[:, 1:] > g[:, :-1]).flatten()


def group_moments(job: Job, thr: int = 40, thr_far: int = 26) -> dict:
    """Group clips that show the same moment (live-photo pairs, bursts, re-takes, exported duplicates)
    by perceptual hash of representative frames. Used to avoid showing the same moment twice."""
    from datetime import datetime

    from .sheets import grab_frame

    cat = job.catalog()
    hashes: dict[str, list[np.ndarray]] = {}
    for cid, c in cat["clips"].items():
        src = job.dir / (c.get("proxy") or c["file"])
        ts = [w["peak"] for w in sorted(c.get("windows", []), key=lambda w: -w.get("score", 0))[:3]] or [c["duration"] / 2]
        hs = []
        for t in ts:
            fr = grab_frame(src, t, 160)
            if fr is not None:
                hs.append(_dhash(cv2.cvtColor(np.asarray(fr), cv2.COLOR_RGB2BGR)))
        hashes[cid] = hs

    def when(c):
        try:
            return datetime.fromisoformat(c["created"]).timestamp()
        except Exception:  # noqa: BLE001
            return None

    ids = sorted(cat["clips"])
    parent = {i: i for i in ids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if not hashes[a] or not hashes[b]:
                continue
            d = min(int(np.count_nonzero(x != y)) for x in hashes[a] for y in hashes[b])
            ta, tb = when(cat["clips"][a]), when(cat["clips"][b])
            far = ta is not None and tb is not None and abs(ta - tb) > 600
            if d <= (thr_far if far else thr):
                parent[find(a)] = find(b)
    groups: dict[str, list[str]] = {}
    for cid in ids:
        groups.setdefault(find(cid), []).append(cid)
    for k, (root, members) in enumerate(sorted(groups.items(), key=lambda kv: kv[1][0])):
        for cid in members:
            cat["clips"][cid]["group"] = f"G{k + 1:03d}"
            cat["clips"][cid]["group_size"] = len(members)
    multi = sum(1 for m in groups.values() if len(m) > 1)
    log(f"장면 그룹: {len(groups)}개 (중복/유사 묶음 {multi}개)")
    job.save_catalog(cat)
    return cat


def analyze_job(job: Job, workers: int = 3, force: bool = False) -> dict:
    cat = job.catalog()
    items = sorted(cat["clips"].items())
    log(f"분석: {len(items)}개 클립")

    def work(item):
        cid, c = item
        try:
            r = analyze_clip(job, cid, c, force=force)
            return cid, r.get("qc", {}).get("verdict"), len(r.get("windows", []))
        except Exception as e:  # noqa: BLE001
            log(f"  ! {cid} 분석 실패: {e}")
            return cid, "error", 0

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for cid, verdict, nw in ex.map(work, items):
            log(f"  {cid}: {verdict}, 후보구간 {nw}개")
    score_windows(job)
    return group_moments(job)
