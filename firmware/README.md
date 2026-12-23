# 硬件接入与回退

只覆盖 **国内版 RIG Hover、ESP32-S3、16 MiB、原厂 3.8.9** 的参考路径。请先确认设备所有权、硬件版本、串口桥和恢复条件。已改装设备先看 [交接说明](../docs/handoff.md)。以下构建和模拟不会访问串口。串口操作单独列在后面。

## 先在电脑上构建

基线为 [LuwuDynamics/rig_hover_rl 的固定提交](https://github.com/LuwuDynamics/rig_hover_rl/tree/b0ab4af264e6ee42238613d38e497e97fa819c05)。[预览补丁](preview.patch) 增加了取帧、独立预览通道和版本标识。准备好 ESP-IDF 5.5.3、ESP32-S3 工具链、CMake、Ninja 和上游所需的 Python 组件，在已激活 ESP-IDF 环境的终端里从仓库根目录执行。

```sh
.local/env/bin/python firmware/build.py
.local/env/bin/python -m firmware.snapshot self-test
.local/env/bin/python -m firmware.wake
```

构建器获取固定源码压缩包，比对 SHA-256，再应用补丁。离线使用 `--archive /path/to/source.tar.gz`。首次解析上游组件仍可能需要网络。单独使用 `--prepare-only` 可只验证补丁。脚本拒绝覆盖已有构建树。需要重建时先保管本机的配对、固件和可恢复备份，另开干净副本。

- `.local/board/build-cn/rig-hover.bin` 含本机独立生成的预览密钥。构建产物和 `.local/run/preview.key` 都要保密。
- `.local/board/build-cn/board_assets.bin` 保持原唤醒词。构建器不会自动刷入任何文件。不要执行上游构建结束时打印的整机 flash 示例。
- `.local/wake/lime-assets.bin` 是独立的 **“你好青柠”离线实验包**。生成器使用中文 MultiNet 6、fst 和拼音 `ni hao qing ning`，替换资源目录里的语音模型及索引。它检查词表、固件符号、8 MiB 容量、表项与校验和。其余资源逐项比对。原唤醒模型不同时生效。参见 [Espressif 中文命令词说明](https://docs.espressif.com/projects/esp-sr/zh_CN/latest/speech_command_recognition/README.html)。

**实测范围**　已在一台国内版 3.8.9-lab1 实车上单独安装实验资源。重启后，现场使用者说“你好青柠”成功唤醒小车。Mac 随后建立了语音连接，并向小车发送了整首《铃儿响叮当》。尚未统计噪声下的漏唤醒和误唤醒率。

**恢复限制**　两套应用共用资源区。只切回原程序不会恢复“小陆同学”。恢复旧词需要这台车经校验的原资源备份，构建目录里的文件不能替代它。仓库中的 [wake.py](wake.py) 只生成并校验资源包，不写入设备。

## 原厂车首次接入

**以下步骤会接触设备。** 连串口可能导致复位或移动。操作人要在场扶稳，保持供电，远离台阶、边缘和线缆。先核对设备基准 MAC、当前 Mac 的 Wi-Fi 地址和 USB 串口。只允许一个匹配的串口桥。脚本当前按 macOS en0 和特定 USB VID/PID 校验，其他环境请停止并按自己板卡核查。设备有保护标记、分区不同、身份不匹配或已有改装时也应停止。

1. 在可信局域网运行 `ipconfig getifaddr en0`。使用该地址初始化，只创建主机侧文件。可选 `--mdns 主机名.local`，要求该主机名能在设备所在网络解析。端口分别是语音 18194 和可选的名称入口 8194。

   ```sh
   ./lime init --ip "$(ipconfig getifaddr en0)"
   ```

2. 在设备负责人知情并扶稳后，设置 `PORT` 为这台设备的真实串口路径。首先只读检查。核对 `.local/run/backup.json`、`original.nvs`、`next.json`，私下确认设备与地址都一致。配置不一致时先停止。保留原始备份，不要覆盖或上传。

   ```sh
   .local/env/bin/python -m hover_lime.device inspect "$PORT" --attended
   ```

3. 在另一个终端运行 `./lime serve`。确认服务可用、设备空闲、备份无误并明确同意改写设置后才运行下方步骤。它将启动时的语音配置请求指向本机，并停用原有 MQTT 备用路径。原厂 OTA、云端升级和远程功能会受影响。只写必要的设置扇区，读回核对后由操作人安排重启。

   ```sh
   .local/env/bin/python -m hover_lime.device install "$PORT" --attended
   ```

4. 先测原厂唤醒、语音和播放。仅做这些不需要安装预览固件。只有仍为相同原厂版本、同一台车且确认接受还原整个旧设置快照时，才考虑 `device restore`。恢复会覆盖后来写入的 Wi-Fi、配对和校准等设置。出错时保留现场，不重试写入。

## 可选的连续预览

在上面的语音测试成功后，确认原程序在 ota_0、ota_1 尚空、资源与本机构建一致，并让服务保持空闲。读完整快照和试装程序是两次独立的在场决定。每次均由在场操作人新鲜确认，参数为其确认时间的 Unix 秒数。不要在脚本中自动制造确认时间。

| 阶段 | 从仓库根目录使用 `.local/env/bin/python -m` 运行的模块与参数 | 影响 |
| --- | --- | --- |
| 完整备份 | `firmware.snapshot attended-backup 确认时间` | 读取并校验 16 MiB，可能重启 |
| 本地复核 | `firmware.verify_saved` | 校验快照、设备身份、分区、镜像与配对 |
| 回退演练 | `firmware.rehearsal`、`firmware.trial self-test` | 使用已有快照在内存模拟，不写板 |
| 试装 | `firmware.trial attended-install 新的确认时间` | 先写空闲应用分区并校验，再等待终端确认是否切换启动项 |

试装要求交互终端。未确认切换时旧应用仍优先启动，但候选区可能已写入。不要再次试装覆盖。断电、校验失败或启动状态不明时保留日志与原始备份，独立读取当前启动记录，评估后才能恢复。禁止通用全片覆盖。这里的预览试装工具不能用于已经装过预览版的设备，也不会切换共享唤醒资源。

## 实机验收

记录设备型号、固件版本和现场条件。先在安静环境和活动背景声下分别叫十次“你好青柠”，记下响应次数和首句是否截断。再用普通聊天、相似词、音乐与停顿测试误触发，检查触摸入口、表情、连续两次点歌和重启后配置。异常时停止，按同一设备留存的资源回退方案处理。
