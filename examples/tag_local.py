#!/usr/bin/env python3
"""
示例：给本地目录的照片批量打标签。

运行前：
    cp ai_tag/config.example.json ai_tag/config.json    # 填好 endpoint
    export AITAG_API_KEY="你的密钥"

    python3 examples/tag_local.py ~/Pictures/wedding
"""

import sys
from pathlib import Path

from ai_tag import ImageRef, create_task, run_task

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".arw", ".nef", ".cr2", ".cr3",
              ".heic", ".webp", ".tif", ".tiff", ".dng"}


def main() -> int:
    if len(sys.argv) < 2:
        print("用法：python3 examples/tag_local.py <照片目录> [模型名]")
        return 2

    root = Path(sys.argv[1]).expanduser()
    model = sys.argv[2] if len(sys.argv) > 2 else "deepseek-v4.1-flash"

    if not root.is_dir():
        print(f"目录不存在：{root}")
        return 2

    files = [p for p in sorted(root.rglob("*"))
             if p.is_file() and p.suffix.lower() in IMAGE_EXTS]
    if not files:
        print(f"{root} 下没有找到图片")
        return 2

    print(f"共 {len(files)} 张，模型 {model}")

    task = create_task(model, [ImageRef(local=str(p)) for p in files])

    def on_progress(p: dict) -> None:
        print(f"\r  已完成 {p['done']}/{p['total']}"
              f"  成功 {p['succeeded']}  失败 {p['failed']}", end="", flush=True)

    run_task(task, progress_cb=on_progress)
    print()

    print(f"\n完成：成功 {len(task.results)}，失败 {len(task.failures)}")
    for r in task.results:
        where = "、".join(r.get("writeback_targets", [])) or "未回写"
        print(f"  ✓ {Path(r['image_path']).name}  {r['tags']}  →  {where}")
    for f in task.failures:
        print(f"  ✗ {f.get('local')}  {f['error']}")
    print(f"\n汇总：{task.summary_path}")

    return 0 if not task.failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
