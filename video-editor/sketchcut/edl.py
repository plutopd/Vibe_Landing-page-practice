"""EDL (Edit Decision List) — 모든 수정 라운드의 단일 진실 원천.

- 렌더는 EDL만 보고 결정적으로 다시 만들 수 있다 (비파괴 편집).
- 샷 ID(S01, S02 …)는 버전이 바뀌어도 유지된다 → "S07 빼줘" 피드백이 다음 버전에서도 통한다.
  화면 순서 번호(#1, #2 …)는 매 버전 다시 매겨진다. 초안 영상에는 둘 다 번인된다.
- 수정은 연산(ops)으로 적용하고, 새 버전 파일(edl_vNNN.json)과 변경 이력이 남는다.

수정 문법 (세미콜론/줄바꿈으로 여러 개):
  remove S07                     # 삭제        (#3 처럼 화면 번호도 가능)
  move S07 after S12             # 이동 (before / to 3)
  swap S03 S05                   # 순서 교체
  trim S04 in+0.5 out-0.3        # 앞/뒤 다듬기(초) — 소스 기준
  slip S04 +1.0                  # 길이 유지, 소스 구간만 이동
  dur S01 3.0                    # 길이 지정 (리플)
  replace S06 C012 @3.2          # 다른 클립으로 교체 (@소스시작초, 생략 시 자동)
  insert after S10 C015 @4.0 2.5 # 새 컷 삽입 (클립, 시작초, 길이)
  transition S02 dissolve 0.5    # S02 들어올 때 전환 (cut|dissolve|dip_white|fade_black)
  speed S05 0.5                  # 속도 (0.5 = 슬로모션)
  grade all warm_film            # 색 프리셋 (all 또는 샷 ID)
  nat S05 -6                     # 현장음 레벨(dB)
  soundbite S05 on               # 원음(멘트) 살리고 음악 덕킹
  focus S05 0.3 0.5              # 세로/정사각 크롭 시 중심(0~1)
  title "2026 OO 페스티벌" 1.0 4.0  # 타이틀 추가 (텍스트, 시작, 끝)
  caption S28 "털썩" 0.5 0.25     # 예능 자막 (텍스트, 화면 x y 0~1)
  freeze S28 0.6                 # 끝부분 정지 + 펀치인
  zoom S28 1.2                   # 정적 펀치인
  chapter S20 "코끼리코 대회" "부제"  # 챕터 카드
  transition S20 whip 0.3        # whip | zoom 전환도 가능
  resnap                         # 순서 바꾼 뒤 컷을 다시 박자에 맞춤
"""

from __future__ import annotations

import copy
import re
import shlex
from datetime import datetime

from .util import load_json, save_json, tc
from .workspace import Job

TRANSITIONS = {"cut", "dissolve", "dip_white", "fade_black", "whip", "zoom"}
XFADE = {"dissolve": "fade", "whip": "slideleft", "zoom": "zoomin"}  # transitions rendered by blending two shots


# ---------------------------------------------------------------------------
# core
# ---------------------------------------------------------------------------

def normalize(edl: dict) -> dict:
    """Recompute durations and frame-quantized record times."""
    fps = float(edl["output"]["fps"])
    t = 0.0
    for i, it in enumerate(edl["items"]):
        sp = float(it.get("speed", 1.0) or 1.0)
        it["speed"] = sp
        it["dur"] = round((it["src_out"] - it["src_in"]) / sp + float(it.get("freeze", 0) or 0), 4)
        it["rec_in"] = round(round(t * fps) / fps, 4)
        t += it["dur"]
        it["rec_out"] = round(round(t * fps) / fps, 4)
        it["n"] = i + 1
    edl["duration"] = round(t, 3)
    return resolve_overlays(edl)


def resolve_overlays(edl: dict) -> dict:
    """Chapters anchored to shot IDs → absolute times; 'auto' SFX from transitions, captions, freezes."""
    items = {it["id"]: it for it in edl["items"]}
    for ch in edl.get("chapters", []):
        if ch.get("at_id") in items:
            ch["start"] = round(items[ch["at_id"]]["rec_in"] + 0.15, 3)
            ch["end"] = round(ch["start"] + float(ch.get("dur", 1.8)), 3)
    if edl.get("sfx_auto"):
        ev = []
        for it in edl["items"]:
            tr = (it.get("transition_in") or {}).get("type")
            if tr in ("whip", "zoom", "dip_white"):
                ev.append({"type": "whoosh", "t": it["rec_in"], "gain_db": -2})
            if it.get("freeze"):
                ev.append({"type": "thud", "t": it["rec_out"] - float(it["freeze"]), "gain_db": -4})
        for c in edl.get("captions", []):
            if c.get("id") in items:
                ev.append({"type": "pop", "t": items[c["id"]]["rec_in"] + float(c.get("at", 0.12)), "gain_db": -3})
        for ch in edl.get("chapters", []):
            if "start" in ch and ch.get("style") != "type":  # 시네마틱 타이핑 챕터에는 뿅 효과음 없음
                ev.append({"type": "pop", "t": ch["start"], "gain_db": -5})
        edl["sfx"] = sorted(ev, key=lambda e: e["t"])
    return edl


