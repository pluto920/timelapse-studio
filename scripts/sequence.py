"""Create and validate an explicit, read-only sequence manifest."""

import hashlib
import json
import re
from pathlib import Path

RAW_EXTENSIONS = {
    ".dng", ".nef", ".nrw", ".cr2", ".cr3", ".arw", ".raf",
    ".rw2", ".orf", ".pef", ".srw", ".3fr", ".iiq",
}
PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def natural(paths):
    return sorted(
        paths,
        key=lambda p: (
            [int(x) if x.isdigit() else x.casefold() for x in re.split(r"([0-9]+)", p.name)],
            p.name,
        ),
    )


def digest(path):
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def paths_for(source, raw):
    root = Path(source).resolve(strict=True)
    extensions = RAW_EXTENSIONS if raw else PHOTO_EXTENSIONS
    paths = [
        path
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink() and not path.name.startswith(".")
        and path.suffix.lower() in extensions
    ]
    return natural(paths)


def create(source, raw=False):
    root = Path(source).resolve(strict=True)
    paths = paths_for(root, raw)
    if len(paths) < 2:
        raise ValueError("序列清单至少需要两张照片")
    records = []
    for path in paths:
        before = path.stat()
        checksum = digest(path)
        after = path.stat()
        if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
            raise ValueError(f"素材在读取期间发生变化：{path}")
        records.append({"path": path.relative_to(root).as_posix(), "bytes": after.st_size, "sha256": checksum})
    groups = []
    for parent in sorted({Path(row["path"]).parent.as_posix() for row in records}):
        members = [i + 1 for i, row in enumerate(records) if Path(row["path"]).parent.as_posix() == parent]
        if len(members) >= 2:
            groups.append({"id": len(groups) + 1, "relative_directory": parent, "start": members[0], "end": members[-1], "count": len(members)})
    return {
        "schema_version": 1,
        "kind": "timelapse_sequence_manifest",
        "source": str(root),
        "mode": "raw" if raw else "developed",
        "count": len(records),
        "records": records,
        "groups": groups,
        "policy": "清单只读核验；不会删除、移动、重命名或修改原片",
    }


def load(manifest, source=None):
    path = Path(manifest).resolve(strict=True)
    data = json.loads(path.read_text(encoding="utf8"))
    if data.get("kind") != "timelapse_sequence_manifest" or data.get("schema_version") != 1:
        raise ValueError("不是受支持的序列清单")
    root = Path(source or data["source"]).resolve(strict=True)
    if str(root) != data["source"]:
        raise ValueError("序列清单与素材根目录不一致")
    result = []
    for row in data.get("records", []):
        item = root / row["path"]
        if not item.is_file() or item.is_symlink():
            raise ValueError(f"清单中的素材不存在或是链接：{item}")
        stat = item.stat()
        if stat.st_size != row["bytes"] or digest(item) != row["sha256"]:
            raise ValueError(f"素材清单已失效：{item}")
        result.append(item)
    if len(result) < 2:
        raise ValueError("序列清单至少需要两张照片")
    return result, data


def write(data, output):
    destination = Path(output).resolve()
    root = Path(data["source"]).resolve()
    if destination.exists() or destination.is_symlink() or destination.is_relative_to(root):
        raise ValueError("序列清单必须是素材目录外的新文件")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    return destination
