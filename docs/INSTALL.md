# 安装与环境检查

[返回首页](../README.md) · [使用示例](USAGE.md)

## 客户端兼容与安装矩阵

从 [最新版发布页](https://github.com/pluto920/timelapse-workflow/releases/latest) 下载 v0.5.0 的 timelapse-workflow.zip。上传时选择完整 ZIP；目录安装时解压到 timelapse-workflow 文件夹，确保 SKILL.md 与 scripts/ 直接位于该文件夹内。按所用客户端选择一种接入方式。

| 客户端 | 安装与调用 |
|---|---|
| Codex 桌面端 / CLI | 解压到 ~/.agents/skills/timelapse-workflow，重开会话，输入 $timelapse-workflow。 |
| Hermes Agent | 解压到当前配置的 skills/timelapse-workflow（默认 ~/.hermes/skills/timelapse-workflow），在技能列表检查。远端运行时只能处理远端可见的路径。 |
| [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/skills.md) | 可复用 ~/.agents/skills 目录，或放到项目 .dsh/skills/timelapse-workflow。使用 /timelapse-workflow。 |
| [豆包工作模式](https://www.aiskill.win/platforms/doubao/) | 有“我的技能 → 上传技能”时选择完整解压目录，再输入 / 查找。入口参考第三方教程，以当前版本为准。 |
| [腾讯 WorkBuddy](https://wb.tencentbuddy.com/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/Skills-Market) | 在技能管理中选择上传本地技能，选择完整 ZIP，再从技能列表调用。 |
| Claude Code | 解压到 ~/.claude/skills/timelapse-workflow，重开会话后输入 /timelapse-workflow。 |

已解压的用户跳过下方 git clone，进入实际技能目录，再创建虚拟环境。若只能聊天或无法执行本地命令，请在本机按[使用指南](USAGE.md)执行，不上传原片。

> 请使用延时摄影工作流，告诉我加载的版本和执行位置。只预检技能自带的 docs/events-1.png，报告实际读到的文件数、尺寸和缺少的工具。不能运行时明确说明，不扫描我的相册。

## 用 Agent 安装

如果你的 Agent 能访问 GitHub 和本地终端，可以把这段话交给它：

> 帮我安装 https://github.com/pluto920/timelapse-workflow 。先读 docs/INSTALL.md，检查已有版本，保留我的配置和照片。使用独立 Python 虚拟环境，检查 FFmpeg、ffprobe、ExifTool 以及依赖。只做安装和环境检查，不扫描私人目录。

仓库根目录就是一个 Skill，包含 SKILL.md。Codex 个人技能可安装在 ~/.agents/skills/timelapse-workflow。其他客户端按其文档配置技能目录。DeepSeek 是可选的模型，须配合支持本地命令的 Agent，普通聊天网页不能直接访问你的磁盘。仓库不需要填写模型密钥。

## macOS 手动安装

建议 Python 3.13，最低 3.11。以下以已有 Homebrew 为例。已有同名目录请先检查，勿覆盖。安装过其他副本时只启用一份。

```bash
brew install git python@3.13 ffmpeg exiftool
git clone https://github.com/pluto920/timelapse-workflow.git ~/.agents/skills/timelapse-workflow
cd ~/.agents/skills/timelapse-workflow
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip check
.venv/bin/python -B scripts/preflight.py docs/events-1.png
```

## Windows 手动安装（PowerShell）

先安装 [Git](https://git-scm.com/downloads)、[Python 3.13](https://www.python.org/downloads/)、[FFmpeg](https://ffmpeg.org/download.html) 和 [ExifTool](https://exiftool.org/)。确保 ffmpeg.exe、ffprobe.exe、exiftool.exe 可在 PowerShell 直接运行，ExifTool 的配套文件保留在同一位置。

```powershell
git clone https://github.com/pluto920/timelapse-workflow.git "$HOME/.agents/skills/timelapse-workflow"
Set-Location "$HOME/.agents/skills/timelapse-workflow"
py -3.13 -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
.venv/Scripts/python.exe -m pip check
.venv/Scripts/python.exe -B scripts/preflight.py docs/events-1.png
```

Windows 上可检查 prores_ks 软件编码。普通照片渲染使用符号链接，可能需要开发者模式或相应权限。发布成片需要支持硬链接的输出卷，建议使用 NTFS，外接 exFAT 可先输出到本地磁盘。

## Linux

Debian / Ubuntu 可用系统包 git、python3、python3-venv、ffmpeg、libimage-exiftool-perl。确认 Python 版本后参照 macOS 的 clone 及后续命令，将 python3.13 替换为可用的 3.11–3.13 解释器。

## 如何判断安装成功

检查测试图片报告中的 files 为 1、尺寸为 1080×440。tools 中对应工具有路径，modules_found 中需要的模块为 true。视频输出需要 zscale 和 libx265 或 prores_ks，创作预览需要 libx264。FFmpeg 各发行版编译选项不同。检测到组件不代表所有相机和编码模式都能正常使用。

新开 Agent 会话，输入 $timelapse-workflow。若找不到技能，检查 SKILL.md 是否直接位于技能目录下，或直接让 Agent 读取它。命令行无需模型和 Agent，在仓库根目录运行 [使用指南](USAGE.md) 的命令即可。

## 更新

检查 git status，保留自己的修改；在干净的仓库里运行 git pull --ff-only，再使用同一个虚拟环境执行安装依赖和检查步骤。照片、生成报告及导出文件不应存放在技能目录内。v0.5.0 新增序列清单、素材摘要核验和摄影师交付复核；v0.4.0 新增候选分段、运动模型、HDR 动态风险、补帧适用性和 RAW 兼容性报告；这些分析只读素材，不会自动改变原片或母版参数。