def validate(edl: dict, catalog: dict) -> list[str]:
    errs = []
    ids = set()
    for it in edl["items"]:
        if it["id"] in ids:
            errs.append(f"중복 ID {it['id']}")
        ids.add(it["id"])
        c = catalog["clips"].get(it["clip"])
        if not c:
            errs.append(f"{it['id']}: 없는 클립 {it['clip']}")
            continue
        if it["src_in"] < 0 or it["src_out"] > c["duration"] + 1e-3:
            errs.append(f"{it['id']}: 소스 범위 {it['src_in']:.2f}–{it['src_out']:.2f} 가 클립 길이 {c['duration']:.2f} 를 벗어남")
        if it["src_out"] - it["src_in"] < 0.1:
            errs.append(f"{it['id']}: 길이가 너무 짧음")
        tr = (it.get("transition_in") or {}).get("type", "cut")
        if tr not in TRANSITIONS:
            errs.append(f"{it['id']}: 알 수 없는 전환 {tr}")
    return errs


def save_version(job: Job, edl: dict, changes: list[str], parent: int | None) -> int:
    v = (job.latest_edl_version() or 0) + 1
    edl = normalize(edl)
    edl["version"] = v
    edl["parent"] = parent
    edl["created"] = datetime.now().isoformat(timespec="seconds")
    edl["changes"] = changes
    save_json(job.edl_path(v), edl)
    job.log(f"\n## v{v:03d} — {edl['created']}\n" + "\n".join(f"- {c}" for c in changes) +
            f"\n- 길이 {tc(edl['duration'])}, 컷 {len(edl['items'])}개, 스타일 {edl.get('style')}\n")
    return v


def load(job: Job, version: int | None = None) -> dict:
    v = version or job.latest_edl_version()
    if not v:
        raise FileNotFoundError("EDL이 없습니다. 먼저 `assemble` 을 실행하세요.")
    return load_json(job.edl_path(v))


def summary(edl: dict) -> str:
    rows = ["| # | ID | 구간 | 클립 | 소스 in–out | 길이 | 타임라인 | 메모 |", "|---|---|---|---|---|---|---|---|"]
    for it in edl["items"]:
        tr = (it.get("transition_in") or {}).get("type", "cut")
        sp = f" ×{it['speed']:g}" if it.get("speed", 1) != 1 else ""
        rows.append(
            f"| {it['n']} | {it['id']} | {it.get('act', '')} | {it['clip']} | {it['src_in']:.2f}–{it['src_out']:.2f}{sp} | "
            f"{it['dur']:.2f}s | {tc(it['rec_in'])} | {('[' + tr + '] ') if tr != 'cut' else ''}{it.get('reason', '')} |"
        )
    return "\n".join(rows)


# ---------------------------------------------------------------------------
# ops
# ---------------------------------------------------------------------------

def _idx(edl: dict, ref: str) -> int:
    ref = ref.strip()
    if ref.startswith("#"):
        k = int(ref[1:]) - 1
        if not 0 <= k < len(edl["items"]):
            raise KeyError(f"화면 번호 {ref} 없음")
        return k
    for i, it in enumerate(edl["items"]):
        if it["id"].lower() == ref.lower():
            return i
    raise KeyError(f"샷 {ref} 없음")


def _new_id(edl: dict) -> str:
    n = max([int(re.sub(r"\D", "", it["id"]) or 0) for it in edl["items"]] + [0]) + 1
    return f"S{n:02d}"


def _clip_dur(catalog: dict, cid: str) -> float:
    return float(catalog["clips"][cid]["duration"])


def _default_in(catalog: dict, cid: str, need: float) -> float:
    c = catalog["clips"][cid]
    wins = sorted(c.get("windows", []), key=lambda w: -w.get("score", 0))
    if wins:
        w = wins[0]
        return max(w["start"], min(w["peak"] - need * 0.4, w["end"] - need))
    return max(0.0, (c["duration"] - need) / 2)


