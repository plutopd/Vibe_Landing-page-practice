"""Render an EDL to video.

파이프라인 (video-use 의 프로덕션 규칙을 따르되, 스케치영상용으로 확장)
1. 세그먼트 추출: 아이템(또는 디졸브로 묶인 그룹)마다 소스에서 프레임 정확히 잘라
   속도 → fps 통일 → 리프레임(크롭/블러필) → 색(프리셋+자동매칭) → 페이드 → yuv420p
   오디오: 현장음 레벨 + 경계마다 30ms 페이드(팝 방지), PCM 유지(AAC 프라이밍 갭 방지)
2. concat demuxer 로 무손실 연결(-c copy)
3. 오디오 믹스: 현장음 + (백타이밍 편집된) 음악, 현장음 키 사이드체인 덕킹 → 2패스 loudnorm
4. 마지막 패스: 타이틀/엔딩카드/초안 라벨(ASS)을 "가장 마지막"에 번인 → mp4
5. 자체 검수: 길이 확인, 라우드니스·트루피크 측정, 실제 렌더 프레임으로 스토리보드 생성
"""

from __future__ import annotations

import json
import math
import re
import shutil
from pathlib import Path

from . import music as music_mod
from .ingest import sdr_filter
from .titles import write_ass
from .util import CmdError, ffmpeg, font_path, load_json, log, probe, run, save_json, tc
from .workspace import Job

GRADES = {
    "none": "",
    "clean": "eq=contrast=1.04:saturation=1.06,curves=m='0/0 0.25/0.235 0.75/0.765 1/1'",
    "bright_clean": "eq=brightness=0.012:contrast=1.03:saturation=1.10:gamma=1.04,curves=m='0/0.01 0.5/0.515 1/0.99'",
    "warm_film": "colortemperature=temperature=5600:mix=0.7,eq=contrast=1.05:saturation=0.92,"
                 "curves=all='0/0.035 0.5/0.5 1/0.965',vignette=angle=PI/6",
    "cinematic": "colorbalance=rs=-0.04:gs=-0.01:bs=0.05:rh=0.05:gh=0.01:bh=-0.04,eq=contrast=1.07:saturation=0.9,"
                 "curves=m='0/0.02 0.3/0.27 0.7/0.73 1/0.98',vignette=angle=PI/5",
    "mono": "hue=s=0,eq=contrast=1.12:gamma=0.97",
    # 필름 감성: 블랙 리프트, 살짝 낮은 채도, 웜 하이라이트/틸 섀도, 은은한 그레인 (네이버 BE LOCAL 류 톤)
    "film": "colorbalance=rs=-0.03:bs=0.035:rh=0.035:bh=-0.03,eq=contrast=1.04:saturation=0.9:gamma=1.02,"
            "curves=all='0/0.045 0.25/0.26 0.75/0.75 1/0.96',noise=alls=5:allf=t+u,vignette=angle=PI/6",
}


def _sizes(edl: dict, draft: bool) -> tuple[int, int]:
    W, H = edl["output"]["width"], edl["output"]["height"]
    if draft:
        k = 720 / min(W, H)
        W, H = int(round(W * k / 2)) * 2, int(round(H * k / 2)) * 2
    return W, H


def _auto_match(job: Job, it: dict, strength: float, target_luma: float = 120.0) -> str:
    """Per-shot exposure/white-balance nudge toward a common target (shot matching)."""
    if strength <= 0:
        return ""
    a = load_json(job.analysis / f"{it['clip']}.json", default=None)
    if not a or "series" not in a:
        return ""
    s = a["series"]
    idx = [k for k, t in enumerate(s["t"]) if it["src_in"] <= t <= it["src_out"]]
    if not idx:
        return ""
    L = sum(s["luma"][k] for k in idx) / len(idx)
    r = sum(s["r"][k] for k in idx) / len(idx)
    g = sum(s["g"][k] for k in idx) / len(idx)
    b = sum(s["b"][k] for k in idx) / len(idx)
    L = min(max(L, 8.0), 247.0)
    gamma = math.log(L / 255.0) / math.log(target_luma / 255.0)
    gamma = 1 + (gamma - 1) * strength
    gamma = min(1.25, max(0.82, gamma))
    k = 0.3 * strength  # gray-world is biased under stage lighting → keep it gentle
    gr = 1 + max(-0.05, min(0.05, (g / max(r, 1) - 1) * k))
    gb = 1 + max(-0.05, min(0.05, (g / max(b, 1) - 1) * k))
    parts = []
    if abs(gamma - 1) > 0.01:
        parts.append(f"eq=gamma={gamma:.3f}")
    if abs(gr - 1) > 0.004 or abs(gb - 1) > 0.004:
        parts.append(f"colorchannelmixer=rr={gr:.3f}:bb={gb:.3f}")
    return ",".join(parts)


