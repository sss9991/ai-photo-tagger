# 更新日志

本项目遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [1.5.4] - 2026-12-09

同批 JPG 副本只下载一次；补充「JPG 与 ARW 都未打标」的调用次数说明。

### 优化

- **避免重复下载**：远程处理 RAW 前先查 `output/.tmp/<task_id>/` 里有没有本批
  已下载的同名 JPG（`tasks._local_copy_of`），有就直接用。此前同批处理
  `DSC001.JPG` 与 `DSC001.ARW` 时，这张 JPG 会被下载两次。

### 文档

- CHANGELOG 与 FAQ 增加「调用次数」对照表：JPG 与同名 ARW 都未打标时，
  本地/远程、同批/单张，**都是 1 次模型请求**。
- 新增 3 项测试锁定该行为（本地同批、远程同批、远程仅 ARW）；共 173 项通过。

## [1.5.3] - 2026-12-08

NAS 远程 RAW 支持复用同名 JPG：命中时**只下载 JPG，不下载 RAW**，已打标则 0 次模型调用。

此前只有本地 RAW 支持复用，远程一律下载 30-50MB 原图并逐张调模型。相机通常同时
输出 `DSC001.JPG` 和 `DSC001.ARW`（同一画面），JPG 已经打过标的话，RAW 没有理由
再花一次钱。

### 新增

- **`tasks._remote_jpeg_sibling()`**：在远程同目录按「相同文件名（不含扩展名）」找
  JPG/JPEG，扩展名大小写不敏感，不递归。目录清单按父目录缓存，同目录多个 RAW
  只列一次。
- **三种分支**（`tasks.prepare_source`）：

  | 情况 | 下载 | 模型调用 | 上传 |
  |---|---|---|---|
  | 同名 JPG 已打标 | 只下 JPG | 0 次（复用） | `.xmp` |
  | 同名 JPG 未打标 | 只下 JPG | 1 次（用 JPG 打） | `.xmp` |
  | 无同名 JPG | 下 RAW | 1 次 | `.xmp` |

- **`writeback.write_paths_for()`**：回写目标按**远程路径的扩展名**决定。
  远程是 `.arw` 时只写 `.xmp`，即使本地副本是个 `.JPG`——否则会用 JPG 覆盖 RAW。
- **`xmp_tag.write_image_xmp(targets=...)`**：支持显式指定写入位置，便于
  「JPG 替身 → 写 RAW sidecar」这类跨格式场景；回滚基准也改为实际要写的 sidecar。

### 保证

- **绝不上传、覆盖或修改远程 RAW / JPG 原文件**：上传目标只能是 `.xmp`。
  `apply_result` 另有一层硬保护——远程目标属于 sidecar 承载格式时，若上传列表里
  出现图片文件，直接抛错而不是继续。
- 远程目录列失败时静默回退「下载 RAW 打标」，不阻断任务。
- 结果 `upload_info` 标注来源：`复用远程同名 JPG：xxx.JPG` /
  `远程同名 JPG 打标（JPG 原文件未改动）`。

### 说明

- 远程 JPG **自身**的打标流程不变：仍写内嵌 XMP 并上传 JPG 本身。
- 本地 RAW 复用逻辑不变。
- **同批 JPG 副本只下载一次**：处理 RAW 前先看 `output/.tmp/<task_id>/` 里有没有
  本批已下载的同名 JPG，有就直接用，不再向 NAS 重复要一次相同字节。
- **调用次数**（JPG 与同名 ARW 都未打标时）：

  | 场景 | 模型请求 | 说明 |
  |---|---|---|
  | 本地，JPG+ARW 同批 | 1 | JPG 先打，ARW 复用 |
  | 本地，只扫 ARW | 1 | 直接打 RAW |
  | 远程，JPG+ARW 同批 | 1 | JPG 先打并上传，ARW 复用 |
  | 远程，只处理 ARW | 1 | 用同名 JPG 打，写 RAW 的 sidecar |
  | 远程，无同名 JPG | 1 | 下载 RAW 打 |

  两种图各打一次是**不必要**的：同名 JPG 与 RAW 是同一画面，一次调用足够。
- 新增 10 项测试（复用免调用、未打标只调一次、无同名回退、扩展名大小写、
  不同名/跨目录不复用、上传失败无副作用、目录只列一次、远程 JPG 正常流程）；
  共 170 项通过。

## [1.5.2] - 2026-12-08

