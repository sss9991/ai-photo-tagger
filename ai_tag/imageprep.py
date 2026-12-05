"""上传前的图片尺寸处理。

视觉模型的图像 token 消耗与像素数正相关。把 6000×4000（24MP）的原图缩到
长边 1536（约 1.2MP），通常能把输入 token 降一个数量级，而标签质量几乎无损
——识别主体、场景、光线这类语义任务不需要全分辨率。

三条路径，按「快 → 慢、零依赖 → 重依赖」排序：

1. 长边已达标 → 原字节直接上传，不重编码（保真且省 CPU）
2. 相机 RAW → 提取文件内嵌的 JPEG 预览（大多数厂商都嵌了一张大图），
   失败再退到 rawpy 全解码（可选依赖）
3. 位图 → Pillow 缩放

关键约束：**回写目标永远是原文件**。RAW 打标后写同名 `.xmp` sidecar，
缩略图只在内存里存在，绝不落地、绝不参与回写。
"""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from .xmp_tag import RAW_EXTS

# 长边默认上限。1536 是成本与识别效果的经验平衡点。
DEFAULT_MAX_EDGE = 1536

# JPEG 输出质量。88 在肉眼几乎无损的前提下体积约为 95 的 60%。
JPEG_QUALITY = 88

# 原尺寸的三个等价写法。
_ORIGINAL_TOKENS = {"", "0", "original", "off", "none", "full", "no", "-1"}

# 内嵌预览的最小可接受边（太小的缩略图无识别价值）。
_MIN_PREVIEW_EDGE = 320


class ImagePrepError(Exception):
    """无法生成可用于上传的图像。"""


@dataclass
class Prepared:
    """一次上传准备的产物。只在内存里，不落地。"""

    data: bytes
    mime: str
    width: int
    height: int
    origin: str            # original / resized / raw-preview / raw-decoded
    src_width: int = 0     # 源图长边方向的原始像素
    src_height: int = 0

    @property
    def resized(self) -> bool:
        return self.origin in ("resized", "raw-preview", "raw-decoded")

    def describe(self) -> str:
        # 尺寸取不到时（例如原尺寸直传且没装 Pillow）不要打印 0×0，
        # 那看着像图片损坏，实际只是没解析像素尺寸。
        dims = (f"{self.width}×{self.height}"
                if self.width and self.height else "尺寸未解析")
        if self.origin == "original":
            return f"原图 {dims}"
        label = {
            "resized": "缩略图",
            "raw-preview": "RAW 内嵌预览",
            "raw-decoded": "RAW 解码",
        }.get(self.origin, self.origin)
        src = (f"（源 {self.src_width}×{self.src_height}）"
               if self.src_width and self.src_height else "")
        return f"{label} {dims}{src}"


def normalize_max_edge(value) -> Optional[int]:
    """把命令行/配置里的值统一成 int 或 None（None = 原尺寸）。

    接受 ``1536``、``"1536"``、``"original"``、``"0"``、``None`` 等写法。
    非法值抛 ValueError，由调用方转成友好提示。
    """
    if value is None:
        return None
    if isinstance(value, bool):        # True/False 不是有效尺寸
        raise ValueError("max_edge 需为整数或 'original'")
    if isinstance(value, int):
        if value <= 0:
            return None
        return value
    s = str(value).strip().lower()
    if s in _ORIGINAL_TOKENS:
        return None
    try:
        n = int(s)
    except ValueError as exc:
        raise ValueError(
            f"无法理解的长度限制：{value!r}（用整数像素，或 original 表示原尺寸）"
        ) from exc
    return None if n <= 0 else n


# ---------------------------------------------------------------- 内嵌预览

def _jpeg_size(buf: bytes) -> Optional[Tuple[int, int]]:
    """从 JPEG 字节流里读 SOF 段拿到 (宽, 高)。失败返回 None。"""
    i = 2
    n = len(buf)
    while i + 3 < n:
        if buf[i] != 0xFF:
            i += 1
            continue
        marker = buf[i + 1]
        # 无长度字段的标记
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7 or marker == 0x01:
            i += 2
            continue
        if i + 3 >= n:
            break
        seg_len = struct.unpack(">H", buf[i + 2:i + 4])[0]
        # SOF0..SOF15，排除 DHT(C4) / JPG(C8) / DAC(CC)
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if i + 9 <= n:
                h, w = struct.unpack(">HH", buf[i + 5:i + 9])
                return w, h
            return None
        i += 2 + seg_len
    return None


