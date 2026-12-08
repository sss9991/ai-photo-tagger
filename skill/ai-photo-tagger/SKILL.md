---
name: ai-photo-tagger
display_name: "AI 照片打标"
display_name_en: "AI Photo Tagger"
description: "用视觉大模型批量给照片打标签，并把标签写回照片的 XMP 元数据（Lightroom / Adobe Bridge / digiKam 可读）。当用户要求「给照片打标签」「批量加关键词」「按内容整理照片」「给图片写描述」「给 NAS 上的照片打标」或提到 XMP / dc:subject / 相册自动分类时使用。"
description_zh: "用视觉大模型批量给照片打标签，并把关键词、描述和溯源信息写回照片的 XMP（Lightroom / Bridge / digiKam 可读）"
description_en: "Batch tag photos with vision LLMs and write the tags back into XMP metadata readable by Lightroom, Bridge and digiKam."
category: "media"
author: "Schumi"
version: "1.5.3"
---

# AI 照片打标

调用视觉大模型识别照片内容，生成中文关键词和一句话描述，**写回照片文件本身的 XMP 元数据**，而不是存在某个数据库里。

## 何时用

用户表达这类意图时：

- 「帮我给这个文件夹的照片打标签 / 加关键词」
- 「按内容整理一下这些照片」
- 「给每张图写个描述」
- 「NAS 上那个相册能自动分类吗」
- 「照片的 XMP 关键词能自动填吗」

## 何时不要用

- 用户只想**看**照片内容 → 直接用视觉能力回答，不用打标
- 用户想重命名/移动/删除文件 → 这是文件管理，不是打标
- 用户想按标签**搜索**已有照片 → 用 exiftool 或照片库检索
- 用户只提供了一两张图且只是问「这是什么」→ 不需要写 XMP

## 前置条件

需要两样东西，**缺一不可**，缺了先问用户要，不要自己猜：

1. **模型网关**：任何 OpenAI 兼容 `/chat/completions` 的视觉模型
   - 需要：`endpoint`（要带 `/v1`）、`model` 名、`api_key`
2. **要处理的照片位置**：本地目录，或 NAS 的 SMB 信息
   - NAS 需要：`host`、`user`、`password`、`share`

**绝不要**把密钥、密码硬编码进命令或文件后提交。用环境变量：

```bash
export AITAG_API_KEY="..."
export AITAG_NAS_PASSWORD="..."
```

## 安装

本 skill **已内置 `ai_tag/` 包，解压即用**，不需要额外配置包路径。

```bash
# 定位本 skill 的脚本目录（安装后通常在 ~/.claude/skills/ai-photo-tagger/）
SKILL_DIR=~/.claude/skills/ai-photo-tagger

# 唯一必需依赖：上传前缩放图片（v1.1.0 起必需）
# 装到「当前这个 python3」里，多环境时用 python3 -m pip 更稳
python3 -m pip install pillow

# 如果要直连 NAS，再加 SMB 支持
python3 -m pip install smbprotocol pysmb
```

装完先确认版本，再跑自检：

```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" --version   # 应输出 ai_tag 1.1.1
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" doctor
```

`doctor` 检查依赖、配置命中位置、模型密钥状态、尺寸处理三条路径与回写目标。

> 缺依赖时 `tag` 会在扫描后立即停下并给出安装命令，不会对每张图各报一次错。
> `No module named 'PIL'` 就是缺 `pillow`。

脚本入口 `scripts/ai_tag_cli.py` 会自动定位 `ai_tag` 包，查找顺序：

1. skill 根目录下的 `ai_tag/`（随包分发，默认命中）
2. skill 下旧版 `vendor/ai_tag/`（兼容早期安装形态）
3. 环境变量 `AI_TAG_HOME` 指向的目录（覆盖用，便于开发调试）
4. 当前目录及各级父目录下的 `ai_tag/`
5. skill 目录及各级父目录下的 `ai_tag/`

## 工作流

### 第一步：确认配置能被读到

