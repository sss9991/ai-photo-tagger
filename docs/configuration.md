# 配置说明

配置文件是 `ai_tag/config.json`，从 `config.example.json` 复制而来。
**任何情况下都不要把 `config.json` 提交进仓库**（已在 `.gitignore` 中）。

## 放在哪里

按优先级查找，**命中第一个就停止**：

| 优先级 | 路径 | 适用场景 |
|---|---|---|
| 1 | `$AITAG_CONFIG` 指向的文件 | 脚本 / 多环境切换 |
| 2 | `<包目录>/config.json` | 仓库内开发（`ai_tag/` 里） |
| 3 | `<包目录上一级>/config.json` | **Skill 安装形态**：与 `SKILL.md` 同级 |
| 4 | `./ai_tag/config.json` | 在当前目录内临时使用 |
| 5 | `~/.ai_photo_tagger/config.json` | Skill 安装后的用户级默认位置 |

不确定读了哪个文件时：

```bash
python3 -m ai_tag.cli models --verbose
```

会打印实际生效的路径、该文件 `models` 段的模型名，以及全部候选位置的命中情况。

> **常见坑**：把 `config.json` 放在 skill 根目录（和 `SKILL.md` 并列）时，
> v1.0.2 及更早版本读不到，会静默回退到内置 `example` 模型，
> 表现为「明明配了却说未知模型」。v1.0.3 起已加入第 3 条查找路径。
> 升级前的临时解法：把文件移到 `ai_tag/` 子目录，或
> `export AITAG_CONFIG=/path/to/config.json`。

## 优先级

配置有三个来源，**从低到高**：

1. 代码内置默认值
2. 上面找到的那个 `config.json`
3. 环境变量

后面的覆盖前面的。字段级覆盖，不是整块替换——比如你只设了 `AITAG_API_KEY`，其它字段仍从 `config.json` 读。

## 完整字段

```json
{
  "models": {
    "<模型在配置里的名字>": {
      "endpoint": "https://your-gateway.example.com/v1",
      "model": "模型在网关上的实际名称",
      "api_key": "",
      "vision": true,
      "max_images_per_request": 1,
      "extra": { "temperature": 0.2 }
    }
  },
  "nas": {
    "protocol": "samba",
    "host": "192.0.2.10",
    "user": "your-account",
    "password": "",
    "share": "photo",
    "port": 445,
    "domain": ""
  },
  "batch_size": 8,
  "concurrency": 5,
  "max_edge": 1536,
  "output_dir": "output",
  "index_db": ""
}
```

### models

可以配多个模型，用 `--model` 指定用哪个。

| 字段 | 说明 |
|---|---|
| `endpoint` | OpenAI 兼容的基础地址，**要带 `/v1`**（程序会自己拼 `/chat/completions`） |
| `model` | 网关上的真实模型名，与配置里的 key 可以不同 |
| `api_key` | 留空则从环境变量读 |
| `vision` | 是否支持视觉输入；`false` 时调 `tag_images` 会直接报错而不是发无效请求 |
| `max_images_per_request` | 单次请求最多几张图，默认 1 |
| `max_retries` | 请求返回非 200 时的**额外重试次数**，默认 2（最多共 3 次请求）；设 0 关闭 |
| `retry_base` | 退避基数（秒），默认 0.5；实际等待 = base × 2^重试序号，遵循 `Retry-After` |
| `extra` | 透传给 API 的额外参数，如 `temperature` |

### nas

只在用 `--remote` 操作 NAS 时才需要。

| 字段 | 说明 |
|---|---|
| `protocol` | 目前只支持 `samba` |
| `host` | NAS 的 IP 或主机名 |
| `user` / `password` | 账号密码；`password` 留空则从环境变量读 |
| `share` | 共享名，如群晖的 `photo`、海康的 `Home1` |
| `port` | SMB 默认 445 |
| `domain` | **本地账号留空字符串**；只有加入 AD 域的情况才需要填域 |

### 其他

