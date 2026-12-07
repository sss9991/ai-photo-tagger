#!/usr/bin/env python3
"""把仓库根的 ai_tag 包同步进 Skill 目录，使 Skill 自包含。

Skill 上传到 Agent 开放市场时，平台只打包 skill/ai-photo-tagger/ 这一个目录，
且**只允许两级目录结构**（根目录/二级目录/文件）。因此核心包必须直接放在
skill 根下：`ai-photo-tagger/ai_tag/*.py` 合法，而 `ai-photo-tagger/vendor/ai_tag/*.py`
是三层，会被判为「目录层级超限」而拒绝。

文件清单**自动发现**，不写死：源目录下所有 .py 加上 config.example.json
与 requirements.txt 都同步。早期版本用写死的白名单，新增 imageprep.py 后
漏同步，Skill 包在平台上一 import 就崩——这类遗漏是静默的，所以改成推导。

用法：
    python3 tools/sync_skill_package.py          # 同步
    python3 tools/sync_skill_package.py --check  # 只校验（CI 用），不一致退出码 1
"""

from __future__ import annotations

import argparse
import filecmp
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "ai_tag"
DST = ROOT / "skill" / "ai-photo-tagger" / "ai_tag"

# 额外要带上的非 .py 文件
EXTRA = ["config.example.json", "requirements.txt"]

# 仓库 docs/ 中需要同时放进 Skill references/ 的文档。
# 早期只在 docs 里写文档、Skill 包里引用了不存在的文件，这里显式管理。
REFERENCE_DOCS = ["dedup-and-state.md"]

# 绝不随包分发：用户私有配置
EXCLUDE = {"config.json"}


def expected_files() -> list[str]:
    """要同步的文件名清单，从源目录推导，避免新增模块被漏掉。"""
    names = sorted(p.name for p in SRC.iterdir()
                   if p.is_file() and p.suffix == ".py")
    for name in EXTRA:
        if (SRC / name).is_file() and name not in names:
            names.append(name)
    return [n for n in names if n not in EXCLUDE]


def ref_src(name: str) -> Path:
    return ROOT / "docs" / name


def ref_dst(name: str) -> Path:
    return ROOT / "skill" / "ai-photo-tagger" / "references" / name


def missing_refs() -> list[str]:
    """references 文档是否缺失或内容不同。"""
    bad = []
    for name in REFERENCE_DOCS:
        s, d = ref_src(name), ref_dst(name)
        if not s.is_file():
            bad.append(f"references/{name}（docs 源缺失）")
        elif not d.is_file() or not filecmp.cmp(s, d, shallow=False):
            bad.append(f"references/{name}（目标缺失或内容不同）")
    return bad


def missing_or_diff() -> list[str]:
    """返回不一致的文件名列表；空列表表示已同步。"""
    bad: list[str] = []
    for name in expected_files():
        s = SRC / name
        d = DST / name
        if not s.is_file():
            bad.append(f"{name}（源缺失）")
        elif not d.is_file():
            bad.append(f"{name}（目标缺失）")
        elif not filecmp.cmp(s, d, shallow=False):
            bad.append(f"{name}（内容不同）")
    return bad


def extras_in_dst() -> list[str]:
    """目标目录里多出来的、不该存在的文件。"""
    allowed = set(expected_files())
    return sorted(p.name for p in DST.iterdir()
                  if p.is_file() and p.name not in allowed)


def check_depth(base: Path, max_subdirs: int = 1) -> list[str]:
    """检查 base 下是否有超过 max_subdirs 层子目录的文件。

    平台口径：zip 根目录即「根目录」，只允许一级子目录，
    即合法形态为 `文件` 或 `一级子目录/文件`。
    """
    over: list[str] = []
    for p in base.rglob("*"):
        if p.is_file():
            subdirs = len(p.relative_to(base).parts) - 1
            if subdirs > max_subdirs:
                over.append(f"{p.relative_to(base)}（{subdirs} 层子目录）")
    return over


def sync() -> None:
    names = expected_files()
    DST.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copy2(SRC / name, DST / name)
    for name in extras_in_dst():
        (DST / name).unlink()
    for name in REFERENCE_DOCS:
        ref_dst(name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ref_src(name), ref_dst(name))
    print(f"已同步 {len(names)} 个文件 → {DST.relative_to(ROOT)}"
          f"，{len(REFERENCE_DOCS)} 份参考文档 → references/")


def main() -> int:
    ap = argparse.ArgumentParser(description="同步 ai_tag 到 Skill 目录")
    ap.add_argument("--check", action="store_true", help="只检查，不写入")
    args = ap.parse_args()

    skill_dir = ROOT / "skill" / "ai-photo-tagger"
    names = expected_files()

    if args.check:
        rc = 0
        bad = missing_or_diff() + missing_refs()
        if bad:
            print("Skill 目录与 ai_tag 不一致：", file=sys.stderr)
            for b in bad:
                print(f"  - {b}", file=sys.stderr)
            print("请运行 python3 tools/sync_skill_package.py 修复。", file=sys.stderr)
            rc = 1
        else:
            print(f"包内容一致，共 {len(names)} 个文件。")

        extra = extras_in_dst()
        if extra:
            print("Skill 目录存在多余文件：", file=sys.stderr)
            for e in extra:
                print(f"  - {e}", file=sys.stderr)
            rc = 1

        over = check_depth(skill_dir, 1)
        if over:
            print("发现超过一级子目录（开放市场会拒收）：", file=sys.stderr)
            for o in over:
                print(f"  - {o}", file=sys.stderr)
            rc = 1
        else:
            print("目录层级合规：最多 1 层子目录。")
        return rc

    sync()
    over = check_depth(skill_dir, 1)
    if over:
        print("警告：仍存在超过一级的子目录：", file=sys.stderr)
        for o in over:
            print(f"  - {o}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