```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" models
```

看输出里的 `key=✓` 还是 `key=✗`。如果是 `✗`，说明缺 key，先让用户提供。

如果没有任何模型输出，说明没配置。让用户提供网关信息后，写进配置文件：

```bash
mkdir -p ~/.ai_photo_tagger
cat > ~/.ai_photo_tagger/config.json <<'EOF'
{
  "models": {
    "vision": {
      "endpoint": "https://网关地址/v1",
      "model": "模型名",
      "vision": true
    }
  }
}
EOF
```

脚本会按这个顺序找配置：`$AITAG_CONFIG` → `./ai_tag/config.json` → `~/.ai_photo_tagger/config.json`。

### 第二步：干跑，确认要处理哪些文件

**必须做这一步。** 直接真跑可能对几千张照片产生大量 API 费用。

```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" tag \
  --model vision \
  --dir ~/Pictures/wedding \
  --recursive \
  --dry-run
```

输出会列出所有将被处理的文件，以及跳过统计。**把张数和文件列表摘要给用户看，让他确认后再继续。**

**已打标的图片默认自动排除**，同内容副本也会归并——这是为了避免重复扣费。
判定以图片里的 XMP 为准，本地 SQLite 索引只是缓存。输出类似：

```
共 5 张候选：待打标 3 张，跳过 2 张；归并重复副本 1 张
    跳过 1 张：已打标
    跳过 1 张：重复副本
    需要重打时加 --include-tagged
```

用户要求修正标签或换模型重打时，才加 `--include-tagged`：
```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" tag --model vision --dir ... -r --include-tagged --dry-run
```

**默认只扫 JPG/JPEG**（`.jpg` `.jpeg`，大小写不敏感），相机源文件默认排除。
如果用户目录里有 ARW/NEF/CR2 等 RAW 且希望一并处理，必须显式加 `--include-raw`：

```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" tag \
  --model vision --dir ~/Pictures/wedding --recursive --include-raw --dry-run
```

`--include-raw` 只追加 RAW，不会把 PNG/TIFF/HEIC 也拉进来。若用户**只想处理相机源文件**、
跳过 JPG/JPEG，用 `--raw-only`（与 `--include-raw` 互斥）：

```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" tag \
  --model vision --dir ~/Pictures/wedding --recursive --raw-only --dry-run
```

扫描后若打印「已排除 N 个相机源文件」，要先问用户是否需要纳入，再决定是否真跑。

**RAW 复用同名 JPG**：处理 ARW 等源文件时，程序会先查同目录同名 JPG/JPEG。
若该 JPG 已打标且结果有效，直接用它的标签、描述与模型溯源写入 RAW，**不调用模型**；
未找到 / 未打标 / 半成品 / 空结果时才回退网络打标。同批次内 JPG 也会先于 RAW 处理。
这能省下大量重复费用，遇到「同目录同时有 JPG 和 ARW」时应主动说明这一点。

**NAS 远程 RAW 也支持复用**（v1.5.3 起）：在远程同目录找同名 JPG，命中就**只下载那张 JPG**，
不下载 30-50MB 的 RAW。JPG 已打标则 0 次模型调用；未打标则用这张 JPG 打一次标。
**任何情况下都只上传 `.xmp`**，不会上传或覆盖 NAS 上的 RAW / JPG 原文件——
用户如果担心「打标会不会动我的原片」，可以直接说明这一点。

**同名 JPG 与 RAW 共用 `.xmp`**：`DSC001.JPG` 和 `DSC001.ARW` 的 sidecar 都是
`DSC001.xmp`。程序按「JPG 只读写内嵌、RAW 只读写 sidecar」隔离，因此：
给 JPG 打标**不会**覆盖 RAW 的标签；RAW 的字节与修改时间**不会**被打标改动。
如果用户反馈「RAW 没生成 .xmp」，先看输出里的「跳过 N 张：已打标」——
该 RAW 可能已被判为已打标，加 `--include-tagged` 可强制重打。

