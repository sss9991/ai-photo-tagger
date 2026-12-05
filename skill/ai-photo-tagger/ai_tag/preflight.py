"""运行环境自检。

起因：v1.1.0 引入上传前缩放后，Pillow 从「可选」变成「按需必需」。
缺依赖时原实现是在处理每张图时各自抛 ImportError，于是 9 张图报 9 次
`No module named 'PIL'`——噪音大、信息量零，用户看不出该干什么。

这里把「环境是否可用」和「单张图是否识别成功」彻底分开：
扫描完先自检一次，缺什么一次说清，附上可直接粘贴的修复命令。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import List

LEVEL_ERROR = "error"   # 阻断：继续跑只会全盘失败
LEVEL_WARN = "warn"     # 降级：能跑，但有功能受限


@dataclass
class Issue:
    """一条环境问题。"""

    level: str
    title: str
    detail: str
    fix: str

    @property
    def blocking(self) -> bool:
        return self.level == LEVEL_ERROR


def pillow_available() -> bool:
    try:
        import PIL  # noqa: F401
    except ImportError:
        return False
    return True


def rawpy_available() -> bool:
    try:
        import rawpy  # noqa: F401
    except ImportError:
        return False
    return True


def _pip_hint(pkg: str) -> str:
    """给出装到当前解释器的命令。

    多 Python 环境（系统 python3 / Homebrew / pyenv）下，裸 `pip3 install`
    经常装到另一个解释器，然后继续报同样的错——所以把解释器路径写出来。
    """
    return f"{sys.executable} -m pip install {pkg}"


def check_imaging(needs_pillow: bool = True, has_raw: bool = False) -> List[Issue]:
    """检查上传前处理所需的依赖。

    Args:
        needs_pillow: 本次运行是否真的要用 Pillow。原尺寸模式 + 非 RAW 文件
            走的是字节直传，完全不碰像素，此时缺 Pillow 不影响运行。
        has_raw: 待处理列表里是否有相机 RAW。RAW 无论如何都要解码成 JPEG。
    """
    issues: List[Issue] = []

    if needs_pillow and not pillow_available():
        # 有 RAW 时，阻断原因一定是解码（RAW 必须转 JPEG），与是否缩放无关。
        why = "相机 RAW 解码" if has_raw else "缩略图生成"
        issues.append(Issue(
            level=LEVEL_ERROR,
            title="缺少 Pillow（图片处理依赖）",
            detail=f"本次需要{why}，这一步依赖 Pillow。\n"
                   "（v1.0.x 是原样上传字节、不碰像素，所以过去不需要它。）",
            fix=_pip_hint("pillow") + "\n"
                "若报 pip 不存在，改用：python3 -m ensurepip --upgrade",
        ))

    if has_raw and not rawpy_available():
        issues.append(Issue(
            level=LEVEL_WARN,
            title="相机 RAW 支持受限（未安装 rawpy）",
            detail="RAW 会优先提取文件内嵌的 JPEG 预览，这一步零依赖、多数相机都成功；\n"
                   "只有提取失败时才会退到 rawpy 完整解码。现在失败就无兜底了。",
            fix=_pip_hint("rawpy") + "   # 可选，装了更稳",
        ))

    return issues


def blocking(issues: List[Issue]) -> List[Issue]:
    return [i for i in issues if i.blocking]


def warnings(issues: List[Issue]) -> List[Issue]:
    return [i for i in issues if not i.blocking]


def render(issues: List[Issue]) -> str:
    lines: List[str] = []
    for i in issues:
        lines.append(("✗ " if i.blocking else "! ") + i.title)
        for ln in i.detail.splitlines():
            lines.append("    " + ln)
        lines.append("    修复：")
        for ln in i.fix.splitlines():
            lines.append("      " + ln)
        lines.append("")
    return "\n".join(lines).rstrip()


def report(issues: List[Issue], stream=None) -> None:
    stream = stream or sys.stderr
    if not issues:
        return
    print("", file=stream)
    print(render(issues), file=stream)
    print("", file=stream)
