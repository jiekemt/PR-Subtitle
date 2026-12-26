# Third-Party Notices（第三方组件与模型许可声明）

本仓库仅包含插件源代码。插件运行依赖的外部「语音识别模型包」（Speech-Model-Pack）由第三方模型、推理库、PyTorch 与 Python 运行时组成，各组件遵循其各自原始许可证。使用或再分发模型包时，请保留相应许可证文本与署名。

## 1. 模型

### Qwen3-ASR-0.6B（Apache License 2.0）
- 原始模型：https://huggingface.co/Qwen/Qwen3-ASR-0.6B
- 协议：Apache License 2.0（https://www.apache.org/licenses/LICENSE-2.0）
- 本模型包中的 `qwen3-asr-0.6b-q8_0.gguf` 为其 GGUF Q8 量化格式版本。

### SenseVoiceSmall（FunASR Model License v1.1 及官方商用补充说明）
- 原始模型：https://huggingface.co/FunAudioLLM/SenseVoiceSmall
- 协议文本：https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE
- 官方补充说明（允许商用与分发量化权重）：https://github.com/QwenAudio/SenseVoice/blob/main/MODEL_LICENSE.md
- 按官方要求注明来源与作者并保留模型名称：

> SenseVoiceSmall by FunAudioLLM / FunASR, Alibaba Group. 原始模型：https://huggingface.co/FunAudioLLM/SenseVoiceSmall · 协议：FunASR Model License v1.1 and SenseVoiceSmall clarification

- 模型包中的 `sensevoice-small-q8_0.gguf` 是由官方 SenseVoiceSmall 权重转换得到的 GGUF Q8 量化版本。再分发该权重时建议同时附上上述官方许可链接与说明。

### SPX Aligner（MIT License）
- 代码仓库：https://github.com/Surd-AI-Research/spx-aligner
- 模型权重：https://huggingface.co/SurdAI/spx-aligner
- 协议：MIT License；其第三方组件声明与 Apache-2.0 文本见其发行包内的 `third_party/ATTRIBUTIONS.txt` 与 `spx_aligner` dist-info/licenses。

## 2. 推理与运行时库

- **CrispASR / ggml（MIT License）**：https://github.com/CrispStrobe/CrispASR 及 https://github.com/ggml-org/ggml 。CrispASR 官方 wheel 自带 `crispasr/licenses/LICENSE`、`THIRD_PARTY_NOTICES.txt` 与 `manifest.json`，在模型包内保持原样未删，再分发时请一并保留。
- **PyTorch / torchaudio（BSD-style License）**：https://github.com/pytorch/pytorch 与 https://github.com/pytorch/audio 。模型包使用 2.9.1+cu128 版本，具体许可见 `python/Lib/site-packages/torch-*.dist-info/` 与 `torchaudio-*.dist-info/`。
- **其他 Python 依赖（SPX 依赖链）**：transformers / tokenizers / safetensors / huggingface_hub（Apache-2.0），numpy / scipy / numba / llvmlite（BSD 或 Apache-2.0 双许可等），soundfile（BSD）。各包许可证文件保留在各自 `*.dist-info/` 中。
- **Python 3.11 便携运行时（PSF License）**：https://www.python.org/ 。许可证文本见模型包 `python/LICENSE.txt`。
- **NVIDIA CUDA 运行库（cublas64_12.dll、cublasLt64_12.dll、cudart64_12.dll 等）与 Microsoft Visual C++ 运行库（vcruntime140.dll 等）**：属于各自厂商的专有许可（非开源协议），允许作为应用运行库原样再分发，不得单独修改后作为独立库分发。本整合包中的这些运行库为未修改的原版文件。

## 3. 商标声明

本项目为独立第三方开源工具，与 Adobe Inc.、Alibaba Group、Qwen 团队或 Surd-AI 无官方隶属或背书关系。“Audition”“Premiere Pro”等名称仅用于说明兼容性。
