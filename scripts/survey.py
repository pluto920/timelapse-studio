"""Measure every readable frame; never exclude, move or modify an original."""

import argparse, hashlib, math
from datetime import datetime
from pathlib import Path
from frames import Frames, cv, np, gray, save, dump
from detect import stars, tracks, classify
from preflight import run
import json
from scipy.ndimage import median_filter
from scipy.signal import find_peaks


def exif(paths):
    result = {}
    for i in range(0, len(paths), 50):
        data = run(
            [
                "exiftool",
                "-j",
                "-n",
                "-DateTimeOriginal",
                "-ExposureTime",
                "-ISO",
                "-FNumber",
                "-Model",
                "-LensModel",
                "-Rating",
                "-Label",
                *map(str, paths[i : i + 50]),
            ],
            90,
            partial=True,
        )
        for row in json.loads(data or "[]"):
            result[Path(row.pop("SourceFile"))] = row
    return result


def settings(meta):
    try:
        return math.log2(
            float(meta["ExposureTime"])
            * float(meta["ISO"])
            / float(meta["FNumber"]) ** 2
        )
    except (KeyError, ValueError, TypeError, ZeroDivisionError):
        return None


def interval(a, b):
    try:
        return (
            datetime.strptime(b["DateTimeOriginal"], "%Y:%m:%d %H:%M:%S")
            - datetime.strptime(a["DateTimeOriginal"], "%Y:%m:%d %H:%M:%S")
        ).total_seconds()
    except (KeyError, ValueError):
        return None


