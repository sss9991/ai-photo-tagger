#!/usr/bin/env python3
"""
cli.py —— ai_tag 命令行入口。

用法：
    # 列出已配置模型
    python3 -m ai_tag.cli models

    # 测试 NAS 连通与读写（需先配好 config.json 或环境变量）
    python3 -m ai_tag.cli nas-test --remote-dir "photos"

    # 对本地目录批量打标签（只处理这一层）
    python3 -m ai_tag.cli tag --model my-vision-model --dir ~/Pictures

    # 递归扫描本地目录及其所有子目录（默认只打标 JPG/JPEG）
    python3 -m ai_tag.cli tag --model my-vision-model --dir ~/Pictures --recursive

    # 连相机源文件（ARW/NEF/CR2…）一起打标
    python3 -m ai_tag.cli tag --model my-vision-model --dir ~/Pictures -r --include-raw

    # 对 NAS 远程目录批量打标签（只处理这一层）
    python3 -m ai_tag.cli tag --model my-vision-model --remote photos/2026

    # 递归扫描 NAS 远程目录及其所有子目录
    python3 -m ai_tag.cli tag --model my-vision-model --remote photos/2026 --recursive
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, Optional

try:
    # 正常情况：作为包的一部分运行（python3 -m ai_tag.cli）
    from . import config as C
    from . import dedup as D
    from . import imageprep as I
    from . import models as M
    from . import preflight as P
    from . import storage as S
    from . import tasks as T
    from . import xmp_tag as X
    from . import __version__ as AI_TAG_VERSION
except ImportError:
    # 兜底：直接 python3 cli.py 运行时，把 cli.py 所在目录加入 sys.path，
    # 然后用「模块名」导入同目录下的兄弟模块（不依赖目录名叫 ai_tag）。
    _here = Path(__file__).resolve().parent
    if str(_here) not in sys.path:
        sys.path.insert(0, str(_here))
    import config as C
    import dedup as D
    import imageprep as I
    import models as M
    import preflight as P
    import storage as S
    import tasks as T
    import xmp_tag as X

    try:
        from __init__ import __version__ as AI_TAG_VERSION  # 兜底
    except ImportError:                      # pragma: no cover
        AI_TAG_VERSION = "unknown"

# 扫描范围直接复用 xmp_tag 的格式定义，避免两处维护出现偏差
# （此前 cli 里少写了 cr2/orf/rw2 等，导致这些 RAW 扫不到）
IMAGE_EXTS = X.IMAGE_EXTS

# 默认只打标 JPG/JPEG（扩展名大小写不敏感）。相机源文件默认排除；
# 其余位图（png/tif/heic/webp…）也不在默认扫描范围内。
# IMAGE_EXTS 仍保留给写回/兼容逻辑使用，不要直接拿它当扫描白名单。
DEFAULT_SCAN_EXTS = {".jpg", ".jpeg"}


def scan_exts(include_raw: bool = False, raw_only: bool = False) -> set:
    """返回目录扫描时允许的扩展名集合（均为小写）。

    - 默认：仅 JPG/JPEG；
    - include_raw=True：JPG/JPEG 外加相机源文件（RAW）；
    - raw_only=True：只收相机源文件（RAW），跳过 JPG/JPEG 等非 RAW。
    raw_only 优先，且 CLI 层已限制它与 include_raw 不能同时传入。
    """
    if raw_only:
        return set(X.RAW_EXTS)
    exts = set(DEFAULT_SCAN_EXTS)
    if include_raw:
        exts |= X.RAW_EXTS
    return exts


@dataclass
class ScanStats:
    """一次扫描的统计信息。raw_skipped = 因默认规则被跳过的相机源文件数。"""
    raw_skipped: int = 0

# 递归时要跳过的目录：NAS / 操作系统的缩略图、回收站、索引库等，
# 这些目录里没有用户照片，扫进去只会拖慢速度、产生大量失败。
SKIP_DIRS = {
    "@eaDir",                 # 群晖缩略图/索引
    "#recycle",               # 群晖回收站
    "#snapshot", ".snapshot",  # 快照
    ".@__thumb",              # QNAP 缩略图
    "$RECYCLE.BIN",           # Windows 回收站
    "System Volume Information",
    ".thumbnails", ".thumbs", ".thumb",
    ".Trashes", ".Spotlight-V100", ".fseventsd", ".DocumentRevisions-V100",
    "__pycache__",
}


def _skip_dir(name: str) -> bool:
    """递归时是否跳过该目录（隐藏目录 + 已知系统垃圾目录）。"""
    return name.startswith(".") or name in SKIP_DIRS


def _skip_file(name: str) -> bool:
    """是否跳过该文件：隐藏文件 / macOS AppleDouble（._xxx.jpg）。

    AppleDouble 是同名文件的元数据伴生文件，不是真图片，打标必定失败。
    """
    return name.startswith(".")


def _iter_local_images(root: Path, recursive: bool,
                       include_raw: bool = False,
                       stats: Optional[ScanStats] = None,
                       raw_only: bool = False) -> Iterable[Path]:
    """遍历本地目录下需要打标的图片。

    recursive=False 时只扫当前一层（原有行为）；True 时递归所有子目录，
    并跳过隐藏目录与系统缩略图/回收站目录。

    默认只收 JPG/JPEG；include_raw=True 时才把相机源文件（RAW）也收进来；
    raw_only=True 时只收 RAW、跳过 JPG/JPEG。被默认规则跳过的 RAW 会记入
    stats.raw_skipped，供 CLI 给出提示。
    """
    if not root.exists():
        raise FileNotFoundError(f"目录不存在：{root}")
    if not root.is_dir():
        raise NotADirectoryError(f"不是目录：{root}")

    allowed = scan_exts(include_raw, raw_only)

    if recursive:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if not _skip_dir(d))
            for fn in sorted(filenames):
                if _skip_file(fn):
                    continue
                ext = Path(fn).suffix.lower()
                if ext in allowed:
                    yield Path(dirpath) / fn
                elif stats is not None and ext in X.RAW_EXTS:
                    stats.raw_skipped += 1
    else:
        for p in sorted(root.iterdir()):
            if not p.is_file() or _skip_file(p.name):
                continue
            ext = p.suffix.lower()
            if ext in allowed:
                yield p
            elif stats is not None and ext in X.RAW_EXTS:
                stats.raw_skipped += 1


def _iter_remote_images(access: "S.FileAccess", remote_dir: str,
                        recursive: bool,
                        on_scan: Optional[Callable[[int, str], None]] = None,
                        include_raw: bool = False,
                        stats: Optional[ScanStats] = None,
                        raw_only: bool = False
                        ) -> Iterable["S.RemoteFile"]:
    """遍历 NAS 远程目录下需要打标的图片。

    recursive=False 时只看该目录一层（原有行为）；True 时广度优先递归所有
    子目录，跳过隐藏目录与系统缩略图/回收站目录。on_scan(已找到数, 当前目录)
    用于给调用方做扫描进度提示。

    过滤规则与本地扫描一致：默认只收 JPG/JPEG，RAW 需 include_raw=True，
    raw_only=True 时只收 RAW。
    """
    base = (remote_dir or "").strip("/")
    queue = [base]
    found = 0
    allowed = scan_exts(include_raw, raw_only)
    while queue:
        cur = queue.pop(0)
        if on_scan:
            on_scan(found, cur)
        for f in sorted(access.list(cur), key=lambda x: x.name):
            if f.is_dir:
                if recursive and not _skip_dir(f.name):
                    queue.append(f.path)
            elif not _skip_file(f.name):
                ext = Path(f.name).suffix.lower()
                if ext in allowed:
                    found += 1
                    yield f
                elif stats is not None and ext in X.RAW_EXTS:
                    stats.raw_skipped += 1
    if on_scan:
        on_scan(found, "")


# ---------------------------------------------------------------- 进度显示

def _disp_width(s: str) -> int:
    """按终端显示宽度计算字符串长度（中文/全角算 2 列）。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
               for ch in s)


