"""Run a selected, non-destructive operation against an immutable survey index."""

import argparse, hashlib, json, subprocess
from pathlib import Path
from frames import Frames, cv, np, gray, save, dump, display, register, warp
from PIL import Image


def checked(a):
    d = json.loads(a.report.read_text(encoding="utf8"))
    a.raw = d["raw"]
    a.linear = d.get("linear", False)
    s = Frames(a)
    rows = d["rows"]
    if [p.name for p in s.paths] != [r["file"] for r in rows]:
        raise ValueError("素材范围已改变，请重新检查")
    for p, r in zip(s.paths, rows):
        with p.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != r.get("sha256"):
                raise ValueError("文件变化或无法校验 " + p.name)
    s.verify()
    return s, d


def sky_mask(a, shape, sky):
    if a.mask:
        m = cv.imdecode(np.fromfile(a.mask, np.uint8), cv.IMREAD_GRAYSCALE)
        if m is None or m.shape != shape[:2]:
            raise ValueError("天空蒙版尺寸不匹配")
        return m
    m = np.zeros(shape[:2], "uint8")
    m[: round(len(m) * sky)] = 255
    return m


def stack(s, ids, mask, ref):
    if len(ids) <= 5:
        import warnings

        samples = []
        for i in ids:
            im = s.read(i)
            if mask is not None:
                mat = register(ref, im, mask)
                im = warp(im, mat)
                im[warp(np.ones(im.shape[:2], "f"), mat) < 0.999] = np.nan
            samples.append(im)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            median = np.nanmedian(samples, axis=0)
        return np.where(np.isfinite(median), median, ref)
    # Two-pass streaming sigma clipping avoids an N-frame float array.
    mean = np.zeros_like(ref)
    m2 = np.zeros_like(ref)
    n = np.zeros((*ref.shape[:2], 1), "f")
    matrices = []
    for i in ids:
        im = s.read(i)
        mat = register(ref, im, mask) if mask is not None else np.eye(3)
        matrices.append(mat)
        aligned = warp(im, mat)
        valid = warp(np.ones(im.shape[:2], "f"), mat)[:, :, None] > 0.999
        n += valid
        delta = aligned - mean
        mean += delta * valid / np.maximum(n, 1)
        m2 += delta * (aligned - mean) * valid
    std = np.sqrt(np.maximum(m2, 0) / np.maximum(n - 1, 1))
    total = np.zeros_like(ref)
    n.fill(0)
    for i, mat in zip(ids, matrices):
        im = warp(s.read(i), mat)
        valid = (warp(np.ones(im.shape[:2], "f"), mat)[:, :, None] > 0.999) & (
            abs(im - mean) <= 1.8 * std + 0.0001
        ).all(2, keepdims=True)
        total += im * valid
        n += valid
    return np.where(n > 0, total / np.maximum(1, n), ref)