修复**在 NAS 上处理相机源文件时，回写上传了错误的文件**。

远程图的回写走的是「下载副本 → 本地改 → 上传回去」。旧实现无条件上传
`local_path`（下载副本本身），但 RAW 的改动其实发生在同名 sidecar 上：

- NAS 上**不会出现 `.xmp`**（它只写在了本地临时目录，随任务清理被删）；
- 原 ARW 被下载副本**原子替换**，mtime / inode / 创建时间全部变成最新；
- 每张图都要回传 30-50MB 原文件，容易超时，表现为「大量回写失败」。

JPG/PNG 因为改动就在文件自身，所以本地和远程都正常——这个缺陷只在
**NAS + RAW** 的组合下暴露。

### 修复

- **按载体上传**（`writeback.apply_result`）：用 `metadata_targets()` 算出真实
  写入路径，逐个判断——内嵌格式传图片，RAW/TIFF 只传 `.xmp` 到
  `remote_sidecar_of(remote)`，绝不覆盖原图。
- **`writeback.remote_sidecar_of()`**：用 `PurePosixPath` 计算 NAS 侧 sidecar 路径，
  不再受本地 OS 路径语义影响。
- **结果里的 targets/路径改为 NAS 路径**：此前显示 `/tmp/.../00000_DSC001.xmp`
  这类任务结束即删的本地副本路径，无法用于排查。
- **回写失败显式告警**（`cli.cmd_tag`）：任务结束若存在「打标成功但回写失败」的图，
  单独提示数量与常见原因，不再只显示「成功 N 张」。
- **索引记录远程图路径**：结果 JSON 增加 `remote` 字段（仅远程图）。

### 说明

- 行为不变项：本地文件的回写目标与上传规则；JPG/PNG 远程上传图片本身；
  RAW 本地只写 sidecar。
- 新增 9 项测试（远程 RAW 只传 sidecar、JPG/PNG 传图片、多格式覆盖、
  NAS 路径计算、上传失败必须抛错、端到端远程任务）；共 160 项通过。

## [1.5.1] - 2026-12-08

修复 RAW 与同名 JPG 并存时**共用同一个 sidecar** 导致的数据损坏。

`Path.with_suffix(".xmp")` 让 `DSC001.ARW` 与 `DSC001.JPG` 指向同一个
`DSC001.xmp`。旧逻辑下 JPG 会把这个 sidecar 当成自己的标签来读，回写时
又「两处都写」，于是 JPG 的 AI 标签、模型溯源、MetadataDate 会覆盖 RAW 的。

### 修复

- **JPG/PNG 不再把同名 RAW 的 sidecar 当作自己的标签**（`read_image_xmp`）：
  同目录存在同名不同扩展名的图片时，JPG/PNG 只读自身内嵌 XMP。这同时修掉了
  「只给 RAW 打过标 → 同名 JPG 被判成已打标而跳过」的漏打标问题。
- **JPG 回写不再写共享 sidecar**（`metadata_targets`）：同名 RAW 存在时 JPG 只写
  内嵌 APP1；没有同名 RAW 时仍按原规则「有 sidecar 就两处都写」。
- **复用只认 JPG 自己的 XMP**（`read_ai_result(own_only=True)`）：避免把 RAW 自己的
  sidecar 当成「同名 JPG 已打标」而复用，并把 RAW 记成 tagged 后永久跳过。
- **回写后校验按自身载体回读**（`writeback.read_own_xmp`）：JPG/PNG 读内嵌，
  RAW 读自己的 sidecar，不再被邻居的标签掩盖。
- **回滚路径避免误删原图**：恢复备份后把 `backup` 置空，防止 `finally` 再删。
- **临时文件命名**：JPEG/PNG 写入临时文件改为 `.DSC001.JPG.tmp`（原为
  `DSC001.tmp`，与同名其它类型的临时文件撞名，且不以 `.` 开头）。

### 说明

- 行为不变项：RAW 仍然只写 sidecar、原文件一个字节不碰；没有同名邻居的 JPG 回写
  规则、复用规则、扫描规则均不变。
- 新增 12 项测试（共享 sidecar 隔离、复用不被自读污染、索引不被误标、RAW 的
  mtime/ctime/inode/权限不变、临时文件命名）；共 151 项通过。

## [1.5.0] - 2026-12-08

相机源文件打标支持复用同目录同名 JPG 的结果，避免重复调用模型。

