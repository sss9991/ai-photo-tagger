# 常见问题

## 装依赖报错

### `No module named 'PIL'`

缺 Pillow。v1.1.0 起上传前要把图片压成缩略图（控制 token 成本），这一步依赖 Pillow：

```bash
python3 -m pip install pillow
```

**不要用裸 `pip3 install`**。机器上同时有系统 python3、Homebrew python、pyenv 时，
裸 `pip3` 经常装到另一个解释器，然后继续报同样的错。用 `python3 -m pip` 才能保证
装到正在运行的这个解释器里。

不确定装没装上，跑一次自检：

```bash
python3 -m ai_tag.cli doctor
```

`依赖` 那一段会显示 `pillow ✓ 版本号`，`功能自检` 会现场生成一张缩略图验证真能用。

> 为什么以前不用装：v1.0.x 是原样上传图片字节、完全不碰像素；v1.1.0 为了省 token
> 加了缩放，于是 Pillow 变成必需。原尺寸模式（`--max-size original`）且不含 RAW 时，
> 仍然可以不装 Pillow。

### `No module named 'ai_tag'`

在**仓库根目录**运行（即包含 `ai_tag/` 目录的那一层）：

```bash
cd ai-photo-tagger
python3 -m ai_tag.cli models
```

或者直接跑文件，路径无所谓：

```bash
python3 /任意路径/ai_tag/cli.py models
```

如果改了目录名仍然报错，说明 `cli.py` 里的兜底导入生效了，应该能用——若还不行，把完整报错贴出来。

### `pip install smbprotocol` 失败

只在需要连 NAS 时装。本地目录打标不需要它：

```bash
pip install requests        # 本地够用
```

macOS 上如果编译报错，先 `brew install python@3.11` 用 brew 的 Python 而不是系统自带的。

## 模型相关

### 报 404 或 `Invalid URL`

`endpoint` 要**带 `/v1`**：

```
✓ https://api.openai.com/v1
✗ https://api.openai.com
```

程序会自己拼 `/chat/completions`。

### 报 401

- key 没读到：`python3 -m ai_tag.cli models` 看 `key=✗` 还是 `key=✓`
- 环境变量名拼错：`my-model.v2` 对应 `AITAG_API_KEY_MY_MODEL_V2`（点号、连字符都变成下划线）
- 网关要求额外的鉴权头：需继承 `OpenAIChatClient` 覆盖 `_headers()`

### 模型返回的不是 JSON

解析层能处理代码块包裹和前后噪声。如果还是失败，报错信息里会附上模型的原始返回，看它到底输出了什么。多数情况是 prompt 被模型的推理过程干扰——换 `temperature` 更低的模型或用 `extra` 里调低温度。

### 标签质量不好

