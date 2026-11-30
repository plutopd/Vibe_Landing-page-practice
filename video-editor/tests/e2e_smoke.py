"""End-to-end smoke test: public sample clips + deliberately bad clips → full pipeline.

python3 video-editor/tests/e2e_smoke.py  (≈2–3분, 네트워크: raw.githubusercontent.com)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = {
    "vtest.avi": "https://raw.githubusercontent.com/opencv/opencv/4.x/samples/data/vtest.avi",
    "Megamind.avi": "https://raw.githubusercontent.com/opencv/opencv/4.x/samples/data/Megamind.avi",
    "tree.avi": "https://raw.githubusercontent.com/opencv/opencv/4.x/samples/data/tree.avi",
}


def sh(*args, env=None):
    r = subprocess.run([str(a) for a in args], cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-3000:], r.stderr[-3000:])
        raise SystemExit(f"FAILED: {' '.join(map(str, args[:6]))}")
    return r.stdout + r.stderr


def ff(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)], check=True)


def main():
    tmp = Path(os.environ.get("SKETCHCUT_TEST_DIR") or tempfile.mkdtemp(prefix="sketchcut_e2e_"))
    src, fx, jobs = tmp / "samples", tmp / "fixtures", tmp / "jobs"
    for d in (src, fx, jobs):
        d.mkdir(parents=True, exist_ok=True)
    for name, url in SAMPLES.items():
        if not (src / name).exists():
            urllib.request.urlretrieve(url, src / name)
    enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p"]
    ff("-i", src / "vtest.avi", "-f", "lavfi", "-i", "anoisesrc=c=pink:a=0.03:d=40", "-map", "0:v", "-map", "1:a",
       "-vf", "scale=1280:-2,fps=30", "-t", "40", *enc, "-c:a", "aac", "-metadata", "creation_time=2026-01-01T10:00:00Z",
       fx / "A001.MOV")
    ff("-i", src / "Megamind.avi", "-vf", "scale=1280:-2,fps=30", *enc, "-c:a", "aac",
       "-metadata", "creation_time=2026-01-01T10:05:00Z", fx / "A002.MOV")
    ff("-i", src / "tree.avi", "-vf", "scale=1280:-2,fps=30", "-t", "20", "-an", *enc,
       "-metadata", "creation_time=2026-01-01T10:10:00Z", fx / "A003.MOV")
    ff("-i", src / "vtest.avi", "-vf", "scale=1280:-2,fps=30,gblur=sigma=9", "-t", "10", "-an", *enc,
       "-metadata", "creation_time=2026-01-01T10:15:00Z", fx / "A004_blurry.MOV")
    ff("-i", src / "vtest.avi", "-ss", "20", "-t", "12", "-vf", "crop=ih*9/16:ih:iw*0.3:0,scale=720:1280,fps=30",
       "-an", *enc, "-metadata", "creation_time=2026-01-01T10:20:00Z", fx / "A005_vertical.MOV")

    env = dict(os.environ, SKETCHCUT_JOBS=str(jobs))
    py = [sys.executable, "-m", "sketchcut"]
    sh(*py, "ingest", "t", "--local", fx, env=env)
    sh(*py, "analyze", "t", env=env)
    cat = json.loads((jobs / "t" / "catalog.json").read_text())
    blurry = next(c for c in cat["clips"].values() if "blurry" in c["name"])
    assert blurry["qc"]["verdict"] == "unusable", f"blurry clip not rejected: {blurry['qc']}"
    assert (jobs / "t" / "sheets" / "review" / "page_01.jpg").exists()
    sh(*py, "review", "t", "--set", json.dumps({
        "C001": {"rating": 4, "type": "wide", "roles": ["establishing", "crowd", "ending"]},
        "C002": {"rating": 5, "type": "close", "roles": ["hook", "people", "reaction", "highlight"]},
        "C003": {"rating": 3, "type": "detail", "roles": ["venue", "detail", "transition"]},
        "C005": {"rating": 3, "type": "wide", "roles": ["arrival", "people", "activity"]},
    }), env=env)
    brief = jobs / "t" / "brief.yaml"
    brief.write_text(brief.read_text().replace("title: ''", "title: 테스트 행사").replace("duration: 90", "duration: 30"))
    out = sh(*py, "assemble", "t", env=env)
    assert "EDL v001" in out
    sh(*py, "render", "t", env=env)
    edl = json.loads((jobs / "t" / "edl" / "edl_v001.json").read_text())
    exp_frames = round(edl["items"][-1]["rec_out"] * edl["output"]["fps"])
    got = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                          "stream=nb_read_frames", "-of", "csv=p=0", jobs / "t" / "renders" / "draft_v001.mp4"],
                         capture_output=True, text=True).stdout.strip()
    assert int(got) == exp_frames, f"frame count {got} != EDL {exp_frames}"
    qa = json.loads((jobs / "t" / "renders" / "draft_v001.qa.json").read_text())
    assert qa["true_peak_db"] is not None and qa["true_peak_db"] <= -0.9, qa
    assert abs(qa["loudness_lufs"] + 14) <= 1.0, qa
    seq = [it["clip"] for it in edl["items"]]
    sh(*py, "revise", "t", "swap #2 #3; remove #4; transition #5 dissolve 0.5; resnap", "--note", "테스트", "--render",
       env=env)
    assert (jobs / "t" / "renders" / "draft_v002.mp4").exists()
    sh(*py, "export", "t", "--media-root", "D:/footage", env=env)
    for f in ("v002.otio", "v002_premiere.xml", "v002.fcpxml", "v002.edl", "v002.md"):
        assert (jobs / "t" / "exports" / f).exists(), f
    print(f"OK — {len(edl['items'])} cuts, {edl['duration']}s, {qa['loudness_lufs']} LUFS, TP {qa['true_peak_db']} dBTP, "
          f"clips used {sorted(set(seq))} (work dir {tmp})")


if __name__ == "__main__":
    main()
