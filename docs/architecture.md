# 架构

## 分层

```
                    ┌──────────────┐
                    │    cli.py    │  命令行解析、进度渲染、结果输出
                    └───────┬──────┘
                            │
                    ┌───────▼──────┐
                    │   tasks.py   │  任务状态机、遍历图片、进度回调、汇总落盘
                    └───┬──────┬───┘
                        │      │
          ┌─────────────▼──┐ ┌─▼──────────────┐
          │   models.py    │ │  writeback.py  │  编排：标签→XMP, 远程图下载→回写→上传
          │  模型客户端     │ └────┬───────┬───┘
          └────────────────┘      │       │
                          ┌────────▼──┐ ┌──▼──────────┐
                          │ xmp_tag.py│ │ storage.py  │  XMP 底层 / NAS 访问
                          └───────────┘ └─────────────┘
                                │              │
                           照片文件        NAS(SMB)
```

**依赖方向严格单向**：上层依赖下层，下层不知道上层存在。

- `xmp_tag` 不认识"AI 标签"这个概念，它只会往 XMP 里写键值对
- `storage` 不认识标签，它只会 list / download / upload / read_bytes
- `tasks` 不关心 XMP 格式，也不关心 SMB 协议
- `dedup` 不调用模型，只回答"这张图该不该进入下一批"

所以：

- 想加 DLNA 支持 → 只写一个 `FileAccess` 子类，其他代码一行不改
- 想加 HEIC 内嵌写入 → 只改 `xmp_tag`
- 想换打标策略 → 只改 `models.py` 的 prompt 或解析

## 各模块职责

### dedup.py

防重复选择（第一期）。职责：

- 算 `media_id`：剥离 XMP 段后的内容 SHA-256，对回写稳定
- 读 XMP 判定是否已打标（`ai/` 标签 + `ai:taggedAt`）——**事实源**
- 维护本地 SQLite 索引——**速度层**，与 XMP 冲突时以 XMP 为准并反向修正
- 集合内按 `media_id` 归并重复副本

`cli` 在扫描后调用它过滤；`tasks.run_task(index=...)` 在回写成功后同步索引。
详见 [dedup-and-state.md](dedup-and-state.md)。

### config.py

配置是**三方合并**的结果：默认值 → `config.json` → 环境变量。字段级覆盖。

```
AITAG_API_KEY_DEEPSEEK_V4_1_FLASH
      ↓ 模型名转大写、非字母数字转下划线
my-vision-model
```

`Config` 对象是只读快照，`load()` 带缓存，`reset()` 清缓存（测试用）。

### models.py

`OpenAIChatClient` 走 OpenAI 兼容协议。核心是把本地图片转成 data URL：

```python
{"type": "image_url",
 "image_url": {"url": "data:image/jpeg;base64,..."}}
```

模型的返回要求是 JSON：

```json
{
  "tags": ["户外", "婚礼", "逆光"],
  "description": "草坪上的户外婚礼场景，人物处于逆光中。"
}
```

解析层做了容错，能处理：

- ` ```json ... ``` ` 代码块包裹
- JSON 前后混了解释性文字（正则抠出第一个 `{...}`）
- 纯文本非 JSON（抛 `ModelError`，附上原始返回便于排查）

`TagResult` 在构造时就带上 `model_id` / `model_display` / `tagged_at`，溯源信息不会在传递过程中丢失。

### storage.py

```
FileAccess（抽象）
    ├── SambaAccess（门面，负责协议选择）
    │       ├── _Smb2Backend   smbprotocol
    │       └── _Smb1Backend   pysmb
    └── （未来）AfpAccess / DlnaAccess
```

`SambaAccess` 的自动降级逻辑：

```
ping SMB2/3
  ├── 成功 → 用 smbprotocol
  └── 失败 → ping SMB1
              ├── 成功 → 用 pysmb
              └── 失败 → 报错，两个原因都带上
```

为什么需要这个：海康 HIKSEMI OS 这类精简系统只实现了 SMB1 的精简子集，收到 SMB2 协商请求会直接掐断连接，表现为 `No route to host`——看起来像网络问题，其实是协议不兼容。用户很难自己诊断出来，所以程序替他们解决。

**路径处理**：对外统一用 POSIX 相对路径（相对 share 根），内部各后端自己转成 UNC 或 SMB 路径。

### tasks.py

状态机：

```
pending ──► running ──► done
                │
                └──► （异常时 stop，已完成的保留）
```

