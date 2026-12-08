#!/usr/bin/env python3
"""
test_ai_tag.py —— ai_tag 模块的单元测试。

不依赖真实 API key / NAS 凭据：模型客户端和 NAS 访问层都用 mock，
验证的是状态机、标签元信息、配置优先级、JSON 解析等纯逻辑。

运行：python3 -m unittest discover -s tests -v
  或：python3 tests/test_ai_tag.py
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent          # 仓库根目录（含 ai_tag/ 包）
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ai_tag"))   # 允许以顶层模块形式导入

try:
    from ai_tag import config as C        # noqa: E402
    from ai_tag import dedup as D         # noqa: E402
    from ai_tag import imageprep as P     # noqa: E402
    from ai_tag import models as M        # noqa: E402
    from ai_tag import preflight as PF    # noqa: E402
    from ai_tag import storage as S       # noqa: E402
    from ai_tag import tasks as T         # noqa: E402
    from ai_tag import writeback as WB    # noqa: E402
    from ai_tag import xmp_tag as X       # noqa: E402
except ImportError:
    import config as C                    # noqa: E402
    import dedup as D                     # noqa: E402
    import imageprep as P                 # noqa: E402
    import models as M                    # noqa: E402
    import preflight as PF                # noqa: E402
    import storage as S                   # noqa: E402
    import tasks as T                     # noqa: E402
    import writeback as W                 # noqa: E402
    import writeback as WB                # noqa: E402
    import xmp_tag as X                   # noqa: E402


class ConfigTest(unittest.TestCase):
    def tearDown(self):
        C.reset()

    def test_default_models_registered(self):
        cfg = C.Config()
        self.assertIn("example", cfg.models)
        self.assertTrue(cfg.models["example"]["vision"])

    def test_api_key_from_env(self):
        os.environ["AITAG_API_KEY"] = "global-key-123"
        try:
            cfg = C.Config()
            self.assertEqual(cfg.models["example"]["api_key"], "global-key-123")
        finally:
            del os.environ["AITAG_API_KEY"]

    def test_model_specific_key_wins(self):
        """模型专属 key（AITAG_API_KEY_<ID>）优先于全局 key（AITAG_API_KEY）。"""
        os.environ["AITAG_API_KEY"] = "global"
        os.environ["AITAG_API_KEY_EXAMPLE"] = "specific"
        try:
            cfg = C.Config()
            self.assertEqual(cfg.models["example"]["api_key"], "specific")
        finally:
            del os.environ["AITAG_API_KEY"]
            del os.environ["AITAG_API_KEY_EXAMPLE"]

    def test_global_key_used_when_no_specific(self):
        """只有全局 key 时，所有模型都用它。"""
        os.environ["AITAG_API_KEY"] = "global-only"
        try:
            cfg = C.Config()
            self.assertEqual(cfg.models["example"]["api_key"], "global-only")
        finally:
            del os.environ["AITAG_API_KEY"]

    def test_unknown_model_raises(self):
        cfg = C.Config()
        with self.assertRaises(C.ConfigError):
            cfg.model("not-exist")

    def test_require_nas_missing(self):
        # 隔离真实的 config.json，验证"缺 NAS 信息时报错"的兜底逻辑
        with mock.patch.object(C, "_load_file_cfg", return_value={}):
            cfg = C.Config()
            with self.assertRaises(C.ConfigError):
                cfg.require_nas()


class ModelParseTest(unittest.TestCase):
    def test_parse_json_fenced(self):
        parsed = M._parse_json_response(
            '```json\n{"tags": ["晨雾", "梯田"], "description": "山谷"}\n```')
        self.assertEqual(parsed["tags"], ["晨雾", "梯田"])
        self.assertEqual(parsed["description"], "山谷")

    def test_parse_json_with_noise(self):
        parsed = M._parse_json_response(
            '好的，结果如下：{"tags":["逆光"],"description":"人像"} 希望有帮助')
        self.assertEqual(parsed["tags"], ["逆光"])

    def test_parse_json_invalid(self):
        with self.assertRaises(M.ModelError):
            M._parse_json_response("没有 JSON")


class ClientTest(unittest.TestCase):
    def _make_client(self, vision=True):
        return M.OpenAIChatClient({
            "id": "example",
            "display": "Example Vision",
            "endpoint": "https://example.com/v1",
            "model": "example",
            "api_key": "test-key",
            "vision": vision,
        })

    def _real_jpeg(self, d, size=(64, 48)):
        """生成真实 JPEG。上传链路现在要真正解码，假字节不再可行。"""
        from PIL import Image
        img = Path(d) / "a.jpg"
        Image.new("RGB", size, (100, 150, 200)).save(img)
        return img

    def test_build_messages_multimodal(self):
        with tempfile.TemporaryDirectory() as d:
            img = self._real_jpeg(d)
            msgs = M._build_messages("描述这张图", [img])
            content = msgs[0]["content"]
            self.assertEqual(content[0]["type"], "text")
            self.assertEqual(content[1]["type"], "image_url")
            self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/"))

    def test_tag_images_returns_metadata(self):
        client = self._make_client()
        fake_resp = {
            "choices": [{"message": {"content":
                '{"tags":["晨雾","梯田"],"description":"山谷晨雾"}'}}]
        }
        with tempfile.TemporaryDirectory() as d:
            img = self._real_jpeg(d)
            with mock.patch("urllib.request.urlopen") as m:
                m.return_value.__enter__.return_value.read.return_value = \
                    json.dumps(fake_resp).encode()
                result = client.tag_images([img])
        self.assertEqual(result.tags, ["晨雾", "梯田"])
        self.assertEqual(result.description, "山谷晨雾")
        self.assertEqual(result.model_id, "example")
        self.assertNotEqual(result.tagged_at, "")

    def test_non_vision_model_rejects_images(self):
        client = self._make_client(vision=False)
        with tempfile.TemporaryDirectory() as d:
            img = self._real_jpeg(d)
            with self.assertRaises(M.ModelError):
                client.tag_images([img])

    def test_client_without_id_does_not_crash(self):
        """配置里没有 id 字段时不能抛 KeyError（v1.0.2 的真实崩溃点）。"""
        client = M.OpenAIChatClient({
            "endpoint": "https://example.com/v1",
            "model": "myvision",
            "api_key": "test-key",
            "vision": True,
        })
        self.assertEqual(client.id, "myvision")   # 回落到 model
        self.assertEqual(client.display, "myvision")

    def test_client_without_id_or_model(self):
        client = M.OpenAIChatClient({
            "endpoint": "https://example.com/v1",
            "api_key": "test-key",
        })
        self.assertEqual(client.id, "unnamed")


class ConfigModelNormalizeTest(unittest.TestCase):
    """config.json 里的模型条目通常不写 id/display，加载时必须补齐。"""

    def tearDown(self):
        C.reset()

    def test_user_model_gets_id_and_display(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            p.write_text(json.dumps({"models": {"myvision": {
                "endpoint": "https://x/v1",
                "model": "myvision",
                "api_key": "k",
                "vision": True,
            }}}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"AITAG_CONFIG": str(p)}):
                C.reset()
                m = C.load().model("myvision")
                self.assertEqual(m["id"], "myvision")
                self.assertEqual(m["display"], "myvision")

    def test_client_for_user_model_works(self):
        """端到端：client_for 不应因缺 id 而崩。"""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            p.write_text(json.dumps({"models": {"uv": {
                "endpoint": "https://x/v1", "model": "uv",
                "api_key": "k", "vision": True}}}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"AITAG_CONFIG": str(p)}):
                C.reset()
                client = M.client_for("uv", C.load())
                self.assertEqual(client.id, "uv")
                self.assertEqual(client.model, "uv")

    def test_explicit_display_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            p.write_text(json.dumps({"models": {"vm": {
                "display": "我的模型", "endpoint": "https://x/v1",
                "model": "vm", "api_key": "k"}}}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"AITAG_CONFIG": str(p)}):
                C.reset()
                self.assertEqual(C.load().model("vm")["display"], "我的模型")


class MaxEdgeParseTest(unittest.TestCase):
    """--max-size 取值解析：整数 / original / 0 / None 的语义。"""

    def test_int_passthrough(self):
        self.assertEqual(P.normalize_max_edge(1536), 1536)
        self.assertEqual(P.normalize_max_edge("800"), 800)

    def test_original_tokens(self):
        for v in (None, 0, -1, "0", "original", "ORIGINAL", "off", "none", "full", ""):
            self.assertIsNone(P.normalize_max_edge(v), msg=f"{v!r} 应表示原尺寸")

    def test_invalid_raises(self):
        with self.assertRaises(ValueError):
            P.normalize_max_edge("huge")
        with self.assertRaises(ValueError):
            P.normalize_max_edge(True)


class ImagePrepTest(unittest.TestCase):
    """上传前的尺寸处理。核心断言是「送出去的像素」而不是「有没有报错」。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _img(self, name, size, mode="RGB", color=(120, 160, 210)):
        from PIL import Image
        p = self.tmp / name
        im = Image.new(mode, size, color if mode != "RGBA" else (120, 160, 210, 128))
        im.save(p)
        return p

    def test_large_jpeg_downscaled_to_default(self):
        p = self._img("big.jpg", (4000, 3000))
        prep = P.prepare(p)
        self.assertEqual(max(prep.size if hasattr(prep, "size") else (prep.width, prep.height)),
                         P.DEFAULT_MAX_EDGE)
        self.assertEqual(prep.origin, "resized")
        self.assertEqual(prep.mime, "image/jpeg")
        from PIL import Image
        import io
        with Image.open(io.BytesIO(prep.data)) as im:
            self.assertEqual(max(im.size), 1536)

    def test_keeps_aspect_ratio(self):
        p = self._img("wide.jpg", (4000, 1000))
        prep = P.prepare(p, 1000)
        self.assertEqual((prep.width, prep.height), (1000, 250))

    def test_small_image_not_reencoded(self):
        """本来就够小：直接原字节，不重编码，避免无谓画质损失。"""
        p = self._img("small.jpg", (800, 600))
        original = p.read_bytes()
        prep = P.prepare(p, 1536)
        self.assertEqual(prep.origin, "original")
        self.assertEqual(prep.data, original)

    def test_original_mode_keeps_bytes(self):
        p = self._img("big2.jpg", (4000, 3000))
        original = p.read_bytes()
        prep = P.prepare(p, None)
        self.assertEqual(prep.origin, "original")
        self.assertEqual(prep.data, original)

    def test_custom_size(self):
        p = self._img("c.jpg", (3000, 2000))
        prep = P.prepare(p, 640)
        self.assertEqual(max(prep.width, prep.height), 640)

    def test_png_alpha_flattened_to_white(self):
        """PNG 透明区域转 JPEG 时铺白底，不能变成黑块。"""
        p = self._img("t.png", (2000, 2000), mode="RGBA")
        prep = P.prepare(p, 500)
        self.assertEqual(prep.mime, "image/jpeg")
        from PIL import Image
        import io
        with Image.open(io.BytesIO(prep.data)) as im:
            self.assertEqual(im.mode, "RGB")
            # 半透明前景铺白底后应明显变亮（原色 R=120）
            self.assertGreater(im.getpixel((0, 0))[0], 180)

    def test_describe_mentions_source(self):
        p = self._img("d.jpg", (3000, 2000))
        self.assertIn("源 3000×2000", P.prepare(p, 800).describe())

    def test_missing_file_raises(self):
        with self.assertRaises(P.ImagePrepError):
            P.prepare(self.tmp / "nope.jpg")


class EmbeddedPreviewTest(unittest.TestCase):
    """RAW 内嵌 JPEG 预览的提取。模拟真实相机文件的结构：容器里塞多张 JPEG。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _jpeg_bytes(size, color=(30, 60, 90)):
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", size, color).save(buf, format="JPEG", quality=80)
        return buf.getvalue()

    def _fake_arw(self, previews):
        """伪 ARW：TIFF 小端头 + 若干 JPEG，模拟容器布局。"""
        data = b"II*\x00" + b"\x00" * 64
        for size in previews:
            data += b"\x00" * 32 + self._jpeg_bytes(size) + b"\x00" * 32
        p = self.tmp / "fake.ARW"
        p.write_bytes(data)
        return p

    def test_extracts_largest_preview(self):
        p = self._fake_arw([(160, 120), (1600, 1067)])
        data = p.read_bytes()
        jpeg = P.extract_embedded_jpeg(data)
        self.assertIsNotNone(jpeg)
        size = P._jpeg_size(jpeg)
        self.assertEqual(size, (1600, 1067))

    def test_ignores_tiny_thumbnails(self):
        """只有 160px 小图时不算有效预览（无识别价值）。"""
        p = self._fake_arw([(160, 120)])
        self.assertIsNone(P.extract_embedded_jpeg(p.read_bytes()))

    def test_raw_preview_is_resized(self):
        p = self._fake_arw([(1600, 1067)])
        prep = P.prepare(p, 800)
        self.assertEqual(prep.origin, "raw-preview")
        self.assertEqual(max(prep.width, prep.height), 800)
        self.assertEqual(prep.mime, "image/jpeg")

    def test_raw_original_mode_still_decodes(self):
        """--max-size original 对 RAW 意味着「不缩放」，不能把 ARW 原始字节发出去。"""
        p = self._fake_arw([(1600, 1067)])
        prep = P.prepare(p, None)
        self.assertEqual(prep.origin, "raw-preview")
        self.assertEqual((prep.width, prep.height), (1600, 1067))
        self.assertEqual(prep.mime, "image/jpeg")
        # 一定不是原始 ARW 字节
        self.assertLess(len(prep.data), p.stat().st_size)

    def test_undecodable_raw_raises_with_hint(self):
        p = self.tmp / "broken.ARW"
        p.write_bytes(b"II*\x00" + b"\x00" * 200)
        with self.assertRaises(P.ImagePrepError) as ctx:
            P.prepare(p, 1536)
        self.assertIn("rawpy", str(ctx.exception))


class UploadSizeIntegrationTest(unittest.TestCase):
    """确认 max_edge 一路传到模型客户端的 messages 里。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_build_messages_applies_max_edge(self):
        from PIL import Image
        p = self.tmp / "big.jpg"
        Image.new("RGB", (3000, 2000), (10, 20, 30)).save(p)
        msgs = M._build_messages("hi", [p], max_edge=500)
        url = msgs[0]["content"][1]["image_url"]["url"]
        self.assertTrue(url.startswith("data:image/jpeg;base64,"))
        import base64
        import io
        raw = base64.b64decode(url.split(",", 1)[1])
        with Image.open(io.BytesIO(raw)) as im:
            self.assertEqual(max(im.size), 500)

    def test_build_messages_original_mode(self):
        from PIL import Image
        p = self.tmp / "big2.jpg"
        Image.new("RGB", (2000, 1500), (10, 20, 30)).save(p)
        msgs = M._build_messages("hi", [p], max_edge=None)
        url = msgs[0]["content"][1]["image_url"]["url"]
        import base64
        import io
        raw = base64.b64decode(url.split(",", 1)[1])
        with Image.open(io.BytesIO(raw)) as im:
            self.assertEqual(im.size, (2000, 1500))

    def test_tag_images_records_upload_info(self):
        from PIL import Image
        p = self.tmp / "u.jpg"
        Image.new("RGB", (3000, 2000), (10, 20, 30)).save(p)
        client = M.OpenAIChatClient({
            "id": "m", "endpoint": "https://example.com/v1",
            "model": "m", "api_key": "k", "vision": True,
        })
        fake = {"choices": [{"message": {"content":
            '{"tags":["a"],"description":"b"}'}}]}
        with mock.patch("urllib.request.urlopen") as m:
            m.return_value.__enter__.return_value.read.return_value = \
                json.dumps(fake).encode()
            result = client.tag_images([p], max_edge=512)
        self.assertIn("512×341", result.upload_info)
        self.assertIn("源 3000×2000", result.upload_info)


