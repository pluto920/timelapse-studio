"""Read-only frame access. RGB values are linear unless explicitly marked."""

import re, json
import numpy as np
from PIL import Image

import cv2 as cv
from preflight import RAW
from guard import fresh


def save(path, rgb):
    data = (
        rgb
        if rgb.ndim == 2
        else rgb[:, :, [2, 1, 0, 3] if rgb.shape[2] == 4 else [2, 1, 0]]
    )
    ok, encoded = cv.imencode(path.suffix, data)
    if not ok:
        raise ValueError("图像编码失败")
    with path.open("xb") as f:
        f.write(encoded)


def dump(path, obj):
    with path.open("x", encoding="utf8") as f:
        json.dump(
            obj,
            f,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
            default=lambda v: v.tolist(),
        )


def display(rgb, maxval=255):
    a = np.clip(rgb, 0, 1)
    return np.rint(
        maxval * np.where(a < 0.0031308, 12.92 * a, 1.055 * a ** (1 / 2.4) - 0.055)
    ).astype("uint8" if maxval == 255 else "uint16")


def image(path, wb=None, linear=False):
    if linear and path.suffix.lower() not in (".tif", ".tiff"):
        raise ValueError("线性输入必须为 TIFF")
    if path.suffix.lower()[1:] in RAW:
        from develop import rawpy

        with rawpy.imread(str(path)) as r:
            if wb is None:
                from develop import white_balance

                wb = white_balance(r, None)
            return (
                r.postprocess(
                    output_bps=16,
                    gamma=(1, 1),
                    no_auto_bright=True,
                    adjust_maximum_thr=0,
                    user_wb=wb,
                ).astype("f")
                / 65535
            )
    with Image.open(path) as im:
        if im.info.get("icc_profile"):
            import io
            from PIL import ImageCms

            profile = ImageCms.ImageCmsProfile(io.BytesIO(im.info["icc_profile"]))
            if "srgb" not in ImageCms.getProfileName(profile).lower():
                raise ValueError("请先转换非 sRGB 色彩配置")
        if im.getexif().get(274, 1) != 1 or getattr(im, "n_frames", 1) != 1:
            raise ValueError("先校正方向或拆分多页照片")
    a = cv.imdecode(np.fromfile(path, np.uint8), cv.IMREAD_UNCHANGED)
    if a is None or a.dtype not in (np.uint8, np.uint16):
        raise ValueError("照片解码失败 " + path.name)
    if a.ndim == 2:
        a = cv.cvtColor(a, cv.COLOR_GRAY2RGB)
    if a.shape[2] != 3:
        raise ValueError("请提供三通道照片")
    if linear:
        if a.dtype != np.uint16:
            raise ValueError("需要 16 位线性 TIFF")
        return a[:, :, ::-1].astype("f") / 65535
    a = a[:, :, ::-1].astype("f") / np.iinfo(a.dtype).max
    return np.where(a <= 0.04045, a / 12.92, ((a + 0.055) / 1.055) ** 2.4)


class Frames:
    def __init__(self, a):
        folder = a.folder.resolve(strict=True)
        paths = [
            p
            for p in folder.iterdir()
            if not p.name.startswith(".") and not p.is_symlink() and p.is_file()
        ]
        exts = RAW if a.raw else {"jpg", "jpeg", "png", "tif", "tiff"}
        self.paths = sorted(
            (p for p in paths if p.suffix.lower()[1:] in exts),
            key=lambda p: (
                [
                    int(x) if x.isdigit() else x
                    for x in re.split("([0-9]+)", p.name.lower())
                ],
                p.name,
            ),
        )
        if len(self.paths) < 3:
            raise ValueError("同一机位需至少三张，RAW 加 --raw")
        self.linear = a.linear
        self.wb = None
        if a.raw:
            from develop import rawpy, white_balance

            with rawpy.imread(str(self.paths[0])) as r:
                self.wb = white_balance(r, None)
        self.shape = None
        self.out = fresh(folder, a.output)
        self.identity = self.out.stat()

    def verify(self):
        if self.out.resolve() != self.out:
            raise ValueError("输出位置异常")
        import os

        if not os.path.samestat(self.identity, self.out.stat()):
            raise ValueError("输出目录已被替换")

    def read(self, i):
        self.verify()
        if self.paths[i].is_symlink():
            raise ValueError("原片路径已变化")
        rgb = image(self.paths[i], self.wb, self.linear)
        if self.shape is None:
            self.shape = rgb.shape
        if self.shape != rgb.shape:
            raise ValueError("画幅不一致，请分段")
        return rgb

    def proxy(self, i, width):
        rgb = self.read(i)
        h, w = rgb.shape[:2]
        if width and w > width:
            rgb = cv.resize(
                rgb, (width, round(h * width / w)), interpolation=cv.INTER_AREA
            )
        return display(rgb)


def gray(rgb):
    return cv.cvtColor(rgb, cv.COLOR_RGB2GRAY)


def warp(rgb, mat):
    return cv.warpPerspective(
        rgb, mat, rgb.shape[1::-1], flags=cv.INTER_LINEAR, borderMode=cv.BORDER_CONSTANT
    )


def register(ref, cur, mask):
    # Subpixel star centroids and a robust sky transform, rejecting foreground matches.
    def stars(x):
        x = gray(display(x))
        detail = cv.subtract(x, cv.GaussianBlur(x, (0, 0), 3))
        return cv.normalize(detail, None, 0, 255, cv.NORM_MINMAX)

    left, right = stars(ref), stars(cur)
    pts = cv.goodFeaturesToTrack(left, 1500, 0.015, 6, mask=mask)
    if pts is None or len(pts) < 10:
        raise ValueError("星点不足，无法配准")
    q, valid, err = cv.calcOpticalFlowPyrLK(
        left, right, pts, None, winSize=(31, 31), maxLevel=4
    )
    good = (valid[:, 0] > 0) & (err[:, 0] < 25)
    if good.sum() < 10:
        raise ValueError("星点跟踪不足，请缩短区间")
    mat, inliers = cv.findHomography(q[good], pts[good], cv.RANSAC, 1.8)
    if (
        mat is None
        or inliers.sum() < max(9, 0.5 * good.sum())
        or not 0.7 < np.linalg.det(mat[:2, :2]) < 1.4
    ):
        raise ValueError("配准不可靠，需手工检查或缩短区间")
    return mat