def plans(rows):
    if not rows:
        return
    light = np.array([r["light_ev"] for r in rows])
    ratios = np.array([r["red_blue"] for r in rows])
    step = np.zeros(len(rows))
    for i in range(1, len(rows)):
        a, b = map(settings, [rows[i - 1]["exif"], rows[i]["exif"]])
        if a is not None and b is not None and abs(b - a) > 0.18:
            step[i] = b - a
            rows[i]["flags"].append("曝光参数变化")
    # Remove abrupt setting changes, then gradually reintroduce their long-term slope.
    cumulative = np.cumsum(step)
    from scipy.ndimage import gaussian_filter1d

    trend = gaussian_filter1d(cumulative, 8, mode="nearest") - cumulative
    base = light + trend
    flicker = np.clip(median_filter(base, 5, mode="nearest") - base, -0.22, 0.22)
    wb = gaussian_filter1d(ratios, 4, mode="nearest") - ratios
    focus = np.array([r["focus"] for r in rows])
    contrast = np.array([r["contrast"] for r in rows])
    star = np.array([r["stars"] for r in rows])
    score = (
        np.abs(np.diff(light, prepend=light[0]))
        + np.abs(np.diff(ratios, prepend=ratios[0]))
        + np.abs(step)
    )
    peaks = find_peaks(score, distance=max(2, len(rows) // 30), prominence=0.15)[0]
    keys = {0, len(rows) - 1, *peaks, *np.flatnonzero(step)}
    reference_focus, reference_contrast, reference_stars = map(
        np.median, (focus, contrast, star)
    )
    for i, r in enumerate(rows):
        flags = r["flags"]
        if focus[i] < 0.38 * reference_focus:
            flags.append("疑似失焦")
        if contrast[i] < 0.65 * reference_contrast and star[i] < 0.55 * reference_stars:
            flags.append("疑似结露或云遮")
        flash = (
            0 < i < len(rows) - 1 and light[i] > max(light[i - 1], light[i + 1]) + 0.65
        )
        if flash:
            flags.append("疑似闪电或强光")
        r.update(
            key=bool(i in keys),
            ev_adjust=round(
                float(np.clip(trend[i] + (0 if flash else flicker[i]), -3, 3)), 4
            ),
            wb_delta=round(float(np.clip(wb[i], -0.2, 0.2)), 4),
            change=float(score[i]),
            quality=float(
                np.log1p(focus[i])
                + np.log1p(star[i]) / 3
                + np.log1p(contrast[i])
                - len(flags) * 0.75
            ),
        )


def sheet(seq, rows, events, width):
    jobs = (
        [(r, e) for r in rows for e in r["events"]]
        if events
        else [(r, None) for r in rows if r["flags"] or r.get("key") or r.get("pick")]
    )
    for start in range(0, len(jobs), 24):
        chunk = jobs[start : start + 24]
        grid = np.zeros((((len(chunk) + 2) // 3) * 220, 1080, 3), "uint8")
        for j, (r, e) in enumerate(chunk):
            if "error" in r:
                continue
            a = seq.proxy(r["frame"] - 1, width)
            tag = f"#{r['frame']}"
            if e:
                x, y, u, v = e["line"]
                pad = max(35, int(e["length"] * 0.3))
                cv.rectangle(
                    a,
                    (min(x, u) - 6, min(y, v) - 6),
                    (max(x, u) + 6, max(y, v) + 6),
                    (255, 165, 30),
                    1,
                )
                a = a[
                    max(0, min(y, v) - pad) : max(y, v) + pad,
                    max(0, min(x, u) - pad) : max(x, u) + pad,
                ]
                tag += f"   event {e['id']}"
            scale = min(350 / a.shape[1], 185 / a.shape[0])
            a = cv.resize(a, None, fx=scale, fy=scale)
            y, x = j // 3 * 220, j % 3 * 360
            grid[y : y + a.shape[0], x : x + a.shape[1]] = a
            cv.putText(
                grid,
                tag,
                (x + 5, y + 209),
                cv.FONT_HERSHEY_SIMPLEX,
                0.55,
                (255, 255, 255),
                1,
            )
        save(
            seq.out / f"{'events' if events else 'review'}-{start // 24 + 1}.png", grid
        )


def center(rgb):
    small = cv.resize(rgb, (160, 90), interpolation=cv.INTER_AREA)
    edges = abs(cv.Laplacian(gray(small), cv.CV_32F))
    weight = edges + small.max(2) - small.min(2) + 1
    y, x = np.indices(weight.shape)
    return [
        float((weight * x).sum() / weight.sum() / 160),
        float((weight * y).sum() / weight.sum() / 90),
    ]


def survey(a):
    seq = Frames(a)
    meta = exif(seq.paths)
    rows = []
    seen = {}
    segment = 1
    dates = [
        interval(meta.get(p, {}), meta.get(q, {}))
        for p, q in zip(seq.paths, seq.paths[1:])
    ]
    durations = [d for d in dates if d and d > 0]
    typical = np.median(durations) if durations else 0
    prev = older = None
    hot = dust = None
    count = 0
    for i, p in enumerate(seq.paths):
        seq.verify()
        r = dict(
            frame=i + 1,
            file=p.name,
            events=[],
            track_checked=False,
            flags=[],
            exif=meta.get(p, {}),
            segment=segment,
        )
        rows.append(r)
        flags = r["flags"]
        try:
            with p.open("rb") as f:
                r["sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
            rgb = seq.proxy(i, a.width)
        except Exception as exc:
            r["error"] = str(exc)
            flags.append("解码失败")
            prev = older = None
            segment += 1
            continue
        if r["sha256"] in seen:
            flags.append("完全重复 #" + str(seen[r["sha256"]]))
        seen[r["sha256"]] = i + 1
        g = gray(rgb)
        h, w = g.shape
        sky = round(h * a.sky)
        if sky < 16:
            raise ValueError("天空区域过小")
        if hot is None:
            hot = np.zeros_like(g, "uint32")
            dust = np.zeros_like(g, "uint32")
        count += 1
        local = cv.medianBlur(g, 5)
        hot += (g.astype("f") - local) > 60
        dust += (
            cv.GaussianBlur(g, (0, 0), 3).astype("f") - cv.GaussianBlur(g, (0, 0), 12)
        ) < -8
        x, y, b, c = a.roi or (0, 0, w, h)
        if min(x, y) < 0 or min(b, c) < 4 or x + b > w or y + c > h:
            raise ValueError("测光选区超出代理画面")
        roi = rgb[y : y + c, x : x + b].reshape(-1, 3).astype("f") / 255
        med = np.median(roi, axis=0)
        light = np.mean(
            np.where(med < 0.04045, med / 12.92, ((med + 0.055) / 1.055) ** 2.4)
        )
        n, fwhm = stars(g[:sky])
        r.update(
            stars=n,
            fwhm_proxy=fwhm,
            light_ev=float(np.log2(light + 1e-5)),
            red_blue=float(np.log2((med[0] + 0.01) / (med[2] + 0.01))),
            contrast=float(g.std()),
            focus=float(cv.Laplacian(g, cv.CV_32F).var()),
            clip=float((g >= 253).mean()),
            motion=0.0,
        )
        r["warmth"] = float(med[0] - med[2])
        r["saturation"] = float(np.median(roi.max(1) - roi.min(1)))
        r["lights"] = float((g > 180).mean())
        r["center"] = center(rgb)
        if r["clip"] > 0.03:
            flags.append("亮部剪切候选")
        if prev is not None:
            last = rows[i - 1]
            dt = dates[i - 1]
            ym = last["exif"]
            zm = r["exif"]
            if dt is not None and (dt < 0 or dt > max(typical * 2.5, 2)):
                flags.append("拍摄间隔异常")
            if (
                any(ym.get(k) != zm.get(k) for k in ["Model", "LensModel"])
                or "拍摄间隔异常" in flags
            ):
                segment += 1
                prev = older = None
            else:
                (dx, dy), response = cv.phaseCorrelate(prev.astype("f"), g.astype("f"))
                r["shift"] = [dx, dy, response]
                if response > 0.15 and np.hypot(dx, dy) > max(4, w * 0.01):
                    flags.append("机位偏移候选")
                diff = g.astype("f") - prev
                diff -= np.median(diff)
                r["motion"] = float((abs(diff) > 30).mean())
                if r["motion"] > 0.45 and response < 0.08:
                    segment += 1
                    prev = older = None
                    flags.append("场景变化")
        r["segment"] = segment
        if older is not None:
            rows[i - 1]["track_checked"] = True
            rows[i - 1]["events"] = tracks(older, prev, g, sky)
            delta = prev.astype("f") - np.maximum(older, g)
            change = (delta > 45).astype("uint8")
            num, _, stats, _ = cv.connectedComponentsWithStats(change)
            if num > 1 and stats[1:, 4].max() > w * h * 0.01:
                rows[i - 1]["flags"].append("瞬时局部强光或遮挡")
            dark = (prev.astype("f") - np.minimum(older, g) < -35).astype("uint8")
            num, _, stats, _ = cv.connectedComponentsWithStats(dark)
            if num > 1 and stats[1:, 4].max() > w * h * 0.01:
                rows[i - 1]["flags"].append("瞬时暗区或遮挡")
        older, prev = prev, g
    seq.verify()
    if not count:
        dump(seq.out / "errors.json", rows)
        raise ValueError("没有可用画面，见 errors.json")
    classify(rows)
    from itertools import groupby

    for _, group in groupby(rows, key=lambda r: r["segment"]):
        valid = [r for r in group if "error" not in r]
        plans(valid)
        picks = [
            r
            for r in valid
            if not r["flags"]
            and r["focus"] > 25
            and r["contrast"] > 6
            and r["clip"] < 0.02
        ]
        if picks:
            max(picks, key=lambda r: r["quality"])["pick"] = True
    for label, acc in [("hot", hot), ("dust", dust)]:
        save(seq.out / (label + ".png"), (acc >= count * 0.9).astype("uint8") * 255)
    highlights = sorted(
        (r for r in rows if "change" in r),
        key=lambda r: r["change"] + r["motion"] + bool(r["events"]),
        reverse=True,
    )
    dump(
        seq.out / "survey.json",
        dict(
            proxy=[w, h],
            source=list(seq.shape[1::-1]),
            raw=a.raw,
            linear=a.linear,
            wb=seq.wb,
            sky=a.sky,
            rows=rows,
            highlights=[r["frame"] for r in highlights[:20]],
            unreadable=len(rows) - count,
        ),
    )
    from reports import report

    report(seq.out, rows, w, h)
    sheet(seq, rows, True, a.width)
    sheet(seq, rows, False, a.width)
    from reports import storyboard

    storyboard(seq, rows, highlights, a.width)
    print(seq.out, "可读", count, "轨迹候选", sum(len(r["events"]) for r in rows))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--raw", action="store_true")
    p.add_argument("--width", type=int, default=1920)
    p.add_argument("--sky", type=float, default=1)
    p.add_argument("--roi", type=int, nargs=4)
    p.add_argument("--linear", action="store_true", help="已确认线性 16 位 RGB TIFF")
    a = p.parse_args()
    if not 0 < a.sky <= 1 or a.width < 0:
        p.error("检查天空比例和代理宽度")
    survey(a)