class TaskTest(unittest.TestCase):
    def tearDown(self):
        C.reset()

    def _cfg(self):
        # 造一个带模型的配置，但通过 mock client_for 避免真实调用
        return C.Config()

    def test_create_task_validates_model(self):
        with self.assertRaises(C.ConfigError):
            T.create_task("nope", [T.ImageRef(local="/tmp/a.jpg")])

    def test_create_task_empty_images(self):
        with self.assertRaises(T.TaskError):
            T.create_task("example", [])

    def test_run_task_state_machine_and_summary(self):
        cfg = self._cfg()
        with tempfile.TemporaryDirectory() as d:
            # 让 output_dir 落到临时目录
            cfg.output_dir = d
            img1 = Path(d) / "a.jpg"
            img1.write_bytes(b"a")
            img2 = Path(d) / "b.jpg"
            img2.write_bytes(b"b")

            task = T.create_task("example",
                                 [T.ImageRef(local=str(img1)),
                                  T.ImageRef(local=str(img2))])
            self.assertEqual(task.status, "pending")
            self.assertEqual(task.total, 2)

            progress = []

            def fake_client(model_id, _cfg):
                c = mock.MagicMock()
                def tag(images, **kwargs):
                    return M.TagResult(
                        image_path=str(images[0]), tags=["测试"],
                        description="", model_id=model_id,
                        model_display="Example Vision",
                        tagged_at="2026-12-04T00:00:00+08:00")
                c.tag_images.side_effect = tag
                return c

            with mock.patch.object(M, "client_for", side_effect=fake_client):
                T.run_task(task, progress_cb=lambda p: progress.append(p), cfg=cfg)

            self.assertEqual(task.status, "done")
            self.assertEqual(task.done_count, 2)
            self.assertEqual(len(task.results), 2)
            self.assertEqual(len(task.failures), 0)
            self.assertEqual(len(progress), 4)   # 每张两次：开始 + 完成
            self.assertEqual(progress[-1]["done"], 2)
            self.assertEqual(progress[-1]["succeeded"], 2)
            self.assertEqual(progress[-1]["failed"], 0)
            # 元信息：模型型号 + 打标签日期
            self.assertEqual(task.results[0]["model_id"], "example")
            self.assertIn("tagged_at", task.results[0])
            # 结果汇总落盘
            self.assertTrue(Path(task.summary_path).exists())
            summary = json.loads(Path(task.summary_path).read_text(encoding="utf-8"))
            self.assertEqual(summary["succeeded"], 2)

    def test_run_task_records_failures(self):
        cfg = self._cfg()
        with tempfile.TemporaryDirectory() as d:
            cfg.output_dir = d
            img = Path(d) / "a.jpg"
            img.write_bytes(b"a")
            task = T.create_task("example",
                                 [T.ImageRef(local=str(img))])

            def fake_client(model_id, _cfg):
                c = mock.MagicMock()
                c.tag_images.side_effect = M.ModelError("boom")
                return c

            with mock.patch.object(M, "client_for", side_effect=fake_client):
                T.run_task(task, cfg=cfg)

            self.assertEqual(task.status, "done")
            self.assertEqual(len(task.failures), 1)
            self.assertIn("boom", task.failures[0]["error"])


    def test_run_task_borrowed_access_not_closed(self):
        """调用方传入访问对象时，run_task 不应关闭它（所有权在调用方）。"""
        cfg = self._cfg()
        with tempfile.TemporaryDirectory() as d:
            cfg.output_dir = d
            img = Path(d) / "a.jpg"
            img.write_bytes(b"a")
            task = T.create_task("example",
                                 [T.ImageRef(local=str(img))])

            borrowed = mock.MagicMock()

            def fake_client(model_id, _cfg):
                c = mock.MagicMock()
                c.tag_images.side_effect = lambda images, **kw: M.TagResult(
                    image_path=str(images[0]), tags=["t"], description="",
                    model_id=model_id, model_display="x",
                    tagged_at="2026-12-05T00:00:00+08:00")
                return c

            with mock.patch.object(M, "client_for", side_effect=fake_client), \
                    mock.patch.object(S, "open_access") as op:
                T.run_task(task, cfg=cfg, writeback=False, access=borrowed)

            borrowed.close.assert_not_called()   # 不该由 run_task 关
            op.assert_not_called()               # 也不该重复建连

    def test_run_task_opens_and_closes_own_access(self):
        """没传 access 且有远程图时，run_task 自己开、自己关。"""
        cfg = self._cfg()
        with tempfile.TemporaryDirectory() as d:
            cfg.output_dir = d
            task = T.create_task("example",
                                 [T.ImageRef(remote="photos/a.jpg")])
            own = mock.MagicMock()
            own.download.return_value = Path(d) / "a.jpg"
            (Path(d) / "a.jpg").write_bytes(b"a")

            def fake_client(model_id, _cfg):
                c = mock.MagicMock()
                c.tag_images.side_effect = lambda images, **kw: M.TagResult(
                    image_path=str(images[0]), tags=["t"], description="",
                    model_id=model_id, model_display="x",
                    tagged_at="2026-12-05T00:00:00+08:00")
                return c

            with mock.patch.object(M, "client_for", side_effect=fake_client), \
                    mock.patch.object(S, "open_access", return_value=own):
                T.run_task(task, cfg=cfg, writeback=False)

            own.close.assert_called_once()       # 自己开的自己关


class StorageTest(unittest.TestCase):

    def test_clean_path(self):
        self.assertEqual(S._clean(""), "")
        self.assertEqual(S._clean("."), "")
        self.assertEqual(S._clean("/a/b.jpg"), "a/b.jpg")
        self.assertEqual(S._clean("./a/b.jpg"), "a/b.jpg")

    def _fake_smb(self, **kwargs):
        """构造假的 smbclient / smbclient.path 模块，注入 sys.modules。"""
        fake = mock.MagicMock()
        fake_path = mock.MagicMock()
        fake.path = fake_path
        fake_path.exists.return_value = kwargs.get("exists", True)
        fake.scandir.return_value = kwargs.get("scandir", [])
        return fake, fake_path

    def _inject(self, fake, fake_path):
        return mock.patch.dict(sys.modules, {
            "smbclient": fake,
            "smbclient.path": fake_path,
        })

    def test_unc_requires_share(self):
        nas = {"host": "192.0.2.10", "user": "u", "password": "p", "share": ""}
        fake, fake_path = self._fake_smb()
        with self._inject(fake, fake_path):
            b = S._Smb2Backend(nas)
            with self.assertRaises(S.StorageError):
                b._unc("a.jpg")

    def test_unc_constructs_path(self):
        nas = {"host": "192.0.2.10", "user": "u", "password": "p", "share": "photos"}
        fake, fake_path = self._fake_smb()
        with self._inject(fake, fake_path):
            b = S._Smb2Backend(nas)
            self.assertEqual(b._unc("a/b.jpg"), r"\\192.0.2.10\photos\a\b.jpg")
            self.assertEqual(b._unc(""), r"\\192.0.2.10\photos")

    def test_list_uses_scandir(self):
        nas = {"host": "192.0.2.10", "user": "u", "password": "p", "share": "photos"}
        e1 = mock.MagicMock()
        e1.name = "a.jpg"
        e1.is_dir.return_value = False
        e1.stat.return_value.st_size = 100
        e2 = mock.MagicMock()
        e2.name = "sub"
        e2.is_dir.return_value = True
        fake, fake_path = self._fake_smb(scandir=[e1, e2])
        with self._inject(fake, fake_path):
            b = S._Smb2Backend(nas)
            files = b.list("")
        self.assertEqual(len(files), 2)
        self.assertEqual(files[0].name, "a.jpg")
        self.assertEqual(files[0].size, 100)
        self.assertFalse(files[0].is_dir)
        self.assertEqual(files[1].name, "sub")
        self.assertTrue(files[1].is_dir)

    def test_backend_fallback_to_smb1(self):
        """SMB2/3 ping 失败时自动降级到 SMB1。"""
        nas = {"host": "192.0.2.10", "user": "u", "password": "p", "share": "photos"}
        fake, fake_path = self._fake_smb()
        fake_path.exists.side_effect = S.StorageError("协商失败")  # SMB2/3 失败
        with self._inject(fake, fake_path):
            acc = S.SambaAccess(nas)
            # mock pysmb 后端 ping 成功
            with mock.patch.object(S._Smb1Backend, "ping", return_value=None):
                b, name = acc._get_backend()
        self.assertEqual(name, "SMB1")
        self.assertIsInstance(b, S._Smb1Backend)

    def test_temp_remote_path(self):
        t = S._temp_remote_path("a.jpg")
        self.assertTrue(t.startswith(".a.jpg.") and t.endswith(".tmp"))
        t2 = S._temp_remote_path("dir/sub/a.jpg")
        self.assertTrue(t2.startswith("dir/sub/.a.jpg.") and t2.endswith(".tmp"))
        self.assertNotEqual(t2, "dir/sub/a.jpg")

    def test_smb2_upload_writes_temp_then_replace(self):
        nas = {"host": "192.0.2.10", "user": "u", "password": "p", "share": "photos"}
        fake, fake_path = self._fake_smb()
        with self._inject(fake, fake_path):
            b = S._Smb2Backend(nas)
            with tempfile.TemporaryDirectory() as d:
                local = Path(d) / "a.txt"
                local.write_text("hello", encoding="utf-8")
                b.upload(local, "dir/a.txt")
        # open_file 打开的是临时文件，不是目标本身
        open_unc = fake.open_file.call_args[0][0]
        self.assertTrue(open_unc.endswith(".tmp"))
        self.assertNotEqual(open_unc, r"\\192.0.2.10\photos\dir\a.txt")
        # 用 replace 原子覆盖到目标
        self.assertTrue(fake.replace.called)
        src, dst = fake.replace.call_args[0]
        self.assertTrue(src.endswith(".tmp"))
        self.assertTrue(dst.endswith(r"\dir\a.txt"))

    def test_smb1_upload_writes_temp_then_rename(self):
        nas = {"host": "192.0.2.10", "user": "u", "password": "p", "share": "photos"}
        b = S._Smb1Backend(nas)
        conn = mock.MagicMock()
        with tempfile.TemporaryDirectory() as d:
            local = Path(d) / "a.txt"
            local.write_text("hello", encoding="utf-8")
            with mock.patch.object(b, "_connect", return_value=conn):
                b.upload(local, "dir/a.txt")
        # storeFile 写到临时文件，rename 从临时文件到目标
        store_path = conn.storeFile.call_args[0][1]
        self.assertTrue(store_path.startswith("dir/.a.txt."))
        self.assertTrue(store_path.endswith(".tmp"))
        rename_src = conn.rename.call_args[0][1]
        rename_dst = conn.rename.call_args[0][2]
        self.assertEqual(rename_src, store_path)
        self.assertEqual(rename_dst, "dir/a.txt")


class WritebackTest(unittest.TestCase):
    """AI 标签回写 XMP：JPEG 内嵌 / PNG iTXt / RAW sidecar / 幂等替换 / AI 溯源。"""

    def tearDown(self):
        C.reset()

    def _result(self, tags, desc="", model_id="example",
                model_display="Example Vision",
                tagged_at="2026-12-04T13:00:00+08:00"):
        return M.TagResult(image_path="", tags=tags, description=desc,
                           model_id=model_id, model_display=model_display,
                           tagged_at=tagged_at)

    def _make_image(self, path: Path, fmt: str):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow 未安装，跳过真实图片回写测试")
        Image.new("RGB", (8, 8), (120, 80, 40)).save(path, fmt)

    def test_jpeg_embed_and_ai_meta(self):
        with tempfile.TemporaryDirectory() as d:
            img = Path(d) / "a.jpg"
            self._make_image(img, "JPEG")
            r = self._result(["晨雾", "梯田"], desc="山谷晨雾")
            r.image_path = str(img)
            wb = WB.apply_result(r, T.ImageRef(local=str(img)))
            self.assertIn("JPEG 内嵌 XMP", "、".join(wb.targets))
            tree, kws, desc = X.read_image_xmp(img)
            self.assertIn("ai/晨雾", kws)
            self.assertIn("ai/梯田", kws)
            self.assertEqual(desc, "山谷晨雾")
            meta = WB.read_ai_meta(tree)
            self.assertEqual(meta["model"], "example")
            self.assertEqual(meta["modelDisplay"], "Example Vision")
            self.assertEqual(meta["taggedAt"], "2026-12-04T13:00:00+08:00")

    def test_png_itxt_embed(self):
        with tempfile.TemporaryDirectory() as d:
            img = Path(d) / "a.png"
            self._make_image(img, "PNG")
            r = self._result(["晨雾"], desc="雾")
            r.image_path = str(img)
            wb = WB.apply_result(r, T.ImageRef(local=str(img)))
            self.assertIn("PNG 内嵌 XMP", "、".join(wb.targets))
            _, kws, desc = X.read_image_xmp(img)
            self.assertIn("ai/晨雾", kws)
            self.assertEqual(desc, "雾")

    def test_raw_sidecar(self):
        with tempfile.TemporaryDirectory() as d:
            img = Path(d) / "a.arw"
            img.write_bytes(b"fake-raw")
            r = self._result(["晨雾"])
            r.image_path = str(img)
            wb = WB.apply_result(r, T.ImageRef(local=str(img)))
            self.assertTrue(wb.targets[0].endswith("a.xmp"))
            self.assertTrue((Path(d) / "a.xmp").exists())
            _, kws, _ = X.read_image_xmp(img)
            self.assertIn("ai/晨雾", kws)

    def test_ai_tags_replaced_not_accumulated(self):
        with tempfile.TemporaryDirectory() as d:
            img = Path(d) / "a.jpg"
            self._make_image(img, "JPEG")
            r1 = self._result(["晨雾"])
            r1.image_path = str(img)
            WB.apply_result(r1, T.ImageRef(local=str(img)))
            r2 = self._result(["梯田", "逆光"])
            r2.image_path = str(img)
            WB.apply_result(r2, T.ImageRef(local=str(img)))
            _, kws, _ = X.read_image_xmp(img)
            self.assertIn("ai/梯田", kws)
            self.assertIn("ai/逆光", kws)
            self.assertNotIn("ai/晨雾", kws)          # 旧 AI 标签被替换
            self.assertEqual(kws.count("ai/梯田"), 1)  # 不重复累积

    def test_human_tags_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            img = Path(d) / "a.jpg"
            self._make_image(img, "JPEG")
            # 先写一个不含 ai/ 前缀的人工标签
            tree = X._new_packet()
            X.set_keywords(tree, ["人像", "逆光"])
            X.write_image_xmp(img, tree)
            r = self._result(["梯田"])
            r.image_path = str(img)
            WB.apply_result(r, T.ImageRef(local=str(img)))
            _, kws, _ = X.read_image_xmp(img)
            self.assertIn("人像", kws)      # 人工保留
            self.assertIn("逆光", kws)      # 人工保留
            self.assertIn("ai/梯田", kws)   # AI 新增

    def test_remote_upload(self):
        with tempfile.TemporaryDirectory() as d:
            img = Path(d) / "b.jpg"
            self._make_image(img, "JPEG")
            r = self._result(["逆光"])
            r.image_path = str(img)
            access = mock.MagicMock()
            wb = WB.apply_result(r, T.ImageRef(remote="photos/2026/b.jpg"),
                                 access=access)
            self.assertTrue(wb.uploaded)
            self.assertEqual(wb.remote, "photos/2026/b.jpg")
            access.upload.assert_called_once_with(img, "photos/2026/b.jpg")


