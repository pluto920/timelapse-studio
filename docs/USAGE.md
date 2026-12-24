# 从第一组照片到交付

[安装](INSTALL.md) · [完整功能](FEATURES.md) · [算法参数](../references/photography.md)

## 先说你想得到什么

**日落转夜景**

> $timelapse-workflow 这是日落转蓝调。参考左上角天空，找出手调快门的时间点，给关键帧建议。保留晚霞颜色，先看一段去闪对照。

**导出视频**

> $timelapse-workflow 我在 4K 电脑上观看，想保留完整构图。请先估算时长和大小，比较 35 和 80 Mbps。确认后输出 25 fps SDR 版。

Agent 先做只读预检，报告素材、电脑、缺项和建议。回复处理范围后才开始分析或渲染。不要把多个机位或包围曝光序列当作同一组单张延时。

## 常规延时：先试片，再交付

在仓库根目录执行。以下命令各自独立，替换引号中的路径。Windows 把 .venv/bin/python 换为 .venv/Scripts/python.exe。素材目录保持只读，输出放在其外。分析和创作模式需要不存在的新目录，视频文件需要已存在的父目录和未使用的文件名。

**1. 只读预检**（也可传入多个文件）

    .venv/bin/python -B scripts/preflight.py "/照片/日落" --destination "/输出"

预检递归看到的文件不等于会自动拼进视频。确认序列后，先生成不可覆盖的清单，后续命令都复用它：

    .venv/bin/python -B scripts/workflow.py manifest "/照片/日落" --output "/输出/sequence_manifest.json"
    .venv/bin/python -B scripts/workflow.py analyze segment "/照片/日落" --manifest "/输出/sequence_manifest.json" --output "/输出/segments.json"

清单记录每张照片的相对路径、文件大小和 SHA-256。素材变化后清单会失效，必须重新预检和确认。

**2. 确定试片区间**

以同一机位 1,500 张 RAW 为例。先看预检有没有缺号、混拍或包围曝光。确认后，要求 Agent 选择快门变化前后各几秒，比较相同起点、相同帧率的两个版本。天空的自然变暗要保留，短时亮度跳变才是修正对象。

如果第 620 张附近调过快门，可从第 570 张开始试 100 张。以下路径为示例，输出目录须已存在。完成对照后再决定是否把去闪参数带到成片，不必对整段素材反复试错。

    .venv/bin/python -B scripts/render.py "/照片/日落" "/输出/原始过渡.mp4" --raw --size 1080p --start 570 --limit 100 --fps 25
    .venv/bin/python -B scripts/render.py "/照片/日落" "/输出/去闪对照.mp4" --raw --size 1080p --start 570 --limit 100 --fps 25 --deflicker 5

轻度去闪不能完全消除大幅调档。遇到明显曝光阶跃，先结合 EXIF 和画面确定关键帧补偿。若采用前后不同的曝光补偿，正式导出母版和观看版时复用相同的 --key 参数。

### 交付母版与观看版

    .venv/bin/python -B scripts/render.py "/照片/日落" "/输出/样片.mp4" --raw --size 1080p --limit 75 --fps 25
    .venv/bin/python -B scripts/render.py "/照片/日落" "/输出/观看版.mp4" --raw --size 4k --fps 25 --mbps 35
    .venv/bin/python -B scripts/render.py "/照片/日落" "/输出/原尺寸母版.mov" --raw --fps 25

