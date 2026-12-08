#!/usr/bin/env python3
"""
models.py —— 模型客户端：OpenAI 兼容 HTTP 调用 + 多模态图片输入。

设计目标：
    1. 模型列表可配置（见 config.py 的 DEFAULT_MODELS），新增模型不改业务代码。
    2. 统一走 OpenAI 兼容的 /chat/completions 协议，后续接入别的网关只需
       换 endpoint / model / api_key，或者实现一个新的 Client 子类。
    3. 支持多模态：把图片以 base64 data URL 塞进 messages 的 image_url 字段。
       如果模型 vision=False，则退化为纯文字（调用方需自行提供文字描述）。

依赖：标准库 urllib，无需第三方包。
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import imageprep as I
try:
    from . import config as C
except ImportError:
    import config as C  # type: ignore


class ModelError(RuntimeError):
    """模型调用失败（网络 / 认证 / 业务错误）。"""


@dataclass
class TagResult:
    """单张图片的打标签结果，含要求的元信息（模型型号、打标签日期）。"""
    image_path: str
    tags: List[str]
    description: str = ""
    model_id: str = ""
    model_display: str = ""
    tagged_at: str = ""          # ISO 8601 打标签时间
    upload_info: str = ""        # 实际上传内容描述，如「缩略图 1536×1024（源 6000×4000）」
    raw: Dict[str, Any] = field(default_factory=dict)


def _image_data_url(path: Path, max_edge: Optional[int] = I.DEFAULT_MAX_EDGE):
    """把图片转成 data URL，同时返回上传内容的描述信息。

    尺寸处理在 imageprep 里完成：位图按需缩放，RAW 先提取内嵌预览或解码。
    注意这里只影响送到模型的内容，回写目标始终是原始文件路径。
    """
    prepared = I.prepare(path, max_edge)
    b64 = base64.b64encode(prepared.data).decode("ascii")
    return f"data:{prepared.mime};base64,{b64}", prepared


def _build_messages(prompt: str, image_paths: Sequence[Path],
                    max_edge: Optional[int] = I.DEFAULT_MAX_EDGE) -> List[Dict[str, Any]]:
    """构造 OpenAI 兼容的 messages。多模态时图片放在用户消息里。"""
    if not image_paths:
        return [{"role": "user", "content": prompt}]

    content: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
    for p in image_paths:
        url, _prep = _image_data_url(p, max_edge)
        content.append({
            "type": "image_url",
            "image_url": {"url": url},
        })
    return [{"role": "user", "content": content}]


# 让模型输出稳定 JSON 的默认提示词模板。
DEFAULT_PROMPT = (
    "请为这张图片生成标签。只输出 JSON，不要输出任何其他文字。格式：\n"
    '{"tags": ["标签1", "标签2", ...], "description": "一句话描述"}\n'
    "要求：tags 3~10 个，用中文，具体、可检索（如主体、场景、光线、情绪）；"
    "description 一句话概括画面。"
)


def _parse_json_response(text: str) -> Dict[str, Any]:
    """从模型回复里稳健地抠出 JSON，容忍 ```json 围栏和前后杂音。"""
    s = text.strip()
    # 去掉 ```json ... ``` 围栏
    if s.startswith("```"):
        s = s.strip("`")
        s = s.lstrip("json").strip()
    # 找第一个 { 和最后一个 }
    lo, hi = s.find("{"), s.rfind("}")
    if lo < 0 or hi < 0:
        raise ModelError(f"模型未返回 JSON：{text[:200]!r}")
    try:
        return json.loads(s[lo:hi + 1])
    except json.JSONDecodeError as exc:
        raise ModelError(f"模型返回的 JSON 无法解析：{exc}") from exc


