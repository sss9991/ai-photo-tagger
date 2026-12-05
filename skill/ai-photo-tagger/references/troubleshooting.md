# 排查手册

按现象定位，不要凭感觉改代码。

## 先做这两件事

任何异常，先跑这两条：

```bash
# 1. 配置读到了吗
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" models

# 2. 配置从哪个文件读的
AITAG_DEBUG_CONFIG=1 python3 "$SKILL_DIR/scripts/ai_tag_cli.py" models
```

`models` 输出里 `key=✓/✗` 直接反映密钥是否就位。全是 `✗` 就别往下查了，先解决 key。

配置查找顺序：

```
AITAG_CONFIG 环境变量
  → <包目录>/ai_tag/config.json
  → ./ai_tag/config.json
  → ~/.ai_photo_tagger/config.json
```

## 找不到 ai_tag 包

报错：

```
找不到 ai_tag 包。请任选一种方式：
```

说明脚本在候选路径里都没找到 `ai_tag/__init__.py`。按提示操作：

```bash
# 方式一：告诉它包在哪
export AI_TAG_HOME=/path/to/ai-photo-tagger

# 方式二：把包复制进 skill
cp -r /path/to/ai-photo-tagger/ai_tag "$SKILL_DIR/vendor/"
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
   | `deepseek-v4.1-flash` | `AITAG_API_KEY_DEEPSEEK_V4_1_FLASH` |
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
ping -c 3 192.168.1.10          # 网络通吗
nc -vz 192.168.1.10 445         # SMB 端口开吗
smbutil view -N //u@192.168.1.10   # 共享列表能拿到吗（macOS）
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
| 并发 | 当前串行；调高需改代码且易触发限流 |

## 还解决不了

收集这些信息（**去掉密钥和密码**）：

1. 操作系统 + Python 版本：`python3 -V`
2. 完整命令（脱敏）
3. 完整报错
4. `models` 命令的输出
5. 出问题的照片扩展名（不需要照片本身）

然后提 issue。
