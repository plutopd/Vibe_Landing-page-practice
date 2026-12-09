"""Music: beat / downbeat / phrase / section / energy analysis, back-timed music edit, temp guide track.

스케치영상은 음악이 편집의 뼈대다. 원칙:
- 음악을 먼저 확정(락)하고 그 위에 컷을 얹는다.
- 컷은 박(beat)에, 섹션 전환은 마디 첫 박(downbeat)·프레이즈(4/8마디) 경계에.
- 목표 길이보다 곡이 길면 페이드아웃으로 자르지 않고, 곡의 진짜 엔딩을 살려 중간을 덜어낸다(백타이밍).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from .util import ffmpeg, load_json, log, save_json


def _decode(path: Path, sr: int = 22050) -> np.ndarray:
    import subprocess

    raw = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path), "-vn", "-ac", "1",
         "-ar", str(sr), "-f", "f32le", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ).stdout
    return np.frombuffer(raw, np.float32).copy()


def _steady_grid(beats: np.ndarray, period: float, dur: float, tol: float = 0.07) -> tuple[np.ndarray | None, float]:
    """Phase-locked constant-tempo grid. Library BGM is almost always quantized, so when most tracked beats
    sit on one steady grid we use the grid itself — it removes the tracker's occasional wobbles."""
    p = period
    phase = float(np.angle(np.mean(np.exp(2j * np.pi * beats / p))) / (2 * np.pi) * p) % p
    for _ in range(3):
        k = np.round((beats - phase) / p)
        res = beats - (phase + k * p)
        inl = np.abs(res) < tol
        if inl.sum() < 8:
            return None, 0.0
        A = np.vstack([k[inl], np.ones(inl.sum())]).T
        p, phase = np.linalg.lstsq(A, beats[inl], rcond=None)[0]
    k = np.round((beats - phase) / p)
    ratio = float((np.abs(beats - (phase + k * p)) < tol).mean())
    if ratio < 0.75:
        return None, ratio
    start = phase - np.floor(phase / p) * p
    grid = np.arange(start, dur - 0.05, p)
    return grid, ratio


def _refine_grid(p0: float, env: np.ndarray, otimes: np.ndarray, dur: float) -> np.ndarray:
    """Fine search of period (±0.6%) and phase that maximizes kick-weighted onset energy on the grid.
    Trackers drift onto off-beat hi-hats in sparse intros; kicks/snares are the true pulse."""
    def search(p_lo, p_hi, n_p, n_ph, best):
        for p in np.linspace(p_lo, p_hi, n_p):
            n = int((dur - 0.05) / p)
            if n < 8:
                continue
            ks = np.arange(n) * p
            for ph in np.linspace(0, p, n_ph, endpoint=False):
                sc = float(np.interp(ks + ph, otimes, env).mean())
                if sc > best[0]:
                    best = (sc, p, ph)
        return best

    # coarse ±3% (short tracks fool the tracker by a few %), then fine ±0.3% around the winner
    best = search(p0 * 0.97, p0 * 1.03, 61, 32, (-1.0, p0, 0.0))
    best = search(best[1] * 0.997, best[1] * 1.003, 31, 48, best)
    _, p, ph = best
    # local phase polish (±2% of a beat)
    for ph2 in np.linspace(ph - 0.02 * p, ph + 0.02 * p, 21):
        sc = float(np.interp(np.arange(int((dur - 0.05) / p)) * p + ph2, otimes, env).mean())
        if sc > best[0]:
            best = (sc, p, ph2)
    _, p, ph = best
    ph = ph % p
    return np.arange(ph, dur - 0.05, p)


def _regularize_beats(beats: np.ndarray, period: float, dur: float) -> np.ndarray:
    """The tracker drops beats in quiet intros/breaks/outros — fill gaps and extend the grid to the whole song."""
    out = [float(beats[0])]
    for x in beats[1:]:
        gap = float(x) - out[-1]
        if gap > 1.5 * period:
            k = int(round(gap / period))
            step = gap / k
            out += [out[-1] + step * j for j in range(1, k)]
        out.append(float(x))
    t = out[0] - period
    while t >= 0.0:
        out.insert(0, t)
        t -= period
    t = out[-1] + period
    while t < dur - 0.05:
        out.append(t)
        t += period
    return np.array(out)