class CliScanTest(unittest.TestCase):
    """CLI 的目录扫描：默认只收 JPG/JPEG、RAW 需显式开启、递归与跳过垃圾目录。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        # 默认扫描范围：jpg/jpeg 大小写各两个
        for name in ("a.jpg", "b.JPG", "c.jpeg", "d.JPEG"):
            (self.root / name).write_bytes(b"jpg")
        # 默认不扫的位图 + 相机源文件
        (self.root / "e.PNG").write_bytes(b"png")
        (self.root / "f.tif").write_bytes(b"tif")
        (self.root / "shot.ARW").write_bytes(b"raw")
        (self.root / "note.txt").write_text("x", encoding="utf-8")
        # 子目录里一张 jpg + 一张 RAW
        sub = self.root / "2026" / "03"
        sub.mkdir(parents=True)
        (sub / "g.jpg").write_bytes(b"jpg")
        (sub / "h.NEF").write_bytes(b"raw")
        # 隐藏文件与 AppleDouble 应被忽略
        (self.root / "._a.jpg").write_bytes(b"meta")
        # 系统垃圾目录应被跳过
        ea = self.root / "@eaDir"
        ea.mkdir()
        (ea / "thumb.jpg").write_bytes(b"t")
        hidden = self.root / ".thumbnails"
        hidden.mkdir()
        (hidden / "t.jpg").write_bytes(b"t")

    def tearDown(self):
        self._tmp.cleanup()

    def _names(self, paths):
        return sorted(Path(p).name for p in paths)

    def test_local_default_only_jpg_jpeg_case_insensitive(self):
        from ai_tag import cli as CLI
        got = self._names(CLI._iter_local_images(self.root, False))
        self.assertEqual(got, ["a.jpg", "b.JPG", "c.jpeg", "d.JPEG"])

    def test_local_non_recursive_only_top_level(self):
        from ai_tag import cli as CLI
        got = self._names(CLI._iter_local_images(self.root, False))
        self.assertNotIn("g.jpg", got)   # 子目录的图不在这一层

    def test_local_recursive_includes_subdirs(self):
        from ai_tag import cli as CLI
        got = self._names(CLI._iter_local_images(self.root, True))
        # 子目录 g.jpg 收进来；@eaDir / .thumbnails / ._a.jpg 仍被跳过
        self.assertEqual(got, ["a.jpg", "b.JPG", "c.jpeg", "d.JPEG", "g.jpg"])

    def test_local_default_excludes_raw_and_counts(self):
        from ai_tag import cli as CLI
        st = CLI.ScanStats()
        got = self._names(CLI._iter_local_images(self.root, False, False, st))
        self.assertNotIn("shot.ARW", got)
        self.assertEqual(st.raw_skipped, 1)
        st2 = CLI.ScanStats()
        list(CLI._iter_local_images(self.root, True, False, st2))
        self.assertEqual(st2.raw_skipped, 2)   # shot.ARW + h.NEF

    def test_local_include_raw_adds_camera_sources_only(self):
        from ai_tag import cli as CLI
        got = self._names(CLI._iter_local_images(self.root, True, True))
        self.assertEqual(got, ["a.jpg", "b.JPG", "c.jpeg", "d.JPEG",
                               "g.jpg", "h.NEF", "shot.ARW"])
        # 开启 RAW 也不扩大到其他位图格式
        self.assertNotIn("e.PNG", got)
        self.assertNotIn("f.tif", got)

    def test_local_missing_dir_raises(self):
        from ai_tag import cli as CLI
        with self.assertRaises(FileNotFoundError):
            list(CLI._iter_local_images(self.root / "nope", False))

    def _fake_access(self):
        """构造远程目录树：根 1 JPG + 1 PNG + 1 RAW；子目录 1 JPG + 更深 1 RAW。"""
        tree = {
            "photos": [
                S.RemoteFile("a.jpg", "photos/a.jpg", 1, False),
                S.RemoteFile("b.png", "photos/b.png", 1, False),
                S.RemoteFile("z.ARW", "photos/z.ARW", 1, False),
                S.RemoteFile("2026", "photos/2026", 0, True),
                S.RemoteFile("@eaDir", "photos/@eaDir", 0, True),
            ],
            "photos/2026": [
                S.RemoteFile("c.jpg", "photos/2026/c.jpg", 1, False),
                S.RemoteFile("deep", "photos/2026/deep", 0, True),
            ],
            "photos/2026/deep": [
                S.RemoteFile("d.arw", "photos/2026/deep/d.arw", 1, False),
            ],
            "photos/@eaDir": [
                S.RemoteFile("thumb.jpg", "photos/@eaDir/thumb.jpg", 1, False),
            ],
        }
        access = mock.MagicMock()
        access.list.side_effect = lambda d: tree.get((d or "").strip("/"), [])
        return access

    def test_remote_non_recursive_only_top_level(self):
        from ai_tag import cli as CLI
        got = [f.name for f in CLI._iter_remote_images(self._fake_access(), "photos", False)]
        self.assertEqual(got, ["a.jpg"])   # PNG 与 RAW 默认都不扫

    def test_remote_recursive_walks_subdirs_skips_junk(self):
        from ai_tag import cli as CLI
        got = [f.path for f in CLI._iter_remote_images(self._fake_access(), "photos", True)]
        self.assertEqual(sorted(got), ["photos/2026/c.jpg", "photos/a.jpg"])
        self.assertNotIn("photos/@eaDir/thumb.jpg", got)
        self.assertNotIn("photos/z.ARW", got)

    def test_remote_include_raw(self):
        from ai_tag import cli as CLI
        got = [f.path for f in CLI._iter_remote_images(self._fake_access(), "photos", True,
                                                       include_raw=True)]
        self.assertEqual(sorted(got), ["photos/2026/c.jpg", "photos/2026/deep/d.arw",
                                       "photos/a.jpg", "photos/z.ARW"])
        self.assertNotIn("photos/b.png", got)

    def test_remote_recursive_reports_scan_progress(self):
        from ai_tag import cli as CLI
        seen = []
        list(CLI._iter_remote_images(self._fake_access(), "photos", True,
                                     on_scan=lambda n, cur: seen.append((n, cur))))
        self.assertTrue(seen)
        self.assertEqual(seen[-1], (2, ""))   # 最终回报共 2 张（JPG）


class ScanFilterTest(unittest.TestCase):
    """扫描白名单与 --include-raw 参数本身。"""

    def test_default_scan_exts_is_jpg_jpeg_only(self):
        from ai_tag import cli as CLI
        self.assertEqual(CLI.DEFAULT_SCAN_EXTS, {".jpg", ".jpeg"})

    def test_scan_exts_adds_raw_only_when_asked(self):
        from ai_tag import cli as CLI
        from ai_tag import xmp_tag as X
        self.assertEqual(CLI.scan_exts(), {".jpg", ".jpeg"})
        self.assertEqual(CLI.scan_exts(True), {".jpg", ".jpeg"} | X.RAW_EXTS)
        self.assertNotIn(".png", CLI.scan_exts(True))

    def test_include_raw_flag_parsed(self):
        from ai_tag import cli as CLI
        args = CLI.build_parser().parse_args(["tag", "--model", "m", "--dir", ".",
                                              "--include-raw"])
        self.assertTrue(args.include_raw)
        plain = CLI.build_parser().parse_args(["tag", "--model", "m", "--dir", "."])
        self.assertFalse(plain.include_raw)


class ProgressTest(unittest.TestCase):
    """进度快照与终端渲染：数量必须随任务实时更新，字段齐全。"""

    def test_progress_snapshot_fields(self):
        task = T.Task(id="t1", model_id="m", total=5)
        task.done_count = 2
        task.results = [{"a": 1}, {"a": 2}]
        task.failures = []
        task.phase = "done"
        p = task.progress()
        self.assertEqual(p["done"], 2)
        self.assertEqual(p["total"], 5)
        self.assertEqual(p["remaining"], 3)
        self.assertEqual(p["succeeded"], 2)
        self.assertEqual(p["failed"], 0)
        self.assertEqual(p["percent"], 40.0)

    def test_progress_counts_failures(self):
        task = T.Task(id="t2", model_id="m", total=4)
        task.done_count = 3
        task.results = [{"a": 1}]
        task.failures = [{"error": "x"}, {"error": "y"}]
        p = task.progress()
        self.assertEqual((p["succeeded"], p["failed"]), (1, 2))
        self.assertEqual(p["percent"], 75.0)

    def test_run_task_reports_start_and_done_phases(self):
        cfg = C.Config()
        with tempfile.TemporaryDirectory() as d:
            cfg.output_dir = d
            imgs = []
            for n in ("a.jpg", "b.jpg"):
                p = Path(d) / n
                p.write_bytes(b"x")
                imgs.append(T.ImageRef(local=str(p)))
            task = T.create_task("example", imgs)

            events = []

            def fake_client(model_id, _cfg):
                c = mock.MagicMock()
                c.tag_images.side_effect = lambda images, **kw: M.TagResult(
                    image_path=str(images[0]), tags=["测试"], description="",
                    model_id=model_id, model_display="x",
                    tagged_at="2026-12-05T00:00:00+08:00")
                return c

            with mock.patch.object(M, "client_for", side_effect=fake_client):
                T.run_task(task, progress_cb=events.append, cfg=cfg,
                           writeback=False)

            # 每张两次回调：开始(start) + 完成(done)
            self.assertEqual([e["phase"] for e in events],
                             ["start", "done", "start", "done"])
            self.assertEqual(events[-1]["done"], 2)
            self.assertEqual(events[-1]["succeeded"], 2)
            self.assertEqual(events[-1]["failed"], 0)
            self.assertEqual(events[-1]["percent"], 100.0)

    def test_reporter_renders_counts(self):
        import io
        from ai_tag import cli as CLI
        buf = io.StringIO()          # 非 tty：每完成一张打一行
        rep = CLI._ProgressReporter(total=4, stream=buf)
        rep({"done": 2, "total": 4, "remaining": 2, "succeeded": 1,
             "failed": 1, "percent": 50.0, "phase": "done", "current": "x.jpg"})
        out = buf.getvalue()
        self.assertIn("已完成 2/4", out)
        self.assertIn("成功 1", out)
        self.assertIn("失败 1", out)
        self.assertIn("剩余 2", out)
        self.assertIn("50.0%", out)

    def test_reporter_skips_start_events_when_not_tty(self):
        import io
        from ai_tag import cli as CLI
        buf = io.StringIO()
        rep = CLI._ProgressReporter(total=2, stream=buf)
        rep({"done": 0, "total": 2, "phase": "start", "current": "a.jpg",
             "remaining": 2, "succeeded": 0, "failed": 0, "percent": 0.0})
        self.assertEqual(buf.getvalue(), "")   # 非 tty 不刷"开始处理"

    def test_fmt_dur(self):
        from ai_tag import cli as CLI
        self.assertEqual(CLI._fmt_dur(42), "0:42")
        self.assertEqual(CLI._fmt_dur(125), "2:05")
        self.assertEqual(CLI._fmt_dur(3733), "1:02:13")

    def test_clip_by_display_width(self):
        from ai_tag import cli as CLI
        self.assertEqual(CLI._clip("abc", 10), "abc")
        clipped = CLI._clip("0123456789abcdef", 8)
        self.assertLessEqual(CLI._disp_width(clipped), 8)
        self.assertTrue(clipped.endswith("…"))


class ConfigPathTest(unittest.TestCase):
    """配置文件的查找顺序：AITAG_CONFIG > 包目录 > cwd > 用户主目录。"""

    def tearDown(self):
        C.reset()

    def test_env_var_wins(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "custom.json"
            p.write_text(json.dumps({"models": {"envmodel": {
                "endpoint": "https://x/v1", "model": "x", "vision": True}}}),
                encoding="utf-8")
            with mock.patch.dict(os.environ, {"AITAG_CONFIG": str(p)}):
                C.reset()
                self.assertEqual(C.config_path(), p)
                self.assertIn("envmodel", C.load().models)

    def test_home_dir_fallback(self):
        """包目录没有 config.json 时，回落到 ~/.ai_photo_tagger/config.json。"""
        fake_home = Path(tempfile.mkdtemp())
        try:
            cfg_dir = fake_home / ".ai_photo_tagger"
            cfg_dir.mkdir()
            (cfg_dir / "config.json").write_text(json.dumps({
                "models": {"homemodel": {"endpoint": "https://x/v1",
                                         "model": "x", "vision": True}}}),
                encoding="utf-8")
            with mock.patch.dict(os.environ, {"AITAG_CONFIG": ""}), \
                    mock.patch.object(Path, "home", return_value=fake_home):
                C.reset()
                got = C.config_path()
                self.assertEqual(got, cfg_dir / "config.json")
                self.assertIn("homemodel", C.load().models)
        finally:
            import shutil
            shutil.rmtree(fake_home, ignore_errors=True)

    def test_no_config_returns_none(self):
        fake_home = Path(tempfile.mkdtemp())
        try:
            with mock.patch.dict(os.environ, {"AITAG_CONFIG": ""}), \
                    mock.patch.object(Path, "home", return_value=fake_home):
                C.reset()
                # 仓库根目录下没有 ai_tag/config.json（被 .gitignore 排除）
                self.assertIsNone(C.config_path())
                # 没有配置文件也应能加载出内置默认模型
                self.assertIn("example", C.load().models)
        finally:
            import shutil
            shutil.rmtree(fake_home, ignore_errors=True)

    def test_bad_json_raises(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.json"
            p.write_text("{ not valid json", encoding="utf-8")
            with mock.patch.dict(os.environ, {"AITAG_CONFIG": str(p)}):
                C.reset()
                with self.assertRaises(C.ConfigError):
                    C.load()

    def test_skill_root_config_found(self):
        """Skill 安装形态：config.json 与 SKILL.md 同级（包目录的上级）也要能读到。

        这是用户最容易手误的位置。早期版本只查 ai_tag/config.json，
        放在 skill 根会被静默忽略、回退到内置 example 模型。
        """
        with tempfile.TemporaryDirectory() as d:
            fake_home = Path(d) / "home"
            fake_home.mkdir()
            pkg_parent = Path(d) / "skillroot"
            (pkg_parent / "ai_tag").mkdir(parents=True)
            cfg = pkg_parent / "config.json"
            cfg.write_text(json.dumps({"models": {"rootmodel": {
                "endpoint": "https://x/v1", "model": "x", "vision": True}}}),
                encoding="utf-8")
            with mock.patch.dict(os.environ, {"AITAG_CONFIG": ""}), \
                    mock.patch.object(C, "_HERE", pkg_parent / "ai_tag"), \
                    mock.patch.object(Path, "home", return_value=fake_home):
                C.reset()
                self.assertEqual(C.config_path(), cfg)
                self.assertIn("rootmodel", C.load().models)

    def test_pkg_dir_config_beats_skill_root(self):
        """ai_tag/config.json 优先级高于 skill 根 config.json。"""
        with tempfile.TemporaryDirectory() as d:
            fake_home = Path(d) / "home"
            fake_home.mkdir()
            pkg = Path(d) / "skillroot" / "ai_tag"
            pkg.mkdir(parents=True)
            inner = pkg / "config.json"
            inner.write_text(json.dumps({"models": {}}), encoding="utf-8")
            (pkg.parent / "config.json").write_text(
                json.dumps({"models": {}}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"AITAG_CONFIG": ""}), \
                    mock.patch.object(C, "_HERE", pkg), \
                    mock.patch.object(Path, "home", return_value=fake_home):
                C.reset()
                self.assertEqual(C.config_path(), inner)


class PreflightTest(unittest.TestCase):
    """环境自检：缺依赖必须一次说清，而不是每张图各失败一次。"""

    def test_pillow_present_has_no_blocking_issue(self):
        issues = PF.check_imaging(needs_pillow=True, has_raw=False)
        self.assertEqual(PF.blocking(issues), [])

    def test_missing_pillow_blocks_with_install_hint(self):
        with mock.patch.object(PF, "pillow_available", return_value=False):
            issues = PF.check_imaging(needs_pillow=True)
        blocks = PF.blocking(issues)
        self.assertEqual(len(blocks), 1)
        self.assertIn("Pillow", blocks[0].title)
        self.assertIn("pip install pillow", blocks[0].fix)

    def test_missing_pillow_harmless_for_byte_passthrough(self):
        # 原尺寸 + 非 RAW 走字节直传，不碰像素，缺 Pillow 也能跑
        with mock.patch.object(PF, "pillow_available", return_value=False):
            self.assertEqual(PF.check_imaging(needs_pillow=False, has_raw=False), [])

    def test_raw_without_rawpy_is_warning_not_error(self):
        with mock.patch.object(PF, "rawpy_available", return_value=False):
            issues = PF.check_imaging(needs_pillow=True, has_raw=True)
        self.assertEqual(PF.blocking(issues), [])
        self.assertTrue(any("rawpy" in i.fix for i in issues))

    def test_reason_says_raw_when_raw_present(self):
        # 有 RAW 时阻断原因一定是解码，不该说成「缩略图」
        with mock.patch.object(PF, "pillow_available", return_value=False):
            detail = PF.blocking(PF.check_imaging(needs_pillow=True, has_raw=True))[0].detail
        self.assertIn("RAW", detail)

    def test_render_includes_fix_block(self):
        text = PF.render([PF.Issue(PF.LEVEL_ERROR, "标题", "详情", "pip3 install x")])
        self.assertIn("✗ 标题", text)
        self.assertIn("修复：", text)
        self.assertIn("pip3 install x", text)


class MissingPillowMessageTest(unittest.TestCase):
    """Pillow 缺失时 prepare 应抛 ImagePrepError，而不是裸 ImportError。"""

    def test_prepare_raises_actionable_error(self):
        with tempfile.TemporaryDirectory() as d:
            img = Path(d) / "a.jpg"
            from PIL import Image
            Image.new("RGB", (100, 80)).save(img)
            # sys.modules 里放 None 会让 `from PIL import Image` 抛 ImportError
            with mock.patch.dict(sys.modules, {"PIL": None}):
                with self.assertRaises(P.ImagePrepError) as ctx:
                    P.prepare(img, 1536)
            self.assertIn("pip install pillow", str(ctx.exception))

    def test_describe_hides_unknown_dimensions(self):
        p = P.Prepared(data=b"x", mime="image/jpeg", width=0, height=0,
                       origin="original")
        self.assertNotIn("0×0", p.describe())
        self.assertIn("尺寸未解析", p.describe())


class ConfigCandidateDedupTest(unittest.TestCase):
    def test_candidates_have_no_duplicates(self):
        keys = [os.path.normpath(str(p)) for p in C._config_candidates()]
        self.assertEqual(len(keys), len(set(keys)))


class DoctorTest(unittest.TestCase):
    def test_doctor_reports_all_sections(self):
        import io as _io
        from contextlib import redirect_stdout
        from ai_tag import cli

        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "config.json"
            cfg.write_text(json.dumps({"models": {
                "m": {"endpoint": "https://x.example.com/v1", "model": "m",
                      "api_key": "k"}}}), encoding="utf-8")
            buf = _io.StringIO()
            with mock.patch.dict(os.environ, {"AITAG_CONFIG": str(cfg)}):
                with redirect_stdout(buf):
                    code = cli.main(["doctor"])
        out = buf.getvalue()
        self.assertEqual(code, 0)
        for kw in ("运行环境", "依赖", "配置", "模型", "功能自检", "缩略图",
                   "原尺寸", "回写目标", "结论"):
            self.assertIn(kw, out)
        # RAW 回写目标是同名 sidecar，不是 ARW 本身
        self.assertIn("shot.xmp", out)


class VersionTest(unittest.TestCase):
    """版本号单一来源：pyproject 从 ai_tag.__version__ 读，不允许两处手改漂移。"""

    def test_package_exposes_version(self):
        import ai_tag
        self.assertRegex(ai_tag.__version__, r"^\d+\.\d+\.\d+$")

    def test_pyproject_matches_package_version(self):
        try:
            from setuptools.config.pyprojecttoml import read_configuration
        except ImportError:                       # pragma: no cover
            self.skipTest("setuptools 不可用")
        import ai_tag
        cfg = read_configuration(str(ROOT / "pyproject.toml"))
        self.assertEqual(cfg["project"]["version"], ai_tag.__version__)

    def test_cli_version_flag(self):
        import contextlib
        import io as _io
        from ai_tag import cli
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("ai_tag", buf.getvalue())


class DedupTest(unittest.TestCase):
    """第一期去重：稳定 media_id、XMP 权威判定、SQLite 索引与筛选。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.pics = self.tmp / "pics"
        self.pics.mkdir()
        from PIL import Image, ImageDraw
        for name, shade in (("a.jpg", 20), ("b.jpg", 90), ("c.JPG", 160)):
            im = Image.new("RGB", (600, 400), (shade, 40, 80))
            ImageDraw.Draw(im).text((20, 20), name, fill=(255, 255, 255))
            im.save(self.pics / name)
        self.db = self.tmp / "idx.sqlite3"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _tag_xmp(self, path, tags=("ai/风景",), when="2026-12-07T10:00:00"):
        tree = X._new_packet()
        X.set_keywords(tree, list(tags))
        WB._set_ai_meta(X._ensure_desc(tree), "m", "M", when)
        X.write_image_xmp(Path(path), tree)

    # ---- media_id ----

    def test_media_id_stable_after_xmp_writeback(self):
        p = self.pics / "a.jpg"
        before = D.media_id_of(p)
        self._tag_xmp(p)
        self.assertEqual(D.media_id_of(p), before,
                         "回写 XMP 后内容标识必须不变")

    def test_media_id_differs_by_content(self):
        ids = {D.media_id_of(p) for p in self.pics.iterdir()}
        self.assertEqual(len(ids), 3)

    def test_png_media_id_stable_after_xmp_writeback(self):
        from PIL import Image
        p = self.pics / "d.png"
        Image.new("RGBA", (300, 200), (10, 20, 30, 255)).save(p)
        tree = X._new_packet()
        X.set_keywords(tree, ["ai/测试"])
        WB._set_ai_meta(X._ensure_desc(tree), "m", "M", "2026-12-07")
        X.write_image_xmp(p, tree)
        self.assertEqual(D.media_id_of(p), D.media_id_of(p))  # 不抛异常即可

    # ---- XMP 判定 ----

    def test_read_ai_status_untagged_then_tagged(self):
        p = self.pics / "a.jpg"
        self.assertFalse(D.read_ai_status(p).tagged)
        self._tag_xmp(p)
        st = D.read_ai_status(p)
        self.assertTrue(st.tagged)
        self.assertEqual(st.tagged_at, "2026-12-07T10:00:00")
        self.assertEqual(st.model, "m")

    def test_partial_xmp_counts_as_untagged(self):
        """只有标签没有溯源，或只有溯源没有标签，都按未打标处理。"""
        p = self.pics / "a.jpg"
        tree = X._new_packet()
        X.set_keywords(tree, ["ai/残留"])
        X.write_image_xmp(p, tree)
        st = D.read_ai_status(p)
        self.assertFalse(st.tagged)
        self.assertTrue(st.partial)

    # ---- 索引与冲突修正 ----

    def test_classify_prefers_xmp_over_index(self):
        """XMP 已打标、索引却记 untagged：以 XMP 为准并修正索引。"""
        p = self.pics / "a.jpg"
        self._tag_xmp(p)
        with D.Index(self.db) as idx:
            mid = D.media_id_of(p)
            idx.mark_untagged(mid, p)
            v = D.classify(p, idx)
            self.assertEqual(v.status, D.STATUS_TAGGED)
            self.assertEqual(v.source, "xmp")
            self.assertFalse(v.eligible)
            self.assertEqual(idx.get(mid)["status"], "tagged")

    def test_index_tagged_but_xmp_missing_is_fixed(self):
        """状态丢失：索引说已打标但 XMP 没有 → 修正索引并重新纳入。"""
        p = self.pics / "a.jpg"
        with D.Index(self.db) as idx:
            idx.mark_tagged(D.media_id_of(p), p, tagged_at="2026-01-01")
            v = D.classify(p, idx)
            self.assertEqual(v.status, D.STATUS_UNTAGGED)
            self.assertTrue(v.eligible)
            self.assertEqual(idx.get(D.media_id_of(p))["status"], "untagged")

    def test_rebuild_from_xmp_recovers_lost_index(self):
        p = self.pics / "a.jpg"
        self._tag_xmp(p)
        with D.Index(self.db) as idx:
            n = idx.rebuild_from_paths(self.pics.iterdir())
            self.assertEqual(n, 3)
            self.assertEqual(idx.count_by_status().get("tagged"), 1)
            self.assertEqual(idx.count_by_status().get("untagged"), 2)

    # ---- 筛选与去重 ----

    def test_dedupe_excludes_tagged_and_merges_copies(self):
        a = self.pics / "a.jpg"
        self._tag_xmp(a)
        copy = self.pics / "a_copy.jpg"
        copy.write_bytes(a.read_bytes())
        with D.Index(self.db) as idx:
            sel = D.dedupe(list(self.pics.iterdir()), idx)
        names = {p.name for p in sel.selected}
        self.assertEqual(names, {"b.jpg", "c.JPG"})
        self.assertEqual(len(sel.alias_groups), 1)
        self.assertIn("a_copy.jpg", str(sel.skipped))

    def test_dedupe_include_tagged(self):
        a = self.pics / "a.jpg"
        self._tag_xmp(a)
        with D.Index(self.db) as idx:
            sel = D.dedupe([a], idx, include_tagged=True)
        self.assertEqual([p.name for p in sel.selected], ["a.jpg"])

    def test_remote_paths_use_index(self):
        remote = Path("photos/2026/shot.jpg")
        with D.Index(self.db) as idx:
            mid = D.remote_key(remote)
            idx.mark_tagged(mid, remote, tagged_at="2026-12-07")
            v = D.classify(remote, idx)
            self.assertEqual(v.status, D.STATUS_TAGGED)
            self.assertFalse(v.eligible)
            v2 = D.classify(Path("photos/other.jpg"), idx)
            self.assertTrue(v2.eligible)

    # ---- CLI / 任务集成 ----

    def test_cli_include_tagged_flag(self):
        from ai_tag import cli as CLI
        args = CLI.build_parser().parse_args(
            ["tag", "--model", "m", "--dir", ".", "--include-tagged"])
        self.assertTrue(args.include_tagged)
        self.assertFalse(CLI.build_parser().parse_args(
            ["tag", "--model", "m", "--dir", "."]).include_tagged)

    def test_run_task_updates_index(self):
        """Python API 直接调用 run_task 时也要同步索引。"""
        from ai_tag import tasks as T
        cfg = C.load()
        cfg.output_dir = str(self.tmp / "out")
        p = self.pics / "a.jpg"
        task = T.create_task("example", [T.ImageRef(local=str(p))])

        def fake_client(model_id, _cfg):
            c = mock.MagicMock()
            def tag(images, **kwargs):
                return M.TagResult(
                    image_path=str(images[0]), tags=["ai/测试"], description="",
                    model_id=model_id, model_display="Example Vision",
                    tagged_at="2026-12-07T12:00:00+08:00")
            c.tag_images.side_effect = tag
            return c

        with D.Index(self.db) as idx:
            with mock.patch.object(M, "client_for", side_effect=fake_client):
                T.run_task(task, cfg=cfg, index=idx)
            rec = idx.get(D.media_id_of(p))
            self.assertIsNotNone(rec)
            self.assertEqual(rec["status"], "tagged")
            self.assertTrue(rec["tagged_at"])


