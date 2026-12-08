#!/usr/bin/env python3
"""
writeback.py —— 把 AI 打标签结果回写到图片 XMP。

职责：
    1. 读图片现有 XMP（sidecar 优先，JPEG/PNG 读文件内嵌）；
    2. 合并标签：人工标签原样保留，AI 标签加 ai/ 前缀并整体替换（幂等，
       重复打标签不会累积旧 AI 标签）；
    3. 描述：默认只在原描述为空时写入（不覆盖人工描述），可开关；
    4. 元信息：把模型型号、展示名、打标签日期写进自定义 ai 命名空间
       （ai:model / ai:modelDisplay / ai:taggedAt），满足"标签数据含模型型号
       和打标签日期"的溯源要求；
    5. 写盘：JPEG 内嵌 APP1、PNG 内嵌 iTXt、RAW 写同名 .xmp sidecar，
       逐份回读校验、失败回滚（全部复用 xmp_tag.py 的成熟实现）；
    6. 远程图：先写已下载的本地副本，再上传回 NAS 原路径。

依赖：同目录 xmp_tag.py（阶段一 XMP 写层，vendor 自 tools/xmp_tag.py）。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, List, Optional

try:
    from . import xmp_tag as X
except ImportError:
    _here = Path(__file__).resolve().parent
    if str(_here) not in sys.path:
        sys.path.insert(0, str(_here))
    import xmp_tag as X  # type: ignore

if TYPE_CHECKING:
    from .models import TagResult
    from .tasks import ImageRef

# AI 溯源信息的自定义 XMP 命名空间（与标签的 ai/ 前缀呼应）。
NS_AI = "http://ns.local/ai-tag/1.0/"

# 确保序列化时用 ai 前缀而不是 ns0/ns1。
X.ET.register_namespace("ai", NS_AI)


@dataclass
class WritebackResult:
    """单张图片回写结果的说明。"""
    image: str                  # 原始标识（本地路径或远程相对路径）
    targets: List[str] = field(default_factory=list)   # 实际写入位置说明
    uploaded: bool = False      # 是否已上传回 NAS
    remote: str = ""            # 上传回 NAS 的相对路径（本地图为空）


def _set_ai_meta(desc: Any, model_id: str, model_display: str, tagged_at: str) -> None:
    """在 rdf:Description 节点上写 AI 溯源字段。"""
    desc.set(f"{{{NS_AI}}}model", model_id or "")
    desc.set(f"{{{NS_AI}}}modelDisplay", model_display or "")
    desc.set(f"{{{NS_AI}}}taggedAt", tagged_at or "")


def read_ai_meta(root: Any) -> dict:
    """从 XMP 树读回 AI 溯源字段。"""
    desc = X._find_description(root) if root is not None else None
    if desc is None:
        return {}
    return {
        "model": desc.get(f"{{{NS_AI}}}model", ""),
        "modelDisplay": desc.get(f"{{{NS_AI}}}modelDisplay", ""),
        "taggedAt": desc.get(f"{{{NS_AI}}}taggedAt", ""),
    }


def read_ai_result(path: Any, own_only: bool = False) -> Optional[dict]:
    """读取一张图已写入的 AI 打标结果，用于同名文件（如 ARW 复用 JPG）复用。

    只有在「存在 ai/ 前缀标签」且「ai:taggedAt 非空」时才算有效结果——
    与 dedup 的已打标判定一致；半成品（只有其一）或空结果一律返回 None，
    调用方据此回退到正常网络打标。

    own_only=True 时只读这张图**自己**的 XMP（JPG/PNG 读内嵌，不读可能属于
    同名 RAW 的 sidecar），用于「ARW 复用同名 JPG」这类必须区分归属的场景。

    返回字段与 TagResult 对齐：tags / description / model / model_display / tagged_at。
    """
    p = Path(path)
    try:
        if own_only and p.suffix.lower() in (".jpg", ".jpeg", ".png"):
            tree, keywords, desc = X.read_xmp(p)
        else:
            tree, keywords, desc = X.read_image_xmp(p)
    except (OSError, ValueError):
        return None
    ai_tags = [k[len(X.AI_PREFIX):] for k in keywords if k.startswith(X.AI_PREFIX)]
    ai_tags = [t.strip() for t in ai_tags if t.strip()]
    meta = read_ai_meta(tree) if tree is not None else {}
    tagged_at = str(meta.get("taggedAt") or "")
    if not ai_tags or not tagged_at:
        return None
    return {
        "tags": ai_tags,
        "description": (desc or "").strip(),
        "model": str(meta.get("model") or ""),
        "model_display": str(meta.get("modelDisplay") or ""),
        "tagged_at": tagged_at,
    }


def read_own_xmp(path: Path):
    """读这张图**自己**的 XMP 树，绕开可能属于同名邻居的共享 sidecar。

    JPG/PNG：只读内嵌 XMP（文件本身永远只描述自己）；
    RAW/TIFF：仍读自己的 sidecar（非内嵌格式，sidecar 是唯一载体）。
    """
    if path.suffix.lower() in (".jpg", ".jpeg", ".png"):
        return X.read_xmp(path)[0]
    return X.read_image_xmp(path)[0]


def remote_sidecar_of(remote_path: str) -> str:
    """远程图片对应的 sidecar 相对路径（POSIX，换扩展名为 .xmp）。

    NAS 路径必须用 PurePosixPath 处理：Windows 上拿 Path 会把 `/` 当分隔符
    之外的语义，`with_suffix` 结果也不可靠。
    """
    from pathlib import PurePosixPath
    return str(PurePosixPath(remote_path).with_suffix(".xmp"))


# 只能用 sidecar 承载元数据的格式：改原文件有风险，且厂商容器不通用。
# 与 xmp_tag.metadata_targets 的判断保持一致。
SIDECAR_EXTS = {".xmp"} | set(X.RAW_EXTS) | {".tif", ".tiff", ".heic", ".webp"}


def write_paths_for(local: Path, remote: Optional[str] = None) -> List[Path]:
    """决定「这份结果该写到本地的哪些文件」。

    关键：**按远程目标的格式判断，而不是本地副本的格式**。

    远程 RAW 复用同名 JPG 打标时，本地只有一份 JPG 副本（数据来源），
    真正的载体是 `.xmp`。若按本地 JPG 判断就会去改 JPG、并把它传回 NAS，
    等于覆盖远程原图——这正是必须避免的事。

    本地文件（remote 为空）仍按扩展名常规推断。
    """
    if remote:
        from pathlib import PurePosixPath
        ext = PurePosixPath(remote).suffix.lower()
        if ext in SIDECAR_EXTS:
            # 远程目标是 RAW/TIFF：本地写它的 sidecar，绝不改副本本身
            return [local.with_suffix(".xmp")]
        return X.metadata_targets(local)
    return X.metadata_targets(local)


def _read_tree_at(path: Path):
    """按文件自身格式读取 XMP 树，用于写后校验。"""
    ext = Path(path).suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return X.read_xmp_tree_from_text(X.read_embedded_xmp(Path(path)))
    if ext == ".png":
        return X.read_xmp_tree_from_text(X.read_embedded_xmp_png(Path(path)))
    return X.read_xmp(Path(path))[0]


def apply_result(result: "TagResult", img: "ImageRef", *,
                 access: Optional[Any] = None,
                 overwrite_desc: bool = False,
                 prefix: str = X.AI_PREFIX) -> WritebackResult:
    """
    把一个 TagResult 回写到图片。

    result：models.TagResult（含 tags / description / model_id / model_display / tagged_at）。
    img    ：tasks.ImageRef（用于区分本地 / 远程，远程需传 access）。
    access ：NAS 访问器，仅远程图需要。

    返回 WritebackResult。任何写盘失败都会抛出异常（由调用方决定如何记录）。

    远程图的回写原则是「**只上传真正被改动的那个载体**」：

    - JPEG/PNG：改动发生在图片文件自身（内嵌 XMP），上传图片；
    - RAW/TIFF 等：改动发生在同名 sidecar，**只上传 sidecar**，
      绝不上传原图——否则会用下载副本覆盖 NAS 上的原文件，把它的
      mtime / inode / 创建时间全部改掉，而 sidecar 反而没传上去。
    """
    local_path = Path(result.image_path)
    if not local_path.exists():
        raise FileNotFoundError(f"待回写的图片不存在：{local_path}")

    # 1. 读现有 XMP；没有就新建一份
    tree, existing, _old_desc = X.read_image_xmp(local_path)
    tree = tree if tree is not None else X._new_packet()
    # 2. 标签：先删旧 AI 标签，再合并新标签（人工标签保留）
    base = X.strip_ai(existing, prefix)
    merged = X.merge_keywords(base, result.tags, prefix)
    X.set_keywords(tree, merged)

    # 3. 描述：默认只在为空时写
    if result.description:
        X.set_description(tree, result.description, only_if_empty=not overwrite_desc)

    # 4. AI 溯源元信息
    desc_node = X._ensure_desc(tree)
    _set_ai_meta(desc_node, result.model_id, result.model_display, result.tagged_at)

    # 5. 写盘：按**远程目标格式**决定写哪里（远程 RAW 只写 sidecar，不改本地 JPG 副本）。
    #    write_image_xmp 返回「人类可读说明」；远程上传要按路径判断，
    #    所以这里先算出真实路径，再把同一份列表传给写盘函数。
    written_paths = write_paths_for(local_path, getattr(img, "remote", None))
    targets = X.write_image_xmp(local_path, tree, targets=written_paths)

    # 6. 额外校验 AI 溯源字段确实写进去了（write_image_xmp 只校验 dc 字段）。
    #    按「第一个实际写入位置」的格式回读：远程 RAW 场景写的是 sidecar，
    #    此时不能去读本地 JPG 的内嵌（那里根本没有新标签）。
    back = _read_tree_at(written_paths[0])
    got = read_ai_meta(back)
    want = {"model": result.model_id or "", "modelDisplay": result.model_display or "",
            "taggedAt": result.tagged_at or ""}
    if got != want:
        raise RuntimeError(f"AI 溯源字段回读不一致：期望 {want}，实际 {got}")

    # 7. 远程图上传回 NAS —— 只传被改动的载体
    wb = WritebackResult(image=img.local or img.remote or str(local_path),
                         targets=targets)
    if getattr(img, "remote", None):
        if access is None:
            raise RuntimeError("回写远程图需要 NAS 访问层（access）")
        remote = str(img.remote)

        # JPG/PNG 的 sidecar 里可能也有一份（本地副本从 NAS 下下来时就有），
        # 那种情况要一并回传；否则只回传图片本身。
        from pathlib import PurePosixPath
        remote_is_sidecar_only = PurePosixPath(remote).suffix.lower() in SIDECAR_EXTS
        remote_targets: List[str] = []
        for t in written_paths:
            t = Path(t)
            if t == local_path:
                # 兜底保护：远程目标只能靠 sidecar 承载时，绝不能上传图片文件。
                # 否则会用本地副本（可能还是个 JPG）覆盖 NAS 上的 RAW 原图。
                if remote_is_sidecar_only:
                    raise RuntimeError(
                        f"拒绝上传图片文件到只支持 sidecar 的远程目标：{remote}")
                # 内嵌改动 → 传图片文件本身
                access.upload(local_path, remote)
                remote_targets.append(remote)
            else:
                # sidecar 改动 → 传到 NAS 上的同名 .xmp，不碰原图
                dst = remote_sidecar_of(remote)
                access.upload(t, dst)
                remote_targets.append(dst)

        if not remote_targets:      # 理论上不会发生，防御性兜底
            raise RuntimeError(f"没有可上传的回写目标：{written_paths}")

        wb.uploaded = True
        wb.remote = remote
        # 远程场景下 targets 展示 NAS 路径：本地临时副本路径对用户没有意义
        wb.targets = remote_targets
    return wb
