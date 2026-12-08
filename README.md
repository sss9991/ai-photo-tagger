# ai-photo-tagger

**用视觉大模型批量给照片打标签，并把结果写回照片本身的 XMP 元数据。**

标签不是躺在某个数据库里，而是**写进照片文件**——Lightroom、Adobe Bridge、digiKam、macOS 预览都能直接读到。换台电脑、换个软件，标签跟着照片走。

```
任何 OpenAI 兼容的视觉模型  ──┐
                              ├─→  标签 + 描述 + 溯源信息  ──→  照片 XMP
本地目录 / NAS(SMB) 上的照片 ──┘
```

## 为什么做这个

现有方案各有各的堵点：

| 方案 | 问题 |
|---|---|
| 手动打标签 | 一万张照片打不动 |
| 各家相册 App 的 AI | 标签锁在厂商云里，导出就没了 |
| 通用打标脚本 | 结果是个 JSON，跟照片本体脱节，Lightroom 读不到 |

这个项目的取舍是：**AI 标签必须落进照片的 XMP**，并且加 `ai/` 前缀与人工标签隔离，同时记录**哪个模型、什么时候**打的，方便以后换模型重打时甄别。

## 特性

- **写回照片本身**：JPEG 写内嵌 APP1，PNG 写内嵌 iTXt，RAW 只写同名 `.xmp` sidecar（原文件一字节不动）
- **同名 JPG / RAW 互不干扰**：两者的 sidecar 是同一个文件，JPG 只写内嵌、只读内嵌，
  不会覆盖 RAW 的标签，RAW 的修改时间也保持不变
- **不污染人工标签**：AI 标签统一加 `ai/` 前缀，重跑幂等，不会重复累积
- **可溯源**：XMP 里记录 `ai:model` / `ai:modelDisplay` / `ai:taggedAt`
- **模型无关**：任何 OpenAI 兼容 `/chat/completions` 的视觉模型都能接，换个 `endpoint` 就行
- **NAS 直连**：SMB2/3 与 SMB1 双协议栈自动降级，老旧 NAS 也能用
- **NAS 写入原子化**：先写临时文件再原子替换，断网不会损坏原图；RAW 只回传 `.xmp`，不覆盖原图
- **递归扫描**：一条命令扫完整棵目录树，自动跳过 `@eaDir`、`#recycle` 等系统垃圾目录
- **默认只打标 JPG/JPEG**：`.jpg` `.jpeg` 大小写不敏感，相机源文件默认排除；
  需要时用 `--include-raw` 显式纳入、或用 `--raw-only` 只处理相机源文件（本地与 NAS 一致）
- **RAW 复用同名 JPG**：处理 ARW 等源文件前先查同目录同名 JPG，已打标则复用其标签、不调模型；
  **本地与 NAS 都生效**——NAS 上命中时只下载那张 JPG，不传 RAW
- **失败自动重试**：任何非 HTTP 200 响应都视为失败并自动重试，默认额外再试 2 次（配置 `max_retries`）
- **自动排除已打标图片**：`media_id` 内容判重 + XMP 权威判定，重复导入不重复扣费
- **本地状态索引**：SQLite 缓存打标状态，`status` / `reindex` 可查看与重建
- **实时进度**：总数 / 百分比 / 已完成 / 成功 / 失败 / 剩余 / 预计剩余，同一行刷新
- **依赖极简**：核心只需 `pillow`（上传前缩放）；SMB 支持是可选的，HTTP 走标准库

## 安装

```bash
git clone https://github.com/<你的用户名>/ai-photo-tagger.git
cd ai-photo-tagger

# 核心（给本地照片打标签够用）：上传前缩放依赖 Pillow
python3 -m pip install pillow

# 如果要直连 NAS，再装 SMB 支持
python3 -m pip install smbprotocol pysmb

# 可选：相机 RAW 找不到内嵌预览时的完整解码兜底
python3 -m pip install rawpy
```

或用 pip 装：

```bash
pip install -e .          # 核心
pip install -e ".[nas]"   # 含 NAS 支持
```

要求 Python 3.8+。

## 快速开始

### 1. 配置

```bash
cp ai_tag/config.example.json ai_tag/config.json
```

编辑 `ai_tag/config.json`，填模型网关：

```json
{
  "models": {
    "my-vision-model": {
      "endpoint": "https://your-gateway.example.com/v1",
      "model": "your-model-name",
      "api_key": "",
      "vision": true
    }
  }
}
```

> `api_key` 建议留空，改用环境变量 `AITAG_API_KEY`，避免密钥落盘。
> 完整配置说明见 [docs/configuration.md](docs/configuration.md)。

### 2. 先干跑看看会处理哪些文件

```bash
python3 -m ai_tag.cli tag --model my-vision-model --dir ~/Pictures/wedding --recursive --dry-run
```

`--dry-run` 只列文件、不调模型、不花钱，并打印跳过统计：

