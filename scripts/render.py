"""Render one naturally sorted RAW or developed sRGB photo sequence."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
from fractions import Fraction
from PIL import Image
from guard import existing_state, outside

SIZES = {'original': None, '1080p': (1920,1080), '4k': (3840,2160),
         '6k': (6144,3456), '8k': (7680,4320)}
FORMATS = {'JPEG':'jpg', 'TIFF':'tif', 'PNG':'png'}


def scan(folder,a):
    extensions = {'.jpg','.jpeg','.png','.tif','.tiff'}
    sequence = None
    if a.raw:
        import develop
        extensions = develop.EXTENSIONS
    if a.manifest:
        from sequence import load
        paths, manifest_data = load(a.manifest, folder)
        if manifest_data['mode'] != ('raw' if a.raw else 'developed'):
            raise ValueError('序列清单模式与 --raw 不一致')
    else:
        paths = sorted((p for p in folder.iterdir() if not p.is_symlink() and p.is_file() and not p.name.startswith('.')
                        and p.suffix.lower() in extensions),
                       key=lambda p: ([int(s) if s.isdigit() else s.casefold()
                                       for s in re.split('([0-9]+)', p.name)], p.name))
    if len(paths) < 2:
        raise ValueError('所选类型至少需要两张照片')
    if a.raw:
        if any(p.suffix.lower()=='.xmp' for p in folder.iterdir()):
            print('发现 XMP，RAW 显影不应用 Lightroom 编辑')
        sequence = develop.Sequence(paths,a)
        first = sequence.size,'RAW','RGB',None
    previous = None
    gaps = []
    for i, path in enumerate(paths):
        if not a.raw:
            with Image.open(path) as im:
                if im.format not in FORMATS or im.mode not in ('RGB','L') or im.getexif().get(274,1) != 1 or getattr(im,'n_frames',1) != 1:
                    raise ValueError(f'{path.name} 请先转为方向已校正的单张 RGB sRGB 照片，去除透明通道')
                info = im.size, im.format, im.mode, im.info.get('icc_profile')
                if i == 0:
                    first = info
                elif info != first:
                    raise ValueError(f'{path.name} 尺寸、格式、颜色模式或 ICC 不一致，请分组')
        nums = re.search(r'^(.*?)([0-9]+)$', path.stem)
        if nums:
            prefix, number = nums[1], int(nums[2])
            if previous and previous != (prefix,number-1):
                gaps.append(path.name)
            previous = prefix, number
    print(len(paths), paths[0].name, '→', paths[-1].name, first[:3], 'ICC 嵌入' if first[3] else '无 ICC')
    if gaps:
        print('编号不连续或前缀变化，涉及',len(gaps),'处，前五处',gaps[:5])
    return paths, first[0], FORMATS.get(first[1]), gaps, sequence


def render(a):
    if a.output_dir:
        output_dir = a.output_dir.resolve()
        if a.output:
            if a.output.is_absolute() and a.output.parent.resolve() != output_dir:
                raise ValueError('--output 与 --output-dir 不一致')
        else:
            a.output = output_dir / f'{a.folder.name}_timelapse.mp4'
    elif a.output is None and a.decision is not None:
        a.output = a.folder.resolve() / '延时摄影工作流输出' / f'{a.folder.name}_timelapse.mp4'
    if a.output and a.output.parent == a.folder.resolve() / '延时摄影工作流输出':
        a.output.parent.mkdir(mode=0o700, exist_ok=True)
    for target in (a.output,a.proof):
        if target:
            outside(a.folder,target,allow_output_root=True)
    if a.output:
        a.output = a.output.resolve()
    if a.proof:
        a.proof = a.proof.resolve()
    if a.mbps is not None and (not a.output or a.output.suffix!='.mp4' or not math.isfinite(a.mbps) or a.mbps<0.001):
        raise ValueError('--mbps 只用于 HEVC MP4，目标平均码率至少 0.001 Mbps。ProRes HQ 由档位决定码率')
    if a.order and not a.bracket:
        raise ValueError('--order 需配合 --bracket 使用')
    if a.bracket and (not a.raw or a.proof or a.allow_gaps):
        raise ValueError('包围曝光需要连续 RAW，请用短视频试片')
    rate = a.out_fps or a.fps
    if not 1 <= a.fps <= rate <= 120 or (rate > a.fps) != (a.smooth == 'motion'):
        raise ValueError('帧率需在 1–120，仅 motion 需要更高的 --out-fps')
    if a.proof and a.output:
        raise ValueError('联系表不同时导出视频')
    if not a.raw and (a.proof or a.key or a.ev or a.gray or a.reference!=1 or a.peak!=1000):
        raise ValueError('显影参数仅适用于 --raw')
    paths, original, ext, gaps, sequence = scan(a.folder.resolve(),a)
    if a.output:
        if a.decision is None:
            raise ValueError('正式输出必须提供已获用户批准的 --decision；省略输出文件可只做预检')
        import workflow
        workflow.validate_decision(a.decision, a.folder, paths, workflow.options_from_args(a))
    if a.bracket:
        paths = list(sequence.groups)
    if a.proof:
        sequence.proof(paths)
    if not a.output:
        return
    if gaps and not a.allow_gaps:
        raise ValueError('请确认编号跳变，允许按现有照片连续合成时加 --allow-gaps')
    out = a.output.absolute()
    if sequence:
        sequence.cache_dir = out.parent / '.timelapse-cache'
    if out.exists() or out.is_symlink() or out.suffix not in ('.mov','.mp4'):
        raise ValueError('请指定未使用的 .mov 或 .mp4 文件名')
    job = None
    if a.start < 1 or (a.limit is not None and a.limit < 2):
        raise ValueError('起始序号从 1 开始，至少选两张')
    frames = paths[a.start-1:][:a.limit]
    if len(frames) < max(2,a.deflicker,4 if a.smooth=='motion' else 2):
        raise ValueError('选中帧数不足，请扩大范围或减小平滑窗口')
    w,h = SIZES[a.size] or original
    source_size = original
    shifts = {}
    alignment_report = None
    if a.stabilize:
        import align
        shifts,source_size,alignment_report = align.measure(frames,sequence,original,True)
    if w%2 or h%2:
        raise ValueError('请使用偶数宽高或固定分辨率')
    master = out.suffix == '.mov'
    pix = 'yuv422p10le' if master else 'yuv420p10le'
    prim,trc,matrix = ('bt2020','smpte2084','bt2020nc') if a.pq else ('bt709','bt709','bt709')
    filters = ['format=gbrp16le']
    if not SIZES[a.size] and source_size!=original:
        filters.append(f'scale={w}:{h}:flags=lanczos')
    if SIZES[a.size]:
        if a.fit=='crop':
            filters += [f'scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos',f'crop={w}:{h}']
        else:
            filters += [f'scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos',f'pad={w}:{h}:(ow-iw)/2:(oh-ih)/2']
    source = 'pin=bt2020:tin=linear' if a.raw and a.pq else 'pin=bt709:tin=iec61966-2-1'
    npl = a.peak if a.raw and a.pq else 100
    filters += ['setsar=1',f'zscale={source}:min=gbr:rin=full:p={prim}:t={trc}:m={matrix}:r=limited:npl={npl}:dither=error_diffusion','format=yuv444p10le']
    if a.deflicker and not sequence:
        filters.append(f'deflicker=size={a.deflicker}:mode=am')
    if a.smooth=='blend':
        filters.append('tmix=frames=3:weights=1 2 3')
    if a.deflicker and not sequence:
        filters.append('limiter=min=64:max=940:planes=1')
    count = round(len(frames)*rate/a.fps)
    if a.smooth=='motion':
        # A single shot can have exposure jumps that resemble scene cuts.
        filters += ['tpad=stop_mode=clone:stop=3',
                    f'minterpolate=fps={rate}:mi_mode=mci:mc_mode=aobmc:vsbmc=1:scd=none']
    filters += [f'trim=end_frame={count}',f'format={pix}',f'setparams=range=limited:color_primaries={prim}:color_trc={trc}:colorspace={matrix}']
    quality = ['-b:v',f'{a.mbps:.3f}M'] if a.mbps else ['-crf','18']
    codec = (['-c:v','prores_ks','-profile:v','3'] if master else
             ['-c:v','libx265',*quality,'-tag:v','hvc1','-x265-params','log-level=error'])
    if a.job:
        from checkpoint import Job
        decision = json.loads(a.decision.read_text(encoding='utf8'))
        job_path = a.job.resolve()
        if job_path.exists():
            existing_state(a.folder, job_path, allow_output_root=True)
        else:
            outside(a.folder, job_path, allow_output_root=True)
        job = Job(job_path, decision['source_manifest'], vars(a))
        if job.complete_stage('render'):
            raise ValueError('job 已完成；请更换新的输出文件和 job 文件，避免覆盖既有交付')
        job.start('render')
    try:
        with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
            if sequence or shifts:
                report = out.with_suffix(out.suffix+'.json')
                if report.exists() or report.is_symlink():
                    raise ValueError('同名显影记录已存在')
                inputs = ['-f','rawvideo','-pixel_format','rgb48le','-video_size',f'{source_size[0]}x{source_size[1]}','-i','pipe:0']
            else:
                for i,p in enumerate(frames):
                    os.symlink(p,Path(tmp)/f'{i:08d}.{ext}')
                inputs = ['-i',str(Path(tmp)/('%08d.'+ext))]
            video = Path(tmp)/('video'+out.suffix)
            cmd = ['ffmpeg','-v','error','-stats','-nostdin','-xerror','-framerate',str(a.fps),
                   *inputs,'-vf',','.join(filters),'-fps_mode','passthrough',
                   *codec,'-color_primaries',prim,'-color_trc',trc,'-colorspace',matrix,'-color_range','tv',str(video)]
            if sequence:
                sequence.meter(frames)
            if sequence or shifts:
                with subprocess.Popen(cmd,stdin=subprocess.PIPE) as process:
                    with process.stdin as pipe:
                        for path in frames:
                            rgb = sequence.develop(path) if sequence else align.photo(path,original)
                            if shifts:
                                rgb = align.crop(rgb,shifts[path],source_size)
                            pipe.write(memoryview(rgb).cast('B'))
                            del rgb
                    if process.wait():
                        raise ValueError('图像序列编码失败')
            else:
                subprocess.run(cmd,check=True)
            s = json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',str(video)]))['streams'][0]
            expected = dict(width=w,height=h,nb_frames=str(count),pix_fmt=pix,color_transfer=trc,
                        color_space=matrix,color_primaries=prim,profile='HQ' if master else 'Main 10')
            if any(s.get(k)!=v for k,v in expected.items()) or Fraction(s['avg_frame_rate'])!=rate or abs(float(s['duration'])-count/rate)>0.001:
                raise ValueError('导出核验失败 '+str({k:s.get(k) for k in [*expected,'avg_frame_rate','duration']}))
            actual = round(int(s['bit_rate'])/1e6,3) if str(s.get('bit_rate')).isdigit() else None
            print('目标平均 Mbps',a.mbps or ('ProRes HQ' if master else 'CRF 18'),'实测视频平均 Mbps',actual)
            if sequence or shifts:
                log = Path(tmp)/'report.json'
                details = sequence.report(frames) if sequence else dict(settings=vars(a))
                if sequence and getattr(sequence, 'meter_report', None):
                    details['deflicker_report'] = sequence.meter_report
                if sequence and getattr(sequence, 'hdr_reports', None):
                    details['hdr_alignment_report'] = sequence.hdr_reports
                details['actual_mbps'] = actual
                if job:
                    details['job'] = str(job.path)
                if shifts:
                    details.update(crop=source_size,offsets_yx={p.name:v for p,v in shifts.items()})
                    details['alignment_report'] = alignment_report
                log.write_text(json.dumps(details,default=str,ensure_ascii=False,indent=2))
            outside(a.folder,out)
            os.link(video,out)
            if sequence or shifts:
                outside(a.folder,report)
                os.link(log,report)
            if job:
                job.complete('render', [out, *( [report] if sequence or shifts else [] )],
                         {'frames': len(frames), 'fps': rate, 'size': [w, h]})
            print(out,expected,rate,'fps',s['duration'],'秒')
    except Exception as exc:
        if job:
            job.fail('render', f'{type(exc).__name__}: {exc}')
        raise


def build_parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder',type=Path)
    p.add_argument('output',type=Path,nargs='?',help='省略时仅检查，mov 母版，mp4 成片')
    p.add_argument('--output-dir',type=Path,help='输出目录；省略时使用素材根目录下的“延时摄影工作流输出”')
    p.add_argument('--manifest',type=Path,help='已确认的只读序列清单')
    p.add_argument('--fps',type=int,default=25)
    p.add_argument('--mbps',type=float,help='HEVC 目标平均视频码率，单位 Mbps，省略用 CRF 18')
    p.add_argument('--out-fps',type=int)
    p.add_argument('--size',choices=SIZES,default='original')
    p.add_argument('--fit',choices=['pad','crop'],default='pad')
    p.add_argument('--smooth',choices=['none','blend','motion'],default='none')
    p.add_argument('--deflicker',type=int,choices=[0,3,5,7,9],default=0)
    p.add_argument('--raw',action='store_true',help='只读取 RAW，统一显影')
    p.add_argument('--stabilize',action='store_true',help='自动校正固定机位平移抖动')
    p.add_argument('--bracket',type=int,choices=[3,5],help='按每组 RAW 数融合包围曝光')
    p.add_argument('--order',nargs='+',type=float,help='经核实的包围 EV 顺序，如 0 -2 2')
    p.add_argument('--reference',type=int,default=1,help='整组白平衡参考帧，从 1 起')
    p.add_argument('--gray',nargs=4,type=int,metavar=('X','Y','W','H'))
    p.add_argument('--proof',type=Path,help='RAW 首中尾及关键帧 SDR 联系表')
    p.add_argument('--key',nargs=2,action='append',type=float,metavar=('FRAME','EV'))
    p.add_argument('--ev',type=float,default=0)
    p.add_argument('--peak',type=int,default=1000,help='RAW PQ 映射上限，单位 nit')
    p.add_argument('--pq',action='store_true',help='RAW 线性 BT.2020 到 PQ，普通照片为 SDR 转 PQ')
    p.add_argument('--allow-gaps',action='store_true')
    p.add_argument('--start',type=int,default=1)
    p.add_argument('--limit',type=int)
    p.add_argument('--decision',type=Path,help='用户批准的 workflow decision.json；正式输出必填')
    p.add_argument('--job',type=Path,help='可恢复任务状态文件；建议放在输出目录外或专用输出目录内')
    return p


if __name__=='__main__':
    p = build_parser()
    try:
        args = p.parse_args()
        if args.raw:
            from develop import rawpy
            try:
                render(args)
            except rawpy.LibRawError as exc:
                raise ValueError(f'LibRaw 无法显影，请检查机型和文件完整性 {exc}') from exc
        else:
            render(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        p.exit(1,f"处理失败 {e}" + chr(10))