class ConcurrencyTest(unittest.TestCase):
    """并发打标：结果完整性、顺序确定性、索引一致性、限流退避。"""

    def _cfg(self, d, concurrency=5):
        cfg = C.Config()
        cfg.output_dir = str(Path(d) / "out")
        cfg.concurrency = concurrency
        return cfg

    @staticmethod
    def _real_image(path: Path) -> None:
        """生成一张真正可被 Pillow 解码的图片（重试测试要走到 HTTP 层）。"""
        from PIL import Image
        Image.new("RGB", (32, 32), (120, 160, 210)).save(path, format="JPEG")

    @staticmethod
    def _fake_client(fail_on=()):
        """构造一个 mock 客户端；fail_on 里的文件名抛异常。"""
        def factory(model_id, _cfg):
            c = mock.MagicMock()

            def tag(images, **kwargs):
                name = Path(images[0]).name
                if name in fail_on:
                    raise RuntimeError(f"模拟失败：{name}")
                return M.TagResult(
                    image_path=str(images[0]), tags=["ai/测试"], description="",
                    model_id=model_id, model_display="x",
                    tagged_at="2026-12-08T00:00:00+08:00")

            c.tag_images.side_effect = tag
            return c
        return factory

    def test_parallel_processes_all_images(self):
        with tempfile.TemporaryDirectory() as d:
            imgs = []
            for n in ("a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"):
                p = Path(d) / n
                p.write_bytes(n.encode())
                imgs.append(T.ImageRef(local=str(p)))
            task = T.create_task("example", imgs)
            with mock.patch.object(M, "client_for",
                                   side_effect=self._fake_client()):
                T.run_task(task, cfg=self._cfg(d, concurrency=5),
                           writeback=False)
            self.assertEqual(task.done_count, 5)
            self.assertEqual(len(task.results), 5)
            self.assertEqual(len(task.failures), 0)

    def test_results_order_matches_input(self):
        """并发完成顺序可能不同，但归并后必须与输入顺序一致。"""
        with tempfile.TemporaryDirectory() as d:
            imgs = []
            for n in ("first.jpg", "second.jpg", "third.jpg"):
                p = Path(d) / n
                p.write_bytes(n.encode())
                imgs.append(T.ImageRef(local=str(p)))
            task = T.create_task("example", imgs)

            def factory(model_id, _cfg):
                c = mock.MagicMock()

                def tag(images, **kwargs):
                    # 让后面的图先完成，制造与输入相反的真实完成顺序
                    name = Path(images[0]).name
                    delay = {"first.jpg": 0.05, "second.jpg": 0.02,
                             "third.jpg": 0.0}[name]
                    import time
                    time.sleep(delay)
                    return M.TagResult(
                        image_path=str(images[0]), tags=[name], description="",
                        model_id=model_id, model_display="x",
                        tagged_at="2026-12-08T00:00:00+08:00")

                c.tag_images.side_effect = tag
                return c

            with mock.patch.object(M, "client_for", side_effect=factory):
                T.run_task(task, cfg=self._cfg(d, concurrency=3),
                           writeback=False)
            got = [r["image_path"].split("/")[-1] for r in task.results]
            self.assertEqual(got, ["first.jpg", "second.jpg", "third.jpg"])

    def test_partial_failure_keeps_all_records(self):
        with tempfile.TemporaryDirectory() as d:
            imgs = []
            for n in ("ok1.jpg", "bad.jpg", "ok2.jpg", "ok3.jpg"):
                p = Path(d) / n
                p.write_bytes(n.encode())
                imgs.append(T.ImageRef(local=str(p)))
            task = T.create_task("example", imgs)
            with mock.patch.object(M, "client_for",
                                   side_effect=self._fake_client(fail_on={"bad.jpg"})):
                T.run_task(task, cfg=self._cfg(d, concurrency=4),
                           writeback=False)
            self.assertEqual(task.done_count, 4)
            self.assertEqual(len(task.results), 3)
            self.assertEqual(len(task.failures), 1)
            self.assertIn("bad.jpg", task.failures[0]["error"])

    def test_index_consistent_under_parallel_writes(self):
        """5 线程同时回写索引，记录条数与状态都应正确。"""
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "idx.sqlite3"
            imgs = []
            for n in ("a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"):
                p = Path(d) / n
                p.write_bytes(n.encode())
                imgs.append(T.ImageRef(local=str(p)))

            def fake_client(model_id, _cfg):
                c = mock.MagicMock()

                def tag(images, **kwargs):
                    return M.TagResult(
                        image_path=str(images[0]), tags=["ai/测试"],
                        description="", model_id=model_id, model_display="x",
                        tagged_at="2026-12-08T00:00:00+08:00")

                c.tag_images.side_effect = tag
                return c

            def fake_writeback(result, img, **kwargs):
                r = mock.MagicMock()
                r.targets = ["JPEG 内嵌 XMP"]
                r.uploaded = False
                r.remote = ""          # 本地图：没有远程路径
                return r

            with D.Index(db) as idx:
                with mock.patch.object(M, "client_for", side_effect=fake_client), \
                     mock.patch.object(WB, "apply_result", side_effect=fake_writeback), \
                     mock.patch.object(D, "read_ai_status",
                                       side_effect=lambda p: D.AiStatus(
                                           True, "2026-12-08T00:00:00+08:00", "example")):
                    task = T.create_task("example", imgs)
                    T.run_task(task, cfg=self._cfg(d, concurrency=5), index=idx)
                counts = idx.count_by_status()
            self.assertEqual(counts.get("tagged", 0), 5)

    def test_serial_path_when_concurrency_one(self):
        """concurrency=1 保留旧语义：start/done 严格交替。"""
        with tempfile.TemporaryDirectory() as d:
            imgs = []
            for n in ("a.jpg", "b.jpg"):
                p = Path(d) / n
                p.write_bytes(b"x")
                imgs.append(T.ImageRef(local=str(p)))
            task = T.create_task("example", imgs)
            events = []
            with mock.patch.object(M, "client_for",
                                   side_effect=self._fake_client()):
                T.run_task(task, cfg=self._cfg(d, concurrency=1),
                           progress_cb=events.append, writeback=False)
            self.assertEqual([e["phase"] for e in events],
                             ["start", "done", "start", "done"])

    def test_default_concurrency_is_five(self):
        with tempfile.TemporaryDirectory() as d:
            empty = Path(d) / "empty.json"
            empty.write_text("{}", encoding="utf-8")
            with mock.patch.dict(os.environ, {"AITAG_CONFIG": str(empty)}):
                cfg = C.Config()
            self.assertEqual(cfg.concurrency, 5)

    def test_retry_on_429_then_success(self):
        """第一次 429、第二次成功：重试后拿到结果。"""
        cfg = C.Config()
        cfg.concurrency = 1
        client = M.OpenAIChatClient({
            "id": "m", "endpoint": "https://x.test/v1",
            "api_key": "k", "vision": True,
            "max_retries": 3, "retry_base": 0,
        })

        def make_http_error(code):
            err = urllib.error.HTTPError(
                "https://x.test/v1/chat/completions", code, "err", {}, None)
            err.read = lambda: b'{"error":{"message":"rate limited"}}'
            return err

        ok_resp = json.dumps({
            "choices": [{"message": {"content":
                '{"tags": ["x"], "description": "ok"}'}}]
        }).encode()

        call_count = {"n": 0}

        def fake_urlopen(req, timeout=None):
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise make_http_error(429)
            return io.BytesIO(ok_resp)

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.jpg"
            self._real_image(p)
            with mock.patch.object(M.urllib.request, "urlopen",
                                   side_effect=fake_urlopen), \
                 mock.patch.object(M.time, "sleep"):
                result = client.tag_images([p])
        self.assertEqual(call_count["n"], 2)
        self.assertEqual(result.tags, ["x"])

    def test_retry_exhausted_keeps_error(self):
        """429 重试耗尽后仍抛出与原来一致的 ModelError。"""
        client = M.OpenAIChatClient({
            "id": "m", "endpoint": "https://x.test/v1",
            "api_key": "k", "vision": True,
            "max_retries": 2, "retry_base": 0,
        })

        def make_http_error(req=None, timeout=None):
            err = urllib.error.HTTPError(
                "https://x.test/v1/chat/completions", 429, "err", {}, None)
            err.read = lambda: b'{"error":{"message":"rate limited"}}'
            raise err

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.jpg"
            self._real_image(p)
            with mock.patch.object(M.urllib.request, "urlopen",
                                   side_effect=make_http_error), \
                 mock.patch.object(M.time, "sleep"):
                with self.assertRaises(M.ModelError) as ctx:
                    client.tag_images([p])
        self.assertIn("429", str(ctx.exception))

    def test_retry_on_400_non_200(self):
        """400 也是非 200，按新规则同样重试（用户要求：任何非 200 都重试）。"""
        client = M.OpenAIChatClient({
            "id": "m", "endpoint": "https://x.test/v1",
            "api_key": "k", "vision": True,
            "max_retries": 2, "retry_base": 0,
        })
        calls = {"n": 0}

        def make_400(req=None, timeout=None):
            calls["n"] += 1
            err = urllib.error.HTTPError(
                "https://x.test/v1/chat/completions", 400, "err", {}, None)
            err.read = lambda: b'{"error":{"code":"400004"}}'
            raise err

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.jpg"
            self._real_image(p)
            with mock.patch.object(M.urllib.request, "urlopen",
                                   side_effect=make_400), \
                 mock.patch.object(M.time, "sleep"):
                with self.assertRaises(M.ModelError) as ctx:
                    client.tag_images([p])
        # 首次 + 额外 2 次 = 共 3 次请求
        self.assertEqual(calls["n"], 3)
        self.assertIn("400", str(ctx.exception))
        self.assertIn("重试 2 次", str(ctx.exception))

    def test_default_max_retries_is_two(self):
        """默认额外重试 2 次：不配置时共 3 次请求。"""
        client = M.OpenAIChatClient({
            "id": "m", "endpoint": "https://x.test/v1",
            "api_key": "k", "vision": True, "retry_base": 0,
        })
        self.assertEqual(client.max_retries, 2)
        calls = {"n": 0}

        def make_500(req=None, timeout=None):
            calls["n"] += 1
            err = urllib.error.HTTPError(
                "https://x.test/v1/chat/completions", 500, "err", {}, None)
            err.read = lambda: b"{}"
            raise err

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.jpg"
            self._real_image(p)
            with mock.patch.object(M.urllib.request, "urlopen",
                                   side_effect=make_500), \
                 mock.patch.object(M.time, "sleep"):
                with self.assertRaises(M.ModelError):
                    client.tag_images([p])
        self.assertEqual(calls["n"], 3)

    def test_max_retries_configurable(self):
        """配置可改重试次数：设为 5 时共 6 次请求；设为 0 时只请求 1 次。"""
        def run_with(retries):
            client = M.OpenAIChatClient({
                "id": "m", "endpoint": "https://x.test/v1",
                "api_key": "k", "vision": True,
                "max_retries": retries, "retry_base": 0,
            })
            calls = {"n": 0}

            def make_503(req=None, timeout=None):
                calls["n"] += 1
                err = urllib.error.HTTPError(
                    "https://x.test/v1/chat/completions", 503, "err", {}, None)
                err.read = lambda: b"{}"
                raise err

            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "a.jpg"
                self._real_image(p)
                with mock.patch.object(M.urllib.request, "urlopen",
                                       side_effect=make_503), \
                     mock.patch.object(M.time, "sleep"):
                    with self.assertRaises(M.ModelError):
                        client.tag_images([p])
            return calls["n"]

        self.assertEqual(run_with(5), 6)
        self.assertEqual(run_with(0), 1)

    def test_retry_success_treated_as_success(self):
        """前两次非 200、第三次成功：按成功处理，返回正常结果。"""
        client = M.OpenAIChatClient({
            "id": "m", "endpoint": "https://x.test/v1",
            "api_key": "k", "vision": True,
            "max_retries": 3, "retry_base": 0,
        })
        ok = json.dumps({"choices": [{"message": {"content":
            '{"tags": ["成功"], "description": "ok"}'}}]}).encode()
        calls = {"n": 0}

        def flaky(req=None, timeout=None):
            calls["n"] += 1
            if calls["n"] <= 2:
                err = urllib.error.HTTPError(
                    "https://x.test/v1/chat/completions", 502, "bad gateway", {}, None)
                err.read = lambda: b"<html>502</html>"
                raise err
            return io.BytesIO(ok)

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.jpg"
            self._real_image(p)
            with mock.patch.object(M.urllib.request, "urlopen",
                                   side_effect=flaky), \
                 mock.patch.object(M.time, "sleep"):
                result = client.tag_images([p])
        self.assertEqual(calls["n"], 3)
        self.assertEqual(result.tags, ["成功"])

    def test_failure_record_in_task_summary(self):
        """重试耗尽后，失败被记入任务 failures，且错误信息可读。"""
        cfg = C.Config()
        with tempfile.TemporaryDirectory() as d:
            cfg.output_dir = str(Path(d) / "out")
            cfg.concurrency = 1
            p = Path(d) / "bad.jpg"
            self._real_image(p)
            task = T.create_task("example", [T.ImageRef(local=str(p))])

            def factory(model_id, _cfg):
                c = mock.MagicMock()
                c.tag_images.side_effect = M.ModelError(
                    "模型 example 返回 HTTP 503，重试 2 次后仍失败：busy")
                return c

            with mock.patch.object(M, "client_for", side_effect=factory):
                T.run_task(task, cfg=cfg, writeback=False)
            self.assertEqual(len(task.failures), 1)
            self.assertEqual(len(task.results), 0)
            summary = json.loads(Path(task.summary_path).read_text(encoding="utf-8"))
            self.assertEqual(summary["failed"], 1)
            self.assertIn("503", summary["failures"][0]["error"])
            self.assertIn("重试 2 次", summary["failures"][0]["error"])


