"""Generate a delivery review checklist with automatic technical checks."""

import json
import shutil
import subprocess
from pathlib import Path


VISUAL_CHECKS = [
    ("first_frame", "首帧是否跳变"),
    ("last_frame", "尾帧是否卡顿或提前结束"),
    ("horizon", "地平线和主体是否稳定"),
    ("crop_edges", "防抖裁切是否损失主体或出现边缘变形"),
    ("deflicker", "去闪是否误伤真实的日夜亮度变化"),
    ("motion_edges", "云、水、树叶和车灯是否出现不自然拖影"),
    ("hdr_highlights", "HDR 高光是否色偏或出现接缝"),
    ("dark_noise", "暗部是否泵动或出现噪声跳变"),
    ("segment_cuts", "镜头分段是否自然"),
    ("platform_crop", "目标平台画幅裁切是否保留主体"),
]


def inspect(video, output=None):
    path = Path(video).resolve(strict=True)
    if not shutil.which("ffprobe"):
        raise RuntimeError("需要 ffprobe 才能生成交付检查表")
    raw = subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)], text=True)
    data = json.loads(raw)
    stream = next((item for item in data.get("streams", []) if item.get("codec_type") == "video"), None)
    if stream is None:
        raise ValueError("文件没有视频流")
    checklist = [{"id": key, "label": label, "status": "需要摄影师目视确认"} for key, label in VISUAL_CHECKS]
    result = {
        "schema_version": 1,
        "kind": "photographer_delivery_review",
        "video": str(path),
        "technical": {
            "width": stream.get("width"), "height": stream.get("height"),
            "codec": stream.get("codec_name"), "profile": stream.get("profile"),
            "pix_fmt": stream.get("pix_fmt"), "color_transfer": stream.get("color_transfer"),
            "color_primaries": stream.get("color_primaries"), "duration": stream.get("duration"),
            "frame_rate": stream.get("avg_frame_rate"), "frame_count": stream.get("nb_frames"),
            "bit_rate": stream.get("bit_rate") or data.get("format", {}).get("bit_rate"),
        },
        "checklist": checklist,
        "policy": "技术字段来自 ffprobe；视觉项目必须由摄影师确认，不能以编码成功代替审片",
    }
    if output:
        destination = Path(output).resolve()
        if destination.exists() or destination.is_symlink():
            raise ValueError("检查表已存在，拒绝覆盖")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    return result