def _reframe(src_w: int, src_h: int, W: int, H: int, focus: list[float], vertical_fill: str,
             tag: str = "") -> tuple[str, bool]:
    """Return (filter, needs_split). Crop wider sources to the output aspect around `focus`; blur-fill taller ones."""
    sa, oa = src_w / src_h, W / H
    fx = min(max(float(focus[0]) if focus else 0.5, 0.0), 1.0)
    fy = min(max(float(focus[1]) if focus else 0.5, 0.0), 1.0)
    if abs(sa - oa) < 0.02:
        return f"scale={W}:{H}:flags=lanczos", False
    if sa > oa:  # wider → crop width
        cw = f"ih*{oa:.6f}"
        x = f"min(max(iw*{fx:.4f}-({cw})/2\\,0)\\,iw-({cw}))"
        return f"crop=w={cw}:h=ih:x={x}:y=0,scale={W}:{H}:flags=lanczos", False
    # narrower than the output: landscape (e.g. 4:3 → 16:9) is cropped to fill; only portrait gets blur-fill
    if vertical_fill == "crop" or (sa >= 1.0 and oa >= 1.0) or (sa < 1.0 and oa < 1.0):
        ch = f"iw/{oa:.6f}"
        y = f"min(max(ih*{fy:.4f}-({ch})/2\\,0)\\,ih-({ch}))"
        return f"crop=w=iw:h={ch}:x=0:y={y},scale={W}:{H}:flags=lanczos", False
    # taller → blurred fill background (세로 폰 영상을 가로 타임라인에)
    t = tag
    return (f"split=2[bgsrc{t}][fgsrc{t}];[bgsrc{t}]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
            f"gblur=sigma=28,eq=brightness=-0.06:saturation=0.85[bg{t}];"
            f"[fgsrc{t}]scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos[fg{t}];"
            f"[bg{t}][fg{t}]overlay=(W-w)/2:(H-h)/2"), True


def _units(edl: dict) -> list[list[int]]:
    """Group item indices joined by blending transitions (dissolve/whip/zoom) into render units."""
    from .edl import XFADE

    units: list[list[int]] = []
    for i, it in enumerate(edl["items"]):
        tr = (it.get("transition_in") or {}).get("type", "cut")
        if i > 0 and tr in XFADE:
            units[-1].append(i)
        else:
            units.append([i])
    return units


def _fade_plan(edl: dict) -> dict[int, dict]:
    """Per-item fades for fade_black / dip_white / start / end transitions."""
    items = edl["items"]
    plan: dict[int, dict] = {i: {} for i in range(len(items))}
    for i, it in enumerate(items):
        tr = it.get("transition_in") or {}
        typ, d = tr.get("type", "cut"), float(tr.get("dur", 0) or 0)
        if typ in ("fade_black", "dip_white") and d > 0:
            color = "white" if typ == "dip_white" else "black"
            if i == 0:
                plan[i]["in"] = (d, color)
            else:
                plan[i]["in"] = (d / 2, color)
                plan[i - 1]["out"] = (d / 2, color)
        out = it.get("transition_out") or {}
        if out.get("type") in ("fade_black", "dip_white") and float(out.get("dur", 0) or 0) > 0:
            plan[i]["out"] = (float(out["dur"]), "white" if out["type"] == "dip_white" else "black")
    return plan


def _item_frames(edl: dict) -> list[tuple[int, int]]:
    fps = float(edl["output"]["fps"])
    return [(int(round(it["rec_in"] * fps)), int(round(it["rec_out"] * fps))) for it in edl["items"]]


