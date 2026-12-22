"""Export suggestions only. Offline ephemerides and rectilinear sky projection."""

from datetime import datetime, timezone, timedelta
import json
import numpy as np
from frames import cv, save, dump


def labels(s, rows, ids, a):
    from xml.etree import ElementTree as ET

    suggestions = []
    for i in ids:
        r = rows[i]
        path = s.paths[i]
        rating = 1 if r["flags"] else 5 if r.get("pick") else 4 if r["events"] else 3
        label = (
            "Red"
            if r["flags"]
            else "Green"
            if r.get("key")
            else "Yellow"
            if r["events"]
            else "Blue"
        )
        existing = any(
            p.exists() for p in (path.with_suffix(".xmp"), path.with_suffix(".XMP"))
        ) or any(k in r["exif"] for k in ("Rating", "Label"))
        suggestions.append(
            dict(
                file=path.name,
                rating=rating,
                label=label,
                existing=existing,
                key=r.get("key"),
                ev=r.get("ev_adjust"),
            )
        )
        if a.xmp and not existing:
            s.verify()
            root = ET.Element("{adobe:ns:meta/}xmpmeta")
            rdf = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
            xmp = "{http://ns.adobe.com/xap/1.0/}"
            ET.SubElement(
                ET.SubElement(root, rdf + "RDF"),
                rdf + "Description",
                {rdf + "about": "", xmp + "Rating": str(rating), xmp + "Label": label},
            )
            with (s.out / f"{i + 1:06}-{path.stem}.xmp").open("xb") as f:
                ET.ElementTree(root).write(f, encoding="utf-8", xml_declaration=True)
    dump(s.out / "ratings.json", suggestions)


def calibrate(s, ids, a):
    if not any([a.dark, a.flat, a.bias, a.defects]):
        raise ValueError("请提供同尺寸线性校准帧或缺陷蒙版")
    if s.wb:
        raise ValueError("校准使用线性 RGB TIFF，请勿混用已显影 RAW")

    def linear(path):
        rgb = cv.imdecode(np.fromfile(path, np.uint8), cv.IMREAD_UNCHANGED)
        if (
            path.suffix.lower() not in (".tif", ".tiff")
            or rgb is None
            or rgb.dtype != np.uint16
            or rgb.shape != s.shape
        ):
            raise ValueError("仅接受同尺寸三通道 16 位线性 TIFF")
        return rgb[:, :, ::-1].astype("f") / 65535

    bias = linear(a.bias) if a.bias else 0
    dark = linear(a.dark) if a.dark else bias
    gain = 1
    if a.flat:
        flat = linear(a.flat) - bias
        if np.min(flat) <= 0:
            raise ValueError("平场扣除偏置后含非正值")
        gain = np.median(flat, axis=(0, 1)) / flat
    for i in ids:
        result = np.clip((linear(s.paths[i]) - dark) * gain, 0, 1)
        if a.defects:
            m = cv.imdecode(np.fromfile(a.defects, np.uint8), cv.IMREAD_GRAYSCALE)
            if m is None or m.shape != s.shape[:2]:
                raise ValueError("请提供原尺寸缺陷蒙版")
            for c in range(3):
                result[:, :, c] = cv.inpaint(result[:, :, c], m, 3, cv.INPAINT_NS)
        save(s.out / f"linear-{i + 1:06}.tif", np.rint(result * 65535).astype("uint16"))


def config(a):
    if not a.camera:
        raise ValueError("需要本地拍摄参数 JSON")
    return json.loads(a.camera.read_text(encoding="utf8"))