```
共 5 张候选：待打标 3 张，跳过 2 张；归并重复副本 1 张
    跳过 1 张：已打标
    跳过 1 张：重复副本
```

已打标的图片和同内容副本默认不进入批次；要重打加 `--include-tagged`。
维护流程见 [docs/dedup-and-state.md](docs/dedup-and-state.md)。

### 3. 正式打标

```bash
python3 -m ai_tag.cli tag --model my-vision-model --dir ~/Pictures/wedding --recursive
```

```
扫描本地目录 /Users/me/Pictures/wedding —— 递归扫描（含所有子目录）
共 3 张待打标，模型 my-vision-model
  ███████░░░░░░░░░░░░░░░  33.3%  已完成 1/3  成功 1  失败 0  剩余 2  已用 0:02  预计剩余 0:04
  ██████████████░░░░░░░░  66.7%  已完成 2/3  成功 2  失败 0  剩余 1  已用 0:05  预计剩余 0:02
  ██████████████████████ 100.0%  已完成 3/3  成功 3  失败 0  剩余 0  已用 0:09
完成：共 3 张，成功 3，失败 0
  ✓ /Users/me/Pictures/wedding/DSC01120.jpg  标签=['ai/婚礼', 'ai/户外', 'ai/逆光']  已回写 JPEG 内嵌 XMP
  ✓ /Users/me/Pictures/wedding/DSC01121.jpg  标签=['ai/合影', 'ai/草坪']  已回写 JPEG 内嵌 XMP
汇总：output/task_875340c042ae_summary.json
```

### 4. 在 Lightroom / Bridge 里验证

导入照片、打开「关键词」面板，能看到 `ai/` 前缀的标签。

## 常用命令

```bash
# 列出已配置模型（脱敏，不显示 key）
python3 -m ai_tag.cli models

# 测试 NAS 连通性 + 读写探针
python3 -m ai_tag.cli nas-test --remote-dir "photos" --write-test

# 只扫这一层（不递归）
python3 -m ai_tag.cli tag --model M --dir ~/Pictures

# 递归扫所有子目录
python3 -m ai_tag.cli tag --model M --dir ~/Pictures --recursive

# NAS 目录（单层 / 递归）
python3 -m ai_tag.cli tag --model M --remote photos/2026
python3 -m ai_tag.cli tag --model M --remote photos/2026 -r

# 只打标不回写 XMP（先评估效果）
python3 -m ai_tag.cli tag --model M --dir ~/Pictures --no-writeback

# 用 AI 描述覆盖已有描述（默认只在描述为空时写）
python3 -m ai_tag.cli tag --model M --dir ~/Pictures --overwrite-desc

# 上传尺寸：默认缩到长边 1536，成本更低
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --max-size 1024

# 原尺寸上传（不缩放）
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --max-size original
```

完整参数见 [docs/cli-reference.md](docs/cli-reference.md)；按用途分类的命令速查见 [docs/command-reference.md](docs/command-reference.md)。

### 成本控制：上传前压成缩略图

视觉模型按像素计费。默认会把图片缩到**长边 1536** 再上传，12MP 的图
像素数降到约 1/7，标签质量几乎无损。

```bash
# 先干跑，看清每张将上传多大
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --dry-run
#   上传尺寸：缩略图，长边 ≤ 1536px
#   - .../big.jpg  →  缩略图 1536×1152（源 4000×3000），10,897 字节
```

**默认只扫描 JPG/JPEG**（`.jpg` `.jpeg`，大小写不敏感）。相机源文件默认跳过，
扫描后会提示 `已排除 N 个相机源文件…`；要连它们一起打标，加 `--include-raw`：

```bash
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --include-raw --dry-run
#   - .../shot.ARW  →  RAW 内嵌预览 1536×1024（源 1600×1067），9,743 字节
```

**相机 RAW 也能直接打标**：程序会先从 ARW/NEF/CR2 里提取内嵌 JPEG 预览
（零依赖），找不到再用 rawpy 解码。打标结果写同名 `.xmp` sidecar，
**原文件一个字节都不改**。`--include-raw` 只追加 RAW，不会把 PNG/TIFF/HEIC 拉进来。

**只处理相机源文件**时加 `--raw-only`，会跳过 JPG/JPEG 等非 RAW（与 `--include-raw` 互斥）：

```bash
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --raw-only --dry-run
```

详见 [docs/upload-and-raw.md](docs/upload-and-raw.md) 与
[docs/cli-reference.md](docs/cli-reference.md)。

## 作为 AI Agent 的 Skill 使用

本仓库同时提供一个 Agent Skill，让 Claude Code / CodeBuddy 之类的智能体可以直接调用这套能力（"帮我给这个文件夹的照片打个标签"）。

安装：

```bash
cp -r skill/ai-photo-tagger ~/.claude/skills/     # 或你的 agent 的 skills 目录
```