逐张处理，每张触发两次进度回调：

- `phase="start"`：开始处理这张，携带 `current`（文件名），用于显示"正在处理 xxx"
- `phase="done"`：这张处理完，`done` / `succeeded` / `failed` 已更新

进度快照字段：

```python
{
  "id", "status", "model_id",
  "done", "total", "remaining",
  "succeeded", "failed", "percent",
  "current", "phase", "error"
}
```

把统计放在快照里，而不是让调用方自己遍历 `results` / `failures`，是因为并发场景下遍历会读到不一致的中间状态。

**失败不中断**：单张失败记录进 `failures` 后继续下一张。一万张里坏三张，不该让另外九千九百九十七张白跑。

### writeback.py

`apply_result()` 是编排层：

```
本地图：
  打标结果 → xmp_tag 写 XMP → 回读校验 → 完成

远程图：
  storage.download → 打标 → xmp_tag 写本地副本
  → 回读校验 → storage.upload（按载体上传）→ 清理副本
```

**「按载体上传」是关键**：远程回写不能无脑上传下载副本，必须按
`metadata_targets()` 判断改动落在哪里：

| 格式 | 改动位置 | 上传 |
|---|---|---|
| JPEG / PNG | 文件内嵌 | 图片文件 → `photos/DSC001.JPG` |
| RAW / TIFF | 同名 sidecar | 只有 `.xmp` → `photos/DSC001.xmp` |

RAW 若上传副本，会同时造成两个后果：NAS 上没有 `.xmp`，且原图被覆盖
（mtime / inode / 创建时间变最新）。

回写失败**不算任务失败**：打标签本身成功了，只是没写进照片。结果里记 `writeback: "error"` 和原因，照片文件保持原样。CLI 会在结尾单独汇总这类数量——因为它们的共同特征是「有标签、没 XMP」，最容易被误读成打标失败。

### xmp_tag.py

三类格式的读写，具体见 [xmp-writeback.md](xmp-writeback.md)。

关键函数：

| 函数 | 作用 |
|---|---|
| `read_image_xmp(path)` | 读出现有 XMP（按 sidecar 归属决定是否读 sidecar） |
| `write_image_xmp(path, ...)` | 写入并回读校验 |
| `metadata_targets(path)` | 决定这张图该往哪写（内嵌？sidecar？都写？） |
| `has_shared_sidecar(path)` | 该图的 sidecar 是否同时属于同名 RAW（共享冲突） |

`metadata_targets` 是格式差异的唯一判定点：

```python
PNG  → [内嵌 iTXt]
JPEG → [内嵌]  或  [内嵌, sidecar]   # 同名 RAW 存在时只写内嵌
RAW  → [sidecar]
```

**共享 sidecar 是这条链路唯一的风险点**：`Path.with_suffix(".xmp")` 让
`DSC001.ARW` 和 `DSC001.JPG` 指向同一个 `DSC001.xmp`。因此：

- 「读」：JPG/PNG 在同名邻居存在时只读内嵌，避免把邻居的标签算成自己的；
- 「写」：JPG 在同名 RAW 存在时只写内嵌，避免覆盖 RAW 的 sidecar；
- 「校验」：按**实际写入载体**的格式回读（`writeback._read_tree_at`），不被邻居掩盖——
  远程 RAW 写的是 sidecar，就不会去读本地 JPG 的内嵌；
- 「复用」：只认 JPG 自己的内嵌 XMP（`read_ai_result(own_only=True)`）。

RAW 原文件在整个流程中字节不变：备份与回滚只针对「当前这张图」，不碰任何同名邻居。

### 远程 RAW：JPG 替身

远程 RAW 的本地副本目录里只有它自己，看不到 NAS 上的同名 JPG，所以本地那套
`_jpeg_siblings()` 用不上。远程走另一条路（`tasks._remote_jpeg_sibling`）：

```
1. access.list(父目录)  → 按 stem 建索引（小写），只收 .jpg/.jpeg
2. 命中 → 只 download 那张 JPG（不下载 RAW）
3. read_ai_result(jpg, own_only=True)
     有有效标签 → 复用，0 次模型调用
     无         → 用这张 JPG 打一次标
4. 结果写 .xmp → 上传 .xmp
```

关键约束：**回写目标按远程路径的扩展名决定，不是按本地副本**。
`writeback.write_paths_for(local, remote)` 就是这个判断点——远程是 `.arw` 时
返回 `[local.with_suffix(".xmp")]`，哪怕本地副本是个 `.JPG`。这样：

