"""Develop a single-camera RAW sequence with a fixed white point and tone curve."""
import hashlib
import json
from pathlib import Path
import subprocess
from datetime import datetime

import numpy as np
from PIL import Image, ImageDraw
import rawpy
from algorithms import deflicker_corrections, source_key

EXTENSIONS = {'.dng','.nef','.nrw','.cr2','.cr3','.arw','.raf','.rw2','.orf','.pef','.srw','.3fr','.iiq'}


def metadata(paths):
    records = []
    fields = ['Make','Model','SerialNumber','LensModel','ISO','FNumber','ExposureTime',
              'DateTimeOriginal','SubSecDateTimeOriginal','Orientation','HasSettings','WhiteBalance','ExposureCompensation']
    for i in range(0,len(paths),100):
        chunk = paths[i:i+100]
        result = subprocess.check_output(['exiftool','-j','-n',*['-'+f for f in fields],*map(str,chunk)])
        by_path = {Path(row['SourceFile']): row for row in json.loads(result)}
        records.extend(by_path[path] for path in chunk)
    for key in fields:
        values = list(dict.fromkeys(str(r.get(key,'未知')) for r in records))
        if key in ('Make','Model','SerialNumber','Orientation') and len(values)>1:
            raise ValueError(f'{key} 不一致，请按机身和方向分组')
        if key != 'SerialNumber':
            print(key, len(values),'种', values[:4])
    if any(row.get('HasSettings') for row in records):
        print('包含显影设置，LibRaw 不会应用这些编辑')
    times = []
    for row in records:
        date = row.get('SubSecDateTimeOriginal') or row.get('DateTimeOriginal','')
        if date:
            try:
                times.append(datetime.fromisoformat(date[:10].replace(':','-')+date[10:]).replace(tzinfo=None))
                continue
            except ValueError:
                pass
        times.append(None)
    intervals = {}
    for i,(before,after) in enumerate(zip(times,times[1:]),1):
        if before and after:
            delta = (after-before).total_seconds()
            if delta<0:
                raise ValueError(f'拍摄时间倒序 {paths[i-1].name} → {paths[i].name}，请先核对顺序')
            if delta:
                intervals[i] = delta
    if intervals:
        typical = np.median(list(intervals.values()))
        for i,delta in intervals.items():
            if delta>2.5*typical:
                print('异常拍摄间隔',paths[i].name,delta,'秒')
    if None in times:
        print('部分拍摄时间缺失，无法完整验证时序')
    return records


def white_balance(raw, gray):
    if gray is None:
        wb = np.array(raw.camera_whitebalance,dtype=float)
        if wb[3] == 0:
            wb[3] = wb[1]
    else:
        x,y,w,h = gray
        image = raw.raw_image_visible
        if min(x,y)<0 or min(w,h)<8 or x+w>image.shape[1] or y+h>image.shape[0]:
            raise ValueError('灰卡选区须在未旋转的可见传感器区域内，至少 8×8')
        area = image[y:y+h,x:x+w]
        colors = raw.raw_colors_visible[y:y+h,x:x+w]
        levels = []
        for c in range(4):
            pixels = area[colors==c]
            if not pixels.size and c==3:
                levels.append(levels[1])
                continue
            black = raw.black_level_per_channel[c]
            if not pixels.size or np.percentile(pixels,99)>=raw.white_level*0.97 or np.median(pixels)-black < 0.01*raw.white_level:
                raise ValueError('灰卡过暗、过曝或缺少通道，重新选择中性区域')
            levels.append(np.median(pixels)-black)
        wb = 1/np.array(levels)
    if not np.isfinite(wb).all() or min(wb)<=0:
        raise ValueError('缺少有效拍摄白平衡，请改用参考帧或灰卡')
    return (wb/min(wb)).tolist()


def signature(raw):
    if raw.color_desc[:3]!=b'RGB' or raw.num_colors!=3 or not raw.color_matrix.any():
        raise ValueError('不支持此传感器或缺少颜色矩阵，请使用相机厂商软件显影')
    return raw.sizes,raw.color_desc,raw.raw_pattern.tolist() if raw.raw_pattern is not None else None


