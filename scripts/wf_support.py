"""Offline workflow diagnostics, sequential render estimates and project reports."""
import html
import importlib
import json
import math
from pathlib import Path
import platform
import shutil
import sys

if __package__:
    from .preflight import machine, run
else:
    from preflight import machine, run


def doctor(skill, raw=False):
    root = Path(skill)
    info = machine()
    versions = {'python': platform.python_version()}
    tools = {}
    for name, path in info['tools'].items():
        flag = '-ver' if name == 'exiftool' else '-version'
        lines = run([path, flag], timeout=10).strip().splitlines() if path else []
        versions[name] = lines[0] if lines else None
        tools[name] = bool(lines)
    modules, errors = {}, {}
    for name in info['modules_found']:
        try:
            module = importlib.import_module(name)
            versions[name] = getattr(module, '__version__', None)
            modules[name] = True
        except Exception as exc:  # Native extensions may fail with ABI or loader errors.
            modules[name] = False
            errors[name] = type(exc).__name__
    required = ['PIL', 'numpy', 'scipy', 'cv2'] + (['rawpy'] if raw else [])
    checks = dict(skill_root=(root / 'SKILL.md').is_file(),
                  workflow_protocol=(root / 'docs/WORKFLOW_PROTOCOL.md').is_file(),
                  python=sys.version_info >= (3, 11))
    checks.update(tools)
    checks.update({name: modules[name] for name in required})
    checks.update({name: info['encoders'][name] for name in ('prores_ks', 'libx265')})
    checks['zscale'] = info['filters']['zscale']
    missing = [name for name, passed in checks.items() if not passed]
    return dict(ok=not missing, missing=missing, skill_root=checks['skill_root'],
                workflow_protocol=checks['workflow_protocol'], python=checks['python'],
                platform=info['system'], tools=tools, modules=modules, import_errors=errors,
                versions=versions, encoders=info['encoders'], filters=info['filters'])


def budget(folder, count, size, jobs, fps, raw):
    """Decimal disk GB and approximate peak RAM for one render at a time."""
    width, height = size
    if min(width, height, count) <= 0 or not 1 <= fps <= 120 or not jobs:
        raise ValueError('请检查原片尺寸、帧数、帧率和交付列表')
    sizes = {'original': size, '1080p': (1920, 1080), '4k': (3840, 2160),
             '6k': (6144, 3456), '8k': (7680, 4320)}
    seconds = count / fps
    outputs = []
    peak = 0
    for job in jobs:
        w, h = sizes[job['size']]
        ratio = w * h / (3840 * 2160)
        rate = job.get('mbps')
        if job['format'] == 'mov':
            rate, basis = 880 * ratio * fps / 30, 'ProRes 422 HQ estimate'
        elif job['format'] == 'mp4':
            basis = 'target'
            if rate is None:
                rate, basis = 100 * ratio * max(1, fps / 30), 'CRF estimate (100 Mbps at 4K30)'
        else:
            raise ValueError('仅支持 mov 和 mp4')
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError('码率须为正的有限数值')
        outputs.append(dict(size=job['size'], format=job['format'], mbps=rate,
                            basis=basis, estimated_GB=rate * seconds / 8000))
        # Allow for source processing buffers and encoder lookahead, not all frames.
        peak = max(peak, width * height * (96 if raw else 16) + w * h * 128)
    total = sum(item['estimated_GB'] for item in outputs)
    free = shutil.disk_usage(folder).free / 1e9
    required = total * 1.2
    return dict(ok=free >= required, seconds=seconds, outputs=outputs, estimated_GB=total,
                required_GB=required, free_GB=free, estimated_peak_GiB=peak / 2**30,
                note='磁盘预留 20%，ok 仅判断磁盘。内存按串行处理粗估，实际码率和峰值以试片为准。')


def report(directory, data):
    summary = Path(directory) / 'project-summary.json'
    page = Path(directory) / 'project-report.html'
    content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    document = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                '<title>延时摄影项目报告</title><style>body{max-width:72rem;margin:2rem auto;'
                'padding:1rem}pre{white-space:pre-wrap;overflow-wrap:anywhere}</style>'
                '<h1>延时摄影项目报告</h1><pre>' + html.escape(content) + '</pre></html>')
    for path in (summary, page):
        if path.exists() or path.is_symlink():
            raise FileExistsError(path)
    with summary.open('x', encoding='utf8') as out, page.open('x', encoding='utf8') as web:
        out.write(content)
        web.write(document)
