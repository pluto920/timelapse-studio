"""Contact-sheet companions, numeric curves and interval suggestions."""

from frames import cv, save, dump, np


def report(out, rows, w, h):
    valid = [r for r in rows if "change" in r]
    curves = np.full((640, 1200, 3), 26, "uint8")
    for j, key in enumerate(["light_ev", "ev_adjust", "focus", "stars", "fwhm_proxy"]):
        y = j * 126 + 16
        a = np.array([r.get(key) or 0 for r in valid])
        cv.putText(
            curves,
            f"{key} {a.min():.2f} to {a.max():.2f}",
            (15, y),
            cv.FONT_HERSHEY_SIMPLEX,
            0.45,
            (210, 210, 210),
            1,
        )
        low, spread = float(a.min()), max(float(np.ptp(a)), 0.0001)
        for first, last in zip(valid, valid[1:]):
            if first["segment"] != last["segment"]:
                continue

            def point(r):
                return int(15 + 1160 * (r["frame"] - 1) / max(1, len(rows) - 1)), int(
                    y + 98 - 85 * ((r.get(key) or 0) - low) / spread
                )

            cv.line(curves, point(first), point(last), (116, 205, 194), 1)
    save(out / "curves.png", curves)

    def box(ratio):
        cx, cy = np.median([r["center"] for r in valid], axis=0)
        width = min(1, h * ratio / w)
        height = min(1, w / h / ratio)
        return [
            float(np.clip(cx - width / 2, 0, 1 - width)),
            float(np.clip(cy - height / 2, 0, 1 - height)),
            width,
            height,
        ]

    markers = []
    for key in [
        "warmth",
        "saturation",
        "motion",
        "change",
        "stars",
        "lights",
        "quality",
    ]:
        best = max(valid, key=lambda r: r[key])
        nearby = [
            r
            for r in valid
            if r["segment"] == best["segment"] and abs(r["frame"] - best["frame"]) <= 12
        ]
        markers.append(
            dict(
                reason=key,
                peak=best["frame"],
                first=nearby[0]["frame"],
                last=nearby[-1]["frame"],
            )
        )
    dump(
        out / "edit.json",
        dict(
            intervals=markers,
            crops={
                k: box(r) for k, r in [("16x9", 16 / 9), ("9x16", 9 / 16), ("1x1", 1)]
            },
            keyframes=[r["frame"] for r in valid if r["key"]],
            unexamined=[r["frame"] for r in rows if not r["track_checked"]],
        ),
    )


def storyboard(seq, rows, highlights, width):
    # Give the visual reviewer both context and full frame references, not just crops.
    indices = {
        i for i, r in enumerate(rows) if r["events"] or "疑似闪电或强光" in r["flags"]
    }
    indices.update(r["frame"] - 1 for r in highlights[:12])
    indices.update(range(0, len(rows), max(1, len(rows) // 36)))
    indices.add(len(rows) - 1)
    indices = sorted(indices)
    for first in range(0, len(indices), 6):
        group = indices[first : first + 6]
        grid = np.zeros((240 * len(group), 1200, 3), "uint8")
        for k, i in enumerate(group):
            for j, n in enumerate((i - 1, i, i + 1)):
                if (
                    not 0 <= n < len(rows)
                    or "error" in rows[n]
                    or rows[n]["segment"] != rows[i]["segment"]
                ):
                    continue
                rgb = seq.proxy(n, 400)
                h, w = rgb.shape[:2]
                ratio = min(1, 210 / h)
                thumb = cv.resize(rgb, (max(1, int(w * ratio)), max(1, int(h * ratio))))
                x, y = j * 400, k * 240
                grid[y : y + len(thumb), x : x + thumb.shape[1]] = thumb
                cv.putText(
                    grid,
                    f"#{n + 1}",
                    (x + 8, y + 230),
                    cv.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    (255, 190, 90) if j == 1 else (200, 200, 200),
                    1,
                )
        save(seq.out / f"context-{first // 6 + 1}.png", grid)