详见 [skill/ai-photo-tagger/SKILL.md](skill/ai-photo-tagger/SKILL.md)。

## 作为 Python 库使用

```python
from ai_tag import create_task, run_task, ImageRef

task = create_task("my-vision-model", [
    ImageRef(local="/path/to/a.jpg"),
    ImageRef(remote="photos/2026/b.jpg"),      # NAS 上的照片
])

def on_progress(p):
    print(f"{p['done']}/{p['total']}  成功 {p['succeeded']}  失败 {p['failed']}")

run_task(task, progress_cb=on_progress)        # 默认自动回写 XMP

for r in task.results:
    print(r["tags"], r["model_id"], r["tagged_at"])
```

## XMP 里到底写了什么

| XMP 字段 | 内容 | 用途 |
|---|---|---|
| `dc:subject` | `ai/婚礼`、`ai/逆光` … | 关键词，带 `ai/` 前缀与人工标签隔离 |
| `dc:description` | 一句话画面描述 | 默认只在为空时写 |
| `ai:model` | 模型 id | 溯源 |
| `ai:modelDisplay` | 模型展示名 | 溯源 |
| `ai:taggedAt` | ISO 8601 时间 | 溯源 |
| `xmp:MetadataDate` | 回写时间 | 通知 Adobe 元数据已更新 |

各格式写在哪里：

| 格式 | 写入位置 | 说明 |
|---|---|---|
| JPEG | 内嵌 APP1 段 | 已有 sidecar 时两处同步写，避免分叉 |
| PNG | 内嵌 iTXt（`XML:com.adobe.xmp`） | Adobe 对 PNG 只读内嵌，不认 sidecar |
| RAW（ARW/NEF/CR2/CR3/DNG…） | 同名 `.xmp` sidecar | 原文件一个字节都不碰 |
| 其他（HEIC/TIFF/WebP） | 同名 `.xmp` sidecar | 同上 |

> 注意：**PNG 不会生成 `.xmp` 文件**，标签内嵌在 PNG 里——这是 Adobe 的读取规则决定的，不是 bug。

细节见 [docs/xmp-writeback.md](docs/xmp-writeback.md)。

## 架构

```
ai_tag/
├── config.py    配置加载：文件 + 环境变量，多来源合并，敏感信息不硬编码
├── dedup.py     去重：稳定 media_id、XMP 权威判定、SQLite 状态索引
├── imageprep.py 上传前处理：缩略图缩放、RAW 内嵌预览提取、透明通道铺底
├── models.py    模型客户端：OpenAI 兼容 /chat/completions，多模态 base64 输入
├── storage.py   NAS 访问：FileAccess 抽象 + SambaAccess（SMB2/3 + SMB1 自动降级）
├── tasks.py     批处理：任务状态机、并发、进度回调、结果汇总落盘
├── writeback.py 回写编排：标签 → XMP，远程图下载→回写→原子上传
├── xmp_tag.py   XMP 底层：三类格式的读写 + 回读校验 + 失败回滚
└── cli.py       命令行入口
```

分层原则：`tasks` 不关心存储细节，`storage` 不关心标签语义，`writeback` 只做编排。想加新协议或新格式，各自扩展对应的抽象类即可。

详见 [docs/architecture.md](docs/architecture.md)。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

108 项单元测试，不需要真实 API key 或 NAS 凭据（模型与存储层都用 mock）。

另有一个端到端验证脚本，起本地 mock 网关、解码服务端实际收到的图片并量尺寸：

```bash
python3 tools/verify_upload_size.py
```

它会验证三种上传模式（默认 1536 / 自定义 / 原尺寸）下服务端真实收到的像素，
并检查 RAW 打标后落地的是同名 `.xmp` 而非缩略图。

## 已知限制

- **一次只发一张图**：主流视觉模型对单次多图的分辨能力不稳，逐张调用结果更可靠，代价是请求数多。
- **多张图并行处理**：默认 `concurrency=5`，5 张图同时调模型。网关扛不住可调小，设 `1` 即串行。并发不改变 token 成本。
- **失败重试有上限**：任何非 200 都重试，默认额外再试 2 次（`max_retries`）。重试仍失败会记为明确失败记录，不做无限重试。
- **大图会拖慢速度**：base64 直接把原图传给模型，40MB 的 RAW 转出的 JPEG 会明显变慢。建议对 RAW 先导出一份 JPEG 用于打标。
- **HEIC 内嵌写入未实现**：目前走 sidecar。原因是 HEIC 容器结构复杂，写坏了整张图就废了。

## 贡献

欢迎 issue 和 PR，见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 许可

[MIT](LICENSE)

## 致谢

- XMP 读写实现参考了 Adobe XMP Specification
- SMB 支持基于 [smbprotocol](https://github.com/jborean93/smbprotocol) 与 [pysmb](https://mikemakara.com/pysmb/)