def analyze_music(path: Path, cache: Path | None = None, force: bool = False) -> dict:
    if cache and cache.exists() and not force and cache.stat().st_mtime >= Path(path).stat().st_mtime:
        return load_json(cache)
    import librosa

    sr = 22050
    y = _decode(path, sr)
    if len(y) < sr:
        raise ValueError("음악 파일이 너무 짧거나 읽을 수 없습니다.")
    dur = len(y) / sr
    hop = 512
    onset = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    otimes = librosa.times_like(onset, sr=sr, hop_length=hop)
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=hop))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=2048)
    low = S[freqs < 160].sum(axis=0)
    low_on = np.maximum(0, np.diff(low, prepend=low[0]))
    low_on = low_on / (low_on.max() + 1e-9) * (onset.max() + 1e-9)
    env = onset / (onset.max() + 1e-9) + 1.5 * low_on / (low_on.max() + 1e-9)  # kick-weighted

    tempo, beats = librosa.beat.beat_track(onset_envelope=onset, sr=sr, hop_length=hop, units="time", tightness=120)
    tempo = float(np.atleast_1d(tempo)[0])
    beats = np.asarray(beats, dtype=float)
    if len(beats) < 8:
        raise ValueError("박자를 검출하지 못했습니다 (비트가 약한 곡). --bpm 으로 수동 지정하세요.")
    period = float(np.median(np.diff(beats)))
    # constant-tempo grid locked to kicks; accept it when the tracker agrees allowing half-beat phase flips
    grid = _refine_grid(period, env, otimes, dur)
    pg = float(np.median(np.diff(grid)))
    half = pg / 2
    rel = (beats - grid[0]) / half
    dist = np.abs(rel - np.round(rel)) * half
    steady_ratio = float((dist < 0.07).mean())
    if steady_ratio >= 0.75:
        beats = grid
        period = pg
        tempo = 60.0 / period
    else:
        grid = None
        beats = _regularize_beats(beats, period, dur)

    # kick-weighted onset → downbeat phase (assume 4/4)
    strength = np.interp(beats, otimes, onset) + 1.5 * np.interp(beats, otimes, low_on)
    rms = librosa.feature.rms(y=y, hop_length=hop)[0]
    rtimes = librosa.times_like(rms, sr=sr, hop_length=hop)
    phase_scores = [strength[p::4].mean() + 0.5 * np.interp(beats[p::4], rtimes, rms).mean() / (rms.mean() + 1e-9)
                    for p in range(4)]
    phase = int(np.argmax(phase_scores))
    downbeats = beats[phase::4]

    # energy per beat (0..1 robust)
    edges = np.append(beats, beats[-1] + period)
    be = np.array([rms[(rtimes >= a) & (rtimes < b)].mean() if ((rtimes >= a) & (rtimes < b)).any() else 0.0
                   for a, b in zip(edges[:-1], edges[1:])])
    lo, hi = np.percentile(be, 5), np.percentile(be, 95)
    be_n = np.clip((be - lo) / (hi - lo + 1e-9), 0, 1)

    # bar features → novelty → section boundaries on phrase grid
    bar_t = np.append(downbeats, min(dur, downbeats[-1] + 4 * period))
    cent = librosa.feature.spectral_centroid(S=S, sr=sr)[0]
    feats = []
    for a, b in zip(bar_t[:-1], bar_t[1:]):
        m = (rtimes >= a) & (rtimes < b)
        mo = (otimes >= a) & (otimes < b)
        feats.append([rms[m].mean() if m.any() else 0, onset[mo].mean() if mo.any() else 0,
                      cent[m].mean() if m.any() else 0, low[m].mean() if m.any() else 0])
    F = np.array(feats)
    F = (F - F.mean(axis=0)) / (F.std(axis=0) + 1e-9)
    nb = len(F)
    nov = np.zeros(nb)
    K = 4
    for i in range(K, nb - K + 1):
        nov[i] = np.linalg.norm(F[i:i + K].mean(axis=0) - F[i - K:i].mean(axis=0))
    bounds = [0]
    cand = sorted([(nov[i], i) for i in range(4, nb - 3)], reverse=True)
    thr = np.percentile(nov[nov > 0], 60) if (nov > 0).any() else 1e9
    for v, i in cand:
        if v < thr:
            break
        if all(abs(i - b) >= 4 for b in bounds):
            bounds.append(i)
    bounds = sorted(set(bounds + [nb]))
    bar_energy = np.array([be_n[(beats >= a) & (beats < b)].mean() if ((beats >= a) & (beats < b)).any() else 0
                           for a, b in zip(bar_t[:-1], bar_t[1:])])
    sections = []
    for a, b in zip(bounds[:-1], bounds[1:]):
        e = float(bar_energy[a:b].mean()) if b > a else 0.0
        sections.append({"start": round(float(bar_t[a]), 3), "end": round(float(bar_t[b]), 3), "bars": int(b - a),
                         "energy": round(e, 3)})
    if sections:
        q1, q2 = np.percentile([s["energy"] for s in sections], [33, 66])
        for s in sections:
            s["level"] = "high" if s["energy"] >= q2 and s["energy"] > 0.45 else ("low" if s["energy"] <= q1 else "mid")
    # climax = the drop: first bar where 4-bar mean energy reaches 90% of the song's max 4-bar mean
    if len(bar_energy) >= 6:
        roll = np.convolve(bar_energy, np.ones(4) / 4, mode="valid")
        k = int(np.argmax(roll >= 0.9 * roll.max()))
        climax = float(bar_t[k])
        # snap to the nearest section boundary within 4 bars (the drop is where the section changes)
        bnds = [s["start"] for s in sections[1:]]
        near = [b for b in bnds if abs(b - climax) <= 4 * period * 4]
        if near:
            climax = min(near, key=lambda b: abs(b - climax))
    else:
        high = [s for s in sections if s["level"] == "high"]
        climax = high[0]["start"] if high else float(beats[int(len(beats) * 0.6)])

    # real ending: last downbeat before energy drops to the tail
    tail_db = float(beats[-1])
    res = {
        "file": str(path),
        "duration": round(dur, 3),
        "tempo": round(tempo, 2),
        "beat_period": round(period, 4),
        "steady_grid": grid is not None,
        "steady_ratio": round(steady_ratio, 3),
        "phase": phase,
        "beats": [round(float(b), 4) for b in beats],
        "downbeats": [round(float(b), 4) for b in downbeats],
        "beat_energy": [round(float(e), 3) for e in be_n],
        "bar_energy": [round(float(e), 3) for e in bar_energy],
        "phrases": [round(float(downbeats[i]), 4) for i in range(0, len(downbeats), 4)],
        "sections": sections,
        "climax": round(float(climax), 3),
        "last_beat": round(tail_db, 3),
    }
    if cache:
        save_json(cache, res)
    log(f"음악 분석: {tempo:.1f} BPM, 박 {len(beats)}개, 마디 {len(downbeats)}개, 섹션 {len(sections)}개, 클라이맥스 {climax:.1f}s")
    return res


