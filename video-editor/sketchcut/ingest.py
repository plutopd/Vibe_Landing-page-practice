"""Collect footage (Google Drive link or local folder), inventory it, build proxies.

Drive 공유 방법: 폴더/파일 공유 설정을 "링크가 있는 모든 사용자 → 뷰어"로 두고 링크를 전달.
"""

from __future__ import annotations

import html
import re
import shutil
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from .util import AUDIO_EXTS, IMAGE_EXTS, VIDEO_EXTS, CmdError, ffmpeg, log, probe
from .workspace import Job

DRIVE_FOLDER_RE = re.compile(r"drive\.google\.com/(?:drive/(?:u/\d+/)?folders/|embeddedfolderview\?id=)([\w-]{10,})")
DRIVE_FILE_RE = re.compile(r"(?:drive\.google\.com/(?:file/d/|open\?id=|uc\?(?:export=download&)?id=)|docs\.google\.com/\w+/d/)([\w-]{10,})")


# ---------------------------------------------------------------------------
# Google Drive
# ---------------------------------------------------------------------------

def _list_drive_folder(folder_id: str, session, depth: int = 0) -> list[tuple[str, str, str]]:
    """Return [(file_id, name, relative_dir)] using the public embedded folder view (no 50-file limit)."""
    if depth > 4:
        return []
    url = f"https://drive.google.com/embeddedfolderview?id={folder_id}#list"
    r = session.get(url, timeout=60)
    r.raise_for_status()
    page = r.text
    items: list[tuple[str, str, str]] = []
    for m in re.finditer(r'<div class="flip-entry" id="entry-([\w-]+)".*?<div class="flip-entry-title">(.*?)</div>', page, re.S):
        entry_id, name = m.group(1), html.unescape(m.group(2)).strip()
        block = m.group(0)
        if "/drive/folders/" in block or "drive/u/0/folders" in block:
            for sub_id, sub_name, sub_rel in _list_drive_folder(entry_id, session, depth + 1):
                items.append((sub_id, sub_name, str(Path(name) / sub_rel) if sub_rel else name))
        else:
            items.append((entry_id, name, ""))
    return items


def _direct_download(fid: str, out: Path, session) -> bool:
    """drive.usercontent.google.com serves the file without redirecting to per-file docs hosts
    (doc-xx-xx-docs.googleusercontent.com), which a host-allowlisted network cannot reach."""
    url = f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"
    tmp = out.with_suffix(out.suffix + ".part")
    with session.get(url, stream=True, timeout=120) as r:
        if r.status_code != 200 or "text/html" in r.headers.get("content-type", ""):
            return False
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    tmp.replace(out)
    return out.stat().st_size > 0


