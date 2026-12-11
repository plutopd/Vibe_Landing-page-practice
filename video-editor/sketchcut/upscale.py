"""Photo upscaling for low-res stills (chat/KakaoTalk copies) — Real-ESRGAN run on CPU via onnxruntime.

No torch needed: the official .pth weights are unpickled with numpy and rebuilt as an ONNX graph
(SRVGGNetCompact for realesr-general-x4v3, RRDBNet for RealESRGAN_x4plus), then run in overlapping tiles.
Weights are downloaded once to ~/.cache/sketchcut/models (never committed).

  python -m sketchcut upscale 행사A source/chat/photo.webp          # → source/enhanced/photo_x4.png
  model "general" (default): realesr-general-x4v3, ~20 s for a 1400 px photo, natural faces
  model "x4plus": RealESRGAN_x4plus, ~15 min on 4 CPUs, smoother (can look painted on small faces)
"""

import pickle, zipfile
import numpy as np
import onnx
from onnx import helper, TensorProto, numpy_helper


# ---------- .pth loader (torch zip format) without torch ----------
def load_pth(path):
    zf = zipfile.ZipFile(path)
    root = zf.namelist()[0].split("/")[0]
    dtypes = {"FloatStorage": np.float32, "HalfStorage": np.float16, "DoubleStorage": np.float64,
              "LongStorage": np.int64, "IntStorage": np.int32}

    class Storage:
        def __init__(self, dt): self.dt = dt

    def rebuild(storage, offset, size, stride, *a):
        key, dt = storage
        buf = np.frombuffer(zf.read(f"{root}/data/{key}"), dtype=dt)
        if not size:
            return buf[offset:offset + 1].reshape(())
        st = [s * buf.itemsize for s in stride]
        return np.lib.stride_tricks.as_strided(buf[offset:], shape=size, strides=st).copy()

    class U(pickle.Unpickler):
        def find_class(self, mod, name):
            if name == "_rebuild_tensor_v2":
                return rebuild
            if name in dtypes:
                return dtypes[name]
            if mod == "collections" and name == "OrderedDict":
                import collections
                return collections.OrderedDict
            if name == "_rebuild_parameter":
                return lambda data, *a: data
            raise pickle.UnpicklingError(f"{mod}.{name}")

        def persistent_load(self, pid):
            # ('storage', storage_type, key, location, numel)
            return (pid[2], pid[1])

    sd = U(zf.open(f"{root}/data.pkl")).load()
    for k in ("params_ema", "params"):
        if k in sd:
            return sd[k]
    return sd


# ---------- graph builder ----------
class G:
    def __init__(self, sd):
        self.sd, self.nodes, self.inits, self.n = sd, [], [], 0

    def name(self, p="t"):
        self.n += 1
        return f"{p}{self.n}"

    def const(self, arr, p="c"):
        nm = self.name(p)
        self.inits.append(numpy_helper.from_array(np.asarray(arr), nm))
        return nm

    def conv(self, x, key):
        w = self.const(self.sd[key + ".weight"].astype(np.float32))
        b = self.const(self.sd[key + ".bias"].astype(np.float32))
        y = self.name()
        self.nodes.append(helper.make_node("Conv", [x, w, b], [y], pads=[1, 1, 1, 1], kernel_shape=[3, 3]))
        return y

    def op(self, typ, ins, **kw):
        y = self.name()
        self.nodes.append(helper.make_node(typ, ins, [y], **kw))
        return y

    def lrelu(self, x):
        return self.op("LeakyRelu", [x], alpha=0.2)

    def scale(self, x, s):
        return self.op("Mul", [x, self.const(np.array(s, np.float32))])

    def up2(self, x):
        return self.op("Resize", [x, "", self.const(np.array([1, 1, 2, 2], np.float32))], mode="nearest")

    def model(self, out):
        g = helper.make_graph(self.nodes, "sr",
                              [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 3, None, None])],
                              [helper.make_tensor_value_info(out, TensorProto.FLOAT, [1, 3, None, None])],
                              self.inits)
        m = helper.make_model(g, opset_imports=[helper.make_opsetid("", 17)])
        m.ir_version = 8
        return m


