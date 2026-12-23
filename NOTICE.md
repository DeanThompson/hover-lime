# 来源与分发范围

项目原创代码按 [Apache License 2.0](LICENSE) 提供。上游材料和下载依赖保留各自条款。公开发行前请维护者核对权利和标识，尤其是另行分发音频、权重或板端二进制时。

| 组成 | 来源与边界 |
| --- | --- |
| 主机语音、对话、播放器、预览控制和工具 | 本仓库的实现。预览协议补丁基于 [RIG Hover RL](https://github.com/LuwuDynamics/rig_hover_rl/tree/b0ab4af264e6ee42238613d38e497e97fa819c05)，变更范围见 [补丁](firmware/preview.patch) 和 [上游声明](firmware/NOTICE)。 |
| 端侧推理 | 构建时由 ESP-IDF 获取 ESP-SR 等组件。上游 WakeNet、MultiNet、字体和其他资源各有使用条件。本仓库不分发这些模型、完整固件或设备备份。 |
| 语音识别和基础合成 | [sherpa-onnx 发布包](https://github.com/k2-fsa/sherpa-onnx/releases) 的 SenseVoice 和 Kokoro。程序先校验发布包，解压后保留原有许可。 |
| 视觉语言与高质量合成 | [Qwen3.5-9B](https://huggingface.co/mlx-community/Qwen3.5-9B-4bit)、[Qwen3-TTS Base](https://huggingface.co/mlx-community/Qwen3-TTS-12Hz-1.7B-Base-4bit) 和可选的 [CustomVoice](https://huggingface.co/mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-4bit)。版本和逐文件摘要见 [模型清单](requirements/models.json)，权重另行下载。 |
| assets/lime.wav | 项目用 Qwen3-TTS VoiceDesign 生成的合成角色参考，单声道 24 kHz。文本和摘要在 [natural.py](hover_lime/natural.py)。未采集真人声音作为该参考。 |
| 本地音乐 | 生日快乐、铃儿响叮当、平安夜、欢乐颂、卡农和小星星使用项目自行编排的常见旋律。其余四首为项目原创器乐。音频由乐谱和合成器生成，不附商业录音。 |
| 可选集成 | Syfo 账号、服务和 CLI 由使用者自行配置。项目名称及硬件品牌仅用于说明兼容性。 |
