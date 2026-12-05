#!/usr/bin/env python3
"""
ai_tag_cli.py —— Skill 的入口包装。

它做三件事，然后交给 ai_tag.cli 的 main()：

1. 定位 ai_tag 包（skill 根目录自带 / 兼容旧版 vendor / AI_TAG_HOME / 当前目录向上查找）
2. 定位配置文件（AITAG_CONFIG / ./ai_tag/config.json / ~/.ai_photo_tagger/config.json）
3. 让 --dry-run 等参数原样透传

为什么需要这层：Skill 被 agent 调用时工作目录不固定，不能假设用户站在
仓库根目录。这层包装保证「无论从哪个目录调用都能跑」。

包放在 skill 根目录下（`ai-photo-tagger/ai_tag/`）而非 `vendor/ai_tag/`，
是为了满足 Agent 开放市场的目录层级限制：只允许「根目录/二级目录/文件」，
`vendor/ai_tag/*.py` 是三层，会被判为超限。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent          # .../skill/ai-photo-tagger/


def _candidate_homes():
    """按优先级给出可能包含 ai_tag 包的目录。"""
    # 1) skill 根目录（发布包形态：ai-photo-tagger/ai_tag/）
    yield SKILL_DIR
    # 2) 旧版安装形态 vendor/ai_tag/，保留兼容，避免已装用户升级后失效
    yield SKILL_DIR / "vendor"
    # 3) 环境变量显式指定
    env = os.environ.get("AI_TAG_HOME", "").strip()
    if env:
        yield Path(env).expanduser()
    # 4) 从当前目录向上找 ai_tag/
    cur = Path.cwd().resolve()
    for p in [cur, *cur.parents]:
        yield p
    # 5) 从本脚本位置向上找（仓库内开发时）
    for p in [HERE, *HERE.parents]:
        yield p


def _find_package_home() -> Path:
    for home in _candidate_homes():
        try:
            if (home / "ai_tag" / "__init__.py").is_file():
                return home
        except OSError:
            continue
    raise SystemExit(
        "找不到 ai_tag 包。请任选一种方式：\n"
        "  1) 设置环境变量 AI_TAG_HOME=<包含 ai_tag/ 的目录>\n"
        "  2) 把 ai_tag/ 复制到本 skill 根目录下\n"
        "  3) 在 ai-photo-tagger 仓库根目录下运行"
    )


def _ensure_config(home: Path) -> None:
    """还没有任何配置文件时，生成一份模板到 ~/.ai_photo_tagger/config.json。

    只在完全没有配置时执行，绝不覆盖用户已有的配置。
    """
    if os.environ.get("AITAG_CONFIG", "").strip():
        return              # 用户显式指定了，不插手
    if (home / "ai_tag" / "config.json").is_file():
        return              # 仓库/包自带配置，不用管
    if (SKILL_DIR / "config.json").is_file():
        return              # 用户把配置放在 skill 根（SKILL.md 旁边），也算已配置
    target_dir = Path.home() / ".ai_photo_tagger"
    target = target_dir / "config.json"
    if target.is_file():
        return              # 已经有用户配置

    template = SKILL_DIR / "config.template.json"
    if not template.is_file():
        template = home / "ai_tag" / "config.example.json"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        if template.is_file():
            target.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
        sys.stderr.write(
            f"未找到配置，已生成模板：{target}\n"
            f"请填入模型 endpoint 与 model 后重新运行；"
            f"或设置 AITAG_CONFIG 指向你自己的配置文件。\n"
        )
    except OSError as exc:
        sys.stderr.write(f"生成配置模板失败（{exc}），请手动设置 AITAG_CONFIG。\n")


def main() -> int:
    home = _find_package_home()
    _ensure_config(home)
    if str(home) not in sys.path:
        sys.path.insert(0, str(home))

    try:
        from ai_tag.cli import main as _main
    except ImportError as exc:  # pragma: no cover - 环境问题
        raise SystemExit(f"导入 ai_tag.cli 失败：{exc}\n（已尝试的路径：{home}）")

    return int(_main())


if __name__ == "__main__":
    raise SystemExit(main())
