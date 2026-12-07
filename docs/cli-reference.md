# CLI 参考

两种运行方式等价：

```bash
python3 -m ai_tag.cli <子命令> [参数]     # 在仓库根目录运行
python3 ai_tag/cli.py <子命令> [参数]     # 直接运行文件也可以
```

安装为包之后还可以用 `ai-tag <子命令>`。

## 子命令

| 子命令 | 作用 |
|---|---|
| `models` | 列出已配置的模型 |
| `nas-test` | 测试 NAS 连通与读写 |
| `tag` | 批量打标签 |
| `doctor` | 环境自检：依赖 / 配置 / 尺寸处理 / 回写目标 |

---

## `doctor`

跑不起来时先跑这个，一次看清全部环境问题。

```bash
python3 -m ai_tag.cli doctor
```

输出五段：

| 段 | 内容 |
|---|---|
| 运行环境 | Python 版本、解释器绝对路径、操作系统与架构 |
| 依赖 | `pillow`（必需）、`rawpy`（可选）、`smbprotocol` / `pysmb`（NAS） |
| 配置 | 实际生效的配置文件 + 全部候选位置（标出「使用中」） |
| 模型 | 每个模型的 `endpoint` / `model` / 密钥是否就绪（不打印密钥本身） |
| 功能自检 | 现场造一张 4000×3000 的图，真跑三种尺寸路径，并打印回写目标 |

功能自检是**真解码**，不是读配置：会实际生成缩略图、实际提取 RAW 内嵌预览，
跑通说明链路可用。回写目标那几行同时验证了 RAW 的 sidecar 语义
（`shot.ARW → shot.xmp`，原文件不在列表里）。

退出码：全部通过 `0`，有不通过项 `1`。

> 多 Python 环境（系统 python3 / Homebrew / pyenv）下 `pip install pillow` 常装到
> 另一个解释器。`doctor` 会打印当前解释器的绝对路径，缺依赖时的修复命令也用的是
> 这个路径，照抄即可。

---

## `models`

```bash
python3 -m ai_tag.cli models
```

输出：

```
my-vision-model        My Vision Model      vision=True key=✓
    endpoint=https://your-gateway.example.com/v1
```

`key=✓` 表示 key 已配置（不显示内容），`key=✗` 表示缺 key。

---

## `nas-test`

```bash
python3 -m ai_tag.cli nas-test --remote-dir "photos" --write-test
```

| 参数 | 说明 |
|---|---|
| `--remote-dir` | 要列举的远程目录，相对 share 根；留空表示根目录 |
| `--share` | 临时覆盖配置里的共享名，便于一次测多个共享 |
| `--write-test` | 写一个探针文件再读回校验 |
| `--local-probe` | 探针文件的本地路径，默认 `/tmp/ai_tag_probe.txt` |

先跑这个，确认凭据和协议栈没问题，再动真照片。

---

## `tag`

```bash
python3 -m ai_tag.cli tag --model M --dir ~/Pictures --recursive
```

### 必填

| 参数 | 说明 |
|---|---|
| `--model` | 使用哪个模型，取值是配置里 `models` 的 key |

### 图片来源（`--dir` 与 `--remote` 至少给一个，可同时给）

| 参数 | 说明 |
|---|---|
| `--dir` | 本地目录 |
| `--remote` | NAS 远程目录，相对 share 根；`--remote ""` 表示共享根目录 |

### 行为开关

| 参数 | 说明 |
|---|---|
| `-r`, `--recursive` | 递归扫描所有子目录。不加时只处理指定目录这一层 |
| `--include-raw` | 把相机源文件（RAW）也纳入打标范围；默认只扫 JPG/JPEG，源文件一律跳过 |
| `--dry-run` | 只列出将要处理的文件，不调模型、不写 XMP |
| `--no-writeback` | 只打标签生成汇总 JSON，不回写照片 |
| `--overwrite-desc` | 用 AI 描述覆盖已有描述（默认只在描述为空时写） |

### 默认扫描范围：只打标 JPG/JPEG

目录扫描（本地 `--dir` 与 NAS `--remote` 一致）默认**只收 JPG/JPEG**，扩展名大小写不敏感：
`.jpg`、`.JPG`、`.jpeg`、`.JPEG` 都会处理。以下文件默认一律跳过：

- **相机源文件**：ARW / SR2 / NEF / CR2 / CR3 / RAF / ORF / RW2 / DNG 等全部 RAW 格式
- **其他位图**：PNG / TIFF / HEIC / WebP 等
- 隐藏文件与 AppleDouble（`._xxx.jpg`）

```bash
# 默认：只处理 JPG/JPEG
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r

# 需要连相机源文件一起打标时，显式开启
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --include-raw
```

`--include-raw` 只是在 JPG/JPEG 的基础上**追加 RAW**，不会顺带把 PNG/TIFF/HEIC 拉进来。
跳过的 RAW 会在扫描后提示数量，例如：

```
已排除 12 个相机源文件（ARW/NEF/CR2…）；如需一起打标，加 --include-raw
```

如果目录里全是 RAW、一张 JPG 都没有，会明确提示加 `--include-raw`，而不是只说
「没有找到可打标签的图片」。