| 字段 | 默认 | 说明 |
|---|---|---|
| `batch_size` | 8 | 预留，当前逐张处理 |
| `concurrency` | 5 | 并发打标线程数（1～32）；`1` 为串行。调高前确认网关不限流，非 200 会自动重试 |
| `max_edge` | `1536` | 上传前缩略图长边上限（像素）。设 `0` 或 `null` 表示原尺寸 |
| `output_dir` | `output` | 结果汇总 JSON 与临时文件目录 |
| `index_db` | `""` | 去重状态索引位置。留空用 `~/.ai_photo_tagger/index.sqlite3`；环境变量 `AITAG_INDEX_DB` 优先 |

### max_edge 怎么选

图像 token 大致与像素数成正比，缩一半边长就降到 1/4。

| 取值 | 适用 |
|---|---|
| `2048` | 需要看清细小文字、纹理细节 |
| `1536` | 默认。主体/场景/光线识别足够，成本合理 |
| `1024` | 大批量粗筛，成本最低 |
| `0` / `null` | 不缩放。仅在模型必须看原图时用 |

命令行 `--max-size` 覆盖此值。

### index_db 怎么选

索引只是 XMP 的本地缓存，丢失不会导致重复打标判定出错（程序会逐张读 XMP）。
默认位置适合单机单用户；如果多个脚本用不同解释器或不同用户跑，可以显式指定一个
大家都能写的位置。索引目录只读时程序会自动降级，不影响打标，只是少了缓存加速。

详见 [dedup-and-state.md](dedup-and-state.md)。

## 环境变量

| 变量 | 作用 |
|---|---|
| `AITAG_API_KEY` | 全局模型 key |
| `AITAG_API_KEY_<模型名>` | 指定模型的 key，覆盖全局 |
| `AITAG_ENDPOINT_<模型名>` | 指定模型的 endpoint |
| `AITAG_NAS_HOST` | NAS 地址 |
| `AITAG_NAS_USER` | NAS 账号 |
| `AITAG_NAS_PASSWORD` | NAS 密码 |
| `AITAG_NAS_SHARE` | NAS 共享名 |
| `AITAG_INDEX_DB` | 去重状态索引文件路径，覆盖 `index_db` |

`<模型名>` 的转换规则：**转大写，非字母数字替换成下划线**。

```
my-model.v2  →  AITAG_API_KEY_MY_MODEL_V2
my-model             →  AITAG_API_KEY_MY_MODEL
```

### 示例：完全不落盘密钥

```bash
export AITAG_API_KEY="sk-xxxx"
export AITAG_NAS_PASSWORD="nas-password"

python3 -m ai_tag.cli tag --model my-vision-model --remote photos/2026 -r
```

这样 `config.json` 里可以只留 endpoint 和账号，密钥全在环境变量里。

## 常见网关配置

### OpenAI 官方

```json
{
  "models": {
    "gpt-4o": {
      "endpoint": "https://api.openai.com/v1",
      "model": "gpt-4o",
      "vision": true
    }
  }
}
```

### 任意自建 / 中转网关

只要兼容 `/chat/completions` 且支持 `image_url` 类型的 base64 输入，就能直接用：

```json
{
  "models": {
    "my-model": {
      "endpoint": "https://tokenhub.example.com/v1",
      "model": "some-vision-model",
      "vision": true,
      "extra": { "temperature": 0.2 }
    }
  }
}
```

先用 `python3 -m ai_tag.cli models` 确认配置被正确读到（会显示 endpoint 和 key 是否已配置）。

## 排查

| 现象 | 原因 |
|---|---|
| `ConfigError: 未知模型 xxx` | `--model` 的名字与 `models` 里的 key 不一致 |
| `ConfigError: 模型 xxx 未配置 api_key` | 配置和环境变量都没给 key |
| 404 / `Invalid URL` | `endpoint` 少了或多了 `/v1` |
| 401 | key 不对，或网关要求额外的鉴权头（后者需继承 `OpenAIChatClient` 自定义） |
| NAS 报 `No route to host` | 见下文；程序会自动降级到 SMB1 重试一次 |