def observer(c, row):
    import ephem

    t = row["exif"].get("DateTimeOriginal")
    if t:
        local = datetime.strptime(t, "%Y:%m:%d %H:%M:%S").replace(
            tzinfo=timezone(timedelta(hours=c["utc_offset"]))
        )
    else:
        local = datetime.fromisoformat(c["first_utc"]) + timedelta(
            seconds=c["interval"] * (row["frame"] - 1)
        )
        if not local.tzinfo:
            raise ValueError("时间需包含时区")
    o = ephem.Observer()
    o.lat = str(c["latitude"])
    o.lon = str(c["longitude"])
    o.elevation = c.get("elevation_m", 0)
    o.date = local.astimezone(timezone.utc).replace(tzinfo=None)
    o.pressure = 0
    return o


def direction(az, alt):
    return np.array([np.sin(az) * np.cos(alt), np.cos(az) * np.cos(alt), np.sin(alt)])


def projection(c, size):
    w, h = size
    az, alt, roll = np.radians([c["azimuth"], c["altitude"], c["roll"]])
    f = w / (2 * np.tan(np.radians(c["hfov"]) / 2))
    right = np.array([np.cos(az), -np.sin(az), 0])
    forward = direction(az, alt)
    down = np.cross(forward, right)
    R = np.array(
        [
            right * np.cos(roll) + down * np.sin(roll),
            down * np.cos(roll) - right * np.sin(roll),
            forward,
        ]
    )
    return np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1]]) @ R


def radiant_matrix(a, d, i, j):
    # Map fixed-camera rays through the local equatorial basis at both instants.
    c = config(a)
    P = projection(c, d["source"])
    lat = np.radians(c["latitude"])

    def equator(k):
        t = float(observer(c, d["rows"][k]).sidereal_time())
        return np.array(
            [
                [-np.sin(t), np.cos(t), 0],
                [-np.sin(lat) * np.cos(t), -np.sin(lat) * np.sin(t), np.cos(lat)],
                [np.cos(lat) * np.cos(t), np.cos(lat) * np.sin(t), np.sin(lat)],
            ]
        )

    return P @ equator(j) @ equator(i).T @ np.linalg.inv(P)


def sky_log(s, d, a):
    import ephem

    c = config(a)
    sat = []
    log = []
    if a.tle:
        lines = [l.strip() for l in a.tle.read_text().splitlines() if l.strip()]
        if len(lines) % 3:
            raise ValueError("需三行一组的 TLE")
        sat = [ephem.readtle(*lines[i : i + 3]) for i in range(0, len(lines), 3)]
        P = projection(c, d["proxy"])
    for row in d["rows"]:
        o = observer(c, row)
        start = o.date
        sun = ephem.Sun(o)
        moon = ephem.Moon(o)
        item = dict(
            frame=row["frame"],
            utc=str(start),
            sun_alt=float(np.degrees(float(sun.alt))),
            moon_alt=float(np.degrees(float(moon.alt))),
            moon_percent=moon.phase,
            matches=[],
        )
        for obj in sat if row["events"] else []:
            if abs(float(start) - float(obj.epoch)) > 7:
                raise ValueError("TLE 历元偏离拍摄超过七天，请提供同期数据")
            trail = []
            duration = float(row["exif"].get("ExposureTime") or c.get("exposure", 0))
            if duration <= 0:
                raise ValueError("需提供曝光秒数")
            for sec in np.linspace(0, duration, 16):
                o.date = start + sec / 86400
                obj.compute(o)
                q = P @ direction(float(obj.az), float(obj.alt))
                if q[2] > 0 and obj.alt > 0:
                    trail.append(q[:2] / q[2])
            if len(trail) < 2:
                continue
            for event in row["events"]:
                ends = np.array(event["line"]).reshape(2, 2)
                trace = np.array(trail)
                distance = (
                    np.linalg.norm(ends[:, None] - trace[None], axis=2)
                    .min(axis=1)
                    .max()
                )
                if distance < c.get("tolerance_px", 20):
                    item["matches"].append(
                        dict(
                            id=event["id"],
                            satellite=obj.name,
                            distance_px=float(distance),
                        )
                    )
        log.append(item)
    dump(s.out / "sky.json", log)