def streaks(s, d, a, ref, mask):
    if not a.events:
        raise ValueError("必须指定已人工核实的轨迹 ID")
    events = {e["id"]: (i, e) for i, r in enumerate(d["rows"]) for e in r["events"]}
    if not set(a.events) <= events.keys():
        raise ValueError("未知轨迹编号")
    allowed = set(a.frames or range(1, len(s.paths) + 1))
    for eid in a.events:
        i = events[eid][0]
        if not {i, i + 1, i + 2} <= allowed or any(
            d["rows"][j]["segment"] != d["rows"][a.ref - 1]["segment"]
            for j in (i - 1, i, i + 1)
        ):
            raise ValueError("轨迹及前后帧必须在所选片段内")
        if a.mode == "meteors" and i == a.ref - 1:
            raise ValueError("底图已含这条轨迹，请换干净的参考帧")
    result = ref.copy()
    layers = []
    repairs = {}
    for eid in a.events:
        i, e = events[eid]
        src = s.read(i)
        h, w = src.shape[:2]
        around = []
        coverage = np.ones((h, w), bool)
        for j in (i - 1, i + 1):
            other = s.read(j)
            motion = register(src, other, mask)
            coverage &= warp(np.ones((h, w), "f"), motion) > 0.999
            around.append(warp(other, motion))
        base = (around[0] + around[1]) * 0.5
        diff = np.maximum(src - base, 0)
        endpoints = np.rint(
            np.array(e["line"]).reshape(2, 2) * [w / d["proxy"][0], h / d["proxy"][1]]
        ).astype(int)
        area = np.zeros((h, w), "uint8")
        cv.line(
            area,
            tuple(endpoints[0]),
            tuple(endpoints[1]),
            255,
            max(5, round(8 * w / d["proxy"][0])),
        )
        alpha = (area > 0) & (mask > 127) & (gray(diff) > 0.004)
        alpha = cv.GaussianBlur(
            cv.dilate(alpha.astype("f"), np.ones((3, 3), "uint8")), (5, 5), 0
        )[:, :, None]
        alpha *= coverage[:, :, None]
        if not np.any(alpha > 0.01):
            raise ValueError("轨迹区域没有足够的瞬时信号")
        if a.mode == "repair":
            dest = repairs.setdefault(i, src)
            dest[:] = dest * (1 - alpha) + base * alpha
            save(
                s.out / f"mask-{eid}.png", np.rint(alpha[:, :, 0] * 255).astype("uint8")
            )
            continue
        mat = register(ref, src, mask) if a.align == "stars" else np.eye(3)
        if a.align == "radiant":
            from astro import radiant_matrix

            mat = radiant_matrix(a, d, i, a.ref - 1)
        overlay = warp(diff * alpha, mat)
        result = np.clip(result + overlay, 0, 1)
        opacity = warp(alpha[:, :, 0], mat)
        if not np.any(opacity > 0.01):
            raise ValueError("轨迹无有效重叠或位于画幅外")
        layer = np.dstack((display(warp(src, mat)), (opacity * 255).astype("uint8")))
        save(s.out / f"track-{eid}.png", layer)
        save(s.out / f"mask-{eid}.png", layer[:, :, 3])
        layers.append(eid)
    for i, rgb in repairs.items():
        save(s.out / f"repaired-{i + 1}.tif", display(rgb, 65535))
    if a.mode == "repair":
        return
    save(s.out / "combined.tif", display(result, 65535))
    if a.psd:
        from psd_tools import PSDImage
        from psd_tools.api.layers import PixelLayer

        psd = PSDImage.new("RGB", ref.shape[1::-1])
        PixelLayer.frompil(Image.fromarray(display(ref)), psd, "Base")
        for eid in layers:
            with Image.open(s.out / f"track-{eid}.png") as layer:
                PixelLayer.frompil(layer, psd, f"Track {eid}")
        for layer in psd:
            layer.visible = False
        PixelLayer.frompil(
            Image.fromarray(display(result)), psd, "Composite preview - hide to edit"
        )
        with (s.out / "tracks.psd").open("xb") as file:
            psd.save(file)


def movie(s, images, fps):
    path = s.out / "preview.mp4"
    w, h = s.shape[1::-1]
    w = min(1920, w) // 2 * 2
    h = round(w * s.shape[0] / s.shape[1] / 2) * 2
    cmd = [
        "ffmpeg",
        "-n",
        "-nostdin",
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{w}x{h}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
        "-c:v",
        "libx264",
        "-crf",
        "16",
        "-pix_fmt",
        "yuv420p",
        str(path),
    ]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
        with proc.stdin as pipe:
            for rgb in images:
                pipe.write(
                    display(
                        cv.resize(rgb, (w, h), interpolation=cv.INTER_AREA)
                    ).tobytes()
                )
        if proc.wait():
            raise ValueError("预览编码失败")


def trails(s, ids, a, mask, ref):
    acc = np.zeros_like(ref)
    weight = mask[:, :, None].astype("f") / 255
    for step, i in enumerate(ids):
        rgb = s.read(i)
        if a.style == "comet":
            acc *= a.decay
        if a.style == "fade":
            rgb *= 0.2 + 0.8 * step / max(1, len(ids) - 1)
        np.maximum(acc, rgb, out=acc)
        view = acc * weight + ref * (1 - weight)
        yield view
    if a.bridge:
        kernel = cv.getStructuringElement(cv.MORPH_ELLIPSE, (2 * a.bridge + 1,) * 2)
        view = cv.morphologyEx(view, cv.MORPH_CLOSE, kernel) * weight + ref * (
            1 - weight
        )
    save(s.out / "trails.tif", display(view, 65535))
    for _ in range(round(a.hold * a.fps)):
        yield view


def adjusted(s, ids, a, rows):
    h, w = s.shape[:2]
    for k, i in enumerate(ids):
        r = rows[i]
        rgb = s.read(i)
        balance = r["wb_delta"] if a.balance else 0
        rgb *= 2 ** r["ev_adjust"] * np.array(
            [2 ** (balance / 2), 1, 2 ** (-balance / 2)], "f"
        )
        if a.zoom > 1:
            t = k / max(1, len(ids) - 1)
            z = 1 + (a.zoom - 1) * t
            dx, dy = round(w * (1 - 1 / z)), round(h * (1 - 1 / z))
            x, y = round(dx * a.center[0]), round(dy * a.center[1])
            rgb = rgb[y : y + h - dy, x : x + w - dx]
        if a.tiff:
            save(s.out / f"frame-{i + 1:06}.tif", display(rgb, 65535))
        yield rgb


