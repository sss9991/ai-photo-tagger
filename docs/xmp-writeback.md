# XMP 回写机制

这是整个项目最核心、也最容易出问题的部分。写坏了会损坏用户照片，所以设计上处处留了保险。

## 为什么一定要写进照片

如果把标签存在自己的数据库里，就会出现这些问题：

- 换台电脑/重装系统，标签全丢
- 用 Lightroom 整理的标签，用别家软件看不见
- 把照片发给别人，标签跟着丢

写进 XMP 之后，标签成为照片的一部分。任何读 XMP 的软件都能看到：Lightroom、Bridge、digiKam、Photo Mechanic、macOS 预览、ExifTool。

## 三类格式，三种写法

### JPEG —— 内嵌 APP1

JPEG 允许插入 APP1 段存放 XMP，签名是：

```
http://ns.adobe.com/xap/1.0/\x00 + <x:xmpmeta>...</x:xmpmeta>
```

写入策略：

- 无 sidecar：写内嵌
- 已有 sidecar（`.xmp` 文件）：**两处都写**，避免同一个文件存在两份互相矛盾的元数据
- **同目录存在同名 RAW（如 `DSC001.ARW`）：只写内嵌**，因为 `DSC001.xmp` 属于 RAW

最后一条是为了处理「同名文件共享 sidecar」。`Path.with_suffix(".xmp")` 不带扩展名，
`DSC001.JPG` 和 `DSC001.ARW` 算出来是同一个 `DSC001.xmp`。此时：

| 操作 | 行为 |
|---|---|
| 读 JPG 的标签 | 只看内嵌 APP1，**不读** `DSC001.xmp` |
| 写 JPG 的标签 | 只写内嵌 APP1，**不写** `DSC001.xmp` |
| 读/写 ARW 的标签 | 只读写 `DSC001.xmp`，不碰 `DSC001.JPG` |

否则会给 JPG 打标时把 RAW 的标签冲掉，也会让「只打过 RAW」的 JPG 被误判为已打标。

### PNG —— 内嵌 iTXt

PNG 没有 APP 段，XMP 放在 `iTXt` 文本块里，keyword 是 `XML:com.adobe.xmp`。

iTXt 块的结构要小心，它在 keyword 之后有 5 个分隔/标志字节：

```
keyword\0  compression_flag(1)  compression_method(1)  language_tag\0  translated_keyword\0  text
         └──────────────────── 共 5 字节 ────────────────────┘
```

少写或多写一个 `\0`，块长度就算错，整张 PNG 会损坏。这块踩过坑。

> **PNG 不生成 `.xmp` 文件是故意的。** Adobe 系列对 PNG 只读内嵌 iTXt，不读同名 sidecar。写了 sidecar 也不会被识别，反而可能造成两份不一致的元数据。

### RAW 与其他

| 格式 | 写法 |
|---|---|
| ARW / NEF / CR2 / CR3 / DNG | 只写同名 `.xmp` sidecar |
| HEIC / TIFF / WebP | 只写同名 `.xmp` sidecar |

**RAW 原文件一个字节都不动。** 这是相机厂商的专有格式，任何对原文件的改写都可能导致 Lightroom / Capture One 无法识别，或者破坏厂商的校验和。

## 写入的 XMP 字段

### 标准字段

| 字段 | 类型 | 内容 |
|---|---|---|
| `dc:subject` | `rdf:Bag` | 关键词，每个 AI 标签加 `ai/` 前缀 |
| `dc:description` | `rdf:Alt` | 一句话画面描述 |
| `xmp:MetadataDate` | 时间戳 | 写回时间，通知 Adobe 元数据已变更 |

### 自定义溯源字段

命名空间 `http://ns.local/ai-tag/1.0/`，前缀 `ai`：

| 字段 | 内容 | 示例 |
|---|---|---|
| `ai:model` | 模型 id | `my-vision-model` |
| `ai:modelDisplay` | 模型展示名 | `Example Vision` |
| `ai:taggedAt` | ISO 8601 时间 | `2026-12-05T15:00:03+08:00` |

为什么要记模型和日期？因为模型会换、能力会变。半年后回头看，你得知道这批标签是哪个模型打的，才能决定要不要用新模型重跑。

