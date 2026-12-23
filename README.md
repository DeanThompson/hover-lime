# 青柠 · Hover Lime

**给 RIG Hover 装一个会聊天、会点歌、能看图的本地语音助手。** 小车负责收音、播放和执行动作。Apple Silicon Mac 在局域网内做语音识别、对话、看图和语音合成。你可以先试听，再决定要不要接车。

A local-first voice companion for RIG Hover. Try the music demo without a robot, a model download or a Syfo account. The full inference stack runs on Apple Silicon. [English quick start](docs/english.md)

| 我想做什么 | 从哪里开始 | 会接触实体车吗 |
| --- | --- | --- |
| 听一首《铃儿响叮当》 | 下方三条命令 | 不会 |
| 在 Mac 上试完整对话链路 | [本机模型与排障](docs/setup.md) | 不会 |
| 拿到一辆别人用过的车 | [交接检查清单](docs/handoff.md) | 先核对版本与配对 |
| 接入自己的原厂车 | [硬件接入与恢复](firmware/README.md) | 需要在场操作 |
| 让自己的 Agent 回答 | [Syfo 集成](docs/syfo.md) | 可选 |
| 加一首歌或改一个模块 | [架构和扩展](docs/architecture.md) · [贡献指南](CONTRIBUTING.md) | 可离线开发 |

## 先听一首

在 macOS 的终端里进入源码根目录。已安装 uv、libopus 和 FFmpeg 时跳过第一行。uv 会选择 Python 3.12。

```sh
brew install uv opus ffmpeg
./lime setup
./lime demo
afplay .local/songs/1.wav
```

看到 `铃儿响叮当 · 33.57s · 560 Opus frames · OK` 就说明乐谱合成与音频编解码都跑通了。最后一行才会通过电脑扬声器播放。10 首器乐全部由 [乐谱代码](hover_lime/score.py) 在本机生成。此步骤不访问麦克风、相机、串口或 Syfo。

## 在 Mac 上演练

```sh
./lime setup mac
./lime models
./lime verify
./lime rehearsal
```

第一次运行会下载数 GB 模型，请预留 15 GB 以上磁盘空间。语音和视觉模型使用独立的 Python 环境。`rehearsal` 用合成语音点歌，经过 SenseVoice、本地 Qwen3.5-9B、青柠声线和完整的 Opus 传输，最终由内存里的模拟接收端验收。**不会真的出声或启动车轮。** 实车听感、噪声下的唤醒和 Wi-Fi 稳定性要另测。

## 接车之前

- **默认无外部助手、无运动和相机授权。** 局域网中的语音和单张图使用明文传输。请使用自己控制的隔离网络，禁止端口映射。详细边界见 [安全与隐私](SECURITY.md)。
- 当前参考硬件是国内版 RIG Hover、ESP32-S3、16 MiB、原厂 3.8.9。连续预览需要匹配的私有固件和密钥。安装 Python 依赖不会刷机。
- **唤醒词由小车决定。** 原厂中文版使用“小陆同学”。一台安装了实验资源的 3.8.9-lab1 实车已验证“你好青柠”可以唤醒。仅安装 Mac 软件或更改角色名不会切换唤醒词，详见[车端资源说明](firmware/README.md)。
- [快速检查](scripts/check.sh) 包括 Ruff、mypy、Git 暂存文件检查、歌曲演练和离线回归。芯片、云服务和真实 Webhook 不在此检查范围内。

## 代码与资源

项目代码采用 [Apache-2.0](LICENSE)。第三方固件、模型、合成参考音频和乐谱来源见 [NOTICE.md](NOTICE.md)。软件按源码提供，不含已配对固件、私人配置、模型权重或硬件备份。
