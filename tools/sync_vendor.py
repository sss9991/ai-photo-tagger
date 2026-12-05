#!/usr/bin/env python3
"""把仓库根的 ai_tag 包同步进 Skill 目录，使 Skill 自包含。

Skill 上传到 Agent 平台时，平台只打包 skill/ai-photo-tagger/ 这一个目录。
若其中没有 ai_tag，脚本在平台沙箱里会 ImportError。
因此仓库维护时需要保持两份一致，本脚本负责这件事。

用法：
    python3 tools/sync_vendor.py          # 同步
    python3 tools/sync_vendor.py --check  # 只校验是否一致（CI 用），不一致退出码 1
"""

from __future__ import annotations

import argparse
import filecmp
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "ai_tag"
DST = ROOT / "skill" / "ai-photo-tagger" / "vendor" / "ai_tag"

# 只复制运行必需的文件；config.json 属于用户私有配置，绝不随包分发
INCLUDE = [
    "__init__.py",
    "config.py",
    "models.py",
    "storage.py",
    "tasks.py",
    "writeback.py",
    "xmp_tag.py",
    "cli.py",
    "config.example.json",
    "requirements.txt",
]


def missing_or_diff() -> list[str]:
    """返回不一致的文件名列表；空列表表示已同步。"""
    bad: list[str] = []
    for name in INCLUDE:
        s = SRC / name
        d = DST / name
        if not s.is_file():
            bad.append(f"{name}（源缺失）")
        elif not d.is_file():
            bad.append(f"{name}（目标缺失）")
        elif not filecmp.cmp(s, d, shallow=False):
            bad.append(f"{name}（内容不同）")
    return bad


def sync() -> None:
    DST.mkdir(parents=True, exist_ok=True)
    for name in INCLUDE:
        shutil.copy2(SRC / name, DST / name)
    # 清掉可能残留的多余文件
    for p in DST.iterdir():
        if p.is_file() and p.name not in INCLUDE:
            p.unlink()
    print(f"已同步 {len(INCLUDE)} 个文件 → {DST.relative_to(ROOT)}")


def main() -> int:
    ap = argparse.ArgumentParser(description="同步 ai_tag 到 Skill vendor 目录")
    ap.add_argument("--check", action="store_true", help="只检查，不写入")
    args = ap.parse_args()

    if args.check:
        bad = missing_or_diff()
        if bad:
            print("Skill vendor 与 ai_tag 不一致：", file=sys.stderr)
            for b in bad:
                print(f"  - {b}", file=sys.stderr)
            print("请运行 python3 tools/sync_vendor.py 修复。", file=sys.stderr)
            return 1
        print(f"一致，共 {len(INCLUDE)} 个文件。")
        return 0

    sync()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