## `ai/` 前缀的作用

```
dc:subject:
  ├── 婚礼            ← 你自己打的，不会被 AI 动
  ├── 婚纱            ← 同上
  ├── ai/户外         ← AI 打的
  └── ai/逆光         ← AI 打的
```

好处：

1. **重跑幂等**：每次回写先把所有 `ai/` 开头的标签删掉，再写本次结果。跑十遍结果和跑一遍一样，不会累积成 `ai/户外`、`ai/户外`、`ai/户外`。
2. **互不干扰**：AI 永远不会删你手工打的标签。
3. **可回退**：哪天不想要 AI 标签了，删掉所有 `ai/` 开头的就行，一个都不误伤。

## 描述字段的特殊处理

`dc:description` 默认**只在为空时写**。

原因：描述是你可能精心写过的东西（"爸妈第一次来北京"），AI 的描述（"两个人在户外站着"）不该把它覆盖掉。

需要覆盖时显式加 `--overwrite-desc`。

## 安全机制

写 XMP 是不可逆操作，所以每一层都有保险：

### 1. 回读校验

写完立刻把文件读回来，校验标签确实存在。校验不过直接抛错，不会静默成功。

### 2. 失败回滚

写之前备份原文件内容，写完校验失败就恢复原样。宁可这次没写上，不能把照片写坏。

### 3. NAS 原子上传

远程图回写完成后要传回 NAS。直接覆盖的风险是：传到一半断网，NAS 上就剩半个文件，原图彻底报废。

所以采用：

```
1. 上传到同目录的临时文件  .DSC01120.jpg.a1b2c3d4.tmp
2. 上传成功且长度校验通过
3. 原子替换目标文件
   - SMB2/3: replace()  （目标存在时原子覆盖）
   - SMB1  : rename()   （先删目标再改名，老设备只支持这个）
```

任何一步失败，最多留下一个 `.tmp` 临时文件，原图完好。临时文件名以 `.` 开头，所以不会被扫描逻辑当成照片。

### 4. 临时目录隔离

NAS 图片的流程是：下载 → 打标 → 回写本地副本 → 上传 → 清理本地副本。中间产物在 `output/.tmp/<task_id>/`，任务结束即删。

**上传的必须是「被改动的那个载体」，不是「下载的副本」**：

| 源格式 | 改动位置 | 上传对象 | 上传到 NAS 的路径 |
|---|---|---|---|
| JPEG | 文件内嵌 APP1 | 图片文件 | `photos/DSC001.JPG` |
| PNG | 文件内嵌 iTXt | 图片文件 | `photos/DSC001.PNG` |
| ARW/NEF/CR2… | 同名 sidecar | **只有 `.xmp`** | `photos/DSC001.xmp` |

RAW 这条曾经写错过：上传的是下载副本 `00000_DSC001.ARW`，结果 NAS 上
**没有 `.xmp`**，而原 ARW 被覆盖（mtime、inode、创建时间全部变成最新）。
现在按 `metadata_targets()` 的路径逐个判断，sidecar 走 sidecar、内嵌走图片。

## 用 ExifTool 直接验证

最可靠的验证方式，不看我们自己的代码：

```bash
brew install exiftool        # macOS
exiftool -XMP-dc:Subject -XMP-dc:Description -XMP-ai:model -XMP-ai:taggedAt photo.jpg
```

能看到你打的标签、描述、模型名和时间，就说明写对了。

PNG 同理：

```bash
exiftool -XMP-dc:Subject photo.png
```

## 各软件读到的效果

| 软件 | 关键词 | 描述 | 溯源字段 |
|---|---|---|---|
| Adobe Lightroom Classic | ✓ 关键词面板 | ✓ | 需装自定义元数据面板，ExifTool 可见 |
| Adobe Bridge | ✓ | ✓ | ExifTool 可见 |
| digiKam | ✓ | ✓ | ✓ |
| Photo Mechanic | ✓ | ✓ | ✓ |
| macOS 预览 | ✗ | ✗ | ✗ |
| Windows 资源管理器 | 部分 | 部分 | ✗ |

> 系统自带工具通常只读 EXIF/IPTC，不读 XMP。标签在，只是它们不显示。