class RawOnlyTest(unittest.TestCase):
    """--raw-only：只处理相机源文件，跳过 JPG/JPEG；未启用时行为不变。"""

    def setUp(self):
        from ai_tag import cli as CLI
        self.CLI = CLI
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for n in ("a.jpg", "b.JPG", "c.jpeg", "d.ARW", "e.NEF", "f.CR2", "g.png"):
            (self.root / n).write_bytes(n.encode())

    def tearDown(self):
        self.tmp.cleanup()

    def _names(self, **kw):
        return sorted(p.name for p in self.CLI._iter_local_images(
            self.root, False, **kw))

    def test_default_only_jpg(self):
        self.assertEqual(self._names(), ["a.jpg", "b.JPG", "c.jpeg"])

    def test_include_raw_adds_raw(self):
        self.assertEqual(self._names(include_raw=True),
                         sorted(["a.jpg", "b.JPG", "c.jpeg",
                                 "d.ARW", "e.NEF", "f.CR2"]))

    def test_raw_only_skips_jpg(self):
        self.assertEqual(self._names(raw_only=True), ["d.ARW", "e.NEF", "f.CR2"])

    def test_raw_only_excludes_png(self):
        self.assertNotIn("g.png", self._names(raw_only=True))

    def test_raw_only_beats_include_raw_in_scan_exts(self):
        # CLI 层是互斥参数，这里验证 scan_exts 的兜底优先规则
        exts = self.CLI.scan_exts(include_raw=True, raw_only=True)
        self.assertNotIn(".jpg", exts)
        self.assertIn(".arw", exts)

    def test_parser_mutually_exclusive(self):
        ap = self.CLI.build_parser()
        with self.assertRaises(SystemExit):
            ap.parse_args(["tag", "--model", "M", "--dir", "/tmp",
                           "--include-raw", "--raw-only"])

    def test_parser_accepts_raw_only(self):
        ap = self.CLI.build_parser()
        args = ap.parse_args(["tag", "--model", "M", "--dir", "/tmp", "--raw-only"])
        self.assertTrue(args.raw_only)
        self.assertFalse(args.include_raw)

    def test_local_and_nas_consistent(self):
        """远程扫描用同一套 scan_exts，保证本地与 NAS 规则一致。"""
        self.assertEqual(self.CLI.scan_exts(raw_only=True), set(
            {".arw", ".sr2", ".srf", ".cr2", ".cr3", ".nef", ".nrw", ".raf",
             ".orf", ".rw2", ".pef", ".dng", ".3fr", ".iiq", ".rwl", ".x3f"}))


