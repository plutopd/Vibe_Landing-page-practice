"""Assemble: style preset + music grid + reviewed footage → first-cut EDL.

편집 순서 (실제 편집자의 작업 순서를 그대로 따름)
1. 음악 락: 곡 분석 → 목표 길이에 맞춰 백타이밍 편집 (없으면 임시 가이드 음악)
2. 구조: 스타일의 막(act) 비율을 음악의 프레이즈/클라이맥스에 스냅
3. 컷 그리드: 막마다 '샷당 박 수' 분포로 컷 포인트 생성 (같은 길이 3연속 금지)
4. 캐스팅: 각 슬롯에 가장 맞는 구간 배정
   - 역할(role) 일치, 별점, 기술 점수, 음악 에너지 ↔ 화면 에너지 매칭
   - 같은 클립 연속 금지(점프컷), 같은 샷 크기 3연속 금지, 사람 컷 비율 유지
   - 전개 구간은 촬영 시간순을 느슨하게 유지
   - 히어로 컷(★4~5)은 오프닝 첫 컷·클라이맥스 첫 박·엔딩에
5. 트림: 구간의 '피크'(움직임/소리/얼굴의 정점)가 컷 안에 들어오도록, 액션 중에 컷
6. 마감: 페이드 인/아웃, 막 전환, 타이틀·엔딩카드, 현장음 레벨
"""

from __future__ import annotations

import math
import random
from pathlib import Path

import numpy as np

from . import music as music_mod
from .edl import normalize, save_version, summary
from .review import load_review
from .util import AUDIO_EXTS, clamp, load_json, load_yaml, log, tc
from .workspace import STYLES_DIR, Job

PEOPLE_ROLES = {"people", "reaction", "audience", "stage", "crowd", "group", "interview", "activity", "arrival"}
OUTPUT_SIZES = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080), "4:5": (1080, 1350)}
STD_FPS = [23.976, 24.0, 25.0, 29.97, 30.0, 50.0, 59.94, 60.0]


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_style(name: str, ref_profile: dict | None = None, overrides: dict | None = None) -> dict:
    p = Path(name)
    if not p.suffix:
        p = STYLES_DIR / f"{name}.yaml"
    st = load_yaml(p)
    if not st:
        raise FileNotFoundError(f"스타일 없음: {p}")
    if ref_profile and ref_profile.get("style_overrides"):
        st = _deep_merge(st, ref_profile["style_overrides"])
        st["reference"] = ref_profile.get("name")
    if overrides:
        st = _deep_merge(st, overrides)
    return st


# ---------------------------------------------------------------------------
# candidates
# ---------------------------------------------------------------------------

def _runs_sec(ok: list[int], fps: float = 4.0) -> list[tuple[float, float]]:
    out, s = [], None
    for i, v in enumerate(ok):
        if v and s is None:
            s = i
        elif not v and s is not None:
            out.append((s / fps, i / fps))
            s = None
    if s is not None:
        out.append((s / fps, len(ok) / fps))
    return out


def _subtract(ranges, avoid):
    out = []
    for s, e in ranges:
        parts = [(s, e)]
        for a, b in avoid or []:
            nxt = []
            for x, y in parts:
                if b <= x or a >= y:
                    nxt.append((x, y))
                else:
                    if a > x:
                        nxt.append((x, a))
                    if b < y:
                        nxt.append((b, y))
            parts = nxt
        out += parts
    return out


