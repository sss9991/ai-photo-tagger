# 排查手册

按现象定位，不要凭感觉改代码。

## 第一步永远是自检

```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" doctor
```

它一次输出环境、依赖、配置、模型、尺寸处理自检结论。有 ✗ 就先修那个，
修完再往下查——跳过这步去猜，通常白忙。

要看配置文件从哪读的：

```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" models -v
```

`models` 输出里 `key=✓/✗` 直接反映密钥是否就位。全是 `✗` 就别往下查了，先解决 key。

## 只处理了 JPG，RAW 不见了

这是默认行为，不是 bug。目录扫描默认只收 `.jpg` / `.jpeg`（大小写不敏感），
相机源文件（ARW / NEF / CR2 / CR3 / DNG…）以及其他位图（PNG / TIFF / HEIC / WebP）
都会被跳过。扫描后会打印：

```
已排除 N 个相机源文件（ARW/NEF/CR2…）；如需一起打标，加 --include-raw
```

要连 RAW 一起处理，显式加参数（本地与 NAS 都一样）：

```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" tag --model M --dir ~/Pictures -r --include-raw
```

只想处理相机源文件、跳过 JPG/JPEG 时用 `--raw-only`（与 `--include-raw` 互斥）：

```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" tag --model M --dir ~/Pictures -r --raw-only
```

`--include-raw` 只追加 RAW，不会顺带扫描 PNG/TIFF/HEIC。如果目录里全是 RAW，
不加这个参数会报「没有找到可打标签的图片」并给出同样提示。

配置查找顺序：

```
AITAG_CONFIG 环境变量
  → <包目录>/ai_tag/config.json
  → ./ai_tag/config.json
  → ~/.ai_photo_tagger/config.json
```

## 缺依赖

### `No module named 'PIL'`

缺 Pillow。v1.1.0 起上传前缩放需要它：

```bash
python3 -m pip install pillow
```

用 `python3 -m pip` 而不是裸 `pip3`——多解释器环境下裸 `pip3` 会装到别处。

注意 `tag` 命令现在会在扫描后先做环境自检：缺依赖时**一次报清并退出**，
不会再出现「9 张图各报一次 No module named 'PIL'」那种刷屏。

### `No module named 'rawpy'`

只在相机 RAW 提不出内嵌预览时才需要，属于可选依赖。想装：
`python3 -m pip install rawpy`。不装也能处理多数 ARW/NEF/CR2——相机一般都在
文件里嵌了一张大尺寸 JPEG 预览。

## 找不到 ai_tag 包

报错：

```
找不到 ai_tag 包。请任选一种方式：
```

说明脚本在候选路径里都没找到 `ai_tag/__init__.py`。按提示操作：

```bash
# 方式一：告诉它包在哪
export AI_TAG_HOME=/path/to/ai-photo-tagger

# 方式二：把包复制到 skill 根目录
cp -r /path/to/ai-photo-tagger/ai_tag "$SKILL_DIR/"
```

## 模型侧

### 404 / Not Found

`endpoint` 必须带 `/v1`：

```
✓ https://api.openai.com/v1
✗ https://api.openai.com
✗ https://api.openai.com/v1/chat/completions    ← 不要自己拼到底
```

### 401 / Unauthorized

排查顺序：

1. `models` 里 `key=✗` → 没读到，看环境变量
2. 环境变量名拼错 → 转换规则：模型名**转大写，非字母数字变下划线**

   | 模型 id | 环境变量 |
   |---|---|
   | `my-model.v2` | `AITAG_API_KEY_MY_MODEL_V2` |
   | `my-model` | `AITAG_API_KEY_MY_MODEL` |

3. key 过期或额度用尽 → 找网关方确认
4. 网关要求额外鉴权头 → 需继承 `OpenAIChatClient` 覆盖 `_headers()`

### 模型返回不是 JSON

报错会附上原始返回。常见原因：

| 原始返回特征 | 原因 | 处理 |
|---|---|---|
| 一大段推理过程 | 用了带思考链的模型 | 换非推理模型，或降 `temperature` |
| ```` ```json ```` 包裹 | 正常，程序已能处理 | — |
| 前后带解释文字 | 正常，程序已能处理 | — |
| 完全不是 JSON | prompt 被覆盖了 | 检查是否传了自定义 prompt |

### 标签质量差

三个方向：

1. **改 prompt**：`ai_tag/models.py` 的 `DEFAULT_PROMPT`
2. **降温度**：配置里 `"extra": {"temperature": 0.1}`
3. **换模型**：视觉能力差异很大，同一个 prompt 换模型结果可能天差地别

标签要**名词性短词**，不要完整句子——Lightroom 关键词面板里长句子没法用。

## NAS 侧

### 连接类

先做三层确认：

```bash
ping -c 3 192.0.2.10          # 网络通吗
nc -vz 192.0.2.10 445         # SMB 端口开吗
smbutil view -N //u@192.0.2.10   # 共享列表能拿到吗（macOS）
```

三层都通但程序连不上 → **SMB 协议版本问题**。程序会自动降级重试，若仍失败看报错里 SMB1 段的原因。

海康 MAGE20 Pro / HIKSEMI OS 已实测可用（走 SMB1）。这类设备收到 SMB2 协商会直接掐断连接，表现为 `No route to host`——看起来像网络问题，其实是协议不兼容。

### 认证类

| 报错 | 处理 |
|---|---|
| `STATUS_LOGON_FAILURE` | 账号密码错。本地账号 `domain` 留空字符串 |
| `STATUS_ACCESS_DENIED` | 账号没有该共享的读写权限 |
| 账号不存在 | 海康部分固件用手机号作账号 |

### 共享名

```bash
# macOS
smbutil view -N //账号@IP