默认 prompt 在 `ai_tag/models.py` 的 `DEFAULT_PROMPT`，可以直接改。也可以调用时传自定义 prompt（见 [architecture.md](architecture.md#自定义-prompt)）。

建议：让模型输出**名词性短词**而非完整句子，Lightroom 的关键词面板里长句子没法用。

## NAS 相关

### `No route to host` / 连接被掐断

先确认网络通：

```bash
ping -c 3 192.0.2.10
nc -vz 192.0.2.10 445
```

两个都通但程序连不上，几乎可以确定是 **SMB 协议版本**问题。程序已经做了自动降级，如果降级后仍失败，看报错里 SMB1 那部分的原因。

海康 MAGE20 Pro / HIKSEMI OS 这类设备只支持 SMB1 的精简子集，已实测可用。

### `STATUS_LOGON_FAILURE` / 账号密码错误

- 本地账号：`domain` 留**空字符串**，别填主机名
- 群晖：确认该账号对目标共享有读写权限
- 账号可能被写成手机号（海康有些固件默认用手机号做账号）

用 `nas-test` 先验证：

```bash
python3 -m ai_tag.cli nas-test --remote-dir "" --share Home1
```

### 共享名不对

```bash
# macOS
smbutil view -N //账号@192.0.2.10

# Linux
smbclient -L //192.0.2.10 -U 账号
```

### 递归很慢

每次列目录都是一次 SMB 往返。几万张照片的 NAS 会明显慢。

缓解办法：

- 别从共享根目录开始扫，直接指定到具体年份/相册目录
- 用 `--dry-run` 先看会扫出多少张
- 扫描过程有"已找到 N 张"的实时提示，能判断进度

### 上传后照片变大了

NAS 图片的流程是"下载 → 打标 → 回写 → 上传"。如果 XMP 写进内嵌段，文件确实会大几 KB——这是正常的，标签信息本身就要占空间。

RAW 不受影响（只写 sidecar）。

## XMP 相关

### PNG 为什么没有生成 `.xmp` 文件

**这是设计如此，不是 bug。** Adobe 系列对 PNG 只读内嵌 iTXt 块，不读同名 sidecar。写了也不会被识别。

验证内嵌是否成功：

```bash
exiftool -XMP-dc:Subject photo.png
```

### Lightroom 里看不到标签

1. 先用 exiftool 确认标签确实在文件里
2. Lightroom 需要**重新读取元数据**：选中照片 → `元数据` 菜单 → `从文件中读取元数据`
3. Lightroom 的"关键字"面板只显示扁平标签，`ai/婚礼` 会显示成一个叫 `ai` 的父级下的子标签——这是正常的层级结构

### 不小心覆盖了人工标签

理论上不会：程序只删 `ai/` 开头的标签。如果确实发生了，检查是不是给别的工具也写了 XMP，或者用了 `--overwrite-desc` 覆盖了描述。

恢复办法：Lightroom 目录里有历史记录，可以回滚；或用备份。

### 想清掉所有 AI 标签

```bash
# 先看有哪些
exiftool -XMP-dc:Subject photo.jpg

# 用 exiftool 批量清（谨慎，先在一个目录试）
exiftool -XMP-dc:Subject-=ai/婚礼 photo.jpg
```

程序目前没有提供批量清除命令，因为这是不可逆操作，用 exiftool 手动控制更安全。

## 性能相关

### 太慢

单张耗时主要在：

1. 图片 base64 编码（大图慢）
2. 上传给模型（受网络和图片大小影响）
3. 模型推理（不可控）
4. 写 XMP（很快）

能优化的：**不要把 40MB 的 RAW 直接拿去打标**。RAW 的 `metadata_targets` 是只写 sidecar，所以打标用的是转换后的预览图最合适：

```bash
# 先批量导出 JPEG 预览
# 对预览图打标（标签写进预览图）
# 再把标签批量同步给 RAW（需要额外脚本）
```

这条路线需要自己做，程序没内置 RAW→JPEG 转换（避免引入 ImageMagick / dcraw 这类重依赖）。

### ARW 打标很快、好像没调模型？

这是**复用同名 JPG 结果**。处理 RAW 时会先找同目录同名 JPG/JPEG，若它已打标且结果有效
（有 `ai/` 标签 + `ai:taggedAt`），直接复用其标签与描述写入 RAW，不发起网络请求。
这是有意为之，省费用。若想强制重新调模型，可先清掉 JPG 的 AI 标签，或把 JPG 移出目录。
结果里的 `upload_info` 会显示「复用同目录 JPG：xxx.jpg」，可据此确认。

### 有同名 JPG 时，ARW 打完标没看到 `.xmp`？

先确认是不是下面这几种情况（v1.5.1 起均为正确行为）：

1. **`.xmp` 写成功了但你用的是「按修改时间排序」**：RAW 的 `DSC001.xmp` 是新建的，
   而 RAW 原文件的修改时间是拍摄时间——排序看着像「只有 JPG 变了」。
   直接 `ls -la` 看目录里有没有 `DSC001.xmp`。
2. **ARW 被判定为「已打标」而跳过**：看命令行输出里的「跳过 N 张：已打标」。
   加 `--include-tagged` 可强制重打。
3. **给 JPG 打标不会写 `DSC001.xmp`**：那个 sidecar 属于同名 RAW。JPG 只写内嵌 APP1。

反之，如果你怀疑的正是「RAW 的修改时间被改了」——请参考下一条。

### RAW 源文件的修改时间会被打标改掉吗？

不该。RAW 只写同名 sidecar，原文件字节、mtime、ctime、inode、权限都不变。
可以这样自查：

```bash
stat -c '%n  mtime=%y  ctime=%z  inode=%i' DSC001.ARW    # Linux
stat -f '%N  mtime=%Sm  inode=%i' DSC001.ARW             # macOS
```

只有 `.jpg` `.jpeg` `.png` 会因为内嵌 XMP 重写文件而改变自身修改时间。

**v1.5.0 的已知问题（v1.5.1 已修）**：JPG 与 RAW 同名时 `DSC001.xmp` 是共享的，
给 JPG 打标会两处都写，从而覆盖 RAW 的标签，并在部分场景下连带改动 RAW 的元数据
外观（表现为「RAW 的标签/时间不对」）。升级到 v1.5.1 即可。

### 在 NAS 上打标 RAW：没有 `.xmp`，ARW 的修改时间却变成刚才

**v1.5.2 已修，这是 v1.5.1 及以前的 bug。** 远程回写旧实现无条件上传「下载副本」，
而 RAW 的改动其实在同名 sidecar 上：

- sidecar 只写进了本地临时目录，随任务清理被删 → **NAS 上永远没有 `.xmp`**；
- 下载的 ARW 副本被原子替换回原路径 → **mtime / inode / 创建时间全变最新**；
- 每张要回传 30-50MB 原文件 → 容易超时，表现为「大量失败」。

判断方法：如果本地同目录打标正常、只有 NAS 出问题，就是这个 bug。

v1.5.2 起远程 RAW 只上传 `.xmp`（通常 1KB 以内），原图一个字节不动。
升级后建议先跑一次 `--include-raw --dry-run` 看清单，再正式跑。

### JPG 和同名 ARW 都没打标，会调两次模型吗？

**不会，只调 1 次。** 相机同时输出的 `DSC001.JPG` 与 `DSC001.ARW` 是同一画面，
没有理由买两次单。具体走哪条路：

| 场景 | 模型请求 | 实际做法 |
|---|---|---|
| 本地，JPG + ARW 同批 | 1 | JPG 先打标，ARW 复用它的结果写 sidecar |
| 本地，只扫 ARW | 1 | 直接打 RAW |
| 远程，JPG + ARW 同批 | 1 | JPG 先打标并上传，ARW 复用 |
| 远程，只处理 ARW | 1 | 用同名 JPG 打标，结果写 RAW 的 `.xmp`（JPG 原文件不动） |
| 远程，无同名 JPG | 1 | 下载 RAW 打标 |

同批处理时，JPG 的本地副本只下载一次，后面的 RAW 直接复用这份副本，不重复下载。

如果看到调用了 2 次，说明文件名不一致（例如 `DSC001.ARW` 配 `DSC001_1.JPG`），
或者两张图被分到了不同批次。

### NAS 上处理 RAW 很慢，而且每张都在下载原图？

**v1.5.3 起已优化**：远程 RAW 会先在同目录找同名 JPG——找到就只下载那张 JPG
（几十 KB～几 MB），不下载 30-50MB 的 RAW；JPG 已打标还能直接复用，0 次模型调用。

升级前的版本确实每张都下载原图。

如果升级后仍然慢，检查是不是**没有同名 JPG**（纯 RAW 拍摄）：那种情况只能下原图。
另外首次运行要列一次远程目录，同目录的多个 RAW 共用这一次列表结果。

### 打标请求失败会自动重试吗

会。**任何非 HTTP 200 的响应都视为失败并自动重试**，默认首次失败后「额外再试 2 次」
（即最多共 3 次请求）。重试成功就按成功处理；重试仍失败则记为明确的失败记录，
错误信息里带上状态码与实际重试次数。

可在模型配置里覆盖：`max_retries`（默认 2，设 0 关闭）、`retry_base`（默认 0.5 秒退避基数）。

### 并发打标会触发限流吗

默认 `concurrency=5`，5 张图并行调用模型。撞限流触发的 429 会按上面的规则自动重试；
如果仍然大量失败，把 `concurrency` 调小或设为 `1` 串行。
注意并发**不改变 token 成本**——同样 N 张图消耗一样，真正省钱的是缩略图（`max_edge`）。

## 其他

### 打了标签，XMP 里却没有 `ai:taggedAt`

检查是否用了 `--no-writeback`——这个参数只生成汇总 JSON，不碰照片。
另外，只有标签没有 `ai:taggedAt` 的「半成品」XMP 会按**未打标**处理，
下次仍会被选中——这是故意的，避免把不完整的结果当成完成。

### 为什么第二批处理时有些照片被跳过了

默认会排除已打标图片和同内容副本。用 `status --dir ... -r` 看跳过原因；
需要重打时加 `--include-tagged`。索引位置与重建方法见
[dedup-and-state.md](dedup-and-state.md)。

### 索引文件能删吗

能。索引只是 XMP 的本地缓存，删掉后用 `reindex --dir ... -r` 重建即可，
不会丢打标结果——事实源一直在照片的 XMP 里。

### 能把结果直接写进 Lightroom 目录吗

不能，也不建议。写 XMP 让 Lightroom 自己读，是更稳妥的路线：Lightroom 目录是 SQLite，外部写入极易损坏，而且不同版本 schema 不同。

### 支持视频吗

不支持。当前只处理静态图片。

### 能用本地模型吗

只要你的本地模型服务暴露了 OpenAI 兼容的 `/chat/completions` 且支持 `image_url` 的 base64 输入（如 vLLM、LM Studio、Ollama 的 OpenAI 兼容层），改 `endpoint` 就能用。