def plan_music_edit(m: dict, target: float | None, tolerance_bars: float = 1.0, allow_backtime: bool = True,
                    snap: str = "phrase") -> dict:
    """Decide how to fit the song to the target length.

    Returns {"segments": [[src_a, src_b], ...], "duration": out_len, "mode": "full|backtime|head_fade",
             "beats": [...], "downbeats": [...], "sections": [...], "climax": t} in OUTPUT time.
    """
    dur = m["duration"]
    beats = np.array(m["beats"])
    downs = np.array(m["downbeats"])
    bar = 4 * m["beat_period"]

    def remap(segs):
        out_beats, out_downs, out_secs = [], [], []
        off = 0.0
        for a, b in segs:
            out_beats += [x - a + off for x in beats if a <= x < b - 1e-3]
            out_downs += [x - a + off for x in downs if a <= x < b - 1e-3]
            for s in m["sections"]:
                sa, sb = max(s["start"], a), min(s["end"], b)
                if sb - sa > bar * 0.9:
                    out_secs.append({**s, "start": round(sa - a + off, 3), "end": round(sb - a + off, 3)})
            off += b - a
        clim = m["climax"]
        cl_out = None
        off = 0.0
        for a, b in segs:
            if a <= clim < b:
                cl_out = clim - a + off
            off += b - a
        if cl_out is None:
            highs = [s for s in out_secs if s.get("level") == "high"]
            cl_out = highs[0]["start"] if highs else off * 0.6
        return [round(x, 4) for x in out_beats], [round(x, 4) for x in out_downs], out_secs, round(cl_out, 3), off

    if not target or dur <= target + bar:
        segs = [[0.0, dur]]
        b_, d_, s_, c_, L = remap(segs)
        return {"segments": segs, "duration": round(L, 3), "mode": "full", "beats": b_, "downbeats": d_,
                "sections": s_, "climax": c_}

    phrases = [x for x in m["phrases"]]
    best = None
    if not allow_backtime:  # source has no real ending (e.g. a recording cut mid-song) → fade at a phrase
        if snap == "downbeat":  # first downbeat at/after the target (content length decides)
            end = float(min([d for d in downs if d >= target - 0.05] or [downs[-1]]))
        else:
            near = [p for p in phrases if abs(p - target) <= 2 * bar] or list(downs)
            end = float(min(near, key=lambda x: abs(x - target)))
        segs = [[0.0, end]]
        b_, d_, s_, c_, L = remap(segs)
        return {"segments": segs, "duration": round(L, 3), "mode": "head_fade", "beats": b_, "downbeats": d_,
                "sections": s_, "climax": c_}
    tail_min = 8 * bar
    for a in phrases:
        if a < target * 0.35:
            continue
        for b in downs:
            if b <= a or dur - b < tail_min:
                continue
            out_len = a + (dur - b)
            err = abs(out_len - target)
            if err > tolerance_bars * bar:
                continue
            ea = float(np.interp(a, beats, m["beat_energy"]))
            eb = float(np.interp(b, beats, m["beat_energy"]))
            on_phrase = 0.0 if any(abs(b - p) < 0.05 for p in phrases) else 0.5
            cost = err / bar + 2.0 * abs(ea - eb) + on_phrase
            if best is None or cost < best[0]:
                best = (cost, a, b)
    if best:
        _, a, b = best
        segs = [[0.0, float(a)], [float(b), dur]]
        b_, d_, s_, c_, L = remap(segs)
        return {"segments": segs, "duration": round(L, 3), "mode": "backtime", "beats": b_, "downbeats": d_,
                "sections": s_, "climax": c_}
    # fallback: cut at a downbeat near target and fade out over the last bar
    end = float(downs[np.argmin(np.abs(downs - target))])
    segs = [[0.0, end]]
    b_, d_, s_, c_, L = remap(segs)
    return {"segments": segs, "duration": round(L, 3), "mode": "head_fade", "beats": b_, "downbeats": d_,
            "sections": s_, "climax": c_}