def download_drive(url: str, dest: Path) -> list[Path]:
    """Download a public Drive folder or file into dest. Returns downloaded paths."""
    import gdown
    import requests

    dest.mkdir(parents=True, exist_ok=True)
    got: list[Path] = []
    fm = DRIVE_FOLDER_RE.search(url)
    if fm:
        folder_id = fm.group(1)
        with requests.Session() as s:
            s.headers["User-Agent"] = "Mozilla/5.0 (sketchcut)"
            try:
                entries = _list_drive_folder(folder_id, s)
            except Exception as e:  # noqa: BLE001
                log(f"폴더 목록 조회 실패({e}) → gdown 폴더 다운로드로 재시도")
                entries = []
        if entries:
            log(f"Drive 폴더: {len(entries)}개 파일")
            seen_names: dict[str, int] = {}
            for fid, name, rel in entries:
                out_dir = dest / rel if rel else dest
                out_dir.mkdir(parents=True, exist_ok=True)
                key = str(Path(rel) / name).lower()
                seen_names[key] = seen_names.get(key, 0) + 1
                if seen_names[key] > 1:  # same file name twice in one folder (e.g. iPhone exports)
                    name = f"{Path(name).stem}__{seen_names[key]}{Path(name).suffix}"
                out = out_dir / name
                if out.exists() and out.stat().st_size > 0:
                    got.append(out)
                    continue
                log(f"  ↓ {rel + '/' if rel else ''}{name}")
                ok = False
                try:
                    with requests.Session() as s2:
                        ok = _direct_download(fid, out, s2)
                except Exception as e:  # noqa: BLE001
                    log(f"    직접 다운로드 실패({e}) → gdown 재시도")
                if not ok:
                    try:
                        ok = bool(gdown.download(id=fid, output=str(out), quiet=True, resume=True))
                    except Exception as e:  # noqa: BLE001
                        log(f"    gdown 실패: {str(e).splitlines()[-1][:120]}")
                if ok:
                    got.append(out)
                else:
                    log(f"  ! 다운로드 실패: {name} (공유 권한 확인)")
            return got
        res = gdown.download_folder(url=url, output=str(dest), quiet=False, remaining_ok=True, resume=True)
        return [Path(p) for p in (res or [])]
    fm = DRIVE_FILE_RE.search(url)
    if fm:
        res = gdown.download(id=fm.group(1), output=str(dest) + "/", quiet=False, resume=True)
        if not res:
            raise RuntimeError("Drive 파일 다운로드 실패 — 공유 설정이 '링크가 있는 모든 사용자'인지 확인하세요.")
        return [Path(res)]
    raise ValueError(f"Google Drive 링크 형식을 인식할 수 없습니다: {url}")


# ---------------------------------------------------------------------------
# Inventory
# ---------------------------------------------------------------------------

def _unpack_archives(folder: Path) -> None:
    for z in list(folder.rglob("*.zip")):
        log(f"압축 해제: {z.name}")
        with zipfile.ZipFile(z) as zf:
            for member in zf.infolist():
                target = (z.parent / member.filename).resolve()
                if not str(target).startswith(str(z.parent.resolve())):
                    continue  # zip-slip guard
                zf.extract(member, z.parent)
        z.unlink()


