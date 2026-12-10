"""ASS overlay: opening title, chapter cards, variety-show pop captions, end card, draft labels.

Applied LAST in the filter chain. Fonts (OFL, video-editor/assets/fonts):
- Black Han Sans (검은고딕) — 타이틀·챕터: 굵고 임팩트 있는 헤드라인 (네이버 BE LOCAL 류의 두꺼운 타이틀)
- Jua (배민 주아체)        — 예능 자막: 둥글고 통통한 손글씨 느낌
- Noto Sans CJK KR         — 서브 텍스트, 기호(★)
"""

from __future__ import annotations

from pathlib import Path

FONT = "Noto Sans CJK KR"
DISPLAY = "Black Han Sans"
POP = "Jua"
LATIN = "Bebas Neue"          # 컨덴스드 대형 영문 타이포 (SWITZERLAND / TOKYO 류)
SERIF = "Instrument Serif"    # 작은 이탤릭 세리프 ("moving postcards from" 류)
RED = "&H002832E6"            # #E63228
FONTS_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"

# &HAABBGGRR
WHITE, BLACK, DARK = "&H00FFFFFF", "&H00000000", "&H00141414"
YELLOW = "&H004DE1FF"   # #FFE14D
LIME = "&H003CFFD7"     # #D7FF3C neon accent
PINK = "&H00A86BFF"     # #FF6BA8