class Sequence:
    # Caller supplies a fresh directory per run and PQ mode after initialization.
    cache_dir = None

    def __init__(self,paths,a):
        if not 1<=a.reference<=len(paths) or not -5<=a.ev<=5 or not 100<=a.peak<=4000:
            raise ValueError('参考帧从 1 开始，曝光 ±5 EV，PQ 映射上限 100–4000 nit')
        self.a = a
        keys = a.key or [(1,0)]
        indices, offsets = zip(*keys)
        if (any(not float(n).is_integer() or not 1<=n<=len(paths) for n in indices)
                or sorted(set(indices))!=list(indices) or any(not -5<=v+a.ev<=5 for v in offsets)):
            raise ValueError('关键帧必须为递增的有效序号，叠加后的曝光应在 ±5 EV 内')
        self.exposure = dict(zip(paths, np.interp(np.arange(1,len(paths)+1),indices,offsets)+a.ev))
        self.records = metadata(paths)
        self.groups = {}
        if a.bracket:
            self.group(paths,a.bracket)
        self.ref = paths[a.reference-1]
        with rawpy.imread(str(self.ref)) as raw:
            self.sig = signature(raw)
            self.matrix = raw.color_matrix.copy()
            self.wb = white_balance(raw,a.gray)
            self.size = self.decode(raw).shape[1::-1]
        print('参考帧',self.ref.name,'整组白平衡',self.wb,'原尺寸',self.size,'曝光',a.ev,'EV')
        self.stats = []
        self.correction = {}
        self.hdr_reports = {}
        self.meter_report = None
        self.cache_settings = dict(raw=True, algorithm='hdr-alignmtb-ecc-v1', pq=bool(a.pq), peak=int(a.peak),
                                   bracket=a.bracket, order=a.order, reference=int(a.reference),
                                   gray=a.gray, ev=float(a.ev), key=a.key,
                                   deflicker=int(a.deflicker), start=int(a.start), limit=a.limit,
                                   frame_paths=[str(path) for path in paths],
                                   frame_hashes={str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths})

    def group(self,paths,n):
        if len(paths)%n:
            raise ValueError('包围曝光分组不完整')
        pattern = None
        for i in range(0,len(paths),n):
            rows = self.records[i:i+n]
            for k in ('ISO','FNumber'):
                if not rows[0].get(k) or any(r.get(k)!=rows[0][k] for r in rows):
                    raise ValueError('每组需固定 ISO 和光圈且包含完整 EXIF')
            times = np.array([r.get('ExposureTime',0) for r in rows],float)
            if not np.all(np.isfinite(times) & (times>0)):
                raise ValueError('缺少有效快门时间')
            ratios = times/np.median(times)
            ev = np.log2(ratios)
            if min(np.diff(sorted(ev)))<0.3 or (pattern is not None and max(abs(ev-pattern))>0.2):
                raise ValueError('包围曝光间隔或顺序异常，请检查缺片和分组')
            if pattern is None:
                pattern = ev
            order = sorted(range(n),key=lambda j:abs(ev[j]))
            self.groups[paths[i+order[0]]] = [(paths[i+j],float(ratios[j])) for j in order]
        print('包围曝光 EV',pattern,'合成帧数',len(self.groups))
        if self.a.output:
            if not self.a.order or len(self.a.order)!=n:
                raise ValueError('请按拍摄设置核实首组起点，并用 --order 指定每组相对中间帧的 EV 顺序')
            if not np.allclose(pattern,self.a.order,rtol=0,atol=0.2):
                raise ValueError('包围顺序与指定的拍摄顺序不同，请核对首组是否错位')

    def meter(self,frames):
        # Meter a sparse green grid. Never store the full decoded sequence.
        radius = self.a.deflicker//2
        if not radius:
            return
        light = []
        for path in frames:
            with rawpy.imread(str(path)) as raw:
                sample = raw.raw_image_visible[::17,::17]
                channels = raw.raw_colors_visible[::17,::17]
                green = sample[channels==1].astype(float)-raw.black_level_per_channel[1]
                if not green.size:
                    raise ValueError('无法从该传感器采样绿色通道')
                level = max(1,float(np.median(green)))/(raw.white_level-raw.black_level_per_channel[1])
                light.append(np.log2(level)+self.exposure[path])
        correction, trend, residual = deflicker_corrections(light, radius)
        self.correction = {path: float(value) for path, value in zip(frames, correction)}
        self.meter_report = dict(method='robust local linear trend', window=2*radius+1,
                                 max_abs_correction_ev=float(np.max(np.abs(correction))),
                                 residual_p95_ev=float(np.percentile(np.abs(residual), 95)),
                                 trend_ev=trend.tolist(), corrections_ev=correction.tolist())

    def decode(self,raw):
        if signature(raw)!=self.sig:
            raise ValueError('RAW 尺寸、方向或像素排列变化，请分段')
        if not np.allclose(raw.color_matrix,self.matrix,atol=0.002,rtol=0.005):
            raise ValueError('相机颜色矩阵发生变化，请分段或统一显影配置')
        return raw.postprocess(user_wb=self.wb, no_auto_bright=True, adjust_maximum_thr=0,
            output_bps=16, gamma=(1,1),highlight_mode=rawpy.HighlightMode.Blend,
            output_color=rawpy.ColorSpace.Rec2020 if self.a.pq else rawpy.ColorSpace.sRGB)

    def read(self,path):
        with rawpy.imread(str(path)) as raw:
            rgb = self.decode(raw)
            if rgb.shape[1::-1]!=self.size:
                raise ValueError(f'{path.name} 输出尺寸发生变化')
            sample = raw.raw_image_visible[::13,::13]
            stats = dict(file=path.name,ev=float(self.exposure[path]),as_shot=raw.camera_whitebalance,
                         sensor_white_fraction=float(np.mean(sample>=raw.white_level)))
        return rgb,stats

    def merge(self,path,rgb):
        import align
        reference = align.tiles(rgb)
        scale = max(self.wb)/65535
        base = rgb.astype('f')*scale
        merged = base.copy()
        for other,ratio in self.groups[path][1:]:
            alt,_ = self.read(other)
            hdr = align.hdr_register(rgb, alt)
            valid_mask = None
            if hdr is not None:
                aligned, valid, hdr_report = hdr
                alt = aligned
                valid_mask = valid
                self.hdr_reports.setdefault(path.name, []).append(dict(file=other.name, **hdr_report))
                dy, dx = 0, 0
            else:
                self.hdr_reports.setdefault(path.name, []).append(dict(file=other.name, method='integer phase correlation fallback'))
                dy,dx = align.offset(reference,align.tiles(alt),other)
            h,w = rgb.shape[:2]
            if abs(dy)>h*0.04 or abs(dx)>w*0.04:
                raise ValueError('组内位移过大，无法融合')
            left,right = max(0,-dx),min(w,w-dx)
            for y in range(max(0,-dy),min(h,h-dy),128):
                end = min(y+128,h,h-dy)
                region = np.s_[y:end,left:right]
                src = alt[y+dy:end+dy,left+dx:right+dx].astype('f')*scale
                peak = base[region].max(axis=2)
                candidate = src/ratio
                valid_region = valid_mask[y:end, left:right] if valid_mask is not None else None
                if ratio<1:
                    weight = np.clip((peak-0.72)/0.24,0,1)*np.clip((1-src.max(axis=2))/0.15,0,1)
                    weight *= candidate.max(axis=2)>=peak*0.8
                else:
                    weight = np.clip((0.20-peak)/0.16,0,1)*np.clip((0.90-src.max(axis=2))/0.15,0,1)
                    weight *= abs(candidate-base[region]).max(axis=2)<0.02+0.2*peak
                if valid_region is not None:
                    weight *= valid_region
                merged[region] += (candidate-merged[region])*weight[:,:,None]
            del alt
        return merged

    def develop(self,path):
        if self.cache_dir is not None:
            key = source_key(path, self.cache_settings)
            entry = self.cache_dir / (key+'.rgb16')
            try:
                with entry.open('rb') as file:
                    header = file.readline(65536)
                    if not header.endswith(b'\n'):
                        raise ValueError('缓存头不完整')
                    w,h = self.size
                    rgb = np.fromfile(file,dtype=np.uint16,count=w*h*3).reshape(h,w,3)
                    digest = hashlib.sha256(header)
                    digest.update(rgb)
                    if file.read(33)!=digest.digest():
                        raise ValueError('缓存校验失败')
                    source,stats = json.loads(header)
                    if source!=key or not isinstance(stats,dict):
                        raise ValueError('缓存帧不匹配')
            except (OSError,ValueError,TypeError):
                # A damaged or incomplete entry stays untouched. Re-develop below.
                rgb = None
            else:
                self.stats.append(stats)
                return rgb

        rgb,stats = self.read(path)
        merged = self.merge(path,rgb) if self.groups else None
        stats['deflicker_ev'] = self.correction.get(path,0)
        scale = max(self.wb) * 2**(float(self.exposure[path])+stats['deflicker_ev'])
        # Work in strips to keep the float working set small for full-size frames.
        for y in range(0,len(rgb),128):
            block = rgb[y:y+128]
            linear = (block.astype(np.float32)*(scale/65535) if merged is None else
                      merged[y:y+128]*(scale/max(self.wb)))
            if self.a.pq:
                linear *= 203/self.a.peak
            # Compress the brightest channel smoothly and keep RGB ratios intact.
            top = linear.max(axis=2,keepdims=True)
            excess = np.maximum(top-0.75,0)
            linear *= (0.75+excess/(1+4*excess))/np.maximum(top,0.75)
            if not self.a.pq:
                linear = np.where(linear<=0.0031308,12.92*linear,1.055*linear**(1/2.4)-0.055)
            block[:] = np.rint(np.clip(linear,0,1)*65535)
        sample = rgb[::13,::13].astype(float)/65535
        stats['rgb_percentiles'] = np.percentile(sample,[1,50,99.9]).tolist()
        if self.cache_dir is not None:
            try:
                self.cache_dir.mkdir(parents=True,exist_ok=True)
                with entry.open('xb') as file:
                    header = json.dumps([key,stats]).encode()+b'\n'
                    digest = hashlib.sha256(header)
                    digest.update(rgb)
                    file.write(header)
                    file.write(rgb)
                    file.write(digest.digest())
            except OSError:
                # Cache contention or unavailable storage must not block rendering.
                pass
        self.stats.append(stats)
        return rgb

    def proof(self,paths):
        if self.a.pq or self.a.proof.suffix.lower()!='.png':
            raise ValueError('请用 SDR 模式输出 PNG 试片联系表')
        indices = sorted({1,(len(paths)+1)//2,len(paths),self.a.reference,
                          *(int(n) for n,_ in self.a.key or [])})
        sheet = Image.new('RGB',(1440,360*((len(indices)+2)//3)), '#191919')
        draw = ImageDraw.Draw(sheet)
        for i,n in enumerate(indices):
            path = paths[n-1]
            rgb = self.develop(path)
            thumb = Image.fromarray((rgb>>8).astype('uint8'))
            thumb.thumbnail((470,310),Image.Resampling.LANCZOS)
            x,y = i%3*480,i//3*360
            sheet.paste(thumb,(x+(480-thumb.width)//2,y+5))
            draw.text((x+10,y+320),f'#{n}    EV {self.exposure[path]:+.2f}    RAW white {self.stats[-1]["sensor_white_fraction"]:.3%}',fill='white')
            del rgb
        with self.a.proof.open('xb') as file:
            sheet.save(file,format='PNG')

    def report(self,frames):
        return dict(engine='rawpy '+rawpy.__version__,libraw=rawpy.libraw_version,
                    reference=self.ref.name,wb=self.wb,settings=vars(self.a),
                    mapping='linear BT.2020, 203 nit reference → PQ' if self.a.pq else 'sRGB → BT.709',
                    groups=[[(p.name,t) for p,t in self.groups[f]] for f in frames if self.groups],
                    frames=self.stats,exif=[{k:v for k,v in r.items() if k not in ('SerialNumber','SourceFile')}
                                            for r in self.records[(self.a.start-1)*(self.a.bracket or 1):][:len(frames)*(self.a.bracket or 1)]])