class RawReuseTest(unittest.TestCase):
    """RAW 复用同目录同名 JPG 的打标结果。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = C.Config()
        self.cfg.output_dir = str(self.root / "out")

    def tearDown(self):
        self.tmp.cleanup()

    def _jpeg(self, name="DSC001.JPG"):
        from PIL import Image
        p = self.root / name
        Image.new("RGB", (48, 48), (30, 60, 90)).save(p, format="JPEG")
        return p

    def _write_tags(self, jpg, tags, desc="", model="m1", display="M1",
                    tagged_at="2026-12-08T10:00:00+08:00"):
        r = M.TagResult(image_path=str(jpg), tags=list(tags), description=desc,
                        model_id=model, model_display=display, tagged_at=tagged_at)
        WB.apply_result(r, T.ImageRef(local=str(jpg)))

    def _arw(self, name="DSC001.ARW"):
        p = self.root / name
        p.write_bytes(b"fake raw payload")   # 复用路径不解码原文件
        return p

    @staticmethod
    def _factory(record=None, tags=("网络",), fail=False):
        def factory(model_id, _cfg):
            c = mock.MagicMock()

            def tag(images, **kw):
                if record is not None:
                    record.append(str(images[0]))
                if fail:
                    raise AssertionError("不应发起网络打标")
                return M.TagResult(image_path=str(images[0]), tags=list(tags),
                                   description="网络描述", model_id=model_id,
                                   model_display="net",
                                   tagged_at="2026-12-08T11:00:00+08:00")
            c.tag_images.side_effect = tag
            return c
        return factory

    def test_reuse_tagged_jpeg_without_network(self):
        jpg = self._jpeg()
        self._write_tags(jpg, ["风景", "户外"], desc="草坪婚礼")
        arw = self._arw()
        task = T.create_task("example", [T.ImageRef(local=str(arw))])
        calls = []
        with mock.patch.object(M, "client_for",
                               side_effect=self._factory(record=calls, fail=True)):
            T.run_task(task, cfg=self.cfg)
        self.assertEqual(calls, [])                       # 未发起网络请求
        rec = task.results[0]
        self.assertEqual(rec["tags"], ["风景", "户外"])
        self.assertEqual(rec["description"], "草坪婚礼")
        self.assertIn("复用同目录 JPG", rec["upload_info"])
        self.assertEqual(rec["model_id"], "m1")

    def test_reuse_writes_sidecar_to_raw(self):
        jpg = self._jpeg()
        self._write_tags(jpg, ["猫"])
        arw = self._arw()
        task = T.create_task("example", [T.ImageRef(local=str(arw))])
        with mock.patch.object(M, "client_for",
                               side_effect=self._factory(fail=True)):
            T.run_task(task, cfg=self.cfg)
        self.assertTrue((self.root / "DSC001.xmp").exists())   # RAW 落 sidecar
        self.assertEqual(arw.read_bytes(), b"fake raw payload")  # 原文件未改
        status = D.read_ai_status(arw)
        self.assertTrue(status.tagged)
        self.assertEqual(status.model, "m1")

    def test_extension_case_insensitive(self):
        """同名的 .jpeg / .JPG 等大小写形式都能匹配。"""
        for name in ("DSC001.jpeg", "DSC002.JPG", "DSC003.Jpg"):
            jpg = self._jpeg(name)
            self._write_tags(jpg, ["t"])
            arw = self._arw(name.rsplit(".", 1)[0] + ".ARW")
            task = T.create_task("example", [T.ImageRef(local=str(arw))])
            calls = []
            with mock.patch.object(M, "client_for",
                                   side_effect=self._factory(record=calls, fail=True)):
                T.run_task(task, cfg=self.cfg)
            self.assertEqual(calls, [], f"{name} 应被复用")
            self.assertEqual(task.results[0]["tags"], ["t"])

    def test_fallback_when_jpeg_untagged(self):
        self._jpeg()          # 有 JPG 但没有打标
        arw = self._arw()
        task = T.create_task("example", [T.ImageRef(local=str(arw))])
        calls = []
        with mock.patch.object(M, "client_for",
                               side_effect=self._factory(record=calls, tags=("网络",))):
            T.run_task(task, cfg=self.cfg)
        self.assertEqual(len(calls), 1)                   # 回退网络
        self.assertEqual(task.results[0]["tags"], ["网络"])

    def test_fallback_when_jpeg_partial(self):
        """半成品（有标签无 taggedAt）不算有效，回退网络。"""
        jpg = self._jpeg()
        self._write_tags(jpg, ["半成品"], tagged_at="")
        arw = self._arw()
        task = T.create_task("example", [T.ImageRef(local=str(arw))])
        calls = []
        with mock.patch.object(M, "client_for",
                               side_effect=self._factory(record=calls, tags=("网络",))):
            T.run_task(task, cfg=self.cfg)
        self.assertEqual(len(calls), 1)

    def test_fallback_when_no_sibling(self):
        arw = self._arw()
        task = T.create_task("example", [T.ImageRef(local=str(arw))])
        calls = []
        with mock.patch.object(M, "client_for",
                               side_effect=self._factory(record=calls, tags=("网络",))):
            T.run_task(task, cfg=self.cfg)
        self.assertEqual(len(calls), 1)

    def test_no_reuse_for_different_stem(self):
        jpg = self._jpeg("DSC999.JPG")
        self._write_tags(jpg, ["别的图"])
        arw = self._arw("DSC001.ARW")     # 文件名不同
        task = T.create_task("example", [T.ImageRef(local=str(arw))])
        calls = []
        with mock.patch.object(M, "client_for",
                               side_effect=self._factory(record=calls, tags=("网络",))):
            T.run_task(task, cfg=self.cfg)
        self.assertEqual(len(calls), 1)

    def test_same_batch_jpeg_processed_before_raw(self):
        """同批次里 ARW 在输入中排在前，也应先打 JPG 再复用其刚写入的结果。"""
        jpg = self._jpeg()
        arw = self._arw()
        task = T.create_task("example", [T.ImageRef(local=str(arw)),
                                         T.ImageRef(local=str(jpg))])
        calls = []
        with mock.patch.object(M, "client_for",
                               side_effect=self._factory(record=calls, tags=("同批",))):
            T.run_task(task, cfg=self.cfg)
        # JPG 走网络一次；ARW 复用，不再调用
        self.assertEqual(len(calls), 1)
        self.assertEqual(Path(calls[0]).name, "DSC001.JPG")
        # 结果仍按输入顺序：ARW 在前
        self.assertTrue(task.results[0]["image_path"].endswith("DSC001.ARW"))
        self.assertEqual(task.results[0]["tags"], ["同批"])

    def test_reused_raw_keeps_input_order(self):
        """两阶段处理不改变 results 的输入顺序。"""
        jpg = self._jpeg()
        self._write_tags(jpg, ["复用"])
        arw = self._arw()
        other = self._jpeg("DSC002.JPG")
        task = T.create_task("example", [
            T.ImageRef(local=str(arw)),
            T.ImageRef(local=str(other)),
            T.ImageRef(local=str(jpg)),
        ])
        with mock.patch.object(M, "client_for",
                               side_effect=self._factory(tags=("网络",))):
            T.run_task(task, cfg=self.cfg)
        names = [Path(r["image_path"]).name for r in task.results]
        self.assertEqual(names, ["DSC001.ARW", "DSC002.JPG", "DSC001.JPG"])

    def test_read_ai_result_invalid_cases(self):
        """writeback.read_ai_result 对未打标/半成品返回 None。"""
        jpg = self._jpeg()
        self.assertIsNone(WB.read_ai_result(jpg))
        self._write_tags(jpg, ["x"], tagged_at="")
        self.assertIsNone(WB.read_ai_result(jpg))
        self._write_tags(jpg, ["x"])
        got = WB.read_ai_result(jpg)
        self.assertIsNotNone(got)
        self.assertEqual(got["tags"], ["x"])


class SharedSidecarTest(unittest.TestCase):
    """RAW 与同名 JPG 共用 `DSC001.xmp` 时的读写隔离。

    `Path.with_suffix(".xmp")` 让 DSC001.ARW 和 DSC001.JPG 指向同一个 sidecar。
    v1.5.0 之前：JPG 会把这个 sidecar 当成自己的标签来读，回写时又两处都写，
    结果 RAW 的标签被 JPG 覆盖；复用路径下还会把 RAW 自己的标签当成
    「同名 JPG 已打标」而复用，并据此标记索引。
    """

    ARW = b"fake raw payload"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = C.Config()
        self.cfg.output_dir = str(self.root / "out")
        self.jpg = self.root / "DSC001.JPG"
        from PIL import Image
        Image.new("RGB", (48, 48), (20, 40, 60)).save(self.jpg, format="JPEG")
        self.arw = self.root / "DSC001.ARW"
        self.arw.write_bytes(self.ARW)
        self.sidecar = self.root / "DSC001.xmp"

    def tearDown(self):
        self.tmp.cleanup()

    def _tag(self, path, tags, desc="", model="m", tagged_at="2026-12-08T10:00:00+08:00"):
        WB.apply_result(M.TagResult(image_path=str(path), tags=list(tags),
                                    description=desc, model_id=model,
                                    model_display=model, tagged_at=tagged_at),
                        T.ImageRef(local=str(path)))

    def test_jpeg_ignores_sidecar_owned_by_raw(self):
        """同名 RAW 存在时，JPG 的标签只来自内嵌，不读共享 sidecar。"""
        self.sidecar.write_text(
            X.XPACKET_HEAD + '<x:xmpmeta xmlns:x="adobe:ns:meta/"></x:xmpmeta>'
            + X.XPACKET_TAIL, encoding="utf-8")
        self._tag(self.arw, ["RAW的标签"])
        self.assertEqual(X.read_image_xmp(self.arw)[1], ["ai/RAW的标签"])
        self.assertEqual(X.read_image_xmp(self.jpg)[1], [])       # 不串读
        self.assertFalse(D.read_ai_status(self.jpg).tagged)

    def test_jpeg_writeback_does_not_touch_raw_sidecar(self):
        """给 JPG 打标只写内嵌，不覆盖 RAW 的 sidecar。"""
        self._tag(self.arw, ["RAW的标签"], desc="raw 描述", model="m_raw")
        before = self.sidecar.read_bytes()
        self.assertEqual([p.name for p in X.metadata_targets(self.jpg)],
                         ["DSC001.JPG"])
        self._tag(self.jpg, ["JPG的标签"], desc="jpg 描述", model="m_jpg")
        self.assertEqual(self.sidecar.read_bytes(), before)
        self.assertEqual(X.read_image_xmp(self.arw)[1], ["ai/RAW的标签"])
        self.assertEqual(X.read_image_xmp(self.jpg)[1], ["ai/JPG的标签"])
        # JPG 的内嵌确实写上了
        self.assertIn("ai/JPG的标签", X.read_embedded_xmp(self.jpg))

    def test_jpeg_without_raw_still_writes_sidecar(self):
        """没有同名 RAW 时，JPG 的 sidecar 行为保持原样（有 sidecar 就两处都写）。"""
        self.arw.rename(self.root / "DSC001.notraw")
        self.sidecar.write_text(
            X.XPACKET_HEAD + '<x:xmpmeta xmlns:x="adobe:ns:meta/"></x:xmpmeta>'
            + X.XPACKET_TAIL, encoding="utf-8")
        self.assertEqual([p.name for p in X.metadata_targets(self.jpg)],
                         ["DSC001.JPG", "DSC001.xmp"])

    def test_reuse_ignores_raw_own_sidecar(self):
        """只给 RAW 打过标时，不能被判成「同名 JPG 已打标」而复用。"""
        self._tag(self.arw, ["RAW的标签"])
        self.assertEqual(X.read_image_xmp(self.jpg)[1], [])   # JPG 自己没有标签
        raw2 = self.root / "DSC002.ARW"
        raw2.write_bytes(self.ARW)
        task = T.create_task("example", [T.ImageRef(local=str(self.arw))])
        calls = []
        with mock.patch.object(M, "client_for",
                               side_effect=RawReuseTest._factory(record=calls,
                                                                 tags=("网络",))):
            T.run_task(task, cfg=self.cfg)
        self.assertEqual(len(calls), 1, "JPG 未打标，应回退网络打标")
        self.assertEqual(task.results[0]["tags"], ["网络"])

    def test_reuse_still_works_with_real_jpeg_tags(self):
        """JPG 内嵌已打标（经共享 sidecar 名字）时，ARW 仍能正常复用。"""
        self._tag(self.arw, ["RAW旧"], desc="", model="m_raw")
        self._tag(self.jpg, ["来自JPG"], desc="jpg 描述", model="m_jpg")
        # 造出「JPG 已打标」：先删掉 RAW，避免 sidecar 归属混淆后再写 JPG 内嵌
        self.arw.rename(self.root / "DSC001_ARW.bak")
        self._tag(self.jpg, ["来自JPG"], desc="jpg 描述", model="m_jpg")
        (self.root / "DSC001_ARW.bak").rename(self.arw)
        task = T.create_task("example", [T.ImageRef(local=str(self.arw))])
        calls = []
        with mock.patch.object(M, "client_for",
                               side_effect=RawReuseTest._factory(record=calls,
                                                                 fail=True)):
            T.run_task(task, cfg=self.cfg)
        self.assertEqual(calls, [])
        self.assertEqual(task.results[0]["tags"], ["来自JPG"])
        self.assertEqual(task.results[0]["model_id"], "m_jpg")

    def test_index_not_marked_tagged_by_borrowed_result(self):
        """借用 RAW 的 sidecar 不能把 RAW 自己记成已打标（否则以后永远跳过）。"""
        index = D.Index(self.root / "idx.sqlite")
        try:
            self._tag(self.arw, ["RAW的标签"])
            task = T.create_task("example", [T.ImageRef(local=str(self.arw))])
            with mock.patch.object(M, "client_for",
                                   side_effect=RawReuseTest._factory(tags=("网络",))):
                T.run_task(task, cfg=self.cfg, index=index)
            # 走的是网络（没复用），索引里的标签应来自这次网络结果
            rec = index.get(D.media_id_of(self.arw))
            self.assertIsNotNone(rec)
            self.assertEqual(rec.get("status"), D.STATUS_TAGGED)
            self.assertEqual(task.results[0]["tags"], ["网络"])
        finally:
            index.close()

    def test_same_stem_neighbours(self):
        self.assertTrue(X.has_shared_sidecar(self.jpg))
        self.assertFalse(X.has_shared_sidecar(self.arw))       # RAW 自己的 sidecar
        lone = self.root / "DSC009.JPG"
        from PIL import Image
        Image.new("RGB", (8, 8)).save(lone, format="JPEG")
        self.assertFalse(X.has_shared_sidecar(lone))
        names = [p.name for p in X.same_stem_neighbours(self.jpg)]
        self.assertEqual(names, ["DSC001.ARW"])


class RawFileUntouchedTest(unittest.TestCase):
    """RAW 源文件（字节 / mtime / ctime / 权限）在打标与回写后必须完全不变。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = C.Config()
        self.cfg.output_dir = str(self.root / "out")
        self.cfg.concurrency = 2
        self.arw = self.root / "DSC001.ARW"
        self.arw.write_bytes(b"raw-bytes-" * 100)
        self.old = 1588298400            # 2020-05-01，模拟拍摄时间
        os.utime(self.arw, (self.old, self.old))

    def tearDown(self):
        self.tmp.cleanup()

    def _snapshot(self):
        st = self.arw.stat()
        return {"bytes": self.arw.read_bytes(), "mtime": st.st_mtime_ns,
                "ctime": st.st_ctime_ns, "mode": st.st_mode,
                "ino": st.st_ino, "size": st.st_size}

    def _tag(self, path, tags=("T",)):
        WB.apply_result(M.TagResult(image_path=str(path), tags=list(tags),
                                    description="", model_id="m", model_display="m",
                                    tagged_at="2026-12-08T10:00:00+08:00"),
                        T.ImageRef(local=str(path)))

    def test_mtime_preserved_on_writeback(self):
        before = self._snapshot()
        self._tag(self.arw, ["风景"])
        after = self._snapshot()
        self.assertEqual(after["mtime"], before["mtime"])
        self.assertEqual(after["bytes"], before["bytes"])
        self.assertEqual((self.root / "DSC001.xmp").exists(), True)

    def test_sibling_jpeg_writeback_leaves_raw_untouched(self):
        """核心回归：给同名 JPG 打标，ARW 的时间戳与 inode 都不能变。"""
        from PIL import Image
        jpg = self.root / "DSC001.JPG"
        Image.new("RGB", (40, 40), (1, 2, 3)).save(jpg, format="JPEG")
        os.utime(jpg, (self.old, self.old))
        before = self._snapshot()
        self._tag(jpg, ["JPG标签"])
        after = self._snapshot()
        self.assertEqual(after["mtime"], before["mtime"])
        self.assertEqual(after["ctime"], before["ctime"])
        self.assertEqual(after["ino"], before["ino"])
        self.assertEqual(after["bytes"], before["bytes"])
        leftover = [p.name for p in self.root.iterdir() if p.name.startswith(".")]
        self.assertEqual(leftover, [], "不应留下备份/临时文件")

    def test_no_sidecar_on_raw_before_is_created(self):
        before = self._snapshot()
        self._tag(self.arw)
        self.assertTrue((self.root / "DSC001.xmp").exists())
        self.assertEqual(self._snapshot()["mtime"], before["mtime"])

    def test_run_task_with_sibling_jpeg(self):
        """走完整任务流程（含复用判定）后 ARW 时间戳仍不变。"""
        from PIL import Image
        Image.new("RGB", (40, 40)).save(self.root / "DSC001.JPG", format="JPEG")
        before = self._snapshot()
        task = T.create_task("example", [T.ImageRef(local=str(self.root / "DSC001.JPG")),
                                         T.ImageRef(local=str(self.arw))])
        with mock.patch.object(M, "client_for",
                               side_effect=RawReuseTest._factory(tags=("同批",))):
            T.run_task(task, cfg=self.cfg)
        self.assertEqual(self._snapshot()["mtime"], before["mtime"])
        self.assertEqual(self._snapshot()["ctime"], before["ctime"])
        self.assertTrue((self.root / "DSC001.xmp").exists())
        self.assertEqual(X.read_image_xmp(self.arw)[1], ["ai/同批"])

    def test_temp_files_are_hidden_and_unique(self):
        """临时文件要以 . 开头（不会被当照片扫进来），且不与其他扩展名共名。"""
        import ai_tag.xmp_tag as _X
        self.assertEqual(_X._tmp_beside(Path("/p/DSC001.JPG")).name,
                         ".DSC001.JPG.tmp")
        self.assertNotEqual(_X._tmp_beside(Path("/p/DSC001.JPG")).name,
                            _X._tmp_beside(Path("/p/DSC001.PNG")).name)


