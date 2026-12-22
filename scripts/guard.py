"""All deliverables must be new paths outside the source tree."""

from pathlib import Path


def outside(folder, target):
    root = Path(folder).resolve(strict=True)
    dest = Path(target)
    if dest.exists() or dest.is_symlink():
        raise ValueError(f"拒绝覆盖已有路径 {dest}")
    for ancestor in dest.absolute().parents:
        if ancestor.exists() and ancestor.samefile(root):
            raise ValueError("输出必须在素材文件夹以外")
    if dest.resolve().is_relative_to(root):
        raise ValueError("输出路径指向素材文件夹内部")


def fresh(folder, dest):
    outside(folder, dest)
    dest = dest.resolve()
    outside(folder, dest)
    dest.mkdir(mode=0o700, exist_ok=False)
    if dest.resolve() != dest or folder.resolve() in dest.resolve().parents:
        raise ValueError("输出目录发生变化，停止写入")
    return dest
