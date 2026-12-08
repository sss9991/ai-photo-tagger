#!/usr/bin/env python3
"""
xmp_tag.py —— 图片标签/描述写入工具（不依赖 Adobe 任何 API）

[VENDORED] 本文件从 /workspace/tools/xmp_tag.py 同步而来（阶段一 XMP 写层），
供 ai_tag 回写 AI 标签时复用（见 writeback.py）。两处内容应保持一致；
修改 JPEG/PNG/sidecar 的 XMP 读写逻辑时请双向同步，避免两套实现漂移。

为什么有这个工具：
    Bridge 17 (macOS 26) 的 ExtendScript 里已经没有 XMPMeta / XMPConst / XMPFile，
    而写多值关键词 dc:subject 只能靠 XMP 工具包。Bridge 的 Metadata 对象官方明写
    "does not support multi-valued properties"，所以「Bridge 写标签」这条路在你这台
    机器上走不通。本工具用纯 Python 直接操作 XMP，绕开 Adobe。

设计原则：
    1. RAW（ARW/NEF/CR2...）只写同名 .xmp sidecar，永远不碰原文件；
    2. JPEG/TIFF 默认也写 sidecar（安全优先），加 --embed 才调 exiftool 嵌入；
    3. 幂等：重复跑不会累积标签；AI 标签统一加 ai/ 前缀，与人工标注分离；
    4. 保留 sidecar 里的其它字段（评级、版权、已有 XMP 结构）。

用法：
    python3 xmp_tag.py scan  --root ~/Pictures --out index.csv
    python3 xmp_tag.py apply --root ~/Pictures --tags ai_tags.tsv --dry-run
    python3 xmp_tag.py apply --root ~/Pictures --tags ai_tags.tsv
    python3 xmp_tag.py search --index index.csv --query 晨雾 --query 坝上
    python3 xmp_tag.py show  --file IMG_0001.ARW
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import os
import re
import shutil
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------- 常量

RAW_EXTS = {".arw", ".sr2", ".srf", ".cr2", ".cr3", ".nef", ".nrw", ".raf",
            ".orf", ".rw2", ".pef", ".dng", ".3fr", ".iiq", ".rwl", ".x3f"}
RASTER_EXTS = {".jpg", ".jpeg", ".tif", ".tiff", ".png", ".heic", ".webp"}
IMAGE_EXTS = RAW_EXTS | RASTER_EXTS

AI_PREFIX = "ai/"

NS_DC = "http://purl.org/dc/elements/1.1/"
NS_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
NS_X = "adobe:ns:meta/"
NS_XMP = "http://ns.adobe.com/xap/1.0/"
NS_PHOTOSHOP = "http://ns.adobe.com/photoshop/1.0/"
NS_EXIF = "http://ns.adobe.com/exif/1.0/"
NS_TIFF = "http://ns.adobe.com/tiff/1.0/"
NS_LR = "http://ns.adobe.com/lightroom/1.0/"

# 写回时保留 Adobe 的标准前缀，避免变成 ns0/ns1。
# 依据：真实 Bridge 17 写出的 ARW sidecar（Sony ILCE-7CR）里用到的命名空间。
ADOBE_NAMESPACES = [
    ("x", NS_X),
    ("rdf", NS_RDF),
    ("dc", NS_DC),
    ("xmp", NS_XMP),
    ("xmpMM", "http://ns.adobe.com/xap/1.0/mm/"),
    ("stEvt", "http://ns.adobe.com/xap/1.0/sType/ResourceEvent#"),
    ("tiff", NS_TIFF),
    ("exif", NS_EXIF),
    ("aux", "http://ns.adobe.com/exif/1.0/aux/"),
    ("exifEX", "http://cipa.jp/exif/1.0/"),
    ("photoshop", NS_PHOTOSHOP),
    ("crd", "http://ns.adobe.com/camera-raw-defaults/1.0/"),
    ("xmpDM", "http://ns.adobe.com/xmp/1.0/DynamicMedia/"),
    ("lr", NS_LR),
]
for _p, _u in ADOBE_NAMESPACES:
    ET.register_namespace(_p, _u)

XPACKET_HEAD = ('<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n')
XPACKET_TAIL = '\n<?xpacket end="w"?>'


# ---------------------------------------------------------------- 数据结构

@dataclass
class Entry:
    path: Path
    rel: str
    ext: str
    size: int
    mtime: str
    sha256: str = ""
    keywords: List[str] = field(default_factory=list)
    description: str = ""
    camera: str = ""
    captured: str = ""
    has_sidecar: bool = False
    action: str = ""
    note: str = ""


# ---------------------------------------------------------------- 文件扫描

def sha256_of(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            buf = fh.read(chunk)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def sidecar_path(img: Path) -> Path:
    return img.with_suffix(".xmp")


def iter_images(root: Path) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")
                       and d not in ("Bridge Cache", "__MACOSX", ".thumbnails")]
        for name in sorted(filenames):
            # macOS 在 FAT/exFAT SD 卡上会生成 ._DSC0001.ARW 这类 AppleDouble
            # 辅助文件。它们不是照片，扫进来只会得到错误路径、0/极小体积和空预览。
            if name.startswith("._") or name.startswith("."):
                continue
            p = Path(dirpath) / name
            if p.suffix.lower() in IMAGE_EXTS:
                yield p


def iso_mtime(p: Path) -> str:
    import datetime as _dt
    return _dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- XMP 读写

def _q(tag: str) -> str:
    return tag


def _find_description(root: ET.Element) -> Optional[ET.Element]:
    """找到 rdf:RDF 下第一个 rdf:Description。"""
    for desc in root.iter(f"{{{NS_RDF}}}Description"):
        return desc
    return None


def _ensure_rdf(xmpmeta: ET.Element) -> ET.Element:
    rdf = xmpmeta.find(f"{{{NS_RDF}}}RDF")
    if rdf is None:
        rdf = ET.SubElement(xmpmeta, f"{{{NS_RDF}}}RDF")
    return rdf


def _ensure_desc(xmpmeta: ET.Element) -> ET.Element:
    rdf = _ensure_rdf(xmpmeta)
    desc = _find_description(rdf)
    if desc is None:
        desc = ET.SubElement(rdf, f"{{{NS_RDF}}}Description")
        desc.set(f"{{{NS_RDF}}}about", "")
    return desc


def _new_packet() -> ET.Element:
    xmpmeta = ET.Element(f"{{{NS_X}}}xmpmeta")
    xmpmeta.set(f"{{{NS_X}}}xmptk", "xmp_tag.py 1.0")
    _ensure_desc(xmpmeta)
    return xmpmeta


def _strip_packet(text: str) -> str:
    """去掉 <?xpacket ...?> 包装，只留 XML 实体。"""
    text = re.sub(r"<\?xpacket[\s\S]*?\?>", "", text, count=2)
    text = re.sub(r"<\?xpacket[^>]*\?>", "", text)
    return text.strip()


def read_xmp(path: Path) -> Tuple[Optional[ET.Element], List[str], str]:
    """读 sidecar 或文件内嵌 XMP，返回 (树, 关键词, 描述)。"""
    raw = ""
    if not path.exists():
        return None, [], ""

    if path.suffix.lower() in (".jpg", ".jpeg"):
        raw = read_embedded_xmp(path)
    elif path.suffix.lower() == ".png":
        raw = read_embedded_xmp_png(path)
    else:
        raw = path.read_text(encoding="utf-8", errors="replace")
    if not raw.strip():
        return None, [], ""

    try:
        root = ET.fromstring(_strip_packet(raw))
    except ET.ParseError:
        # 有的 sidecar 带 BOM 或尾部垃圾，退一步做定点提取
        m = re.search(r"<x:xmpmeta[\s\S]*?</x:xmpmeta>", raw)
        if not m:
            return None, [], ""
        try:
            root = ET.fromstring(m.group(0))
        except ET.ParseError:
            return None, [], ""

    kws: List[str] = []
    for subj in root.iter(f"{{{NS_DC}}}subject"):
        for li in subj.iter(f"{{{NS_RDF}}}li"):
            t = (li.text or "").strip()
            if t:
                kws.append(t)

    desc = ""
    for d in root.iter(f"{{{NS_DC}}}description"):
        for li in d.iter(f"{{{NS_RDF}}}li"):
            lang = li.get("{http://www.w3.org/XML/1998/namespace}lang") or ""
            if lang in ("x-default", ""):
                desc = (li.text or "").strip()
                if lang == "x-default":
                    break
    return root, kws, desc


def same_stem_neighbours(img: Path) -> List[Path]:
    """同目录下与本文件**同名不同扩展名**的图片（不含自己）。

    用于识别「共享 sidecar」冲突：`DSC001.ARW` 与 `DSC001.JPG` 的 sidecar
    都是 `DSC001.xmp`，一张图的标签会串到另一张图上。只查一层目录，
    不递归，扩展名大小写不敏感。
    """
    try:
        names = list(img.parent.iterdir())
    except OSError:
        return []
    me = img.name.lower()
    out = []
    for f in names:
        if f.name.lower() == me or f.suffix.lower() not in IMAGE_EXTS:
            continue
        if f.stem.lower() == img.stem.lower():
            out.append(f)
    return sorted(out, key=lambda p: p.name.lower())


def has_shared_sidecar(img: Path) -> bool:
    """该文件的 sidecar 是否同时属于另一张同名图片（冲突）。

    RAW 与同名 JPG 并存时，`DSC001.xmp` 到底描述谁并不明确；多数软件
    （Bridge / Lightroom / darktable）按 RAW 优先，把 sidecar 当作 RAW 的。
    """
    if img.suffix.lower() not in (".jpg", ".jpeg", ".png"):
        return False
    return bool(same_stem_neighbours(img))


def read_image_xmp(img: Path) -> Tuple[Optional[ET.Element], List[str], str]:
    """
    读一张图的标签。返回 (树, 关键词, 描述)。

    读取优先级按「这个 sidecar 到底属于谁」区分：

    - RAW/TIFF 等非内嵌格式：只读同名 sidecar（同扩展名，多版本并存）；
    - JPEG/PNG：默认优先 sidecar，便于兼容 Bridge 另存的 sidecar；
      **但同目录存在同名不同扩展名的图片（如 DSC001.ARW）时不读 sidecar** ——
      那个 `.xmp` 属于 RAW，读了会把 RAW 的标签算到 JPG 头上，反过来 JPG
      回写（两处都写）还会覆盖 RAW 的标签。
    """
    sc = sidecar_path(img)
    embedded_ok = img.suffix.lower() in (".jpg", ".jpeg", ".png")
    if sc.exists() and not has_shared_sidecar(img):
        tree, kws, desc = read_xmp(sc)
        if tree is not None:
            return tree, kws, desc
    if embedded_ok:
        return read_xmp(img)
    return None, [], ""


def _tmp_beside(path: Path) -> Path:
    """同目录临时文件名。以 . 开头保证不会被当成照片扫进来。"""
    return path.with_name(f".{path.name}.tmp")


def write_xmp(path: Path, root: ET.Element) -> None:
    """原子写 sidecar：同目录临时文件写完整后再替换，失败不会留下半个 XML。"""
    import tempfile
    body = ET.tostring(root, encoding="unicode")
    data = (XPACKET_HEAD + body + XPACKET_TAIL + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp",
                                    dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if path.exists():
            os.chmod(tmp, path.stat().st_mode)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def metadata_targets(img: Path) -> List[Path]:
    """
    一张图需要同步的 XMP 位置。

    RAW 只写 sidecar，原文件一个字节都不碰。
    JPEG 没有 sidecar 时写内嵌 APP1；已有 sidecar 时两处都写。
    这是为了消除「从 sidecar 读、只写 JPEG」造成的分叉：不同软件对 JPEG
    的 sidecar 优先级并不一致，两处一致才不会出现 Bridge 仍显示旧标签。

    例外：同目录存在同名 RAW 时，那个 `.xmp` 属于 RAW，JPEG **只写内嵌**，
    否则会把 RAW 的标签冲掉（也会把 RAW 的拍摄/描述字段改成 JPG 的）。
    """
    sc = sidecar_path(img)
    if img.suffix.lower() in (".jpg", ".jpeg"):
        if has_shared_sidecar(img):
            return [img]
        return [img, sc] if sc.exists() else [img]
    if img.suffix.lower() == ".png":
        # Adobe 对 PNG 读内嵌 iTXt，不读 sidecar；只写内嵌，避免产生没人认领的 .xmp
        return [img]
    return [sc]


def read_xmp_tree_from_text(raw: str) -> Optional[ET.Element]:
    """从 XMP 文本解析树；供写后逐目标校验使用。"""
    if not raw.strip():
        return None
    try:
        return ET.fromstring(_strip_packet(raw))
    except ET.ParseError:
        m = re.search(r"<x:xmpmeta[\s\S]*?</x:xmpmeta>", raw)
        if not m:
            return None
        try:
            return ET.fromstring(m.group(0))
        except ET.ParseError:
            return None


def keywords_and_description(root: Optional[ET.Element]) -> Tuple[List[str], str]:
    """从 XMP 树提取 dc:subject / dc:description，不依赖文件类型。"""
    if root is None:
        return [], ""
    kws: List[str] = []
    for subj in root.iter(f"{{{NS_DC}}}subject"):
        for li in subj.iter(f"{{{NS_RDF}}}li"):
            t = (li.text or "").strip()
            if t:
                kws.append(t)
    desc = ""
    for node in root.iter(f"{{{NS_DC}}}description"):
        for li in node.iter(f"{{{NS_RDF}}}li"):
            lang = li.get("{http://www.w3.org/XML/1998/namespace}lang") or ""
            if lang in ("x-default", ""):
                desc = (li.text or "").strip()
                if lang == "x-default":
                    break
    return kws, desc


def write_image_xmp(img: Path, root: ET.Element,
                    targets: Optional[List[Path]] = None) -> List[str]:
    """
    把同一份 XMP 写到这张照片的全部目标，并逐份回读校验。

    targets：显式指定要写的位置。默认按 `metadata_targets(img)` 推断。
        需要显式传入的场景：本地副本是「替代素材」——比如用同名 JPG 代表
        远程 RAW 打标时，本地只有 JPG 副本，但真正要写的是 `.xmp`（远程
        RAW 的载体），此时必须写 sidecar 而不是改 JPG。

    返回实际写入位置说明。任何一步失败都会恢复原文件/原 sidecar，
    不留下半套新元数据。JPEG 备份只在函数运行期间存在，成功后删除。

    只改元数据载体，不做任何会连带改动**其它图片文件**的操作：同目录同名
    的邻居（如 DSC001.ARW 之于 DSC001.JPG）不参与备份、不参与回滚，也不会
    被写入或替换。
    """
    import datetime as _dt
    import tempfile

    # Adobe 会按 MetadataDate 判断元数据是否更新；只改 dc:subject 而不更新它，
    # 某些缓存较旧的软件可能继续展示旧值。
    desc = _ensure_desc(root)
    desc.set(f"{{{NS_XMP}}}MetadataDate",
             _dt.datetime.now().astimezone().isoformat(timespec="seconds"))

    targets = list(targets) if targets is not None else metadata_targets(img)
    body = ET.tostring(root, encoding="unicode")
    packet = XPACKET_HEAD + body + XPACKET_TAIL

    # 回滚基准取「本次真正要写的那个 sidecar」，而不是按 img 推断的——
    # 用同名 JPG 代替远程 RAW 打标时，img 是 JPG，但要写/回滚的是 .xmp。
    sidecar_targets = [t for t in targets if t.suffix.lower() == ".xmp"]
    old_sidecar = sidecar_targets[0] if sidecar_targets else sidecar_path(img)
    sidecar_before = old_sidecar.read_bytes() if old_sidecar.exists() else None
    backup: Optional[Path] = None
    jpeg_original_mode = None
    try:
        if img in targets:
            # 备份在同目录，保证失败恢复时仍然是同一文件系统上的原子替换。
            # 注意：备份的是**当前这张图本身**，不是任何同名邻居。
            jpeg_original_mode = img.stat().st_mode
            fd, name = tempfile.mkstemp(prefix="." + img.name + ".photo-backup-",
                                        dir=str(img.parent))
            with os.fdopen(fd, "wb") as fh:
                fh.write(img.read_bytes())
            backup = Path(name)

        for target in targets:
            if target.suffix.lower() in (".jpg", ".jpeg"):
                embed_xmp_in_jpeg(target, packet)
                os.chmod(target, jpeg_original_mode)
            elif target.suffix.lower() == ".png":
                embed_xmp_in_png(target, packet)
                os.chmod(target, jpeg_original_mode)
            else:
                write_xmp(target, root)

        # 关键：不能只调用 read_image_xmp()。它带优先级，可能读了 A 就掩盖 B 没写上。
        for target in targets:
            if target.suffix.lower() in (".jpg", ".jpeg"):
                back = read_xmp_tree_from_text(read_embedded_xmp(target))
                where = "JPEG 内嵌 XMP"
            elif target.suffix.lower() == ".png":
                back = read_xmp_tree_from_text(read_embedded_xmp_png(target))
                where = "PNG 内嵌 XMP(iTXt)"
            else:
                back = read_xmp_tree_from_text(target.read_text(encoding="utf-8"))
                where = str(target)
            want_kws, want_desc = keywords_and_description(root)
            got_kws, got_desc = keywords_and_description(back)
            if got_kws != want_kws or got_desc != want_desc:
                raise RuntimeError(
                    f"{where} 回读不一致：标签 {got_kws!r}，描述 {got_desc!r}")
        def _where(t):
            if t == img:
                ext = t.suffix.lower()
                return "PNG 内嵌 XMP(iTXt)" if ext == ".png" else "JPEG 内嵌 XMP"
            return str(t)
        return [_where(t) for t in targets]
    except Exception:
        # 回滚：本图恢复原字节；本图 sidecar 原来有就恢复，原来没有就删除新建的。
        if backup is not None and backup.exists():
            os.replace(backup, img)
            backup = None      # 已被移走，别在 finally 里再删（会删掉刚恢复的原图）
            if jpeg_original_mode is not None:
                try:
                    os.chmod(img, jpeg_original_mode)
                except OSError:
                    pass
        if sidecar_before is None:
            old_sidecar.unlink(missing_ok=True)
        else:
            fd, name = tempfile.mkstemp(prefix="." + old_sidecar.name + ".rollback-",
                                        dir=str(old_sidecar.parent))
            with os.fdopen(fd, "wb") as fh:
                fh.write(sidecar_before)
            os.replace(name, old_sidecar)
        raise
    finally:
        if backup is not None:
            backup.unlink(missing_ok=True)


def _normalize_children(desc: ET.Element) -> None:
    """
    统一子元素顺序：先 description，再 subject，其余保持原序。
    不这么做的话，第二次运行会因为“删了又加”导致元素顺序变化，
    文件内容虽等价但字节不同，幂等测试就过不了。
    """
    desc_tag = f"{{{NS_DC}}}description"
    subj_tag = f"{{{NS_DC}}}subject"
    descs = [c for c in desc if c.tag == desc_tag]
    subjs = [c for c in desc if c.tag == subj_tag]
    rest = [c for c in desc if c.tag not in (desc_tag, subj_tag)]

    for c in list(desc):
        desc.remove(c)
    for c in descs + subjs + rest:
        desc.append(c)


def set_keywords(root: ET.Element, keywords: Sequence[str]) -> None:
    desc = _ensure_desc(root)
    for old in desc.findall(f"{{{NS_DC}}}subject"):
        desc.remove(old)

    subj = ET.SubElement(desc, f"{{{NS_DC}}}subject")
    bag = ET.SubElement(subj, f"{{{NS_RDF}}}Bag")
    for k in keywords:
        li = ET.SubElement(bag, f"{{{NS_RDF}}}li")
        li.text = k
    _normalize_children(desc)


def set_description(root: ET.Element, text: str, only_if_empty: bool = True) -> bool:
    desc = _ensure_desc(root)
    if only_if_empty:
        existing = ""
        for d in desc.findall(f"{{{NS_DC}}}description"):
            for li in d.iter(f"{{{NS_RDF}}}li"):
                lang = li.get("{http://www.w3.org/XML/1998/namespace}lang") or ""
                if lang in ("x-default", ""):
                    existing = (li.text or "").strip()
        if existing:
            return False

    for old in desc.findall(f"{{{NS_DC}}}description"):
        desc.remove(old)

    node = ET.SubElement(desc, f"{{{NS_DC}}}description")
    alt = ET.SubElement(node, f"{{{NS_RDF}}}Alt")
    li = ET.SubElement(alt, f"{{{NS_RDF}}}li")
    li.set("{http://www.w3.org/XML/1998/namespace}lang", "x-default")
    li.text = text
    _normalize_children(desc)
    return True


# ---------------------------------------------------------------- 标签合并

def merge_keywords(existing: Iterable[str], incoming: Iterable[str],
                   prefix: str = AI_PREFIX) -> List[str]:
    """
    人工标签原样保留；AI 标签统一加前缀；已带前缀的不重复加；保持出现顺序去重。
    注意：这里不清理旧的 AI 标签 —— 那是 apply 时按“替换”语义单独处理的。
    """
    out: List[str] = []
    seen = set()

    def push(k: str) -> None:
        if k and k not in seen:
            seen.add(k)
            out.append(k)

    for k in existing:
        push(k.strip())
    for k in incoming:
        k = k.strip()
        if not k:
            continue
        if prefix and not k.startswith(prefix):
            k = prefix + k
        push(k)
    return out


def strip_ai(keywords: Iterable[str], prefix: str = AI_PREFIX) -> List[str]:
    return [k for k in keywords if not k.startswith(prefix)]


# ---------------------------------------------------------------- tags.tsv

def parse_tags(path: Path) -> Dict[str, Dict[str, object]]:
    """
    TSV：匹配键 \t 标签(逗号分隔) \t 描述
    匹配键可以是文件名，也可以是相对 root 的路径。以 # 开头为注释。
    """
    table: Dict[str, Dict[str, object]] = {}
    text = path.read_text(encoding="utf-8-sig")
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.rstrip("\r\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        key = parts[0].strip()
        tags = [t.strip() for t in parts[1].split(",") if t.strip()]
        desc = parts[2].strip() if len(parts) > 2 else ""
        table[key] = {"tags": tags, "desc": desc}
    return table


def lookup(table: Dict[str, Dict[str, object]], rel: str, name: str) -> Optional[Dict[str, object]]:
    """
    匹配优先级：完整相对路径 → 文件名 → 路径后缀（按目录边界）。
    第三条是为“AI 侧只拿到局部相对路径”的情况兜底，
    例如根目录是 /Pictures，而 TSV 里写的是 选片/DSC00103.JPG。
    """
    if rel in table:
        return table[rel]
    if name in table:
        return table[name]

    parts = rel.replace("\\", "/").split("/")
    for i in range(1, len(parts)):
        cand = "/".join(parts[i:])
        if cand in table:
            return table[cand]
    return None


# ---------------------------------------------------------------- 写盘

def exiftool_available() -> Optional[str]:
    return shutil.which("exiftool")


# ------------------------------ PNG 原生嵌入（iTXt 块，Adobe 标准）

PNG_XMP_KEYWORD = "XML:com.adobe.xmp"


def _png_chunks(data: bytes) -> List[Tuple[str, int, int]]:
    """遍历 PNG 块，返回 (type, 数据起始偏移, 数据长度)。"""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("不是 PNG（缺少签名）")
    chunks: List[Tuple[str, int, int]] = []
    i = 8
    n = len(data)
    while i + 8 <= n:
        length = struct.unpack(">I", data[i:i + 4])[0]
        typ = data[i + 4:i + 8].decode("latin1")
        data_start = i + 8
        if data_start + length > n:
            raise ValueError("PNG 块越界")
        chunks.append((typ, data_start, length))
        i = data_start + length + 4  # 跳过 4 字节 CRC
        if typ == "IEND":
            break
    return chunks


def read_embedded_xmp_png(path: Path) -> str:
    """从 PNG 的 iTXt 块读 XMP。"""
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    try:
        chunks = _png_chunks(data)
    except ValueError:
        return ""
    for typ, start, length in chunks:
        if typ != "iTXt":
            continue
        seg = data[start:start + length]
        # iTXt: keyword\0 compression(1) method(1) lang\0 translated\0 text
        k_end = seg.find(b"\x00")
        if k_end < 0:
            continue
        keyword = seg[:k_end].decode("latin1", "replace")
        if keyword != PNG_XMP_KEYWORD:
            continue
        comp = seg[k_end + 1]
        method = seg[k_end + 2]
        # 语言标签
        lang_end = seg.find(b"\x00", k_end + 3)
        if lang_end < 0:
            continue
        trans_end = seg.find(b"\x00", lang_end + 1)
        if trans_end < 0:
            continue
        text = seg[trans_end + 1:]
        if comp == 1:
            if method != 0:
                continue
            import zlib
            try:
                text = zlib.decompress(text)
            except zlib.error:
                continue
        return text.decode("utf-8", "replace")
    return ""


def embed_xmp_in_png(path: Path, packet: str) -> None:
    """
    把 XMP 写入 PNG 的 iTXt 块（keyword=XML:com.adobe.xmp，压缩存储）。
    替换已有的 XMP iTXt 块，其余块原样保留。写完自检：块结构 + 能重新读出 + Pillow 能打开。
    """
    import zlib
    data = path.read_bytes()
    chunks = _png_chunks(data)

    keyword = PNG_XMP_KEYWORD.encode("latin1")
    compressed = zlib.compress(packet.encode("utf-8"))
    # iTXt 标准：keyword\0 + comp(1) + method(1) + lang\0 + translated\0 + text
    # 这里 comp=1（zlib 压缩）、method=0、语言标签和翻译关键词都为空。
    seg = keyword + b"\x00\x01\x00\x00\x00" + compressed

    out = bytearray(data[:8])
    replaced = False
    for typ, start, length in chunks:
        if typ == "iTXt":
            k_end = data.find(b"\x00", start, start + length)
            if k_end >= 0 and data[start:k_end].decode("latin1", "replace") == PNG_XMP_KEYWORD:
                if not replaced:
                    out += struct.pack(">I", len(seg)) + b"iTXt" + seg
                    out += struct.pack(">I", zlib.crc32(b"iTXt" + seg) & 0xFFFFFFFF)
                    replaced = True
                continue
        # 原样拷贝该块：length(4) + type(4) + data(length) + crc(4)
        out += data[start - 8:start + length + 4]

    if not replaced:
        # 插到 IHDR 之后（第一个块就是 IHDR）
        ihdr_end = 33  # 签名(8) + IHDR 完整块(4+4+13+4)
        new_block = struct.pack(">I", len(seg)) + b"iTXt" + seg
        new_block += struct.pack(">I", zlib.crc32(b"iTXt" + seg) & 0xFFFFFFFF)
        out = bytearray(data[:ihdr_end] + new_block + data[ihdr_end:])

    tmp = _tmp_beside(path)
    tmp.write_bytes(bytes(out))

    # 自检
    try:
        _png_chunks(tmp.read_bytes())
    except ValueError as exc:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"写入后 PNG 结构损坏：{exc}") from exc
    if read_embedded_xmp_png(tmp) != packet:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("写入后回读 XMP 不一致")
    try:
        from PIL import Image
        with Image.open(tmp) as im:
            im.verify()
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"写入后 PNG 无法解码，已放弃：{exc}") from exc
    tmp.replace(path)


# ------------------------------ JPEG 原生嵌入（不依赖 exiftool）

JPEG_XMP_SIG = b"http://ns.adobe.com/xap/1.0/\x00"
JPEG_EXIF_SIG = b"Exif\x00\x00"


def _jpeg_segments(data: bytes) -> Tuple[List[Tuple[int, int, int, bytes]], int]:
    """
    遍历 JPEG 段，返回 (段列表, 扫描数据起点)。
    段列表元素：(起始偏移, 结束偏移, marker, 负载)
    """
    if not data.startswith(b"\xff\xd8"):
        raise ValueError("不是 JPEG（缺少 SOI）")
    segs: List[Tuple[int, int, int, bytes]] = []
    i = 2
    n = len(data)
    while i < n - 1:
        if data[i] != 0xFF:
            break
        j = i + 1
        while j < n and data[j] == 0xFF:
            j += 1
        if j >= n:
            break
        marker = data[j]
        if marker == 0xD9:            # EOI
            break
        if marker == 0xDA:            # SOS，之后是压缩数据，不再解析
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            i = j + 1
            continue
        if j + 3 > n:
            break
        length = struct.unpack(">H", data[j + 1:j + 3])[0]
        end = j + 1 + length
        if end > n:
            break
        segs.append((i, end, marker, data[j + 3:end]))  # 跳过 2 字节长度字段
        i = end
    return segs, i


def has_embedded_xmp(path: Path) -> bool:
    try:
        data = path.read_bytes()
        segs, _ = _jpeg_segments(data)
    except Exception:  # noqa: BLE001
        return False
    return any(m == 0xE1 and p.startswith(JPEG_XMP_SIG) for _, _, m, p in segs)


def embed_xmp_in_jpeg(path: Path, packet: str) -> None:
    """
    把 XMP 写入 JPEG 的 APP1 段。先删掉已有的 XMP APP1，再插新段，其余字节原样保留。
    写完后自检：① 段结构可解析 ② 能重新读出 XMP ③ Pillow 能打开。
    """
    data = path.read_bytes()
    segs, scan_start = _jpeg_segments(data)

    payload = JPEG_XMP_SIG + packet.encode("utf-8")
    if len(payload) + 2 > 0xFFFF:
        raise ValueError("XMP 包过大，超过单个 APP1 段上限")

    new_seg = b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload

    out = bytearray(b"\xff\xd8")
    out += new_seg                      # XMP 紧跟在 SOI 之后，兼容性最好
    for start, end, marker, pl in segs:
        if marker == 0xE1 and pl.startswith(JPEG_XMP_SIG):
            continue                    # 丢弃旧 XMP
        out += data[start:end]
    out += data[scan_start:]            # SOS + 压缩数据 + EOI

    tmp = _tmp_beside(path)
    tmp.write_bytes(bytes(out))

    # 自检 1：段结构
    try:
        segs2, _ = _jpeg_segments(tmp.read_bytes())
    except Exception as exc:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"写入后段结构损坏：{exc}") from exc
    if not any(m == 0xE1 and p.startswith(JPEG_XMP_SIG) for _, _, m, p in segs2):
        tmp.unlink(missing_ok=True)
        raise RuntimeError("写入后找不到 XMP 段")

    # 自检 2：能被 Pillow 正常解码（说明基本结构没坏）
    try:
        from PIL import Image  # 可选依赖
        with Image.open(tmp) as im:
            im.verify()
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"写入后图片无法解码，已放弃：{exc}") from exc

    tmp.replace(path)


def read_embedded_xmp(path: Path) -> str:
    try:
        data = path.read_bytes()
        segs, _ = _jpeg_segments(data)
    except Exception:  # noqa: BLE001
        return ""
    for _, _, m, pl in segs:
        if m == 0xE1 and pl.startswith(JPEG_XMP_SIG):
            return pl[len(JPEG_XMP_SIG):].decode("utf-8", "replace")
    return ""


def embed_with_exiftool(img: Path, keywords: Sequence[str], desc: str) -> Tuple[bool, str]:
    """用 exiftool 把关键词/描述直接嵌入文件（JPEG/TIFF 用）。"""
    exe = exiftool_available()
    if not exe:
        return False, "exiftool 未安装"
    cmd = [exe, "-overwrite_original", "-charset", "utf8"]
    cmd.append("-Subject=" + ", ".join(keywords) if keywords else "-Subject=")
    if desc:
        cmd.append("-Description=" + desc)
    cmd.append(str(img))
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        return r.returncode == 0, (r.stderr or r.stdout).strip()[:200]
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


# ---------------------------------------------------------------- 命令

def cmd_scan(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"目录不存在：{root}", file=sys.stderr)
        return 2

    rows: List[Entry] = []
    for p in iter_images(root):
        try:
            st = p.stat()
        except OSError:
            continue
        sc = sidecar_path(p)
        entry = Entry(
            path=p,
            rel=str(p.relative_to(root)),
            ext=p.suffix.lower().lstrip("."),
            size=st.st_size,
            mtime=iso_mtime(p),
            has_sidecar=sc.exists(),
        )
        tree, kws, desc = read_image_xmp(p)
        entry.keywords = kws
        entry.description = desc
        rows.append(entry)

    out = Path(args.out).expanduser()
    with out.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        w.writerow(["relpath", "name", "ext", "size", "mtime",
                    "sidecar", "keywords", "description"])
        for e in rows:
            w.writerow([e.rel, e.path.name, e.ext, e.size, e.mtime,
                        "Y" if e.has_sidecar else "N",
                        " | ".join(e.keywords), e.description])

    print(f"扫描完成：{len(rows)} 张 → {out}")
    with_side = sum(1 for e in rows if e.has_sidecar)
    print(f"  已有 sidecar：{with_side}")
    print(f"  已有标签  ：{sum(1 for e in rows if e.keywords)}")
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser().resolve()
    tags_file = Path(args.tags).expanduser()
    if not root.is_dir():
        print(f"目录不存在：{root}", file=sys.stderr)
        return 2
    if not tags_file.exists():
        print(f"标签文件不存在：{tags_file}", file=sys.stderr)
        return 2

    table = parse_tags(tags_file)
    images = list(iter_images(root))
    if args.limit:
        images = images[: args.limit]

    done = written = skipped = failed = 0
    for p in images:
        rel = str(p.relative_to(root))
        hit = lookup(table, rel, p.name)
        sc = sidecar_path(p)

        tree, existing, old_desc = read_image_xmp(p)
        if hit is None:
            skipped += 1
            print(f"  - {rel}  无标签，跳过")
            continue

        done += 1
        tree = tree if tree is not None else _new_packet()

        # 替换语义：先删掉本工具此前写入的 AI 标签，再合并新标签
        base = strip_ai(existing, AI_PREFIX)
        merged = merge_keywords(base, hit["tags"], AI_PREFIX)  # type: ignore[arg-type]
        desc = str(hit["desc"] or "")

        if args.dry_run:
            n_ai = sum(1 for k in merged if k.startswith(AI_PREFIX))
            print(f"  ~ {rel}  {len(existing)}→{len(merged)}  {n_ai} 项AI")
            continue

        try:
            set_keywords(tree, merged)
            if desc:
                set_description(tree, desc, only_if_empty=not args.overwrite_desc)

            if args.embed and p.suffix.lower() in (".jpg", ".jpeg"):
                body = ET.tostring(tree, encoding="unicode")
                try:
                    embed_xmp_in_jpeg(p, XPACKET_HEAD + body + XPACKET_TAIL)
                    written += 1
                    print(f"  + {rel}  嵌入 {len(merged)} 个标签（原生 APP1）")
                    if sc.exists():
                        print(f"      ! 已存在 {sc.name}，未删除；同名字段可能重复，建议手动清理")
                    continue
                except Exception as exc:  # noqa: BLE001
                    print(f"  ! {rel}  原生嵌入失败({exc})，退回 sidecar")

            if args.embed and exiftool_available() and p.suffix.lower() not in (".jpg", ".jpeg"):
                ok, msg = embed_with_exiftool(p, merged, desc)
                if ok:
                    written += 1
                    print(f"  + {rel}  嵌入 {len(merged)} 个标签（exiftool）")
                    continue
                print(f"  ! {rel}  exiftool 失败({msg})，退回 sidecar")

            write_xmp(sc, tree)
            written += 1
            print(f"  + {rel}  → {sc.name}  {len(merged)} 个标签")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  × {rel}  失败：{exc}", file=sys.stderr)

    print(f"\n完成：命中 {done}，写入 {written}，跳过 {skipped}，失败 {failed}")
    if args.dry_run:
        print("（dry-run，未写任何文件）")
    return 0 if failed == 0 else 1


def cmd_search(args: argparse.Namespace) -> int:
    idx = Path(args.index).expanduser()
    if not idx.exists():
        print(f"索引不存在：{idx}（先跑 scan）", file=sys.stderr)
        return 2

    terms = [t.strip().lower() for t in args.query if t.strip()]
    rows = []
    with idx.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            hay = (row.get("keywords", "") + " " + row.get("description", "") + " "
                   + row.get("name", "")).lower()
            if args.mode == "all":
                if all(t in hay for t in terms):
                    rows.append(row)
            else:
                if any(t in hay for t in terms):
                    rows.append(row)

    if not rows:
        print(f"没有匹配「{' '.join(args.query)}」的图片")
        return 0

    print(f"命中 {len(rows)} 张（{args.mode} 模式）：\n")
    for r in rows[: args.top]:
        kws = r.get("keywords", "")
        desc = r.get("description", "")
        print(f"  {r['relpath']}")
        if kws:
            print(f"      标签：{kws}")
        if desc:
            print(f"      描述：{desc}")
    if len(rows) > args.top:
        print(f"\n  …另有 {len(rows) - args.top} 张，用 --top 调整显示数量")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    p = Path(args.file).expanduser()
    if not p.exists():
        print(f"文件不存在：{p}", file=sys.stderr)
        return 2
    sc = sidecar_path(p)
    tree, kws, desc = read_image_xmp(p)
    print(f"文件：{p}")
    print(f"sidecar：{sc if sc.exists() else '（无）'}")
    print(f"关键词：{' | '.join(kws) if kws else '（空）'}")
    print(f"描述  ：{desc or '（空）'}")
    if tree is not None:
        print(f"XMP 根节点：{tree.tag}")
    return 0


# ---------------------------------------------------------------- 入口

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="xmp_tag.py",
        description="图片标签/描述写入（纯 Python，不依赖 Adobe）",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="扫描目录，生成索引 CSV")
    s.add_argument("--root", required=True)
    s.add_argument("--out", default="index.csv")
    s.set_defaults(func=cmd_scan)

    a = sub.add_parser("apply", help="把 TSV 里的标签写进 XMP")
    a.add_argument("--root", required=True)
    a.add_argument("--tags", required=True)
    a.add_argument("--dry-run", action="store_true", help="只打印，不写文件")
    a.add_argument("--embed", action="store_true", help="JPEG/TIFF 用 exiftool 嵌入")
    a.add_argument("--overwrite-desc", action="store_true", help="覆盖已有描述")
    a.add_argument("--limit", type=int, default=0, help="只处理前 N 张")
    a.set_defaults(func=cmd_apply)

    q = sub.add_parser("search", help="按标签/描述搜索索引")
    q.add_argument("--index", required=True)
    q.add_argument("--query", action="append", required=True)
    q.add_argument("--mode", choices=["any", "all"], default="all")
    q.add_argument("--top", type=int, default=20)
    q.set_defaults(func=cmd_search)

    w = sub.add_parser("show", help="查看某张图的标签")
    w.add_argument("--file", required=True)
    w.set_defaults(func=cmd_show)

    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
