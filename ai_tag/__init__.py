#!/usr/bin/env python3
"""
ai_tag —— 图片 AI 打标签服务。

模块：
    config   配置加载（模型列表 + NAS 连接，敏感信息不硬编码）
    models   模型客户端（OpenAI 兼容，多模态）
    tasks    批量打标签任务（状态机、进度、结果汇总）
    storage  NAS 文件访问（首版 Samba/SMB）

快速开始见 README.md。
"""

__version__ = "1.5.2"

from . import config, models, storage, tasks, writeback, xmp_tag  # noqa: F401
from .config import Config, ConfigError, load  # noqa: F401
from .models import ModelError, TagResult, client_for, list_models  # noqa: F401
from .storage import FileAccess, SambaAccess, StorageError, open_access  # noqa: F401
from .tasks import (  # noqa: F401
    ImageRef, Task, TaskError, create_task, run_task, run_task_async,
)
from .writeback import WritebackResult, apply_result, read_ai_meta  # noqa: F401

__all__ = [
    "__version__",
    "config", "models", "storage", "tasks", "writeback", "xmp_tag",
    "Config", "ConfigError", "load",
    "ModelError", "TagResult", "client_for", "list_models",
    "FileAccess", "SambaAccess", "StorageError", "open_access",
    "ImageRef", "Task", "TaskError", "create_task", "run_task", "run_task_async",
    "WritebackResult", "apply_result", "read_ai_meta",
]