def render_music_edit(src: Path, plan: dict, out: Path, fade_out: float = 0.0) -> Path:
    """Concatenate planned segments with 40ms crossfades on the downbeat joins."""
    segs = plan["segments"]
    inputs, filters = [], []
    for i, (a, b) in enumerate(segs):
        inputs += ["-ss", f"{a:.4f}", "-t", f"{b - a + (0.04 if i < len(segs) - 1 else 0):.4f}", "-i", str(src)]
        filters.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo[a{i}]")
    chain = "a0"
    for i in range(1, len(segs)):
        filters.append(f"[{chain}][a{i}]acrossfade=d=0.04:c1=tri:c2=tri[x{i}]")
        chain = f"x{i}"
    if plan["mode"] == "head_fade" or fade_out > 0:
        fo = fade_out or 2.5
        filters.append(f"[{chain}]afade=t=out:st={max(0, plan['duration'] - fo):.3f}:d={fo:.3f}[out]")
    else:
        filters.append(f"[{chain}]anull[out]")
    ffmpeg(*inputs, "-filter_complex", ";".join(filters), "-map", "[out]", "-c:a", "pcm_f32le", out)
    return out


def synthetic_grid(duration: float, bpm: float = 112.0) -> dict:
    """Beat grid when no music is supplied (keeps rhythm in the cut)."""
    p = 60.0 / bpm
    beats = list(np.arange(0, duration + 1e-6, p))
    downs = beats[::4]
    n = len(beats)
    energy = [float(0.3 + 0.6 * np.sin(np.pi * min(1, i / max(1, n - 1)) * 0.95) ** 2) for i in range(n)]
    return {"segments": [[0.0, duration]], "duration": duration, "mode": "none", "tempo": bpm,
            "beats": [round(b, 4) for b in beats], "downbeats": [round(b, 4) for b in downs],
            "beat_energy": energy, "sections": [], "climax": round(duration * 0.65, 3)}


