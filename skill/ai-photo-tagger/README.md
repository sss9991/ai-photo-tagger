# ai-photo-tagger

用视觉大模型批量给照片打标签，并把结果写回照片的 XMP 元数据——
Lightroom、Adobe Bridge、digiKam 都能直接读到。

## 安装

```bash
SKILL_DIR=~/.claude/skills/ai-photo-tagger    # 换成你的 skills 目录

# 依赖
pip install requests                 # 核心
pip install smbprotocol pysmb        # 直连 NAS 时才需要

# 让脚本能找到 ai_tag 包
export AI_TAG_HOME=/path/to/ai-photo-tagger

# 或者把包装进 skill（离线安装）
mkdir -p "$SKILL_DIR/vendor"
cp -r /path/to/ai-photo-tagger/ai_tag "$SKILL_DIR/vendor/"
```

## 配置

```bash
mkdir -p ~/.ai_photo_tagger
cat > ~/.ai_photo_tagger/config.json <<'EOF'
{
  "models": {
    "vision": {
      "endpoint": "https://your-gateway.example.com/v1",
      "model": "your-vision-model",
      "vision": true
    }
  }
}
EOF

export AITAG_API_KEY="你的密钥"
```

验证：

```bash
python3 "$SKILL_DIR/scripts/ai_tag_cli.py" models
```

应看到 `key=✓`。

## 用

```bash
CLI="python3 $SKILL_DIR/scripts/ai_tag_cli.py"

# 先干跑
$CLI tag --model vision --dir ~/Pictures/wedding --recursive --dry-run

# 正式跑
$CLI tag --model vision --dir ~/Pictures/wedding --recursive

# NAS
$CLI nas-test --remote-dir "" --share photo      # 先验证
$CLI tag --model vision --remote photos/2026 -r
```

## 目录

```
ai-photo-tagger/
├── SKILL.md                      技能定义（agent 读这个）
├── config.template.json          配置模板
├── scripts/
│   └── ai_tag_cli.py             入口包装（自动定位包与配置）
└── references/
    ├── agent-usage.md            命令模板、输出格式、决策树
    └── troubleshooting.md        按现象排查
```

## 关键提醒

- `--recursive` / `-r` 递归子目录；不加只处理这一层
- 先 `--dry-run`，别上来就全量跑
- PNG 不生成 `.xmp` 文件，标签内嵌在 PNG 里（Adobe 规则，正常）
- RAW 只写 `.xmp` sidecar，原图不动
- 重复打标幂等，不会累积标签

完整文档见 [ai-photo-tagger 仓库](https://github.com/<你的用户名>/ai-photo-tagger)。