默认保持构图并加黑边。--fit crop 居中裁切。--deflicker 5 用于小幅亮度抖动。--stabilize 只处理固定机位平移，星空和流云可能误锁。--smooth motion --out-fps 50 适合部分运动，避免对星点直接补帧。--pq 用于 PQ 输出，RAW 与普通 SDR 照片的处理不同。包围曝光请先看 [分组规则](../SKILL.md#自动稳定和-hdr)。

正式输出完成后生成摄影师检查表：

    .venv/bin/python -B scripts/workflow.py review "/输出/观看版.mp4" --output "/输出/photographer_review.json"

技术字段会自动读取；首尾帧、构图、去闪、HDR 接缝、运动边缘和平台裁切仍需目视确认。

### 怎么选码率

4K HEVC 25 fps 可先试 35 Mbps（每分钟约 263 MB）或 80 Mbps（约 600 MB）。大小 GB ≈ Mbps × 秒 ÷ 8000。单遍编码的实测码率视内容变化，短片尤其明显。省略 --mbps 使用质量模式 CRF 18。ProRes HQ 用于后期，不能直接指定码率。

### 保留已有调色

若希望保留 Lightroom 的镜头配置、局部蒙版和 Adobe 风格，先用原软件导出统一方向、同尺寸的 16 位 sRGB TIFF，再去掉 --raw 运行。原有 XMP 不会自动套用。labels 只给建议，需要独立 XMP 时才加 --xmp。不要把建议文件覆盖到原片目录。

### 星空筛片和合成

**只想找流星**

> $timelapse-workflow 素材在「英仙座/北机位」。先看看有没有缺帧或失焦。确认后帮我找单帧亮线，飞机和卫星另列，给我局部放大和相邻帧，不做合成。

#### 命令行步骤

**分析星空 RAW**。天空占画面上部约 70% 时使用下例。普通 sRGB 照片去掉 --raw。直接处理单一目录顶层，至少三张。弱流星可用 --width 0 做原尺寸复核，耗时和内存会显著增加。

    .venv/bin/python -B scripts/survey.py "/照片/机位A" "/输出/分析A" --raw --sky 0.70

需要比较天空和地景时，可在代理图上定义多个固定区域。坐标原点在左上，宽高单位是代理像素。代理宽度默认为 1920，因此先用一张联系表确认区域位置。

    .venv/bin/python -B scripts/survey.py "/照片/机位A" "/输出/分析ROI" --raw --sky 0.70 --width 1920 --roi-region sky 0 0 1920 700 --roi-region ground 0 700 1920 380

分析目录会包含 `intervals.csv`（逐对 EXIF 间隔和曝光差）、`events.csv`（待复核轨迹）、`roi-metrics.csv`（每个命名区域的灰度分位数及代理剪切比例）和 `context-*.png`（前、中、后帧与未配准差分提示）。事件坐标对应代理像素。各报告互相补充，候选需回看原片。使用 `--stabilize` 导出视频时，旁侧 JSON 也会记录局部配准支持度和裁切情况。

先看 events-*.png 的候选，再查 context-*.png 的相邻帧，最后用 survey.json 对照原始文件名。没有 events 图可能是没有检测到候选。edit.json 的 unexamined 是三帧差分无法覆盖的首尾等位置，不能当作没有流星。

**创作**。只运行你需要的命令。编号从 1 开始，轨迹 ID 与照片帧号不同。流星合成示例假设已核实事件 1 且第 2 帧是干净底图；请按自己的结果调整。

    .venv/bin/python -B scripts/studio.py meteors "/照片/机位A" "/输出/分析A/survey.json" "/输出/流星" --events 1 --ref 2 --align stars --psd
    .venv/bin/python -B scripts/studio.py stack "/照片/机位A" "/输出/分析A/survey.json" "/输出/堆栈" --frames 1 2 3 4 5 --ref 3
    .venv/bin/python -B scripts/studio.py trails "/照片/机位A" "/输出/分析A/survey.json" "/输出/星轨" --style comet --animate --hold 3

先查看星点和地景边缘。天空特征不足或星空运动过大时缩短片段。复杂山脊可提供与原图等大的白天空、黑地景蒙版。

## 报错怎么办

- 找不到工具：先运行预检，查看当前解释器和 FFmpeg 编译选项。更换支持所需滤镜和编码器的版本。
- 序列不一致：核对机位、尺寸、压缩方式、时间倒序及缺号。不要为了通过检查去删除原片。
- 目标已存在：使用新的输出名。任务中断后保留已有文件，另选目录重试。
- 内存不足：先缩短试片和降低分析代理宽度。高像素全尺寸堆栈仍需要大量内存，无法保证所有机器可用。
