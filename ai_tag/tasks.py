#!/usr/bin/env python3
"""
tasks.py —— 批量图片打标签任务：创建、执行状态机、进度、结果汇总。

标签结果含元信息（模型型号、打标签日期），见 models.TagResult。

任务模型：
    Task: 一个批处理任务，含一批图片（本地路径或 NAS 远程路径）。
    状态机：pending -> running -> done / failed（部分失败也算 done，记录 failures）。

用法示例：
    from ai_tag import tasks
    t = tasks.create_task(images=[...], model_id="my-vision-model")
    tasks.run_task(t, progress_cb=print)   # 同步执行；也可放线程
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, List, Optional, Sequence

try:
    from . import config as C
    from . import dedup as D
    from . import models as M
    from . import storage as S
    from . import writeback as W
    from . import xmp_tag as X
except ImportError:
    import config as C  # type: ignore
    import dedup as D  # type: ignore
    import models as M  # type: ignore
    import storage as S  # type: ignore
    import writeback as W  # type: ignore
    import xmp_tag as X  # type: ignore

# 任务状态
PENDING = "pending"
RUNNING = "running"
DONE = "done"
FAILED = "failed"


class TaskError(RuntimeError):
    pass


# 哨兵：区分「调用方没传 max_edge」（用配置默认值）与「显式要求原尺寸」（None）
_UNSET = object()


@dataclass
class ImageRef:
    """一张待打标签的图片。本地路径或 NAS 远程路径二选一。"""
    local: Optional[str] = None      # 本地文件绝对路径
    remote: Optional[str] = None     # NAS 上相对 share 根的路径


@dataclass
class Task:
    id: str
    model_id: str
    images: List[ImageRef] = field(default_factory=list)
    status: str = PENDING
    created_at: str = ""
    started_at: str = ""
    finished_at: str = ""
    done_count: int = 0
    total: int = 0
    results: List[Dict[str, Any]] = field(default_factory=list)
    failures: List[Dict[str, Any]] = field(default_factory=list)
    summary_path: str = ""           # 结果汇总 JSON 的落盘路径
    error: str = ""
    current: str = ""                # 当前正在处理的图片（本地路径或远程路径）
    phase: str = ""                  # 进度阶段："start"（开始处理）/ "done"（刚处理完）
    max_edge: Optional[int] = None   # 上传前缩略图长边上限；None = 原尺寸

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        return d

    def progress(self) -> Dict[str, Any]:
        """给 progress_cb 的快照。

        除总进度外，还带成功/失败/剩余数量与百分比，调用方可直接展示，
        不必自己遍历 results/failures。
        """
        done = self.done_count
        total = self.total
        return {
            "id": self.id,
            "status": self.status,
            "done": done,
            "total": total,
            "remaining": max(0, total - done),
            "succeeded": len(self.results),
            "failed": len(self.failures),
            "percent": round(done * 100.0 / total, 1) if total else 0.0,
            "current": self.current,
            "phase": self.phase,
            "model_id": self.model_id,
            "error": self.error,
        }


def create_task(model_id: str, images: Sequence[ImageRef]) -> Task:
    cfg = C.load()
    cfg.model(model_id)  # 校验模型存在
    if not images:
        raise TaskError("没有待打标签的图片")
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    return Task(id=_new_id(), model_id=model_id, images=list(images),
                total=len(images), created_at=now)


def _new_id() -> str:
    import uuid
    return uuid.uuid4().hex[:12]


def run_task(task: Task, *, progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
             cfg: Optional[C.Config] = None,
             writeback: bool = True,
             overwrite_desc: bool = False,
             max_edge: Any = _UNSET,
             access: Optional[S.FileAccess] = None,
             index: Optional[D.Index] = None) -> Task:
    """同步执行任务。progress_cb 每完成一张回调一次进度。

    writeback=True（默认）时，每张图打标后回写 XMP；回写失败只记录在该结果
    的 writeback_error 字段，不阻断打标签、不计入 failures。

    max_edge：上传前把图片缩到长边不超过该像素数（控制 token 成本）。
    None 表示不缩放。RAW 无论何种模式都会先解码——模型不吃 ARW/NEF 容器。

    access：可传入一个已打开的 NAS 访问对象复用连接（避免调用方先列目录、
    再重新建立一次 SMB 连接）。传入时**由调用方负责关闭**，本函数不关它。

    index：可选的去重状态索引。传入时，每张成功回写 XMP 的图片会被标记为
    tagged，失败的记录为 failed；这样后续批次能自动排除已打标图片。
    XMP 始终是事实源，索引只是缓存，调用方负责关闭它。
    """
    cfg = cfg or C.load()
    if max_edge is _UNSET:
        max_edge = cfg.max_edge          # 未指定时用配置（默认 1536）
    task.max_edge = max_edge
    task.status = RUNNING
    task.started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    task.results = []
    task.failures = []
    task.done_count = 0

    # 并发数：配置优先，默认 5；至少 1，最多 32（防止误填拖垮网关）。
    # concurrency=1 时走串行路径，行为与旧版完全一致（含 start/done 交替回调）。
    try:
        concurrency = int(getattr(cfg, "concurrency", 1) or 1)
    except (TypeError, ValueError):
        concurrency = 1
    concurrency = max(1, min(32, concurrency))

    client = M.client_for(task.model_id, cfg)
    borrows_access = access is not None
    if access is None and any(img.remote for img in task.images):
        access = S.open_access(cfg)

    tmp_dir = Path(cfg.output_dir) / ".tmp" / task.id
    tmp_dir.mkdir(parents=True, exist_ok=True)

    # 同一目录内 JPG/JPEG 的候选索引：RAW 复用同名 JPG 结果时用到。
    # 每个 run_task 独立一份，避免跨任务缓存到过期状态。
    jpeg_cache: Dict[Path, Dict[str, List[Path]]] = {}
    # 远程目录清单缓存：{远程父目录: {小写 stem: 远程 jpg 路径}}。
    # 一个目录里通常有几十个 RAW，逐个 list 会让 NAS 被打爆，必须缓存。
    remote_jpeg_cache: Dict[str, Dict[str, str]] = {}

    def prepare_source(i: int, img: ImageRef) -> tuple:
        """决定用哪个本地文件作为打标素材，并尽量复用已有结果。

        返回 (local_path, reused, stand_in)：
          local_path —— 本地素材路径（回写与读 XMP 都用它）；
          reused     —— (来源标识, 结果 dict) 或 None；
          stand_in   —— True 表示本地素材是「替身」：用同名 JPG 代表远程 RAW。
                        回写时只写/传 sidecar，绝不动这个 JPG，更不会传回 NAS。
        """
        # ---------- 本地文件 ----------
        if img.local:
            p = _resolve_local(img, access, tmp_dir, i)
            if _is_raw_path(p):
                hit = _reusable_result(p, jpeg_cache)
                if hit is not None:
                    src, res = hit
                    return p, (f"复用同目录 JPG：{src.name}", res), False
            return p, None, False

        # ---------- 远程文件 ----------
        remote = str(img.remote)
        if not _is_raw_path(PurePosixPath(remote)):
            return _resolve_local(img, access, tmp_dir, i), None, False

        # 远程 RAW：先找同目录同名 JPG。找到就只下载 JPG（几十 KB~MB 级），
        # 不下载 RAW（动辄 30-50MB），也绝不把任何东西传回这两个原文件。
        sib = _remote_jpeg_sibling(access, remote, remote_jpeg_cache)
        if not sib:
            return _resolve_local(img, access, tmp_dir, i), None, False

        # 同批里这张 JPG 自己也被处理过的话，本地副本已在 tmp 目录（且可能刚打完标）。
        # 直接用它，省掉一次几 MB 的重复下载。phase 顺序保证 JPG 先于 RAW 完成。
        jpg_local = _local_copy_of(sib, tmp_dir)
        if jpg_local is None:
            jpg_local = access.download(
                sib, tmp_dir / f"{i:05d}_{PurePosixPath(sib).name}")
        res = W.read_ai_result(jpg_local, own_only=True)
        if res:
            return jpg_local, (f"复用远程同名 JPG：{PurePosixPath(sib).name}", res), True
        # JPG 未打标：就用这张 JPG 打一次标（只调一次模型），结果写给 RAW 的 sidecar
        return jpg_local, None, True

    def tag_one(i: int, local: Path, img: ImageRef, reused, stand_in: bool) -> "M.TagResult":
        """产出单张图的打标结果：优先复用同名 JPG，否则走网络（仅一次）。"""
        if reused is not None:
            note, res = reused
            return M.TagResult(
                image_path=str(local),
                tags=list(res["tags"]),
                description=res["description"],
                model_id=res["model"],
                model_display=res["model_display"],
                tagged_at=res["tagged_at"],
                upload_info=note,
                raw={"reused_from": note},
            )
        result = client.tag_images([local], max_edge=max_edge)
        if stand_in:
            # 素材是 JPG 替身，但结果是给 RAW 的；标注清楚，避免误读为「JPG 被改了」
            result.upload_info = "远程同名 JPG 打标（JPG 原文件未改动）"
            result.raw = {"stand_in_from": str(local)}
        return result

    def process_one(i: int, img: ImageRef) -> tuple:
        """处理单张图，返回 (rec, failure) 二元组，其中恰有一个非 None。

        本函数只做计算与副作用（推理 / 回写 / 索引），不碰 task 的可变状态，
        因此可以安全地在线程池里并发执行。task 的写入统一在主线程按输入顺序完成。
        """
        try:
            local, reused, stand_in = prepare_source(i, img)
            result = tag_one(i, local, img, reused, stand_in)
            rec = asdict(result)
            # 回写 XMP（默认开启；失败不阻断打标签，单独记录）
            if writeback:
                try:
                    wb = W.apply_result(result, img, access=access,
                                        overwrite_desc=overwrite_desc)
                    rec["writeback"] = "ok"
                    rec["writeback_targets"] = wb.targets
                    rec["uploaded"] = wb.uploaded
                    if wb.remote:
                        # 远程图：结果里记 NAS 路径，别让 user 看到本地临时副本
                        rec["remote"] = wb.remote
                except Exception as exc:  # noqa: BLE001
                    rec["writeback"] = "error"
                    rec["writeback_error"] = str(exc)

            # 同步去重索引：只有 XMP 回写成功才记为 tagged，
            # 否则下次仍应选中重试。回写失败但推理成功的场景不重复扣费，
            # 因为标签结果已留在 rec 里（第二期会加入结果缓存）。
            if index is not None:
                origin = Path(img.local) if img.local else Path(img.remote or "")
                if str(origin):
                    try:
                        from_local = bool(img.local)
                        mid = (D.media_id_of(origin) if from_local
                               else D.remote_key(origin))
                        ai = (D.read_ai_status(origin) if from_local
                              else D.AiStatus(False, "", ""))
                        if rec.get("writeback") == "ok":
                            index.mark_tagged(
                                mid, origin, tagged_at=ai.tagged_at,
                                model=ai.model or str(result.model_id or ""),
                                batch_id=task.id)
                        else:
                            index.mark_failed(
                                mid, origin,
                                rec.get("writeback_error") or "回写失败",
                                batch_id=task.id)
                    except OSError:
                        pass
            return rec, None
        except Exception as exc:  # noqa: BLE001
            failure = {
                "index": i,
                "local": img.local,
                "remote": img.remote,
                "error": str(exc),
            }
            if index is not None:
                origin = Path(img.local) if img.local else Path(img.remote or "")
                if str(origin):
                    try:
                        mid = (D.media_id_of(origin) if img.local
                               else D.remote_key(origin))
                        index.mark_failed(mid, origin, str(exc), batch_id=task.id)
                    except OSError:
                        pass
            return None, failure

    def emit() -> None:
        if progress_cb:
            progress_cb(task.progress())

    # 处理顺序：先非 RAW，再 RAW（本地与远程都算）。
    # 这样同批次里同名 JPG 先完成并回写/上传，随后处理 RAW 时即可复用刚写入的结果；
    # 跨批次复用由既有 XMP（本地文件 / NAS 上的 JPG 内嵌）提供。
    # 结果最终按输入索引排序归并，保证顺序与输入一致、不受处理顺序影响。
    phase_a = [i for i, img in enumerate(task.images) if not _is_raw_like(img)]
    phase_b = [i for i, img in enumerate(task.images) if _is_raw_like(img)]
    order = phase_a + phase_b
    collected: List[tuple] = []   # (index, rec, failure)

    def record(i: int, rec, failure) -> None:
        collected.append((i, rec, failure))
        # 即时写入，保证进度回调里的成功/失败计数准确；
        # 全部结束后再按输入顺序重排（见 finally 之后）。
        if rec is not None:
            task.results.append(rec)
        if failure is not None:
            task.failures.append(failure)
        task.done_count += 1
        task.phase = "done"
        emit()

    try:
        if concurrency == 1:
            # 串行路径：每张先 start 回调，再 done 回调（语义与旧版一致）
            for i in order:
                img = task.images[i]
                task.current = img.local or img.remote or ""
                task.phase = "start"
                emit()
                rec, failure = process_one(i, img)
                record(i, rec, failure)
        else:
            # 并发路径：逐阶段提交；阶段内并发，阶段间有序，
            # 保证处理 RAW 时同批 JPG 已全部回写完成。
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                for phase in (phase_a, phase_b):
                    if not phase:
                        continue
                    futures = [(i, pool.submit(process_one, i, task.images[i]))
                               for i in phase]
                    for i, fut in futures:
                        img = task.images[i]
                        task.current = img.local or img.remote or ""
                        task.phase = "start"
                        emit()
                        try:
                            rec, failure = fut.result()
                        except Exception as exc:  # noqa: BLE001 兜底，process_one 已捕获
                            rec, failure = None, {"index": i, "local": img.local,
                                                  "remote": img.remote, "error": str(exc)}
                        record(i, rec, failure)
    finally:
        # 自己打开的才自己关；调用方传进来的连接由调用方管理
        if access is not None and not borrows_access:
            access.close()

    # 按输入索引归并（两阶段处理会打乱完成顺序，这里恢复成输入顺序）
    collected.sort(key=lambda item: item[0])
    task.results = [rec for _, rec, _ in collected if rec is not None]
    task.failures = [fail for _, _, fail in collected if fail is not None]

    task.finished_at = datetime.now().astimezone().isoformat(timespec="seconds")
    task.status = DONE if not task.failures else DONE
    task.error = "" if not task.failures else f"{len(task.failures)} 张失败"

    # 清理临时下载的 NAS 图片副本（打标+回写已完成，不再需要）
    import shutil
    try:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass

    # 结果汇总落盘
    out_dir = Path(cfg.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    task.summary_path = str(out_dir / f"task_{task.id}_summary.json")
    Path(task.summary_path).write_text(
        json.dumps(_summary(task), ensure_ascii=False, indent=2), encoding="utf-8")
    return task


def _is_raw_path(p) -> bool:
    """路径的扩展名是否属于相机 RAW（本地 Path 与远程 PurePosixPath 通用）。"""
    return Path(str(p)).suffix.lower() in X.RAW_EXTS


def _is_raw_like(img: ImageRef) -> bool:
    """本地或远程的相机源文件。远程 RAW 也放到后一批处理，理由同本地。"""
    if img.local:
        return _is_raw_path(img.local)
    if img.remote:
        return _is_raw_path(PurePosixPath(str(img.remote)))
    return False


_JPEG_EXTS = (".jpg", ".jpeg")


def _local_copy_of(remote_name: str, tmp_dir: Path):
    """本批已下载到 tmp 目录的同名 JPG 副本（按 stem 匹配）。

    tmp 里的副本名形如 `00003_DSC001.JPG`：前 5 位是输入序号，后面才是原名。
    同一批里 JPG 先于 RAW 处理，所以处理 RAW 时它的副本通常已存在——直接拿来用，
    不必再向 NAS 要一次同样的字节。
    """
    stem = PurePosixPath(remote_name).stem.lower()
    try:
        for f in tmp_dir.iterdir():
            if f.suffix.lower() not in _JPEG_EXTS:
                continue
            # 去掉「序号_」前缀后再比，兼容 IMG_0001 这种自带下划线的名字
            name = f.stem.split("_", 1)[-1] if "_" in f.stem else f.stem
            if name.lower() == stem:
                return f
    except OSError:
        pass
    return None


def _remote_jpeg_sibling(access, remote_path: str,
                         cache: Dict[str, Dict[str, str]]):
    """在远程同目录查找与 remote_path 同名的 JPG/JPEG，返回其远程路径（或 None）。

    匹配规则与本地一致：**同一目录 + 文件名（不含扩展名）完全相同**，
    扩展名大小写不敏感（.jpg/.jpeg/.JPG/.JPEG）。不递归。
    目录清单按父目录缓存，避免一个目录里几十个 RAW 各列一次目录。
    """
    if access is None:
        return None
    p = PurePosixPath(remote_path)
    parent = "" if str(p.parent) in (".", "") else str(p.parent)
    index = cache.get(parent)
    if index is None:
        index = {}
        try:
            entries = sorted(access.list(parent), key=lambda f: f.name.lower())
        except Exception:  # noqa: BLE001 列目录失败就当没有同名 JPG，回退下载 RAW
            entries = []
        for f in entries:
            if getattr(f, "is_dir", False):
                continue
            fp = PurePosixPath(f.name)
            if fp.suffix.lower() not in _JPEG_EXTS:
                continue
            index.setdefault(fp.stem.lower(), f.path)
        cache[parent] = index
    return index.get(p.stem.lower())


def _jpeg_siblings(raw_path: Path,
                   cache: Dict[Path, Dict[str, List[Path]]]) -> List[Path]:
    """同目录下与 raw_path 同名的 JPG/JPEG（扩展名大小写不敏感）。

    以「文件名（不含扩展名）完全相同」为匹配条件，只在当前目录查，不递归。
    目录内容按目录缓存，避免同一目录里多个 RAW 重复遍历。
    返回按文件名排序的候选列表（可能为空，也可能同时有 .jpg 与 .jpeg）。
    """
    parent = raw_path.parent
    index = cache.get(parent)
    if index is None:
        index = {}
        try:
            for f in parent.iterdir():
                if f.is_file() and f.suffix.lower() in (".jpg", ".jpeg"):
                    index.setdefault(f.stem, []).append(f)
        except OSError:
            pass
        cache[parent] = index
    return sorted(index.get(raw_path.stem, []), key=lambda p: p.name.lower())


def _reusable_result(raw_path: Path,
                     cache: Dict[Path, Dict[str, List[Path]]]):
    """查找可用于复用的同名 JPG 结果。

    逐个候选读取 XMP，返回第一个「已打标且有效」的 (jpg_path, result)。
    未找到、均未打标、或结果为空/半成品时返回 None——调用方回退网络打标。
    """
    for cand in _jpeg_siblings(raw_path, cache):
        # 只认 JPG 自己的 XMP。若同目录那张 .xmp 实际属于 RAW（共享 sidecar），
        # 读它等于把 RAW 自己的结果「复用」给自己，会掩盖真正缺标签的情况。
        result = W.read_ai_result(cand, own_only=True)
        if result:
            return cand, result
    return None


def _resolve_local(img: ImageRef, access: Optional[S.FileAccess],
                   tmp_dir: Path, idx: int) -> Path:
    if img.local:
        p = Path(img.local)
        if not p.exists():
            raise TaskError(f"本地文件不存在：{img.local}")
        return p
    if img.remote:
        if access is None:
            raise TaskError("远程图片需要 NAS 访问层")
        dst = tmp_dir / f"{idx:05d}_{Path(img.remote).name}"
        return access.download(img.remote, dst)
    raise TaskError("ImageRef 既没有 local 也没有 remote")


def _summary(task: Task) -> Dict[str, Any]:
    return {
        "task_id": task.id,
        "model_id": task.model_id,
        "created_at": task.created_at,
        "finished_at": task.finished_at,
        "total": task.total,
        "succeeded": len(task.results),
        "failed": len(task.failures),
        "results": task.results,
        "failures": task.failures,
    }


def run_task_async(task: Task, *, cfg: Optional[C.Config] = None,
                   progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
                   writeback: bool = True,
                   overwrite_desc: bool = False) -> threading.Thread:
    """在后台线程跑任务，返回线程对象。适合 CLI / 服务端非阻塞调用。"""
    t = threading.Thread(target=run_task, args=(task,),
                         kwargs={"cfg": cfg, "progress_cb": progress_cb,
                                 "writeback": writeback,
                                 "overwrite_desc": overwrite_desc},
                         daemon=True)
    t.start()
    return t
