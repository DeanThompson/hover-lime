# 一起改青柠

从 [架构说明](docs/architecture.md) 找到对应模块。先在离线模拟里写出会失败的测试，再修改最小必要路径。一次改动围绕一个可验证的行为。

```sh
./lime setup
./scripts/check.sh
```

安装完整模型的电脑使用 `./lime setup mac`。运行检查需要 uv、FFmpeg 和 libopus。类型签名由 Ruff 检查，mypy 覆盖运行代码、硬件工具和维护脚本。外部动态 SDK 和 JSON 在边界处仍需运行时校验。不要用全局忽略规则掩盖新增错误。执行 `./lime rehearsal` 需要模型，默认 CI 不下载权重。

- 修改主依赖时更新根目录的 pyproject.toml 和 uv.lock。视觉推理进程单独维护 [自己的项目](workers/vision/pyproject.toml)。用 `uv lock` 和 `uv lock --project workers/vision` 分别更新，再通过 `./scripts/export.sh` 导出 pip 清单。正式锁文件使用公开 PyPI。检查 diff 中的来源和模型摘要。
- 提交前执行 `git add` 选择预期文件，复跑检查。暂存文件扫描只检查部分危险模式，仍需人工核对差异。文档示例应可从仓库根目录执行，硬件操作需单独标出影响、确认点和回退方式。
- 说明重现步骤、预期与实际结果、测试环境、哪些步骤没有在真机上跑过。不要提交下载权重、配对信息、串口标识、私人日志、编译产物或用户照片。
