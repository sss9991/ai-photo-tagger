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
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

try:
    from . import config as C
    from . import dedup as D
    from . import models as M
    from . import storage as S
    from . import writeback as W
except ImportError:
    import config as C  # type: ignore
    import dedup as D  # type: ignore
    import models as M  # type: ignore
    import storage as S  # type: ignore
    import writeback as W  # type: ignore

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

    def process_one(i: int, img: ImageRef) -> tuple:
        """处理单张图，返回 (rec, failure) 二元组，其中恰有一个非 None。

        本函数只做计算与副作用（推理 / 回写 / 索引），不碰 task 的可变状态，
        因此可以安全地在线程池里并发执行。task 的写入统一在主线程按输入顺序完成。
        """
        try:
            local = _resolve_local(img, access, tmp_dir, i)
            result = client.tag_images([local], max_edge=max_edge)
            rec = asdict(result)
            # 回写 XMP（默认开启；失败不阻断打标签，单独记录）
            if writeback:
                try:
                    wb = W.apply_result(result, img, access=access,
                                        overwrite_desc=overwrite_desc)
                    rec["writeback"] = "ok"
                    rec["writeback_targets"] = wb.targets
                    rec["uploaded"] = wb.uploaded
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

    try:
        if concurrency == 1:
            # 串行路径：保持旧版语义（每张先 start 回调，再 done 回调）
            for i, img in enumerate(task.images):
                task.current = img.local or img.remote or ""
                task.phase = "start"
                emit()
                rec, failure = process_one(i, img)
                if rec is not None:
                    task.results.append(rec)
                if failure is not None:
                    task.failures.append(failure)
                task.done_count += 1
                task.phase = "done"
                emit()
        else:
            # 并发路径：所有任务提交后立即并发执行；结果按输入顺序归并，
            # 保证 results / failures 的顺序确定、与串行时一致。
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                futures = [pool.submit(process_one, i, img)
                           for i, img in enumerate(task.images)]
                for (i, img), fut in zip(enumerate(task.images), futures):
                    task.current = img.local or img.remote or ""
                    task.phase = "start"
                    emit()
                    try:
                        rec, failure = fut.result()
                    except Exception as exc:  # noqa: BLE001 兜底，process_one 已捕获
                        rec, failure = None, {"index": i, "local": img.local,
                                              "remote": img.remote, "error": str(exc)}
                    if rec is not None:
                        task.results.append(rec)
                    if failure is not None:
                        task.failures.append(failure)
                    task.done_count += 1
                    task.phase = "done"
                    emit()
    finally:
        # 自己打开的才自己关；调用方传进来的连接由调用方管理
        if access is not None and not borrows_access:
            access.close()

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