### 新增

- **RAW 复用同名 JPG 结果**：处理 ARW/NEF/CR2 等相机源文件前，先在**当前目录**
  查找**同名**（不含扩展名）的 JPG/JPEG（扩展名大小写不敏感）。若该 JPG 已打标且
  结果有效（同时有 `ai/` 标签与 `ai:taggedAt`），直接复用其标签、描述与模型溯源写入
  RAW，**不发起网络打标请求**。未找到、未打标、半成品或空结果时回退原有网络流程。
- **`writeback.read_ai_result()`**：读取一张图已写入的有效 AI 结果，供复用与校验。
- **同批次顺序保证**：一批同时含 JPG 与 RAW 时，先处理非 RAW、再处理本地 RAW，
  使 RAW 能复用同批刚写入的 JPG 结果；最终结果仍按输入顺序归并。

### 说明

- 复用只改「取结果」这一步：结果格式、回写位置、目录扫描规则均不变。
  复用来源通过既有 `upload_info` 字段标注（`复用同目录 JPG：xxx.jpg`），未新增字段。
- 仅对**本地 RAW** 生效；NAS 远程 RAW 无本地同名 JPG，照常走网络。
- 文件名必须完全相同（不含扩展名），不同名不会被误用。
- 新增 10 项测试（复用成功、大小写、未打标/半成品/无同名回退、不同名不复用、
  同批次顺序、输入顺序保持、read_ai_result 有效性）；共 139 项通过。

## [1.4.0] - 2026-12-08

打标请求失败改为「任何非 200 都自动重试」；新增 `--raw-only` 只处理相机源文件。

### 变更

- **重试规则放宽**：此前只重试 429 与 5xx。现在**任何非 HTTP 200 响应都视为失败并自动重试**，
  网络错误与非法 JSON 响应同样重试。重试成功即按成功处理；耗尽后抛出的 `ModelError`
  带上状态码与实际重试次数，并被原样记入任务 `failures` 与汇总 JSON。
- **默认重试次数改为额外 2 次**：`max_retries` 默认 `2`（即最多共 3 次请求），
  可在模型配置里设置；设 `0` 关闭重试。`retry_base` 退避基数默认 0.5 秒。

### 新增

- **`--raw-only`**：`tag` 子命令新增该参数，只扫描相机源文件（ARW/NEF/CR2/CR3/DNG 等），
  跳过 JPG/JPEG 等非 RAW。与 `--include-raw` 组成互斥组，同时传会报参数错误。
  未启用时扫描逻辑与之前完全一致（默认 JPG/JPEG）。
  本地与 NAS 扫描共用同一套扩展名规则。

### 测试

- 新增 13 项，覆盖：400 重试、默认次数为 2、次数可配置（5 / 0）、重试成功按成功处理、
  失败记录进汇总、`--raw-only` 扫描（跳过 JPG、排除 PNG、优先级、互斥、本地与 NAS 一致）。
  删除旧的「400 不重试」用例（行为已变更）；共 129 项通过。

## [1.3.0] - 2026-12-08

新增多线程并发打标，默认 5 张图同时调用模型，显著缩短批量处理耗时。

### 新增

- **并发打标**：`config.json` 的 `concurrency` 默认 `5`（范围 1～32）。
  `tasks.run_task` 用 `ThreadPoolExecutor` 并行推理；结果由主线程按输入顺序归并，
  顺序确定、进度不跳变。`concurrency=1` 走串行路径，行为与旧版完全一致。
- **限流退避重试**：HTTP 层对 `429` / `5xx` 做指数退避重试（默认最多 3 次，
  尊重 `Retry-After`）；`4xx` 其余错误（如 `400004` 服务 ID 不存在）不重试。
  可在模型配置里用 `max_retries` / `retry_base` 覆盖。
- **线程安全**：`dedup.Index` 用可重入锁串行化 SQLite 读写（连接 `check_same_thread=False`）；
  `storage.SambaAccess` 用可重入锁串行化 SMB 下载/上传（连接本身非线程安全）。

### 说明

- 并发**不改变 token 成本**——同样 N 张图消耗一样，真正省钱的是缩略图（`max_edge`）。
  网关扛不住时把 `concurrency` 调小或设为 `1`。
- 新增 9 项测试，覆盖并发结果完整性、顺序确定性、部分失败、索引并发一致性、
  串行路径兼容、默认值、429 重试成功/耗尽、400 不重试；共 117 项通过。

