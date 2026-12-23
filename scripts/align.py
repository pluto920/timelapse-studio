"""Measure tripod translation from independent textured areas, then crop once."""
import subprocess
import numpy as np
from scipy import fft


def hdr_register(reference, current, minimum_cc=0.75):
    """Use OpenCV AlignMTB plus ECC for a conservative HDR registration."""
    try:
        import cv2 as cv
    except ImportError:
        return None
    if (reference.shape != current.shape or reference.ndim != 3 or reference.shape[2] != 3
            or reference.shape[0] < 16 or reference.shape[1] < 16
            or not np.isfinite(reference).all() or not np.isfinite(current).all()):
        return None
    ref = cv.cvtColor(reference, cv.COLOR_RGB2GRAY)
    cur = cv.cvtColor(current, cv.COLOR_RGB2GRAY)
    def proxy(image):
        image = image.astype('f4')
        lo, hi = np.percentile(image, (1, 99))
        return np.clip((image - lo) / max(hi - lo, 1), 0, 1)
    ref = proxy(ref); cur = proxy(cur)
    ref8 = np.rint(ref * 255).astype('u1')
    cur8 = np.rint(cur * 255).astype('u1')
    try:
        aligner = cv.createAlignMTB(max_bits=6, exclude_range=4, cut=True)
        shift = aligner.calculateShift(ref8, cur8)
        initial = np.array([[1, 0, shift[0]], [0, 1, shift[1]]], dtype='f4')
        cc, warp = cv.findTransformECC(
            ref, cur, initial, cv.MOTION_EUCLIDEAN,
            (cv.TERM_CRITERIA_EPS | cv.TERM_CRITERIA_COUNT, 80, 1e-5),
            None, 1,
        )
    except cv.error:
        return None
    if not np.isfinite(cc) or cc < minimum_cc or not np.isfinite(warp).all():
        return None
    determinant = float(np.linalg.det(warp[:, :2]))
    valid_fraction = None
    if not 0.98 < determinant < 1.02 or np.max(np.abs(warp[:, :2] - np.eye(2))) > 0.08:
        return None
    h, w = reference.shape[:2]
    result = cv.warpAffine(current, warp, (w, h), flags=cv.INTER_LINEAR | cv.WARP_INVERSE_MAP,
                           borderMode=cv.BORDER_CONSTANT)
    valid = cv.warpAffine(np.ones((h, w), dtype='u1'), warp, (w, h),
                          flags=cv.INTER_NEAREST | cv.WARP_INVERSE_MAP,
                          borderMode=cv.BORDER_CONSTANT).astype(bool)
    valid_fraction = float(valid.mean())
    if valid_fraction < 0.92:
        return None
    return result, valid, dict(method='OpenCV AlignMTB + ECC Euclidean', correlation=float(cc),
                               determinant=determinant, warp=warp.tolist(),
                               valid_fraction=valid_fraction)


def photo(path,size):
    data = subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-frames:v','1',
                                    '-pix_fmt','rgb48le','-f','rawvideo','-'])
    return np.frombuffer(data,'<u2').reshape(size[1],size[0],3)


def tiles(rgb):
    h,w = rgb.shape[:2]
    side = min(384,h//2,w//2)
    win = np.hanning(side).astype('f')
    result = []
    for y in np.linspace(0,h-side,3,dtype=int):
        for x in np.linspace(0,w-side,3,dtype=int):
            patch = np.log1p(rgb[y:y+side,x:x+side,1].astype('f'))
            result.append(fft.rfft2((patch-patch.mean())*win[:,None]*win))
    return result


def offset(reference,current,path,with_report=False):
    shifts = []
    responses = []
    for a,b in zip(reference,current):
        cross = b*a.conj()
        corr = fft.irfft2(cross/np.maximum(abs(cross),1e-6),s=(len(a),len(a)))
        if corr.max()<max(0.07,12*corr.std()):
            continue
        responses.append(float(corr.max()))
        peak = np.unravel_index(corr.argmax(),corr.shape)
        shifts.append((np.array(peak)+len(a)//2)%len(a)-len(a)//2)
    if len(shifts)>=4:
        shifts = np.array(shifts)
        median = np.rint(np.median(shifts,axis=0)).astype(int)
        consistent = abs(shifts-median).max(axis=1)<=1
        inliers = int(consistent.sum())
        if inliers>=max(4,len(shifts)*0.65):
            result = tuple(map(int,median))
            if with_report:
                report = dict(
                    tiles_total=len(reference), tiles_correlated=len(shifts),
                    tiles_consistent=inliers,
                    consistency_fraction=round(inliers/len(shifts),4),
                    median_peak_response=round(float(np.median(responses)),5),
                    median_tile_spread_px=round(float(np.median(np.abs(shifts-median).max(axis=1))),3),
                )
                return result, report
            return result
    raise ValueError(f'{path.name} 静态纹理不足或运动不一致，无法可靠配准')


def measure(paths,sequence,size,with_report=False):
    shifts = {}
    report = {}
    for i,path in enumerate(paths):
        rgb = sequence.read(path)[0] if sequence else photo(path,size)
        current = tiles(rgb)
        del rgb
        if i==0:
            reference = current
        if with_report:
            shifts[path], report[path.name] = offset(reference,current,path,True)
        else:
            shifts[path] = offset(reference,current,path)
    dy,dx = np.abs(list(shifts.values())).max(axis=0)
    w,h = size
    zoom = max(2*dx/w,2*dy/h)
    if zoom>0.08:
        raise ValueError('稳定需要裁去超过 8% 的宽或高，请分段或检查运镜')
    cropped = (w-2*int(np.ceil(w*zoom/2)),h-2*int(np.ceil(h*zoom/2)))
    print('最大水平/垂直位移',dx,dy,'共同裁切尺寸',cropped)
    if with_report:
        return shifts,cropped,dict(
            method='nine-window phase correlation',
            reference=paths[0].name,
            source_size=[w,h],
            shared_crop_size=list(cropped),
            crop_fraction=round(1-cropped[0]*cropped[1]/(w*h),6),
            max_abs_shift_yx=[int(dy),int(dx)],
            frames=report,
            limitations='局部相关峰与一致性指标，不是几何重投影残差；运动前景可能影响估计。',
        )
    return shifts,cropped


def crop(rgb,shift,size):
    dy,dx = shift
    w,h = size
    y,x = (rgb.shape[0]-h)//2+dy,(rgb.shape[1]-w)//2+dx
    return np.ascontiguousarray(rgb[y:y+h,x:x+w])