def render_unit(job: Job, edl: dict, unit: list[int], out: Path, draft: bool, fades: dict, frames: list,
                vertical_fill: str) -> Path:
    cat = job.catalog()
    fps = float(edl["output"]["fps"])
    W, H = _sizes(edl, draft)
    grade_cfg = edl.get("grade") or {}
    items = edl["items"]
    inputs: list = []
    filt: list[str] = []
    vlabels, alabels, lens, dis = [], [], [], []
    for k, i in enumerate(unit):
        it = items[i]
        c = cat["clips"][it["clip"]]
        sp = float(it.get("speed", 1.0) or 1.0)
        f0, f1 = frames[i]
        n = f1 - f0
        # dissolve handles: half the dissolve on each side of the cut
        pre = 0.0
        post = 0.0
        if k > 0:
            d = float((it.get("transition_in") or {}).get("dur", 0.5))
            pre = d / 2
        if k < len(unit) - 1:
            d = float((items[unit[k + 1]].get("transition_in") or {}).get("dur", 0.5))
            post = d / 2
        src_dur = float(c["duration"])
        pre = min(pre, it["src_in"] / sp)
        post = min(post, max(0.0, (src_dur - it["src_out"]) / sp))
        seg_len = n / fps + pre + post
        frz = min(float(it.get("freeze", 0) or 0), max(0.0, n / fps - 0.2))
        start = it["src_in"] - pre * sp
        use_proxy = draft and c.get("proxy")
        src = job.dir / (c["proxy"] if use_proxy else c["file"])
        inputs += ["-ss", f"{max(0.0, start):.4f}", "-t", f"{(seg_len - frz) * sp + 0.25:.4f}", "-i", str(src)]
        sw, sh = (c["width"], c["height"])
        if use_proxy:
            pi = probe(src)
            sw, sh = pi["width"], pi["height"]
        crop = it.get("crop")  # [x, y, w, h] normalized — e.g. the landscape band inside a vertical export
        if crop:
            sw, sh = int(sw * crop[2]), int(sh * crop[3])
        rf, split = _reframe(sw, sh, W, H, it.get("focus") or [0.5, 0.5], vertical_fill, tag=str(k))
        chain = []
        if not use_proxy:
            pre_sdr = sdr_filter(c).rstrip(",")
            if pre_sdr:
                chain.append(pre_sdr)
        chain.append(f"setpts=(PTS-STARTPTS)/{sp:.6f}")
        chain.append(f"fps={fps:.6f}")
        if crop:
            chain.append(f"crop=w=trunc(iw*{crop[2]:.4f}/2)*2:h=trunc(ih*{crop[3]:.4f}/2)*2:x=iw*{crop[0]:.4f}:y=ih*{crop[1]:.4f}")
        z = float(it.get("zoom", 1.0) or 1.0)
        if z > 1.001:  # static punch-in around the focus point
            fx, fy = (it.get("focus") or [0.5, 0.5])[:2]
            chain.append(f"crop=w=iw/{z:.4f}:h=ih/{z:.4f}:x=(iw-iw/{z:.4f})*{fx:.3f}:y=(ih-ih/{z:.4f})*{fy:.3f}")
        grade = GRADES.get(it.get("grade") or grade_cfg.get("preset", "none"), "")
        am = _auto_match(job, it, float(grade_cfg.get("auto_match", 0) or 0))
        post_chain = [x for x in (am, grade) if x]
        if frz > 0:
            # 예능식 정지: 움직이는 부분 뒤에 마지막 프레임을 멈추고, 멈춘 동안 펀치인
            n_move = int(round((seg_len - frz) * fps))
            fx, fy = (it.get("focus") or [0.5, 0.5])[:2]
            post_chain += [f"trim=end_frame={n_move}", "setpts=PTS-STARTPTS",
                           f"tpad=stop_mode=clone:stop_duration={frz:.4f}",
                           f"zoompan=z='if(gte(in,{n_move}),min(pzoom+0.035,1.28),1)':d=1:s={W}x{H}:fps={fps:.6f}"
                           f":x='(iw-iw/zoom)*{fx:.3f}':y='(ih-ih/zoom)*{fy:.3f}'"]
        zo, zi = it.get("zoom_out"), it.get("zoom_in")
        if zo or zi:
            # R7 zoom-through: the outgoing shot accelerates into a point (mouth, camera...) and the cut
            # lands on the next shot, which settles from a slight overscale. Coordinates are output-normalized.
            nf = int(round(seg_len * fps))
            ss = 4 if zo else 1  # zoom-out renders 4 sub-frames per frame and averages them = real motion blur
            if zo:
                zf = max(2, int(round(float(zo.get("dur", 0.45)) * fps)))
                n0 = (nf - zf) * ss
                Z = float(zo.get("to", 3.0))
                px, py = float(zo["x"]), float(zo["y"])
                e = f"pow(min(1\\,max(0\\,(on-{n0})/{zf * ss})),2.2)"
                zz, cx, cy = f"1+{Z - 1:.4f}*{e}", f"0.5+{px - 0.5:.4f}*pow({e},0.5)", f"0.5+{py - 0.5:.4f}*pow({e},0.5)"
            else:
                zf = max(2, int(round(float(zi.get("dur", 0.3)) * fps)))
                Z = float(zi.get("from", 1.2))
                zz, cx, cy = f"1+{Z - 1:.4f}*pow(max(0\\,1-on/{zf}),2)", "0.5", "0.5"
            if ss > 1:
                post_chain.append(f"fps={fps * ss:.6f}")
            post_chain += [f"scale={W * 2}:{H * 2}:flags=lanczos",
                           f"zoompan=z='{zz}':d=1:s={W}x{H}:fps={fps * ss:.6f}"
                           f":x='min(max(iw*({cx})-iw/zoom/2\\,0)\\,iw-iw/zoom)'"
                           f":y='min(max(ih*({cy})-ih/zoom/2\\,0)\\,ih-ih/zoom)'"]
            if ss > 1:
                post_chain += [f"tmix=frames={ss}", f"fps={fps:.6f}"]
        fd = fades.get(i, {})
        tail = []
        if "in" in fd:
            d, col = fd["in"]
            tail.append(f"fade=t=in:st={pre:.4f}:d={d:.4f}:color={col}")
        if "out" in fd:
            d, col = fd["out"]
            tail.append(f"fade=t=out:st={max(0.0, n / fps + pre - d):.4f}:d={d:.4f}:color={col}")
        tail += ["format=yuv420p", "setsar=1", f"trim=end_frame={int(round(seg_len * fps))}", "setpts=PTS-STARTPTS"]
        v_in = f"[{k}:v:0]"
        shrink = float(it.get("shrink", 1.0) or 1.0)
        if shrink < 0.999:  # 축소: the framed shot sits slightly smaller on a blurred copy of itself
            sw2, sh2 = int(W * shrink) // 2 * 2, int(H * shrink) // 2 * 2
            filt.append(f"{v_in}{','.join(chain)},{rf}[rf{k}]")
            filt.append(f"[rf{k}]split=2[sa{k}][sb{k}];[sa{k}]gblur=sigma=28,eq=brightness=-0.06:saturation=0.85[sbg{k}];"
                        f"[sb{k}]scale={sw2}:{sh2}:flags=lanczos[sfg{k}];[sbg{k}][sfg{k}]overlay=(W-w)/2:(H-h)/2[rs{k}]")
            filt.append(f"[rs{k}]{','.join(post_chain + tail)}[v{k}]")
        elif split:
            filt.append(f"{v_in}{','.join(chain)},{rf}[rf{k}]")
            filt.append(f"[rf{k}]{','.join(post_chain + tail)}[v{k}]")
        else:
            filt.append(f"{v_in}{','.join(chain + [rf] + post_chain + tail)}[v{k}]")
        # audio: nat sound, 30ms edge fades, PCM
        alen = seg_len
        nat_db = float(it.get("nat_db", -22))
        has_a = c.get("has_audio") and sp > 0.95
        if has_a:
            ach = [f"asetpts=PTS-STARTPTS"]
            if abs(sp - 1) > 0.001:
                ach.append(f"atempo={sp:.4f}")
            ach += [f"volume={nat_db:.1f}dB", "aresample=48000", "aformat=sample_fmts=fltp:channel_layouts=stereo",
                    f"apad=whole_dur={alen:.4f}", f"atrim=end={alen:.4f}",
                    "afade=t=in:st=0:d=0.03", f"afade=t=out:st={max(0, alen - 0.03):.4f}:d=0.03"]
            filt.append(f"[{k}:a:0]{','.join(ach)}[a{k}]")
        else:
            filt.append(f"anullsrc=r=48000:cl=stereo,atrim=end={alen:.4f},aformat=sample_fmts=fltp:channel_layouts=stereo[a{k}]")
        vlabels.append(f"[v{k}]")
        alabels.append(f"[a{k}]")
        lens.append(seg_len)
        dis.append(pre * 2 if k > 0 else 0.0)
    # join inside the unit with xfade / acrossfade
    if len(unit) == 1:
        vout, aout = "[v0]", "[a0]"
    else:
        vcur, acur = vlabels[0], alabels[0]
        cur_len = lens[0]
        for k in range(1, len(unit)):
            d = max(2 / fps, dis[k])
            off = cur_len - d
            from .edl import XFADE
            trn = XFADE.get((items[unit[k]].get("transition_in") or {}).get("type", "dissolve"), "fade")
            filt.append(f"{vcur}{vlabels[k]}xfade=transition={trn}:duration={d:.4f}:offset={off:.4f}[vx{k}]")
            filt.append(f"{acur}{alabels[k]}acrossfade=d={d:.4f}:c1=tri:c2=tri[ax{k}]")
            vcur, acur = f"[vx{k}]", f"[ax{k}]"
            cur_len = cur_len + lens[k] - d
        vout, aout = vcur, acur
    n_total = sum(frames[i][1] - frames[i][0] for i in unit)
    # exact length by filters only (-frames:v would end the file before the last audio chunk is written)
    filt.append(f"{vout}trim=end_frame={n_total},setpts=PTS-STARTPTS[vfin]")
    filt.append(f"{aout}apad=whole_dur={n_total / fps:.5f},atrim=end={n_total / fps:.5f},asetpts=PTS-STARTPTS[afin]")
    preset, crf = ("veryfast", "20") if draft else ("medium", "15")
    ffmpeg(*inputs, "-filter_complex", ";".join(filt), "-map", "[vfin]", "-map", "[afin]", "-r", f"{fps:.6f}",
           "-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p", "-g", str(int(round(fps * 2))),
           "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", out)
    return out


