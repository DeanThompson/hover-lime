# Mac 安装、运行和排障

## 两个可独立验证的环境

建议使用原生 arm64 终端、macOS 14 或更高版本、Python 3.12。模型和进程共享统一内存，建议从 24 GB 起评估。这个数字是部署建议，未测过最低内存。先运行 `uname -sm` 和 `df -h .`，确认系统显示 `Darwin arm64` 且有足够空间。安装 uv、libopus 和 FFmpeg 后，以下命令均在仓库根目录运行。

```sh
./lime setup mac
./lime doctor
./lime models
./lime verify
./lime rehearsal
```

| 路径 | 内容 | 版本依据 |
| --- | --- | --- |
| `.local/env` | 主进程、SenseVoice、Kokoro、Opus 和 MLX Audio | [主锁文件](../uv.lock) |
| `.local/chat/env` | 独立的 MLX VLM 推理进程 | [视觉锁文件](../workers/vision/uv.lock) |
| `.local/models` | 语音模型和合成参考 | [语音摘要](../requirements/speech-files.json) |
| `.local/chat/model` | Qwen3.5-9B 4 位模型 | [固定版本与摘要](../requirements/models.json) |
| `.local/run` | 设备配对、控制套接字与设置备份 | 只属于本机当前用户 |

`./lime setup` 只安装核心依赖。已经安装完整环境的用户应继续用 `./lime setup mac`，因为 uv sync 会移除所选配置之外的包。`doctor` 检查音频编解码和目录存在性。`verify` 会读取模型并比对摘要。需要助手第二声线时加 `--agent`。下载中断可重试，已有文件校验异常时先移走有问题的那一个，再运行下载命令。保留设备备份。

## 只使用 pip

准备两个 Python 3.12 虚拟环境。下列命令代替 `./lime setup mac`。依赖清单由对应的 uv 锁文件导出。

```sh
umask 077
python3.12 -m venv .local/env
python3.12 -m venv .local/chat/env
.local/env/bin/python -m pip install -r requirements/speech.txt
.local/chat/env/bin/python -m pip install -r requirements/multimodal.txt
.local/env/bin/python -m hover_lime.score
./lime doctor
```

## 启动已经配对的设备

先完成 [硬件接入](../firmware/README.md)。开两个终端，第一个运行 `./lime serve`，等到 `ready`。唤醒小车，再在第二个终端检查。退出前关闭权限，用第一终端的 Ctrl-C 结束前台服务。

```sh
./lime controls status
./lime controls disarm
```

要看图，先确认相机拍摄范围和在场人的同意。只有装过匹配的预览版且本机保有配对密钥时，才能按下面的流程使用窗口。

```sh
./lime viewer
./lime controls enable --attended --scope camera
open build/青柠视窗.app
```

点「开始预览」，问“现在画面里有什么”。窗口显示 240 × 240 的来源画面。关闭预览后再执行 `./lime controls disarm`。开启相机权限本身不会开始连续采集。运动测试仅限现场有人控制的空旷平地，使用独立的 `--scope motion`。断线后需要重新授权。紧急情况直接进行物理干预，语音停车和无线回执都有延迟。

## 常见问题

| 现象 | 排查顺序 |
| --- | --- |
| libopus 加载失败 | 检查 `brew --prefix opus` 和当前终端架构。避免使用 Rosetta 的 Python 加载 arm64 动态库。 |
| 演练没有声音 | 模拟器只解码和计数。试听用 `afplay .local/songs/1.wav`。 |
| 本地模型无法启动 | 先查 `./lime doctor` 和 `./lime verify`，确认两个环境齐全。关闭占用大量统一内存的程序后重试。 |
| 唤醒后没有连接 | 确认车和电脑同一可信网络、设备可互访、电脑没有睡眠，设备的地址与端口仍然指向该电脑。手机热点可能隔离客户端。 |
| 同一个提问不能重播 | 已领取的通知只能使用一次。等前一次结束后重新提问，不复制旧编号。 |
| 预览显示未授权 | 先唤醒、等工具发现完成、按相机范围显式授权。换了电脑、密钥或固件后须重新配对。 |
| 启动时端口已占用 | 先确认是否另有服务运行。避免两个进程同时服务同一设备。 |
