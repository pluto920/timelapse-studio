"""Create and verify reproducible, cross-agent rendering decisions."""

import argparse
import hashlib
import importlib
import json
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path

SCHEMA_VERSION = 1
WORKFLOW_VERSION = "0.5.1"
SIZES = {"original", "1080p", "4k", "6k", "8k"}
OPTIONS = {
    "output": None, "manifest": None, "fps": 25, "mbps": None, "out_fps": None,
    "size": "original", "fit": "pad", "smooth": "none", "deflicker": 0,
    "raw": False, "stabilize": False, "bracket": None, "order": None,
    "reference": 1, "gray": None, "proof": None, "key": None, "ev": 0.0,
    "peak": 1000, "pq": False, "allow_gaps": False, "start": 1, "limit": None,
}
RAW_EXTENSIONS = {".dng", ".nef", ".nrw", ".cr2", ".cr3", ".arw", ".raf", ".rw2", ".orf", ".pef", ".srw", ".3fr", ".iiq"}
PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def natural_paths(source, raw):
    source = Path(source).expanduser().resolve(strict=True)
    if not source.is_dir():
        raise ValueError("素材范围必须是一个目录")
    exts = RAW_EXTENSIONS if raw else PHOTO_EXTENSIONS
    paths = [p for p in source.iterdir() if not p.name.startswith(".") and not p.is_symlink() and p.is_file() and p.suffix.lower() in exts]
    return sorted(paths, key=lambda p: ([int(x) if x.isdigit() else x.casefold() for x in re.split(r"([0-9]+)", p.name)], p.name))


def manifest_paths(path):
    from sequence import load
    paths, data = load(path)
    return paths, data


def source_manifest(source, paths):
    root = Path(source).resolve(strict=True)
    records = []
    for path in paths:
        before = path.stat()
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        after = path.stat()
        if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
            raise ValueError(f"素材在读取期间发生变化：{path.name}")
        records.append([path.relative_to(root).as_posix(), after.st_size, digest.hexdigest()])
    encoded = json.dumps(records, ensure_ascii=False, separators=(",", ":")).encode()
    return {"algorithm": "sha256-file-content-v1", "count": len(records), "sha256": hashlib.sha256(encoded).hexdigest()}


def canonical_options(value):
    if not isinstance(value, dict):
        raise ValueError("render_options 必须是 JSON 对象")
    unknown = sorted(set(value) - set(OPTIONS))
    if unknown:
        raise ValueError("不支持的渲染字段：" + ", ".join(unknown))
    options = dict(OPTIONS)
    options.update(value)
    for key in ("raw", "stabilize", "pq", "allow_gaps"):
        if type(options[key]) is not bool:
            raise ValueError(key + " 必须是 true 或 false")
    output = options["output"]
    if not isinstance(output, str) or not output.strip() or not Path(output).is_absolute():
        raise ValueError("output 必须是绝对输出文件路径")
    options["output"] = str(Path(output).resolve())
    if options["manifest"] is not None:
        if not isinstance(options["manifest"], str) or not Path(options["manifest"]).is_absolute():
            raise ValueError("manifest 必须是绝对路径")
        options["manifest"] = str(Path(options["manifest"]).resolve())
    if options["proof"] is not None:
        raise ValueError("正式输出决策不能同时指定 proof 联系表")
    if options["size"] not in SIZES or options["fit"] not in {"pad", "crop"} or options["smooth"] not in {"none", "blend", "motion"}:
        raise ValueError("size、fit 或 smooth 值无效")
    for key, low, high in (("fps", 1, 120), ("start", 1, None), ("reference", 1, None), ("peak", 100, 4000)):
        x = options[key]
        if type(x) is not int or x < low or high is not None and x > high:
            raise ValueError(key + " 数值超出范围")
    if options["limit"] is not None and (type(options["limit"]) is not int or options["limit"] < 2):
        raise ValueError("limit 必须为空或至少为 2")
    if options["out_fps"] is not None and (type(options["out_fps"]) is not int or not options["fps"] <= options["out_fps"] <= 120):
        raise ValueError("out_fps 必须位于 fps 至 120 之间")
    if options["deflicker"] not in {0, 3, 5, 7, 9} or options["bracket"] not in {None, 3, 5}:
        raise ValueError("deflicker 或 bracket 值无效")
    if type(options["ev"]) not in {int, float} or not math.isfinite(options["ev"]) or not -5 <= options["ev"] <= 5:
        raise ValueError("ev 必须位于 -5 至 5")
    if options["gray"] is not None and (not isinstance(options["gray"], list) or len(options["gray"]) != 4 or any(type(x) is not int for x in options["gray"]) or min(options["gray"]) < 0 or min(options["gray"][2:]) < 4):
        raise ValueError("gray 必须为非负坐标及至少 4 像素的宽高")
    if options["key"] is not None and (not isinstance(options["key"], list) or not options["key"] or any(not isinstance(k, list) or len(k) != 2 or type(k[0]) not in {int, float} or type(k[1]) not in {int, float} or not math.isfinite(k[0]) or not math.isfinite(k[1]) or k[0] < 1 or not -5 <= k[1] <= 5 for k in options["key"])):
        raise ValueError("key 必须是帧号与 -5 至 5 EV 的数组")
    if options["bracket"] and (not options["raw"] or options["order"] is None):
        raise ValueError("包围曝光正式输出必须使用 RAW 并指定经确认的 order")
    if options["bracket"] and (options["start"] != 1 or options["limit"] is not None):
        raise ValueError("包围曝光暂不支持 start 或 limit；请先裁剪为独立的包围曝光序列")
    if options["smooth"] == "motion" and (options["out_fps"] is None or options["out_fps"] <= options["fps"]):
        raise ValueError("motion 补帧必须给出更高的 out_fps")
    if options["smooth"] != "motion" and options["out_fps"] not in {None, options["fps"]}:
        raise ValueError("仅 motion 模式可改变输出帧率")
    if options["mbps"] is not None and (type(options["mbps"]) not in {int, float} or not math.isfinite(options["mbps"]) or options["mbps"] < 0.001):
        raise ValueError("mbps 必须为空或不小于 0.001")
    if options["mbps"] is not None and Path(options["output"]).suffix.lower() != ".mp4":
        raise ValueError("mbps 只适用于 MP4")
    if not options["raw"] and (options["pq"] or options["bracket"] or options["gray"] or options["key"] or options["ev"] != 0 or options["reference"] != 1 or options["peak"] != 1000):
        raise ValueError("RAW 显影字段与 raw=false 不兼容")
    if options["order"] is not None and (not options["bracket"] or not isinstance(options["order"], list) or len(options["order"]) != options["bracket"] or any(type(x) not in {int, float} or not math.isfinite(x) for x in options["order"])):
        raise ValueError("包围曝光 order 必须与 bracket 组数相符")
    return options


