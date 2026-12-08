# 命令行速查（按用途分类）

本文只收录**本项目代码、脚本和文档中实际出现过的命令**，不补充通用教程里的其它命令。
项目自带 CLI 的完整参数说明见 [cli-reference.md](cli-reference.md)，本文给出速查表与开发环境命令。

约定：

- 示例中的 `M` 是配置里 `models` 的 key；`~/Pictures` 是本地目录示例；`192.0.2.10` 是 RFC 5737 保留地址，仅用于文档示例。
- 除特别说明外，命令在仓库根目录 `ai-photo-tagger/` 下执行。
- 平台标注：`跨平台` 指 Python / 命令本身通用；`macOS / Linux` 指 POSIX shell 环境；`仅 macOS` 等表示单一平台。

---

## 一、项目自带 CLI

### 1.1 主程序 `ai_tag`

| 命令格式 | 典型示例 | 说明 | 平台 |
|---|---|---|---|
| `python3 -m ai_tag.cli <子命令> [参数]` | `python3 -m ai_tag.cli models` | 推荐方式，仓库根目录运行 | 跨平台 |
| `python3 ai_tag/cli.py <子命令> [参数]` | `python3 ai_tag/cli.py models` | 直接运行文件 | 跨平台 |
| `ai-tag <子命令> [参数]` | `ai-tag models` | 包安装后的入口，来自 `pyproject.toml` 的 `[project.scripts]` | 跨平台 |
| `python3 -m ai_tag.cli --version` | 输出 `ai_tag 1.5.1` | 版本自证，确认跑的是哪一版 | 跨平台 |

子命令与参数速查：

| 子命令 | 参数 | 必填 | 含义 |
|---|---|---|---|
| `models` | `-v`, `--verbose` | 否 | 显示实际读取的配置路径与全部候选位置 |
| `nas-test` | `--remote-dir` | 否 | 要列举的远程目录，相对 share 根；留空为根目录 |
| | `--share` | 否 | 临时覆盖配置里的共享名 |
| | `--write-test` | 否 | 写探针文件再读回校验 |
| | `--local-probe` | 否 | 探针本地路径，默认 `/tmp/ai_tag_probe.txt` |
| `tag` | `--model` | **是** | 使用哪个模型，取值为 `models` 的 key |
| | `--dir` | 二选一 | 本地目录 |
| | `--remote` | 二选一 | NAS 远程目录，相对 share 根 |
| | `-r`, `--recursive` | 否 | 递归扫描所有子目录；不加只处理这一层 |
| | `--include-raw` | 否 | 把相机源文件（ARW/NEF/CR2/CR3/DNG 等）也纳入；默认只扫 JPG/JPEG。与 `--raw-only` 互斥 |
| | `--raw-only` | 否 | 只处理相机源文件，跳过 JPG/JPEG 等；与 `--include-raw` 互斥 |
| | `--include-tagged` | 否 | 把已打标的图片也纳入；默认自动排除 |
| | `--dry-run` | 否 | 只列出将处理的文件，不调模型、不写 XMP |
| | `--max-size`, `--max-size-edge` | 否 | 缩略图长边上限；`original` / `0` 为原尺寸，默认取配置（1536） |
| | `--no-writeback` | 否 | 只生成汇总 JSON，不回写 XMP |
| | `--overwrite-desc` | 否 | 用 AI 描述覆盖已有描述（默认只在空时写） |
| `doctor` | 无 | — | 环境自检：依赖 / 配置 / 尺寸处理 / 回写目标 |
| `status` | `--dir` | 否 | 本地目录；不传只显示索引状态分布 |
| | `-r`, `--recursive` | 否 | 递归统计子目录 |
| `reindex` | `--dir` | **是** | 要重建索引的本地目录 |
| | `-r`, `--recursive` | 否 | 递归处理子目录 |

典型示例：

```bash
python3 -m ai_tag.cli doctor
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --dry-run
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --include-raw
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --raw-only
python3 -m ai_tag.cli tag --model M --dir ~/Pictures -r --max-size 1024
python3 -m ai_tag.cli tag --model M --remote photos/2026 -r
python3 -m ai_tag.cli status --dir ~/Pictures -r
python3 -m ai_tag.cli reindex --dir ~/Pictures -r
```

