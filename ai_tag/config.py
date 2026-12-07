#!/usr/bin/env python3
"""
config.py —— AI 打标签服务的配置加载与校验。

设计原则：
    1. 敏感信息（API key、NAS 账号/密码/地址）一律不硬编码，只从
       环境变量或同目录的 config.json 读取；config.json 默认加入 .gitignore。
    2. 模型列表是「可配置、易扩展」的核心：一个 dict 就能新增模型，
       不用改任何业务代码。
    3. NAS 连接信息集中在 nas 段，接口层只依赖抽象，不关心 Samba/AFP/DLNA。

优先级：环境变量 > config.json > 内置默认值。
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

_HERE = Path(__file__).resolve().parent

# 默认模型注册表。endpoint / api_key 留空表示从环境变量或 config 读取。
# 字段说明：
#   id        业务层引用的唯一标识
#   display   展示名
#   endpoint  OpenAI 兼容 API 的 base_url（如 https://api.deepseek.com/v1）
#   model     真实模型名（发给 API 的 model 字段）
#   api_key   密钥；空则从 AITAG_API_KEY_<ID> 或全局 AITAG_API_KEY 读
#   vision    是否支持图片输入（多模态）
#   max_images_per_request  单次请求最多塞几张图（多模态）
#   extra     透传给请求体的附加字段（如 temperature）
DEFAULT_MODELS: Dict[str, Dict[str, Any]] = {
    # 内置一个占位模型，方便首次运行 `models` 时看到结构；
    # 实际使用时请删掉它、换成你自己的网关配置。
    "example": {
        "id": "example",
        "display": "示例模型（请替换）",
        "endpoint": "",                 # 例如 https://api.openai.com/v1
        "model": "your-vision-model",
        "api_key": "",                  # 建议留空，用 AITAG_API_KEY 环境变量
        "vision": True,
        "max_images_per_request": 1,
        "extra": {"temperature": 0.2},
    },
}

# 全局 API key 环境变量名；模型专属 key 用 AITAG_API_KEY_<ID大写>。
ENV_GLOBAL_KEY = "AITAG_API_KEY"

# NAS 环境变量名（优先于 config.json）。
ENV_NAS_HOST = "AITAG_NAS_HOST"
ENV_NAS_USER = "AITAG_NAS_USER"
ENV_NAS_PASSWORD = "AITAG_NAS_PASSWORD"
ENV_NAS_SHARE = "AITAG_NAS_SHARE"


class ConfigError(RuntimeError):
    pass


def _env_model_key(model_id: str) -> str:
    return ENV_GLOBAL_KEY + "_" + model_id.upper().replace("-", "_").replace(".", "_")


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _config_candidates() -> List[Path]:
    """配置文件按优先级排序的候选路径。

    1. 环境变量 AITAG_CONFIG 显式指定（最高优先级，便于脚本/多环境切换）
    2. 包目录下的 config.json（传统的「复制 example 再填」用法）
    3. 包目录的上一级 config.json（Skill 安装形态：config.json 与 SKILL.md 同级）
    4. 当前工作目录下的 ai_tag/config.json
    5. 用户主目录 ~/.ai_photo_tagger/config.json（Skill 安装场景的默认位置）
    """
    out: List[Path] = []
    env = os.environ.get("AITAG_CONFIG", "").strip()
    if env:
        out.append(Path(env).expanduser())
    out.append(_HERE / "config.json")
    # Skill 安装后常见的手误位置：把 config.json 放在 skill 根（SKILL.md 旁边），
    # 而不是 ai_tag/ 里面。不加这条会静默回退到内置示例模型。
    out.append(_HERE.parent / "config.json")
    try:
        out.append(Path.cwd() / "ai_tag" / "config.json")
    except OSError:
        pass
    try:
        out.append(Path.home() / ".ai_photo_tagger" / "config.json")
    except (OSError, RuntimeError):
        pass
    # 去重：在仓库根目录直接运行时，第 2 条与第 4 条会指向同一个文件；
    # 不去重会让 `models -v` 里出现两行一样的路径，看着像配置分裂。
    seen, uniq = set(), []
    for p in out:
        key = os.path.normpath(str(p))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(p)
    return uniq


def config_path() -> Optional[Path]:
    """返回实际生效的配置文件路径；都没找到时返回 None。"""
    for p in _config_candidates():
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def _load_file_cfg() -> Dict[str, Any]:
    path = config_path()
    if path is None:
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"配置文件 {path} 解析失败：{exc}") from exc


def _build_models(file_cfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    models = _deep_merge(DEFAULT_MODELS, file_cfg.get("models", {}) or {})
    # 归一化：config.json 里的模型通常只写 endpoint/model/api_key，
    # 没有 id/display。这里统一补齐，避免下游 OpenAIChatClient 读 model_cfg["id"]
    # 时抛 KeyError。id 恒取 dict 的 key，display 缺省同 id。
    for mid, m in list(models.items()):
        if not isinstance(m, dict):
            models[mid] = m = {}
        m["id"] = mid
        m.setdefault("display", mid)
    # 优先级：环境变量 > config.json > 内置默认值。
    # 环境变量非空时覆盖 config.json（与 nas 段逻辑保持一致）。
    for mid, m in models.items():
        env_prefix = mid.upper().replace("-", "_").replace(".", "_")
        env_endpoint = os.environ.get(f"AITAG_ENDPOINT_{env_prefix}", "")
        env_key = os.environ.get(_env_model_key(mid), "") or os.environ.get(ENV_GLOBAL_KEY, "")
        if env_endpoint:
            m["endpoint"] = env_endpoint
        if env_key:
            m["api_key"] = env_key
    return models


def _build_nas(file_cfg: Dict[str, Any]) -> Dict[str, Any]:
    nas = file_cfg.get("nas", {}) or {}
    return {
        "protocol": nas.get("protocol", "samba"),
        "host": os.environ.get(ENV_NAS_HOST, "") or nas.get("host", ""),
        "user": os.environ.get(ENV_NAS_USER, "") or nas.get("user", ""),
        "password": os.environ.get(ENV_NAS_PASSWORD, "") or nas.get("password", ""),
        "share": os.environ.get(ENV_NAS_SHARE, "") or nas.get("share", ""),
        "port": nas.get("port", 445),
        "domain": nas.get("domain", ""),
    }


class Config:
    """一次性加载后的只读配置快照。"""

    def __init__(self) -> None:
        file_cfg = _load_file_cfg()
        self.models = _build_models(file_cfg)
        self.nas = _build_nas(file_cfg)
        self.batch_size = int(file_cfg.get("batch_size", 8))
        # 并发打标线程数，默认 5。1 表示串行（旧行为）。
        self.concurrency = int(file_cfg.get("concurrency", 5))
        self.output_dir = str(file_cfg.get("output_dir", "") or (_HERE / "output"))
        # 去重状态索引位置。留空时用 ~/.ai_photo_tagger/index.sqlite3；
        # 环境变量 AITAG_INDEX_DB 优先级最高（由 dedup.default_index_path 处理）。
        self.index_db = str(file_cfg.get("index_db", "") or "")
        # 上传前缩略图长边上限；None 表示不缩放（用原尺寸）。
        # 可被命令行 --max-size 覆盖。
        from .imageprep import DEFAULT_MAX_EDGE, normalize_max_edge
        raw_edge = file_cfg.get("max_edge", DEFAULT_MAX_EDGE)
        try:
            self.max_edge = normalize_max_edge(raw_edge)
        except ValueError:
            self.max_edge = DEFAULT_MAX_EDGE

    def model(self, model_id: str) -> Dict[str, Any]:
        m = self.models.get(model_id)
        if m is None:
            raise ConfigError(f"未知模型：{model_id}（可用：{', '.join(self.models)}）")
        return m

    def require_nas(self) -> Dict[str, Any]:
        """取 NAS 连接信息；缺关键字段时抛 ConfigError，提示用户补齐。"""
        nas = self.nas
        missing = [k for k in ("host", "user", "password") if not nas.get(k)]
        if missing:
            raise ConfigError(
                "NAS 连接信息不完整，缺少：" + "、".join(missing)
                + "。请通过环境变量或 config.json 提供，不要硬编码进代码。")
        return nas


_default_cfg: Optional[Config] = None


def load() -> Config:
    global _default_cfg
    if _default_cfg is None:
        _default_cfg = Config()
    return _default_cfg


def reset() -> None:
    """测试用：清空缓存的配置快照。"""
    global _default_cfg
    _default_cfg = None