def render_collage(job: Job, edl: dict, i: int, out: Path, draft: bool, frames: list) -> Path:
    """Split-screen triptych: N panels side by side, each sliding up with a stagger (R3-style strips)."""
    cat = job.catalog()
    fps = float(edl["output"]["fps"])
    W, H = _sizes(edl, draft)
    it = edl["items"][i]
    # panels: "C082" or {"clip": "C104", "span": 2} (a wider strip, e.g. a person in the centre)
    panels = [p if isinstance(p, dict) else {"clip": p, "span": 1} for p in it["collage"]]
    n = len(panels)
    units = sum(int(p.get("span", 1)) for p in panels)
    uw = W / units
    stagger = float(it.get("collage_stagger", 0.08))
    anim = float(it.get("collage_anim", 0.28))  # seconds each strip takes to slide up
    f0, f1 = frames[i]
    nf = f1 - f0
    dur = nf / fps
    grade = GRADES.get(it.get("grade") or (edl.get("grade") or {}).get("preset", "none"), "")
    inputs, filt = [], [f"color=c=black:s={W}x{H}:r={fps:.6f}:d={dur + 0.1:.4f}[bg0]"]
    x = 0.0
    for k, p in enumerate(panels):
        c = cat["clips"][p["clip"]]
        src = job.dir / (c.get("proxy") or c["file"]) if draft else job.dir / c["file"]
        start = 0.4 if k else it["src_in"]
        x0 = int(round(x))
        x += uw * int(p.get("span", 1))
        pw = int(round(x)) - x0
        inputs += ["-ss", f"{start:.3f}", "-t", f"{dur + 0.3:.3f}", "-i", str(src)]
        chain = [f"setpts=PTS-STARTPTS", f"fps={fps:.6f}",
                 f"scale={pw}:{H}:force_original_aspect_ratio=increase", f"crop={pw}:{H}"]
        if grade:
            chain.append(grade)
        filt.append(f"[{k}:v:0]{','.join(chain)},format=yuv420p[p{k}]")
        d = stagger * k
        filt.append(f"[bg{k}][p{k}]overlay=x={x0}:y='{H}*pow(max(0,1-max(0,t-{d:.2f})/{anim:.2f}),3)':eof_action=pass[bg{k + 1}]")
    filt.append(f"[bg{n}]format=yuv420p,setsar=1,trim=end_frame={nf},setpts=PTS-STARTPTS[vfin]")
    filt.append(f"anullsrc=r=48000:cl=stereo,atrim=end={dur:.5f}[afin]")
    preset, crf = ("veryfast", "20") if draft else ("medium", "15")
    ffmpeg(*inputs, "-filter_complex", ";".join(filt), "-map", "[vfin]", "-map", "[afin]", "-r", f"{fps:.6f}",
           "-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p", "-g", str(int(round(fps * 2))),
           "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", out)
    return out