# Linux
smbclient -L //IP -U 账号
```

用 `nas-test` 逐个试：

```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" nas-test --remote-dir "" --share Home1
```

### 递归特别慢

每次列目录都是一次 SMB 往返。几万张照片会明显慢。

- 别从共享根开始扫，直接指到具体年份/相册
- `--dry-run` 先看规模
- 扫描时有「已找到 N 张」提示，能判断是否卡住

## 写入侧

### PNG 没有生成 .xmp

**正常。** Adobe 对 PNG 只读内嵌 iTXt，不读 sidecar。写了也不会被识别。

验证：

```bash
exiftool -XMP-dc:Subject photo.png
```

### RAW 没变化

**正常。** RAW 只写同名 `.xmp` sidecar，原文件一字节不动。

```bash
ls photo.xmp           # sidecar 在这里
exiftool -XMP-dc:Subject photo.xmp
```

### NAS 上打标 RAW 后没有 .xmp，ARW 时间变成最新

**v1.5.1 及以前的 bug，v1.5.2 已修。** 远程回写旧实现上传「下载副本」：
sidecar 只写到本地临时目录（任务结束被删），原 ARW 却被副本覆盖。

先确认是这一版的问题：本地同目录打标正常、只有 NAS 出问题 → 就是这个。

升级到 v1.5.2 后重跑即可（远程 RAW 只上传 `.xmp`，原图不动）。
如果升级后仍失败，看输出里的「打标成功但回写失败」汇总，那是文件被占用或只读。

### 同目录有同名 JPG 时，RAW 没生成 .xmp

先看命令行输出里有没有「跳过 N 张：已打标」。同名 JPG 存在时共用 `photo.xmp`，
该 RAW 可能早就被判为已打标而跳过；加 `--include-tagged` 可强制重打。

再确认 `.xmp` 确实不在目录里（不要只看 `ls -t` 排序——RAW 的修改时间是拍摄时间）：

```bash
ls -la photo.ARW photo.xmp
```

如果确认是 v1.5.0 且现象是「给 JPG 打标后 RAW 的标签变了 / RAW 时间戳变了」，
升级到 v1.5.1：该版本起 JPG 只读写内嵌 XMP，不再动同名的 `photo.xmp`。

### 写了但 Lightroom 看不到

1. 先用 exiftool 确认标签真在文件里
2. Lightroom 需要主动重读：选中照片 → `元数据` → `从文件中读取元数据`
3. Lightroom 关键词面板是层级结构，`ai/婚礼` 会显示为 `ai` 父节点下的子节点

### 回写失败但打标成功

结果是 `writeback: "error"`，照片保持原样（有回滚保护）。

常见原因：

| 原因 | 处理 |
|---|---|
| 文件只读 | `chmod +w` |
| 磁盘满 | 清理空间 |
| NAS 上传中断 | 检查网络后重跑 |
| 文件被其他程序占用 | 关掉 Lightroom / 预览 |

**这类失败不阻断其他照片**，重跑时只处理需要补的即可。

## 进度与中断

### 进度不动

单张耗时可能很长（大图 + 慢模型）。等一会儿再看。

判断是否卡死：

```bash
# 看进程还在不在
ps aux | grep ai_tag_cli
```

`phase="start"` 之后长时间没 `phase="done"` 就是卡在模型请求上了，通常是网络超时。

### Ctrl+C 之后

**安全的。** 已写完的照片保留结果，未处理的不受影响。重跑时已打过的会被重新打（因为程序不知道跳过），介意的话手动排除。

### 想看逐张日志

重定向到文件，非终端模式会自动变成每完成一行：

```bash
python3 ... -r > tag.log 2>&1
tail -f tag.log
```

## 性能

单张耗时构成：base64 编码 → 上传 → 模型推理 → 写 XMP。

优化方向：

| 优化 | 效果 |
|---|---|
| 缩小图片 | 最有效。2000px 长边足够模型识别内容 |
| 跳过 RAW | 用导出的 JPEG 预览打标 |
| 一次多图 | 不推荐，容易标签错位 |
| 并发 | 默认 5 张并行；撞 429 自动退避重试。网关扛不住把 `concurrency` 调小或设 1 串行 |

## 已打标图片又被选中 / 索引对不上

先用 `status --dir ... -r` 看跳过原因，再按现象处理：

| 现象 | 原因与处理 |
|---|---|
| 索引显示 tagged，`tag` 仍选中 | XMP 缺 `ai:taggedAt` 或 `ai/` 标签，按未打标处理。检查回写是否完整 |
| 换机器后索引全空 | 索引是本地缓存，跑 `reindex --dir ... -r` 从 XMP 重建 |
| 位置不对 | `doctor` 的「去重索引」段会打印实际路径；查 `AITAG_INDEX_DB` / 配置 `index_db` |
| 目录只读时没索引 | 自动降级为逐张读 XMP，判定仍准确，只是少缓存加速 |
| 重复副本只打了一张 | 符合预期：同内容归并。副本的 XMP 同步属第二期，未实现 |

并发进程同时选同一批也仍可能重复调用模型——租约机制属第二期，当前请避免并行跑同一目录。

## 还解决不了

收集这些信息（**去掉密钥和密码**）：

1. 操作系统 + Python 版本：`python3 -V`
2. 完整命令（脱敏）
3. 完整报错
4. `models` 命令的输出
5. 出问题的照片扩展名（不需要照片本身）

然后提 issue。
