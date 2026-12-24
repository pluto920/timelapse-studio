"""Second-batch, read-only analysis for timelapse sequences."""

import argparse
import json
import math
import re
from pathlib import Path

import numpy as np
from PIL import Image

PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
RAW_EXTENSIONS = {".dng", ".nef", ".nrw", ".cr2", ".cr3", ".arw", ".raf", ".rw2", ".orf", ".pef", ".srw", ".3fr", ".iiq"}


def natural(paths):
    return sorted(paths, key=lambda p: ([int(x) if x.isdigit() else x.casefold() for x in re.split(r"([0-9]+)", p.name)], p.name))


def photo_paths(folder, manifest=None):
    root = Path(folder).resolve(strict=True)
    if manifest:
        from sequence import load
        paths, data = load(manifest, root)
        if data["mode"] != "developed":
            raise ValueError("此分析需要 developed 代理清单；RAW 请先生成代理帧清单")
    else:
        paths = [p for p in root.iterdir() if p.is_file() and not p.is_symlink() and not p.name.startswith(".") and p.suffix.lower() in PHOTO_EXTENSIONS]
    if len(paths) < 2:
        raise ValueError("分析至少需要两张普通照片")
    return natural(paths)


def proxy(path, width=480):
    with Image.open(path) as image:
        image = image.convert("RGB")
        if image.width > width:
            image = image.resize((width, max(1, round(image.height * width / image.width))), Image.Resampling.BILINEAR)
        rgb = np.asarray(image, dtype=np.float32) / 255
    return rgb, rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)


def metrics(rgb, gray):
    lap = gray[:-2, 1:-1] + gray[2:, 1:-1] + gray[1:-1, :-2] + gray[1:-1, 2:] - 4 * gray[1:-1, 1:-1]
    return {"mean": float(gray.mean()), "std": float(gray.std()), "p01": float(np.percentile(gray, 1)), "p99": float(np.percentile(gray, 99)), "black_fraction": float(np.mean(gray <= .01)), "white_fraction": float(np.mean(gray >= .99)), "sharpness": float(np.var(lap)), "rgb_mean": np.mean(rgb, axis=(0, 1)).tolist()}


def _change(a, b):
    return float(np.mean(np.abs(a - b)))


def quality(folder, output=None, width=480, manifest=None):
    paths = photo_paths(folder, manifest)
    rows, proxies = [], []
    for path in paths:
        rgb, gray = proxy(path, width)
        rows.append({"file": path.name, "metrics": metrics(rgb, gray)})
        proxies.append(gray)
    sharp = np.array([r["metrics"]["sharpness"] for r in rows])
    means = np.array([r["metrics"]["mean"] for r in rows])
    jumps = np.array([0.] + [_change(proxies[i], proxies[i - 1]) for i in range(1, len(proxies))])
    base_sharp, base_jump = max(float(np.median(sharp)), 1e-8), max(float(np.median(jumps[1:])), 1e-5)
    for i, row in enumerate(rows):
        m, flags = row["metrics"], []
        if m["black_fraction"] > .985:
            flags.append("black_or_occluded")
        if m["white_fraction"] > .20:
            flags.append("large_highlight_clip")
        if m["sharpness"] < base_sharp * .35:
            flags.append("blur_or_defocus")
        if i and jumps[i] > max(.12, 4 * base_jump):
            flags.append("scene_or_camera_change")
        if i and abs(means[i] - means[i - 1]) > .35:
            flags.append("large_brightness_jump")
        if i and _change(proxies[i], proxies[i - 1]) < .001:
            flags.append("near_duplicate")
        row["flags"] = flags
    result = {"schema_version": 2, "kind": "quality", "folder": str(Path(folder).resolve()), "count": len(paths), "width": width, "frames": rows, "policy": "候选只供复核；不会删除、移动、重命名或自动跳过原片"}
    return _write(result, output)