def _measure_loudness(path: Path) -> dict:
    proc = run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(path), "-af",
                "loudnorm=I=-14:TP=-1:LRA=11:print_format=json", "-f", "null", "-"], capture=True)
    txt = proc.stderr.decode("utf-8", "replace")
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", txt, re.S)
    return json.loads(m.group(0)) if m else {}


def mix_audio(job: Job, edl: dict, base: Path, out_wav: Path) -> dict:
    """nat (from base) + music (back-timed edit) with sidechain ducking, then 2-pass loudnorm."""
    au = edl.get("audio") or {}
    target = float(au.get("target_lufs") or -14)
    tp = float(au.get("true_peak") or -1.0)
    total = float(edl["items"][-1]["rec_out"]) if edl["items"] else float(edl["duration"])  # frame-quantized
    mus = edl.get("music")
    mix = job.cache / f"mix_v{edl['version']:03d}.wav"
    last_out = (edl["items"][-1].get("transition_out") or {}) if edl["items"] else {}
    fade_end = float(last_out.get("dur", 0) or 0)
    if mus:
        src = job.dir / mus["file"]
        edited = job.cache / f"music_v{edl['version']:03d}.wav"
        music_mod.render_music_edit(src, {"segments": mus["plan"]["segments"], "mode": mus["plan"]["mode"],
                                          "duration": mus["duration"]}, edited)
        duck = float(au.get("duck_db") or -12)
        ratio = max(2.0, min(10.0, abs(duck) / 2.5))
        fc = (f"[0:a]asplit=2[nat][key];"
              f"[1:a]volume={float(mus.get('gain_db', 0)):.1f}dB,apad,atrim=end={total:.4f}[m];"
              f"[m][key]sidechaincompress=threshold=0.05:ratio={ratio:.1f}:attack=60:release=600:makeup=1[md];"
              f"[nat][md]amix=inputs=2:normalize=0:duration=first[mx]")
        if fade_end:
            fc += f";[mx]afade=t=out:st={max(0, total - fade_end):.4f}:d={fade_end:.4f}[mo]"
        else:
            fc += ";[mx]anull[mo]"
        # float intermediates: the nat+music sum may exceed 0 dBFS before normalization (no hard clipping!)
        ffmpeg("-i", base, "-i", edited, "-filter_complex", fc, "-map", "[mo]", "-c:a", "pcm_f32le", "-ar", "48000", mix)
    else:
        af = f"afade=t=out:st={max(0, total - fade_end):.4f}:d={fade_end:.4f}" if fade_end else "anull"
        ffmpeg("-i", base, "-vn", "-af", af, "-c:a", "pcm_f32le", "-ar", "48000", mix)
    if edl.get("sfx"):
        sfx = job.cache / f"sfx_v{edl['version']:03d}.wav"
        music_mod.make_sfx_track(edl["sfx"], total, sfx)
        mixed = job.cache / f"mix_sfx_v{edl['version']:03d}.wav"
        ffmpeg("-i", mix, "-i", sfx, "-filter_complex",
               f"[1:a]volume={float(au.get('sfx_db', -9)):.1f}dB[s];[0:a][s]amix=inputs=2:normalize=0:duration=first[o]",
               "-map", "[o]", "-c:a", "pcm_f32le", "-ar", "48000", mixed)
        mix = mixed
    meas = _measure_loudness(mix)
    tp_int = min(tp, -1.5)  # headroom for AAC encoder overshoot
    limit = 10 ** (tp_int / 20)
    # mastering: static gain → 4×-oversampled limiter (≈ true-peak) → measure → correct gain, until within ±0.3 LU
    try:
        L = float(meas.get("input_i"))
    except (TypeError, ValueError):
        L = None
    gain = min(20.0, target - L) if L is not None and L > -70 else 0.0
    for _ in range(4):
        ffmpeg("-i", mix, "-af", f"volume={gain:.2f}dB,aresample=192000,"
               f"alimiter=limit={limit:.4f}:attack=1.5:release=80:level=disabled,aresample=48000,"
               f"apad=whole_dur={total:.5f},atrim=end={total:.5f}", "-c:a", "pcm_s24le", out_wav)
        if L is None:
            break
        got = _measure_loudness(out_wav)
        try:
            L2 = float(got.get("input_i"))
        except (TypeError, ValueError):
            break
        if abs(L2 - target) <= 0.3 or gain >= 20.0:
            break
        gain = min(20.0, gain + (target - L2))
    meas["applied_gain_db"] = round(gain, 2)
    return meas