def resnap(edl: dict, min_shot: float = 0.6) -> None:
    grid = (edl.get("music") or {}).get("beats") or (edl.get("grid") or {}).get("beats")
    if not grid:
        return
    fps = float(edl["output"]["fps"])
    off = float(edl.get("beat_offset_frames", 0)) / fps
    beats = [b + off for b in grid if b + off > 0]
    target_total = (edl.get("music") or {}).get("duration") or edl.get("target_duration")
    t = 0.0
    items = edl["items"]
    for i, it in enumerate(items):
        sp = it.get("speed", 1.0)
        if i == len(items) - 1 and target_total:
            end = float(target_total)
        elif it.get("lock_dur"):  # editor asked for an exact length (e.g. "2s"); the next cut re-snaps
            end = t + it["dur"]
        else:
            want = t + it["dur"]
            cands = [b for b in beats if b >= t + min_shot]
            end = min(cands, key=lambda b: abs(b - want)) if cands else want
        new_dur = max(min_shot, end - t)
        need = max(0.1, new_dur - float(it.get("freeze", 0) or 0)) * sp
        cd = it.get("_clip_dur", 1e9)
        it["src_out"] = it["src_in"] + need
        if it["src_out"] > cd:
            it["src_out"] = cd
            it["src_in"] = max(0.0, cd - need)
        it["dur"] = new_dur
        t = end


