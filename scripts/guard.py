"""All deliverables must be new paths outside the source tree."""

from pathlib import Path


def outside(folder, target, allow_output_root=False):
    root = Path(folder).resolve(strict=True)
    dest = Path(target)
    if dest.exists() or dest.is_symlink():
        raise ValueError(f"拒绝覆盖已有路径 {dest}")
    output_root = root / '延时摄影工作流输出'
    for ancestor in dest.absolute().parents:
        if ancestor.exists() and ancestor.samefile(root):
            if not allow_output_root or not dest.resolve().is_relative_to(output_root):
                raise ValueError("输出必须在素材文件夹以外，或使用专用的延时摄影工作流输出目录")
    if dest.resolve().is_relative_to(root) and (not allow_output_root or not dest.resolve().is_relative_to(output_root)):
        raise ValueError("输出路径指向素材文件夹内部")


def existing_state(folder, target, allow_output_root=False):
    """Validate an existing state file without permitting replacement."""
    root = Path(folder).resolve(strict=True)
    dest = Path(target)
    if dest.is_symlink() or not dest.is_file():
        raise ValueError("状态文件必须是已存在的普通文件")
    if dest.resolve().is_relative_to(root) and (not allow_output_root or not dest.resolve().is_relative_to(root / '延时摄影工作流输出')):
        raise ValueError("状态文件必须位于素材目录外")


def fresh(folder, dest):
    outside(folder, dest)
    dest = dest.resolve()
    outside(folder, dest)
    dest.mkdir(mode=0o700, exist_ok=False)
    if dest.resolve() != dest or folder.resolve() in dest.resolve().parents:
        raise ValueError("输出目录发生变化，停止写入")
    return dest