def render(job: Job, version: int | None = None, draft: bool = True, vertical_fill: str = "blur",
           keep_cache: bool = False, until: str | None = None) -> Path:
    from .edl import load, normalize

    edl = normalize(load(job, version))
    v = edl["version"]
    part = ""
    if until:  # partial preview: render up to and including this shot ID, short fade out
        k = next(i for i, it in enumerate(edl["items"]) if it["id"] == until)
        edl["items"] = edl["items"][: k + 1]
        edl["items"][-1]["transition_out"] = {"type": "fade_black", "dur": 0.5}
        edl["titles"] = [t for t in edl.get("titles", []) if not str(t.get("style", "")).startswith("endcard")
                         and t.get("text") != "See you next trip"]
        edl = normalize(edl)
        part = f"_until_{until}"
    fps = float(edl["output"]["fps"])
    W, H = _sizes(edl, draft)
    kind = "draft" if draft else "final"
    work = job.cache / f"{kind}_v{v:03d}{part}"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    frames = _item_frames(edl)
    fades = _fade_plan(edl)
    units = _units(edl)
    log(f"렌더 {kind} v{v:03d}: {len(edl['items'])}컷 / {len(units)}유닛, {W}x{H}@{fps:g}, {tc(edl['duration'])}")
    seg_files = []
    for u_i, unit in enumerate(units):
        seg = work / f"seg_{u_i:03d}.mkv"
        try:
            if len(unit) == 1 and edl["items"][unit[0]].get("collage"):
                render_collage(job, edl, unit[0], seg, draft, frames)
            else:
                render_unit(job, edl, unit, seg, draft, fades, frames, vertical_fill)
        except CmdError as e:
            raise RuntimeError(f"세그먼트 {u_i} (아이템 {[edl['items'][i]['id'] for i in unit]}) 렌더 실패:\n{e}") from e
        seg_files.append(seg)
    # portal zoom-throughs: B plays inside a hole of A, then the dive — both segments are single-item units
    seg_of = {u[0]: seg_files[u_i] for u_i, u in enumerate(units) if len(u) == 1}
    for i, it in enumerate(edl["items"][:-1]):
        if it.get("portal_out") and i in seg_of and i + 1 in seg_of:
            from . import portal
            g = GRADES.get(edl["items"][i + 1].get("grade") or (edl.get("grade") or {}).get("preset", "none"), "")
            vig = next((f for f in g.split(",") if f.startswith("vignette")), None)
            portal.apply(seg_of[i], seg_of[i + 1], it["portal_out"], fps, draft, vig)
    lst = work / "concat.txt"
    lst.write_text("".join(f"file '{p.name}'\n" for p in seg_files), encoding="utf-8")
    base = work / "base.mkv"
    ffmpeg("-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", base)

    audio = work / "audio.wav"
    meas = mix_audio(job, edl, base, audio)

    ass = write_ass(work / "overlay.ass", edl, W, H, draft, v)
    out = job.renders / f"{kind}_v{v:03d}{part}{'_' + edl['output']['aspect'].replace(':', 'x') if edl['output']['aspect'] != '16:9' else ''}.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    vf = []
    if ass:
        from .titles import FONTS_DIR
        fontsdir = str(FONTS_DIR if FONTS_DIR.exists() else Path(font_path("bold")).parent)
        vf.append(f"subtitles=filename='{ass}':fontsdir='{fontsdir}'")
    abr = "256k"  # ffmpeg AAC at ≤192k low-passes harder → +2 dB inter-sample overshoot on transients
    total_q = float(edl["items"][-1]["rec_out"]) if edl["items"] else float(edl["duration"])
    common = ["-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", abr, "-movflags", "+faststart",
              "-t", f"{total_q:.4f}"]
    if vf:
        preset, crf = ("veryfast", "23") if draft else ("slow", "17")
        ffmpeg("-i", base, "-i", audio, "-vf", ",".join(vf), "-c:v", "libx264", "-preset", preset, "-crf", crf,
               "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", f"{fps:.6f}", *common, out)
    else:
        ffmpeg("-i", base, "-i", audio, "-c:v", "copy", *common, out)
    _true_peak_fix(out, audio, float((edl.get("audio") or {}).get("true_peak") or -1.0), abr, total_q)

    report = qa(job, edl, out, meas)
    save_json(job.renders / f"{out.stem}.qa.json", report)
    from .export import render_board
    board = render_board(job, edl, out)
    report["board"] = str(board.relative_to(job.dir))
    if not keep_cache:
        shutil.rmtree(work, ignore_errors=True)
    job.log(f"- 렌더 {out.name}: {tc(report['duration'])}, {report['loudness_lufs']} LUFS, TP {report['true_peak_db']} dB"
            + (f", 경고: {'; '.join(report['warnings'])}" if report["warnings"] else ""))
    log(f"완료 → {out.relative_to(job.dir)}  ({tc(report['duration'])}, {report['loudness_lufs']} LUFS)")
    for w in report["warnings"]:
        log(f"  ⚠ {w}")
    return out