def _clip(s: str, width: int) -> str:
    """按显示宽度截断，超出部分用 … 结尾。"""
    if width <= 1 or _disp_width(s) <= width:
        return s
    out, used = [], 0
    for ch in s:
        w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if used + w > width - 1:
            break
        out.append(ch)
        used += w
    return "".join(out) + "…"


def _fmt_dur(seconds: float) -> str:
    """秒数格式化成 0:42 / 12:05 / 1:02:33。"""
    s = int(max(0, seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


class _ProgressReporter:
    """批量打标进度：在同一行实时刷新。

    显示内容：进度条 + 百分比 + 已完成/总数 + 成功 + 失败 + 剩余 +
    已用时间 + 预计剩余，并在开始处理每张时显示当前文件名。

    - 终端（tty）：用 \\r 原地刷新，不刷屏；
    - 重定向到文件/管道：改成每完成一张打一行，日志可读。
    """

    BAR_WIDTH = 22

    def __init__(self, total: int, stream=None) -> None:
        self.total = total
        self.stream = stream if stream is not None else sys.stdout
        self.tty = bool(getattr(self.stream, "isatty", lambda: False)())
        self.t0: Optional[float] = None

    def _bar(self, pct: float) -> str:
        filled = int(self.BAR_WIDTH * pct / 100.0)
        return "█" * filled + "░" * (self.BAR_WIDTH - filled)

    def _line(self, p: dict, elapsed: float) -> str:
        total = p.get("total") or self.total
        done = p.get("done", 0)
        pct = p.get("percent")
        if pct is None:
            pct = (done * 100.0 / total) if total else 0.0
        eta = ""
        if done and elapsed > 0 and done < total:
            eta = "  预计剩余 " + _fmt_dur(elapsed / done * (total - done))
        return (f"{self._bar(pct)} {pct:5.1f}%"
                f"  已完成 {done}/{total}"
                f"  成功 {p.get('succeeded', 0)}"
                f"  失败 {p.get('failed', 0)}"
                f"  剩余 {p.get('remaining', max(0, total - done))}"
                f"  已用 {_fmt_dur(elapsed)}{eta}")

    def __call__(self, p: dict) -> None:
        now = time.monotonic()
        if self.t0 is None:
            self.t0 = now
        elapsed = now - self.t0
        line = self._line(p, elapsed)

        if not self.tty:
            # 非终端：只在「一张处理完成」时输出一行，避免日志被刷爆
            if p.get("phase") == "done":
                self.stream.write("  " + line + "\n")
                self.stream.flush()
            return

        if p.get("phase") == "start" and p.get("current"):
            name = os.path.basename(str(p["current"]).replace("\\", "/"))
            cols = shutil.get_terminal_size((100, 24)).columns
            room = max(10, cols - _disp_width(line) - 10)
            line += "  ← 正在处理：" + _clip(name, room)
        self.stream.write("\r\x1b[K  " + line)
        self.stream.flush()

    def finish(self) -> None:
        if self.tty:
            self.stream.write("\n")
            self.stream.flush()


def cmd_models(args):
    cfg = C.load()
    if getattr(args, "verbose", False):
        path = C.config_path()
        print(f"配置文件：{path if path else '（未找到，使用内置示例）'}")
        if path is not None:
            print(f"    「models」段的模型：{', '.join(cfg.models)}")
        print("已检查的位置（按优先级）：")
        for cand in C._config_candidates():
            mark = "← 使用中" if path is not None and cand == path else ""
            print(f"    {cand} {'[存在]' if cand.is_file() else '[无]'} {mark}")
        print()
    for m in M.list_models(cfg):
        key = "✓" if m["has_key"] else "✗"
        print(f"{m['id']:<22} {m['display']:<20} vision={m['vision']} key={key}")
        print(f"    endpoint={m['endpoint'] or '(未配置)'}")
    return 0


def cmd_nas_test(args):
    cfg = C.load()
    try:
        access = S.open_access(cfg)
    except (C.ConfigError, S.StorageError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    try:
        share = args.share or cfg.nas.get("share", "")
        if not share:
            print("错误：未指定共享名，请用 --share Home1 或 --share Home2", file=sys.stderr)
            return 2
        access.share = share  # 覆盖 config.json 里的默认共享名
        print(f"连接 {cfg.nas['protocol']}://{cfg.nas['host']} share={share} ...")
        files = access.list(args.remote_dir)
        print(f"目录 {args.remote_dir or '/'} 下 {len(files)} 项：")
        for f in files[:20]:
            kind = "DIR" if f.is_dir else "FILE"
            print(f"  [{kind}] {f.name}  ({f.size} B)")
        # 读写测试：写一个探针文件再读回校验
        if args.write_test:
            probe_local = Path(args.local_probe)
            if not probe_local.exists():
                probe_local.parent.mkdir(parents=True, exist_ok=True)
                probe_local.write_text(
                    "ai_tag NAS 读写探针 " + __import__("datetime").datetime.now().isoformat() + "\n",
                    encoding="utf-8")
            probe = f"{args.remote_dir or ''}/_ai_tag_probe.txt"
            probe = probe.lstrip("/")
            access.upload(probe_local, probe)
            back = access.read_bytes(probe)
            ok = back == probe_local.read_bytes()
            print(f"写读探针：{'成功' if ok else '内容不一致'}（{share}/{probe}）")
        return 0
    except S.StorageError as exc:
        print(f"NAS 操作失败：{exc}", file=sys.stderr)
        return 1
    finally:
        access.close()


def cmd_tag(args):
    cfg = C.load()
    try:
        cfg.model(args.model)
    except C.ConfigError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    # 尺寸策略：命令行 > 配置 > 内置默认 1536
    # 注意 args.max_size 为 None 表示「没传」而不是「原尺寸」，
    # 用户要原尺寸需显式写 --max-size original 或 --max-size 0。
    try:
        if args.max_size is None:
            max_edge = cfg.max_edge
        else:
            max_edge = I.normalize_max_edge(args.max_size)
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    size_desc = ("原尺寸" if max_edge is None
                 else f"缩略图，长边 ≤ {max_edge}px")

    mode = "递归扫描（含所有子目录）" if args.recursive else "仅扫描当前目录（不含子目录）"
    scan_stats = ScanStats()
    images = []
    if args.dir:
        root = Path(args.dir).expanduser()
        print(f"扫描本地目录 {root} —— {mode}")
        try:
            for p in _iter_local_images(root, args.recursive,
                                        args.include_raw, scan_stats,
                                        raw_only=args.raw_only):
                images.append(T.ImageRef(local=str(p)))
        except (FileNotFoundError, NotADirectoryError) as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
    if args.remote is not None:      # 允许 --remote "" 表示 share 根目录
        print(f"扫描 NAS 目录 {args.remote or '/'} —— {mode}")
        try:
            access = S.open_access(cfg)
        except (C.ConfigError, S.StorageError) as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
        # 递归时逐目录列举可能较慢，给个原地刷新的扫描提示
        scan_tty = sys.stdout.isatty()

        def _on_scan(found, cur):
            if not scan_tty:
                return
            tail = f"（当前：{cur or '/'}）" if cur else ""
            sys.stdout.write(f"\r\x1b[K  已找到 {found} 张{tail}")
            sys.stdout.flush()

        try:
            for f in _iter_remote_images(access, args.remote,
                                         args.recursive, on_scan=_on_scan,
                                         include_raw=args.include_raw,
                                         stats=scan_stats,
                                         raw_only=args.raw_only):
                images.append(T.ImageRef(remote=f.path))
        except S.StorageError as exc:
            print(f"NAS 操作失败：{exc}", file=sys.stderr)
            return 1
        finally:
            if scan_tty:
                sys.stdout.write("\r\x1b[K")
                sys.stdout.flush()
            access.close()

    if scan_stats.raw_skipped and not args.raw_only:
        print(f"已排除 {scan_stats.raw_skipped} 个相机源文件（ARW/NEF/CR2…）；"
              "如需一起打标，加 --include-raw；如只处理源文件，加 --raw-only")

    # 去重过滤：XMP 是事实源，索引只是缓存。已打标图片默认排除，
    # 同一 media_id 的副本只保留一个代表。--include-tagged 可显式重打。
    index_path = Path(cfg.index_db).expanduser() if cfg.index_db else None
    index = D.Index(index_path)
    # 本地图按内容哈希判定；远程图本地不可读，只能按索引里的路径判定。
    # 分开跑避免远程相对路径恰好与本地文件同名时被误判为本地图。
    local_selection = D.dedupe(
        [Path(i.local) for i in images if i.local], index,
        include_tagged=args.include_tagged, is_remote=False)
    remote_selection = D.dedupe(
        [Path(i.remote) for i in images if i.remote], index,
        include_tagged=args.include_tagged, is_remote=True)
    selection = D.SelectionResult(
        selected=local_selection.selected + remote_selection.selected,
        skipped=local_selection.skipped + remote_selection.skipped,
        alias_groups={**local_selection.alias_groups,
                      **remote_selection.alias_groups})
    kept = {str(p) for p in selection.selected}
    images = [i for i in images if (i.local or i.remote) in kept]
    print(selection.summary())
    if selection.skipped:
        reasons: Dict[str, int] = {}
        for v in selection.skipped:
            key = "已打标" if v.status == D.STATUS_TAGGED else (
                  "重复副本" if v.status == "duplicate" else v.reason.split("（")[0])
            reasons[key] = reasons.get(key, 0) + 1
        for key, n in sorted(reasons.items(), key=lambda x: -x[1]):
            print(f"    跳过 {n} 张：{key}")
        if not args.include_tagged and any(v.status == D.STATUS_TAGGED
                                           for v in selection.skipped):
            print("    需要重打时加 --include-tagged")

    if not images:
        index.close()
        print("没有找到可打标签的图片", file=sys.stderr)
        if not args.recursive:
            print("提示：如果图片都在子目录里，加上 --recursive 递归扫描", file=sys.stderr)
        if scan_stats.raw_skipped and not args.include_raw and not args.raw_only:
            print("提示：目录里只有相机源文件，加 --include-raw 或 --raw-only 才能打标",
                  file=sys.stderr)
        if args.raw_only:
            print("提示：--raw-only 只处理相机源文件；如目录里是 JPG，请去掉该参数",
                  file=sys.stderr)
        if selection.skipped and any(v.status == D.STATUS_TAGGED
                                     for v in selection.skipped):
            print("提示：候选图都已打标，加 --include-tagged 可重新打标", file=sys.stderr)
        return 2

    # 环境自检放在最前面。缺依赖属于「环境问题」，不是「这张图识别失败」，
    # 不该让 N 张图各报一次同样的 ImportError。
    has_raw = any(i.local and Path(i.local).suffix.lower() in X.RAW_EXTS
                  for i in images)
    # RAW 一定要解码成 JPEG，所以有 RAW 就等于需要 Pillow，
    # 与是否原尺寸无关——原尺寸对 RAW 只表示「不缩放」。
    issues = P.check_imaging(needs_pillow=(max_edge is not None) or has_raw,
                             has_raw=has_raw)
    if P.blocking(issues):
        print(f"找到 {len(images)} 张待打标，但环境缺少必需依赖，未开始处理：",
              file=sys.stderr)
        P.report(issues)
        return 2
    if issues:
        P.report(issues)

    print(f"共 {len(images)} 张待打标，模型 {args.model}")
    print(f"上传尺寸：{size_desc}")
    if args.dry_run:
        for img in images:
            label = img.local or img.remote
            if img.local:
                try:
                    prep = I.prepare(Path(img.local), max_edge)
                    label += f"  →  {prep.describe()}，{len(prep.data):,} 字节"
                except I.ImagePrepError as exc:
                    label += f"  →  无法准备：{exc}"
            print("  -", label)
        print(f"（--dry-run：只列出 {len(images)} 张，未调用模型）")
        index.close()
        return 0

    task = T.create_task(args.model, images)
    reporter = _ProgressReporter(task.total)
    try:
        T.run_task(task, progress_cb=reporter,
                   writeback=not args.no_writeback,
                   overwrite_desc=args.overwrite_desc,
                   max_edge=max_edge, index=index)
    except (C.ConfigError, S.StorageError) as exc:
        reporter.finish()
        index.close()
        print(f"任务中断：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        reporter.finish()
        index.close()
        print("已中断：已处理完的图片 XMP 已写入，未处理的保持原样。", file=sys.stderr)
        return 130
    reporter.finish()

    index.close()

    print(f"完成：共 {task.total} 张，成功 {len(task.results)}，失败 {len(task.failures)}")
    for r in task.results:
        # 远程结果的 image_path 是本地临时副本（任务结束就删了），展示用 NAS 路径
        shown = r.get("remote") or r["image_path"]
        wb = r.get("writeback")
        if wb == "ok":
            where = "、".join(r.get("writeback_targets", []))
            if r.get("uploaded"):
                where += "（已上传回 NAS）"
            print(f"  ✓ {shown}  标签={r['tags']}  已回写 {where}")
        elif wb == "error":
            print(f"  ✓ {shown}  标签={r['tags']}  ⚠ 回写失败：{r.get('writeback_error')}")
        else:
            print(f"  ✓ {shown}  标签={r['tags']}")
    wb_failed = [r for r in task.results if r.get("writeback") == "error"]
    if wb_failed:
        # 打标成功但没写进照片——这类图**没有**生成/更新 XMP，必须显式提示，
        # 否则会与「打标失败」混在一起，只看到「成功 N 张」而以为没事。
        print(f"注意：{len(wb_failed)} 张打标成功但回写失败，这些图片没有生成/更新 XMP。")
        print("      常见原因：文件被占用、只读、NAS 上传中断。修好后可加 --include-tagged 重跑。")
    if task.failures:
        # 明细走 stdout，与上面的成功列表排在一起，避免与进度行交错；
        # 退出码仍是 1，脚本判断不受影响。
        print(f"以下 {len(task.failures)} 张失败：")
        for f in task.failures:
            print(f"  ✗ {f.get('local') or f.get('remote')}  {f['error']}")
    print(f"汇总：{task.summary_path}")
    return 0 if not task.failures else 1


def _module_version(name: str) -> Optional[str]:
    """返回模块版本；未安装返回 None。"""
    try:
        mod = __import__(name)
    except ImportError:
        return None
    return getattr(mod, "__version__", "已安装")


def cmd_doctor(args):
    """一次性回答「为什么跑不起来」。"""
    import platform
    import tempfile

    blocked = 0
    line = "─" * 58

    print(f"ai_tag doctor —— 环境自检（v{AI_TAG_VERSION}）")
    print(line)

    print("运行环境")
    print(f"  Python      {platform.python_version()}  ({sys.executable})")
    print(f"  平台        {platform.system()} {platform.release()} · {platform.machine()}")
    print()

    print("依赖")
    rows = [
        ("pillow", "必需", "PIL"),
        ("rawpy", "可选", "rawpy"),
        ("smbprotocol", "NAS", "smbprotocol"),
        ("pysmb", "NAS", "smb"),
    ]
    pillow_ver = None
    for label, kind, mod in rows:
        ver = _module_version(mod)
        if label == "pillow":
            pillow_ver = ver
        mark = f"✓ {ver}" if ver else "✗ 未安装"
        print(f"  {label:<12} {kind:<4} {mark}")
        if label == "pillow" and not ver:
            blocked += 1
    print()

    print("配置")
    path = C.config_path()
    print(f"  生效文件    {path if path else '（未找到，使用内置示例）'}")
    print("  候选位置")
    for cand in C._config_candidates():
        flag = "← 使用中" if path is not None and cand == path else ""
        print(f"    {'[有]' if cand.is_file() else '[无]'} {cand} {flag}")
    try:
        cfg = C.load()
    except C.ConfigError as exc:      # pragma: no cover - load 很少抛
        print(f"  ✗ 加载失败：{exc}")
        cfg = None
    print()

    if cfg is not None:
        print("模型")
        for m in M.list_models(cfg):
            key = "✓" if m["has_key"] else "✗"
            print(f"  {m['id']:<16} key={key}  endpoint={m['endpoint'] or '(未配置)'}")
            print(f"  {'':<16} model={m.get('model') or '(未配置)'}")
        print()
        print("尺寸策略")
        print(f"  默认长边    {'原尺寸' if cfg.max_edge is None else f'{cfg.max_edge}px'}")
        print()

    idx = _open_index(args)
    print("去重索引")
    print(f"  位置        {idx.path}")
    if idx.available:
        cnt = idx.count_by_status()
        print(f"  状态        {cnt or '（空）'}")
        print("  事实源      XMP（索引只是缓存，冲突时以 XMP 为准）")
    else:
        print(f"  ⚠ 不可用    {idx.error}")
        print("  影响        退化为逐张读 XMP，判定仍准确，只是没有缓存加速")
    idx.close()
    print()

    print("功能自检")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        big = d / "big.jpg"
        arw = d / "shot.ARW"

        if pillow_ver is None:
            print("  跳过：未安装 pillow，无法生成测试图")
        else:
            import io as _io
            from PIL import Image as _Im

            _Im.new("RGB", (4000, 3000), (90, 120, 150)).save(big, quality=92)

            try:
                p = I.prepare(big, I.DEFAULT_MAX_EDGE)
                ok = max(p.width, p.height) == I.DEFAULT_MAX_EDGE
                print(f"  缩略图      {'✓' if ok else '✗'} "
                      f"4000×3000 → {p.width}×{p.height}，{len(p.data):,} 字节")
                blocked += 0 if ok else 1
            except Exception as exc:
                print(f"  缩略图      ✗ {exc}")
                blocked += 1

            try:
                p = I.prepare(big, None)
                ok = (p.width, p.height) == (4000, 3000) and p.origin == "original"
                print(f"  原尺寸      {'✓' if ok else '✗'} "
                      f"{p.width}×{p.height}（origin={p.origin}）")
                blocked += 0 if ok else 1
            except Exception as exc:
                print(f"  原尺寸      ✗ {exc}")
                blocked += 1

            # RAW 预览提取：造一个 TIFF 头 + 内嵌 JPEG 的容器，等价于相机文件布局
            try:
                buf = _io.BytesIO()
                _Im.new("RGB", (1600, 1067), (40, 70, 100)).save(buf, format="JPEG")
                arw.write_bytes(b"II*\x00" + b"\x00" * 64
                                + b"\x00" * 32 + buf.getvalue() + b"\x00" * 32)
                p = I.prepare(arw, I.DEFAULT_MAX_EDGE)
                ok = max(p.width, p.height) == I.DEFAULT_MAX_EDGE and p.origin.startswith("raw")
                print(f"  RAW 解码    {'✓' if ok else '✗'} "
                      f"1600×1067 → {p.width}×{p.height}（origin={p.origin}）")
                blocked += 0 if ok else 1
            except Exception as exc:
                print(f"  RAW 解码    ✗ {exc}")
                blocked += 1

        print("  回写目标")
        for f in (big, arw):
            targets = X.metadata_targets(f)
            names = "、".join(t.name for t in targets) or "(无)"
            print(f"    {f.name:<10} → {names}")

    print()
    print(line)
    if blocked:
        print(f"结论：{blocked} 项不通过，按上面的提示修好再跑。")
        return 1
    print("结论：环境可用，可以打标。")
    return 0


def _open_index(args) -> D.Index:
    cfg = C.load()
    return D.Index(Path(cfg.index_db).expanduser() if cfg.index_db else None)


def cmd_status(args):
    """查看某目录的打标覆盖情况，或查看整个索引的状态分布。"""
    index = _open_index(args)
    print(f"索引位置：{index.path}")
    if not index.available:
        print(f"  ⚠ 索引不可用：{index.error}；改用逐张读 XMP，结果仍准确。")
    counts = index.count_by_status()
    if not args.dir:
        print("\n索引状态分布")
        if counts:
            for k in sorted(counts):
                print(f"  {k:<20} {counts[k]} 张")
        else:
            print("  （索引为空）")
        index.close()
        return 0

    root = Path(args.dir).expanduser()
    print(f"\n扫描本地目录 {root}"
          f"（{'递归' if args.recursive else '仅当前层'}）")
    try:
        paths = list(_iter_local_images(root, args.recursive, False))
    except (FileNotFoundError, NotADirectoryError) as exc:
        index.close()
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    selection = D.dedupe(paths, index)
    print(selection.summary())
    for v in selection.skipped:
        print(f"  跳过  {v.describe()}")
    print("\n索引状态分布")
    counts = index.count_by_status()
    for k in sorted(counts):
        print(f"  {k:<20} {counts[k]} 张")
    index.close()
    return 0


def cmd_reindex(args):
    """索引丢失/损坏后，从图片 XMP 重建缓存（不会修改图片）。"""
    root = Path(args.dir).expanduser()
    index = _open_index(args)
    print(f"索引位置：{index.path}")
    if not index.available:
        index.close()
        print(f"错误：索引不可写：{index.error}", file=sys.stderr)
        return 2
    try:
        paths = list(_iter_local_images(root, args.recursive, True))
    except (FileNotFoundError, NotADirectoryError) as exc:
        index.close()
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    before = index.count_by_status()
    n = index.rebuild_from_paths(paths)
    after = index.count_by_status()
    index.close()
    print(f"从 {len(paths)} 张图片重建了 {n} 条记录（按 XMP 判定）。")
    print(f"重建前：{before or '{}'}")
    print(f"重建后：{after}")
    print("提示：XMP 是事实源，重建只更新本地缓存，不会改动任何图片。")
    return 0


def build_parser():
    ap = argparse.ArgumentParser(prog="ai_tag", description="图片 AI 打标签")
    ap.add_argument("-V", "--version", action="version",
                    version=f"ai_tag {AI_TAG_VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("models", help="列出已配置模型")
    m.add_argument("-v", "--verbose", action="store_true",
                   help="显示实际读取的配置文件路径与全部候选位置")
    m.set_defaults(func=cmd_models)

    n = sub.add_parser("nas-test", help="测试 NAS 连通与读写")
    n.add_argument("--remote-dir", default="")
    n.add_argument("--share", default="", help="共享名（如 Home1 / Home2），覆盖 config.json")
    n.add_argument("--write-test", action="store_true")
    n.add_argument("--local-probe", default="/tmp/ai_tag_probe.txt")
    n.set_defaults(func=cmd_nas_test)

    t = sub.add_parser("tag", help="批量打标签")
    t.add_argument("--model", required=True)
    t.add_argument("--dir", help="本地图片目录")
    t.add_argument("--remote", help="NAS 远程目录（相对 share 根）")
    t.add_argument("-r", "--recursive", action="store_true",
                   help="递归扫描指定目录及其所有子目录（本地与 NAS 都支持）；"
                        "不加时只处理该目录这一层的图片")
    raw_g = t.add_mutually_exclusive_group()
    raw_g.add_argument("--include-raw", action="store_true",
                       help="把相机源文件（ARW/NEF/CR2/CR3/DNG 等）也纳入打标范围；"
                            "默认只扫描 JPG/JPEG，源文件一律跳过")
    raw_g.add_argument("--raw-only", action="store_true",
                       help="只处理相机源文件（RAW），跳过 JPG/JPEG 等非 RAW；"
                            "与 --include-raw 互斥；未启用时保持原有扫描逻辑")
    t.add_argument("--include-tagged", action="store_true",
                   help="把已打标的图片也纳入（默认自动排除）；用于修正标签或换模型重打")
    t.add_argument("--dry-run", action="store_true")
    t.add_argument("--max-size", "--max-size-edge", dest="max_size",
                   default=None, metavar="N|original",
                   help="上传前缩略图的长边上限像素，默认取配置（1536）。"
                        "传 original / 0 使用原尺寸，不缩放。"
                        "相机 RAW（ARW/NEF/CR2…）无论哪种模式都会先解码成 JPEG。")
    t.add_argument("--no-writeback", action="store_true",
                   help="打标签但不回写 XMP（只生成结果汇总）")
    t.add_argument("--overwrite-desc", action="store_true",
                   help="用 AI 描述覆盖已有描述（默认只在空时写）")
    t.set_defaults(func=cmd_tag)

    doc = sub.add_parser("doctor", help="环境自检：依赖 / 配置 / 尺寸处理 / 回写目标")
    doc.set_defaults(func=cmd_doctor)

    st = sub.add_parser("status", help="查看打标覆盖情况与索引状态")
    st.add_argument("--dir", help="本地目录；不传则只显示索引状态分布")
    st.add_argument("-r", "--recursive", action="store_true")
    st.set_defaults(func=cmd_status)

    ri = sub.add_parser("reindex", help="索引丢失后从 XMP 重建（不改图片）")
    ri.add_argument("--dir", required=True, help="要重建的本地目录")
    ri.add_argument("-r", "--recursive", action="store_true")
    ri.set_defaults(func=cmd_reindex)

    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
