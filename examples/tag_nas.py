#!/usr/bin/env python3
"""
示例：给 NAS 上的照片打标签。

NAS 上的图片会：下载到临时目录 → 打标 → 回写 XMP → 原子上传回原路径。
上传是「先写临时文件再原子替换」，中途断网不会损坏原图。

运行前在 ai_tag/config.json 里配好 nas 段，或用环境变量：
    export AITAG_NAS_HOST=192.168.1.10
    export AITAG_NAS_USER=your-account
    export AITAG_NAS_PASSWORD=your-password
    export AITAG_NAS_SHARE=photo
    export AITAG_API_KEY=...

    python3 examples/tag_nas.py photos/2026 深一点的目录
"""

import sys
from pathlib import Path

from ai_tag import ImageRef, create_task, open_access, run_task

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".arw", ".nef", ".cr2", ".cr3",
              ".heic", ".webp", ".tif", ".tiff", ".dng"}


def collect(access, remote_dir: str, recursive: bool):
    """收集远程图片。recursive=True 时逐层向下。"""
    out, queue = [], [(remote_dir or "").strip("/")]
    while queue:
        cur = queue.pop(0)
        for f in sorted(access.list(cur), key=lambda x: x.name):
            if f.is_dir:
                if recursive and not f.name.startswith(".") and f.name not in ("@eaDir", "#recycle"):
                    queue.append(f.path)
            elif Path(f.name).suffix.lower() in IMAGE_EXTS:
                out.append(f.path)
    return out


def main() -> int:
    if len(sys.argv) < 2:
        print("用法：python3 examples/tag_nas.py <远程目录> [模型名]")
        return 2

    remote_dir = sys.argv[1]
    model = sys.argv[2] if len(sys.argv) > 2 else "deepseek-v4.1-flash"

    access = open_access()
    try:
        paths = collect(access, remote_dir, recursive=True)
        if not paths:
            print(f"NAS 目录 {remote_dir} 下没有找到图片")
            return 2

        print(f"共 {len(paths)} 张，模型 {model}")
        print("提示：结果会写回并覆盖 NAS 上的原图（原子替换）")

        task = create_task(model, [ImageRef(remote=p) for p in paths])

        def on_progress(p: dict) -> None:
            print(f"\r  已完成 {p['done']}/{p['total']}"
                  f"  成功 {p['succeeded']}  失败 {p['failed']}", end="", flush=True)

        run_task(task, progress_cb=on_progress, access=access)
        print()

        print(f"\n完成：成功 {len(task.results)}，失败 {len(task.failures)}")
        for r in task.results:
            print(f"  ✓ {r['image_path']}  {r['tags']}")
        for f in task.failures:
            print(f"  ✗ {f.get('remote')}  {f['error']}")
    finally:
        access.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
