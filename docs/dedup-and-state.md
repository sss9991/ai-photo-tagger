# 去重与打标状态管理

## 用途

一批图片打完标后，后续批次或重新选择时自动排除已打标图片和重复副本，
避免重复调用模型浪费算力，也避免人工反复确认同一批图。

这套机制只影响**是否进入打标批次**，不改变回写行为：真正打标时仍然按原规则
写 JPEG 内嵌 XMP / PNG iTXt / RAW sidecar。

## 核心原则

> **XMP 是事实源，SQLite 索引只是速度层。**

原因很实际：回写会修改 JPEG/PNG 的文件字节，整文件哈希在打标前后会变；
路径在移动、改名、本地与 NAS 之间也不可靠。所以：

- 图片身份用 `media_id` = 剥离 XMP 段之后的内容 SHA-256
  （JPEG 去 APP1、PNG 去 iTXt；RAW 的 sidecar 不改原文件，直接哈希原文件）
- 是否已打标，以图片里的 `ai/` 前缀标签 **且** `ai:taggedAt` 为准
- 索引与 XMP 冲突时以 XMP 为准，并反向修正索引

## 状态记录

索引是本地 SQLite 文件，默认位置 `~/.ai_photo_tagger/index.sqlite3`。
可通过配置 `index_db` 或环境变量 `AITAG_INDEX_DB` 改到别处。

记录字段：`media_id`（主键）、`path`、`aliases`（副本列表）、`status`、
`size`、`mtime`、`tagged_at`、`model`、`prompt_version`、`attempts`、
`last_error`、`batch_id`、`updated_at`。

| 状态 | 含义 | 下次是否自动选中 |
|---|---|---|
| `untagged` | XMP 中无 AI 标签 | 是 |
| `tagged` | XMP 中有 `ai/` 标签 + `ai:taggedAt` | 否 |
| `failed` | 调用或回写失败 | 是（第一期无冷却，第二期再加） |
| `skipped` | 用户显式排除 | 否 |
| `claimed` / `api_ok_xmp_failed` | 预留给第二期的租约与回写重试 | 否 |

只有 XMP 回写成功的图片才记为 `tagged`。回写失败时推理结果仍保留在任务汇总 JSON 里，
但状态记为 `failed`，下次会重新纳入。

## 使用流程

### 日常打标

```bash
# 1. 先看会处理哪些、跳过哪些（不联网、不花钱）
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --dry-run

# 2. 确认后真跑
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r
```

输出里的跳过统计按原因分类：已打标、重复副本、上次失败等。

### 需要重打时

```bash
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --include-tagged --dry-run
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --include-tagged
```

重打仍遵守幂等规则：旧 AI 标签会被整体替换，人工标签保留。

### 查看覆盖情况

```bash
python3 -m ai_tag.cli status                      # 整个索引的分布
python3 -m ai_tag.cli status --dir ~/Pictures -r  # 某目录的候选与跳过明细
```

### 索引丢失 / 换机器 / 换索引位置

```bash
python3 -m ai_tag.cli reindex --dir ~/Pictures -r
python3 -m ai_tag.cli status --dir ~/Pictures -r
```

`reindex` 逐张读 XMP 重建缓存，**不修改图片**。如果索引目录只读或磁盘满，
`Index` 会自动降级为不可用：此时仍逐张读 XMP 判定，结果准确，只是没有缓存加速。

## 必要配置

一般不需要额外配置，默认写到用户主目录。要改位置时二选一：

| 方式 | 示例 | 优先级 |
|---|---|---|
| 环境变量 | `export AITAG_INDEX_DB=/path/to/index.sqlite3` | 高 |
| `config.json` | `"index_db": "/path/to/index.sqlite3"` | 低 |

留空字符串表示用默认位置。多个机器各用各的本地索引即可，跨机器一致性由
随照片走的 XMP 保证。

## 验证方式

```bash
# 1. 命令与索引可用性
python3 -m ai_tag.cli doctor          # 看「去重索引」段的位置与状态

# 2. 判定是否正确（纯逻辑，单元测试）
python3 -m pytest tests/ -q           # 含 media_id 稳定性、XMP 权威判定、
                                      # 索引冲突修正、重复导入去重等用例

# 3. 手工端到端：造一张已打标图 + 一张同内容副本
python3 -m ai_tag.cli status --dir /tmp/testpic -r
python3 -m ai_tag.cli tag --model M --dir /tmp/testpic -r --dry-run
```

预期：已打标图被跳过，副本被归并为「重复副本」，只有未打标且内容唯一的图进入批次。

## 已知边界（第一期未覆盖）

以下属于设计方案的第二期，当前版本**尚未实现**，使用前请知悉：

1. **并发选择**：两个进程同时扫同一目录，仍可能都选中同一张图。第二期会加 SQLite 租约与原子抢占。
2. **别名副本的 XMP 同步**：重复副本只在索引里记为 alias，不会自动写入 XMP。若代表图被删除，该副本会成为新的候选。
3. **失败冷却与重试上限**：失败图片每次都会被重新纳入，第二期再加冷却时间与最大尝试次数。
4. **规则版本变更**：`prompt_version` 字段会记录，但当前不会据此自动重打。
5. **推理成功但回写失败**：状态记为 `failed`，下次会重新调用模型；第二期会加结果缓存，只重试回写。
6. **远程图索引丢失**：`reindex` 目前只支持本地目录，NAS 图需先下载到本地再重建。

这些都不影响第一期的核心收益（默认排除已打标、内容判重），但涉及严格的成本兜底时，
建议等第二期完成或人工确认。
