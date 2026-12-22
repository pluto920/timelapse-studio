"""Measure tripod translation from independent textured areas, then crop once."""
import subprocess
import numpy as np
from scipy import fft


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


def offset(reference,current,path):
    shifts = []
    for a,b in zip(reference,current):
        cross = b*a.conj()
        corr = fft.irfft2(cross/np.maximum(abs(cross),1e-6),s=(len(a),len(a)))
        if corr.max()<max(0.07,12*corr.std()):
            continue
        peak = np.unravel_index(corr.argmax(),corr.shape)
        shifts.append((np.array(peak)+len(a)//2)%len(a)-len(a)//2)
    if len(shifts)>=4:
        shifts = np.array(shifts)
        median = np.rint(np.median(shifts,axis=0)).astype(int)
        if (abs(shifts-median).max(axis=1)<=1).sum()>=max(4,len(shifts)*0.65):
            return tuple(map(int,median))
    raise ValueError(f'{path.name} 静态纹理不足或运动不一致，无法可靠配准')


def measure(paths,sequence,size):
    shifts = {}
    for i,path in enumerate(paths):
        rgb = sequence.read(path)[0] if sequence else photo(path,size)
        current = tiles(rgb)
        del rgb
        if i==0:
            reference = current
        shifts[path] = offset(reference,current,path)
    dy,dx = np.abs(list(shifts.values())).max(axis=0)
    w,h = size
    zoom = max(2*dx/w,2*dy/h)
    if zoom>0.08:
        raise ValueError('稳定需要裁去超过 8% 的宽或高，请分段或检查运镜')
    cropped = (w-2*int(np.ceil(w*zoom/2)),h-2*int(np.ceil(h*zoom/2)))
    print('最大水平/垂直位移',dx,dy,'共同裁切尺寸',cropped)
    return shifts,cropped


def crop(rgb,shift,size):
    dy,dx = shift
    w,h = size
    y,x = (rgb.shape[0]-h)//2+dy,(rgb.shape[1]-w)//2+dx
    return np.ascontiguousarray(rgb[y:y+h,x:x+w])