def build_candidates(job: Job, cat: dict, review: dict, brief: dict) -> list[dict]:
    cands = []
    n_clips = max(1, len(cat["clips"]) - 1)
    exclude = {str(x).upper() for x in brief.get("exclude") or []}
    must = {str(x[0] if isinstance(x, list) else x).upper() for x in brief.get("must_include") or []}
    for cid, c in sorted(cat["clips"].items()):
        r = review.get(cid) or {}
        if r.get("keep") is False or cid in exclude:
            continue
        a = load_json(job.analysis / f"{cid}.json", default={}) or {}
        wins = c.get("windows", [])
        if not wins and not r.get("best"):
            continue
        spans = _runs_sec(a.get("series", {}).get("ok", []))
        if r.get("best"):
            ranges = [(float(s), float(e)) for s, e in r["best"]]
            from_review = True
        else:
            ranges = [(w["start"], w["end"]) for w in wins]
            from_review = False
        for s, e in _subtract(ranges, r.get("avoid")):
            if e - s < 0.6:
                continue
            ov = [w for w in wins if w["start"] < e and w["end"] > s]
            w = max(ov, key=lambda x: x.get("score", 0)) if ov else {}
            if c.get("photo"):
                span = (0.1, c["duration"] - 0.1)
            elif from_review:
                span = (max(0.0, s - 0.3), min(c["duration"], e + 0.3))
            else:
                span = next(((x, y) for x, y in spans if x <= s + 0.01 and y >= e - 0.01), (s, e))
            peak = w.get("peak", (s + e) / 2)
            if not s <= peak <= e:
                peak = (s + e) / 2
            rating = r.get("rating") or (1 + round(w.get("score", c.get("best_score", 0.3)) * 3))
            cands.append({
                "key": f"{cid}@{s:.2f}",
                "clip": cid, "start": s, "end": e, "span": span, "peak": peak,
                "score": float(w.get("score", c.get("best_score", 0.3))),
                "rating": int(rating),
                "roles": list(r.get("roles") or []),
                "type": r.get("type") or (w.get("auto_type") if w.get("auto_type") not in (None, "?") else None),
                "order": c.get("order", 0), "order_n": c.get("order", 0) / n_clips,
                "act_raw": float(w.get("act", 0.0)), "faces": int(w.get("faces", 0)),
                "face_area": float(w.get("face_area", 0.0)), "audio_event": bool(w.get("audio_event", False)),
                "focus": w.get("focus", [0.5, 0.5]), "fps": float(c.get("fps") or 30),
                "reviewed": bool(r.get("reviewed")), "desc": r.get("desc", ""), "must": cid in must,
                "clip_dur": float(c["duration"]), "group": c.get("group", cid), "photo": bool(c.get("photo")),
                "explicit": from_review,
            })
    if cands:
        acts = np.array([x["act_raw"] for x in cands])
        ranks = acts.argsort().argsort() / max(1, len(acts) - 1)
        for x, rk in zip(cands, ranks):
            x["motion"] = float(rk)
    return cands


def _auto_role_fit(c: dict, act: dict) -> float:
    """Role guess for unreviewed footage (fully automatic mode)."""
    aid = act["id"]
    o = c["order_n"]
    m = c["motion"]
    people = c["faces"] > 0
    if aid in ("hook", "tease"):
        return 0.5 * c["score"] + 0.3 * m + 0.2 * people
    if aid in ("venue", "arrival", "opening"):
        return 0.5 * (1 - o) + 0.3 * (1 - m) + 0.2 * (not people)
    if aid in ("program", "build"):
        return 1 - abs(o - 0.5) * 1.5 + 0.2 * people
    if aid in ("peak", "climax"):
        return 0.45 * m + 0.3 * c["audio_event"] + 0.25 * people
    if aid in ("outro", "closing", "title"):
        return 0.6 * o + 0.2 * (1 - m) + 0.2 * (c["faces"] >= 3)
    return 0.5


# ---------------------------------------------------------------------------
# structure
# ---------------------------------------------------------------------------

def _nearest(xs, t):
    xs = list(xs)
    return min(xs, key=lambda x: abs(x - t)) if xs else t