- 不会去改本地 JPG 副本（改了也没意义，它是临时素材）；
- 更不会把 JPG 上传成 `DSC001.ARW`（那是最坏的情况：用 JPG 覆盖 RAW 原图）。

`apply_result` 里还有一层硬保护：远程目标属于 sidecar 承载格式时，
若上传列表里出现图片文件，直接抛 `RuntimeError` 而不是继续。

目录清单按父目录缓存（`remote_jpeg_cache`），同目录几十个 RAW 只列一次，
不会把 NAS 打爆。

## 并发模型

默认 `concurrency=5`，用 `ThreadPoolExecutor` 并行处理一批图片。核心是**推理并发、写入串行**：

1. **推理并行**：每张图一次独立的 HTTP 请求，工作线程并发等待服务端返回。这是 IO 密集型任务，
   并行能显著缩短总耗时。
2. **结果归并串行**：worker 只做计算与副作用，返回 `(rec, failure)`；`task.results` / `failures`
   和进度回调由主线程按输入顺序写入，因此结果顺序确定、进度不跳变。
3. **共享资源加锁**：
   - SQLite 索引（`dedup.Index`）用可重入锁串行化所有读写，连接设 `check_same_thread=False`；
   - SMB 访问器（`storage.SambaAccess`）用可重入锁串行化下载/上传/列目录——SMB 连接不是线程安全的。
4. **失败重试**：HTTP 层对任何非 200 响应都视为失败并自动重试，默认额外再试 2 次
   （配置 `max_retries`），指数退避、遵循 `Retry-After`；重试成功按成功处理，
   耗尽后错误信息带上状态码与重试次数。

`concurrency=1` 时走串行路径，行为与旧版完全一致（含 `start`/`done` 交替回调）。上限 32，
防止误填拖垮网关。并发不改变 token 成本，真正省钱的是缩略图（`max_edge`）。

## 为什么不做多图单次请求

理论上一次请求发 5 张图能省 4 次网络往返。实测发现主流视觉模型在一次多图输入时容易出现"张冠李戴"——把 A 图的特征描述成 B 图的。标签错位比慢几分钟更糟，所以默认单图单请求。

`max_images_per_request` 保留了这个能力，需要时可以调。

## 扩展接口

### 加一种存储协议

```python
from ai_tag.storage import FileAccess

class WebDavAccess(FileAccess):
    def list(self, remote_dir="") -> List[RemoteFile]: ...
    def read_bytes(self, remote_path) -> bytes: ...
    def download(self, remote_path, local_path) -> Path: ...
    def upload(self, local_path, remote_path) -> str: ...
    def exists(self, remote_path) -> bool: ...
    def close(self) -> None: ...
```

然后在 `open_access()` 里加一个分支。`tasks` / `writeback` 完全不用改。

### 加一个模型网关

只要兼容 OpenAI 协议，改 `config.json` 就行。需要特殊鉴权头时：

```python
from ai_tag.models import OpenAIChatClient

class MyClient(OpenAIChatClient):
    def _headers(self):
        return {**super()._headers(), "X-Custom-Auth": "..."}
```

### 自定义 prompt

```python
from ai_tag import client_for

client = client_for("my-model")
result = client.tag_images([path], prompt="用三个中文短词概括画面内容，只输出 JSON。")
```

默认 prompt 定义在 `models.DEFAULT_PROMPT`，要求模型输出严格 JSON。

## 测试策略

42 项单元测试，全部不依赖外部服务：

| 测试类 | 覆盖 |
|---|---|
| `ConfigTest` | 配置合并优先级、环境变量映射 |
| `ModelParseTest` | JSON 解析容错（代码块、噪声、非法输入） |
| `ClientTest` | 多模态消息构造、非视觉模型拒绝、结果带溯源 |
| `TaskTest` | 状态机、失败记录、进度回调、汇总落盘 |
| `StorageTest` | 路径归一化、UNC 构造、SMB 降级、原子上传 |
| `WritebackTest` | JPEG/PNG/RAW 写入、幂等、人工标签保留、远程上传 |
| `CliScanTest` | 递归与否、跳过垃圾目录、远程递归 |
| `ProgressTest` | 进度字段、双阶段回调、终端渲染 |

模型客户端用 `mock.MagicMock`，NAS 用假的 `smbclient` 模块注入 `sys.modules`。
