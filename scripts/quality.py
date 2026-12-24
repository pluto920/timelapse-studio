"""Read-only anomaly screening for ordinary photo sequences."""

import argparse
import json
import re
from pathlib import Path

import numpy as np
from PIL import Image

EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def natural(paths):
    return sorted(paths, key=lambda p: ([int(x) if x.isdigit() else x.casefold() for x in re.split(r"([0-9]+)", p.name)], p.name))


def inspect(folder, output=None, width=320, manifest=None):
    if type(width) is not int or width < 16:
        raise ValueError("quality --width 必须是不小于 16 的整数")
    root = Path(folder).resolve(strict=True)
    if manifest:
        from sequence import load
        paths, data = load(manifest, root)
        if data["mode"] != "developed":
            raise ValueError("普通照片质检需要 developed 代理清单")
    else:
        paths = natural([p for p in root.iterdir() if p.is_file() and not p.is_symlink() and not p.name.startswith(".") and p.suffix.lower() in EXTENSIONS])
    if len(paths) < 2:
        raise ValueError("异常帧检查至少需要两张普通照片")
    rows, proxies = [], []
    for path in paths:
        with Image.open(path) as image:
            image = image.convert("RGB")
            if image.width > width:
                image = image.resize((width, max(1, round(image.height * width / image.width))), Image.Resampling.BILINEAR)
            rgb = np.asarray(image, dtype=np.float32) / 255
        gray = rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
        lap = gray[:-2, 1:-1] + gray[2:, 1:-1] + gray[1:-1, :-2] + gray[1:-1, 2:] - 4 * gray[1:-1, 1:-1]
        rows.append({"file": path.name, "metrics": {"mean": float(gray.mean()), "black_fraction": float(np.mean(gray <= .01)), "white_fraction": float(np.mean(gray >= .99)), "sharpness": float(np.var(lap))}})
        proxies.append(gray)
    means = np.array([row["metrics"]["mean"] for row in rows])
    sharp = np.array([row["metrics"]["sharpness"] for row in rows])
    jumps = np.array([0.] + [float(np.mean(np.abs(proxies[i] - proxies[i - 1]))) for i in range(1, len(proxies))])
    typical_sharp = max(float(np.median(sharp)), 1e-8)
    typical_jump = max(float(np.median(jumps[1:])), 1e-4)
    anomalies = []
    for i, row in enumerate(rows):
        metric, flags = row["metrics"], []
        if metric["black_fraction"] > .985:
            flags.append("疑似黑帧或遮挡")
        if metric["white_fraction"] > .20:
            flags.append("疑似大面积过曝")
        if metric["sharpness"] < typical_sharp * .35:
            flags.append("疑似失焦或严重模糊")
        if i and jumps[i] > max(.12, 4 * typical_jump):
            flags.append("画面结构突变或机位移动")
        if i and abs(means[i] - means[i - 1]) > .35:
            flags.append("亮度突变，需结合 EXIF 判断")
        if flags:
            anomalies.append({"frame": i + 1, "file": row["file"], "flags": flags, "distance_from_previous": jumps[i]})
    result = {"schema_version": 1, "folder": str(root), "count": len(paths), "width": width, "frames": rows, "anomalies": anomalies, "policy": "候选仅供复核；原片不会被删除、移动、重命名或自动跳过"}
    if output:
        destination = Path(output).resolve()
        if destination.exists() or destination.is_symlink():
            raise ValueError("异常帧报告已存在，拒绝覆盖")
        if destination.is_relative_to(root):
            raise ValueError("质检报告必须位于素材目录外")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    return result


def inspect_raw(folder, output=None, width=320):
    """Report why RAW quality screening is unavailable without rawpy."""
    try:
        __import__('rawpy')
    except ImportError:
        raise RuntimeError('RAW 质检需要 rawpy；当前只运行普通照片质检')
    raise RuntimeError('RAW 质检接口已保留，需在目标环境安装 rawpy 后实现逐帧代理')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    print(json.dumps(inspect(args.folder, args.output, manifest=args.manifest), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
