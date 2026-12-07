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
        # 并发打标时网关可能返回 429/5xx。默认做有限次数的指数退避重试，
        # 避免瞬时限流直接判失败。次数/基数可通过模型配置覆盖；设为 0 关闭。
        self.max_retries = max(0, int(model_cfg.get("max_retries", 3)))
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
        """发 POST 并对可重试错误做指数退避。

        只重试 429（限流）与 5xx（服务端瞬时故障），4xx 其余错误不重试——
        例如 400004 服务 ID 不存在，重试一百次也不会成功，只会浪费额度。
        每次重试等待 base * 2^n 秒，并尊重服务端的 Retry-After 头。
        重试耗尽后抛出与原来一致的 ModelError，错误语义不变。
        """
        attempt = 0
        while True:
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                code = int(exc.code)
                detail = exc.read().decode("utf-8", "replace")
                retryable = code == 429 or 500 <= code < 600
                if not retryable or attempt >= self.max_retries:
                    raise ModelError(
                        f"模型 {self.id} 返回 HTTP {code}: {detail[:300]}") from exc
                delay = self._retry_delay(attempt, exc.headers.get("Retry-After"))
            except urllib.error.URLError as exc:
                if attempt >= self.max_retries:
                    raise ModelError(f"调用模型 {self.id} 网络错误：{exc.reason}") from exc
                delay = self._retry_delay(attempt, None)
            except json.JSONDecodeError as exc:
                # 响应不是 JSON：可能是网关返回的 HTML 错误页，重试一次；
                # 持续非 JSON 则按原语义报错。
                if attempt >= self.max_retries:
                    raise ModelError(f"模型 {self.id} 响应不是合法 JSON：{exc}") from exc
                delay = self._retry_delay(attempt, None)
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