def build_rrdb(sd):
    g = G(sd)
    feat = g.conv("x", "conv_first")
    h = feat
    nb = 1 + max(int(k.split(".")[1]) for k in sd if k.startswith("body."))
    for i in range(nb):
        r_in = h
        for j in (1, 2, 3):
            x, xs = h, [h]
            for c in range(1, 6):
                inp = xs[0] if len(xs) == 1 else g.op("Concat", xs, axis=1)
                y = g.conv(inp, f"body.{i}.rdb{j}.conv{c}")
                if c < 5:
                    xs.append(g.lrelu(y))
                else:
                    h = g.op("Add", [g.scale(y, 0.2), x])
        h = g.op("Add", [g.scale(h, 0.2), r_in])
    feat = g.op("Add", [feat, g.conv(h, "conv_body")])
    feat = g.lrelu(g.conv(g.up2(feat), "conv_up1"))
    feat = g.lrelu(g.conv(g.up2(feat), "conv_up2"))
    out = g.conv(g.lrelu(g.conv(feat, "conv_hr")), "conv_last")
    return g.model(out)


def build_srvgg(sd):
    g = G(sd)
    idx = sorted({int(k.split(".")[1]) for k in sd if k.startswith("body.")})
    h = "x"
    for i in idx:
        if f"body.{i}.weight" in sd and sd[f"body.{i}.weight"].ndim == 4:
            h = g.conv(h, f"body.{i}")
        else:  # PReLU
            h = g.op("PRelu", [h, g.const(sd[f"body.{i}.weight"].astype(np.float32).reshape(-1, 1, 1))])
    out = g.op("DepthToSpace", [h], blocksize=4, mode="CRD")
    base = g.op("Resize", ["x", "", g.const(np.array([1, 1, 4, 4], np.float32))], mode="nearest")
    return g.model(g.op("Add", [out, base]))


def build(path):
    sd = load_pth(path)
    return build_rrdb(sd) if "conv_first.weight" in sd else build_srvgg(sd)


_SESSIONS: dict = {}


def _session(model_path):
    """One onnxruntime session per model (video frames reuse it)."""
    key = str(model_path)
    if key not in _SESSIONS:
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.intra_op_num_threads = 4
        _SESSIONS[key] = ort.InferenceSession(build(model_path).SerializeToString(), so,
                                              providers=["CPUExecutionProvider"])
    return _SESSIONS[key]


def upscale(model_path, img_rgb, tile=256, pad=16):
    sess = _session(model_path)
    x = img_rgb.astype(np.float32) / 255.0
    H, W, _ = x.shape
    S = 4
    out = np.zeros((H * S, W * S, 3), np.float32)
    for y0 in range(0, H, tile):
        for x0 in range(0, W, tile):
            y1, x1 = min(y0 + tile, H), min(x0 + tile, W)
            ya, xa, yb, xb = max(y0 - pad, 0), max(x0 - pad, 0), min(y1 + pad, H), min(x1 + pad, W)
            t = x[ya:yb, xa:xb].transpose(2, 0, 1)[None]
            r = sess.run(None, {"x": np.ascontiguousarray(t)})[0][0].transpose(1, 2, 0)
            out[y0 * S:y1 * S, x0 * S:x1 * S] = r[(y0 - ya) * S:(y0 - ya + y1 - y0) * S, (x0 - xa) * S:(x0 - xa + x1 - x0) * S]
        pass
    return (np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8)


MODELS = {
    "general": ("realesr-general-x4v3.pth",
                "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesr-general-x4v3.pth"),
    "x4plus": ("RealESRGAN_x4plus.pth",
               "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth"),
}


def model_path(model: str = "general"):
    from pathlib import Path
    import urllib.request

    fname, url = MODELS[model]
    p = Path.home() / ".cache" / "sketchcut" / "models" / fname
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".part")
        urllib.request.urlretrieve(url, tmp)
        tmp.rename(p)
    return p


def upscale_file(src, dst, model: str = "general", tile: int = 256):
    """Upscale an image file ×4 (EXIF orientation applied) and save it as PNG."""
    from pathlib import Path
    from PIL import Image

    from .photos import _open

    img = np.asarray(_open(Path(src)))  # EXIF orientation applied, RGB
    out = upscale(model_path(model), img, tile)
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(out).save(dst)
    return Path(dst)