def segment(folder, output=None, width=320, manifest=None):
    paths = photo_paths(folder, manifest)
    proxies = [proxy(path, width)[1] for path in paths]
    jumps = [0.] + [_change(proxies[i], proxies[i - 1]) for i in range(1, len(proxies))]
    baseline = max(float(np.median(jumps[1:])), 1e-5)
    cuts = [i for i, value in enumerate(jumps) if i and value > max(.12, 6 * baseline)]
    ranges, start = [], 0
    for cut in cuts:
        if cut - start >= 2:
            ranges.append((start, cut - 1))
        start = cut
    if len(paths) - start >= 2:
        ranges.append((start, len(paths) - 1))
    result = {"schema_version": 1, "kind": "segments", "folder": str(Path(folder).resolve()), "baseline_change": baseline, "segments": [{"start": a + 1, "end": b + 1, "files": [paths[a].name, paths[b].name], "count": b - a + 1} for a, b in ranges], "cuts": [{"frame": i + 1, "file": paths[i].name, "change": jumps[i]} for i in cuts], "policy": "分段是候选；不会自动拼接或排除照片"}
    return _write(result, output)


def stabilization(folder, output=None, width=640, window=30, manifest=None):
    paths = photo_paths(folder, manifest)
    try:
        import cv2 as cv
    except ImportError:
        result = {"schema_version": 1, "kind": "stabilization", "available": False, "reason": "缺少 OpenCV，未估计旋转或仿射变换"}
        return _write(result, output)
    images = [proxy(path, width)[1].astype("f4") for path in paths]
    transforms = []
    for index in range(1, len(images)):
        points = cv.goodFeaturesToTrack((images[index - 1] * 255).astype("u1"), 800, .01, 8)
        item = {"frame": index + 1, "status": "rejected"}
        if points is not None and len(points) >= 8:
            current, valid, err = cv.calcOpticalFlowPyrLK((images[index - 1] * 255).astype("u1"), (images[index] * 255).astype("u1"), points, None, winSize=(31, 31), maxLevel=3)
            good = valid[:, 0].astype(bool) & (err[:, 0] < 30)
            if good.sum() >= 8:
                matrix, inliers = cv.estimateAffinePartial2D(points[good], current[good], method=cv.RANSAC, ransacReprojThreshold=2.0)
                if matrix is not None and inliers is not None and int(inliers.sum()) >= max(6, int(good.sum() * .5)):
                    rotation = math.degrees(math.atan2(matrix[1, 0], matrix[0, 0]))
                    scale = math.hypot(matrix[0, 0], matrix[1, 0])
                    item.update(status="accepted", matrix=matrix.tolist(), inliers=int(inliers.sum()), tracked=int(good.sum()), rotation_deg=rotation, scale=scale, translation_xy=matrix[:, 2].tolist())
        transforms.append(item)
    accepted = [x for x in transforms if x["status"] == "accepted"]
    result = {"schema_version": 1, "kind": "stabilization", "available": True, "model": "piecewise affine partial", "frames": len(paths), "accepted": len(accepted), "rejected": len(transforms) - len(accepted), "transforms": transforms, "window": window, "policy": "仅报告运动模型；正式裁切或变换前必须看试片"}
    return _write(result, output)


def hdr_motion(folder, output=None, width=640, manifest=None):
    paths = photo_paths(folder, manifest)
    if len(paths) < 2:
        raise ValueError("HDR 动态主体分析至少需要两张照片")
    a, ga = proxy(paths[0], width)
    b, gb = proxy(paths[1], width)
    try:
        import cv2 as cv
        aa, bb = cv.cvtColor((a * 255).astype('u1'), cv.COLOR_RGB2GRAY), cv.cvtColor((b * 255).astype('u1'), cv.COLOR_RGB2GRAY)
        scale = np.median(aa) / max(np.median(bb), 1)
        diff = np.abs(aa.astype('f4') - bb.astype('f4') * scale) / 255
        mask = (diff > max(.04, float(np.percentile(diff, 90)))).astype('u1')
        mask = cv.morphologyEx(mask, cv.MORPH_OPEN, np.ones((3, 3), 'u1'))
        fraction = float(mask.mean())
    except ImportError:
        fraction = _change(ga, gb)
    risk = "high" if fraction > .08 else "medium" if fraction > .02 else "low"
    result = {"schema_version": 1, "kind": "hdr_motion", "files": [paths[0].name, paths[1].name], "motion_fraction": fraction, "ghost_risk": risk, "recommendation": "动态区域退回参考曝光，静态区域再融合" if risk != "low" else "可尝试正常曝光融合", "policy": "风险估计不是自动去重影证明"}
    return _write(result, output)


