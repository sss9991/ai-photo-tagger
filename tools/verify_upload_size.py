#!/usr/bin/env python3
"""端到端验证：上传内容尺寸 + RAW sidecar 回写目标。

起一个本地 OpenAI 兼容网关，把收到的图片 data URL 解码后量尺寸，
从而证明「送到模型的内容」确实被压到了预期大小；同时检查 ARW 打标后
落地的是同名 .xmp sidecar，而不是缩略图。

用法：python3 tools/verify_upload_size.py
"""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

RECEIVED: list[dict] = []

RESPONSE = {
    "choices": [{"message": {"content":
        '{"tags": ["测试", "风景"], "description": "一张用于验证的图"}'}}]
}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        for msg in body.get("messages", []):
            for part in msg.get("content", []):
                if part.get("type") != "image_url":
                    continue
                url = part["image_url"]["url"]
                head, _, b64 = url.partition(",")
                raw = base64.b64decode(b64)
                with Image.open(io.BytesIO(raw)) as im:
                    RECEIVED.append({
                        "mime": head.split(":")[1].split(";")[0],
                        "size": im.size,
                        "bytes": len(raw),
                    })
        out = json.dumps(RESPONSE).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


def start_server():
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}/v1"


def make_jpeg(path: Path, size=(4000, 3000)):
    Image.new("RGB", size, (90, 140, 200)).save(path, quality=92)


def run_cli(args, cwd, env):
    r = subprocess.run([sys.executable, "-m", "ai_tag.cli"] + args,
                       cwd=str(cwd), env=env, capture_output=True, text=True)
    return r


def main() -> int:
    srv, endpoint = start_server()
    work = Path(tempfile.mkdtemp(prefix="ai_tag_size_"))
    try:
        pics = work / "pics"
        pics.mkdir()
        big = pics / "big.jpg"
        make_jpeg(big, (4000, 3000))

        arw = pics / "shot.ARW"
        shutil.copy(ROOT.parent / "bridge_poc/mock/fixtures/raw/DSC00301.ARW", arw)

        cfg = work / "config.json"
        cfg.write_text(json.dumps({
            "models": {"m": {"endpoint": endpoint, "model": "m",
                             "api_key": "k", "vision": True}},
        }), encoding="utf-8")

        env = dict(os.environ)
        env["AITAG_CONFIG"] = str(cfg)
        env["PYTHONPATH"] = str(ROOT)

        dry = ["tag", "--model", "m", "--dir", str(pics), "--dry-run"]
        cases = [
            ("默认 1536", ["tag", "--model", "m", "--dir", str(pics)]),
            ("自定义 800", ["tag", "--model", "m", "--dir", str(pics),
                          "--max-size", "800"]),
            ("原尺寸", ["tag", "--model", "m", "--dir", str(pics),
                       "--max-size", "original"]),
        ]

        print("=" * 68)
        print("一、--dry-run 预览（不联网，看每张将上传的尺寸）")
        print("=" * 68)
        r = run_cli(dry, ROOT, env)
        print(r.stdout.strip())

        print()
        print("=" * 68)
        print("二、真实调用（本地 mock 网关），量服务端收到的尺寸")
        print("=" * 68)
        for label, args in cases:
            RECEIVED.clear()
            r = run_cli(args, ROOT, env)
            print(f"\n[{label}]")
            tail = [ln for ln in r.stdout.splitlines()
                    if "上传尺寸" in ln or "完成：" in ln]
            for ln in tail:
                print("  ", ln.strip())
            for item in RECEIVED:
                print(f"   服务端收到: {item['mime']} {item['size'][0]}×{item['size'][1]}"
                      f"  {item['bytes']:,} 字节")

        print()
        print("=" * 68)
        print("三、RAW 回写目标检查")
        print("=" * 68)
        sidecar = arw.with_suffix(".xmp")
        print(f"  原文件存在: {arw.exists()}  ({arw.stat().st_size:,} 字节)")
        print(f"  sidecar 生成: {sidecar.exists()}"
              + (f"  ({sidecar.stat().st_size:,} 字节)" if sidecar.exists() else ""))
        if sidecar.exists():
            text = sidecar.read_text(encoding="utf-8")
            for key in ("ai/测试", "ai/风景", "ai:model", "ai:taggedAt"):
                print(f"  sidecar 含 {key!r}: {key in text}")
        # 确认没有对着缩略图写 xmp
        stray = list(pics.glob("*.xmp"))
        print(f"  目录内 .xmp 文件: {[p.name for p in stray]}")
        return 0
    finally:
        srv.shutdown()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
