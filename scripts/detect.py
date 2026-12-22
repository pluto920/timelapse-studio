"""Candidate detection only. A single linear streak is not an identified meteor."""

import numpy as np
import cv2 as cv


def detail(g):
    x = g.astype("f")
    return x - cv.GaussianBlur(x, (0, 0), 3)


def stars(g):
    d = detail(g)
    mask = (d > max(7, 6 * np.median(abs(d)))) & (
        cv.dilate(d, np.ones((5, 5), "uint8")) == d
    )
    widths = []
    coords = np.argwhere(mask)
    for y, x in coords[:: max(1, int(np.ceil(len(coords) / 400)))]:
        if 5 <= x < g.shape[1] - 5 and 5 <= y < g.shape[0] - 5:
            area = np.count_nonzero(d[y - 5 : y + 6, x - 5 : x + 6] > d[y, x] * 0.5)
            if 2 <= area <= 65:
                widths.append(2 * np.sqrt(area / np.pi))
    return int(mask.sum()), float(np.median(widths)) if widths else None


def tracks(prev, g, nxt, sky):
    # Suppress persistent structures and broad exposure changes before voting.
    signal = detail(g)
    transient = signal - np.maximum(0, np.maximum(detail(prev), detail(nxt)))
    threshold = max(10, 7 * float(np.median(abs(transient))))
    binary = (transient > threshold).astype("uint8") * 255
    binary[sky:] = 0
    length = max(18, round(min(g.shape) * 0.045))
    lines = cv.HoughLinesP(
        binary,
        1,
        np.pi / 360,
        max(12, length // 2),
        minLineLength=length,
        maxLineGap=max(9, length // 3),
    )
    if lines is None:
        return []
    found = []
    for x, y, u, v in sorted(
        lines.reshape(-1, 4).tolist(), key=lambda l: -np.hypot(l[2] - l[0], l[3] - l[1])
    )[:300]:
        size = np.hypot(u - x, v - y)
        unit = np.array([u - x, v - y]) / size
        center = np.array([(x + u) / 2, (y + v) / 2])
        normal = np.array([-unit[1], unit[0]])
        if any(
            abs((center - f["mid"]) @ normal) < 7
            and abs((center - f["mid"]) @ unit) < (size + f["length"]) / 2 + 8
            and abs(unit @ f["dir"]) > 0.97
            for f in found
        ):
            continue
        coords = np.linspace([x, y], [u, v], int(size) + 1)
        coords = np.rint(
            coords[None] + np.arange(-2, 3)[:, None, None] * normal
        ).astype(int)
        profile = transient[
            coords[:, :, 1].clip(0, g.shape[0] - 1),
            coords[:, :, 0].clip(0, g.shape[1] - 1),
        ].max(0)
        lit = profile > threshold
        if lit.mean() < 0.42:
            continue
        gaps = int(np.count_nonzero(np.diff(lit.astype(int)) == 1))
        found.append(
            dict(
                line=[x, y, u, v],
                mid=center,
                dir=unit,
                length=round(float(size), 2),
                strength=int(profile.max()),
                dashes=gaps,
                kind="飞机候选" if gaps >= 3 and lit.mean() < 0.89 else "单帧流星候选",
            )
        )
    return found


def classify(rows):
    for a, b in zip(rows, rows[1:]):
        if a["segment"] != b["segment"]:
            continue
        for x in a["events"]:
            for y in b["events"]:
                vector = y["mid"] - x["mid"]
                if (
                    abs(x["dir"] @ y["dir"]) > 0.99
                    and abs(vector @ np.array([-x["dir"][1], x["dir"][0]])) < 6
                    and np.linalg.norm(vector) < 2.2 * max(x["length"], y["length"])
                ):
                    for event in (x, y):
                        if event["kind"] != "飞机候选":
                            event["kind"] = "连续轨迹/卫星候选"
    serial = 0
    for r in rows:
        for e in r["events"]:
            serial += 1
            e["id"] = serial
            e["bright_review"] = bool(e["strength"] > 155 and e["length"] > 80)
            e["angle_deg"] = round(
                float(np.degrees(np.arctan2(*e.pop("dir")[::-1])) % 180), 2
            )
            e.pop("mid")