# ---------------------------------------------------------------------------
# Sound effects (synthesized — no licensing issues). 예능식 레이어: 휙(전환), 뿅(자막), 쿵(정지)
# ---------------------------------------------------------------------------

def _sfx(kind: str, sr: int, rng) -> np.ndarray:
    if kind == "whoosh":
        n = int(0.42 * sr)
        t = np.arange(n) / sr
        x = rng.standard_normal(n).astype(np.float32)
        # sweeping one-pole low-pass (bright in the middle) + swelling envelope
        cut = 0.02 + 0.5 * np.sin(np.pi * t / t[-1]) ** 2
        y = np.zeros(n, np.float32)
        acc = 0.0
        for i in range(n):
            acc += cut[i] * (x[i] - acc)
            y[i] = acc
        env = np.sin(np.pi * np.clip(t / t[-1], 0, 1)) ** 1.5
        return y / (np.abs(y).max() + 1e-9) * env * 0.5
    if kind == "pop":
        n = int(0.14 * sr)
        t = np.arange(n) / sr
        f = 900 * np.exp(-t * 18) + 380
        y = np.sin(2 * np.pi * np.cumsum(f) / sr) * np.exp(-t * 32)
        return (y * 0.45).astype(np.float32)
    if kind == "thud":
        n = int(0.35 * sr)
        t = np.arange(n) / sr
        f = 120 * np.exp(-t * 9) + 45
        y = np.sin(2 * np.pi * np.cumsum(f) / sr) * np.exp(-t * 11)
        return (y * 0.7).astype(np.float32)
    raise ValueError(kind)


def make_sfx_track(events: list[dict], total: float, out: Path, sr: int = 48000) -> Path:
    """events: [{"type": "whoosh|pop|thud", "t": seconds (peak/contact time), "gain_db": -6}]"""
    import soundfile as sf

    rng = np.random.default_rng(3)
    track = np.zeros(int(total * sr) + sr, np.float32)
    lead = {"whoosh": 0.21, "pop": 0.0, "thud": 0.0}  # whoosh peak sits on the cut
    for ev in events:
        s = _sfx(ev["type"], sr, rng) * (10 ** (float(ev.get("gain_db", 0)) / 20))
        i = int(max(0.0, ev["t"] - lead.get(ev["type"], 0)) * sr)
        j = min(len(track), i + len(s))
        track[i:j] += s[: j - i]
    track = track[: int(total * sr)]
    sf.write(str(out), np.stack([track, track], axis=1), sr, subtype="FLOAT")
    return out


# ---------------------------------------------------------------------------
# Temp guide track (임시 가이드 음악) — 실제 BGM이 오기 전 초안 리듬용. 납품용 아님.
# ---------------------------------------------------------------------------