def apply_ops(edl: dict, ops: list[dict], catalog: dict) -> tuple[dict, list[str]]:
    edl = copy.deepcopy(edl)
    log = []
    for it in edl["items"]:
        it["_clip_dur"] = _clip_dur(catalog, it["clip"])
    for op in ops:
        kind = op["op"]
        items = edl["items"]
        if kind == "remove":
            i = _idx(edl, op["id"])
            gone = items.pop(i)
            log.append(f"{gone['id']}({gone['clip']}) 삭제")
        elif kind == "move":
            i = _idx(edl, op["id"])
            it = items.pop(i)
            if "to" in op:
                j = max(0, min(len(items), int(op["to"]) - 1))
            elif "after" in op:
                j = _idx(edl, op["after"]) + 1
            else:
                j = _idx(edl, op["before"])
            items.insert(j, it)
            log.append(f"{it['id']} 이동 → {j + 1}번째")
        elif kind == "swap":
            a, b = _idx(edl, op["a"]), _idx(edl, op["b"])
            items[a], items[b] = items[b], items[a]
            log.append(f"{items[b]['id']} ↔ {items[a]['id']} 순서 교체")
        elif kind == "trim":
            it = items[_idx(edl, op["id"])]
            it["src_in"] = max(0.0, it["src_in"] + float(op.get("in", 0)))
            it["src_out"] = min(it["_clip_dur"], it["src_out"] + float(op.get("out", 0)))
            log.append(f"{it['id']} 트림 in{float(op.get('in', 0)):+.2f} out{float(op.get('out', 0)):+.2f}")
        elif kind == "slip":
            it = items[_idx(edl, op["id"])]
            by = float(op["by"])
            length = it["src_out"] - it["src_in"]
            it["src_in"] = max(0.0, min(it["_clip_dur"] - length, it["src_in"] + by))
            it["src_out"] = it["src_in"] + length
            log.append(f"{it['id']} 슬립 {by:+.2f}s")
        elif kind == "dur":
            it = items[_idx(edl, op["id"])]
            need = max(0.1, float(op["dur"]) - float(it.get("freeze", 0) or 0)) * it.get("speed", 1.0)
            it["src_out"] = it["src_in"] + need
            if it["src_out"] > it["_clip_dur"]:
                it["src_out"] = it["_clip_dur"]
                it["src_in"] = max(0.0, it["_clip_dur"] - need)
            log.append(f"{it['id']} 길이 {float(op['dur']):.2f}s")
        elif kind in ("replace", "insert"):
            cid = op["clip"].upper()
            if cid not in catalog["clips"]:
                raise KeyError(f"클립 {cid} 없음")
            if kind == "replace":
                i = _idx(edl, op["id"])
                base = items[i]
                dur = base["dur"]
            else:
                dur = float(op.get("dur", 2.0))
            need = dur * float(op.get("speed", 1.0))
            src_in = float(op["in"]) if op.get("in") is not None else _default_in(catalog, cid, need)
            cd = _clip_dur(catalog, cid)
            src_in = max(0.0, min(src_in, cd - need))
            if kind == "replace":
                base.update({"clip": cid, "src_in": src_in, "src_out": min(cd, src_in + need), "_clip_dur": cd,
                             "reason": f"교체: {op.get('why', '피드백')}"})
                log.append(f"{base['id']} → {cid} @{src_in:.2f} 교체")
            else:
                new = {"id": _new_id(edl), "clip": cid, "src_in": src_in, "src_out": min(cd, src_in + need),
                       "speed": float(op.get("speed", 1.0)), "act": op.get("act", ""), "_clip_dur": cd,
                       "nat_db": (edl.get("audio") or {}).get("nat_gain_db", -22), "reason": f"삽입: {op.get('why', '피드백')}"}
                j = _idx(edl, op["after"]) + 1 if op.get("after") else (_idx(edl, op["before"]) if op.get("before") else len(items))
                items.insert(j, new)
                log.append(f"{new['id']}({cid} @{src_in:.2f}, {dur:.2f}s) 삽입 → {j + 1}번째")
        elif kind == "transition":
            it = items[_idx(edl, op["id"])]
            typ = op["type"]
            if typ not in TRANSITIONS:
                raise ValueError(f"전환 종류: {sorted(TRANSITIONS)}")
            it["transition_in"] = None if typ == "cut" else {"type": typ, "dur": float(op.get("dur", 0.5))}
            log.append(f"{it['id']} 전환 {typ}")
        elif kind == "speed":
            it = items[_idx(edl, op["id"])]
            sp = float(op["speed"])
            dur = it["dur"]
            it["speed"] = sp
            it["src_out"] = min(it["_clip_dur"], it["src_in"] + dur * sp)
            log.append(f"{it['id']} 속도 ×{sp:g}")
        elif kind == "grade":
            if op.get("id", "all") == "all":
                edl.setdefault("grade", {})["preset"] = op["preset"]
                for it in items:
                    it.pop("grade", None)
                log.append(f"전체 색 프리셋 → {op['preset']}")
            else:
                it = items[_idx(edl, op["id"])]
                it["grade"] = op["preset"]
                log.append(f"{it['id']} 색 → {op['preset']}")
        elif kind == "nat":
            it = items[_idx(edl, op["id"])]
            it["nat_db"] = float(op["db"])
            log.append(f"{it['id']} 현장음 {float(op['db']):+.0f}dB")
        elif kind == "soundbite":
            it = items[_idx(edl, op["id"])]
            it["soundbite"] = bool(op.get("on", True))
            log.append(f"{it['id']} 원음 {'살림' if it['soundbite'] else '해제'}")
        elif kind == "focus":
            it = items[_idx(edl, op["id"])]
            it["focus"] = [float(op["x"]), float(op["y"])]
            log.append(f"{it['id']} 크롭 중심 ({op['x']}, {op['y']})")
        elif kind == "title":
            edl.setdefault("titles", []).append({"text": op["text"], "start": float(op["start"]), "end": float(op["end"]),
                                                 "style": op.get("style", "title")})
            log.append(f"타이틀 추가 '{op['text']}'")
        elif kind == "untitle":
            edl["titles"] = [t for t in edl.get("titles", []) if op["text"] not in t["text"]]
            log.append(f"타이틀 삭제 '{op['text']}'")
        elif kind == "caption":
            it = items[_idx(edl, op["id"])]
            edl.setdefault("captions", []).append({k: v for k, v in op.items() if k != "op"} | {"id": it["id"]})
            log.append(f"{it['id']} 자막 '{op['text']}'")
        elif kind == "uncaption":
            it = items[_idx(edl, op["id"])]
            edl["captions"] = [c for c in edl.get("captions", []) if c.get("id") != it["id"]]
            log.append(f"{it['id']} 자막 삭제")
        elif kind == "freeze":
            it = items[_idx(edl, op["id"])]
            fr = float(op["sec"])
            it["freeze"] = fr
            log.append(f"{it['id']} 정지 {fr:.2f}s (+펀치인)")
        elif kind == "zoom":
            it = items[_idx(edl, op["id"])]
            it["zoom"] = float(op["z"])
            log.append(f"{it['id']} 줌 ×{float(op['z']):g}")
        elif kind == "chapter":
            it = items[_idx(edl, op["id"])]
            edl.setdefault("chapters", []).append({"text": op["text"], "sub": op.get("sub", ""), "at_id": it["id"],
                                                   "dur": float(op.get("dur", 1.8))})
            log.append(f"챕터 '{op['text']}' @ {it['id']}")
        elif kind == "resnap":
            normalize(edl)
            resnap(edl)
            log.append("박자 재정렬(resnap)")
        else:
            raise ValueError(f"알 수 없는 연산: {kind}")
        normalize(edl)
    for it in edl["items"]:
        it.pop("_clip_dur", None)
    return edl, log


