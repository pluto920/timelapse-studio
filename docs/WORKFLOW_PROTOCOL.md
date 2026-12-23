# 延时摄影工作流协议

这份协议用于让不同模型和桌面 Agent 得到同样的处理结果。模型负责理解需求、选择模式和解释报告；脚本负责扫描、显影、分析、配准、编码和核验。模型不得自行发明参数，也不得在同一素材上重复执行已经完成的步骤。

## 固定的四阶段

### 1. 预检

只运行一次 `preflight.py`，保存完整 JSON。预检只回答素材范围、机位分组、格式、尺寸、时间、工具和磁盘空间，不创建视频、不生成联系表、不修改照片。

### 2. 定案

Agent 只询问影响结果的问题：用途、机位范围、是否保留既有调色、SDR/HDR、画幅、帧率、观看设备和码率。用户回复“按推荐”时，使用预检报告中的主推方案。

### 3. 低成本试片

先用代理宽度或 1080p 选择一个代表区间。只试用户真正关心的变量：去闪、防抖、补帧、HDR 或调色。每个变量最多做“原始 / 处理”两版。试片完成后保存 `decision.json`，不因换模型而重做。

### 4. 正式交付

从同一组源照片和 `decision.json` 分别导出母版、观看版和平台版。每版完成后核对帧数、时长、分辨率、色彩标记、编码和实际码率。

## 统一交接文件

换 Agent 时，优先传递一个 JSON，而不是重新描述整段对话。建议保存为输出目录外的 `decision.json`，包含 `workflow_version`、`source_scope`、`source_manifest`、`selected_frames`、`look`、`motion`、`delivery` 和 `approved_by_user`。缺少 `approved_by_user: true` 时，只能预检或试片，不能正式导出。

## 提速规则

- 预检结果、文件 SHA-256、代理联系表和试片报告只生成一次，后续读取已有结果。
- 没有 HDR、星空、包围曝光、局部调色或防抖需求时，不运行专项分析。
- 不为同一个问题同时试多个码率；先给推荐值，必要时再做一个高质量对照。
- 多版本交付共享同一 `decision.json`，只改变尺寸、封装和码率。
- 模型只输出短报告和下一步动作，不重复展示原始 JSON 或安装日志。

## 稳定性规则

所有 Agent 必须使用相同的自然排序、同一源文件清单、同一参考帧、同一参数交接文件和同一导出核验。模型大小只影响解释能力，不改变脚本的数值处理。无法执行本地脚本时，Agent 必须停在给出命令状态，不能声称已经完成处理。

## 命令行自检

```bash
python3 scripts/workflow.py doctor
python3 scripts/workflow.py validate-decision /输出外/decision.json
python3 scripts/workflow.py hash /输出外/survey.json
```

`doctor` 检查技能入口、协议、Python、FFmpeg、ffprobe、ExifTool 和常用模块；`validate-decision` 阻止未获用户批准的正式导出；`hash` 为交接报告生成可复核摘要。