def upscale_video(src, dst, crop=None, ranges=None, out_w: int = 1920, model: str = "general",
                  fps: float | None = None, log_every: int = 30):
    """Frame-by-frame ×4 of a (cropped) video, resized to out_w wide; audio copied, timing unchanged.

    crop: (w, h, x, y) pixels taken before upscaling (e.g. the landscape band of a vertical export).
    ranges: [(t0, t1), ...] source seconds that get the AI pass; other frames are only Lanczos-resized,
    so a 40 s clip whose edit uses 10 s costs 10 s of inference (~5 s/frame at 900×500 on 4 CPUs).
    """
    import subprocess
    from pathlib import Path

    import cv2

    from .util import probe

    info = probe(Path(src))
    fps = fps or info["fps"]
    iw, ih = info["width"], info["height"]
    cw, ch = (crop[0], crop[1]) if crop else (iw, ih)
    ow = out_w
    oh = int(round(ch * ow / cw / 2)) * 2
    vf = ["-vf", f"crop={crop[0]}:{crop[1]}:{crop[2]}:{crop[3]}"] if crop else []
    dec = subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(src), *vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           stdout=subprocess.PIPE)
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{ow}x{oh}",
                            "-r", f"{fps}", "-i", "-", "-i", str(src), "-map", "0:v", "-map", "1:a?", "-c:v", "libx264",
                            "-preset", "medium", "-crf", "14", "-pix_fmt", "yuv420p", "-c:a", "copy", "-shortest",
                            "-movflags", "+faststart", str(dst)], stdin=subprocess.PIPE)
    mp = model_path(model)
    n = cw * ch * 3
    i = ai = 0
    while True:
        buf = dec.stdout.read(n)
        if len(buf) < n:
            break
        fr = np.frombuffer(buf, np.uint8).reshape(ch, cw, 3)
        t = i / fps
        if ranges is None or any(a <= t <= b for a, b in ranges):
            out = cv2.resize(upscale(mp, fr, tile=512), (ow, oh), interpolation=cv2.INTER_AREA)
            ai += 1
            if ai % log_every == 0:
                print(f"  {ai} AI frames (t={t:.1f}s)", flush=True)
        else:
            out = cv2.resize(fr, (ow, oh), interpolation=cv2.INTER_LANCZOS4)
        enc.stdin.write(np.ascontiguousarray(out).tobytes())
        i += 1
    enc.stdin.close()
    dec.wait()
    enc.wait()
    if enc.returncode != 0:
        raise RuntimeError(f"upscale_video encode failed: {dst}")
    return {"frames": i, "ai_frames": ai, "width": ow, "height": oh, "fps": fps}


def enhance_photo_clip(job, cid: str, src: str | None = None, long_edge: int = 1920, model: str = "general",
                       ai: bool = True) -> dict:
    """Swap a photo clip for a sharper one: ×4 the original (ai=False: just re-render from the original at a
    bigger long edge), re-render the Ken Burns clip with the SAME motion (mode found by matching first/last
    frames against the old clip), and point the catalog entry at it. The cid stays, so EDLs are untouched."""
    import subprocess
    from pathlib import Path

    from .photos import photo_to_clip
    from .util import probe

    cat = job.catalog()
    c = cat["clips"][cid]
    J = job.dir
    if src is None:
        orig = c.get("orig")
        if ai:
            src = f"source/enhanced/{Path(orig).stem}_x4.png"
            if not (J / src).exists():
                upscale_file(J / orig, J / src, model)
        else:
            src = orig
    old = J / c.get("orig_clip", c["file"])
    new = J / "photo_clips" / f"{Path(c.get('orig_clip', c['file'])).stem}_x4.mp4"
    w = 320
    h = int(round(w * c["height"] / c["width"] / 2)) * 2

    def gray(p, t):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t}", "-i", str(p), "-frames:v", "1", "-vf",
                              f"scale={w}:{h}:flags=area", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                             capture_output=True).stdout
        return np.frombuffer(raw, np.uint8).reshape(h, w).astype(np.float32)

    ref = [gray(old, t) for t in (0, c["duration"] - 0.05)]
    best = None
    for mode in range(4):
        photo_to_clip(J / src, new, mode, duration=c["duration"], fps=c["fps"], long_edge=long_edge)
        d = sum(float(np.abs(r - gray(new, t)).mean()) for r, t in zip(ref, (0, c["duration"] - 0.05)))
        if best is None or d < best[0]:
            best = (d, mode)
        if d < 8:
            break
    if best[1] != mode:
        photo_to_clip(J / src, new, best[1], duration=c["duration"], fps=c["fps"], long_edge=long_edge)
    info = probe(new)
    c.setdefault("orig_clip", c["file"])
    c["file"] = c["proxy"] = str(new.relative_to(J))
    c["width"], c["height"] = info["width"], info["height"]
    c["enhanced_src"] = src
    job.save_catalog(cat)
    return {"clip": cid, "file": c["file"], "size": (info["width"], info["height"]), "mode": best[1],
            "motion_diff": round(best[0], 2)}
