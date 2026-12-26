# PR 字幕助手（PR Subtitle）

适用于 Adobe Premiere Pro 的开源 CEP 字幕扩展：可以把时间线音频本地识别成字幕，也可以把已有的标准文稿精确对齐到音频，输出字幕轨、序列标记或 SRT 文件。

> 本项目为独立第三方开源工具，与 Adobe Inc. 无官方隶属关系。

## 特性

- 识别音频：使用 **Qwen3-ASR 0.6B Q8** 本地离线转写，配合 **SPX Aligner** 生成逐字时间，专名表现更稳。
- 匹配文稿：使用 **SenseVoice Small Q8** 极速识别锚点，配合 **SPX Aligner** 把标准文稿逐字对齐到语音并做文本纠错。
- 字级时间统一：全部由 **SPX Aligner** 输出，不再内置旧版 wav2vec2 / GGUF 对齐器与全精度包。
- 结果导出：生成 Premiere 字幕轨、序列标记或导出 SRT 字幕文件。
- 完全本地离线：识别与对齐均在本机完成，不上传你的音视频和文稿。

## 运行环境

- Windows 10 / 11
- Adobe Premiere Pro 2025 / 2026（已在 Premiere Pro 2026 26.5.1 实测）
- 外置「语音识别模型包」（Speech-Model-Pack，见下文）

## 1. 下载与安装

1. 下载本仓库代码并解压（或 `git clone`）到一个**纯英文路径**目录，例如 `C:\Adobe\PR-Subtitle-1.7.0`。
2. 完全退出 Premiere Pro。
3. 双击 `install.bat`（或以 PowerShell 运行 `install.ps1`）。安装脚本会开启 CEP `PlayerDebugMode` 并在 `%APPDATA%\Adobe\CEP\extensions\com.dsh.prsubtitle` 建立 **Junction 目录联接**直接指向本仓库的 `panel/` 目录（`CSXS/`、`jsx/` 均已收在 `panel/` 内）。
4. 重启 Premiere Pro，菜单「窗口 > 扩展 > PR 字幕助手」。

卸载：以管理员或普通 cmd 执行 `rmdir "%APPDATA%\Adobe\CEP\extensions\com.dsh.prsubtitle"`（只删目录联接本身，不会删除源码目录）。

## 2. 接入语音识别模型包

模型包包含：Qwen3-ASR 0.6B Q8、SenseVoice-Small Q8、SPX Aligner，以及自包含 Python 3.11（PyTorch 2.9.1+cu128）与 `crispasr` 推理库。

- 模型包路径必须是**纯英文 ASCII 路径**（不能含中文）。
- **模型包下载（7z 分卷）**：[Release · Speech-Model-Pack v1（AU / PR 通用）](https://github.com/jiekemt/AU-Subtitle/releases/tag/model-pack-v1)。因 GitHub Release 单文件上限为 2 GB，模型包分成 3 卷：`Speech-Model-Pack.7z.001`～`.003`（附 `SHA256SUMS.txt`）。
- 解压方法：把 3 个分卷下载到**同一文件夹**，用 7-Zip（或新版 WinRAR / Bandizip）打开 `.001` 解压到纯英文路径即可。

打开面板右上角「设置（齿轮）」→「模型包目录」（默认 `C:/Adobe/Speech-Model-Pack`），改成你实际的模型包目录后点「检测」，确认 Python、`crispasr`、Qwen3-ASR、SenseVoice、SPX 全部就绪。

### 模型包目录结构（自检参考）
```text
Speech-Model-Pack/
  python/python.exe
  asr_engine/crispasr.dll
  models/qwen3-asr-0.6b-q8_0.gguf
  models/sensevoice-small-q8_0.gguf
  models/spx-aligner/model.json
  models/spx-aligner/weights.safetensors
```

## 使用提示

- **匹配文稿页**的「预热对齐模型」按钮可把 SPX 提前加载进常驻服务，就绪后按钮变绿（● 对齐已就绪）；10 分钟无任务会自动退出，识别或匹配过程中也会自动预热。
- 当前对齐优化以中文文稿表现最佳。

## 目录说明

- `panel/`：完整 CEP 扩展目录（含 `CSXS/manifest.xml`、`index.html`、`css/`、`js/`、`jsx/ppro.jsx`），安装后作为 Junction 目标直接被 Premiere 加载。
- `asr/`：后端转写与对齐（`transcribe.py`、`script_align.py`、`spx_refine.py`、`pr_run.py`、`pr_common.py` 等），由模型包内的 Python 运行。
- `presets/`：预设文件。

## 历史版本记录

旧版 README 已归档至 [CHANGELOG.md](./CHANGELOG.md)，其中关于内置 3GB 安装包、全精度 1.7B 模型、wav2vec2 对齐的说明属于历史版本内容，当前版本请以本 README 为准。

## 许可证

- 本仓库插件源码采用 [MIT License](./LICENSE)。
- 第三方模型与运行库许可声明见 [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)。