def _true_peak(path: Path) -> float | None:
    proc = run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(path), "-af", "ebur128=peak=true", "-f", "null", "-"],
               capture=True)
    txt = proc.stderr.decode("utf-8", "replace")
    summ = txt[txt.rfind("Summary:"):] if "Summary:" in txt else ""
    m = re.search(r"Peak:\s+(-?[\d.]+) dBFS", summ)
    return float(m.group(1)) if m else None


def _true_peak_fix(out: Path, audio_wav: Path, target_tp: float, abr: str, total: float, rounds: int = 4) -> None:
    """AAC encoding can overshoot inter-sample peaks on sharp transients. Measure after encode; if over, find the
    smallest gain cut that lands in [target-0.4, target] by bisection, re-encoding audio only (video copied)."""
    tpk = _true_peak(out)
    if tpk is None or tpk <= target_tp:
        return
    hi, lo = 0.0, target_tp - tpk - 0.3   # hi: too loud (known), lo: first guess
    best = None
    for _ in range(rounds):
        gain = lo if best is None else (hi + lo) / 2
        tmp = out.with_suffix(".tpfix.mp4")
        ffmpeg("-i", out if best is None and not out.with_suffix(".orig.mp4").exists() else out.with_suffix(".orig.mp4"),
               "-i", audio_wav, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
               "-af", f"volume={gain:.2f}dB", "-c:a", "aac", "-b:a", abr, "-movflags", "+faststart",
               "-t", f"{total:.4f}", tmp)
        if not out.with_suffix(".orig.mp4").exists():
            out.replace(out.with_suffix(".orig.mp4"))
        t2 = _true_peak(tmp)
        if t2 is not None and t2 <= target_tp:
            best = (gain, tmp.replace(out.with_suffix(".best.mp4")), t2)
            lo = gain
            if t2 >= target_tp - 0.4:
                break
        else:
            hi = gain
            tmp.unlink(missing_ok=True)
            if best is None:
                lo = gain - 1.0
    orig = out.with_suffix(".orig.mp4")
    if best:
        Path(best[1]).replace(out)
        log(f"  트루피크 보정: {tpk:+.1f} → {best[2]:+.1f} dBTP (오디오 {best[0]:+.1f} dB)")
    elif orig.exists():
        orig.replace(out)
    orig.unlink(missing_ok=True)