def plan_acts(style: dict, grid: dict, T: float) -> list[tuple[dict, float, float]]:
    acts = style["acts"]
    tot = sum(a["share"] for a in acts)
    downs = grid["downbeats"] or [0.0]
    phrases = downs[::4]
    bar = (downs[1] - downs[0]) if len(downs) > 1 else 2.0
    bounds = [0.0]
    acc = 0.0
    for k, act in enumerate(acts[:-1]):
        acc += act["share"] / tot
        nominal = acc * T
        nxt = acts[k + 1]
        if nxt.get("align_to") == "climax" and 0.35 * T <= grid["climax"] <= 0.85 * T:
            b = _nearest(downs, grid["climax"])
        else:
            near = [p for p in phrases if abs(p - nominal) <= 0.08 * T]
            b = _nearest(near, nominal) if near else _nearest(downs, nominal)
        b = max(b, bounds[-1] + 2 * bar)
        b = min(b, T - 2 * bar * (len(acts) - 1 - k))
        bounds.append(b)
    bounds.append(T)
    for i in range(1, len(bounds)):
        bounds[i] = max(bounds[i], bounds[i - 1] + 0.5)
    return [(act, bounds[i], bounds[i + 1]) for i, act in enumerate(acts)]


def plan_slots(act: dict, a: float, b: float, beats: list[float], style: dict, rng: random.Random,
               is_last_act: bool) -> list[dict]:
    pts = [x for x in beats if a + 1e-3 < x < b - 1e-3]
    pts = [a] + pts + [b]
    choices = {int(k): float(v) for k, v in act["beats_per_shot"].items()}
    ns, ws = list(choices), list(choices.values())
    slots, hist = [], []
    i = 0
    while i < len(pts) - 1:
        remaining = len(pts) - 1 - i
        if not slots and act.get("first_shot_beats"):
            n = int(act["first_shot_beats"])
        else:
            n = rng.choices(ns, ws)[0]
            if len(hist) >= 2 and hist[-1] == hist[-2] == n and len(ns) > 1:
                n = rng.choices([x for x in ns if x != n], [w for x, w in zip(ns, ws) if x != n])[0]
        n = max(1, min(n, remaining))
        if 0 < remaining - n < min(ns):
            n = remaining
        dur = pts[i + n] - pts[i]
        while dur < style["min_shot"] and i + n < len(pts) - 1:
            n += 1
            dur = pts[i + n] - pts[i]
        last = i + n >= len(pts) - 1
        while dur > style["max_shot"] and n > 1 and not (is_last_act and last):
            n = max(1, n // 2)
            dur = pts[i + n] - pts[i]
            last = i + n >= len(pts) - 1
        if dur < style["min_shot"] and slots:
            # leftover sliver at the end of the act → give it to the previous shot
            slots[-1]["end"] = pts[i + n]
            slots[-1]["beats"] += n
        else:
            slots.append({"start": pts[i], "end": pts[i + n], "beats": n, "act": act["id"]})
        hist.append(n)
        i += n
    if is_last_act and act.get("last_shot_beats") and len(slots) >= 2:
        want = int(act["last_shot_beats"])
        while len(slots) >= 2 and slots[-1]["beats"] < want:
            prev = slots.pop(-2)
            slots[-1] = {"start": prev["start"], "end": slots[-1]["end"], "beats": prev["beats"] + slots[-1]["beats"],
                         "act": act["id"]}
    return slots


# ---------------------------------------------------------------------------
# casting
# ---------------------------------------------------------------------------

def _trim_options(c: dict, slot_dur: float, speed: float) -> list[tuple[float, float]]:
    """Possible source ranges for this slot, best first: peak-centred, then other parts of the window/span.

    액션 중에 컷: 피크가 컷의 앞쪽 40% 지점에 오도록 배치(움직임이 시작된 뒤 들어가서, 끝나기 전에 나온다).
    """
    need = slot_dur * speed
    lo, hi = c["start"], c["end"]
    if hi - lo < need:
        deficit = need - (hi - lo)
        lo2 = max(c["span"][0], lo - deficit / 2)
        hi2 = min(c["span"][1], hi + deficit - (lo - lo2))
        lo2 = max(c["span"][0], hi2 - need)
        lo, hi = lo2, hi2
    if hi - lo < need - 1e-3:
        return []
    starts = [clamp(c["peak"] - 0.4 * need, lo, hi - need), lo, hi - need]
    step = max(0.5, need * 0.5)
    x = lo
    while x <= hi - need:
        starts.append(x)
        x += step
    seen, out = set(), []
    for s in starts:
        key = round(s, 2)
        if key not in seen:
            seen.add(key)
            out.append((round(s, 3), round(s + need, 3)))
    return out


def _overlaps(used: list[tuple[float, float]], s: float, e: float, margin: float = 0.4) -> bool:
    return any(s < b + margin and e > a - margin for a, b in used)


def _free_trim(c: dict, slot_dur: float, speed: float, used: list) -> tuple[float, float] | None:
    for s, e in _trim_options(c, slot_dur, speed):
        if not _overlaps(used, s, e):
            return s, e
    return None


def cast(slots: list[dict], acts: dict, cands: list[dict], style: dict, energy_at, out_fps: float,
         rng: random.Random, unique: bool = False) -> list[dict]:
    used_ranges: dict[str, list] = {}
    used_groups: set[str] = set()
    used_keys: set[str] = set()
    items = []
    n_clips = len({c["clip"] for c in cands}) or 1
    # 촬영 클립이 적고 길면(롱테이크 위주) 한 클립에서 여러 구간을 써야 한다
    max_uses = max(int(style.get("max_uses_per_clip", 2)), math.ceil(len(slots) / n_clips * 1.25))
    if unique:  # 겹침 없이: 클립당 1회, 같은 순간(그룹)도 1회
        max_uses = 1
    people_min = float(style.get("people_ratio_min", 0.5))
    sp_cfg = style.get("speed") or {}
    slow_roles = set(sp_cfg.get("slowmo_roles") or [])
    last_order: dict[str, int] = {}
    n_people = 0
    # reserve the ending hero for the very last slot (otherwise the first outro slot grabs it)
    reserved = None
    if slots and acts[slots[-1]["act"]].get("hero_last"):
        end_roles = {"group", "ending"}
        last_media = acts[slots[-1]["act"]].get("media")
        pool = [c for c in cands if set(c["roles"]) & end_roles and c["rating"] >= 4
                and not (last_media == "video" and c["photo"]) and not (last_media == "photo" and not c["photo"])]
        if pool:
            reserved = max(pool, key=lambda c: (c["rating"], "group" in c["roles"], c["score"]))["key"]
    for si, slot in enumerate(slots):
        act = acts[slot["act"]]
        sdur = slot["end"] - slot["start"]
        e_music = energy_at((slot["start"] + slot["end"]) / 2)
        first_in_act = si == 0 or slots[si - 1]["act"] != slot["act"]
        last_slot = si == len(slots) - 1
        hero = (first_in_act and act.get("hero_first")) or (last_slot and act.get("hero_last"))
        prev = items[-1] if items else None
        prev2 = items[-2] if len(items) >= 2 else None
        recent = [it["clip"] for it in items[-4:]]
        best = None
        for relax in (0, 1, 2):
            for c in cands:
                if reserved and (c["key"] == reserved) != last_slot:
                    continue
                media = act.get("media")
                if (media == "photo" and not c["photo"]) or (media == "video" and c["photo"]):
                    continue
                used = used_ranges.get(c["clip"], [])
                if unique:
                    # 같은 장면은 1회: 리뷰에서 고른 서로 다른 순간(best 구간)은 각각 1회씩 허용
                    if c["key"] in used_keys or (used and not c["explicit"]):
                        continue
                    if not used and c["group"] in used_groups:
                        continue
                elif len(used) >= max_uses and relax < 2:
                    continue
                speed = 1.0
                if (slow_roles & set(c["roles"])) and c["fps"] >= sp_cfg.get("slowmo_min_src_fps", 50) \
                        and sdur >= 1.2 and rng.random() < sp_cfg.get("slowmo_chance", 0.0):
                    speed = round(out_fps / c["fps"], 4)
                tr = _free_trim(c, sdur, speed, used)
                if tr is None and c["photo"]:  # a still with Ken Burns can be stretched freely
                    avail = c["span"][1] - c["span"][0]
                    speed = round(max(0.3, min(1.0, avail / sdur)), 4)
                    tr = _free_trim(c, sdur, speed, used)
                if tr is None and relax >= 1:
                    avail = c["span"][1] - c["span"][0]
                    if avail / sdur >= 0.8:
                        speed = round(min(1.0, avail / sdur), 4)
                        tr = _free_trim(c, sdur, speed, used)
                if tr is None:
                    continue
                s = 0.0
                if c["roles"]:
                    hit = [r for r in c["roles"] if r in act["roles"]]
                    if hit:
                        s += 3.0 * (1.0 if c["roles"][0] in act["roles"] else 0.8)
                        s += 0.4 * (len(act["roles"]) - act["roles"].index(hit[0])) / len(act["roles"])
                    elif relax == 0 or act.get("strict_roles"):
                        continue  # strict_roles: 블록 경계를 넘는 대체 캐스팅 금지
                    else:
                        s -= 2.0
                else:
                    s += 2.0 * _auto_role_fit(c, act)
                s += 1.4 * c["rating"] / 5 + 1.0 * c["score"]
                if hero:
                    s += 2.5 if c["rating"] >= 4 else -0.5
                s -= 1.2 * abs(c["motion"] - e_music)
                if prev and c["type"] and prev.get("type") == c["type"]:
                    s -= 0.8
                    if prev2 and prev2.get("type") == c["type"]:
                        s -= 2.0
                if prev and prev["clip"] == c["clip"]:
                    if relax < 2:
                        continue  # 같은 클립 연속 = 점프컷 → 역할 불일치보다 나쁘다
                    s -= 6.0
                elif c["clip"] in recent[-3:]:
                    if relax == 0:
                        continue  # 같은 클립은 최소 3컷 간격 (특히 훅에서 히어로 클립 반복 금지)
                    s -= 2.5
                elif c["clip"] in recent:
                    s -= 1.0
                if act.get("chronological") and c["clip"] in last_order:
                    pass
                if act.get("chronological") and last_order.get(slot["act"]) is not None:
                    back = last_order[slot["act"]] - c["order"]
                    if back > 0:
                        s -= 0.15 * min(8, back)
                if items and n_people / len(items) < people_min and (c["faces"] > 0 or set(c["roles"]) & PEOPLE_ROLES):
                    s += 0.6
                if c["audio_event"] and act.get("energy", 0.5) >= 0.7:
                    s += 0.5
                if c["must"] and c["clip"] not in used_ranges:
                    s += 5.0
                if c["photo"]:
                    s -= 0.6 if c["rating"] < 4 else 0.2  # 같은 조건이면 움직이는 영상 우선
                if speed < 0.999 and speed > 0.6 and not (slow_roles & set(c["roles"])) and not c["photo"]:
                    s -= 0.7  # stretched to fit — 감점
                s += rng.random() * 0.05  # tie-break
                if best is None or s > best[0]:
                    best = (s, c, tr, speed, relax)
            if best:
                break
        if not best:
            # 리듬 유지: 앞 컷을 슬롯만큼 연장할 수 있으면 연장, 아니면 비움(이후 resnap)
            if items:
                p = items[-1]
                cd = next((x["clip_dur"] for x in cands if x["clip"] == p["clip"]), 0)
                ext = sdur * p["speed"]
                if p["src_out"] + ext <= cd - 0.3:
                    p["src_out"] = round(p["src_out"] + ext, 3)
                    p["_slot"] = (p["_slot"][0], slot["end"])
                    p["reason"] += " · 연장"
                    log(f"  · 슬롯 {si + 1} ({slot['act']}): 후보 부족 → 앞 컷 연장")
                    continue
            log(f"  ! 슬롯 {si + 1} ({slot['act']}, {sdur:.2f}s): 맞는 클립이 없어 비워둠")
            continue
        s, c, (src_in, src_out), speed, relax = best
        used_ranges.setdefault(c["clip"], []).append((src_in, src_out))
        used_groups.add(c["group"])
        used_keys.add(c["key"])
        last_order[slot["act"]] = max(last_order.get(slot["act"], -1), c["order"])
        if c["faces"] > 0 or set(c["roles"]) & PEOPLE_ROLES:
            n_people += 1
        bits = [act.get("label", act["id"])]
        if c["roles"]:
            bits.append("/".join(c["roles"][:2]))
        if c["desc"]:
            bits.append(c["desc"][:28])
        bits.append(f"★{c['rating']}")
        if hero and c["rating"] >= 4:
            bits.append("히어로")
        if c["audio_event"]:
            bits.append("소리이벤트")
        if speed < 0.999:
            bits.append(f"슬로우×{speed:g}")
        if relax:
            bits.append("대체캐스팅")
        items.append({
            "clip": c["clip"], "src_in": src_in, "src_out": src_out, "speed": speed,
            "act": slot["act"], "beats": slot["beats"], "type": c["type"], "roles": c["roles"],
            "rating": c["rating"], "focus": c["focus"], "audio_event": c["audio_event"],
            "reason": " · ".join(bits), "_slot": (slot["start"], slot["end"]),
        })
    return items


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def _dominant_fps(cat: dict, clips: list[str]) -> float:
    fpss = [float(cat["clips"][c].get("fps") or 30) for c in clips]
    snapped = [min(STD_FPS, key=lambda s: abs(s - f)) for f in fpss]
    if not snapped:
        return 30.0
    vals, counts = np.unique(snapped, return_counts=True)
    fps = float(vals[np.argmax(counts)])
    if fps > 31:
        fps = 29.97 if abs(fps - 59.94) < 0.1 else 30.0
    return fps


def find_music(job: Job, brief: dict, explicit: str | None) -> Path | None:
    name = explicit or brief.get("music")
    if name:
        p = Path(name)
        if not p.is_absolute():
            p = job.music_dir / name if (job.music_dir / name).exists() else job.dir / name
        if not p.exists():
            raise FileNotFoundError(f"음악 파일 없음: {p}")
        return p
    files = sorted(p for p in job.music_dir.iterdir() if p.suffix.lower() in AUDIO_EXTS and not p.name.startswith("_"))
    return files[0] if files else None


def assemble(job: Job, style_name: str | None = None, duration: float | None = None, music: str | None = None,
             ref: str | None = None, seed: int | None = None, aspect: str | None = None,
             temp_music: bool = True) -> int:
    cat = job.catalog()
    brief = job.brief()
    review = load_review(job)
    ref_profile = None
    if ref:
        rp = Path(ref)
        if not rp.exists():
            rp = job.reference_dir / ref / "profile.yaml"
        ref_profile = load_yaml(rp)
    style = load_style(style_name or brief.get("style") or "sketch", ref_profile)
    rng = random.Random(seed if seed is not None else style.get("seed", 7))
    target = float(duration or brief.get("duration") or style.get("duration", 90))
    aspect = aspect or brief.get("aspect") or "16:9"

    # 1) music lock
    mpath = find_music(job, brief, music)
    temp = False
    if mpath is None and temp_music:
        mpath = job.music_dir / f"_temp_guide_{int(style.get('default_bpm', 112))}bpm_{int(target)}s.wav"
        if not mpath.exists():
            music_mod.make_temp_music(mpath, bpm=float(style.get("default_bpm", 112)), duration=target)
        temp = True
    if mpath:
        m = music_mod.analyze_music(mpath, cache=job.music_dir / f"{mpath.stem}.beats.json")
        plan = music_mod.plan_music_edit(m, target)
        grid = {"beats": plan["beats"], "downbeats": plan["downbeats"], "climax": plan["climax"],
                "sections": plan["sections"], "tempo": m["tempo"]}
        T = plan["duration"]

        def energy_at(t, _plan=plan, _m=m):
            off = 0.0
            for a, b in _plan["segments"]:
                if t < off + (b - a):
                    return float(np.interp(a + (t - off), _m["beats"], _m["beat_energy"]))
                off += b - a
            return float(_m["beat_energy"][-1])
        log(f"음악: {mpath.name} — {m['tempo']:.0f} BPM, 편집 모드 {plan['mode']}, 길이 {tc(T)}"
            + (" (임시 가이드 음악)" if temp else ""))
    else:
        g = music_mod.synthetic_grid(target, float(style.get("default_bpm", 112)))
        grid = {"beats": g["beats"], "downbeats": g["downbeats"], "climax": g["climax"], "sections": [],
                "tempo": g["tempo"]}
        T, plan, m = target, None, None

        def energy_at(t, _g=g):
            return float(np.interp(t, _g["beats"], _g["beat_energy"]))

    # 2) structure + 3) cut grid
    act_plan = plan_acts(style, grid, T)
    acts = {a["id"]: a for a in style["acts"]}
    slots = []
    for k, (act, a, b) in enumerate(act_plan):
        slots += plan_slots(act, a, b, grid["beats"], style, rng, is_last_act=k == len(act_plan) - 1)

    # 4) casting + 5) trims
    cands = build_candidates(job, cat, review, brief)
    if not cands:
        raise RuntimeError("사용 가능한 후보 구간이 없습니다. analyze 결과/ review.yaml 의 keep 설정을 확인하세요.")
    out_fps = brief.get("fps")
    if out_fps in (None, "", "auto"):
        out_fps = _dominant_fps(cat, sorted({c["clip"] for c in cands}))
    out_fps = float(out_fps)
    unique = bool(brief.get("unique")) or bool(style.get("unique"))
    items = cast(slots, acts, cands, style, energy_at, out_fps, rng, unique=unique)

    # chronological: strict → keep the cut grid, but reorder the chosen shots inside the act by shoot time
    clip_dur = {c["clip"]: c["clip_dur"] for c in cands}
    order_of = {c["clip"]: c["order"] for c in cands}
    for act in style["acts"]:
        if act.get("chronological") != "strict":
            continue
        idx = [i for i, it in enumerate(items) if it["act"] == act["id"]]
        durs = [(items[i]["src_out"] - items[i]["src_in"]) / items[i]["speed"] for i in idx]
        srcs = sorted((items[i] for i in idx), key=lambda it: (order_of[it["clip"]], it["src_in"]))
        for pos, it, d in zip(idx, srcs, durs):
            it = dict(it)
            need = d * it["speed"]
            it["src_out"] = it["src_in"] + need
            if it["src_out"] > clip_dur[it["clip"]] - 0.05:
                it["src_out"] = clip_dur[it["clip"]] - 0.05
                it["src_in"] = max(0.0, it["src_out"] - need)
            items[pos] = it

    # keep the cut points on the grid even if a slot was dropped
    for i, it in enumerate(items):
        a, b = it.pop("_slot")
        it["id"] = f"S{i + 1:02d}"
    # beat offset: shift every interior cut a frame early
    off = float(style.get("beat_offset_frames", 0)) / out_fps
    if off and len(items) > 1:
        for i in range(len(items) - 1):
            it = items[i]
            new_out = it["src_out"] + off * it["speed"]
            if new_out - it["src_in"] > 0.3:
                it["src_out"] = round(new_out, 4)
                nxt = items[i + 1]
                nxt["src_in"] = round(max(0.0, nxt["src_in"] + off * nxt["speed"]), 4)

    # 6) finishing: transitions, audio, titles
    tr = style.get("transitions") or {}
    if items:
        if (tr.get("start") or {}).get("type", "cut") != "cut":
            items[0]["transition_in"] = dict(tr["start"])
        if (tr.get("end") or {}).get("type", "cut") != "cut":
            items[-1]["transition_out"] = dict(tr["end"])
        ac = tr.get("act_change") or {}
        if ac.get("type", "cut") != "cut":
            for i in range(1, len(items)):
                if items[i]["act"] != items[i - 1]["act"]:
                    items[i]["transition_in"] = dict(ac)
    au = style.get("audio") or {}
    for it in items:
        it["nat_db"] = float(au.get("nat_gain_db", -22))
        ups = [au.get("nat_up", {}).get(r) for r in it["roles"] if r in (au.get("nat_up") or {})]
        if ups and it.get("audio_event"):
            it["nat_db"] = float(max(ups))
        if "interview" in it["roles"]:
            it["soundbite"] = True
            it["nat_db"] = float(au.get("soundbite_gain_db", 0))

    titles = []
    beat = 60.0 / float(grid["tempo"] or 112)
    to = (style.get("titles") or {}).get("opening")
    if brief.get("title") and to:
        hook_start = next((a for act, a, b in act_plan if act["id"] == to.get("act")), 0.0)
        bts = [b for b in grid["beats"] if b >= hook_start]
        st_t = bts[min(len(bts) - 1, int(to.get("start_beat", 2)))] if bts else 0.8
        need = 1.2 + 0.09 * len(brief["title"] + brief.get("subtitle", ""))
        en_t = max(st_t + to.get("dur_beats", 8) * beat, st_t + need)
        titles.append({"text": brief["title"], "sub": brief.get("subtitle", ""), "start": round(st_t, 3),
                       "end": round(en_t, 3), "style": to.get("style", "title")})
    te = (style.get("titles") or {}).get("ending")
    if te and (brief.get("ending_text") or brief.get("logo") or brief.get("title")):
        d = float(te.get("dur", 3.0))
        titles.append({"text": brief.get("ending_text") or brief.get("title"), "sub": brief.get("subtitle", ""),
                       "logo": brief.get("logo", ""), "start": round(max(0, T - d - 0.4), 3), "end": round(T - 0.2, 3),
                       "style": te.get("style", "endcard")})

    w, h = OUTPUT_SIZES.get(aspect, (1920, 1080))
    edl = {
        "job": job.name,
        "style": style["name"],
        "style_label": style.get("label"),
        "reference": style.get("reference"),
        "target_duration": target,
        "min_shot": style.get("min_shot"),
        "beat_offset_frames": style.get("beat_offset_frames", 0),
        "output": {"aspect": aspect, "width": w, "height": h, "fps": out_fps},
        "music": None if not mpath else {
            "file": str(mpath.relative_to(job.dir)) if mpath.is_relative_to(job.dir) else str(mpath),
            "temp": temp, "tempo": m["tempo"], "plan": {"segments": plan["segments"], "mode": plan["mode"]},
            "duration": T, "beats": grid["beats"], "downbeats": grid["downbeats"], "climax": grid["climax"],
            "gain_db": float(au.get("music_gain_db", 0)),
        },
        "grid": None if mpath else {"beats": grid["beats"], "downbeats": grid["downbeats"], "tempo": grid["tempo"]},
        "acts": [{"id": act["id"], "label": act.get("label"), "start": round(a, 3), "end": round(b, 3)} for act, a, b in act_plan],
        "audio": {k: au.get(k) for k in ("nat_gain_db", "duck_db", "target_lufs", "true_peak")},
        "grade": dict(style.get("grade") or {"preset": "none"}),
        "titles": titles,
        "items": items,
    }
    normalize(edl)
    v = save_version(job, edl, [f"자동 초안 — 스타일 {style.get('label')}"
                                + (f", 레퍼런스 {style['reference']}" if style.get("reference") else "")
                                + (", 임시 가이드 음악" if temp else "")], parent=None)
    rev_n = sum(1 for c in cands if c["reviewed"])
    log(f"EDL v{v:03d}: 컷 {len(items)}개, {tc(edl['duration'])} (목표 {tc(target)}), "
        f"후보 {len(cands)}개 중 리뷰됨 {rev_n}개, {out_fps:g}fps {w}x{h}")
    return v


def describe(job: Job, version: int | None = None) -> str:
    from .edl import load
    return summary(load(job, version))