class OpenAIChatClient:
    """OpenAI 兼容聊天补全客户端。"""

    def __init__(self, model_cfg: Dict[str, Any]) -> None:
        # id 在 config._build_models 里已归一化；这里再兜一层，
        # 让直接构造客户端的调用方（示例脚本 / 第三方代码）也不会崩。
        self.id = model_cfg.get("id") or model_cfg.get("model") or "unnamed"
        self.display = model_cfg.get("display", self.id)
        self.endpoint = (model_cfg.get("endpoint") or "").rstrip("/")
        self.model = model_cfg.get("model") or self.id
        self.api_key = model_cfg.get("api_key") or ""
        self.vision = bool(model_cfg.get("vision", False))
        self.max_images = int(model_cfg.get("max_images_per_request", 1))
        self.extra = model_cfg.get("extra", {}) or {}
        self.timeout = int(model_cfg.get("timeout", 120))
        # 打标请求返回任何非 200 状态码都视为失败并自动重试。
        # max_retries = 首次失败后「额外再试」的次数，默认 2（即最多共 3 次请求）；
        # 可在模型配置里覆盖；设为 0 表示不重试。retry_base 是退避基数（秒）。
        self.max_retries = max(0, int(model_cfg.get("max_retries", 2)))
        self.retry_base = max(0.0, float(model_cfg.get("retry_base", 0.5)))

        if not self.endpoint:
            raise ModelError(
                f"模型 {self.id} 缺少 endpoint，请在 config.json 或环境变量里配置")
        if not self.api_key:
            raise ModelError(
                f"模型 {self.id} 缺少 api_key，请通过环境变量或 config.json 提供")

    @property
    def url(self) -> str:
        return self.endpoint + "/chat/completions"

    def _post_with_retry(self, req: "urllib.request.Request") -> dict:
        """发 POST；任何非 200 响应都视为失败并自动重试。

        重试规则：
          - HTTP 非 200（4xx/5xx/3xx 等）：一律视为失败并重试，遵循 Retry-After；
          - 网络错误、非 JSON 响应：同样重试；
          - 重试次数 = max_retries（额外再试次数，默认 2），退避 base * 2^n 秒。
        重试成功即按成功处理；重试耗尽后抛 ModelError，错误信息带上状态码与
        实际尝试次数，便于在任务失败记录里明确定位。
        """
        attempt = 0
        while True:
            reason = ""
            detail = ""
            retry_after = None
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    # urllib 对非 200 通常已抛 HTTPError。这里只兜「明确给出
                    # 整数 status 且非 200」的自定义响应；拿不到 status 时按 200
                    # 处理，避免 mock / 精简响应对象被误判。
                    raw_status = getattr(resp, "status", None)
                    code = raw_status if isinstance(raw_status, int) else 200
                    body = resp.read().decode("utf-8", "replace")
                    if code == 200:
                        return json.loads(body)
                    reason = f"返回 HTTP {code}"
                    detail = body[:300]
            except urllib.error.HTTPError as exc:
                reason = f"返回 HTTP {int(exc.code)}"
                detail = exc.read().decode("utf-8", "replace")[:300]
                retry_after = exc.headers.get("Retry-After")
            except urllib.error.URLError as exc:
                reason = f"网络错误：{exc.reason}"
            except json.JSONDecodeError as exc:
                reason = f"响应不是合法 JSON：{exc}"

            # 走到这里说明本次尝试失败（reason 非空），统一判断是否重试。
            if attempt >= self.max_retries:
                raise ModelError(
                    f"模型 {self.id} {reason}，重试 {attempt} 次后仍失败：{detail}")
            delay = self._retry_delay(attempt, retry_after)
            attempt += 1
            time.sleep(delay)

    def _retry_delay(self, attempt: int, retry_after: Optional[str]) -> float:
        """退避时长：优先 Retry-After，否则 base * 2^attempt。上限 30 秒。"""
        if retry_after:
            try:
                return min(30.0, max(0.0, float(retry_after)))
            except (ValueError, TypeError):
                pass
        return min(30.0, self.retry_base * (2 ** attempt))

    def tag_images(self, image_paths: Sequence[Path],
                   prompt: str = DEFAULT_PROMPT,
                   max_edge: Optional[int] = I.DEFAULT_MAX_EDGE) -> TagResult:
        """对一张（或多张）图片打标签。返回 TagResult。

        max_edge 控制上传内容的尺寸：None 表示不缩放，默认 1536 长边。
        缩略图只在内存中生成，回写仍指向原始文件。
        """
        if not image_paths:
            raise ModelError("没有传入任何图片")

        if not self.vision:
            raise ModelError(
                f"模型 {self.id} 不支持视觉输入，无法直接看图打标签")

        # 限制单次图片数量
        paths = list(image_paths)[: self.max_images] if self.max_images > 0 else list(image_paths)

        content: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
        uploads: List[str] = []
        for p in paths:
            try:
                url, prep = _image_data_url(p, max_edge)
            except I.ImagePrepError as exc:
                raise ModelError(f"准备上传内容失败：{exc}") from exc
            content.append({"type": "image_url", "image_url": {"url": url}})
            uploads.append(prep.describe())

        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": content}],
        }
        payload.update(self.extra)

        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.url, data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            }, method="POST")

        data = self._post_with_retry(req)

        content = ""
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelError(f"模型 {self.id} 响应结构异常：{data!r}") from exc

        parsed = _parse_json_response(content)
        tags = [str(t).strip() for t in parsed.get("tags", []) if str(t).strip()]
        desc = str(parsed.get("description", "")).strip()

        import datetime as _dt
        return TagResult(
            image_path=str(paths[0]),
            tags=tags,
            description=desc,
            model_id=self.id,
            model_display=self.display,
            tagged_at=_dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            upload_info="; ".join(uploads),
            raw=parsed,
        )


def client_for(model_id: str, cfg: Optional[C.Config] = None) -> OpenAIChatClient:
    """按模型 id 拿一个已配置好的客户端。"""
    cfg = cfg or C.load()
    return OpenAIChatClient(cfg.model(model_id))


def list_models(cfg: Optional[C.Config] = None) -> List[Dict[str, Any]]:
    """列出所有已配置模型（脱敏，不含 api_key）。"""
    cfg = cfg or C.load()
    out = []
    for mid, m in cfg.models.items():
        out.append({
            "id": mid,
            "display": m.get("display", mid),
            "model": m.get("model", mid),
            "vision": m.get("vision", False),
            "endpoint": m.get("endpoint", ""),
            "has_key": bool(m.get("api_key")),
        })
    return out