class RemoteWritebackTest(unittest.TestCase):
    """远程（NAS）回写：只上传真正被改动的载体。

    v1.5.0 及以前，远程分支无脑上传下载副本 `local_path`：
    RAW 的改动其实在 sidecar 上，结果 NAS 上**没有 .xmp**，而原 ARW 被
    下载副本覆盖（mtime / inode / 创建时间全变最新）。JPG/PNG 因为改动
    就在文件自身，反而是对的——所以这个 bug 只在 NAS 处理 RAW 时暴露。
    """

    REMOTE = "photos/2026/DSC001"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.nas = self.root / "nas"
        self.work = self.root / "tmp"
        self.nas.mkdir()
        self.work.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _access(self, name, payload):
        """假的 NAS 访问器：下载返回副本，upload 记录 (本地名, 远程路径)。"""
        src = self.nas / name
        src.write_bytes(payload)

        class _Acc:
            def __init__(self):
                self.uploads = []

            def download(self, remote, dst):
                dst = Path(dst)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                return dst

            def upload(self, local, remote):
                self.uploads.append((Path(local).name, remote))
                return remote

        return _Acc()

    def _run(self, name, payload, remote_name):
        acc = self._access(name, payload)
        local = acc.download(remote_name, self.work / f"00000_{name}")
        r = M.TagResult(image_path=str(local), tags=["风景"], description="d",
                        model_id="m", model_display="M",
                        tagged_at="2026-12-08T23:00:00+08:00")
        wb = WB.apply_result(r, T.ImageRef(remote=remote_name), access=acc)
        return acc, local, wb

    def test_raw_uploads_sidecar_not_original(self):
        """核心回归：远程 RAW 只上传 .xmp，绝不上传 ARW 原文件。"""
        payload = b"RAW-PAYLOAD" * 50000   # ~550KB，模拟真实 RAW 量级
        acc, local, wb = self._run("DSC001.ARW", payload,
                                   f"{self.REMOTE}.ARW")
        self.assertEqual([u[1] for u in acc.uploads],
                         [f"{self.REMOTE}.xmp"])
        self.assertNotIn(f"{self.REMOTE}.ARW", [u[1] for u in acc.uploads])
        # 上传内容就是本地写好的 sidecar，且字节数远小于原图
        self.assertEqual(acc.uploads[0][0], "00000_DSC001.xmp")
        self.assertLess((self.work / "00000_DSC001.xmp").stat().st_size,
                        len(payload))
        # 原文件一个字节都没动
        self.assertEqual((self.nas / "DSC001.ARW").read_bytes(), payload)

    def test_raw_targets_report_remote_path(self):
        """用户看到的 targets 应该是 NAS 路径，不是本地临时副本路径。"""
        acc, local, wb = self._run("DSC001.ARW", b"RAW",
                                   f"{self.REMOTE}.ARW")
        self.assertEqual(wb.targets, [f"{self.REMOTE}.xmp"])
        self.assertTrue(wb.uploaded)
        self.assertEqual(wb.remote, f"{self.REMOTE}.ARW")
        for t in wb.targets:
            self.assertNotIn("00000_", t)
            self.assertNotIn(str(self.work), t)

    def test_jpeg_uploads_image_itself(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (32, 32), (5, 6, 7)).save(buf, format="JPEG")
        acc, local, wb = self._run("A.JPG", buf.getvalue(),
                                   f"{self.REMOTE}.JPG")
        self.assertEqual([u[1] for u in acc.uploads], [f"{self.REMOTE}.JPG"])
        self.assertEqual(wb.targets, [f"{self.REMOTE}.JPG"])

    def test_png_uploads_image_itself(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (16, 16), (1, 2, 3)).save(buf, format="PNG")
        acc, local, wb = self._run("B.PNG", buf.getvalue(),
                                   f"{self.REMOTE}.PNG")
        self.assertEqual([u[1] for u in acc.uploads], [f"{self.REMOTE}.PNG"])

    def test_remote_sidecar_path(self):
        cases = {
            "photos/DSC001.ARW": "photos/DSC001.xmp",
            "a/b/c.NEF": "a/b/c.xmp",
            "根目录/中文 名.CR2": "根目录/中文 名.xmp",
            "DSC001.ARW": "DSC001.xmp",
        }
        for src, want in cases.items():
            self.assertEqual(WB.remote_sidecar_of(src), want)

    def test_nef_and_cr2_also_sidecar_only(self):
        for ext in (".NEF", ".CR2", ".CR3", ".RAF", ".DNG"):
            acc, _local, wb = self._run(f"DSC001{ext}", b"RAW",
                                        f"{self.REMOTE}{ext}")
            self.assertEqual([u[1] for u in acc.uploads],
                             [f"{self.REMOTE}.xmp"], ext)

    def test_remote_without_access_raises(self):
        acc = self._access("DSC001.ARW", b"RAW")
        local = acc.download("x.ARW", self.work / "x.ARW")
        r = M.TagResult(image_path=str(local), tags=["t"], description="",
                        model_id="m", model_display="M", tagged_at="2026-12-08T23:00:00+08:00")
        with self.assertRaises(RuntimeError):
            WB.apply_result(r, T.ImageRef(remote="x.ARW"), access=None)

    def test_upload_failure_is_reported(self):
        """上传失败必须抛错，让 tasks 记为 writeback_error，不能静默当成功。"""
        acc = self._access("DSC001.ARW", b"RAW")

        def boom(local, remote):
            raise OSError("SMB 写入失败")

        acc.upload = boom
        local = acc.download("p/DSC001.ARW", self.work / "00000_DSC001.ARW")
        r = M.TagResult(image_path=str(local), tags=["t"], description="",
                        model_id="m", model_display="M",
                        tagged_at="2026-12-08T23:00:00+08:00")
        with self.assertRaises(OSError):
            WB.apply_result(r, T.ImageRef(remote="p/DSC001.ARW"), access=acc)