def interpolation(folder, output=None, width=480, manifest=None):
    paths = photo_paths(folder, manifest)
    images = [proxy(path, width)[1] for path in paths[:min(len(paths), 12)]]
    jumps = [_change(images[i], images[i - 1]) for i in range(1, len(images))]
    variation = float(np.std(jumps) / max(np.mean(jumps), 1e-6)) if jumps else 0.
    edge = float(np.mean([metrics(proxy(path, width)[0], images[i])["sharpness"] for i, path in enumerate(paths[:len(images)])]))
    if variation > 1.2:
        recommendation, risk = "不建议补帧，先分段或保留原帧", "high"
    elif edge > .02 and np.mean(jumps) < .12:
        recommendation, risk = "可试 2 倍帧率，先看对照", "low"
    else:
        recommendation, risk = "可以试补帧，但需检查遮挡和边缘变形", "medium"
    result = {"schema_version": 1, "kind": "interpolation", "sample_frames": len(images), "mean_motion": float(np.mean(jumps)) if jumps else 0., "motion_variation": variation, "edge_energy": edge, "risk": risk, "recommendation": recommendation, "policy": "只给适用性建议，不自动改变母版帧率"}
    return _write(result, output)


def raw_compatibility(folder, output=None, width=None, manifest=None):
    root = Path(folder).resolve(strict=True)
    paths = natural([p for p in root.iterdir() if p.is_file() and not p.is_symlink() and p.suffix.lower() in RAW_EXTENSIONS])
    result = {"schema_version": 1, "kind": "raw_compatibility", "folder": str(root), "files": [], "models": {}, "policy": "兼容性报告不等于厂商风格色彩还原承诺"}
    if not paths:
        result["available"] = True
        result["reason"] = "没有找到 RAW 文件"
        return _write(result, output)
    try:
        import rawpy
    except ImportError:
        result["available"] = False
        result["reason"] = "缺少 rawpy"
        return _write(result, output)
    result["available"] = True
    for path in paths:
        item = {"file": path.name, "extension": path.suffix.lower(), "readable": False}
        try:
            with rawpy.imread(str(path)) as raw:
                item.update(readable=True, color_desc=str(raw.color_desc), colors=int(raw.num_colors), matrix=bool(raw.color_matrix.any()), size=list(raw.sizes), camera_white_balance=bool(np.isfinite(raw.camera_whitebalance).all()))
        except Exception as exc:
            item["error"] = type(exc).__name__
        result["files"].append(item)
    return _write(result, output)


def _check_width(width):
    if type(width) is not int or width < 16:
        raise ValueError("width 必须是不小于 16 的整数")


def _write(data, output):
    if output:
        path = Path(output).resolve()
        if path.exists() or path.is_symlink():
            raise ValueError("报告已存在，拒绝覆盖")
        root = Path(data.get("folder", "")).resolve() if data.get("folder") else None
        if root is not None and path.is_relative_to(root):
            raise ValueError("分析报告必须位于素材目录外")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    return data


functions = {"quality": quality, "segment": segment, "stabilize": stabilization, "hdr-motion": hdr_motion, "interpolation": interpolation, "raw-compatibility": raw_compatibility}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["quality", "segment", "stabilize", "hdr-motion", "interpolation", "raw-compatibility"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--manifest", type=Path, help="已确认的只读序列清单")
    parser.add_argument("--width", type=int, default=480)
    args = parser.parse_args()
    _check_width(args.width)
    print(json.dumps(functions[args.command](args.folder, args.output, args.width, args.manifest), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