_NUM = r"[-+]?\d+(?:\.\d+)?"


def parse_ops(text: str) -> list[dict]:
    """Parse the mini revision language (see module docstring)."""
    ops = []
    for raw in re.split(r"[;\n]+", text):
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        tok = shlex.split(line)
        cmd = tok[0].lower()
        a = tok[1:]
        if cmd in ("remove", "del", "delete", "삭제"):
            ops += [{"op": "remove", "id": x} for x in a]
        elif cmd in ("move", "이동"):
            if a[1] in ("after", "뒤", "다음"):
                ops.append({"op": "move", "id": a[0], "after": a[2]})
            elif a[1] in ("before", "앞"):
                ops.append({"op": "move", "id": a[0], "before": a[2]})
            elif a[1] == "to":
                ops.append({"op": "move", "id": a[0], "to": int(a[2])})
            else:
                raise ValueError(f"move 문법: move S07 after S12 / before S03 / to 3 — {line}")
        elif cmd in ("swap", "교체"):
            ops.append({"op": "swap", "a": a[0], "b": a[1]})
        elif cmd == "trim":
            op = {"op": "trim", "id": a[0]}
            for x in a[1:]:
                m = re.fullmatch(rf"(in|out)({_NUM})", x)
                if not m:
                    raise ValueError(f"trim 문법: trim S04 in+0.5 out-0.3 — {line}")
                op[m.group(1)] = float(m.group(2))
            ops.append(op)
        elif cmd == "slip":
            ops.append({"op": "slip", "id": a[0], "by": float(a[1])})
        elif cmd in ("dur", "duration", "길이"):
            ops.append({"op": "dur", "id": a[0], "dur": float(a[1])})
        elif cmd == "replace":
            op = {"op": "replace", "id": a[0], "clip": a[1]}
            for x in a[2:]:
                if x.startswith("@"):
                    op["in"] = float(x[1:])
            ops.append(op)
        elif cmd == "insert":
            op = {"op": "insert"}
            rest = list(a)
            if rest and rest[0] in ("after", "before"):
                op[rest[0]] = rest[1]
                rest = rest[2:]
            op["clip"] = rest[0]
            for x in rest[1:]:
                if x.startswith("@"):
                    op["in"] = float(x[1:])
                elif re.fullmatch(_NUM, x):
                    op["dur"] = float(x)
            ops.append(op)
        elif cmd in ("transition", "tr", "전환"):
            ops.append({"op": "transition", "id": a[0], "type": a[1], "dur": float(a[2]) if len(a) > 2 else 0.5})
        elif cmd in ("speed", "속도"):
            ops.append({"op": "speed", "id": a[0], "speed": float(a[1])})
        elif cmd in ("grade", "색"):
            ops.append({"op": "grade", "id": a[0], "preset": a[1]})
        elif cmd == "nat":
            ops.append({"op": "nat", "id": a[0], "db": float(a[1])})
        elif cmd == "soundbite":
            ops.append({"op": "soundbite", "id": a[0], "on": (a[1] if len(a) > 1 else "on") in ("on", "1", "true", "yes")})
        elif cmd == "focus":
            ops.append({"op": "focus", "id": a[0], "x": float(a[1]), "y": float(a[2]) if len(a) > 2 else 0.5})
        elif cmd in ("title", "타이틀"):
            ops.append({"op": "title", "text": a[0], "start": float(a[1]), "end": float(a[2]),
                        "style": a[3] if len(a) > 3 else "title"})
        elif cmd == "untitle":
            ops.append({"op": "untitle", "text": a[0]})
        elif cmd in ("caption", "자막"):
            op = {"op": "caption", "id": a[0], "text": a[1]}
            if len(a) >= 4:
                op["pos"] = [float(a[2]), float(a[3])]
            ops.append(op)
        elif cmd == "uncaption":
            ops.append({"op": "uncaption", "id": a[0]})
        elif cmd in ("freeze", "정지"):
            ops.append({"op": "freeze", "id": a[0], "sec": float(a[1]) if len(a) > 1 else 0.6})
        elif cmd in ("zoom", "줌"):
            ops.append({"op": "zoom", "id": a[0], "z": float(a[1]) if len(a) > 1 else 1.2})
        elif cmd in ("chapter", "챕터"):
            ops.append({"op": "chapter", "id": a[0], "text": a[1], "sub": a[2] if len(a) > 2 else ""})
        elif cmd in ("resnap", "박자"):
            ops.append({"op": "resnap"})
        else:
            raise ValueError(f"알 수 없는 명령: {cmd}")
    return ops