如果张数特别大（比如 > 500），主动提醒费用并建议先小范围试：

```bash
# 建议先挑一个子目录试
--dir ~/Pictures/wedding/selected
```

### 第三步：正式打标

```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" tag \
  --model vision \
  --dir ~/Pictures/wedding \
  --recursive
```

执行时输出实时进度：

```
  ██████████░░░░░░░░░░░░  45.0%  已完成 9/20  成功 8  失败 1  剩余 11  已用 0:42  预计剩余 0:51
```

命令可能跑很久（每张几秒到几十秒）。**用后台运行**，不要阻塞在那里：

```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" tag --model vision --dir ... -r > /tmp/tag.log 2>&1 &
```

然后周期性读日志给用户报进度。不要频繁刷屏报进度，等到完成或用户问起时再汇总。

### 第四步：汇报结果

从汇总 JSON 里读结果：

```bash
cat output/task_*_summary.json | python3 -c "
import json,sys
d = json.load(sys.stdin)
print(f\"共 {d['total']} 张，成功 {d['succeeded']}，失败 {d['failed']}\")
for r in d['results'][:5]:
    print(' ', r['image_path'].split('/')[-1], '→', ', '.join(r['tags']))
"
```

汇报时要说清三件事：

1. **处理了多少张**，成功多少、失败多少
2. **标签写到了哪里**（JPEG 内嵌 / PNG 内嵌 / RAW sidecar）
3. **失败的是哪些、为什么**（如果有失败）

## NAS 照片

先测连通，再打标：

```bash
# 1. 测连通与读写权限
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" nas-test --remote-dir "" --share photo

# 2. 干跑看范围
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" tag --model vision \
  --remote photos/2026 --recursive --dry-run

# 3. 正式跑
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" tag --model vision \
  --remote photos/2026 --recursive
```

**NAS 上打标会自动上传覆盖原图。** 虽然上传是原子的（先写临时文件再替换），但这是不可逆操作——先确认用户知道这一点，并且有备份。

## 常用参数

| 参数 | 作用 |
|---|---|
| `--dir PATH` | 本地目录 |
| `--remote PATH` | NAS 目录，相对共享根；`""` 表示根 |
| `-r`, `--recursive` | 递归所有子目录 |
| `--dry-run` | 只列文件，不调模型、不写盘，并打印跳过统计 |
| `--include-tagged` | 把已打标图片也纳入（默认排除）；仅用于修正标签或换模型重打 |
| `--include-raw` | 把相机源文件也纳入（默认只扫 JPG/JPEG）；与 `--raw-only` 互斥 |
| `--raw-only` | 只处理相机源文件，跳过 JPG/JPEG；与 `--include-raw` 互斥 |
| `--no-writeback` | 只打标不写 XMP（只出汇总 JSON） |
| `--overwrite-desc` | 用 AI 描述覆盖已有描述（默认只在为空时写） |
| `--model NAME` | 用哪个已配置的模型 |
| `--max-size N` | 上传前缩略图长边上限，默认取配置（1536） |
| `--max-size original` | 原尺寸上传，不缩放 |

### 去重与状态维护

默认排除已打标图片和重复副本，身份用「剥离 XMP 后的内容哈希」，
所以回写不会让同一张图变成新图。XMP 是事实源，索引冲突时以 XMP 为准。

```bash
# 查看覆盖情况
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" status --dir ~/Pictures -r

# 索引丢失/换机器后从 XMP 重建（不改图片）
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" reindex --dir ~/Pictures -r

# doctor 里也有「去重索引」段，确认索引位置与状态
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" doctor
```

索引默认在 `~/.ai_photo_tagger/index.sqlite3`，可用 `AITAG_INDEX_DB` 或配置里的
`index_db` 改位置。索引只读时会自动降级为逐张读 XMP，判定仍准确。
**并发选择、失败冷却、别名副本的 XMP 同步尚未实现**（属第二期），
如用户要求严格的成本兜底，先说明这个边界。细节见 `references/dedup-and-state.md`。

