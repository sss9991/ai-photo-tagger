#!/usr/bin/env python3
"""
storage.py —— 文件访问层，首版实现 Samba(SMB) 协议，接口抽象为后续 AFP/DLNA 留扩展点。

设计：
    FileAccess 是统一接口（list / download / upload / read_bytes / exists）。
    SambaAccess 实现「双协议栈自动降级」：
        1. 优先 smbprotocol（SMB 2.0.2+），现代 NAS / Windows 通用；
        2. 失败自动回退 pysmb（SMB1），兼容海康 HIKSEMI OS 等只支持旧
           精简 SMB 实现的设备（如 MAGE20 Pro，它对 smbprotocol 的握手
           会直接掐断连接，报 "No route to host"）。
    其余协议后续各写一个子类即可，上层（tasks.py）只依赖 FileAccess。

敏感信息（host / user / password / share）一律来自 Config，不硬编码。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import List, Optional

try:
    from . import config as C
except ImportError:
    import config as C  # type: ignore


class StorageError(RuntimeError):
    pass


@dataclass
class RemoteFile:
    name: str
    path: str       # 相对于 share 根的 POSIX 路径
    size: int
    is_dir: bool


class FileAccess:
    """NAS 文件访问统一接口。协议无关。"""

    def list(self, remote_dir: str = "") -> List[RemoteFile]:
        raise NotImplementedError

    def read_bytes(self, remote_path: str) -> bytes:
        raise NotImplementedError

    def download(self, remote_path: str, local_path: Path) -> Path:
        raise NotImplementedError

    def upload(self, local_path: Path, remote_path: str) -> str:
        """上传并原子替换远程文件：先写同目录临时文件，成功后再 rename 覆盖目标。

        这样 NAS 上传中途断线只会留下临时文件，不会损坏原文件。
        """
        raise NotImplementedError

    def exists(self, remote_path: str) -> bool:
        raise NotImplementedError

    def close(self) -> None:
        """释放连接资源。"""


def _clean(remote_path: str) -> str:
    """把用户给的路径归一化成以 / 开头、不含 ./ 的 POSIX 相对路径。"""
    p = PurePosixPath(remote_path)
    s = str(p).lstrip("/")
    return "" if s in ("", ".") else s


def _temp_remote_path(remote_path: str) -> str:
    """生成与目标同目录的临时路径，用于「先写临时文件、再原子替换」。

    用 . 前缀 + 随机后缀，避免与真实文件/目录混淆，也避免被当作图片扫描。
    目标路径必须已通过 _clean 归一化。
    """
    import uuid
    p = PurePosixPath(remote_path)
    tmp_name = f".{p.name}.{uuid.uuid4().hex[:8]}.tmp"
    parent = str(p.parent)
    return tmp_name if parent in ("", ".") else f"{parent}/{tmp_name}"


class _BytesIO:
    """pysmb 需要一个 file-like 对象；这里收集 bytes。"""

    def __init__(self, data: bytes = b"") -> None:
        self._buf = bytearray(data)

    def write(self, data: bytes) -> None:
        self._buf.extend(data)

    def read(self, *args) -> bytes:
        return bytes(self._buf)


class _Smb2Backend:
    """smbprotocol 后端（SMB 2.0.2+）。"""

    def __init__(self, nas: dict) -> None:
        try:
            import smbclient  # type: ignore
            import smbclient.path  # type: ignore
        except ImportError as exc:
            raise StorageError("未安装 smbprotocol，请先 `pip install smbprotocol`") from exc
        self._smbclient = smbclient
        self._smbpath = smbclient.path
        self.host = nas["host"]
        self.user = nas["user"]
        self.password = nas["password"]
        self.share = nas.get("share", "")
        self.domain = nas.get("domain", "") or None
        # 家用 NAS 常不支持安全协商/DFS，关闭以提升兼容性。
        self._smbclient.ClientConfig(
            username=self.user,
            password=self.password,
            domain=self.domain,
            require_secure_negotiate=False,
            skip_dfs=True,
            auth_protocol="ntlm",
        )

    def _unc(self, remote_path: str = "") -> str:
        if not self.share:
            raise StorageError("未配置共享名(share)")
        clean = _clean(remote_path)
        base = rf"\\{self.host}\{self.share}"
        return base if not clean else base + "\\" + clean.replace("/", "\\")

    def ping(self) -> None:
        self._smbpath.exists(self._unc())

    def list(self, remote_dir: str) -> List[RemoteFile]:
        d = _clean(remote_dir)
        entries = list(self._smbclient.scandir(self._unc(d)))
        out: List[RemoteFile] = []
        for e in entries:
            if e.name in (".", ".."):
                continue
            try:
                is_dir = e.is_dir()
                size = 0 if is_dir else (e.stat().st_size or 0)
            except Exception:  # noqa: BLE001
                is_dir, size = False, 0
            out.append(RemoteFile(name=e.name,
                                  path=(d + "/" + e.name) if d else e.name,
                                  size=size, is_dir=is_dir))
        return out

    def read_bytes(self, remote_path: str) -> bytes:
        rp = _clean(remote_path)
        with self._smbclient.open_file(self._unc(rp), mode="rb") as f:
            return f.read()

    def rename(self, old_remote: str, new_remote: str) -> None:
        # replace：目标已存在时原子覆盖（同 share 内，replace_if_exists=True）
        self._smbclient.replace(self._unc(old_remote), self._unc(new_remote))

    def remove(self, remote_path: str) -> None:
        self._smbclient.remove(self._unc(remote_path))

    def upload(self, local_path: Path, remote_path: str) -> None:
        rp = _clean(remote_path)
        data = local_path.read_bytes()
        parent = str(PurePosixPath(rp).parent)
        if parent not in ("", "."):
            self._smbclient.makedirs(self._unc(parent), exist_ok=True)
        tmp = _temp_remote_path(rp)
        try:
            # 先写临时文件，写完整后再原子替换目标；中途中断只会留下临时文件，不伤原文件
            with self._smbclient.open_file(self._unc(tmp), mode="wb") as f:
                f.write(data)
            self.rename(tmp, rp)
        except Exception:
            try:
                self.remove(tmp)
            except Exception:
                pass
            raise

    def close(self) -> None:
        reset = getattr(self._smbclient, "reset_connection_cache", None)
        if callable(reset):
            try:
                reset()
            except Exception:  # noqa: BLE001
                pass


class _Smb1Backend:
    """pysmb 后端（SMB1 / NetBIOS）。用于 MAGE20 Pro 等只支持旧 SMB 的设备。"""

    def __init__(self, nas: dict) -> None:
        try:
            from smb.SMBConnection import SMBConnection  # type: ignore
        except ImportError as exc:
            raise StorageError("未安装 pysmb，请先 `pip install pysmb`") from exc
        self._SMBConnection = SMBConnection
        self.host = nas["host"]
        self.user = nas["user"]
        self.password = nas["password"]
        self.share = nas.get("share", "")
        self.port = int(nas.get("port", 445))
        self.domain = nas.get("domain", "")
        self._conn = None

    def _connect(self):
        if self._conn is not None:
            return self._conn
        conn = self._SMBConnection(
            self.user, self.password, "ai_tag_client", self.host,
            domain=self.domain, use_ntlm_v2=True)
        # 先试 445，再试 139（NetBIOS）
        last = None
        for port in (self.port, 139) if self.port != 139 else (139,):
            try:
                ok = conn.connect(self.host, port, timeout=15)
                if ok:
                    self._conn = conn
                    return conn
            except Exception as exc:  # noqa: BLE001
                last = exc
        raise StorageError(f"连接 SMB1 {self.host} 失败：{last}")

    def ping(self) -> None:
        self._connect()

    def list(self, remote_dir: str) -> List[RemoteFile]:
        conn = self._connect()
        d = _clean(remote_dir)
        entries = conn.listPath(self.share, "/" + d)
        out: List[RemoteFile] = []
        for e in entries:
            if e.filename in (".", ".."):
                continue
            out.append(RemoteFile(name=e.filename,
                                  path=(d + "/" + e.filename) if d else e.filename,
                                  size=e.file_size, is_dir=e.isDirectory))
        return out

    def read_bytes(self, remote_path: str) -> bytes:
        conn = self._connect()
        rp = _clean(remote_path)
        sink = _BytesIO()
        conn.retrieveFile(self.share, rp, sink)
        return bytes(sink._buf)

    def rename(self, old_remote: str, new_remote: str) -> None:
        conn = self._connect()
        conn.rename(self.share, old_remote, new_remote)

    def remove(self, remote_path: str) -> None:
        conn = self._connect()
        conn.deleteFiles(self.share, remote_path)

    def upload(self, local_path: Path, remote_path: str) -> None:
        conn = self._connect()
        rp = _clean(remote_path)
        tmp = _temp_remote_path(rp)
        try:
            # 先写临时文件，再 rename 覆盖目标。SMB1 标准 rename 会覆盖已存在文件；
            # 若 rename 失败则原文件保持不动，仅清理临时文件后报错（不降级删除目标）。
            conn.storeFile(self.share, tmp, _BytesIO(local_path.read_bytes()))
            conn.rename(self.share, tmp, rp)
        except Exception:
            try:
                conn.deleteFiles(self.share, tmp)
            except Exception:
                pass
            raise

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None


class SambaAccess(FileAccess):
    """SMB 访问器：先试 SMB2/3，失败自动降级 SMB1。"""

    def __init__(self, nas: dict) -> None:
        self.nas = nas
        self.host = nas["host"]
        self.user = nas["user"]
        self.share = nas.get("share", "")
        self._backend = None
        self._backend_name = ""
        # SMB 连接对象不是线程安全的（多个并发请求会串包）。并发打标时
        # 所有线程共享同一个访问器，因此把网络操作串行化；推理仍并行，
        # 只有下载/上传/列目录这些真正走连接的部分互斥。可重入锁用于
        # download -> read_bytes、exists -> list 这类内部嵌套调用。
        self._lock = threading.RLock()

    def _get_backend(self):
        if self._backend is not None:
            return self._backend, self._backend_name
        # 先 SMB2/3
        b2 = _Smb2Backend(self.nas)
        try:
            b2.ping()
            self._backend, self._backend_name = b2, "SMB2/3"
            return self._backend, self._backend_name
        except Exception as exc2:  # noqa: BLE001
            try:
                b2.close()
            except Exception:  # noqa: BLE001
                pass
        # 降级 SMB1
        b1 = _Smb1Backend(self.nas)
        try:
            b1.ping()
            self._backend, self._backend_name = b1, "SMB1"
            return self._backend, self._backend_name
        except Exception as exc1:  # noqa: BLE001
            try:
                b1.close()
            except Exception:  # noqa: BLE001
                pass
            raise StorageError(
                f"无法访问 SMB 共享 \\\\{self.host}\\{self.share}（账号 {self.user}）。"
                f"SMB2/3 失败：{exc2}；SMB1 失败：{exc1}。"
                f"请确认 NAS 已开启 SMB 服务、共享名正确、账号密码正确。")

    def list(self, remote_dir: str = "") -> List[RemoteFile]:
        with self._lock:
            b, name = self._get_backend()
            try:
                return b.list(remote_dir)
            except Exception as exc:  # noqa: BLE001
                raise StorageError(f"[{name}] 列出目录 {self.share}/{remote_dir} 失败：{exc}") from exc

    def read_bytes(self, remote_path: str) -> bytes:
        with self._lock:
            b, name = self._get_backend()
            try:
                return b.read_bytes(remote_path)
            except Exception as exc:  # noqa: BLE001
                raise StorageError(f"[{name}] 读取 {self.share}/{remote_path} 失败：{exc}") from exc

    def download(self, remote_path: str, local_path: Path) -> Path:
        data = self.read_bytes(remote_path)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        local_path.write_bytes(data)
        return local_path

    def upload(self, local_path: Path, remote_path: str) -> str:
        with self._lock:
            b, name = self._get_backend()
            rp = _clean(remote_path)
            try:
                b.upload(local_path, rp)
            except Exception as exc:  # noqa: BLE001
                raise StorageError(f"[{name}] 写入 {self.share}/{rp} 失败：{exc}") from exc
            return rp

    def exists(self, remote_path: str) -> bool:
        rp = _clean(remote_path)
        try:
            for f in self.list(str(PurePosixPath(rp).parent)):
                if f.name == PurePosixPath(rp).name:
                    return True
        except StorageError:
            return False
        return False

    def close(self) -> None:
        with self._lock:
            if self._backend is not None:
                self._backend.close()
                self._backend = None


def open_access(cfg: Optional[C.Config] = None) -> FileAccess:
    """按配置的协议返回对应访问器。首版只支持 samba。"""
    cfg = cfg or C.load()
    nas = cfg.require_nas()
    proto = (nas.get("protocol") or "samba").lower()
    if proto == "samba":
        return SambaAccess(nas)
    raise StorageError(
        f"暂不支持协议 {proto}（首版仅实现 samba），AFP/DLNA 待扩展")