先不联网看会处理哪些文件：

```bash
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --dry-run
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --include-raw --dry-run
```

### 上传尺寸（`--max-size`）

视觉模型按像素计费，原图直传很贵。默认会先把图片缩到长边 1536 再上传。

| 写法 | 效果 |
|---|---|
| 不传 | 用配置文件里的 `max_edge`（缺省 1536） |
| `--max-size 1024` | 自定义长边上限 |
| `--max-size original` | 原尺寸，不缩放（`0`、`off` 等价） |

```bash
# 成本优先：缩到 1024
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --max-size 1024

# 细节优先：原图直传
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --max-size original
```

几条实际行为：

- **本来就够小的图不重编码**，直接原字节上传，避免画质二次损失
- **缩略图只在内存里**，不落地、不产生临时文件
- **RAW 无论哪种模式都会先解码**成 JPEG——模型读不了 ARW/NEF 这类容器。
  `--max-size original` 对 RAW 的含义是「不缩放」，不是「上传原始字节」
- `--dry-run` 会逐张打印将要上传的尺寸和字节数，先看一眼再跑

> 参考量级：4000×3000（12MP）的 JPEG 缩到 1536 长边约 1.8MP，
> 像素数降到约 1/7，输入 token 同比例下降。

### 格式支持范围（扫描 vs 处理）

**扫描时默认会选中**：`.jpg` `.jpeg`（大小写不敏感）；
加 `--include-raw` 后额外选中：
`.arw` `.sr2` `.srf` `.cr2` `.cr3` `.nef` `.nrw` `.raf` `.orf` `.rw2` `.pef`
`.dng` `.3fr` `.iiq` `.rwl` `.x3f`。

**程序能处理但不默认扫描**：`.png` `.tif` `.tiff` `.heic` `.webp`——
这些格式要打标，请把文件转成 JPG 后放到待扫描目录。

**回写支持**：JPEG 写内嵌 APP1，PNG 写内嵌 iTXt，RAW 写同名 `.xmp` sidecar，
HEIC/TIFF/WebP 写同名 `.xmp` sidecar。扫描白名单与回写能力是两件事，别混为一谈。

### 递归时自动跳过的内容

**目录**（各种 NAS / 系统的缩略图、回收站、快照）：

```
@eaDir              #recycle          #snapshot        .snapshot
.@__thumb           $RECYCLE.BIN      System Volume Information
.thumbnails  .thumbs  .thumb          .Trashes  .Spotlight-V100
.fseventsd  .DocumentRevisions-V100   __pycache__
```

以及所有以 `.` 开头的隐藏目录。

**文件**：所有以 `.` 开头的（含 macOS 的 `._xxx.jpg` 元数据伴生文件——它不是真图片，扫进去必然失败）。

### 退出码

| 码 | 含义 |
|---|---|
| `0` | 全部成功 |
| `1` | 有图片失败，或 NAS 操作中途出错 |
| `2` | 参数 / 配置错误，或没找到图片 |
| `130` | 被 `Ctrl+C` 中断 |

适合脚本判断：

```bash
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r || echo "有失败，看日志"
```

### 进度输出

终端里在同一行刷新：

```
  ██████████░░░░░░░░░░░░  45.0%  已完成 9/20  成功 8  失败 1  剩余 11  已用 0:42  预计剩余 0:51  ← 正在处理：DSC01120.jpg
```

| 字段 | 含义 |
|---|---|
| 进度条 + 百分比 | 按 "已完成/总数" 计算 |
| 已完成 | 已处理完的张数（含失败） |
| 成功 | 拿到标签的张数 |
| 失败 | 出错的张数 |
| 剩余 | 还没处理的张数 |
| 已用 / 预计剩余 | 按当前速度推算 |

重定向到文件时自动改成每完成一张打一行，不会有 `\r` 残留在日志里：

```bash
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r > tag.log 2>&1
```

### 中断是安全的

`Ctrl+C` 时：已经写完 XMP 的照片保留结果，正在处理的那张和未处理的不受影响。因为写 XMP 是逐份回读校验 + 失败回滚的，不存在写一半的中间态。

### 结果汇总

每次运行都会在 `output_dir` 落一个 `task_<id>_summary.json`：

```json
{
  "task_id": "875340c042ae",
  "model_id": "my-vision-model",
  "created_at": "2026-12-05T15:00:00+08:00",
  "finished_at": "2026-12-05T15:00:09+08:00",
  "total": 3,
  "succeeded": 3,
  "failed": 0,
  "results": [
    {
      "image_path": "/Users/me/Pictures/DSC01120.jpg",
      "tags": ["婚礼", "户外"],
      "description": "草坪上的户外婚礼场景，逆光。",
      "model_id": "my-vision-model",
      "model_display": "My Vision Model",
      "tagged_at": "2026-12-05T15:00:03+08:00",
      "writeback": "ok",
      "writeback_targets": ["JPEG 内嵌 XMP"]
    }
  ],
  "failures": []
}
```

> 汇总里的 `tags` 是不带 `ai/` 前缀的原始标签；写进 XMP 时才会加前缀。
