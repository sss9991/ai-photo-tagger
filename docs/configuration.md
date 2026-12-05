# 配置说明

配置文件是 `ai_tag/config.json`，从 `config.example.json` 复制而来。
**任何情况下都不要把 `config.json` 提交进仓库**（已在 `.gitignore` 中）。

## 优先级

配置有三个来源，**从低到高**：

1. 代码内置默认值
2. `ai_tag/config.json`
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
    "host": "192.168.1.10",
    "user": "your-account",
    "password": "",
    "share": "photo",
    "port": 445,
    "domain": ""
  },
  "batch_size": 8,
  "concurrency": 1,
  "output_dir": "output"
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
| `concurrency` | 1 | 并发数，调高前确认网关不限流 |
| `output_dir` | `output` | 结果汇总 JSON 与临时文件目录 |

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

`<模型名>` 的转换规则：**转大写，非字母数字替换成下划线**。

```
deepseek-v4.1-flash  →  AITAG_API_KEY_DEEPSEEK_V4_1_FLASH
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