def selected_frames(options, source_count):
    if options["start"] > source_count:
        raise ValueError("start 超出素材帧数")
    count = source_count - options["start"] + 1
    if options["limit"] is not None:
        count = min(count, options["limit"])
    if count < 2:
        raise ValueError("导出至少需要两帧")
    return {"start": options["start"], "limit": options["limit"], "available": count}


def validate_structure(data):
    if not isinstance(data, dict):
        raise ValueError("decision.json 根节点必须是 JSON 对象")
    required = {"schema_version", "workflow_version", "stage", "purpose", "source_scope", "source_manifest", "selected_frames", "render_options", "approved_by_user"}
    missing = sorted(required - set(data))
    if missing:
        raise ValueError("decision.json 缺少字段：" + ", ".join(missing))
    if type(data["schema_version"]) is not int or data["schema_version"] != SCHEMA_VERSION:
        raise ValueError("不支持的 decision schema_version")
    if data["workflow_version"] != WORKFLOW_VERSION or data["stage"] not in {"preview", "delivery"}:
        raise ValueError("workflow_version 或 stage 不受支持")
    if not isinstance(data["purpose"], str) or not data["purpose"].strip():
        raise ValueError("purpose 必须是非空说明")
    if not isinstance(data["source_scope"], list) or len(data["source_scope"]) != 1 or not isinstance(data["source_scope"][0], str) or not Path(data["source_scope"][0]).is_absolute():
        raise ValueError("source_scope 必须包含一个绝对素材目录")
    manifest = data["source_manifest"]
    if not isinstance(manifest, dict) or manifest.get("algorithm") != "sha256-file-content-v1" or type(manifest.get("count")) is not int or manifest["count"] < 2 or not isinstance(manifest.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", manifest["sha256"]):
        raise ValueError("source_manifest 无效")
    options = canonical_options(data["render_options"])
    frames = data["selected_frames"]
    if not isinstance(frames, dict) or set(frames) != {"start", "limit", "available"} or frames != selected_frames(options, manifest["count"]):
        raise ValueError("selected_frames 与素材清单或 render_options 不一致")
    return options


def validate_decision(path, source, paths, options):
    data = json.loads(Path(path).resolve(strict=True).read_text(encoding="utf8"))
    approved = validate_structure(data)
    if data["stage"] != "delivery":
        raise ValueError("只有 delivery decision 可以用于正式输出")
    if data["approved_by_user"] is not True:
        raise ValueError("用户尚未批准该精确输出，只能预检或试片")
    root = str(Path(source).resolve(strict=True))
    if data["source_scope"] != [root]:
        raise ValueError("decision.json 的素材目录与本次任务不一致")
    if data["source_manifest"] != source_manifest(root, paths):
        raise ValueError("素材清单已变化，必须重新预检并取得确认")
    if data["render_options"] != approved or approved != canonical_options(options):
        raise ValueError("本次渲染参数与用户批准的 decision.json 不一致")
    return data


def options_from_args(args):
    values = {key: getattr(args, key) for key in OPTIONS}
    for key in ("output", "manifest", "proof"):
        if values[key] is not None:
            values[key] = str(values[key].resolve())
    for key in ("gray", "order"):
        if values[key] is not None:
            values[key] = list(values[key])
    if values["key"] is not None:
        values["key"] = [list(row) for row in values["key"]]
    return canonical_options(values)


def cache_key(data):
    keys = ("raw", "bracket", "order", "reference", "gray", "ev", "key", "deflicker", "pq", "peak")
    value = {"manifest": data["source_manifest"], "render": {k: data["render_options"][k] for k in keys}}
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def doctor(skill, profile="sdr"):
    root = Path(skill).resolve(strict=True)
    paths = {"skill_root": (root / "SKILL.md").is_file(), "workflow_protocol": (root / "docs/WORKFLOW_PROTOCOL.md").is_file(), "python_3_11_plus": sys.version_info >= (3, 11)}
    tools = {name: shutil.which(name) is not None for name in ("ffmpeg", "ffprobe", "exiftool")}
    modules = {}
    names = ["PIL", "numpy", "cv2"] + (["scipy", "rawpy"] if profile in {"raw", "astro"} else []) + (["ephem", "psd_tools"] if profile == "astro" else [])
    for name in names:
        try:
            importlib.import_module(name)
            modules[name] = True
        except Exception:
            modules[name] = False
    encoders, filters = "", ""
    if tools["ffmpeg"]:
        for args, name in ((["ffmpeg", "-hide_banner", "-encoders"], "encoders"), (["ffmpeg", "-hide_banner", "-filters"], "filters")):
            try:
                result = subprocess.run(args, capture_output=True, text=True, timeout=15, check=False)
                if name == "encoders": encoders = result.stdout + result.stderr
                else: filters = result.stdout + result.stderr
            except (OSError, subprocess.SubprocessError):
                pass
    capabilities = {"zscale": "zscale" in filters, "libx265": "libx265" in encoders, "prores_ks": "prores_ks" in encoders, "minterpolate": "minterpolate" in filters}
    required_tools = ["ffmpeg", "ffprobe"]
    required_modules = ["PIL", "numpy"]
    required_caps = ["zscale", "libx265", "prores_ks"]
    if profile in {"raw", "astro"}:
        required_tools.append("exiftool"); required_modules += ["scipy", "rawpy"]
    if profile == "astro": required_modules += ["ephem", "psd_tools"]
    ready = all(paths.values()) and all(tools[x] for x in required_tools) and all(modules[x] for x in required_modules) and all(capabilities[x] for x in required_caps)
    return {"profile": profile, "python": sys.version.split()[0], "python_executable": sys.executable, "paths": paths, "tools": tools, "modules": modules, "ffmpeg": capabilities, "optional": {"cv2_hdr_alignment": modules.get("cv2", False)}, "ready": ready}


def quality_report(source, output=None, width=320, manifest=None):
    from quality import inspect
    return inspect(source, output, width, manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("doctor"); d.add_argument("--skill", type=Path, default=Path(__file__).parent.parent); d.add_argument("--profile", choices=["sdr", "raw", "astro"], default="sdr")
    m = sub.add_parser("manifest"); m.add_argument("source", type=Path); m.add_argument("--raw", action="store_true"); m.add_argument("--output", type=Path, required=True)
    r = sub.add_parser("review"); r.add_argument("video", type=Path); r.add_argument("--output", type=Path)
    c = sub.add_parser("create-decision"); c.add_argument("--source", type=Path, required=True); c.add_argument("--manifest", type=Path); c.add_argument("--destination", type=Path, required=True); c.add_argument("--purpose", required=True); c.add_argument("--stage", choices=["preview", "delivery"], required=True); c.add_argument("--approved-by-user", action="store_true"); c.add_argument("--render-args", nargs=argparse.REMAINDER, required=True)
    v = sub.add_parser("validate-decision"); v.add_argument("decision", type=Path); v.add_argument("--source", type=Path); v.add_argument("--settings", type=Path)
    h = sub.add_parser("hash"); h.add_argument("path", type=Path)
    q = sub.add_parser("quality"); q.add_argument("source", type=Path); q.add_argument("--manifest", type=Path); q.add_argument("--output", type=Path); q.add_argument("--width", type=int, default=320)
    b = sub.add_parser("analyze"); b.add_argument("kind", choices=["segment", "stabilize", "hdr-motion", "interpolation", "raw-compatibility"]); b.add_argument("source", type=Path); b.add_argument("--manifest", type=Path); b.add_argument("--output", type=Path); b.add_argument("--width", type=int, default=480)
    args = parser.parse_args()
    try:
        if args.command == "doctor":
            result = doctor(args.skill, args.profile)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["ready"] else 2
        if args.command == "hash":
            if not args.path.is_file(): raise ValueError("hash 只接受普通文件")
            digest = hashlib.sha256()
            with args.path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""): digest.update(block)
            print(json.dumps({"path": str(args.path.resolve()), "sha256": digest.hexdigest()}, ensure_ascii=False)); return 0
        if args.command == "manifest":
            from sequence import create, write
            destination = args.output.resolve()
            written = write(create(args.source, args.raw), destination)
            print(json.dumps({"manifest": str(written), "count": json.loads(written.read_text(encoding="utf8"))["count"]}, ensure_ascii=False)); return 0
        if args.command == "review":
            from review import inspect
            result = inspect(args.video, args.output)
            print(json.dumps({"video": result["video"], "review": str(args.output.resolve()) if args.output else None, "technical": result["technical"]}, ensure_ascii=False)); return 0
        if args.command == "quality":
            result = quality_report(args.source, args.output, args.width, args.manifest)
            print(json.dumps({"folder": result["folder"], "frames": result["count"], "anomalies": len(result["anomalies"]), "report": str(args.output.resolve()) if args.output else None}, ensure_ascii=False)); return 0
        if args.command == "analyze":
            from second_batch import _check_width, functions
            _check_width(args.width)
            result = functions[args.kind](args.source, args.output, args.width, args.manifest)
            print(json.dumps({"kind": result["kind"], "report": str(args.output.resolve()) if args.output else None, "available": result.get("available", True)}, ensure_ascii=False)); return 0
        if args.command == "create-decision":
            source = args.source.resolve(strict=True); destination = args.destination.absolute()
            if destination.exists() or destination.is_symlink() or not destination.parent.is_dir(): raise ValueError("decision 输出必须是新文件，且父目录已存在")
            for parent in destination.parents:
                if parent.exists() and parent.samefile(source): raise ValueError("decision 必须保存在素材目录之外")
            from render import build_parser
            parsed = build_parser().parse_args(args.render_args)
            if parsed.folder.resolve(strict=True) != source or parsed.output is None or parsed.decision is not None:
                raise ValueError("render-args 必须包含本素材目录和一个输出文件，且不能嵌套 decision")
            options = options_from_args(parsed)
            if args.manifest:
                paths, sequence_data = manifest_paths(args.manifest)
                if Path(sequence_data["source"]).resolve() != source or (sequence_data["mode"] == "raw") != options["raw"]:
                    raise ValueError("序列清单与本次素材或 RAW 设置不一致")
                options["manifest"] = str(args.manifest.resolve())
            else:
                paths = natural_paths(source, options["raw"])
            manifest = source_manifest(source, paths)
            payload = {"schema_version": SCHEMA_VERSION, "workflow_version": WORKFLOW_VERSION, "stage": args.stage, "purpose": args.purpose.strip(), "source_scope": [str(source)], "source_manifest": manifest, "selected_frames": selected_frames(options, len(paths)), "render_options": options, "approved_by_user": bool(args.approved_by_user)}
            validate_structure(payload)
            with destination.open("x", encoding="utf8") as stream: json.dump(payload, stream, ensure_ascii=False, indent=2)
            print(json.dumps({"created": str(destination.resolve()), "source_count": manifest["count"], "stage": args.stage}, ensure_ascii=False)); return 0
        data = json.loads(args.decision.resolve(strict=True).read_text(encoding="utf8")); options = validate_structure(data)
        root = args.source.resolve(strict=True) if args.source else Path(data["source_scope"][0]).resolve(strict=True)
        if options.get("manifest"):
            paths, manifest_data = manifest_paths(options["manifest"])
            if Path(manifest_data["source"]).resolve() != root:
                raise ValueError("decision 中的序列清单与素材根目录不一致")
        else:
            paths = natural_paths(root, options["raw"])
        if data["source_scope"] != [str(root)] or data["source_manifest"] != source_manifest(root, paths): raise ValueError("素材清单已变化或来源不匹配")
        if args.settings:
            requested = canonical_options(json.loads(args.settings.read_text(encoding="utf8")))
            if requested != options: raise ValueError("参数与 decision.json 不一致")
        print(json.dumps({"valid": True, "stage": data["stage"], "approved_by_user": data["approved_by_user"], "can_export": data["approved_by_user"], "source_count": data["source_manifest"]["count"], "delivery": options["output"]}, ensure_ascii=False)); return 0
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        print(json.dumps({"valid": False, "error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr); return 2


if __name__ == "__main__":
    raise SystemExit(main())
