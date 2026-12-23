"""Contact-sheet companions, numeric curves and interval suggestions."""

import csv
from frames import cv, save, dump, np


def audit_csv(out, rows):
    fields = [
        "event_id", "kind", "frame", "file", "source_sha256", "time", "segment", "proxy_line",
        "length_proxy_px", "angle_deg", "strength_proxy", "dashes",
        "previous_file", "next_file", "review_status",
    ]
    with (out / "events.csv").open("x", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for i, row in enumerate(rows):
            neighbors = {}
            for name, j in (("previous_file", i - 1), ("next_file", i + 1)):
                if (
                    0 <= j < len(rows)
                    and rows[j]["segment"] == row["segment"]
                    and "error" not in rows[j]
                ):
                    neighbors[name] = rows[j]["file"]
            for event in row.get("events", []):
                writer.writerow(
                    dict(
                        event_id=event["id"],
                        kind=event["kind"],
                        frame=row["frame"],
                        file=row["file"],
                        source_sha256=row.get("sha256", ""),
                        time=row.get("exif", {}).get("DateTimeOriginal", ""),
                        segment=row["segment"],
                        proxy_line=";".join(map(str, event["line"])),
                        length_proxy_px=event["length"],
                        angle_deg=event["angle_deg"],
                        strength_proxy=event["strength"],
                        dashes=event["dashes"],
                        review_status="待摄影师复核",
                        **neighbors,
                    )
                )
    fields = [
        "frame", "file", "region", "x_proxy", "y_proxy", "width_proxy", "height_proxy",
        "luma_p50_srgb", "luma_p90_srgb", "luma_p99_srgb", "luma_p999_srgb",
        "luma_clipped_fraction",
    ]
    with (out / "roi-metrics.csv").open("x", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            if "regions" not in row:
                continue
            for name, metrics in row["regions"].items():
                x, y, width, height = metrics["box"]
                writer.writerow(
                    dict(
                        frame=row["frame"], file=row["file"], region=name,
                        x_proxy=x, y_proxy=y, width_proxy=width, height_proxy=height,
                        **dict(zip(("luma_p50_srgb", "luma_p90_srgb", "luma_p99_srgb", "luma_p999_srgb"), metrics["luma_srgb_percentiles"])),
                        luma_clipped_fraction=round(metrics["clipped_fraction"], 7),
                    )
                )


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
            neighbors = [i - 1, i, i + 1]
            triplet = []
            for n in neighbors:
                if (
                    not 0 <= n < len(rows)
                    or "error" in rows[n]
                    or rows[n]["segment"] != rows[i]["segment"]
                ):
                    triplet.append(None)
                    continue
                rgb = seq.proxy(n, 400)
                triplet.append(rgb)
                h, w = rgb.shape[:2]
                ratio = min(1, 186 / h, 290 / w)
                thumb = cv.resize(rgb, (max(1, int(w * ratio)), max(1, int(h * ratio))))
                j = len(triplet) - 1
                x, y = j * 300, k * 240
                grid[y : y + len(thumb), x : x + thumb.shape[1]] = thumb
                cv.putText(
                    grid,
                    f"{'PREV' if j == 0 else 'FRAME' if j == 1 else 'NEXT'}  #{n + 1}",
                    (x + 6, y + 218),
                    cv.FONT_HERSHEY_SIMPLEX,
                    0.44,
                    (255, 190, 90) if j == 1 else (200, 200, 200),
                    1,
                )
            if all(a is not None for a in triplet):
                current = triplet[1].astype("f")
                before, after = (a.astype("f") for a in (triplet[0], triplet[2]))
                before += np.median(current - before)
                after += np.median(current - after)
                residual = abs(current - (before + after) * 0.5)
                detail = cv.cvtColor(np.uint8(np.clip(residual * 2.0, 0, 255)), cv.COLOR_RGB2GRAY)
                detail = cv.normalize(detail, None, 0, 255, cv.NORM_MINMAX)
                heat = cv.applyColorMap(detail, cv.COLORMAP_INFERNO)
                heat = cv.cvtColor(heat, cv.COLOR_BGR2RGB)
                h, w = heat.shape[:2]
                ratio = min(1, 186 / h, 290 / w)
                thumb = cv.resize(heat, (max(1, int(w * ratio)), max(1, int(h * ratio))))
                x, y = 900, k * 240
                grid[y : y + len(thumb), x : x + thumb.shape[1]] = thumb
                cv.putText(grid, "DIFF (UNALIGNED)", (x + 6, y + 218), cv.FONT_HERSHEY_SIMPLEX, 0.44, (200, 200, 200), 1)
        save(seq.out / f"context-{first // 6 + 1}.png", grid)
