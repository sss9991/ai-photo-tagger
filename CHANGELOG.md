# 更新日志

本项目遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [1.0.0] - 2026-12-05

首个开源版本。此前为个人项目内部迭代，此处合并记录关键能力。

### 核心能力

- 批量调用视觉大模型给照片打标签，支持任意 OpenAI 兼容网关
- 标签、描述与溯源信息（模型型号 + 打标时间）回写照片 XMP
- AI 标签统一加 `ai/` 前缀，与人工标签隔离，重复执行幂等
- 三种写盘策略：JPEG 内嵌 APP1、PNG 内嵌 iTXt、RAW 写 sidecar

### 存储

- NAS 访问抽象层 `FileAccess`，当前实现 Samba
- SMB2/3（smbprotocol）与 SMB1（pysmb）双协议栈自动降级
- NAS 上传原子化：先写临时文件再原子替换，断线不损坏原图

### 命令行

- `tag` 子命令批量打标，支持本地目录与 NAS 远程目录
- `--recursive` / `-r` 递归扫描所有子目录（本地与 NAS 均支持）
- 递归时自动跳过 `@eaDir`、`#recycle`、`.@__thumb` 等系统垃圾目录，
  以及 macOS `._xxx.jpg` 元数据伴生文件
- 实时进度：进度条 + 百分比 + 已完成/总数 + 成功 + 失败 + 剩余 +
  已用时间 + 预计剩余，同一行原地刷新
- 非终端环境下自动切换为逐行日志模式
- `--dry-run` 干跑预览、`--no-writeback` 只打标不写盘、`--overwrite-desc` 覆盖描述
- `Ctrl+C` 中断不丢已完成结果
- NAS 连接失败给出可读错误而非 traceback

### 安全与健壮性

- 写 XMP 后逐份回读校验，失败自动回滚
- 单张失败不中断整个任务，记录后继续
- `config.json` 与 `output/` 默认拒绝入库
- 密钥支持环境变量，无需落盘

### 工程

- 42 项单元测试，不依赖真实 API key 或 NAS
- 提供 Agent Skill（`skill/ai-photo-tagger/`）
- MIT 许可