## [1.2.0] - 2026-12-07

实施「防重复选择」第一期：本地 SQLite 管理已打标状态，后续批次自动排除，
避免重复调用模型浪费算力和人工成本。

### 新增

- **`ai_tag/dedup.py`**：稳定 `media_id`（剥离 XMP 段后的内容 SHA-256，
  JPEG 去 APP1 / PNG 去 iTXt / RAW 直接哈希）、XMP 权威判定、SQLite 索引。
  判定已打标需同时有 `ai/` 标签与 `ai:taggedAt`；半成品按未打标处理。
- **自动过滤**：`tag` 扫描后按 XMP + 索引过滤已打标图片，同内容副本按
  `media_id` 归并；`--dry-run` 打印跳过数量与原因。XMP 与索引冲突时以 XMP 为准并修正索引。
- **`--include-tagged`**：显式重打已打标图片（默认排除）。
- **`status` / `reindex` 子命令**：查看覆盖情况、索引丢失后从 XMP 重建（不改图片）。
- **`doctor` 增加「去重索引」段**：显示索引位置、状态分布与事实源说明。
- **配置 `index_db` / 环境变量 `AITAG_INDEX_DB`**：默认 `~/.ai_photo_tagger/index.sqlite3`；
  索引不可用时自动降级为逐张读 XMP，判定仍准确。
- **任务层同步索引**：`tasks.run_task(index=...)` 在 XMP 回写成功后标记 `tagged`，
  失败标记 `failed`；Python API 调用方也能享受去重。
- 新增 13 项测试，覆盖 media_id 稳定性、XMP 权威判定、索引冲突修正、
  重复导入去重、远程路径判定、索引重建与任务同步；共 108 项通过。

### 已知边界（详见 docs/dedup-and-state.md）

并发租约、失败冷却、别名副本的 XMP 同步、规则版本自动重打、
推理成功但回写失败的结果缓存，均属第二期，当前未实现。
远程图的 `reindex` 暂只支持本地目录。

## [1.1.2] - 2026-12-07

按使用场景收窄默认扫描范围：打标目录里通常混着 JPEG 与相机源文件，
一次扫进来既拖慢速度又容易误标。现在默认只处理 JPG/JPEG。

### 变更

- **默认只扫 JPG/JPEG**：扩展名大小写不敏感，`.jpg` `.JPG` `.jpeg` `.JPEG`
  都会被选中。本地 `--dir` 与 NAS `--remote` 规则一致。
- **相机源文件默认排除**：ARW / SR2 / NEF / CR2 / CR3 / RAF / ORF / RW2 / DNG 等
  全部 RAW 格式不再进入扫描结果；PNG / TIFF / HEIC / WebP 同样不默认扫描。
- **新增 `--include-raw`**：显式开启后才在 JPG/JPEG 基础上追加 RAW，
  不会顺带把其他位图拉进来。原尺寸、缩略图、自定义尺寸三种模式均适用。
- **跳过有提示**：扫描后打印「已排除 N 个相机源文件…加 --include-raw」；
  目录里全是 RAW 时还会额外提示，不会只丢一句「没有找到可打标签的图片」。
- 测试新增 7 项，覆盖大小写不敏感、RAW 默认排除与计数、显式开启、
  NAS 远程扫描以及参数解析；共 95 项通过。

### 兼容说明

扫描白名单与回写能力是两件事：程序仍能给 PNG / RAW / HEIC 写 XMP，
只是这些格式不再被目录扫描自动选中。已有个人的精确文件路径调用不受影响。

## [1.1.1] - 2026-12-06

修一个真实的踩坑：v1.1.0 把 Pillow 变成必需，但安装说明还写着「唯一依赖是 requests」，
照着文档装完必然报 `No module named 'PIL'`；而且这个错误是按单张图报的，
9 张图刷 9 行，看不出该干什么。

### 修复

- **安装说明纠错**：`SKILL.md` 与 `README.md` 的必需依赖改为 `pillow`。
  `requests` 其实从头到尾没被引用过（HTTP 走标准库 `urllib.request`），已从
  `requirements.txt` 与 `pyproject.toml` 移除。
- **环境自检**：`tag` 在扫描后、处理前先查依赖。缺 Pillow 时打印一次可粘贴的修复命令
  （带当前解释器绝对路径，避免多 Python 环境装错地方）并退出码 2，
  不再对每张图重复报同一个 ImportError。
