# 贡献指南

感谢愿意帮忙。这个项目面向实际使用者（主要是摄影师），所以判断改动的标准是：**能不能让一个不懂编程的摄影师少踩一个坑**。

## 报问题

在提 issue 前，先确认：

- [ ] 用的是最新代码
- [ ] 跑过 `python3 -m ai_tag.cli models`，配置被正确读到
- [ ] 看过 [docs/faq.md](docs/faq.md)

提 issue 时请带：

- 操作系统与 Python 版本
- 完整命令（**去掉 API key 和 NAS 密码**）
- 完整报错信息
- 出问题的那张照片的格式（扩展名即可，不需要照片本身）

> 千万不要在 issue 里贴 `config.json` 内容，里面有你的密钥。

## 提 PR

### 环境准备

```bash
git clone https://github.com/<你的用户名>/ai-photo-tagger.git
cd ai-photo-tagger
pip install -e ".[dev]"
```

### 提交前必做

```bash
# 全部测试必须通过
python3 -m unittest discover -s tests -v
```

### 代码约定

- **保持零重依赖**：核心功能只用 `requests`。新增依赖必须有充分理由，且要放进 `pyproject.toml` 的 optional-dependencies
- **不破坏分层**：`xmp_tag` 不认识标签语义，`storage` 不认识 XMP，`tasks` 不认识协议细节
- **新功能配测试**：测试不能依赖真实 API key 或 NAS（用 mock）
- **错误信息要写人话**：报错里带上是哪个文件、哪个操作、可能的原因。用户是摄影师，不是程序员
- **敏感信息零容忍**：测试里不要写真实 IP、真实账号、真实密钥

### 特别欢迎的贡献

| 方向 | 说明 |
|---|---|
| 新存储协议 | WebDAV / AFP / S3、坚果云等，实现 `FileAccess` 子类 |
| 新图片格式 | AVIF、JXL 的内嵌写入 |
| prompt 优化 | 针对不同题材（人像/风光/纪实）的分类 prompt |
| 中文标签质量 | 现有 prompt 输出的中文标签偶尔偏长，需要更适合关键词面板的短词 |
| 文档纠错 | 特别是"我照文档做但卡在某一步"的经验 |

### 不太可能接受的

- 引入重型依赖（ImageMagick、OpenCV、数据库 ORM）
- 把标签存到自有数据库而不写 XMP（违背项目核心取舍）
- 破坏 `ai/` 前缀约定的改动
- 需要修改 RAW 原文件的实现

## 提交信息

用简洁的英文祈使句：

```
fix: PNG iTXt block length calculation
feat: add WebDAV storage backend
docs: clarify domain field for local NAS accounts
test: cover SMB1 upload fallback
```

## 分支与合并

- 从 `main` 切功能分支：`feat/webdav-backend`
- 一个 PR 只做一件事
- 改动面向用户时，同步更新 README 或对应文档

## 许可

提交的代码默认以 [MIT](LICENSE) 授权。
