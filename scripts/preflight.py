"""Read-only inventory. Standard library only. Never run a render or install tools."""
import argparse
import collections
import importlib.util
import json
import os
import platform
from pathlib import Path
import re
import shutil
import subprocess
import sys

RAW = set('dng nef nrw cr2 cr3 arw raf rw2 orf pef srw 3fr iiq'.split())
PHOTOS = RAW | set('jpg jpeg tif tiff png heic heif avif webp'.split())
VIDEOS = set('mov mp4 m4v mkv avi mts m2ts mxf webm'.split())


def run(command, timeout=30, partial=False):
    try:
        return subprocess.run(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                              encoding='utf8',errors='replace',timeout=timeout,check=not partial).stdout
    except (OSError,subprocess.SubprocessError):
        return ''


def machine():
    enc = run(['ffmpeg','-hide_banner','-encoders'])
    filters = run(['ffmpeg','-hide_banner','-filters'])
    modules = ['PIL','numpy','scipy','rawpy','cv2','ephem','psd_tools']
    ram = None
    cpu = platform.processor()
    if sys.platform=='darwin':
        ram = run(['sysctl','-n','hw.memsize']).strip()
        cpu = run(['sysctl','-n','machdep.cpu.brand_string']).strip() or cpu
    elif sys.platform=='win32':
        ram = run(['powershell.exe','-NoProfile','-Command','(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory']).strip()
    elif hasattr(os,'sysconf'):
        ram = os.sysconf('SC_PAGE_SIZE')*os.sysconf('SC_PHYS_PAGES')
    return dict(system=platform.system(),release=platform.release(),arch=platform.machine(),
                cpu=cpu,threads=os.cpu_count(),ram_GiB=round(int(ram)/2**30,1) if ram and str(ram).isdigit() else None,
                python=sys.executable,tools={k:shutil.which(k) for k in ['ffmpeg','ffprobe','exiftool']},
                modules_found={k:bool(importlib.util.find_spec(k)) for k in modules},
                encoders={k:k in enc.split() for k in ['prores_ks','libx265','hevc_videotoolbox','hevc_nvenc','hevc_qsv','hevc_amf']},
                filters={k:k in filters.split() for k in ['zscale','deflicker','tmix','minterpolate']})


def inventory(roots,issues):
    found = set()
    def error(e):
        issues.append(str(e))
    def add(path):
        if path.is_symlink():
            issues.append('跳过符号链接 '+str(path))
        elif path.is_file():
            found.add(path)
        else:
            issues.append('不可读或不存在 '+str(path))
    for root in roots:
        root = root.expanduser().absolute()
        if root.is_symlink() or not root.is_dir():
            add(root)
            continue
        for parent,dirs,names in os.walk(root,onerror=error,followlinks=False):
            for name in dirs[:]:
                d = Path(parent)/name
                if d.is_symlink() or getattr(d,'is_junction',lambda:False)():
                    dirs.remove(name)
                    issues.append('跳过目录链接 '+str(d))
            for name in names:
                add(Path(parent)/name)
    return sorted(found,key=lambda p:tuple(int(x) if x.isdecimal() else x for x in re.split('([0-9]+)',str(p).casefold())))


def describe(paths,ext,tools):
    sizes, exposures, types = (collections.Counter() for _ in range(3))
    times, failures, gaps, order = [], [], [], []
    models = collections.Counter()
    previous = None
    for p in paths:
        match = re.fullmatch('(.*?)([0-9]+)',p.stem)
        if match:
            number = int(match[2])
            if previous and previous!=(match[1],number-1):
                gaps.append(p.name)
            previous = (match[1],number)
    if tools['exiftool']:
        fields = '-ImageWidth -ImageHeight -ExifImageWidth -ExifImageHeight -ExposureTime -DateTimeOriginal -FileType -Model -Error'.split()
        for i in range(0,len(paths),50):
            batch = paths[i:i+50]
            try:
                rows = json.loads(run(['exiftool','-j','-n',*fields,*map(str,batch)],90,partial=True))
            except ValueError:
                rows = []
            by_path = {Path(r['SourceFile']):r for r in rows}
            for path in batch:
                row = by_path.get(path,{'SourceFile':str(path)})
                models[row.get('Model','未知')]+=1
                order.append(row.get('ExposureTime'))
                w = row.get('ImageWidth') or row.get('ExifImageWidth')
                h = row.get('ImageHeight') or row.get('ExifImageHeight')
                if row.get('Error') or not w or not h:
                    failures.append(Path(row['SourceFile']).name)
                else:
                    sizes[f'{w}×{h}']+=1
                types[row.get('FileType','未知')]+=1
                if 'ExposureTime' in row:
                    exposures[str(row['ExposureTime'])]+=1
                if 'DateTimeOriginal' in row:
                    times.append(str(row['DateTimeOriginal']))
    result = dict(folder=str(paths[0].parent),extension=ext,count=len(paths),first=paths[0].name,last=paths[-1].name,
                  sizes=sizes,types=types,number_breaks=len(gaps),break_examples=gaps[:3],
                  dates_read=len(times),backward_times=sum(a>b for a,b in zip(times,times[1:])),
                  models=models,shutter_sequence=order if len(exposures)>1 else order[:1],
                  common_shutters=exposures.most_common(5),metadata_failures=len(failures) if tools['exiftool'] else None,
                  failure_examples=failures[:3])
    if ext in VIDEOS and tools['ffprobe']:
        result['sample_video'] = run(['ffprobe','-v','error','-select_streams','v:0','-show_entries',
            'stream=codec_name,width,height,avg_frame_rate,duration,bit_rate,color_transfer,color_primaries',
            '-of','compact',str(paths[0])]).strip()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths',type=Path,nargs='+')
    parser.add_argument('--destination',type=Path,help='已有输出目录，仅查剩余空间')
    args = parser.parse_args()
    issues,groups,counts = [],collections.defaultdict(list),collections.Counter()
    system = machine()
    files = inventory(args.paths,issues)
    total = 0
    for path in files:
        ext = path.suffix.lower().lstrip('.') or '(无扩展名)'
        counts[ext]+=1
        try:
            stat = path.stat()
            total += stat.st_size
            if not stat.st_size:
                issues.append('空文件 '+str(path))
            elif ext in PHOTOS|VIDEOS:
                groups[path.parent,ext].append(path)
        except OSError as exc:
            issues.append(str(exc))
    volumes = {}
    for root in [*args.paths,args.destination or Path.cwd()]:
        root = root.expanduser().absolute()
        try:
            volumes[str(root)] = round(shutil.disk_usage(root if root.is_dir() else root.parent).free/1e9,2)
        except OSError as exc:
            issues.append(str(exc))
    def stems(extensions):
        return {(folder,p.stem.casefold()) for (folder,ext),paths in groups.items()
                if ext in extensions for p in paths}
    paired = stems(RAW) & stems({'jpg','jpeg'})
    report = dict(machine=system,files=len(files),bytes=total,extensions=counts,free_GB=volumes,
                  raw_jpeg_matching_stems=len(paired),
                  destination=str(args.destination) if args.destination else None,
                  issues=len(issues),examples=issues[:8],
                  groups=[describe(paths,ext,system['tools']) for (_,ext),paths in groups.items()])
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