### 上传尺寸与成本

图片默认会先缩到长边 1536 再送给模型——视觉模型按像素计费，12MP 的图
缩完像素数降到约 1/7，标签质量几乎无变化。

- 用户没提尺寸要求时**不要主动传 `--max-size`**，用默认值即可
- 用户明确关心成本/速度时，可以建议 `--max-size 1024`
- 用户要求原图精度（如识别细小文字）时才用 `--max-size original`

### 相机 RAW

**默认不扫描 RAW**——`tag` 只收 JPG/JPEG。要处理 ARW / NEF / CR2 等，
必须在命令里加 `--include-raw`。开启后程序会自动提取内嵌 JPEG 预览或解码。
**结果写同名 `.xmp` sidecar，原文件不改**。不要向用户承诺「标签写进了 ARW 文件本身」，
正确说法是「生成了与 ARW 同名的 .xmp 文件，Lightroom/Bridge 会自动读取」。

## 打标结果长什么样

写进照片 XMP 的内容：

| 字段 | 内容 |
|---|---|
| `dc:subject` | `ai/婚礼`、`ai/逆光`…（带 `ai/` 前缀，与人工标签隔离） |
| `dc:description` | 一句话描述 |
| `ai:model` / `ai:modelDisplay` / `ai:taggedAt` | 模型与时间溯源 |

**`ai/` 前缀的意义**：重复打标不会累积，也不会删掉用户手工打的关键词。

## 各格式的写入位置

这是用户最容易困惑的地方，主动说明：

| 格式 | 位置 | 会不会出现 `.xmp` 文件 |
|---|---|---|
| JPEG | 内嵌 APP1 | 一般没有；原本就有 sidecar 时两处同步 |
| PNG | 内嵌 iTXt | **不会，这是正常的**（Adobe 对 PNG 只读内嵌） |
| RAW（ARW/NEF/CR2…） | 同名 `.xmp` sidecar | 会，原文件不动 |
| HEIC/TIFF/WebP | 同名 `.xmp` sidecar | 会 |

用户问「为什么 PNG 没有 .xmp」时，直接告诉他这是 Adobe 的读取规则决定的，不是故障。

## 验证结果

最可靠的方式是 exiftool，不看程序自己的说法：

```bash
exiftool -XMP-dc:Subject -XMP-ai:model photo.jpg
```

## 出错怎么办

| 现象 | 处理 |
|---|---|
| `ConfigError: 未知模型` | `--model` 的名字与配置里的 key 不一致，先跑 `models` 看有哪些 |
| `未配置 api_key` | 设 `AITAG_API_KEY` 环境变量 |
| 404 / Invalid URL | `endpoint` 少了 `/v1` |
| 401 | key 不对，或网关需要额外鉴权头 |
| `No route to host` (NAS) | 先 `ping` 和 `nc -vz host 445` 确认端口通；程序会自动降级 SMB1 重试 |
| 模型返回非 JSON | 看报错附带的原始返回；可换低温度模型 |
| 大部分失败 | 大概率是钥匙/网关问题，先跑单张验证 |
| `status` 显示已打标但 `tag` 仍选中 | XMP 里只有标签没有 `ai:taggedAt`（半成品），按未打标处理；检查回写是否完整 |
| 索引位置不对 | 查 `AITAG_INDEX_DB` 与配置 `index_db`，`doctor` 会打印实际位置 |
| 换了机器索引全空 | 正常，索引是本地缓存；跑 `reindex --dir ... -r` 从 XMP 重建 |

详细的排查见 skill 目录下的 `references/troubleshooting.md`。

## 费用提醒

打标是**逐张调模型**，每张都是一次完整的图片请求。用户如果没有概念，主动给出量级：

- 100 张：几分钟，费用通常几毛到几块（取决于模型单价）
- 1000 张：半小时到几小时，费用按单价线性增长
- 10000 张：建议分批，先抽 50 张验证标签质量再全量

**不要自作主张对用户没提过的目录跑全量。**
