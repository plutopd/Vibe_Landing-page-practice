"""ASS subtitle file for titles, end card and draft burn-in labels (applied LAST in the filter chain)."""

from __future__ import annotations

from pathlib import Path

FONT = "Noto Sans CJK KR"


def _ts(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _esc(text: str) -> str:
    return (text or "").replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", "\\N")


def build_ass(edl: dict, W: int, H: int, draft: bool, version: int) -> str:
    vertical = H > W
    base = min(W, H)
    title_size = int(base * (0.075 if vertical else 0.078))
    sub_size = int(base * 0.034)
    label_size = int(base * 0.026)
    margin = int(base * 0.06)
    styles = [
        # Name, Fontname, Fontsize, Primary, Secondary, Outline, Back, Bold, Italic, Underline, StrikeOut,
        # ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
        f"Style: Title,{FONT},{title_size},&H00FFFFFF,&H00FFFFFF,&H64000000,&H96000000,1,0,0,0,100,100,2,0,1,2,3,5,{margin},{margin},{margin},1",
        f"Style: Sub,{FONT},{sub_size},&H00F0F0F0,&H00FFFFFF,&H64000000,&H96000000,0,0,0,0,100,100,6,0,1,1.5,2,5,{margin},{margin},{margin},1",
        f"Style: End,{FONT},{int(title_size * 0.9)},&H00FFFFFF,&H00FFFFFF,&H64000000,&H96000000,1,0,0,0,100,100,2,0,1,1.5,2,5,{margin},{margin},{margin},1",
        f"Style: Label,{FONT},{label_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H78000000,1,0,0,0,100,100,0,0,3,4,0,7,{int(base*0.02)},{int(base*0.02)},{int(base*0.02)},1",
        f"Style: Mark,{FONT},{label_size},&H60FFFFFF,&H00FFFFFF,&H00000000,&H78000000,0,0,0,0,100,100,0,0,3,4,0,3,{int(base*0.02)},{int(base*0.02)},{int(base*0.02)},1",
        f"Style: Box,{FONT},10,&H00000000,&H00000000,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
    ]
    ev = []
    for t in edl.get("titles", []):
        a, b = float(t["start"]), float(t["end"])
        if t.get("style") == "endcard":
            # darken the last shot behind the end card
            ev.append(f"Dialogue: 0,{_ts(a)},{_ts(b + 0.3)},Box,,0,0,0,,{{\\fad(500,0)\\alpha&H60&\\c&H000000&\\p1}}m 0 0 l {W} 0 {W} {H} 0 {H}{{\\p0}}")
            ev.append(f"Dialogue: 1,{_ts(a + 0.2)},{_ts(b)},End,,0,0,0,,{{\\fad(450,350)\\pos({W//2},{int(H*0.47)})}}{_esc(t['text'])}")
            if t.get("sub"):
                ev.append(f"Dialogue: 1,{_ts(a + 0.45)},{_ts(b)},Sub,,0,0,0,,{{\\fad(450,350)\\pos({W//2},{int(H*0.47 + title_size*0.95)})}}{_esc(t['sub'])}")
        else:
            y = int(H * 0.5)
            ev.append(f"Dialogue: 1,{_ts(a)},{_ts(b)},Title,,0,0,0,,{{\\fad(400,400)\\pos({W//2},{y})\\t(0,{int((b-a)*1000)},\\fscx104\\fscy104)}}{_esc(t['text'])}")
            if t.get("sub"):
                ev.append(f"Dialogue: 1,{_ts(a + 0.25)},{_ts(b)},Sub,,0,0,0,,{{\\fad(400,400)\\pos({W//2},{int(y + title_size*0.95)})}}{_esc(t['sub'])}")
    if draft:
        for it in edl["items"]:
            sp = f" ×{it['speed']:g}" if it.get("speed", 1) != 1 else ""
            text = f"#{it['n']:02d}  {it['id']}  ·  {it['clip']} @{it['src_in']:.1f}s{sp}  ·  {it.get('act', '')}"
            ev.append(f"Dialogue: 5,{_ts(it['rec_in'])},{_ts(it['rec_out'] - 0.02)},Label,,0,0,0,,{_esc(text)}")
        mark = f"DRAFT v{version:03d}" + ("  ·  임시 가이드 음악" if (edl.get("music") or {}).get("temp") else "")
        ev.append(f"Dialogue: 5,{_ts(0)},{_ts(edl['duration'] + 1)},Mark,,0,0,0,,{_esc(mark)}")
    head = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0",
        "ScaledBorderAndShadow: yes", "YCbCr Matrix: TV.709", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding",
        *styles, "",
        "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    return "\n".join(head + ev) + "\n"


def write_ass(path: Path, edl: dict, W: int, H: int, draft: bool, version: int) -> Path | None:
    content = build_ass(edl, W, H, draft, version)
    if "Dialogue:" not in content:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path