def extract_embedded_jpeg(data: bytes) -> Optional[bytes]:
    """从 RAW/TIFF 容器里抠出内嵌的 JPEG 预览。

    做法是扫描所有 SOI(FFD8FF) 起点，各自向后找 EOI(FFD9)，
    用 SOF 段的像素尺寸挑最大的那张。比解析完整 TIFF IFD 简单得多，
    且对 ARW / NEF / CR2 / DNG / RAF 等容器通用。
    """
    best: Optional[bytes] = None
    best_pixels = 0
    start = 0
    n = len(data)
    while True:
        soi = data.find(b"\xff\xd8\xff", start)
        if soi < 0:
            break
        eoi = data.find(b"\xff\xd9", soi + 2)
        if eoi < 0:
            break
        chunk = data[soi:eoi + 2]
        size = _jpeg_size(chunk)
        pixels = (size[0] * size[1]) if size else len(chunk)
        # 跳过太小的内嵌缩略图（相机常嵌 160px 小图，无识别价值）
        if size and min(size) >= _MIN_PREVIEW_EDGE and pixels > best_pixels:
            best, best_pixels = chunk, pixels
        start = eoi + 2
    return best


# ---------------------------------------------------------------- 解码

def _decode_with_rawpy(path: Path):
    """用 rawpy（libraw）完整解码 RAW，返回 PIL Image。未安装则返回 None。"""
    try:
        import rawpy  # type: ignore
    except ImportError:
        return None
    from PIL import Image

    try:
        with rawpy.imread(str(path)) as raw:
            rgb = raw.postprocess(use_camera_wb=True, output_bps=8,
                                  no_auto_bright=False)
        return Image.fromarray(rgb, mode="RGB")
    except Exception:
        return None


def _open_with_pillow(path: Path):
    from PIL import Image
    try:
        im = Image.open(path)
        im.load()
        return im
    except Exception:
        return None


def _to_rgb(im):
    """把任意模式转成 RGB，透明区域铺白底，避免导出后出现黑块。"""
    from PIL import Image

    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return im.convert("RGB")


def _fit(im, max_edge: Optional[int]):
    """等比缩到长边不超过 max_edge；None 表示不缩放，已经够小也原样返回。"""
    from PIL import Image

    im = _exif_transpose(im)
    if max_edge is None:
        return im
    w, h = im.size
    if max(w, h) <= max_edge:
        return im
    scale = max_edge / float(max(w, h))
    new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
    return im.resize(new_size, Image.LANCZOS)


def _exif_transpose(im):
    """按 EXIF Orientation 摆正图像（竖拍照片常见）。"""
    try:
        from PIL import ImageOps
        return ImageOps.exif_transpose(im) or im
    except Exception:
        return im


def _encode_jpeg(im) -> bytes:
    buf = io.BytesIO()
    _to_rgb(im).save(buf, format="JPEG", quality=JPEG_QUALITY,
                     optimize=True, progressive=True)
    return buf.getvalue()


# ---------------------------------------------------------------- 主入口

def _missing_pillow() -> "ImagePrepError":
    """把裸 ImportError 翻译成用户能照做的一句话。

    多 Python 环境（系统 python3 / Homebrew / pyenv）下，裸 pip3 常装到别的
    解释器，所以把当前解释器路径直接写进提示里。
    """
    import sys as _sys
    return ImagePrepError(
        "缺少 Pillow，无法生成缩略图。安装："
        f"{_sys.executable} -m pip install pillow"
    )


def prepare(path: Path, max_edge: Optional[int] = DEFAULT_MAX_EDGE) -> Prepared:
    """生成用于上传的图像数据。

    Args:
        path: 原图路径（RAW 也传原文件，不是 sidecar）。
        max_edge: 长边上限像素；None 表示使用原尺寸。

    Returns:
        Prepared：data 为可直接 base64 的字节流，mime 恒为 image/jpeg（原图直传时
        可能是原格式）。

    Raises:
        ImagePrepError: 文件无法解码、缺 Pillow，或 RAW 既无内嵌预览又没装 rawpy。
    """
    try:
        return _prepare_impl(path, max_edge)
    except ImportError:
        # 各解码函数用的是惰性 import，Pillow 缺失时抛的是裸 ImportError。
        # 这里统一收敛成 ImagePrepError，避免上游按「单张图失败」记一笔。
        raise _missing_pillow() from None