def main(a):
    s, d = checked(a)
    if a.mode == "calibrate" and not s.linear:
        raise ValueError("先以 --linear 检查线性 TIFF")
    rows = d["rows"]
    n = len(rows)
    ids = [i - 1 for i in a.frames] if a.frames else list(range(n))
    if (
        not 1 <= a.ref <= n
        or min(ids) < 0
        or max(ids) >= n
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("帧号从 1 起且不能重复")
    if any("error" in rows[i] for i in [*ids, a.ref - 1]):
        raise ValueError("请显式选择可解码帧")
    if a.mode == "labels":
        from astro import labels

        return labels(s, rows, ids, a)
    if a.mode == "ephemeris":
        from astro import sky_log

        return sky_log(s, d, a)
    if a.mode == "patch" and not a.mask:
        raise ValueError("请提供明确修补区域的蒙版")
    if len({rows[i]["segment"] for i in [*ids, a.ref - 1]}) > 1:
        raise ValueError("请指定同一段的帧号和参考帧")
    ref = s.read(a.ref - 1)
    mask = sky_mask(a, ref.shape, d["sky"])
    if a.mode == "stack":
        if len(ids) < 3:
            raise ValueError("至少选三张照片")
        sky = stack(s, ids, mask, ref)
        ground = stack(s, ids, None, ref)
        alpha = cv.GaussianBlur(mask.astype("f"), (0, 0), 2)[:, :, None] / 255
        for name, im in [
            ("sky", sky),
            ("ground", ground),
            ("combined", sky * alpha + ground * (1 - alpha)),
        ]:
            save(s.out / (name + ".tif"), display(im, 65535))
    elif a.mode == "trails":
        images = trails(s, ids, a, mask, ref)
        if a.animate:
            movie(s, images, a.fps)
        else:
            for _ in images:
                pass
    elif a.mode in ("repair", "meteors"):
        streaks(s, d, a, ref, mask)
    elif a.mode == "patch":
        if not a.frames:
            raise ValueError("需要明确选择修补帧号")
        for i in ids:
            if (
                i == 0
                or i == n - 1
                or any(
                    rows[j]["segment"] != rows[i]["segment"] or "error" in rows[j]
                    for j in [i - 1, i + 1]
                )
            ):
                raise ValueError("缺少同一片段的前后帧")
            prev, cur, nxt = [s.read(j) for j in [i - 1, i, i + 1]]
            base = (prev + nxt) * 0.5
            alpha = (mask.astype("f") / 255)[:, :, None]
            save(
                s.out / f"patch-{i + 1:06}.tif",
                display(cur * (1 - alpha) + base * alpha, 65535),
            )
    elif a.mode == "grade":
        if a.speed > 1:
            ids = [
                i
                for k, i in enumerate(ids)
                if k % a.speed == 0
                or rows[i]["events"]
                or rows[i]["key"]
                or i == ids[-1]
            ]
        movie(s, adjusted(s, ids, a, rows), a.fps)
    elif a.mode == "calibrate":
        from astro import calibrate

        calibrate(s, ids, a)
    dump(
        s.out / "recipe.json",
        dict(
            mode=a.mode,
            indices=[i + 1 for i in ids],
            options={k: str(v) for k, v in vars(a).items()},
        ),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "mode",
        choices="labels ephemeris stack trails repair meteors grade calibrate patch".split(),
    )
    for key in ["folder", "report", "output"]:
        p.add_argument(key, type=Path)
    p.add_argument("--ref", type=int, default=1)
    p.add_argument("--frames", type=int, nargs="+")
    p.add_argument("--mask", type=Path)
    p.add_argument("--events", type=int, nargs="+")
    p.add_argument("--align", choices=["fixed", "stars", "radiant"], default="fixed")
    p.add_argument("--style", choices=["normal", "comet", "fade"], default="normal")
    p.add_argument("--fps", type=int, default=25)
    p.add_argument("--hold", type=float, default=0)
    p.add_argument("--bridge", type=int, choices=range(4), default=0)
    p.add_argument("--decay", type=float, default=0.95)
    p.add_argument("--zoom", type=float, default=1)
    p.add_argument("--speed", type=int, default=1)
    p.add_argument("--center", type=float, nargs=2, default=[0.5, 0.5])
    for k in ["animate", "psd", "balance", "tiff", "xmp"]:
        p.add_argument("--" + k, action="store_true")
    for k in ["dark", "flat", "bias", "tle", "camera", "defects"]:
        p.add_argument("--" + k, type=Path)
    a = p.parse_args()
    if not (
        1 <= a.zoom <= 4
        and a.speed >= 1
        and all(0 <= v <= 1 for v in a.center)
        and 0 <= a.hold <= 60
        and 1 <= a.fps <= 120
        and 0 < a.decay <= 1
    ):
        p.error("检查运镜或速度参数")
    main(a)