> 处理本地 RAW 时会自动复用同目录同名、已打标的 JPG 结果（不调模型）；
> 详见 [upload-and-raw.md](upload-and-raw.md#复用同目录同名-jpg-的结果)。

### 1.2 XMP 工具 `xmp_tag.py`

运行方式：`python3 ai_tag/xmp_tag.py <子命令> [参数]`

| 子命令 | 参数 | 必填 | 含义 |
|---|---|---|---|
| `scan` | `--root` | **是** | 要扫描的目录 |
| | `--out` | 否 | 输出索引 CSV，默认 `index.csv` |
| `apply` | `--root` | **是** | 图片根目录 |
| | `--tags` | **是** | 标签 TSV 文件 |
| | `--dry-run` | 否 | 只打印，不写文件 |
| | `--embed` | 否 | JPEG/TIFF 用 exiftool 嵌入 |
| | `--overwrite-desc` | 否 | 覆盖已有描述 |
| | `--limit` | 否 | 只处理前 N 张，默认 0（全部） |
| `search` | `--index` | **是** | `scan` 生成的 CSV |
| | `--query` | **是** | 查询词，可重复传入 |
| | `--mode` | 否 | `any` / `all`，默认 `all` |
| | `--top` | 否 | 返回条数，默认 20 |
| `show` | `--file` | **是** | 查看单张图的标签 |

### 1.3 维护脚本 `tools/`

| 命令格式 | 说明 |
|---|---|
| `python3 tools/sync_skill_package.py` | 把 `ai_tag/*.py` 与参考文档同步到 Skill 目录 |
| `python3 tools/sync_skill_package.py --check` | 只检查一致性，不写入；不一致时退出码 1 |
| `python3 tools/verify_upload_size.py` | 起本地 mock 网关，端到端验证上传尺寸与 RAW sidecar 回写目标 |

后两个脚本无其它命令行参数。

---

## 二、文件与目录操作

| 命令格式 | 项目中的典型示例 | 关键参数 | 平台 |
|---|---|---|---|
| `cd <目录>` | `cd ai-photo-tagger` | 进入仓库根目录 | 跨平台 |
| `mkdir -p <目录>` | `mkdir -p ~/.ai_photo_tagger` | `-p`：父目录不存在时一并创建，已存在不报错 | macOS / Linux |
| `cp <源> <目标>` | `cp ai_tag/config.example.json ai_tag/config.json` | 复制文件，用于落地配置模板 | 跨平台 |
| `cp -r <源> <目标>` | `cp -r skill/ai-photo-tagger ~/.claude/skills/` | `-r`：递归复制目录 | macOS / Linux |
| `ls -la <目录>` | `ls -la ~/Pictures/shoot/` | `-l` 详细列表，`-a` 含隐藏文件 | macOS / Linux |
| `ls <文件>` | `ls photo.xmp` | 确认 RAW 的 sidecar 已生成 | 跨平台 |

---

## 三、文本查看与搜索

| 命令格式 | 项目中的典型示例 | 关键参数 | 平台 |
|---|---|---|---|
| `cat <文件>` | `cat output/task_*_summary.json` | 输出文件内容，支持通配符 | 跨平台 |
| `cat > <文件> <<'EOF'` | `cat > ~/.ai_photo_tagger/config.json <<'EOF'` | heredoc 写多行配置；`'EOF'` 阻止变量展开 | macOS / Linux |
| `cat <文件> \| python3 -c "<脚本>"` | `cat output/task_*_summary.json \| python3 -c "..."` | 把内容交给 Python 解析 JSON | 跨平台 |
| `tail -f <文件>` | `tail -f tag.log` | `-f`：持续跟踪追加内容 | macOS / Linux |
| `grep <模式>` | `ps aux \| grep ai_tag_cli` | 过滤文本行，常与管道组合使用 | macOS / Linux |

---

## 四、权限管理

| 命令格式 | 项目中的典型示例 | 关键参数 | 平台 |
|---|---|---|---|
| `chmod +w <文件>` | 回写失败但打标成功时，处理只读文件 | `+w`：添加写权限 | macOS / Linux |

> 这是项目排障文档中给出的唯一权限命令。其它权限问题请按操作系统自身机制处理。

---

## 五、进程管理

| 命令格式 | 项目中的典型示例 | 关键参数 | 平台 |
|---|---|---|---|
| `ps aux \| grep ai_tag_cli` | 查看后台打标进程 | `aux`：列出全部进程 | macOS / Linux |
| `python3 ... -r > tag.log 2>&1 &` | `python3 "$SKILL_DIR/scripts/ai_tag_cli.py" tag --model vision --dir ... -r > /tmp/tag.log 2>&1 &` | `&` 后台运行；`>` 重定向输出；`2>&1` 合并错误输出 | macOS / Linux（POSIX shell） |
| `Ctrl+C` | 中断打标 | 已写完 XMP 的照片保留结果，不会留下写一半的文件 | 跨平台 |
| `<命令> \|\| echo "提示"` | `python3 -m ai_tag.cli tag ... -r \|\| echo "有失败，看日志"` | 用退出码判断是否有失败 | macOS / Linux（POSIX shell） |

---

## 六、网络检查

| 命令格式 | 项目中的典型示例 | 关键参数 | 平台 |
|---|---|---|---|
| `ping -c 3 <主机>` | `ping -c 3 192.0.2.10` | `-c 3`：发 3 个包后停止 | macOS / Linux；Windows 的选项不同 |
| `nc -vz <主机> <端口>` | `nc -vz 192.0.2.10 445` | `-v` 详细输出，`-z` 只探测不发送数据 | macOS / Linux |
| `smbutil view -N //账号@IP` | `smbutil view -N //账号@192.0.2.10` | `-N`：不提示密码，直接列共享 | 仅 macOS |
| `smbclient -L //IP -U 账号` | `smbclient -L //192.0.2.10 -U 账号` | `-L` 列共享，`-U` 指定用户名 | Linux，需另外安装 smbclient |

网络连通确认后，再用 `python3 -m ai_tag.cli nas-test --remote-dir "" --share Home1` 验证协议与凭据。

---

## 七、版本控制

| 命令格式 | 项目中的典型示例 | 关键参数 | 平台 |
|---|---|---|---|
| `git clone <仓库地址>` | `git clone https://github.com/<你的用户名>/ai-photo-tagger.git` | 克隆仓库 | 跨平台 |

提交信息前缀约定（来自 `CONTRIBUTING.md`，非命令）：

| 前缀 | 用途 | 项目示例 |
|---|---|---|
| `fix:` | 修复问题 | `fix: PNG iTXt block length calculation` |
| `feat:` | 新功能 | `feat: add WebDAV storage backend` |
| `docs:` | 文档 | `docs: clarify domain field for local NAS accounts` |
| `test:` | 测试 | `test: cover SMB1 upload fallback` |

---

## 八、环境与依赖

| 命令格式 | 项目中的典型示例 | 关键参数 / 说明 | 平台 |
|---|---|---|---|
| `python3 -m pip install pillow` | 安装必需的图像依赖 | 用 `python3 -m pip` 保证装到当前解释器 | 跨平台 |
| `python3 -m pip install smbprotocol pysmb` | 安装 NAS（SMB）依赖 | 可选，按需安装 | 跨平台 |
| `python3 -m pip install rawpy` | 安装 RAW 全解码依赖 | 可选，不装时走内嵌 JPEG 预览 | 跨平台 |
| `pip install -e .` | 可编辑安装核心包 | 开发模式，改源码即时生效 | 跨平台 |
| `pip install -e ".[nas]"` | 含 NAS 支持的可编辑安装 | 额外依赖 `smbprotocol` / `pysmb` | 跨平台 |
| `pip install -e ".[dev]"` | 含开发依赖的可编辑安装 | 见 `CONTRIBUTING.md` | 跨平台 |
| `brew install exiftool` | 安装 exiftool | exiftool 不是 Python 依赖 | 仅 macOS |
| `export AITAG_API_KEY="..."` | 注入模型密钥 | 密钥走环境变量，不写进 `config.json` | macOS / Linux |
| `export AITAG_NAS_PASSWORD="..."` | 注入 NAS 密码 | 同上 | macOS / Linux |
| `export AI_TAG_HOME=/path/to/ai-photo-tagger` | Skill 找不到包时指定仓库位置 | 配合 Skill 入口使用 | macOS / Linux |
| `AITAG_CONFIG=<路径>` | 指定配置文件路径 | 配置查找链的第一优先级 | 跨平台 |

> 历史示例：`pip install requests` 出现在早期 FAQ 中。自 v1.1.0 起 HTTP 走标准库，`requests` 已不再是依赖，不要照抄。

---

## 九、测试与验证

| 命令格式 | 项目中的典型示例 | 说明 |
|---|---|---|
| `python3 -m unittest discover -s tests -v` | 见 `CONTRIBUTING.md` | 运行完整单元测试 |
| `python3 -m pytest tests/ -q` | 见 `docs/dedup-and-state.md` | 含 `media_id` 稳定性、XMP 权威判定等用例 |
| `python3 tools/verify_upload_size.py` | 见 `README.md` | 端到端验证上传尺寸与 sidecar 回写 |
| `python3 tools/sync_skill_package.py --check` | 见 `tools/` 章节 | 检查 Skill 包内容一致性与层级合规 |
| `python3 -m ai_tag.cli doctor` | 见 `cli-reference.md` | 运行环境 / 依赖 / 配置 / 模型自检 |

---

## 十、XMP 标签核验（exiftool）

exiftool 需单独安装（macOS 用上文的 `brew install exiftool`），不属于 Python 依赖。

| 命令格式 | 项目中的典型示例 | 关键参数 | 平台 |
|---|---|---|---|
| `exiftool -XMP-dc:Subject <文件>` | `exiftool -XMP-dc:Subject photo.jpg` | 读取关键词列表 | 跨平台（需安装） |
| `exiftool -XMP-dc:Subject -XMP-dc:Description -XMP-ai:model -XMP-ai:taggedAt <文件>` | 核验 AI 写入的全部字段 | 多字段一次列出 | 跨平台（需安装） |
| `exiftool -XMP-dc:Subject-=ai/婚礼 <文件>` | `exiftool -XMP-dc:Subject-=ai/婚礼 photo.jpg` | `-=` 从列表中删除指定值 | 跨平台（需安装） |
| `exiftool -XMP-dc:Subject <sidecar>` | `exiftool -XMP-dc:Subject photo.xmp` | 核验 RAW 的 sidecar 文件 | 跨平台（需安装） |

---

## 十一、平台差异速查

| 命令 / 写法 | macOS | Linux | Windows |
|---|---|---|---|
| `python3 -m pip` | 可用，推荐 | 可用，推荐 | 可用，注意解释器差异 |
| `python3 -m ai_tag.cli` | 可用 | 可用 | 可用 |
| `~` 家目录展开 | 可用 | 可用 | POSIX shell 可用 |
| `mkdir -p` / `cp -r` / `ls -la` | 可用 | 可用 | 项目未提供替代命令 |
| `tail -f` / `grep` / `ps aux` | 可用 | 可用 | 项目未提供替代命令 |
| `ping -c 3` | 可用 | 可用 | 选项不同，需按系统调整 |
| `nc -vz` | 可用 | 可用 | 需额外工具 |
| `smbutil view -N` | 可用 | 不适用 | 不适用 |
| `smbclient -L` | 需安装 | 需安装 | 项目未提供 |
| `chmod +w` | 可用 | 可用 | 用文件属性处理 |
| `brew install exiftool` | 可用 | 用系统包管理器 | 项目未提供 |
| `Ctrl+C` 中断 | 可用 | 可用 | 可用 |

> 本表只说明项目文档中出现的命令在各平台的适用性，未列出的替代命令不在本文收录范围。
