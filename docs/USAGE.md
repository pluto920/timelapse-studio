# 从第一组照片到交付

[安装](INSTALL.md) · [完整功能](FEATURES.md) · [算法参数](../references/photography.md)

## 先说你想得到什么

**只想找流星**

> $timelapse-studio 素材在「英仙座/北机位」。先看看有没有缺帧或失焦。确认后帮我找单帧亮线，飞机和卫星另列，给我局部放大和相邻帧，不做合成。

**日落转夜景**

> $timelapse-studio 这是日落转蓝调。参考左上角天空，找出手调快门的时间点，给关键帧建议。保留晚霞颜色，先看一段去闪对照。

**导出视频**

> $timelapse-studio 我在 4K 电脑上观看，想保留完整构图。请先估算时长和大小，比较 35 和 80 Mbps。确认后输出 25 fps SDR 版。

Agent 先做只读预检，报告素材、电脑、缺项和建议。回复处理范围后才开始分析或渲染。不要把多个机位或包围曝光序列当作同一组单张延时。

## 直接运行脚本

在仓库根目录执行。以下命令各自独立，替换引号中的路径。Windows 把 .venv/bin/python 换为 .venv/Scripts/python.exe。素材目录保持只读，输出放在其外。分析和创作模式需要不存在的新目录，视频文件需要已存在的父目录和未使用的文件名。

**1. 只读预检**（也可传入多个文件）

    .venv/bin/python -B scripts/preflight.py "/照片/机位A" --destination "/输出"

**2. 分析星空 RAW**。天空占画面上部约 70% 时使用下例。普通 sRGB 照片去掉 --raw。直接处理单一目录顶层，至少三张。弱流星可用 --width 0 做原尺寸复核，耗时和内存会显著增加。

    .venv/bin/python -B scripts/survey.py "/照片/机位A" "/输出/分析A" --raw --sky 0.70

先看 events-*.png 的候选，再查 context-*.png 的相邻帧，最后用 survey.json 对照原始文件名。没有 events 图可能是没有检测到候选。edit.json 的 unexamined 是三帧差分无法覆盖的首尾等位置，不能当作没有流星。

**3. 创作**。只运行你需要的命令。编号从 1 开始，轨迹 ID 与照片帧号不同。流星合成示例假设已核实事件 1 且第 2 帧是干净底图；请按自己的结果调整。

    .venv/bin/python -B scripts/studio.py meteors "/照片/机位A" "/输出/分析A/survey.json" "/输出/流星" --events 1 --ref 2 --align stars --psd
    .venv/bin/python -B scripts/studio.py stack "/照片/机位A" "/输出/分析A/survey.json" "/输出/堆栈" --frames 1 2 3 4 5 --ref 3
    .venv/bin/python -B scripts/studio.py trails "/照片/机位A" "/输出/分析A/survey.json" "/输出/星轨" --style comet --animate --hold 3

先查看星点和地景边缘。天空特征不足或星空运动过大时缩短片段。复杂山脊可提供与原图等大的白天空、黑地景蒙版。

**4. 先出短样，再正式编码**

    .venv/bin/python -B scripts/render.py "/照片/机位A" "/输出/样片.mp4" --raw --size 1080p --limit 75 --fps 25
    .venv/bin/python -B scripts/render.py "/照片/机位A" "/输出/观看版.mp4" --raw --size 4k --fps 25 --mbps 35
    .venv/bin/python -B scripts/render.py "/照片/机位A" "/输出/原尺寸母版.mov" --raw --fps 25

默认保持构图并加黑边。--fit crop 居中裁切。--deflicker 5 用于小幅亮度抖动。--stabilize 只处理固定机位平移，星空和流云可能误锁。--smooth motion --out-fps 50 适合部分运动，避免对星点直接补帧。--pq 用于 PQ 输出，RAW 与普通 SDR 照片的处理不同。包围曝光请先看 [分组规则](../SKILL.md#自动稳定和-hdr)。

### 怎么选码率

4K HEVC 25 fps 可先试 35 Mbps（每分钟约 263 MB）或 80 Mbps（约 600 MB）。大小 GB ≈ Mbps × 秒 ÷ 8000。单遍编码的实测码率视内容变化，短片尤其明显。省略 --mbps 使用质量模式 CRF 18。ProRes HQ 用于后期，不能直接指定码率。

### 保留已有调色

若希望保留 Lightroom 的镜头配置、局部蒙版和 Adobe 风格，先用原软件导出统一方向、同尺寸的 16 位 sRGB TIFF，再去掉 --raw 运行。原有 XMP 不会自动套用。labels 只给建议，需要独立 XMP 时才加 --xmp。不要把建议文件覆盖到原片目录。

### 报错怎么办

- 找不到工具：先运行预检，查看当前解释器和 FFmpeg 编译选项。更换支持所需滤镜和编码器的版本。
- 序列不一致：核对机位、尺寸、压缩方式、时间倒序及缺号。不要为了通过检查去删除原片。
- 目标已存在：使用新的输出名。任务中断后保留已有文件，另选目录重试。
- 内存不足：先缩短试片和降低分析代理宽度。高像素全尺寸堆栈仍需要大量内存，无法保证所有机器可用。