- **新增 `doctor` 子命令**：一次输出运行环境、依赖、配置文件命中情况、模型与密钥状态、
  以及**真实执行的**功能自检（现场造 4000×3000 图跑三种尺寸路径、造 RAW 容器验证
  内嵌预览提取、打印回写目标），最后给结论。
- **`ImagePrepError` 收敛**：各解码函数用惰性 import，Pillow 缺失时抛的是裸
  `ImportError`，现在统一翻译成带安装命令的 `ImagePrepError`。
- **配置候选去重**：在仓库根目录运行时 `ai_tag/config.json` 会被两条规则同时命中，
  `models -v` 里显示两遍，看着像配置分裂。
- **`describe()` 不再输出 `原图 0×0`**：尺寸未解析时显示「尺寸未解析」，
  避免被误读成图片损坏。

### 版本号可自证

- 新增 `ai_tag --version`，输出 `ai_tag 1.1.1`；`doctor` 标题也带版本号。
  定位问题第一步就能确认「跑的是哪一版」，不用再猜。
- 版本号改为**单一来源**：`pyproject.toml` 用 `dynamic = ["version"]` 从
  `ai_tag.__version__` 读，杜绝两处手改漂移；并有单元测试锁定两者一致。

### 行为说明

- 原尺寸模式（`--max-size original`）且不含 RAW 时，仍然**不需要** Pillow
  ——走字节直传，不碰像素。
- 含 RAW 时无论哪种尺寸模式都需要 Pillow，因为 RAW 必须解码成 JPEG 才能上传。

## [1.1.0] - 2026-12-05

新增上传前尺寸处理，支持相机 RAW 直接打标。

### 新功能

- **上传前压缩**：视觉模型按像素计费，默认把图片缩到长边 1536 再上传。
  4000×3000（12MP）缩完约 1.8MP，像素数降到约 1/7，标签质量几乎无损。
- **`--max-size` 选项**：三种模式——不传用配置值（1536）、`--max-size 1024`
  自定义、`--max-size original` 原尺寸。`0` / `off` 与 `original` 等价。
- **配置项 `max_edge`**：默认 1536，命令行可覆盖。
- **RAW 直接打标**：ARW / NEF / CR2 / CR3 / DNG / RAF / ORF / RW2 等
  无需预处理，程序自动生成上传内容，三级降级：
  1. 提取文件内嵌的 JPEG 预览（零依赖，扫描 SOI/EOI 取最大那张）
  2. `rawpy` 完整解码（可选依赖 `pip install rawpy`）
  3. Pillow 直接打开（覆盖 DNG 等容器）
- `--dry-run` 逐张打印源尺寸、目标尺寸与字节数，成本可见后再决定跑不跑。

### 实现要点

- 缩略图**只在内存中**生成，不落地、不写临时文件；回写目标是原文件
- 原图长边已达标时**不重编码**，直接上传原字节，避免画质二次损失
- PNG 透明区域转 JPEG 时铺白底，避免出现黑块
- 缩放前按 EXIF Orientation 摆正，竖拍照片不会躺倒
- RAW 的「原尺寸」语义是**不缩放**而非上传原始字节（模型不吃 ARW 容器）
- `TagResult.upload_info` 记录实际上传内容，汇总 JSON 里可回溯

### 修复

- `cli.IMAGE_EXTS` 与 `xmp_tag.IMAGE_EXTS` 两处维护不一致，前者曾漏掉
  `cr2` / `orf` / `rw2` 等格式，导致这些 RAW 在 `--dir` 扫描时根本找不到。
  现统一复用单一来源，扫描格式从 11 种扩展到 23 种。

### 测试

- 新增 `MaxEdgeParseTest`、`ImagePrepTest`、`EmbeddedPreviewTest`、
  `UploadSizeIntegrationTest` 四个测试类，共 19 个用例。
- `tools/verify_upload_size.py`：起本地 mock 网关，解码服务端实际收到的
  data URL 并量尺寸，验证三种模式的上传内容与 RAW sidecar 回写目标。
- 测试总数 56 → 75。
- 旧测试用 `b"\xff\xd8fake"` 假 JPEG 字节，上传链路现在要真正解码，
  已改为用 Pillow 生成真实图片。

### 文档