def make_temp_music(out: Path, bpm: float = 116.0, duration: float = 90.0, seed: int = 7) -> Path:
    sr = 44100
    rng = np.random.default_rng(seed)
    beat = 60.0 / bpm
    bar = 4 * beat
    n_bars = max(8, int(round(duration / bar)))
    # structure (bars): intro 20% · build 30% · peak 35% · outro rest
    b_intro = max(4, int(round(n_bars * 0.2 / 4)) * 4)
    b_build = max(4, int(round(n_bars * 0.3 / 4)) * 4)
    b_peak = max(4, int(round(n_bars * 0.35 / 4)) * 4)
    b_outro = max(2, n_bars - b_intro - b_build - b_peak)
    total = (b_intro + b_build + b_peak + b_outro) * bar + 2.5
    N = int(total * sr)
    mix = np.zeros(N, np.float32)
    t_all = np.arange(N) / sr

    def add(sig, start):
        i = int(start * sr)
        if i >= N:
            return
        j = min(N, i + len(sig))
        mix[i:j] += sig[: j - i]

    def kick(gain=1.0):
        t = np.arange(int(0.35 * sr)) / sr
        f = 45 + 95 * np.exp(-t * 28)
        return (np.sin(2 * np.pi * np.cumsum(f) / sr) * np.exp(-t * 9) * gain).astype(np.float32)

    def noise_burst(length, decay, hp=True, gain=1.0):
        x = rng.standard_normal(int(length * sr)).astype(np.float32)
        if hp:
            x = np.diff(x, prepend=0)
        t = np.arange(len(x)) / sr
        return x * np.exp(-t * decay) * gain

    def tone(freq, length, gain, harmonics=(1, 0.5, 0.25), attack=0.02, release=0.3):
        t = np.arange(int(length * sr)) / sr
        s = sum(a * np.sin(2 * np.pi * freq * (k + 1) * t) for k, a in enumerate(harmonics))
        env = np.minimum(1, t / attack) * np.minimum(1, np.maximum(0, (length - t) / release))
        return (s * env * gain).astype(np.float32)

    # I–V–vi–IV in C (C, G, Am, F)
    prog = [(261.63, 329.63, 392.00), (196.00, 246.94, 293.66), (220.00, 261.63, 329.63), (174.61, 220.00, 261.63)]
    roots = [65.41, 49.00, 55.00, 43.65]
    sections = [("intro", b_intro), ("build", b_build), ("peak", b_peak), ("outro", b_outro)]
    bar_i = 0
    for name, nb in sections:
        for k in range(nb):
            t0 = bar_i * bar
            ch = prog[bar_i % 4]
            pad_gain = {"intro": 0.05, "build": 0.06, "peak": 0.07, "outro": 0.05}[name]
            for f in ch:
                add(tone(f, bar + 0.25, pad_gain, harmonics=(1, 0.3, 0.12), attack=0.3, release=0.6), t0)
            if name in ("build", "peak"):
                for e in range(8):  # eighth-note bass
                    add(tone(roots[bar_i % 4] * (2 if e % 2 and name == "peak" else 1), beat / 2 * 0.9, 0.16,
                             harmonics=(1, 0.6, 0.3), attack=0.005, release=0.08), t0 + e * beat / 2)
            for q in range(4):
                tq = t0 + q * beat
                if name == "peak" or (name == "build" and q in (0, 2)) or (name == "outro" and q == 0 and k < nb - 1):
                    add(kick(0.9 if name == "peak" else 0.75), tq)
                if name == "peak" and q in (1, 3):
                    add(noise_burst(0.18, 22, gain=0.22), tq)
                if name != "outro":
                    add(noise_burst(0.04, 90, gain=0.05 if name == "intro" else 0.07), tq + beat / 2)
                if name == "intro" and k >= nb - 2:  # riser into build
                    add(noise_burst(beat, 2, gain=0.02 * (q + 1)), tq)
            bar_i += 1
    # final hit with tail
    end_t = bar_i * bar
    add(kick(1.0), end_t)
    for f in prog[0]:
        add(tone(f, 2.4, 0.08, attack=0.005, release=2.0), end_t)
    mix = np.tanh(mix * 1.2) / np.tanh(1.2)
    mix = mix / (np.abs(mix).max() + 1e-9) * 0.7
    stereo = np.stack([mix, mix], axis=1)
    import soundfile as sf

    out.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out), stereo, sr, subtype="PCM_16")
    log(f"임시 가이드 음악 생성: {out.name} ({bpm} BPM, {total:.1f}s, intro/build/peak/outro = "
        f"{b_intro}/{b_build}/{b_peak}/{b_outro} bars)")
    return out