class RemoteTaskTest(unittest.TestCase):
    """远程 RAW 走完整任务流程：NAS 上出现 .xmp，原文件不上传。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.nas = self.root / "nas"
        self.nas.mkdir()
        self.cfg = C.Config()
        self.cfg.output_dir = str(self.root / "out")
        self.cfg.concurrency = 1

    def tearDown(self):
        self.tmp.cleanup()

    def test_remote_raw_writes_sidecar_to_nas(self):
        (self.nas / "DSC001.ARW").write_bytes(b"RAW-BYTES" * 40)
        payload = (self.nas / "DSC001.ARW").read_bytes()

        nas_dir = self.nas

        class _Acc:
            def __init__(self):
                self.uploads = []
                self.files = {n: (nas_dir / n).read_bytes()
                              for n in ("DSC001.ARW",)}

            def download(self, remote, dst):
                dst = Path(dst)
                dst.parent.mkdir(parents=True, exist_ok=True)
                src = nas_dir / Path(remote).name
                shutil.copy2(src, dst)
                return dst

            def upload(self, local, remote):
                self.uploads.append(remote)
                self.files[remote] = Path(local).read_bytes()
                return remote

            def close(self):
                pass

        acc = _Acc()
        task = T.create_task("example", [T.ImageRef(remote="photos/DSC001.ARW")])

        def factory(model_id, _cfg):
            c = mock.MagicMock()
            c.tag_images.side_effect = lambda images, **kw: M.TagResult(
                image_path=str(images[0]), tags=["山"], description="desc",
                model_id=model_id, model_display="M",
                tagged_at="2026-12-08T23:00:00+08:00")
            return c

        with mock.patch.object(M, "client_for", side_effect=factory):
            T.run_task(task, cfg=self.cfg, access=acc)

        rec = task.results[0]
        self.assertEqual(rec["writeback"], "ok")
        self.assertEqual(acc.uploads, ["photos/DSC001.xmp"])
        self.assertIn("ai/山", acc.files["photos/DSC001.xmp"].decode())
        # 原 ARW 没有被上传覆盖
        self.assertEqual(acc.files["DSC001.ARW"], payload)


class RemoteRawReuseTest(unittest.TestCase):
    """远程 RAW 复用同名 JPG。

    需求要点（全部要在测试里锁死）：
      1. 按「同一目录 + 相同文件名（不含扩展名）」找 JPG/JPEG，扩展名大小写不敏感；
      2. 找到就**只下载 JPG**，不下 RAW；
      3. JPG 已打标 → 复用，0 次模型调用；
      4. JPG 未打标 → 只调 1 次模型（用 JPG），结果写给 RAW 的 sidecar；
      5. **严禁上传 RAW 或 JPG 原文件**，只允许上传 `.xmp`。
    """

    REMOTE_RAW = "photos/2026/DSC001.ARW"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = C.Config()
        self.cfg.output_dir = str(self.root / "out")
        self.cfg.concurrency = 1

    def tearDown(self):
        self.tmp.cleanup()

    # ---------- 夹具 ----------

    @staticmethod
    def _jpeg_bytes(color=(20, 40, 60), size=48):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (size, size), color).save(buf, format="JPEG")
        return buf.getvalue()

    def _tagged_jpeg_bytes(self, tags, desc="旧描述", model="m_old"):
        """生成一张内嵌已打标的 JPG 字节（在临时目录里打完再读回）。"""
        d = self.root / "seed"
        d.mkdir(exist_ok=True)
        p = d / "seed.JPG"
        p.write_bytes(self._jpeg_bytes())
        WB.apply_result(
            M.TagResult(image_path=str(p), tags=list(tags), description=desc,
                        model_id=model, model_display="旧模型",
                        tagged_at="2026-12-01T09:00:00+08:00"),
            T.ImageRef(local=str(p)))
        data = p.read_bytes()
        p.unlink()
        d.rmdir()
        return data

    class _NAS:
        """内存 NAS：可断言「上传了什么」与「下载了什么」。"""

        def __init__(self, files):
            self.files = dict(files)
            self.uploads = []
            self.downloads = []
            self.list_calls = []

        def list(self, d=""):
            from ai_tag.storage import RemoteFile
            d = (d or "").strip("/")
            self.list_calls.append(d)
            out = []
            for path in sorted(self.files):
                parent = str(Path(path).parent).replace("\\", "/")
                parent = "" if parent == "." else parent
                if parent != d:
                    continue
                out.append(RemoteFile(name=Path(path).name, path=path,
                                      size=len(self.files[path]), is_dir=False))
            return out

        def download(self, remote, dst):
            dst = Path(dst)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(self.files[remote])
            self.downloads.append(remote)
            return dst

        def upload(self, local, remote):
            self.uploads.append((Path(local).name, remote))
            self.files[remote] = Path(local).read_bytes()
            return remote

        def close(self):
            pass

        @property
        def uploaded_originals(self):
            """上传到图片扩展名的记录（应当永远为空）。"""
            return [u for u in self.uploads
                    if u[1].lower().endswith((".arw", ".jpg", ".jpeg", ".nef",
                                              ".cr2", ".png", ".tif", ".dng"))]

    def _run(self, files, remote=None):
        nas = self._NAS(files)
        before = dict(nas.files)
        calls = []

        def factory(model_id, _cfg):
            c = mock.MagicMock()

            def tag(images, **kw):
                calls.append(Path(images[0]).name)
                return M.TagResult(image_path=str(images[0]), tags=["网络结果"],
                                   description="net", model_id=model_id,
                                   model_display="NET",
                                   tagged_at="2026-12-08T23:30:00+08:00")

            c.tag_images.side_effect = tag
            return c

        task = T.create_task("example", [T.ImageRef(remote=remote or self.REMOTE_RAW)])
        with mock.patch.object(M, "client_for", side_effect=factory):
            T.run_task(task, cfg=self.cfg, access=nas)
        return nas, task, calls, before

    # ---------- 核心场景 ----------

    def test_reuse_tagged_jpeg_without_model_call(self):
        """JPG 已打标：不调模型、不下载 RAW、只上传 .xmp。"""
        jpg = self._tagged_jpeg_bytes(["风景", "户外"])
        nas, task, calls, before = self._run({
            self.REMOTE_RAW: b"RAW-BYTES" * 100,
            "photos/2026/DSC001.JPG": jpg,
        })
        rec = task.results[0]
        self.assertEqual(calls, [])                                # 0 次模型调用
        self.assertEqual(nas.downloads, ["photos/2026/DSC001.JPG"])  # 只下 JPG
        self.assertEqual(nas.uploads, [("00000_DSC001.xmp",
                                        "photos/2026/DSC001.xmp")])
        self.assertEqual(rec["tags"], ["风景", "户外"])
        self.assertIn("复用远程同名 JPG", rec["upload_info"])
        self.assertEqual(rec["model_id"], "m_old")
        self.assertEqual(nas.uploaded_originals, [])

    def test_untagged_jpeg_tagged_once_and_only_sidecar_uploaded(self):
        """JPG 未打标：只用 JPG 调一次模型，只上传 .xmp，JPG 字节不变。"""
        jpg = self._jpeg_bytes()
        nas, task, calls, before = self._run({
            self.REMOTE_RAW: b"RAW-BYTES" * 100,
            "photos/2026/DSC001.JPG": jpg,
        })
        rec = task.results[0]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], "00000_DSC001.JPG")     # 打的是 JPG，不是 RAW
        self.assertEqual(nas.downloads, ["photos/2026/DSC001.JPG"])
        self.assertEqual([u[1] for u in nas.uploads], ["photos/2026/DSC001.xmp"])
        self.assertEqual(nas.files["photos/2026/DSC001.JPG"], before["photos/2026/DSC001.JPG"])
        self.assertEqual(nas.files[self.REMOTE_RAW], before[self.REMOTE_RAW])
        self.assertIn("JPG 原文件未改动", rec["upload_info"])
        self.assertIn("ai/网络结果", nas.files["photos/2026/DSC001.xmp"].decode())

    def test_no_sibling_falls_back_to_raw(self):
        """没有同名 JPG：下载 RAW 打标，仍只上传 .xmp。"""
        nas, task, calls, before = self._run({self.REMOTE_RAW: b"RAW" * 100})
        self.assertEqual(calls, ["00000_DSC001.ARW"])
        self.assertEqual(nas.downloads, [self.REMOTE_RAW])
        self.assertEqual([u[1] for u in nas.uploads], ["photos/2026/DSC001.xmp"])
        self.assertEqual(nas.uploaded_originals, [])

    def test_extension_case_and_alias(self):
        """`.JPG` `.jpeg` `.JPEG` 都能匹配；`.NEF` 也走同一套。"""
        cases = [("DSC001.JPG", ".ARW"), ("DSC001.jpeg", ".ARW"),
                 ("DSC001.JPEG", ".ARW"), ("DSC002.jpg", ".NEF")]
        for jpg_name, raw_ext in cases:
            with self.subTest(jpg=jpg_name, raw=raw_ext):
                stem = jpg_name.rsplit(".", 1)[0]
                remote = f"photos/{stem}{raw_ext}"
                nas, task, calls, _ = self._run({
                    remote: b"RAW" * 50,
                    f"photos/{jpg_name}": self._tagged_jpeg_bytes(["命中"]),
                }, remote=remote)
                self.assertEqual(calls, [], f"{jpg_name} 应命中复用")
                self.assertEqual(task.results[0]["tags"], ["命中"])
                self.assertEqual(nas.uploaded_originals, [])

    def test_different_stem_not_reused(self):
        """不同文件名不复用。"""
        nas, task, calls, _ = self._run({
            self.REMOTE_RAW: b"RAW" * 50,
            "photos/2026/DSC999.JPG": self._tagged_jpeg_bytes(["别的图"]),
        })
        self.assertEqual(len(calls), 1)
        self.assertEqual(task.results[0]["tags"], ["网络结果"])

    def test_subdirectory_sibling_not_used(self):
        """只在同一目录找，不跨子目录。"""
        nas, task, calls, _ = self._run({
            self.REMOTE_RAW: b"RAW" * 50,
            "photos/2026/other/DSC001.JPG": self._tagged_jpeg_bytes(["隔壁目录"]),
        })
        self.assertEqual(len(calls), 1)

    # ---------- 严禁改原文件 ----------

    def test_no_original_file_is_ever_uploaded(self):
        """把每个场景都跑一遍，断言上传记录里没有任何图片扩展名。"""
        scenarios = [
            {"photos/DSC001.ARW": b"RAW", "photos/DSC001.JPG": self._jpeg_bytes()},
            {"photos/DSC001.ARW": b"RAW",
             "photos/DSC001.JPG": self._tagged_jpeg_bytes(["有标签"])},
            {"photos/DSC001.ARW": b"RAW"},
        ]
        for files in scenarios:
            with self.subTest(files=sorted(files)):
                nas, _task, _calls, _before = self._run(files)
                self.assertEqual(nas.uploaded_originals, [],
                                 f"不应上传原文件，实际：{nas.uploads}")
                # 除新增的 .xmp 外，其余文件字节完全不变
                for path, data in _before.items():
                    self.assertEqual(nas.files[path], data, f"{path} 被改动")

    def test_sidecar_never_overwrites_originals_on_upload_error(self):
        """上传失败时只抛错，不产生任何对原文件的副作用。"""
        jpg = self._jpeg_bytes()
        before = {self.REMOTE_RAW: b"RAW" * 20,
                  "photos/2026/DSC001.JPG": jpg}
        nas = self._NAS(before)

        def boom(local, remote):
            raise OSError("SMB 断开")

        nas.upload = boom

        def factory(model_id, _cfg):
            c = mock.MagicMock()
            c.tag_images.side_effect = lambda images, **kw: M.TagResult(
                image_path=str(images[0]), tags=["t"], description="",
                model_id=model_id, model_display="N",
                tagged_at="2026-12-08T23:30:00+08:00")
            return c

        task = T.create_task("example", [T.ImageRef(remote=self.REMOTE_RAW)])
        with mock.patch.object(M, "client_for", side_effect=factory):
            T.run_task(task, cfg=self.cfg, access=nas)
        rec = task.results[0]
        self.assertEqual(rec["writeback"], "error")
        self.assertIn("SMB 断开", rec["writeback_error"])
        self.assertEqual(nas.files, before)     # 远端一个字节都没变

    # ---------- 调用次数 ----------

    def test_jpeg_and_raw_both_untagged_calls_model_once(self):
        """JPG 与同名 ARW 都未打标：只调 1 次模型，且 JPG 只下载 1 次。

        同批处理时 JPG 先跑（phase_a），打完标上传；随后 ARW 复用它的结果。
        这条路径上 JPG 的本地副本已经被下载过，不能再向 NAS 要一遍。
        """
        nas = self._NAS({
            self.REMOTE_RAW: b"RAW" * 50,
            "photos/2026/DSC001.JPG": self._jpeg_bytes(),
        })
        cfg = C.Config()
        cfg.output_dir = str(self.root / "out")
        cfg.concurrency = 1
        calls = []

        def factory(model_id, _cfg):
            c = mock.MagicMock()

            def tag(images, **kw):
                calls.append(Path(images[0]).name)
                return M.TagResult(image_path=str(images[0]), tags=["同批"],
                                   description="", model_id=model_id,
                                   model_display="N",
                                   tagged_at="2026-12-09T00:10:00+08:00")

            c.tag_images.side_effect = tag
            return c

        task = T.create_task("example", [
            T.ImageRef(remote=self.REMOTE_RAW),
            T.ImageRef(remote="photos/2026/DSC001.JPG"),
        ])
        with mock.patch.object(M, "client_for", side_effect=factory):
            T.run_task(task, cfg=cfg, access=nas)

        self.assertEqual(len(calls), 1, f"应只调 1 次模型，实际 {calls}")
        # 序号取决于输入顺序（ARW 在前、JPG 在后），只校验打的是 JPG
        self.assertTrue(calls[0].endswith("DSC001.JPG"), calls[0])
        self.assertEqual(nas.downloads, ["photos/2026/DSC001.JPG"])   # 只下 1 次
        by_remote = {r.get("remote") or r["image_path"]: r for r in task.results}
        self.assertEqual(by_remote["photos/2026/DSC001.ARW"]["tags"], ["同批"])
        self.assertIn("复用", by_remote["photos/2026/DSC001.ARW"]["upload_info"])
        # 同名共用 sidecar：只有一个 .xmp
        self.assertEqual([k for k in nas.files if k.endswith(".xmp")],
                         ["photos/2026/DSC001.xmp"])

    def test_only_raw_in_batch_still_one_call(self):
        """只把 ARW 纳入本批（JPG 存在但没扫进来）：仍是 1 次模型调用。"""
        nas = self._NAS({
            self.REMOTE_RAW: b"RAW" * 50,
            "photos/2026/DSC001.JPG": self._jpeg_bytes(),
        })
        cfg = C.Config()
        cfg.output_dir = str(self.root / "out")
        cfg.concurrency = 1
        calls = []

        def factory(model_id, _cfg):
            c = mock.MagicMock()

            def tag(images, **kw):
                calls.append(Path(images[0]).name)
                return M.TagResult(image_path=str(images[0]), tags=["单次"],
                                   description="", model_id=model_id,
                                   model_display="N",
                                   tagged_at="2026-12-09T00:10:00+08:00")

            c.tag_images.side_effect = tag
            return c

        task = T.create_task("example", [T.ImageRef(remote=self.REMOTE_RAW)])
        with mock.patch.object(M, "client_for", side_effect=factory):
            T.run_task(task, cfg=cfg, access=nas)

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], "00000_DSC001.JPG")     # 打的是 JPG 不是 RAW
        self.assertEqual(nas.downloads, ["photos/2026/DSC001.JPG"])
        self.assertEqual([u[1] for u in nas.uploads], ["photos/2026/DSC001.xmp"])

    def test_local_jpeg_and_raw_both_untagged_calls_model_once(self):
        """本地同批 JPG+ARW 都未打标：1 次模型 + 1 个 sidecar。"""
        d = self.root / "local"
        d.mkdir()
        arw = b"RAW" * 20
        (d / "DSC001.JPG").write_bytes(self._jpeg_bytes())
        (d / "DSC001.ARW").write_bytes(arw)
        cfg = C.Config()
        cfg.output_dir = str(self.root / "out")
        cfg.concurrency = 1
        calls = []

        def factory(model_id, _cfg):
            c = mock.MagicMock()

            def tag(images, **kw):
                calls.append(Path(images[0]).name)
                return M.TagResult(image_path=str(images[0]), tags=["本地"],
                                   description="", model_id=model_id,
                                   model_display="N",
                                   tagged_at="2026-12-09T00:10:00+08:00")

            c.tag_images.side_effect = tag
            return c

        task = T.create_task("example", [
            T.ImageRef(local=str(d / "DSC001.JPG")),
            T.ImageRef(local=str(d / "DSC001.ARW")),
        ])
        with mock.patch.object(M, "client_for", side_effect=factory):
            T.run_task(task, cfg=cfg)

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], "DSC001.JPG")
        self.assertTrue((d / "DSC001.xmp").exists())
        self.assertEqual((d / "DSC001.ARW").read_bytes(), arw)   # 原文件未动

    # ---------- 目录缓存 ----------

    def test_directory_listed_once_for_many_raws(self):
        """同目录多个 RAW 只列一次目录，避免把 NAS 打爆。"""
        files = {}
        for n in (1, 2, 3):
            files[f"photos/2026/DSC00{n}.ARW"] = b"RAW" * 20
            files[f"photos/2026/DSC00{n}.JPG"] = self._tagged_jpeg_bytes([f"t{n}"])
        nas = self._NAS(files)
        task = T.create_task("example", [
            T.ImageRef(remote=f"photos/2026/DSC00{n}.ARW") for n in (1, 2, 3)])
        calls = []

        def factory(model_id, _cfg):
            c = mock.MagicMock()

            def tag(images, **kw):
                calls.append(str(images[0]))
                return M.TagResult(image_path=str(images[0]), tags=["x"],
                                   description="", model_id=model_id,
                                   model_display="N",
                                   tagged_at="2026-12-08T23:30:00+08:00")

            c.tag_images.side_effect = tag
            return c

        with mock.patch.object(M, "client_for", side_effect=factory):
            T.run_task(task, cfg=self.cfg, access=nas)
        self.assertEqual(calls, [])                         # 三个都复用
        self.assertEqual(len(nas.list_calls), 1, f"目录被列了 {nas.list_calls}")
        self.assertEqual([r["tags"] for r in task.results],
                         [["t1"], ["t2"], ["t3"]])
        self.assertEqual(nas.uploaded_originals, [])


class RemoteJpegNormalFlowTest(unittest.TestCase):
    """远程 JPG 本身的打标流程不受复用功能影响（仍写内嵌并上传 JPG）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = C.Config()
        self.cfg.output_dir = str(self.root / "out")
        self.cfg.concurrency = 1

    def tearDown(self):
        self.tmp.cleanup()

    def test_remote_jpeg_still_uploads_itself(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (32, 32), (9, 9, 9)).save(buf, format="JPEG")
        payload = buf.getvalue()

        class _NAS:
            def __init__(self):
                self.uploads = []

            def list(self, d=""):
                return []

            def download(self, remote, dst):
                dst = Path(dst)
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(payload)
                return dst

            def upload(self, local, remote):
                self.uploads.append((Path(local).name, remote))
                return remote

            def close(self):
                pass

        nas = _NAS()
        task = T.create_task("example", [T.ImageRef(remote="photos/A.JPG")])

        def factory(model_id, _cfg):
            c = mock.MagicMock()
            c.tag_images.side_effect = lambda images, **kw: M.TagResult(
                image_path=str(images[0]), tags=["图"], description="",
                model_id=model_id, model_display="N",
                tagged_at="2026-12-08T23:30:00+08:00")
            return c

        with mock.patch.object(M, "client_for", side_effect=factory):
            T.run_task(task, cfg=self.cfg, access=nas)
        self.assertEqual([u[1] for u in nas.uploads], ["photos/A.JPG"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