- 新增 `docs/upload-and-raw.md`：上传尺寸、RAW 三级降级、回写目标对照表。
- `docs/cli-reference.md` 增加 `--max-size` 章节与完整格式列表。
- `docs/configuration.md` 增加 `max_edge` 字段与取值建议。

## [1.0.4] - 2026-12-05

修复用户自定义模型打标时崩溃 `KeyError: 'id'`。

### 修复

- `config._build_models` 归一化模型条目：`config.json` 里通常只写
  `endpoint` / `model` / `api_key`，不含 `id` / `display`，而
  `OpenAIChatClient.__init__` 直接读 `model_cfg["id"]`，导致
  `tag` 一进入实际请求就崩。现在加载时统一补 `id`（取映射的 key）
  与 `display`（缺省同 `id`）。
- `OpenAIChatClient.__init__` 再加一层兜底：`id` 依次取
  `id` → `model` → `"unnamed"`，示例脚本或第三方直接构造客户端也不会崩。
- 这是 v1.0.0 脱敏改写 `DEFAULT_MODELS` 时引入的回归——内置默认模型带
  `id`，掩盖了用户配置缺 `id` 的路径。

### 测试

- 新增 `test_client_without_id_does_not_crash`、
  `test_client_without_id_or_model`，以及 `ConfigModelNormalizeTest`
  三个用例（补齐 id/display、`client_for` 端到端、显式 display 不被覆盖）。
- 测试总数 51 → 56。

## [1.0.3] - 2026-12-05

修复「明明配了 config.json，却报未知模型」。

### 修复

- 配置查找新增 `<包目录上一级>/config.json`。Skill 安装后用户很自然地把
  `config.json` 放在 `SKILL.md` 旁边，而此前只查 `ai_tag/config.json`，
  文件被静默忽略、回退到内置 `example` 模型，报错信息又不提原因。
- `ai_tag models --verbose` 新增 `-v` 参数：打印实际生效的配置文件路径、
  该文件 `models` 段包含的模型名，以及全部候选位置的命中情况。
  排查「配置有没有生效」不再靠猜。
- CLI `--help` 补充使用示例，模型名改为 `<模型名>` 占位，避免误导。

### 测试

- 新增 `test_skill_root_config_found`（skill 根位置的配置能被读到）与
  `test_pkg_dir_config_beats_skill_root`（`ai_tag/` 内优先级更高）。
- 测试总数 49 → 51。

## [1.0.2] - 2026-12-05

修复 WorkBuddy 开放市场「目录层级超限」拒收。

### 修复

- Skill 包目录层级由三层压到两层。开放市场只接受
  「根目录 / 二级目录 / 文件」，而原结构 `vendor/ai_tag/*.py` 是三层，
  导致解析失败「目录层级超限 — Skill 包仅支持两级目录结构」。
  现将核心包直接放在 skill 根下：`ai-photo-tagger/ai_tag/*.py`。
- `scripts/ai_tag_cli.py` 查找顺序调整：优先 skill 根目录，其次保留
  `vendor/ai_tag/` 兜底，旧版安装形态升级后仍可运行。

### 变更

- `tools/sync_vendor.py` 更名为 `tools/sync_skill_package.py`，
  目标路径改为 `skill/ai-photo-tagger/ai_tag`。
- `--check` 新增**目录层级校验**：任一文件超过两层即报错退出码 1，
  防止后续改动再次触发平台拒收。

## [1.0.1] - 2026-12-05

修复 WorkBuddy 开放平台上传校验失败。

### 修复

- SKILL.md frontmatter 补充平台必需的四个展示字段：
  `display_name`（中文展示名）、`display_name_en`（英文展示名）、
  `description_zh`（中文描述）、`description_en`（英文描述）。
  此前这些信息只写在 `workbuddy.json` 里，平台解析器只读 frontmatter，
  导致报「缺少 Skill 中文展示名」等四项错误。
- 补充 `category`、`author` 字段，与平台已上架 Skill 的元数据规范对齐。
- `description` 字段保持不变，继续作为 Agent 触发匹配依据。

### 变更

- Skill 目录内置 `vendor/ai_tag/`，变为**自包含**分发：上传平台或解压到
  任意 skills 目录后，脚本可直接定位到核心包，无需手动设置 `AI_TAG_HOME`
  或复制目录。此前仓库内的 skill 不含 vendor，平台打包上传后会 ImportError。
- 新增 `tools/sync_vendor.py`，用 `--check` 可在 CI 中校验两份代码是否漂移。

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