def _prepare_impl(path: Path, max_edge: Optional[int]) -> Prepared:
    """prepare 的实际实现。参数与返回值同 prepare。"""
    path = Path(path)
    if not path.is_file():
        raise ImagePrepError(f"文件不存在：{path}")

    ext = path.suffix.lower()
    limit = normalize_max_edge(max_edge)

    # RAW 无论如何都要先解码成 JPEG——模型不吃 ARW/NEF/CR2 这类容器。
    # 「原尺寸」对 RAW 的含义是「不缩放」，而不是「上传原始字节」。
    if ext in RAW_EXTS:
        return _prepare_raw(path, limit)

    # 原尺寸 + 本就是模型可直接读的格式：完全不碰像素，直传原文件。
    if limit is None and ext in (".jpg", ".jpeg", ".png", ".webp"):
        data = path.read_bytes()
        w, h = _quick_size(data)
        return Prepared(data=data, mime=_mime_for(ext), width=w, height=h,
                        origin="original", src_width=w, src_height=h)

    return _prepare_raster(path, limit)


def _mime_for(ext: str) -> str:
    return {".png": "image/png", ".webp": "image/webp", ".tif": "image/tiff",
            ".tiff": "image/tiff", ".heic": "image/heic"}.get(ext, "image/jpeg")


def _quick_size(data: bytes) -> Tuple[int, int]:
    """尽量便宜地取像素尺寸；拿不到返回 (0, 0)。"""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except Exception:
        return 0, 0


def _prepare_raster(path: Path, limit: Optional[int]) -> Prepared:
    im = _open_with_pillow(path)
    if im is None:
        raise ImagePrepError(
            f"无法解码图片：{path.name}（格式 {path.suffix} 可能不被 Pillow 支持）")

    src_w, src_h = im.size
    fitted = _fit(im, limit)
    out_w, out_h = fitted.size

    if (out_w, out_h) == (src_w, src_h):
        # 已达标：原字节直传，省一次编码且不损失画质。
        data = path.read_bytes()
        return Prepared(data=data, mime=_mime_for(path.suffix.lower()),
                        width=out_w, height=out_h, origin="original",
                        src_width=src_w, src_height=src_h)

    data = _encode_jpeg(fitted)
    return Prepared(data=data, mime="image/jpeg", width=out_w, height=out_h,
                    origin="resized", src_width=src_w, src_height=src_h)


def _prepare_raw(path: Path, limit: Optional[int]) -> Prepared:
    raw_bytes = path.read_bytes()

    # 路径 A：内嵌 JPEG 预览。零依赖，真实相机文件命中率很高。
    preview = extract_embedded_jpeg(raw_bytes)
    if preview is not None:
        im = _open_with_pillow_bytes(preview)
        if im is not None:
            src_w, src_h = im.size
            fitted = _fit(im, limit)
            out_w, out_h = fitted.size
            data = preview if (out_w, out_h) == (src_w, src_h) else _encode_jpeg(fitted)
            return Prepared(data=data, mime="image/jpeg", width=out_w, height=out_h,
                            origin="raw-preview", src_width=src_w, src_height=src_h)

    # 路径 B：rawpy 全解码（可选依赖，质量最好）。
    im = _decode_with_rawpy(path)
    if im is not None:
        src_w, src_h = im.size
        fitted = _fit(im, limit)
        out_w, out_h = fitted.size
        return Prepared(data=_encode_jpeg(fitted), mime="image/jpeg",
                        width=out_w, height=out_h, origin="raw-decoded",
                        src_width=src_w, src_height=src_h)

    # 路径 C：Pillow 直接开（DNG / 已线性化 TIFF / 部分厂商容器）。
    im = _open_with_pillow(path)
    if im is not None:
        src_w, src_h = im.size
        fitted = _fit(im, limit)
        out_w, out_h = fitted.size
        return Prepared(data=_encode_jpeg(fitted), mime="image/jpeg",
                        width=out_w, height=out_h, origin="raw-decoded",
                        src_width=src_w, src_height=src_h)

    raise ImagePrepError(
        f"无法从 {path.name} 解码出图像：未找到内嵌 JPEG 预览，Pillow 也打不开。\n"
        f"  解决办法：pip install rawpy（提供完整的 RAW 解码）\n"
        f"  或改用 --max-size original 跳过尺寸处理（但模型仍可能不支持该 RAW）")


def _open_with_pillow_bytes(data: bytes):
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
        return im
    except Exception:
        return None
