# Agent 调用参考

给 agent 看的快速索引。人类读者请看仓库根的 `docs/`。

## 决策树

```
用户想处理照片
    │
    ├─ 只是问"这是什么" ──────────► 直接用视觉能力回答，别打标
    ├─ 想重命名/移动/删除 ────────► 文件管理，不是本 skill
    ├─ 想按标签搜索 ─────────────► exiftool / 照片库检索
    │
    └─ 想给照片加标签/关键词/描述
           │
           ├─ 有模型网关配置吗？
           │      ├─ 没有 ──► 向用户索取 endpoint / model / api_key
           │      └─ 有 ────► scripts/ai_tag_cli.py models 验证 key=✓
           │
           ├─ 照片在哪？
           │      ├─ 本地 ──► --dir PATH
           │      └─ NAS ──► 需要 host/user/password/share
           │                  先 nas-test 验证连通
           │
           ├─ 先 --dry-run 看张数 ──► 报给用户确认
           │
           └─ 正式跑（后台）──► 读 summary JSON 汇报
```

## 命令模板

```bash
SKILL_DIR=~/.claude/skills/ai-photo-tagger
CLI="python3 $SKILL_DIR/scripts/ai_tag_cli.py"

# 验证配置
$CLI models

# NAS 连通性
$CLI nas-test --remote-dir "" --share <共享名>

# 干跑（必做）
$CLI tag --model <模型key> --dir <路径> --recursive --dry-run

# 正式跑（后台）
$CLI tag --model <模型key> --dir <路径> --recursive > /tmp/tag.log 2>&1 &

# 看结果
cat output/task_*_summary.json
```

## 输出格式（给 agent 解析用）

`summary.json` 结构：

```json
{
  "task_id": "875340c042ae",
  "model_id": "vision",
  "total": 3,
  "succeeded": 3,
  "failed": 0,
  "results": [
    {
      "image_path": "/path/a.jpg",
      "tags": ["婚礼", "户外"],          // 注意：不带 ai/ 前缀
      "description": "草坪上的户外婚礼",
      "model_id": "vision",
      "model_display": "My Model",
      "tagged_at": "2026-12-05T15:00:03+08:00",
      "writeback": "ok",                 // ok | error | 缺失（未回写）
      "writeback_targets": ["JPEG 内嵌 XMP"],
      "uploaded": false
    }
  ],
  "failures": [
    { "index": 3, "local": "/path/b.jpg", "error": "..." }
  ]
}
```

解析建议：

```bash
python3 -c "
import json, glob
d = json.load(open(sorted(glob.glob('output/task_*_summary.json'))[-1]))
print(f\"共 {d['total']} 张：成功 {d['succeeded']}，失败 {d['failed']}\")
"
```

## 退出码

| 码 | 含义 | agent 该做什么 |
|---|---|---|
| 0 | 全部成功 | 汇报成功 |
| 1 | 有失败 | 读 failures 汇报具体哪些、为什么 |
| 2 | 参数/配置错误 | 看 stderr，多半是配置问题，向用户澄清 |
| 130 | 被中断 | 汇报已完成的部分 |

## 必须遵守的几条

1. **永远先 `--dry-run`**。直接全量跑会产生不可预期的模型费用。
2. **不猜密钥**。缺配置就向用户要，不要填占位符假装能跑。
3. **不在命令里明文写密码**。用环境变量。
4. **NAS 覆盖前提醒用户**。上传是原子的，但仍是对原图的修改。
5. **PNG 没有 .xmp 不是故障**。用户问起要解释清楚，不要说"我去修"。
6. **不要自作主张扩大范围**。用户说「这个文件夹」，就只处理这个文件夹。

## 各格式写入位置速查

| 扩展名 | 写哪里 | 会有 .xmp 文件吗 |
|---|---|---|
| `.jpg` `.jpeg` | 内嵌 APP1 | 一般没有 |
| `.png` | 内嵌 iTXt | **不会（正常）** |
| `.arw` `.nef` `.cr2` `.cr3` `.dng` | sidecar | 会 |
| `.heic` `.tif` `.tiff` `.webp` | sidecar | 会 |

## 扫描时会选中的扩展名

默认只有 JPG/JPEG（大小写不敏感）：

```
.jpg .JPG .jpeg .JPEG
```

加 `--include-raw` 后额外选中相机源文件：

```
.arw .sr2 .cr2 .cr3 .nef .nrw .raf .orf .rw2 .pef .dng .3fr .iiq .rwl .x3f
```

加 `--raw-only` 则**只选**上面这些相机源文件，跳过 JPG/JPEG（与 `--include-raw` 互斥）。

其余位图（`.png` `.tif` `.tiff` `.heic` `.webp`）程序能处理，但**不默认扫描**；
需要时先转成 JPG。上面的回写表与扫描白名单是两件事。

递归时自动跳过：

- 隐藏目录与文件（含 macOS `._xxx.jpg`）
- `@eaDir` `#recycle` `.@__thumb` `$RECYCLE.BIN` `.thumbnails` 等系统目录

## 提示用户的话术要点

跑完后要说清：

1. **多少张成功、多少失败** —— 说数字，不要只说"完成了"
2. **标签写到哪里** —— "已写进 JPEG 内嵌 XMP，Lightroom 里重新读取元数据就能看到"
3. **失败的怎么办** —— 列出文件与原因，给补救建议
4. **费用量级** —— 如果张数多，主动说明

不要说的：

- "标签已保存到数据库"（没有数据库，是写进照片）
- "PNG 打标失败，没有生成 xmp"（PNG 本来就不生成 xmp）
