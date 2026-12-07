#!/usr/bin/env python3
"""
dedup.py —— 打标去重与本地状态索引（第一期）。

解决的核心问题：一批图片打完标后，后续批次或重新选择时自动排除已打标图片，
避免重复调用模型浪费算力和人工成本。

设计前提（很重要）：
    XMP 是事实源，SQLite 索引只是速度层。回写会改变 JPEG/PNG 的文件字节，
    所以「整文件 SHA-256」不能当身份；路径在移动/改名/NAS 与本地之间也不可靠。
    因此 media_id 采用「剥离 XMP 段之后的内容哈希」，对回写稳定；
    判定是否已打标时以 XMP 里的 ai/ 标签 + ai:taggedAt 为准，索引只做缓存与冲突修正。

本模块只依赖标准库 sqlite3 / hashlib，不引入新的第三方依赖。

主要接口：
    media_id_of(path)            计算稳定内容标识
    read_ai_status(path)         读 XMP 权威判定
    Index                        SQLite 状态索引
    classify(path, index)        单图判定
    dedupe(paths, index, ...)    批量筛选与集合内去重
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

try:
    from . import writeback as W
    from . import xmp_tag as X
except ImportError:
    _here = Path(__file__).resolve().parent
    if str(_here) not in sys.path:
        sys.path.insert(0, str(_here))
    import writeback as W  # type: ignore
    import xmp_tag as X  # type: ignore


# ---------------------------------------------------------------- 状态常量

STATUS_UNTAGGED = "untagged"
STATUS_TAGGED = "tagged"
STATUS_FAILED = "failed"
STATUS_STALE = "stale"
STATUS_SKIPPED = "skipped"
# 以下两项为第二期（租约/回写失败仅重试）预留，当前不会被自动写入。
STATUS_CLAIMED = "claimed"
STATUS_API_OK_XMP_FAILED = "api_ok_xmp_failed"

ALL_STATUSES = {
    STATUS_UNTAGGED, STATUS_TAGGED, STATUS_FAILED, STATUS_STALE,
    STATUS_SKIPPED, STATUS_CLAIMED, STATUS_API_OK_XMP_FAILED,
}

ENV_INDEX_DB = "AITAG_INDEX_DB"
INDEX_DIRNAME = ".ai_photo_tagger"
INDEX_FILENAME = "index.sqlite3"


def default_index_path() -> Path:
    """默认索引位置：环境变量 > ~/.ai_photo_tagger/index.sqlite3。"""
    env = os.environ.get(ENV_INDEX_DB, "").strip()
    if env:
        return Path(env).expanduser()
    try:
        return Path.home() / INDEX_DIRNAME / INDEX_FILENAME
    except (OSError, RuntimeError):  # pragma: no cover
        return Path(INDEX_FILENAME)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------- media_id

def _strip_jpeg_xmp(data: bytes) -> bytes:
    """去掉 JPEG 中的 XMP APP1 段，保留其余字节。解析失败时原样返回。"""
    try:
        segs, _ = X._jpeg_segments(data)
    except (ValueError, IndexError):
        return data
    ranges = [(s, e) for s, e, marker, payload in segs
              if marker == 0xE1 and payload.startswith(X.JPEG_XMP_SIG)]
    if not ranges:
        return data
    out = bytearray()
    pos = 0
    for start, end in ranges:
        out += data[pos:start]
        pos = end
    out += data[pos:]
    return bytes(out)


def _strip_png_xmp(data: bytes) -> bytes:
    """去掉 PNG 的 XML:com.adobe.xmp iTXt 块，保留其余字节。"""
    try:
        chunks = X._png_chunks(data)
    except (ValueError, IndexError):
        return data
    ranges = []
    for typ, ds, length in chunks:
        if typ != "iTXt":
            continue
        keyword = data[ds:ds + length].split(b"\x00", 1)[0]
        if keyword == b"XML:com.adobe.xmp":
            ranges.append((ds - 8, ds + length + 4))  # 含长度/类型/CRC
    if not ranges:
        return data
    out = bytearray()
    pos = 0
    for start, end in ranges:
        out += data[pos:start]
        pos = end
    out += data[pos:]
    return bytes(out)


def media_id_of(path: Path, chunk: int = 1 << 20) -> str:
    """计算对 XMP 回写稳定的内容标识（SHA-256 十六进制）。

    JPEG 剥掉 XMP APP1，PNG 剥掉 XMP iTXt；其他格式（含 RAW）的 sidecar
    不改动原文件字节，直接流式哈希原文件。
    """
    path = Path(path)
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg", ".png"):
        data = path.read_bytes()
        if ext == ".png":
            data = _strip_png_xmp(data)
        else:
            data = _strip_jpeg_xmp(data)
        return hashlib.sha256(data).hexdigest()

    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


# ---------------------------------------------------------------- XMP 判定

@dataclass
class AiStatus:
    tagged: bool              # 是否确认已由本工具打标
    tagged_at: str            # ai:taggedAt
    model: str                # ai:model
    partial: bool = False     # 有标签但缺溯源，或有溯源但缺标签

    @property
    def detail(self) -> str:
        if self.tagged:
            return f"已打标（{self.tagged_at or '时间未知'}）"
        if self.partial:
            return "XMP 不完整（标签或溯源缺失），按未打标处理"
        return "未打标"


def read_ai_status(path: Path) -> AiStatus:
    """读 XMP 判定打标状态——这是本模块的权威依据。

    判定为 tagged 需要同时满足：存在 ai/ 前缀标签，且 ai:taggedAt 非空。
    只有其中一项视为半成品，按未打标处理（下次会被重新选中）。
    """
    path = Path(path)
    try:
        tree, keywords, _ = X.read_image_xmp(path)
    except (OSError, ValueError):
        return AiStatus(tagged=False, tagged_at="", model="")
    ai_kws = [k for k in keywords if k.startswith(X.AI_PREFIX)]
    meta = W.read_ai_meta(tree) if tree is not None else {}
    tagged_at = str(meta.get("taggedAt") or "")
    model = str(meta.get("model") or "")
    tagged = bool(ai_kws and tagged_at)
    return AiStatus(tagged=tagged, tagged_at=tagged_at, model=model,
                    partial=bool(ai_kws) != bool(tagged_at))


# ---------------------------------------------------------------- 索引

_SCHEMA = """
CREATE TABLE IF NOT EXISTS images (
    media_id       TEXT PRIMARY KEY,
    path           TEXT NOT NULL,
    aliases        TEXT NOT NULL DEFAULT '[]',
    status         TEXT NOT NULL,
    size           INTEGER NOT NULL DEFAULT 0,
    mtime          REAL NOT NULL DEFAULT 0,
    tagged_at      TEXT NOT NULL DEFAULT '',
    model          TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '',
    attempts       INTEGER NOT NULL DEFAULT 0,
    last_error     TEXT NOT NULL DEFAULT '',
    batch_id       TEXT NOT NULL DEFAULT '',
    updated_at     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_images_status ON images(status);
CREATE INDEX IF NOT EXISTS idx_images_path ON images(path);
"""


class Index:
    """本地 SQLite 状态索引。

    索引不可用时（目录只读、磁盘满等）自动退化为 no-op：
    此时 classify 仍然逐张读 XMP，准确性不受影响，只是少了缓存加速。
    这样即使 Skill 被装到只读位置也不会阻断打标。
    """

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.path = Path(db_path) if db_path is not None else default_index_path()
        self.available = True
        self.error = ""
        self._conn: Optional[sqlite3.Connection] = None
        # 并发打标时多个工作线程会同时更新索引。SQLite 单连接不能跨线程使用，
        # 因此显式放开 check_same_thread，并用一把可重入锁把所有访问串行化。
        # 可重入是为了让 get()/_upsert() 这类内部互相调用的方法不会自锁。
        self._lock = threading.RLock()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.path), timeout=10,
                                         check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=10000")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        except (OSError, sqlite3.Error) as exc:
            self.available = False
            self.error = str(exc)
            self._conn = None

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def __enter__(self) -> "Index":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def get(self, media_id: str) -> Optional[dict]:
        with self._lock:
            if self._conn is None:
                return None
            row = self._conn.execute(
                "SELECT * FROM images WHERE media_id=?", (media_id,)).fetchone()
            return dict(row) if row is not None else None

    def find_by_path(self, path: str) -> Optional[dict]:
        """按已知路径查记录。供 NAS 远程图片使用（本地文件不可直接读）。"""
        with self._lock:
            if self._conn is None:
                return None
            target = str(path)
            for row in self._conn.execute("SELECT * FROM images").fetchall():
                if row["path"] == target or target in (row["aliases"] or ""):
                    return dict(row)
            return None

    def count_by_status(self) -> Dict[str, int]:
        with self._lock:
            if self._conn is None:
                return {}
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS n FROM images GROUP BY status").fetchall()
            return {r["status"]: int(r["n"]) for r in rows}

    def all_records(self, status: Optional[str] = None) -> List[dict]:
        with self._lock:
            if self._conn is None:
                return []
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM images WHERE status=? ORDER BY path", (status,)).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM images ORDER BY path").fetchall()
            return [dict(r) for r in rows]

    def _upsert(self, media_id: str, path: Path, status: str, **kw: object) -> None:
        # 整段读-改-写都在同一把锁内，避免并发时 existing 与写入之间被别的线程插入。
        with self._lock:
            if self._conn is None:
                return
            now = _now()
            try:
                st = path.stat()
                size, mtime = st.st_size, st.st_mtime
            except OSError:
                size, mtime = 0, 0
            existing = self.get(media_id) or {}
            aliases = kw.pop("aliases", None)
            if aliases is None:
                aliases = existing.get("aliases", "[]")
            if isinstance(aliases, (list, tuple, set)):
                aliases = json.dumps(sorted(set(str(a) for a in aliases)), ensure_ascii=False)
            fields = {
                "path": str(path), "aliases": aliases, "status": status,
                "size": size, "mtime": mtime,
                "tagged_at": kw.get("tagged_at", existing.get("tagged_at", "")),
                "model": kw.get("model", existing.get("model", "")),
                "prompt_version": kw.get("prompt_version", existing.get("prompt_version", "")),
                "attempts": kw.get("attempts", existing.get("attempts", 0)),
                "last_error": kw.get("last_error", ""),
                "batch_id": kw.get("batch_id", existing.get("batch_id", "")),
                "updated_at": now,
            }
            cols = ", ".join(["media_id"] + list(fields))
            marks = ", ".join(["?"] * (len(fields) + 1))
            assigns = ", ".join(f"{k}=excluded.{k}" for k in fields)
            try:
                self._conn.execute(
                    f"INSERT INTO images ({cols}) VALUES ({marks}) "
                    f"ON CONFLICT(media_id) DO UPDATE SET {assigns}",
                    [media_id] + list(fields.values()))
                self._conn.commit()
            except sqlite3.Error:
                # 索引写失败不应阻断打标；保留 no-op 降级语义。
                pass

    def mark_tagged(self, media_id: str, path: Path, *, tagged_at: str = "",
                    model: str = "", prompt_version: str = "",
                    aliases: Optional[Sequence[str]] = None,
                    batch_id: str = "") -> None:
        self._upsert(media_id, path, STATUS_TAGGED, tagged_at=tagged_at,
                     model=model, prompt_version=prompt_version,
                     aliases=list(aliases or []), last_error="",
                     batch_id=batch_id)

    def mark_untagged(self, media_id: str, path: Path,
                      reason: str = "XMP 中无 AI 标签") -> None:
        """索引与 XMP 冲突时修正索引——XMP 优先。"""
        self._upsert(media_id, path, STATUS_UNTAGGED, last_error=reason)

    def mark_failed(self, media_id: str, path: Path, error: str,
                    attempts: int = 1, batch_id: str = "") -> None:
        with self._lock:
            rec = self.get(media_id) or {}
            self._upsert(media_id, path, STATUS_FAILED, error=str(error)[:1000],
                         attempts=int(rec.get("attempts", 0)) + int(attempts),
                         batch_id=batch_id)

    def mark_skipped(self, media_id: str, path: Path) -> None:
        self._upsert(media_id, path, STATUS_SKIPPED)

    def add_alias(self, media_id: str, path: Path) -> None:
        with self._lock:
            rec = self.get(media_id) or {}
            try:
                current = json.loads(rec.get("aliases") or "[]")
            except (ValueError, TypeError):
                current = []
            current.append(str(path))
            self._upsert(media_id, path, rec.get("status", STATUS_TAGGED),
                         aliases=current)

    def rebuild_from_paths(self, paths: Iterable[Path]) -> int:
        """从 XMP 重建索引，返回写入的记录数。用于索引丢失后的恢复。"""
        n = 0
        for p in paths:
            try:
                mid = media_id_of(p)
            except OSError:
                continue
            status = read_ai_status(p)
            if status.tagged:
                self.mark_tagged(mid, p, tagged_at=status.tagged_at,
                                 model=status.model)
            else:
                self.mark_untagged(mid, p)
            n += 1
        return n


# ---------------------------------------------------------------- 判定与筛选

@dataclass
class Verdict:
    media_id: str
    path: Path
    status: str
    source: str            # xmp / index / xmp+index
    reason: str
    tagged_at: str = ""
    eligible: bool = False  # 是否应进入打标批次

    def describe(self) -> str:
        return f"{self.path} → {self.reason}"


def remote_key(path: Path) -> str:
    """NAS 远程路径的判定 key（前缀 r: 与本地内容哈希区分）。"""
    return "r:" + hashlib.sha256(str(path).encode("utf-8")).hexdigest()


def classify(path: Path, index: Optional[Index] = None,
             include_tagged: bool = False,
             is_remote: bool = False) -> Verdict:
    """单图判定：XMP 权威，索引冲突时以 XMP 为准并反向修正。

    本地文件逐张读 XMP；NAS 远程路径在本地不存在，只能按索引判定——
    此时 XMP 权威性通过「上传回 NAS 前已回读校验」保证，索引丢失时
    需要重新下载图片才能恢复判定。
    """
    path = Path(path)
    if is_remote or not path.is_file():
        rec = index.find_by_path(str(path)) if index is not None else None
        if rec and rec.get("status") == STATUS_TAGGED:
            return Verdict(remote_key(path), path, STATUS_TAGGED, "index",
                           "索引记已打标（远程图，按索引跳过）",
                           str(rec.get("tagged_at") or ""), eligible=include_tagged)
        return Verdict(remote_key(path), path, STATUS_UNTAGGED, "index",
                       "远程图未标记，纳入本次", eligible=True)

    mid = media_id_of(path)
    ai = read_ai_status(path)
    rec = index.get(mid) if index is not None else None

    if ai.tagged:
        # XMP 说已打标 —— 无论索引怎么说，都以 XMP 为准。
        if rec is None or rec.get("status") != STATUS_TAGGED:
            if index is not None:
                index.mark_tagged(mid, path, tagged_at=ai.tagged_at,
                                  model=ai.model)
        return Verdict(mid, path, STATUS_TAGGED, "xmp",
                       f"已打标（XMP，{ai.tagged_at or '时间未知'}）",
                       ai.tagged_at, eligible=include_tagged)

    # XMP 说没打标。若索引却记着 tagged，说明索引过期（例如 XMP 被清掉），
    # 修正索引后重新纳入——这正是「状态丢失」场景的兜底。
    if rec and rec.get("status") == STATUS_TAGGED:
        if index is not None:
            index.mark_untagged(mid, path)
        return Verdict(mid, path, STATUS_UNTAGGED, "index-fixed",
                       "索引记已打标但 XMP 无 AI 标签，已修正并纳入",
                       eligible=True)

    if rec and rec.get("status") in (STATUS_SKIPPED, STATUS_CLAIMED):
        return Verdict(mid, path, rec["status"], "index",
                       f"索引标记为 {rec['status']}，跳过", eligible=False)

    if rec and rec.get("status") == STATUS_FAILED:
        # 第一期不做冷却，失败的下次照常重试（第二期再加租约与冷却）。
        return Verdict(mid, path, STATUS_FAILED, "index",
                       f"上次失败，重新纳入（{(rec.get('last_error') or '')[:60]}）",
                       eligible=True)

    reason = ai.detail if ai.partial else "未打标"
    source = "xmp+index" if rec else "xmp"
    return Verdict(mid, path, STATUS_UNTAGGED, source, reason, eligible=True)


@dataclass
class SelectionResult:
    selected: List[Path] = field(default_factory=list)
    skipped: List[Verdict] = field(default_factory=list)
    alias_groups: Dict[str, List[str]] = field(default_factory=dict)

    @property
    def skipped_count(self) -> int:
        return len(self.skipped)

    def summary(self) -> str:
        parts = [f"共 {len(self.selected) + len(self.skipped)} 张候选："
                 f"待打标 {len(self.selected)} 张，跳过 {len(self.skipped)} 张"]
        if self.alias_groups:
            parts.append(f"归并重复副本 {sum(len(v) for v in self.alias_groups.values())} 张")
        return "；".join(parts)


def dedupe(paths: Iterable[Path], index: Optional[Index] = None, *,
           include_tagged: bool = False,
           is_remote: bool = False) -> SelectionResult:
    """批量筛选：按 media_id 去重 + 按状态过滤。

    同一 media_id 的多个副本只保留一个代表（路径长度短者优先），其余记入
    alias_groups。调用方应在打标成功后把 XMP 同步给这些副本（零模型成本）。
    """
    result = SelectionResult()
    seen: Dict[str, Path] = {}
    aliases: Dict[str, List[str]] = {}

    for raw in paths:
        path = Path(raw)
        try:
            verdict = classify(path, index, include_tagged=include_tagged,
                               is_remote=is_remote)
        except OSError as exc:
            result.skipped.append(Verdict("", path, STATUS_FAILED, "error",
                                          f"无法读取：{exc}"))
            continue
        mid = verdict.media_id

        if mid in seen:
            # 集合内重复：保留一个代表，其余记为 alias。
            aliases.setdefault(mid, []).append(str(path))
            if index is not None:
                index.add_alias(mid, seen[mid])
                index.add_alias(mid, path)
            result.skipped.append(Verdict(mid, path, "duplicate", "dedupe",
                                          f"与 {seen[mid]} 内容相同，归并去重"))
            continue
        seen[mid] = path

        if verdict.eligible:
            result.selected.append(path)
        else:
            result.skipped.append(verdict)

    result.alias_groups = aliases
    return result
