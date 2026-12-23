"""Synchronized SDR review and read-only RAW bracket screening."""
import contextlib
from fractions import Fraction
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


def _probe(path):
    data = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'V:0', '-show_entries',
        'stream=width,height,avg_frame_rate,time_base,color_transfer:frame=best_effort_timestamp',
        '-of', 'json', str(path.resolve(strict=True))]))
    if not data.get('streams') or not data.get('frames'):
        raise ValueError(f'无可读视频帧 {path}')
    s = data['streams'][0]
    if s.get('color_transfer') in ('smpte2084', 'arib-std-b67'):
        raise ValueError('请先提供 SDR 对照样片')
    try:
        fps = Fraction(s['avg_frame_rate'])
        tick = Fraction(s['time_base'])
        pts = [f['best_effort_timestamp'] for f in data['frames']]
    except (KeyError, ZeroDivisionError) as exc:
        raise ValueError('帧率或时间戳缺失') from exc
    if fps <= 0 or any(abs((p-pts[0])*tick - i/fps) > min(tick, 1/(4*fps))
                       for i, p in enumerate(pts)):
        raise ValueError('需使用恒定帧率且时间戳连续的样片')
    return s['width'], s['height'], fps, len(pts)


def compare(before: Path, after: Path, out: Path) -> dict:
    if out.exists() or out.is_symlink() or out.suffix.lower() not in ('.mp4', '.mov'):
        raise ValueError('请指定未占用的 MP4 或 MOV 路径')
    w, h, fps, count = _probe(before)
    if _probe(after) != (w, h, fps, count) or h % 2:
        raise ValueError('对照样片需尺寸、帧率和帧数一致，高度为偶数')
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        clip = Path(tmp) / ('review' + out.suffix)
        subprocess.run([
            'ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-n',
            '-i', str(before.resolve()), '-i', str(after.resolve()), '-filter_complex',
            '[0:V:0]setpts=PTS-STARTPTS[l];[1:V:0]setpts=PTS-STARTPTS[r];'
            '[l][r]hstack=shortest=1[v]', '-map', '[v]', '-an', '-r', str(fps),
            '-c:v', 'libx264', '-crf', '16', '-pix_fmt', 'yuv420p', str(clip)], check=True)
        if _probe(clip) != (2*w, h, fps, count):
            raise ValueError('对照视频回读不一致')
        os.link(clip, out)
    return dict(output=str(out.resolve()), left=str(before), right=str(after),
                width=2*w, height=h, fps=str(fps), frames=count, duration=float(count/fps))


def _proxy(path):
    import cv2 as cv
    import rawpy
    with rawpy.imread(str(path)) as raw:
        green = raw.postprocess(half_size=True, output_bps=16, gamma=(1, 1),
            output_color=rawpy.ColorSpace.raw, user_wb=[1]*4, no_auto_bright=True,
            adjust_maximum_thr=0)[:, :, 1]
    h, w = green.shape
    if w > 640:
        green = cv.resize(green, (640, max(1, round(h*640/w))), interpolation=cv.INTER_AREA)
    return green.astype('float32') / 65535


def _motion(images, ev):
    import cv2 as cv
    import numpy as np
    anchor = images[int(np.argmin(abs(ev)))]
    anchor_ev = float(ev[int(np.argmin(abs(ev)))])
    scores = []
    for image, offset in zip(images, ev):
        if image is anchor:
            continue
        if image.shape != anchor.shape:
            raise ValueError('包围组画幅不一致')
        # Compare in the darker exposure domain, clipping both at the shared ceiling.
        delta = float(offset) - anchor_ev
        scale = min(1., 2.**delta)
        a = anchor * scale
        b = image * min(1., 2.**-delta)
        ceiling = .97 * 2.**-abs(delta)
        # Register global camera translation on contrast-normalized proxies so
        # camera shake does not masquerade as subject motion in the bracket.
        def normalized(x):
            lo, hi = np.percentile(x, (2, 98))
            return np.clip((x-lo) / max(hi-lo, 1e-6), 0, 1).astype('float32')

        aa, bb = normalized(np.minimum(a, ceiling)), normalized(np.minimum(b, ceiling))
        shift, response = cv.phaseCorrelate(aa, bb, cv.createHanningWindow(
            (aa.shape[1], aa.shape[0]), cv.CV_32F))
        if response < .08:
            continue
        affine = np.array([[1, 0, -shift[0]], [0, 1, -shift[1]]], dtype='float32')
        b = cv.warpAffine(b, affine, (b.shape[1], b.shape[0]),
                          flags=cv.INTER_LINEAR, borderMode=cv.BORDER_CONSTANT)
        valid = cv.warpAffine(np.ones(b.shape, dtype='uint8'), affine,
                              (b.shape[1], b.shape[0]), flags=cv.INTER_NEAREST,
                              borderMode=cv.BORDER_CONSTANT) > 0
        valid &= (np.minimum(a, b) < ceiling) & (np.maximum(a, b) > .01)
        if valid.mean() < .01:
            continue
        delta = abs(np.minimum(a, ceiling) - np.minimum(b, ceiling))
        changed = valid & (delta > .008 + .18*np.minimum(a, b))
        coherent = cv.boxFilter(changed.astype('float32'), -1, (3, 3)) > .55
        scores.append(float((coherent & valid).sum() / valid.sum()))
    score = max(scores, default=None)
    risk = 'high' if score is not None and score >= .005 else (
        'unknown' if len(scores) < len(images)-1 else 'low')
    return dict(ghost_risk=risk, motion_fraction=score, usable_pairs=len(scores))


def hdr(folder: Path) -> dict:
    import develop
    import numpy as np
    paths = sorted((p for p in folder.resolve(strict=True).iterdir() if p.is_file()
                    and not p.is_symlink() and not p.name.startswith('.')
                    and p.suffix.lower() in develop.EXTENSIONS),
                   key=lambda p: ([int(x) if x.isdigit() else x.casefold()
                                   for x in re.split('([0-9]+)', p.name)], p.name))
    result = dict(raw_count=len(paths), candidates=[], gaps=[])
    if len(paths) < 3:
        return result
    with contextlib.redirect_stdout(None):
        rows = develop.metadata(paths)
    numbers = [re.fullmatch(r'(.*?)([0-9]+)', p.stem) for p in paths]
    gaps = [i for i, (a, b) in enumerate(zip(numbers, numbers[1:]), 1)
            if a and b and (a[1] != b[1] or int(b[2]) != int(a[2])+1)]
    result['gaps'] = [paths[i].name for i in gaps]
    for n in (3, 5):
        if len(paths) % n or any(i % n for i in gaps):
            continue
        times = np.array([r.get('ExposureTime', 0) for r in rows], float).reshape(-1, n)
        if not np.all(np.isfinite(times) & (times > 0)):
            continue
        ev = np.log2(times / np.median(times, axis=1, keepdims=True))
        if np.diff(np.sort(ev), axis=1).min() < .3 or abs(ev-ev[0]).max() > .2:
            continue
        if any(not rows[i].get(k) or any(r.get(k) != rows[i][k] for r in rows[i:i+n])
               for i in range(0, len(paths), n) for k in ('ISO', 'FNumber')):
            continue
        groups = []
        for i, offsets in enumerate(ev):
            batch = paths[i*n:(i+1)*n]
            motion = _motion([_proxy(p) for p in batch], offsets)
            groups.append(dict(group=i+1, files=[p.name for p in batch],
                               anchor=batch[int(np.argmin(abs(offsets)))].name, **motion))
        result['candidates'].append(dict(bracket=n, order_ev=ev[0].tolist(), groups=groups))
    return result