def _ts(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _esc(text: str) -> str:
    return (text or "").replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", "\\N")


def build_ass(edl: dict, W: int, H: int, draft: bool, version: int) -> str:
    base = min(W, H)
    m = int(base * 0.06)
    st = lambda name, font, size, prim, outc, back, bold, bs, outl, shad, align, spacing=0: (  # noqa: E731
        f"Style: {name},{font},{int(size)},{prim},&H00FFFFFF,{outc},{back},{bold},0,0,0,100,100,{spacing},0,"
        f"{bs},{outl},{shad},{align},{m},{m},{m},1")
    styles = [
        st("Title", DISPLAY, base * 0.125, WHITE, BLACK, "&H7F000000", 0, 1, 0, 3, 5, 2),
        st("Sub", FONT, base * 0.036, WHITE, BLACK, "&H96000000", 1, 1, 0, 2, 5, 6),
        st("Star", FONT, base * 0.06, LIME, BLACK, "&H00000000", 1, 1, 0, 0, 5),
        st("Chapter", DISPLAY, base * 0.075, DARK, LIME, LIME, 0, 3, int(base * 0.018), 0, 7),
        st("ChapterSub", FONT, base * 0.037, WHITE, BLACK, "&H96000000", 1, 1, 2, 2, 7, 2),
        st("Pop", POP, base * 0.085, YELLOW, BLACK, "&H96000000", 0, 1, int(base * 0.009), 3, 5),
        st("PopW", POP, base * 0.085, WHITE, BLACK, "&H96000000", 0, 1, int(base * 0.009), 3, 5),
        st("End", DISPLAY, base * 0.1, WHITE, BLACK, "&H7F000000", 0, 1, 0, 3, 5, 2),
        st("Label", FONT, base * 0.026, WHITE, BLACK, "&H78000000", 1, 3, 4, 0, 7),
        st("Mark", FONT, base * 0.026, "&H60FFFFFF", BLACK, "&H78000000", 0, 3, 4, 0, 3),
        st("Box", FONT, 10, BLACK, BLACK, BLACK, 0, 1, 0, 0, 7),
        st("Big", LATIN, base * 0.30, RED, BLACK, "&H64000000", 0, 1, 0, 2, 5, 3),
        st("SerifI", SERIF, base * 0.06, WHITE, BLACK, "&H64000000", 0, 1, 0, 1, 5, 1),
        st("TypeCh", LATIN, base * 0.16, WHITE, BLACK, "&H64000000", 0, 1, 0, 2, 1, 4),
        st("TypeSub", FONT, base * 0.034, WHITE, BLACK, "&H64000000", 1, 1, 0, 2, 1, 3),
        st("EndBig", LATIN, base * 0.17, WHITE, BLACK, "&H64000000", 0, 1, 0, 2, 5, 4),
    ]
    ev = []
    import random as _r
    rnd = _r.Random(7)
    # letterbox bars (cinematic block); bars slide out at the end → frame "opens up"
    for lb in edl.get("letterbox", []):
        a, b = float(lb["start"]), float(lb["end"])
        bh = int(H * (1 - (W / H) / float(lb.get("ratio", 2.35))) / 2)
        o = int(float(lb.get("open", 0.35)) * 1000)
        dur = int((b - a) * 1000)
        ev.append(f"Dialogue: 8,{_ts(a)},{_ts(b)},Box,,0,0,0,,{{\\move(0,0,0,{-bh},{dur - o},{dur})\\c&H000000&\\p1}}m 0 0 l {W} 0 {W} {bh} 0 {bh}{{\\p0}}")
        ev.append(f"Dialogue: 8,{_ts(a)},{_ts(b)},Box,,0,0,0,,{{\\move(0,{H - bh},0,{H},{dur - o},{dur})\\c&H000000&\\p1}}m 0 0 l {W} 0 {W} {bh} 0 {bh}{{\\p0}}")
    for t in edl.get("titles", []):
        a, b = float(t["start"]), float(t["end"])
        style = t.get("style", "title")
        if style == "bigtitle":
            # 작은 세리프 프리텍스트 + 대형 컨덴스드 지명, 글자 스크램블 후 확정 (R1 SWITZERLAND 류)
            y = int(H * float(t.get("y", 0.52)))
            txt = t["text"].upper()
            size = float(t.get("size", 0.30))
            fs = f"\\fs{int(base * size)}"
            if t.get("color"):  # e.g. "#FFD400" → ASS &HBBGGRR&
                hx = t["color"].lstrip("#")
                fs += f"\\c&H{hx[4:6]}{hx[2:4]}{hx[0:2]}&"
            # small serif lines: optional dark outline so they read on busy footage.
            # outline_alpha ("00" opaque … "FF" invisible) + outline_shadow=0 give a faint hairline edge.
            ol = ""
            if t.get("small_outline"):
                ol = f"\\bord{base * float(t['small_outline']):.2f}\\3c&H000000&"
                if t.get("outline_alpha"):
                    ol += f"\\3a&H{t['outline_alpha']}&"
                shad = float(t.get("outline_shadow", 0.002))
                ol += f"\\shad{base * shad:.1f}\\4c&H000000&\\4a&H60&" if shad > 0 else "\\shad0"
                if t.get("outline_blur"):
                    ol += f"\\blur{float(t['outline_blur']):.1f}"
            gap = base * size * 0.66  # pre/sub 텍스트와 대형 글자 사이 간격
            if t.get("dim"):
                ev.append(f"Dialogue: 0,{_ts(a)},{_ts(b + 0.3)},Box,,0,0,0,,{{\\an7\\pos(0,0)\\fad(500,0)\\alpha&H{t['dim']}&\\c&H000000&\\p1}}m 0 0 l {W} 0 {W} {H} 0 {H}{{\\p0}}")
            if t.get("pre"):  # pre_delay: the small line can land after the big title (ending)
                pa = a + float(t.get("pre_delay", 0))
                pfs = f"\\fs{int(base * float(t['pre_size']))}" if t.get("pre_size") else ""
                fin, fout = (500, 300) if t.get("pre_delay") else (250, 250)
                ev.append(f"Dialogue: 7,{_ts(pa)},{_ts(b)},SerifI,,0,0,0,,{{\\fad({fin},{fout})\\pos({W//2},{int(y - gap + H * float(t.get("pre_dy", 0)))}){pfs}{ol}}}{_esc(t['pre'])}")
            if t.get("reveal") == "words":
                # words fade in one by one (soft blur → sharp), in place: the line never shifts
                wg, wf = float(t.get("word_gap", 0.6)), int(float(t.get("word_fade", 0.5)) * 1000)
                parts = [f"{{\\1a&HFF&\\4a&HFF&\\blur5\\t({int(i * wg * 1000)},{int(i * wg * 1000) + wf},\\1a&H00&\\4a&H64&\\blur0)}}{_esc(w)}"
                         for i, w in enumerate(txt.split(" "))]
                ev.append(f"Dialogue: 7,{_ts(a)},{_ts(b)},Big,,0,0,0,,{{\\pos({W//2},{y}){fs}\\fad(0,300)}}" + " ".join(parts))
                if t.get("sub"):
                    ev.append(f"Dialogue: 7,{_ts(a + 0.8)},{_ts(b)},SerifI,,0,0,0,,{{\\fad(300,300)\\fs{int(base*0.045)}\\pos({W//2},{int(y + gap + H * float(t.get("sub_dy", 0)))}){ol}}}{_esc(t['sub'])}")
                continue
            # 스크램블: 앞 60%는 완전 무작위로 계속 바뀌고, 뒤 40% 동안 왼쪽부터 한 글자씩 확정
            sd = float(t.get("scramble", 0.54))
            step = 0.08
            steps = max(3, int(round(sd / step)))
            letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
            digits = "0123456789"  # "2026" scrambles through digits, not letters
            t0 = a + 0.15
            for s in range(steps):
                prog = max(0.0, (s / steps - 0.6) / 0.4)
                k = int(len(txt) * prog)
                scr = txt[:k] + "".join(rnd.choice(digits if ch.isdigit() else letters) if ch != " " else " "
                                        for ch in txt[k:])
                ev.append(f"Dialogue: 7,{_ts(t0 + s*step)},{_ts(t0 + (s+1)*step)},Big,,0,0,0,,{{\\pos({W//2},{y}){fs}}}{_esc(scr)}")
            ev.append(f"Dialogue: 7,{_ts(t0 + steps*step)},{_ts(b)},Big,,0,0,0,,{{\\pos({W//2},{y}){fs}\\fad(0,300)}}{_esc(txt)}")
            if t.get("sub"):
                ev.append(f"Dialogue: 7,{_ts(a + 0.8)},{_ts(b)},SerifI,,0,0,0,,{{\\fad(300,300)\\fs{int(base*0.045)}\\pos({W//2},{int(y + gap + H * float(t.get("sub_dy", 0)))}){ol}}}{_esc(t['sub'])}")
            continue
        if style == "endcard_latin":
            dim = t.get("dim", "70")  # 엔딩 배경을 얼마나 어둡게 (단체사진 위에서는 옅게)
            ev.append(f"Dialogue: 0,{_ts(a)},{_ts(b + 0.3)},Box,,0,0,0,,{{\\an7\\pos(0,0)\\fad(500,0)\\alpha&H{dim}&\\c&H000000&\\p1}}m 0 0 l {W} 0 {W} {H} 0 {H}{{\\p0}}")
            ev.append(f"Dialogue: 1,{_ts(a + 0.2)},{_ts(b)},EndBig,,0,0,0,,{{\\fad(250,300)\\pos({W//2},{int(H*0.47)})}}{_esc(t['text'].upper())}")
            if t.get("sub"):
                ev.append(f"Dialogue: 1,{_ts(a + 0.5)},{_ts(b)},SerifI,,0,0,0,,{{\\fad(300,300)\\pos({W//2},{int(H*0.47 + base*0.13)})}}{_esc(t['sub'])}")
            continue
        if style == "endcard":
            ev.append(f"Dialogue: 0,{_ts(a)},{_ts(b + 0.3)},Box,,0,0,0,,{{\\an7\\pos(0,0)\\fad(500,0)\\alpha&H70&\\c&H000000&\\p1}}m 0 0 l {W} 0 {W} {H} 0 {H}{{\\p0}}")
            ev.append(f"Dialogue: 1,{_ts(a + 0.2)},{_ts(b)},End,,0,0,0,,{{\\fad(300,300)\\pos({W//2},{int(H*0.46)})"
                      f"\\fscx120\\fscy120\\t(0,350,\\fscx100\\fscy100)}}{_esc(t['text'])}")
            if t.get("sub"):
                ev.append(f"Dialogue: 1,{_ts(a + 0.45)},{_ts(b)},Sub,,0,0,0,,{{\\fad(400,300)\\pos({W//2},{int(H*0.46 + base*0.11)})}}{_esc(t['sub'])}")
        else:  # opening title: big display type + twinkling stars + date line
            y = int(H * 0.47)
            dur = int((b - a) * 1000)
            ev.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Title,,0,0,0,,{{\\fad(250,350)\\pos({W//2},{y})"
                      f"\\fscx118\\fscy118\\t(0,300,\\fscx100\\fscy100)\\t(300,{dur},\\fscx104\\fscy104)}}{_esc(t['text'])}")
            half = int(base * 0.125 * 0.5 * max(4, len(t["text"])) * 0.62)
            for k, (dx, dy, d0) in enumerate([(-half - 40, -40, 150), (half + 40, 30, 350), (half + 10, -70, 550)]):
                ev.append(f"Dialogue: 3,{_ts(a + d0 / 1000)},{_ts(b)},Star,,0,0,0,,{{\\fad(150,300)\\pos({W//2 + dx},{y + dy})"
                          f"\\fscx0\\fscy0\\t(0,200,\\fscx120\\fscy120)\\t(200,320,\\fscx100\\fscy100)\\t(320,{dur},\\frz{25 * (1 if k % 2 else -1)})}}★")
            if t.get("sub"):
                ev.append(f"Dialogue: 2,{_ts(a + 0.35)},{_ts(b)},Sub,,0,0,0,,{{\\fad(300,300)\\pos({W//2},{int(y + base*0.1)})}}{_esc(t['sub'])}")
    for c in edl.get("chapters", []):
        a, b = float(c["start"]), float(c["end"])
        if c.get("style") == "type":
            # 영문 대형 타이포가 한 글자씩 타이핑 (R6 IN-N-OUT 류) + 한글 작은 부제
            x0, y0 = int(W * 0.05), int(H * 0.86)
            txt = c["text"].upper()
            col = ""
            if c.get("color"):  # e.g. "#FFD400" → ASS &HBBGGRR&
                hx = c["color"].lstrip("#")
                col = f"\\c&H{hx[4:6]}{hx[2:4]}{hx[0:2]}&"
            step = 0.045
            for k in range(1, len(txt) + 1):
                e2 = a + k * step if k < len(txt) else b
                ev.append(f"Dialogue: 4,{_ts(a + (k-1)*step)},{_ts(e2)},TypeCh,,0,0,0,,{{\\pos({x0},{y0}){col}{'\\fad(0,250)' if k == len(txt) else ''}}}{_esc(txt[:k])}")
            if c.get("sub"):
                ev.append(f"Dialogue: 4,{_ts(a + 0.35)},{_ts(b)},TypeSub,,0,0,0,,{{\\fad(200,250)\\pos({x0 + 4},{int(y0 + base*0.06)})}}{_esc(c['sub'])}")
            continue
        x0, y0 = int(W * 0.06), int(H * 0.70)
        ev.append(f"Dialogue: 4,{_ts(a)},{_ts(b)},Chapter,,0,0,0,,{{\\fad(80,250)\\move({-W//3},{y0},{x0},{y0},0,220)"
                  f"\\frz2}}{_esc(c['text'])}")
        if c.get("sub"):
            ev.append(f"Dialogue: 4,{_ts(a + 0.2)},{_ts(b)},ChapterSub,,0,0,0,,{{\\fad(200,250)\\pos({x0 + 6},{int(y0 + base*0.13)})}}{_esc(c['sub'])}")
    items = {it["id"]: it for it in edl["items"]}
    end_at = min([float(t["start"]) for t in edl.get("titles", []) if str(t.get("style", "")).startswith("endcard")] or [1e9])
    for cap in edl.get("captions", []):
        it = items.get(cap.get("id"))
        if not it:
            continue
        a = it["rec_in"] + float(cap.get("at", 0.12))
        b = min(it["rec_out"], a + float(cap.get("dur", it["dur"])))
        if a < end_at:
            b = min(b, end_at - 0.1)  # 자막은 엔딩카드와 겹치지 않게
        if b - a < 0.4:
            continue
        x, y = cap.get("pos", [0.5, 0.22])
        rot = float(cap.get("rot", -4))
        style = "PopW" if cap.get("style") == "white" else "Pop"
        ev.append(f"Dialogue: 6,{_ts(a)},{_ts(b)},{style},,0,0,0,,{{\\pos({int(W*x)},{int(H*y)})\\frz{rot:.0f}"
                  f"\\fscx0\\fscy0\\t(0,110,\\fscx128\\fscy128)\\t(110,200,\\fscx92\\fscy92)\\t(200,260,\\fscx100\\fscy100)"
                  f"\\fad(0,120)}}{_esc(cap['text'])}")
    if draft and edl.get("labels", True):  # labels: false → clean draft (no shot labels / DRAFT mark)
        for it in edl["items"]:
            sp = f" ×{it['speed']:g}" if it.get("speed", 1) != 1 else ""
            text = f"#{it['n']:02d}  {it['id']}  ·  {it['clip']} @{it['src_in']:.1f}s{sp}  ·  {it.get('act', '')}"
            ev.append(f"Dialogue: 9,{_ts(it['rec_in'])},{_ts(it['rec_out'] - 0.02)},Label,,0,0,0,,{_esc(text)}")
        mark = f"DRAFT v{version:03d}" + ("  ·  임시 가이드 음악" if (edl.get("music") or {}).get("temp") else "")
        ev.append(f"Dialogue: 9,{_ts(0)},{_ts(edl['duration'] + 1)},Mark,,0,0,0,,{_esc(mark)}")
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