def qa(job: Job, edl: dict, out: Path, meas: dict) -> dict:
    """Self-check before showing anyone: duration, loudness, true peak."""
    info = probe(out)
    warnings = []
    if abs(info["duration"] - edl["duration"]) > 0.15:
        warnings.append(f"길이 불일치: 렌더 {info['duration']:.2f}s vs EDL {edl['duration']:.2f}s")
    proc = run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(out), "-af", "ebur128=peak=true", "-f", "null", "-"],
               capture=True)
    txt = proc.stderr.decode("utf-8", "replace")
    summ = txt[txt.rfind("Summary:"):] if "Summary:" in txt else ""
    i_m = re.search(r"I:\s+(-?[\d.]+) LUFS", summ)
    tp_m = re.search(r"Peak:\s+(-?[\d.]+) dBFS", summ)
    lufs = float(i_m.group(1)) if i_m else None
    tpk = float(tp_m.group(1)) if tp_m else None
    target = float((edl.get("audio") or {}).get("target_lufs") or -14)
    if lufs is not None and abs(lufs - target) > 1.5:
        warnings.append(f"라우드니스 {lufs} LUFS (목표 {target})")
    if tpk is not None and tpk > -0.5:
        warnings.append(f"트루피크 {tpk} dBFS (클리핑 위험)")
    min_ok = min(0.5, float(edl.get("min_shot") or 0.5)) - 1.0 / float(edl["output"]["fps"])
    short = [it["id"] for it in edl["items"] if it["dur"] < min_ok]
    if short:
        warnings.append(f"{min_ok:.2f}초 미만 컷: {', '.join(short)}")
    return {"file": str(out.relative_to(job.dir)), "duration": round(info["duration"], 3),
            "edl_duration": edl["duration"], "width": info.get("width"), "height": info.get("height"),
            "fps": info.get("fps"), "loudness_lufs": lufs, "true_peak_db": tpk, "pre_norm": meas,
            "warnings": warnings}