def _created(info: dict, path: Path) -> str:
    """Shoot time as UTC ISO. Prefer Apple's creationdate (has the local offset), then creation_time (UTC)."""
    loc = info.get("apple_creationdate")
    if loc:
        try:
            s = loc.strip()
            if len(s) >= 5 and s[-5] in "+-" and s[-3] != ":":
                s = s[:-2] + ":" + s[-2:]
            return datetime.fromisoformat(s).astimezone(timezone.utc).isoformat()
        except ValueError:
            pass
    ct = info.get("creation_time")
    if ct:
        try:
            return datetime.fromisoformat(ct.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
        except ValueError:
            return ct
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()


def _fingerprint(path: Path) -> str:
    import hashlib

    h = hashlib.md5()
    with open(path, "rb") as f:
        h.update(f.read(8 << 20))
    return f"{path.stat().st_size}:{h.hexdigest()}"


def import_local(job: Job, folder: Path, link: bool = True) -> list[Path]:
    """Bring files from a local folder into the job (symlink by default to save disk)."""
    folder = Path(folder).expanduser().resolve()
    out = []
    for p in sorted(folder.rglob("*")):
        if not p.is_file() or p.name.startswith("."):
            continue
        rel = p.relative_to(folder)
        target = job.source / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            out.append(target)
            continue
        if link:
            target.symlink_to(p)
        else:
            shutil.copy2(p, target)
        out.append(target)
    return out


def inventory(job: Job, photos: bool = True) -> dict:
    """Probe every file under source/, route audio→music/, photos→Ken Burns clips, PNG→assets,
    drop exact duplicates, assign clip IDs by shoot time."""
    from .photos import PHOTO_EXTS, exif_datetime, photo_to_clip

    _unpack_archives(job.source)
    cat = job.catalog()
    clips = cat.setdefault("clips", {})
    known = {c.get("orig") or c["file"]: cid for cid, c in clips.items()}
    fps_seen = {c.get("fingerprint") for c in clips.values()}
    assets = cat.setdefault("assets", [])
    dups = cat.setdefault("duplicates", [])
    new_videos = []
    photo_jobs = []
    for p in sorted(job.source.rglob("*")):
        if not p.is_file() or p.name.startswith(".") or p.name.endswith(".part"):
            continue
        ext = p.suffix.lower()
        rel = str(p.relative_to(job.dir))
        if ext in AUDIO_EXTS:
            dst = job.music_dir / p.name
            if not dst.exists():
                shutil.move(str(p), dst)
                log(f"음악 파일 감지 → music/{p.name}")
            continue
        if rel in known:
            continue
        if ext in IMAGE_EXTS or ext in PHOTO_EXTS:
            if not photos or ext not in PHOTO_EXTS:
                if rel not in assets:
                    assets.append(rel)
                continue
            fp = _fingerprint(p)
            if fp in fps_seen:
                dups.append(rel)
                continue
            fps_seen.add(fp)
            photo_jobs.append((p, rel, fp))
            continue
        if ext not in VIDEO_EXTS:
            continue
        fp = _fingerprint(p)
        if fp in fps_seen:
            dups.append(rel)
            log(f"  중복 파일 제외: {rel}")
            continue
        fps_seen.add(fp)
        try:
            info = probe(p)
        except CmdError as e:
            log(f"  ! 읽을 수 없는 파일 건너뜀: {p.name} ({str(e).splitlines()[0]})")
            continue
        if not info.get("has_video") or info.get("duration", 0) < 0.3:
            continue
        info["created"] = _created(info, p)
        info["fingerprint"] = fp
        new_videos.append((rel, info))

    # photos → Ken Burns clips (parallel)
    if photo_jobs:
        pdir = job.dir / "photo_clips"
        pdir.mkdir(exist_ok=True)
        log(f"사진 {len(photo_jobs)}장 → 켄번스 클립 변환")

        def conv(item):
            k, (p, rel, fp) = item
            out = pdir / f"{p.stem}_{k:03d}.mp4"
            try:
                meta = photo_to_clip(p, out, k) if not out.exists() else None
                info = probe(out)
                created = exif_datetime(p) or datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat()
                return rel, out, info, created, fp, None
            except Exception as e:  # noqa: BLE001
                return rel, out, None, None, fp, str(e)

        with ThreadPoolExecutor(max_workers=4) as ex:
            for rel, out, info, created, fp, err in ex.map(conv, list(enumerate(photo_jobs))):
                if err:
                    log(f"  ! 사진 변환 실패 {rel}: {err[:100]}")
                    continue
                info.update({"created": created, "fingerprint": fp, "photo": True, "orig": rel,
                             "has_audio": False})
                new_videos.append((str(out.relative_to(job.dir)), info))

    # Chronological IDs: existing clips keep their IDs; new ones are numbered after them by shoot time.
    new_videos.sort(key=lambda x: (x[1]["created"] or "", x[0]))
    next_n = max([int(c[1:]) for c in clips] + [0]) + 1
    for rel, info in new_videos:
        cid = f"C{next_n:03d}"
        next_n += 1
        clips[cid] = {
            "file": rel,
            "name": Path(rel).name,
            "duration": round(info["duration"], 3),
            "fps": info.get("fps"),
            "width": info.get("width"),
            "height": info.get("height"),
            "rotation": info.get("rotation", 0),
            "vcodec": info.get("vcodec"),
            "hdr": info.get("hdr", False),
            "color_transfer": info.get("color_transfer", ""),
            "bit_depth": info.get("bit_depth", 8),
            "has_audio": info.get("has_audio", False),
            "created": info["created"],
            "device": info.get("device", ""),
            "fingerprint": info.get("fingerprint"),
            "photo": bool(info.get("photo")),
            "orig": info.get("orig") or rel,
        }
    # order index by shoot time (used as a soft chronology hint)
    for i, (cid, c) in enumerate(sorted(clips.items(), key=lambda kv: (kv[1].get("created") or "", kv[1]["file"]))):
        c["order"] = i
    job.save_catalog(cat)
    total = sum(c["duration"] for c in clips.values())
    log(f"인벤토리: 클립 {len(clips)}개 (신규 {len(new_videos)}), 총 {total/60:.1f}분")
    return cat


def add_photos(job: Job, paths: list[Path]) -> list[str]:
    """Convert only the chosen photos to Ken Burns clips and register them (photos as accents, not bulk)."""
    from .photos import exif_datetime, photo_to_clip

    cat = job.catalog()
    clips = cat["clips"]
    have = {c.get("orig"): cid for cid, c in clips.items()}
    pdir = job.dir / "photo_clips"
    pdir.mkdir(exist_ok=True)
    next_n = max([int(c[1:]) for c in clips] + [0]) + 1
    added = []
    for k, p in enumerate(paths):
        rel = str(Path(p).resolve().relative_to(job.dir.resolve()))
        if rel in have:
            added.append(have[rel])
            continue
        out = pdir / f"{Path(p).stem}.mp4"
        if not out.exists():
            photo_to_clip(Path(p), out, next_n + k)
        info = probe(out)
        cid = f"C{next_n:03d}"
        next_n += 1
        clips[cid] = {"file": str(out.relative_to(job.dir)), "name": Path(p).name, "duration": round(info["duration"], 3),
                      "fps": info["fps"], "width": info["width"], "height": info["height"], "rotation": 0,
                      "vcodec": "h264", "hdr": False, "color_transfer": "", "bit_depth": 8, "has_audio": False,
                      "created": exif_datetime(Path(p)) or "", "device": "photo", "photo": True, "orig": rel,
                      "proxy": str(out.relative_to(job.dir))}
        added.append(cid)
        log(f"사진 클립 추가: {cid} ← {Path(p).name}")
    for i, (cid, c) in enumerate(sorted(clips.items(), key=lambda kv: (kv[1].get("created") or "", kv[1]["file"]))):
        c["order"] = i
    job.save_catalog(cat)
    return added


# ---------------------------------------------------------------------------
# Proxies
# ---------------------------------------------------------------------------

TONEMAP = (
    "zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=mobius:param=0.3:desat=0,zscale=t=bt709:m=bt709:r=tv"
)


def sdr_filter(clip: dict) -> str:
    """Filter prefix that converts HDR (HLG/PQ, e.g. iPhone) to Rec.709 SDR."""
    return TONEMAP + "," if clip.get("hdr") else ""


def make_proxy(job: Job, cid: str, clip: dict, long_edge: int = 1280, force: bool = False) -> Path:
    src = job.dir / clip["file"]
    out = job.proxy / f"{cid}.mp4"
    if out.exists() and not force and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    fps = clip.get("fps") or 30
    vf = sdr_filter(clip) + (
        f"scale='if(gte(iw,ih),{long_edge},-2)':'if(gte(iw,ih),-2,{long_edge})':flags=bicubic,"
        f"{'fps=60,' if fps > 61 else ''}format=yuv420p"
    )
    tmp = out.with_suffix(".tmp.mp4")
    args = ["-i", src, "-map", "0:v:0", "-map", "0:a:0?", "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-g", "15", "-bf", "0",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart", tmp]
    ffmpeg(*args)
    tmp.replace(out)
    return out


def make_proxies(job: Job, workers: int = 2, force: bool = False) -> None:
    cat = job.catalog()
    todo = [(cid, c) for cid, c in sorted(cat["clips"].items())]
    log(f"프록시 생성: {len(todo)}개 (동시 {workers})")

    def work(item):
        cid, c = item
        try:
            p = make_proxy(job, cid, c, force=force)
            return cid, str(p.relative_to(job.dir)), None
        except CmdError as e:
            return cid, None, str(e).splitlines()[-1]

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for cid, rel, err in ex.map(work, todo):
            if err:
                log(f"  ! {cid} 프록시 실패: {err}")
            else:
                cat["clips"][cid]["proxy"] = rel
    job.save_catalog(cat)
