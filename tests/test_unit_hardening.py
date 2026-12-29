#!/usr/bin/env python
"""后端硬化单元测试（纯 stdlib unittest，不需要启动 Flask 服务）。

覆盖 task-1 审计修复中可脱服务器验证的部分：
  * textio：上传大小上限 413 / 分块哈希 / PDF 页数与图片数量 422 / HTML 白名单清洗
  * jobs：完成任务 TTL、容量上限（淘汰终态、全在跑 503）、未知任务
  * pdf：加密 PDF 判定（pypdf 6.x decrypt("") 返回 NOT_DECRYPTED 且不抛异常）
  * capabilities / whisper_service：模型加载期间 capabilities 与模型名读取不阻塞
  * __init__：跨站 Origin/Referer 写请求 403、同源/无来源放行
  * documents：OCR 超时 504
  * media：截帧按 ffprobe 时长估算超 1200 帧 422
  * documents：/api/doc/formats 的 pandoc 探测结果进程内缓存
  * storage（WP4）：存储统计字段/分类求和、清理白名单与目录穿越防护、
    单文件删除与历史同步、B6 历史文件损坏备份（.history.corrupt-*.json）后重建

用法：
    py -m unittest tests/test_unit_hardening.py -v
    py tests/test_unit_hardening.py
"""

from __future__ import annotations

import itertools
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from toolbox import capabilities, config, jobs, model_manager, ownership, storage, subprocess_utils, textio, whisper_service  # noqa: E402
from toolbox.helpers import ToolError  # noqa: E402


def setUpModule():
    workspace = tempfile.TemporaryDirectory(prefix="toolbox-qa-unit-")
    unittest.addModuleCleanup(workspace.cleanup)
    root = Path(workspace.name)
    output = root / "output"
    history = output / ".history.json"
    for patcher in (
        mock.patch.multiple(
            config, UPLOAD_DIR=root / "uploads", OUTPUT_DIR=output,
            OUTPUT_DIRS={category: output / category for category in config.CATEGORIES},
            HISTORY_FILE=history, LOG_DIR=root / "logs", IS_PACKAGED=False,
        ),
        mock.patch.object(storage, "history_store", storage.HistoryStore(history)),
    ):
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)
    unittest.addModuleCleanup(storage._close_work_dirs)


def fake_upload(data: bytes, content_length=None, filename: str = "sample.txt"):
    """最小 FileStorage 替身：只需要 .stream / .content_length / .filename。"""

    class _Upload:
        def __init__(self) -> None:
            self.stream = io.BytesIO(data)
            self.filename = filename
            if content_length is not None:
                self.content_length = int(content_length)

    return _Upload()


def assert_tool_error(testcase: unittest.TestCase, ctx, *, status: int, code: str):
    error = ctx.exception
    testcase.assertIsInstance(error, ToolError)
    testcase.assertEqual(error.status, status, "状态码应为 %s" % status)
    testcase.assertEqual(error.code, code, "code 应为 %r" % code)
    testcase.assertTrue(
        any("\u4e00" <= ch <= "\u9fff" for ch in error.message),
        "错误文案应为中文：%r" % error.message,
    )
    return error


# ================================================================== textio
class TextioLimitTests(unittest.TestCase):
    def test_read_upload_bytes_within_limit(self):
        raw = b"hello toolbox"
        self.assertEqual(textio.read_upload_bytes(fake_upload(raw), limit=1024), raw)

    def test_declared_content_length_too_large_413(self):
        with self.assertRaises(ToolError) as ctx:
            textio.read_upload_bytes(fake_upload(b"", content_length=999), limit=10)
        assert_tool_error(self, ctx, status=413, code="file_too_large")

    def test_streamed_bytes_too_large_413(self):
        with self.assertRaises(ToolError) as ctx:
            textio.read_upload_bytes(fake_upload(b"x" * 64), limit=16)
        assert_tool_error(self, ctx, status=413, code="file_too_large")

    def test_read_text_file_returns_text_and_encoding(self):
        text, encoding = textio.read_text_file(
            fake_upload("中文内容".encode("utf-8")), limit=1024
        )
        self.assertEqual(text, "中文内容")
        self.assertTrue(encoding)

    def test_chunked_hash_matches_hashlib(self):
        import hashlib

        raw = os.urandom(1024 * 1024 + 123)
        total, digests = textio.chunked_hash(io.BytesIO(raw), ("md5", "sha256"))
        self.assertEqual(total, len(raw))
        self.assertEqual(digests["md5"], hashlib.md5(raw).hexdigest())
        self.assertEqual(digests["sha256"], hashlib.sha256(raw).hexdigest())

    def test_read_error_wrapped_as_500(self):
        class _Broken:
            def __init__(self) -> None:
                self.content_length = 0

            class stream:  # noqa: N801 - 简化替身
                @staticmethod
                def read(_size):
                    raise OSError("disk gone")

        with self.assertRaises(ToolError) as ctx:
            textio.read_upload_bytes(_Broken(), limit=1024)
        assert_tool_error(self, ctx, status=500, code="read_failed")


class TextioCountLimitTests(unittest.TestCase):
    def test_pdf_pages_boundary(self):
        limit = int(config.PDF_PAGE_LIMIT)
        self.assertEqual(textio.ensure_pdf_pages(limit), limit)
        with self.assertRaises(ToolError) as ctx:
            textio.ensure_pdf_pages(limit + 1)
        assert_tool_error(self, ctx, status=422, code="pdf_too_many_pages")

    def test_image_count_boundary(self):
        limit = int(config.PDF_PAGE_LIMIT)
        self.assertEqual(textio.ensure_image_count(limit), limit)
        with self.assertRaises(ToolError) as ctx:
            textio.ensure_image_count(limit + 1)
        assert_tool_error(self, ctx, status=422, code="too_many_images")


class SanitizeHtmlTests(unittest.TestCase):
    def test_script_tag_and_content_removed(self):
        out = textio.sanitize_html("<p>安全</p><script>alert(1)</script>")
        self.assertIn("<p>安全</p>", out)
        self.assertNotIn("<script", out.lower())
        self.assertNotIn("alert(1)", out)

    def test_event_handler_attributes_removed(self):
        out = textio.sanitize_html('<p onclick="alert(1)" onmouseover="x()">文字</p>')
        self.assertNotIn("onclick", out.lower())
        self.assertNotIn("onmouseover", out.lower())
        self.assertIn("文字", out)

    def test_javascript_url_removed(self):
        out = textio.sanitize_html('<a href="javascript:alert(1)">点我</a>')
        self.assertNotIn("javascript:", out.lower())
        self.assertIn("点我", out)

    def test_control_chars_in_scheme_removed(self):
        out = textio.sanitize_html('<a href="java\tscript:alert(1)">x</a>')
        self.assertNotIn("script:", out.lower())

    def test_iframe_content_dropped(self):
        out = textio.sanitize_html("<div>前</div><iframe src='x'>内嵌</iframe><div>后</div>")
        self.assertNotIn("iframe", out.lower())
        self.assertNotIn("内嵌", out)
        self.assertIn("前", out)
        self.assertIn("后", out)

    def test_img_data_url_allowlist(self):
        out = textio.sanitize_html('<img src="data:image/png;base64,AAAA" onerror="x">')
        self.assertIn("data:image/png", out)
        self.assertNotIn("onerror", out.lower())
        bad = textio.sanitize_html('<img src="data:text/html;base64,AAAA">')
        self.assertNotIn("data:text/html", bad.lower())

    def test_table_attrs_kept_handlers_dropped(self):
        out = textio.sanitize_html('<table><tr><td colspan="2" onclick="x">v</td></tr></table>')
        self.assertIn('colspan="2"', out)
        self.assertNotIn("onclick", out.lower())

    def test_unknown_tag_keeps_text(self):
        out = textio.sanitize_html("<custom-tag>保留文字</custom-tag>")
        self.assertNotIn("custom-tag", out)
        self.assertIn("保留文字", out)

    def test_document_mode_keeps_head_style_but_drops_script(self):
        markup = (
            "<!DOCTYPE html><html><head><title>标题</title>"
            "<style>body{color:red}</style><script>alert(1)</script></head>"
            "<body><p>正文</p></body></html>"
        )
        out = textio.sanitize_html(markup, allow_document=True)
        self.assertIn("<title>标题</title>", out)
        self.assertIn("<style>", out)
        self.assertIn("body{color:red}", out)
        self.assertNotIn("<script", out.lower())
        self.assertIn("<p>正文</p>", out)

    def test_preview_mode_drops_style_and_head(self):
        out = textio.sanitize_html("<head><style>x{}</style></head><p>p</p>")
        self.assertNotIn("<style", out.lower())
        self.assertNotIn("<head", out.lower())
        self.assertIn("<p>p</p>", out)

    def test_empty_input(self):
        self.assertEqual(textio.sanitize_html(""), "")
        self.assertEqual(textio.sanitize_html(None), "")


# ================================================================== jobs
class JobsTests(unittest.TestCase):
    def setUp(self):
        jobs.clear()

    def tearDown(self):
        jobs.clear()

    def test_unknown_task_returns_none(self):
        self.assertIsNone(jobs.get("no-such-task"))

    def test_create_and_get_snapshot(self):
        jobs.create("t1", {"status": "processing", "stage": "loading_model"})
        task = jobs.get("t1")
        self.assertIsInstance(task, dict)
        self.assertEqual(task["status"], "processing")
        self.assertGreater(task.get("created_at") or 0, 0)
        self.assertGreater(task.get("updated_at") or 0, 0)
        task["status"] = "mutated"
        self.assertEqual(jobs.get("t1")["status"], "processing", "get 应返回副本")

    def test_update_terminal_sets_finished_at(self):
        jobs.create("t1", {"status": "processing"})
        jobs.update("t1", status="done", result={"x": 1})
        task = jobs.get("t1")
        self.assertEqual(task["status"], "done")
        self.assertGreater(task.get("finished_at") or 0, 0)

    def test_expired_terminal_tasks_purged(self):
        jobs.create("t1", {"status": "processing"})
        old = time.time() - jobs.TASK_TTL_SECONDS - 30
        jobs.update("t1", status="done", finished_at=old)
        self.assertIsNone(jobs.get("t1"), "超过 TTL 的终态任务应被回收")
        self.assertEqual(jobs.count(), 0)

    def test_processing_task_not_purged_by_ttl(self):
        old = time.time() - jobs.TASK_TTL_SECONDS - 30
        jobs.create("t1", {"status": "processing", "created_at": old, "started_at": old})
        self.assertIsNotNone(jobs.get("t1"), "处理中任务不应被 TTL 回收")

    def test_capacity_evicts_oldest_finished(self):
        for index in range(jobs.MAX_TASKS):
            task_id = "done-%d" % index
            jobs.create(task_id, {"status": "done"})
            jobs.update(task_id, status="done", finished_at=time.time() - 100 + index)
        jobs.create("new-task", {"status": "processing"})
        self.assertEqual(jobs.count(), jobs.MAX_TASKS)
        self.assertIsNone(jobs.get("done-0"), "最旧的终态任务应被淘汰")
        self.assertIsNotNone(jobs.get("new-task"))

    def test_capacity_full_with_processing_raises_503(self):
        for index in range(jobs.MAX_TASKS):
            jobs.create("run-%d" % index, {"status": "processing"})
        with self.assertRaises(ToolError) as ctx:
            jobs.create("overflow", {"status": "processing"})
        assert_tool_error(self, ctx, status=503, code="too_many_tasks")
        self.assertEqual(jobs.count(), jobs.MAX_TASKS)


# ================================================================== 失败清理
class ConversionJobTests(unittest.TestCase):
    route = "/api/ffmpeg/convert/jobs"

    def setUp(self):
        from toolbox import create_app

        self.client = create_app().test_client()
        self.sample = ROOT / "tests" / "fixtures" / "sample.mp4"
        if not self.sample.exists() or not capabilities.ffprobe_executable():
            self.skipTest("需要视频夹具和 FFprobe")
        jobs.clear()
        self.addCleanup(jobs.clear)

    def _wait_for(self, path, condition):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            task = self.client.get(path).get_json()["data"]
            if condition(task):
                return task
            if task["status"] in ("done", "error", "cancelled"):
                self.fail(f"意外的转换终态：{task}")
            time.sleep(0.05)
        self.fail(f"等待转换状态超时：{task}")

    def _start(self):
        response = self.client.post(self.route, data={
            "file": (io.BytesIO(self.sample.read_bytes()), "job-sample.mp4"),
            "format": "mp4",
        })
        self.assertEqual(response.status_code, 202, response.get_json())
        return self.route + "/" + response.get_json()["data"]["task_id"]

    def test_cancel_kills_ffmpeg_and_removes_partial_output(self):
        from toolbox.blueprints import convert

        processes = []
        real_popen = subprocess.Popen
        real_progress = convert._run_with_progress

        def spawn(command, *args, **kwargs):
            process = real_popen(command, *args, **kwargs)
            if "-progress" in command:
                processes.append((process, Path(command[-1])))
            return process

        def slower(command, *args):
            return real_progress([
                *command[:2], "-readrate", "0.25", *command[2:-1],
                "-tune", "zerolatency", command[-1],
            ], *args)

        with mock.patch.object(subprocess, "Popen", side_effect=spawn), mock.patch.object(
            convert, "_run_with_progress", side_effect=slower,
        ):
            path = self._start()
            try:
                task = self._wait_for(path, lambda job: 0 < (job["progress"] or 0) < 1)
                self.assertGreater(task["processed_seconds"], 0)
                self.assertIsNone(processes[0][0].poll())
            finally:
                self.client.delete(path)
                self._wait_for(path, lambda job: job["status"] == "cancelled")
        process, partial = processes[0]
        self.assertIsNotNone(process.poll())
        self.assertFalse(partial.exists())
        self.assertFalse((config.OUTPUT_DIRS["conversions"] / partial.name).exists())
        self.assertEqual(storage.storage_summary()["uploads"]["files"], 0)
        self.assertEqual(self.client.delete(path).get_json()["data"]["status"], "cancelled")

    def test_late_cancel_does_not_discard_published_result(self):
        entered, release = threading.Event(), threading.Event()
        original = storage.publish_output

        def publish(category, path):
            entered.set()
            release.wait(10)
            return original(category, path)

        with mock.patch.object(storage, "publish_output", side_effect=publish):
            path = self._start()
            try:
                self.assertTrue(entered.wait(10))
                result = self.client.delete(path).get_json()["data"]
                self.assertEqual(result["status"], "publishing")
            finally:
                release.set()
                self.client.delete(path)
                terminal = self._wait_for(path, lambda job: job["status"] in ("done", "error", "cancelled"))
        self.assertEqual(terminal["status"], "done", terminal)
        self.assertEqual(self.client.delete(path).get_json()["data"]["status"], "done")

    def _start_media(self, endpoint):
        fields = {"file": (io.BytesIO(self.sample.read_bytes()), "media-job.mp4")}
        if endpoint == "burn-subtitles":
            fields["srt"] = (io.BytesIO(b"1\n00:00:00,000 --> 00:00:01,000\nTest\n"), "test.srt")
        response = self.client.post("/api/media/" + endpoint + "/jobs", data=fields)
        self.assertEqual(response.status_code, 202, response.get_json())
        return "/api/media/jobs/" + response.get_json()["data"]["task_id"]

    def test_cancel_gif_and_burn_keep_no_partial_results(self):
        from toolbox import media_tasks

        original_progress = media_tasks.run_with_progress
        original_spawn = subprocess.Popen
        subprocesses = []

        def slowed(command, *args, **kwargs):
            index = command.index("-i")
            return original_progress(
                [*command[:index], "-readrate", "0.25", *command[index:]], *args, **kwargs,
            )

        def spawn(command, *args, **kwargs):
            process = original_spawn(command, *args, **kwargs)
            if "-progress" in command:
                subprocesses.append((process, Path(command[-1])))
            return process

        for endpoint in ("video-to-gif", "burn-subtitles"):
            with self.subTest(endpoint=endpoint):
                subprocesses.clear()
                with mock.patch.object(media_tasks, "run_with_progress", side_effect=slowed), mock.patch.object(
                    subprocess, "Popen", side_effect=spawn,
                ):
                    path = self._start_media(endpoint)
                    try:
                        self._wait_for(path, lambda job: subprocesses and job["status"] == "processing")
                        process, partial = subprocesses[0]
                        self.assertIsNone(process.poll())
                    finally:
                        self.client.delete(path)
                        self._wait_for(path, lambda job: job["status"] == "cancelled")
                self.assertIsNotNone(process.poll())
                self.assertFalse(partial.exists())
                self.assertFalse((config.OUTPUT_DIRS["media"] / partial.name).exists())
                self.assertEqual(storage.storage_summary()["uploads"]["files"], 0)

    def test_late_gif_cancel_reports_publication_and_keeps_result(self):
        entered, release = threading.Event(), threading.Event()
        original = storage.publish_output

        def publish(category, path):
            entered.set()
            release.wait(10)
            return original(category, path)

        with mock.patch.object(storage, "publish_output", side_effect=publish):
            path = self._start_media("video-to-gif")
            try:
                self.assertTrue(entered.wait(10))
                self.assertEqual(self.client.delete(path).get_json()["data"]["status"], "publishing")
            finally:
                release.set()
            result = self._wait_for(path, lambda job: job["status"] == "done")["result"]
        file = result["files"][0]
        self.assertTrue((config.OUTPUT_DIRS["media"] / file["name"]).is_file())


class CleanupPathsTests(unittest.TestCase):
    def test_cleanup_paths_removes_files_and_dirs(self):
        with tempfile.TemporaryDirectory(prefix="toolbox-unit-cleanup-") as tmp:
            root = Path(tmp)
            half_written = root / "half.pdf"
            half_written.write_bytes(b"%PDF-half")
            frames = root / "frames"
            frames.mkdir()
            (frames / "frame_0001.jpg").write_bytes(b"x")
            storage.cleanup_paths(half_written, frames, None, root / "missing.pdf")
            self.assertFalse(half_written.exists(), "半成品文件应被删除")
            self.assertFalse(frames.exists(), "半成品目录应被递归删除")


# ================================================================== pdf
class PdfEncryptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from pypdf import PdfReader, PdfWriter

        cls.PdfReader = PdfReader
        cls.tmpdir = tempfile.TemporaryDirectory(prefix="toolbox-unit-pdf-")
        base = Path(cls.tmpdir.name)
        cls.encrypted_path = base / "encrypted.pdf"
        cls.plain_path = base / "plain.pdf"

        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.add_blank_page(width=200, height=200)
        writer.encrypt(user_password="pw123", owner_password="owner456", algorithm="AES-128")
        with cls.encrypted_path.open("wb") as handle:
            writer.write(handle)

        plain = PdfWriter()
        plain.add_blank_page(width=200, height=200)
        plain.add_blank_page(width=200, height=200)
        with cls.plain_path.open("wb") as handle:
            plain.write(handle)

    @classmethod
    def tearDownClass(cls):
        cls.tmpdir.cleanup()

    def test_pypdf_decrypt_empty_password_is_falsy(self):
        """pypdf 6.x 对错误密码不抛异常，必须靠返回值判断（B3 根因）。"""
        reader = self.PdfReader(str(self.encrypted_path))
        try:
            self.assertTrue(reader.is_encrypted)
            result = reader.decrypt("")
            self.assertFalse(bool(result), "decrypt('') 对无密码加密 PDF 应返回假值")
        finally:
            reader.close()

    def test_decrypt_with_correct_password_works(self):
        reader = self.PdfReader(str(self.encrypted_path))
        try:
            self.assertTrue(bool(reader.decrypt("pw123")))
            self.assertEqual(len(reader.pages), 2)
        finally:
            reader.close()

    def test_open_reader_rejects_encrypted_400(self):
        from toolbox.blueprints.pdf import _open_reader

        with self.assertRaises(ToolError) as ctx:
            _open_reader(self.PdfReader, self.encrypted_path)
        error = assert_tool_error(self, ctx, status=400, code="encrypted_pdf")
        self.assertIn("加密", error.message)

    def test_require_readable_pdf_rejects_encrypted(self):
        from toolbox.blueprints.pdf import _require_readable_pdf

        with self.assertRaises(ToolError) as ctx:
            _require_readable_pdf(self.encrypted_path)
        assert_tool_error(self, ctx, status=400, code="encrypted_pdf")

    def test_open_reader_reads_plain_pdf(self):
        from toolbox.blueprints.pdf import _open_reader

        reader = _open_reader(self.PdfReader, self.plain_path)
        try:
            self.assertEqual(len(reader.pages), 2)
        finally:
            reader.close()

    def test_require_readable_pdf_returns_page_count(self):
        from toolbox.blueprints.pdf import _require_readable_pdf

        self.assertEqual(_require_readable_pdf(self.plain_path), 2)


# ================================================================== Whisper 离线与下载
class WhisperCheckpointTests(unittest.TestCase):
    def test_pythonw_transcription_disables_terminal_progress(self):
        model = mock.Mock()
        model.transcribe.return_value = {"text": "hello", "segments": []}
        whisper = types.SimpleNamespace(audio=types.SimpleNamespace(SAMPLE_RATE=16000))
        decoded = subprocess.CompletedProcess([], 0, stdout=b"\1\0", stderr=b"")
        numpy = mock.Mock()
        numpy.frombuffer.return_value.astype.return_value = mock.MagicMock()
        with (
            mock.patch.object(sys, "stderr", None),
            mock.patch.dict(sys.modules, {"numpy": numpy}),
            mock.patch.object(whisper_service, "_import_whisper", return_value=whisper),
            mock.patch.object(whisper_service, "ensure_model", return_value=model),
            mock.patch.object(whisper_service, "run", return_value=decoded),
        ):
            result = whisper_service.transcribe_file("sample.wav", "base", "en")
        self.assertEqual(result["text"], "hello")
        self.assertIsNone(model.transcribe.call_args.kwargs["verbose"])
        self.assertEqual(model.transcribe.call_args.kwargs["language"], "en")

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="toolbox-whisper-test-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.cache = root / "cache"
        self.bundled = root / "bundled"
        for key, path in (("DATA_DIR", root), ("WHISPER_CACHE_DIR", self.cache), ("WHISPER_BUNDLED_DIR", self.bundled)):
            patch = mock.patch.object(config, key, path)
            patch.start()
            self.addCleanup(patch.stop)
        self.model = b"checkpoint fixture"
        digest = hashlib.sha256(self.model).hexdigest()
        override = mock.patch.dict(config.MODEL_SHA256, base=digest)
        override.start()
        self.addCleanup(override.stop)
        job = mock.patch.object(model_manager, "_job", {})
        job.start()
        self.addCleanup(job.stop)
        self.client = make_client()

    def start(self, **values):
        data = {"name": "base", "confirm": True, **values}
        return self.client.post("/api/models/install", json=data)

    def wait(self):
        deadline = time.monotonic() + 5
        while model_manager._busy() and time.monotonic() < deadline:
            time.sleep(.01)
        return self.client.get("/api/models").get_json()["data"]["job"]

    def response(self, data, status=200):
        result = io.BytesIO(data)
        result.headers = {"Content-Length": str(len(data))}
        result.status = status
        return result

    def test_bundled_model_loads_without_network(self):
        self.bundled.mkdir()
        checkpoint = self.bundled / "base.pt"
        checkpoint.write_bytes(self.model)
        with mock.patch.object(model_manager, "urlopen") as source:
            self.assertEqual(whisper_service._get_checkpoint("base"), checkpoint)
            self.assertEqual(self.client.post("/api/models/remove", json={"name": "base", "confirm": True}).status_code, 409)
        source.assert_not_called()
        self.assertFalse(self.cache.exists())
        self.assertTrue(checkpoint.exists())

    def test_no_implicit_download_or_unconfirmed_write(self):
        with (
            mock.patch.object(model_manager, "urlopen") as source,
            mock.patch.object(whisper_service, "package_available", return_value=True),
            mock.patch.object(whisper_service, "_model", None),
        ):
            self.assertEqual(self.client.get("/api/models").status_code, 200)
            for bad in [False, None, "true", 1]:
                self.assertEqual(self.start(confirm=bad).status_code, 400)
            self.assertEqual(self.start(name="../base").status_code, 400)
            self.assertEqual(self.client.post("/api/model", json={"model": "base"}).status_code, 409)
            response = self.client.post("/api/transcribe", data={"model": "base", "file": (io.BytesIO(b"audio"), "a.wav")})
            self.assertEqual(response.json["code"], "model_not_installed")
            self.cache.mkdir()
            (self.cache / "base.pt").write_bytes(b"bad")
            self.assertEqual(self.client.post("/api/model", json={"model": "base"}).json["code"], "model_checksum")
            source.assert_not_called()

    def test_invalid_transcription_mode_is_rejected_before_upload(self):
        with mock.patch.object(whisper_service, "package_available", return_value=True), \
                mock.patch.object(whisper_service, "model_is_cached", return_value=True), \
                mock.patch.object(storage, "save_upload") as save:
            resp = self.client.post("/api/transcribe", data={
                "file": (io.BytesIO(b"sample"), "sample.wav"), "model": "base", "segmentation": "other",
            })
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(resp.json["code"], "invalid_segmentation")
            save.assert_not_called()

    def test_resume_download_reports_progress_and_publishes_verified_model(self):
        self.cache.mkdir()
        partial = model_manager._asset("base").part
        partial.write_bytes(self.model[:4])
        ownership.record(partial, "temp")
        data = self.response(self.model[4:], 206)
        data.headers["Content-Range"] = f"bytes 4-{len(self.model)-1}/{len(self.model)}"
        with mock.patch.object(model_manager, "urlopen", return_value=data) as source:
            self.assertEqual(self.start().status_code, 202)
            result = self.wait()
            self.assertEqual(result["status"], "done", result)
            self.assertEqual(result["done"], len(self.model))
            self.assertEqual(source.call_args.args[0].get_header("Range"), "bytes=4-")
        self.assertEqual((self.cache / "base.pt").read_bytes(), self.model)
        self.assertFalse(partial.exists())

    def test_short_read_resumes_automatically_and_verifies(self):
        first = self.response(self.model[:4])
        first.headers["Content-Length"] = str(len(self.model))
        tail = self.response(self.model[4:], 206)
        tail.headers["Content-Range"] = f"bytes 4-{len(self.model)-1}/{len(self.model)}"
        with (
            mock.patch.object(model_manager, "urlopen", side_effect=[first, TimeoutError(), tail]) as source,
            mock.patch.object(model_manager._stop, "wait") as wait,
        ):
            self.start()
            job = self.wait()
            self.assertEqual(job["status"], "done", job)
            self.assertEqual(wait.call_args_list, [mock.call(1), mock.call(3)])
            self.assertEqual([call.args[0].get_header("Range") for call in source.call_args_list],
                             [None, "bytes=4-", "bytes=4-"])
            self.assertEqual((self.cache / "base.pt").read_bytes(), self.model)

    def test_retry_respects_backoff_and_cancel(self):
        busy = HTTPError("https://example.org", 429, "busy", {"Retry-After": "60"}, None)
        waiting = threading.Event()
        original = model_manager._stop.wait

        def pause(seconds):
            waiting.set()
            return original(seconds)

        with (
            mock.patch.object(model_manager, "urlopen", side_effect=busy) as source,
            mock.patch.object(model_manager._stop, "wait", side_effect=pause),
        ):
            job = self.start().json["data"]
            try:
                self.assertTrue(waiting.wait(3))
                current = self.client.get("/api/models").json["data"]["job"]
                self.assertGreater(current["retry_in"], 50)
                self.assertEqual(current["retry"], 1)
                self.assertEqual(current["filename"], "base.pt")
                self.assertNotIn("_retry_at", current)
                self.assertEqual(self.start().status_code, 409)
            finally:
                model_manager.cancel(job["id"])
            self.assertEqual(self.wait()["status"], "cancelled")
            source.assert_called_once()

    def test_bounded_retry_preserves_checkpoint(self):
        self.cache.mkdir()
        target = self.cache / "base.pt"
        target.write_bytes(b"previous")
        for failure, attempts in [
            (URLError("offline"), 4), (HTTPError("", 503, "", {}, None), 4),
            (HTTPError("", 403, "", {}, None), 1), (HTTPError("", 429, "", {"Retry-After": "120"}, None), 1),
        ]:
            with (
                self.subTest(error=failure),
                mock.patch.object(model_manager, "urlopen", side_effect=failure) as source,
                mock.patch.object(model_manager._stop, "wait"),
            ):
                self.start()
                self.assertEqual(self.wait()["status"], "error")
                self.assertEqual(source.call_count, attempts)
                self.assertEqual(target.read_bytes(), b"previous")

    def test_slow_rate_excludes_resumed_bytes(self):
        with mock.patch.object(model_manager, "_job", dict(
            status="downloading", _started=time.monotonic() - 20, _baseline=10**7, done=10**7 + 1024,
        )):
            job = model_manager.catalog()["job"]
            self.assertTrue(job["slow"])
            self.assertLessEqual(job["bytes_per_second"], 52)
            self.assertNotIn("_baseline", job)

    def _slow_stream(self, body):
        stream = self.response(body)
        stream.headers["Accept-Ranges"] = "bytes"
        stream.read = lambda n: io.BytesIO.read(stream, min(2, n))
        return stream

    def _slice(self, req, data):
        lo, hi = map(int, req.get_header("Range")[6:].split("-"))
        response = self.response(data[lo:hi + 1], 206)
        response.headers["Content-Range"] = f"bytes {lo}-{hi}/{len(data)}"
        return response

    def _small_ranges(self):
        # Windows 3.12 can give two in-memory reads the same timestamp.
        # Advance only the downloader clock, leaving the test deadline real.
        clock = mock.Mock(wraps=time)
        clock.monotonic.side_effect = itertools.count(1)
        return mock.patch.multiple(model_manager, _RANGE_BLOCK=3, _RANGE_MIN=6,
                                   _SLOW_SECONDS=1, _SLOW_RATE=64, time=clock)

    def test_parallel_download_orders_writes_and_resets_offsets_between_files(self):
        first = b"previous"
        pieces = tuple(dict(url="https://example.org/file", size=len(b), sha256=hashlib.sha256(b).hexdigest())
                       for b in (first, self.model))
        item = model_manager.Asset("demo", self.cache / "download", "", "",
                                   len(first + self.model), pieces=pieces)
        self.cache.mkdir()
        item.part.write_bytes(first)
        later = threading.Event()

        def serve(req, timeout):
            requested = req.get_header("Range")
            if not requested:
                return self._slow_stream(self.model)
            if requested == "bytes=5-7":
                self.assertTrue(later.wait(3))
            if requested == "bytes=8-10":
                later.set()
            return self._slice(req, self.model)

        with self._small_ranges(), mock.patch.object(model_manager, "urlopen", side_effect=serve):
            model_manager._download(item)
        self.assertTrue(later.is_set())
        self.assertTrue(model_manager._job["parallel"])
        self.assertEqual(model_manager._job["done"], item.size)
        self.assertEqual(item.part.read_bytes(), first + self.model)
        self.assertTrue(model_manager._verify_partial(item))

    def test_range_probe_rejected_stays_on_original_stream(self):
        malformed = self.response(b"bad", 206)
        malformed.headers["Content-Range"] = "bytes 3-5/18"
        for probe in (malformed, self.response(self.model), HTTPError("", 416, "", {}, None),
                      HTTPError("", 403, "", {}, None)):
            with self.subTest(probe=probe), self._small_ranges(), mock.patch.object(
                model_manager, "urlopen", side_effect=[self._slow_stream(self.model), probe]
            ) as source:
                self.cache.mkdir(exist_ok=True)
                item = model_manager._asset("base")
                model_manager._download(item)
                self.assertEqual(item.part.read_bytes(), self.model)
                self.assertFalse(model_manager._job["parallel"])
                self.assertEqual(source.call_count, 2)
                item.part.unlink()

    def test_refused_parallel_block_resumes_only_the_contiguous_prefix(self):
        self._check_parallel_retry(refused=True)

    def test_short_parallel_block_retries_only_the_contiguous_prefix(self):
        self._check_parallel_retry(refused=False)

    def _check_parallel_retry(self, refused):
        def serve(req, timeout):
            requested = req.get_header("Range")
            if not requested:
                return self._slow_stream(self.model)
            if requested.endswith("-"):
                self.assertEqual(requested, "bytes=5-")
                self.assertEqual(model_manager._asset("base").part.read_bytes(), self.model[:5])
                tail = self.response(self.model[5:], 206)
                tail.headers["Content-Range"] = f"bytes 5-{len(self.model) - 1}/{len(self.model)}"
                return tail
            part = self._slice(req, self.model)
            if requested == "bytes=5-7":
                if refused:
                    raise HTTPError("", 403, "", {}, None)
                part.truncate(1)
            return part

        with self._small_ranges(), mock.patch.object(model_manager, "urlopen", side_effect=serve), \
                mock.patch.object(model_manager._stop, "wait") as wait:
            self.start()
            job = self.wait()
            self.assertEqual(job["status"], "done", job)
            self.assertFalse(job["parallel"])
            wait.assert_called_once_with(1)
            self.assertEqual((self.cache / "base.pt").read_bytes(), self.model)

    def test_parallel_cancel_does_not_commit_buffered_tail(self):
        def serve(req, timeout):
            if not req.get_header("Range"):
                return self._slow_stream(self.model)
            part = self._slice(req, self.model)
            if req.get_header("Range") == "bytes=5-7":
                model_manager._stop.set()
            return part

        with self._small_ranges(), mock.patch.object(model_manager, "urlopen", side_effect=serve), \
                mock.patch.object(model_manager, "_stop", threading.Event()):
            self.start()
            self.assertEqual(self.wait()["status"], "cancelled")
            kept = model_manager._asset("base").part.read_bytes()
            self.assertIn(kept, (self.model[:2], self.model[:5]))
            self.assertFalse((self.cache / "base.pt").exists())

    def test_cancel_during_download_preserves_partial_until_discard(self):
        blocked = threading.Event()
        resume = threading.Event()
        data = self.response(self.model)
        chunks = iter((self.model[:4], self.model[4:], b""))

        def read_chunk(_):
            value = next(chunks)
            if value == self.model[4:]:
                blocked.set()
                resume.wait(5)
            return value

        data.read = read_chunk
        with mock.patch.object(model_manager, "urlopen", return_value=data):
            job = self.start().json["data"]
            try:
                self.assertTrue(blocked.wait(3))
                self.assertEqual(self.client.get("/api/models").json["data"]["job"]["done"], 4)
                self.assertEqual(self.client.post("/api/models/cancel", json={"id": "wrong"}).status_code, 409)
                self.assertEqual(self.client.post("/api/models/cancel", json={"id": job["id"]}).status_code, 200)
            finally:
                resume.set()
            self.assertEqual(self.wait()["status"], "cancelled")
        self.assertFalse((self.cache / "base.pt").exists())
        self.assertTrue(model_manager._asset("base").part.is_file())
        self.client.post("/api/models/remove", json={"confirm": True, "name": "base", "partial": True})
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_ignored_range_restarts_and_invalid_range_does_not_append(self):
        self.cache.mkdir()
        partial = model_manager._asset("base").part
        partial.write_bytes(b"old")
        ownership.record(partial, "temp")
        for status, expected in [(206, "error"), (200, "done")]:
            with mock.patch.object(model_manager, "urlopen", return_value=self.response(self.model, status)):
                self.start()
                self.assertEqual(self.wait()["status"], expected)
                if status == 206:
                    self.assertEqual(partial.read_bytes(), b"old")
        self.assertEqual((self.cache / "base.pt").read_bytes(), self.model)

    def test_invalid_download_and_low_disk_preserve_existing_file(self):
        self.cache.mkdir()
        target = self.cache / "base.pt"
        target.write_bytes(b"original")
        for payload, free, message in [(b"invalid", 100, "校验"), (self.model, 1, "空间")]:
            with (
                mock.patch.object(model_manager, "urlopen", return_value=self.response(payload)),
                mock.patch.object(model_manager.shutil, "disk_usage", return_value=types.SimpleNamespace(free=free)),
            ):
                self.start()
                result = self.wait()
                self.assertEqual(result["status"], "error")
                self.assertIn(message, result["message"])
                self.assertEqual(target.read_bytes(), b"original")
                self.assertEqual(list(self.cache.iterdir()), [target])

    def test_directory_migration_keeps_original_and_never_overwrites(self):
        root = self.cache.parent
        self.cache.mkdir()
        (self.cache / "base.pt").write_bytes(self.model)
        target = root / "Toolbox-Whisper"
        target.mkdir()
        (target / "base.pt").write_bytes(b"other")
        with (
            mock.patch.dict(os.environ, {"TOOLBOX_WHISPER_DIR": ""}),
            mock.patch.multiple(config, DATA_DIR=root, MODEL_LOCATION=root / "location.json"),
        ):
            args = {"parent": str(root), "confirm": True}
            self.assertEqual(self.client.post("/api/models/migrate", json=args).status_code, 202)
            self.assertEqual(self.wait()["status"], "error")
            self.assertEqual((target / "base.pt").read_bytes(), b"other")
            self.assertEqual(config.WHISPER_CACHE_DIR, self.cache)
            (target / "base.pt").unlink()
            self.assertEqual(self.client.post("/api/models/migrate", json=args).status_code, 202)
            self.assertEqual(self.wait()["status"], "done")
            # Windows TEMP may contain an 8.3 alias while migration saves the long path.
            self.assertTrue(config._model_directory().samefile(target))
            self.assertEqual((target / "base.pt").read_bytes(), self.model)
            self.assertEqual((self.cache / "base.pt").read_bytes(), self.model)

    def test_file_import_cancel_busy_and_uninstall(self):
        with mock.patch.object(model_manager, "urlopen") as network:
            for cancel in (True, False):
                job = self.start(source="file", size=len(self.model)).json["data"]
                self.assertEqual(self.start().status_code, 409)
                url = "/api/models/import/" + job["id"]
                self.assertEqual(self.client.post(url + "?offset=1", data=b"bad").status_code, 409)
                self.assertEqual(self.client.post(url + "?offset=0", data=self.model[:3]).status_code, 200)
                if cancel:
                    self.client.post("/api/models/cancel", json={"id": job["id"]})
                    self.assertEqual(self.wait()["status"], "cancelled")
                    self.assertEqual(list(self.cache.iterdir()), [])
                else:
                    self.client.post(url + "?offset=3", data=self.model[3:])
                    self.assertEqual(self.wait()["status"], "done")
            network.assert_not_called()
        target = self.cache / "base.pt"
        self.assertEqual(target.read_bytes(), self.model)
        self.assertEqual(self.client.post("/api/models/remove", json={"name": "base"}).status_code, 400)
        self.assertEqual(self.client.post("/api/models/remove", json={"name": "base", "confirm": True}).status_code, 200)
        self.assertFalse(target.exists())


class DesktopMultipartTests(unittest.TestCase):
    def setUp(self):
        from toolbox import create_app, desktop_server

        directory = tempfile.TemporaryDirectory(prefix="toolbox-desktop-pipe-")
        self.addCleanup(directory.cleanup)
        self.app = create_app({"TESTING": True})
        self.server = desktop_server
        self.root = Path(directory.name)
        patch = mock.patch.object(storage, "temporary_upload_path", side_effect=lambda name: self.root / name)
        patch.start()
        self.addCleanup(patch.stop)
        self.key = "a" * 32
        self.route = "/_toolbox/upload/" + self.key

    def send(self, method, path, body=b"", **headers):
        request = json.dumps({
            "token": "fake-token", "method": method, "path": path, "headers": list(headers.items()),
        }).encode()
        input_frames = [request, *([b"\1" + body] if body else []), b"\0"]
        pipe = mock.Mock()
        pipe.recv_bytes.side_effect = input_frames
        self.server._dispatch(self.app, pipe, "fake-token")
        output = [call.args[0][4:] for call in pipe.send_bytes.call_args_list]
        return json.loads(output[0])["status"], b"".join(output[1:])

    def test_chunked_upload_preserves_original_multipart_boundary_and_bytes(self):
        from werkzeug.test import EnvironBuilder

        raw = bytes(range(256))
        builder = EnvironBuilder(method="POST", data={"file": (io.BytesIO(raw), "doc.bin")})
        try:
            original = builder.get_environ()
            with original["wsgi.input"] as stream:
                body = stream.read()
        finally:
            builder.close()
        first, second = body[:125], body[125:]
        self.assertEqual(self.send("PUT", self.route, first, **{"X-Toolbox-Offset": "0"})[0], 204)
        self.assertEqual(self.send("PUT", self.route, second, **{"X-Toolbox-Offset": str(len(first))})[0], 204)
        status, response = self.send("POST", "/api/tools/checksum", **{
            "Content-Type": original["CONTENT_TYPE"], "X-Toolbox-Upload": self.key,
            "X-Toolbox-Upload-Length": str(len(body)),
        })
        self.assertEqual(status, 200, response)
        self.assertIn(hashlib.sha256(raw).hexdigest().encode(), response)
        self.assertFalse(list(self.root.iterdir()))

    def test_wrong_offset_and_cross_origin_request_leave_original_chunk_intact(self):
        self.assertEqual(self.send("PUT", self.route, b"first", **{"X-Toolbox-Offset": "0"})[0], 204)
        self.assertEqual(self.send("PUT", self.route, b"second", **{"X-Toolbox-Offset": "0"})[0], 409)
        self.assertEqual(self.send("DELETE", self.route, Origin="https://unrelated.invalid")[0], 403)
        self.assertEqual(next(self.root.iterdir()).read_bytes(), b"first")
        self.assertEqual(self.send("DELETE", self.route)[0], 204)
        self.assertFalse(list(self.root.iterdir()))


# ================================================================== 并发/锁
class CapabilitiesNonBlockingTests(unittest.TestCase):
    def tearDown(self):
        capabilities.invalidate()

    def test_current_model_read_does_not_wait_for_state_lock(self):
        started = time.perf_counter()
        locked = threading.Event()
        released = threading.Event()

        def hold_state_lock():
            with whisper_service._state_lock:
                locked.set()
                released.wait(3.0)

        holder = threading.Thread(target=hold_state_lock, daemon=True)
        holder.start()
        try:
            locked.wait(2.0)
            model = whisper_service.current_model()
            elapsed = time.perf_counter() - started
        finally:
            released.set()
            holder.join(timeout=3.0)
        self.assertLess(elapsed, 0.5, "current_model() 不应等待模型加载锁")
        self.assertIsNone(model, "测试不加载模型时快照应为 None")

    def test_probe_returns_cached_snapshot_while_model_lock_held(self):
        fake_data = {
            "engines": [
                {
                    "id": "whisper",
                    "name": "Whisper",
                    "available": True,
                    "version": "",
                    "detail": "",
                    "hint": "",
                }
            ],
            "whisper": {"package_available": True, "current_model": None, "models": []},
            "app": {"version": "test", "python": "3"},
        }
        with mock.patch.object(capabilities, "_collect_probe_data", return_value=fake_data):
            capabilities.probe(force=True)  # 预热缓存

        locked = threading.Event()
        released = threading.Event()

        def hold_state_lock():
            with whisper_service._state_lock:
                locked.set()
                released.wait(3.0)

        holder = threading.Thread(target=hold_state_lock, daemon=True)
        holder.start()
        try:
            locked.wait(2.0)
            started = time.perf_counter()
            data = capabilities.probe()  # 命中缓存，只刷新实时字段
            elapsed = time.perf_counter() - started
        finally:
            released.set()
            holder.join(timeout=3.0)
        self.assertLess(elapsed, 1.0, "/api/capabilities 在模型加载期间应 <1s 返回")
        self.assertIn("engines", data)


# ================================================================== HTTP 守卫
def make_client():
    from toolbox import create_app

    return create_app({"TESTING": True}).test_client()


class OriginGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = make_client()

    def test_cross_origin_post_rejected_403(self):
        resp = self.client.post(
            "/api/tools/qrcode",
            json={"text": "hi"},
            headers={"Origin": "http://evil.example"},
        )
        self.assertEqual(resp.status_code, 403)
        payload = resp.get_json()
        self.assertFalse(payload.get("ok"))
        self.assertEqual(payload.get("code"), "cross_origin_forbidden")
        self.assertTrue(
            any("\u4e00" <= ch <= "\u9fff" for ch in payload.get("error") or "")
        )

    def test_null_origin_rejected(self):
        resp = self.client.post(
            "/api/tools/qrcode", json={"text": "hi"}, headers={"Origin": "null"}
        )
        self.assertEqual(resp.status_code, 403)

    def test_referer_mismatch_rejected(self):
        resp = self.client.post(
            "/api/tools/qrcode",
            json={"text": "hi"},
            headers={"Referer": "http://evil.example/page"},
        )
        self.assertEqual(resp.status_code, 403)

    def test_same_origin_allowed(self):
        resp = self.client.post(
            "/api/tools/qrcode",
            json={"text": "hi"},
            headers={"Origin": "http://localhost"},
        )
        self.assertNotEqual(resp.status_code, 403, "同源 Origin 不应被拦截")

    def test_no_origin_allowed(self):
        resp = self.client.post("/api/tools/qrcode", json={"text": "hi"})
        self.assertNotEqual(resp.status_code, 403, "无 Origin/Referer 应放行")

    def test_get_not_guarded(self):
        resp = self.client.get("/api/health", headers={"Origin": "http://evil.example"})
        self.assertEqual(resp.status_code, 200)


class MarkdownSanitizeRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = make_client()

    def test_markdown_route_strips_xss(self):
        markup = (
            "# 标题\n\n<script>alert(1)</script>\n\n"
            "<img src=x onerror=alert(1)>\n\n"
            "[点我](javascript:alert(1))\n"
        )
        resp = self.client.post(
            "/api/tools/markdown-preview",
            json={"text": markup, "tool": "markdown", "tool_name": "Markdown 预览"},
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.get_json()
        self.assertTrue(payload.get("ok"))
        html = (payload.get("data") or {}).get("html") or ""
        lowered = html.lower()
        for needle in ("<script", "onerror", "javascript:", "alert(1)"):
            self.assertNotIn(needle, lowered, "清洗后仍含 %r：%r" % (needle, html[:300]))
        self.assertIn("<h1", lowered, "正常 Markdown 结构不应被误删")


class BackgroundToolTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows 控制台检查")
    def test_sync_and_monitored_children_have_no_console(self):
        command = [
            sys._base_executable, "-c",
            "import ctypes; print(bool(ctypes.windll.kernel32.GetConsoleWindow()))",
        ]
        for options in ({}, {"check": lambda: None}):
            with self.subTest(monitored=bool(options)):
                result = subprocess_utils.run(command, timeout=10, **options)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), "False")

    def test_version_probe_logs_a_failed_process(self):
        with self.assertLogs("toolbox", level="WARNING") as logs:
            version = capabilities._run_version(
                sys._base_executable, ["-c", "import sys; sys.stderr.write('probe failed'); sys.exit(7)"],
            )
        self.assertEqual(version, "")
        self.assertIn("退出码 7", logs.output[0])
        self.assertIn("probe failed", logs.output[0])


class OcrTimeoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (8, 8), (255, 255, 255)).save(buffer, format="PNG")
        cls.png_bytes = buffer.getvalue()
        cls.client = make_client()

    def test_ocr_timeout_504(self):
        from toolbox.blueprints import documents as documents_mod

        captured = {}

        def time_out(cmd, timeout):  # noqa: ARG001
            captured["timeout"] = timeout
            raise ToolError("后台工具超时", "timeout", 504)

        with mock.patch.object(documents_mod, "run", time_out), mock.patch.object(
            documents_mod.capabilities, "require_engine", lambda *a, **k: None
        ), mock.patch.object(
            documents_mod.capabilities, "tesseract_languages", lambda *a, **k: ["eng"]
        ):
            resp = self.client.post(
                "/api/ocr",
                data={
                    "file": (io.BytesIO(self.png_bytes), "sample.png"),
                    "language": "eng",
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(resp.status_code, 504, resp.get_data(as_text=True)[:500])
        payload = resp.get_json()
        self.assertFalse(payload.get("ok"))
        self.assertEqual(payload.get("code"), "ocr_timeout")
        self.assertEqual(captured.get("timeout"), config.TIMEOUT_TESSERACT)


# ================================================================== 媒体 / 文档
class MediaFrameLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = make_client()

    def test_estimated_frames_over_1200_422(self):
        from toolbox.blueprints import media as media_mod

        with mock.patch.object(
            capabilities, "ffprobe_executable", return_value="/fake/ffprobe"
        ), mock.patch.object(
            capabilities, "require_engine", lambda *a, **k: None
        ), mock.patch.object(
            media_mod, "media_duration", return_value=100.0
        ), mock.patch.object(
            media_mod, "run"
        ):
            resp = self.client.post(
                "/api/media/extract-frames",
                data={"file": (io.BytesIO(b"fake-video"), "a.mp4"), "fps": "30"},
                content_type="multipart/form-data",
            )
        self.assertEqual(resp.status_code, 422, resp.get_data(as_text=True)[:500])
        payload = resp.get_json()
        self.assertEqual(payload.get("code"), "too_many_frames")


class DocFormatsCacheTests(unittest.TestCase):
    def test_html_io_failures_never_publish_or_record_history(self):
        from toolbox.blueprints import documents

        client = make_client()
        pending = storage.pending_output_path("documents", "failed-cleanup.html")

        def convert(*args, **kwargs):
            pending.write_bytes(b"<p>hello</p><script>ignored</script>")
            return subprocess.CompletedProcess([], 0, "", "")

        for operation in ("read_text", "write_text"):
            with (
                self.subTest(operation=operation),
                mock.patch.object(capabilities, "require_engine"),
                mock.patch.object(documents, "run", side_effect=convert),
                mock.patch.object(storage, "pending_output_path", return_value=pending),
                mock.patch.object(Path, operation, side_effect=OSError("simulated failure")),
                mock.patch.object(storage, "publish_output") as publish,
                mock.patch.object(storage, "record_tool_history") as history,
            ):
                response = client.post("/api/doc/convert", data={
                    "file": (io.BytesIO(b"hello"), "test.md"), "format": "html",
                })
                self.assertEqual(response.status_code, 500)
                self.assertEqual(response.json["code"], "html_cleanup_failed")
                publish.assert_not_called()
                history.assert_not_called()
                self.assertFalse(pending.exists())

    def test_pandoc_formats_cached(self):
        import subprocess

        from toolbox.blueprints import documents as documents_mod

        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="markdown\ndocx\n", stderr=""
        )
        with mock.patch.object(capabilities, "_which", return_value="pandoc"), mock.patch.object(
            documents_mod, "run", return_value=completed
        ) as run_mock, mock.patch.object(documents_mod, "_formats_cache", {"ts": 0.0, "data": None}):
            first = documents_mod._pandoc_formats()
            second = documents_mod._pandoc_formats()
        self.assertEqual(first, second)
        # 第一次调用组 2 次探测（input/output），第二次命中缓存不再 spawn
        self.assertEqual(run_mock.call_count, 2, "pandoc 格式探测应被进程内缓存")


class TableOutputTests(unittest.TestCase):
    def test_output_limit_counts_utf8_bytes_and_removes_partial_file(self):
        from toolbox import create_app

        client = create_app().test_client()
        pending = storage.pending_output_path("documents", "oversize.json")
        with (
            mock.patch.object(config, "TABLE_JSON_OUTPUT_LIMIT", 24),
            mock.patch.object(storage, "pending_output_path", return_value=pending),
            mock.patch.object(storage, "publish_output") as publish,
        ):
            response = client.post("/api/text/csv-to-json", data={
                "file": (io.BytesIO("a\n中文测试\n".encode()), "input.csv"),
            })
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json["code"], "table_too_large")
        publish.assert_not_called()
        self.assertFalse(pending.exists())


class ConfigConstantsTests(unittest.TestCase):
    def test_limits_present(self):
        self.assertGreater(config.TEXT_FILE_LIMIT, 0)
        self.assertGreater(config.PDF_PAGE_LIMIT, 0)
        self.assertGreater(config.TIMEOUT_TESSERACT, 0)


# ================================================================== 存储管理（WP4）
class _StorageFixture(unittest.TestCase):
    """用临时目录替换 output/uploads/history，绝不触碰仓库真实数据。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="toolbox-unit-storage-")
        root = Path(self._tmp.name)
        self.output = root / "output"
        self.uploads = root / "uploads"
        self.uploads.mkdir(parents=True)
        self.dirs = {category: self.output / category for category in config.CATEGORIES}
        for directory in self.dirs.values():
            directory.mkdir(parents=True, exist_ok=True)
        self.store = storage.HistoryStore(self.output / ".history.json")
        self._patches = [
            mock.patch.object(storage.config, "OUTPUT_DIRS", self.dirs),
            mock.patch.object(storage.config, "OUTPUT_DIR", self.output),
            mock.patch.object(storage.config, "UPLOAD_DIR", self.uploads),
            mock.patch.object(storage, "history_store", self.store),
        ]
        for patch in self._patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self._patches):
            patch.stop()
        self._tmp.cleanup()

    def write_file(self, category: str, name: str, data: bytes = b"x") -> Path:
        path = self.dirs[category] / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def add_history(self, *files: dict, entry_id: str = "entry-1") -> dict:
        entry = {
            "id": entry_id,
            "tool": "qrcode",
            "tool_name": "二维码",
            "title": "测试记录",
            "created_at": "2026-01-01T00:00:00+08:00",
            "files": list(files),
            "meta": [],
            "preview_type": "none",
        }
        self.store.append(entry)
        return entry


def _file_ref(category: str, name: str) -> dict:
    return {
        "name": name,
        "url": "/api/files/%s/%s?download=1" % (category, name),
        "inline_url": "/api/files/%s/%s" % (category, name),
        "size_bytes": 1,
        "mime": "application/octet-stream",
        "kind": "other",
        "category": category,
    }


def _field_map(data: dict) -> dict:
    return {item["label"]: item["value"] for item in data.get("fields") or []}


class StorageSummaryTests(_StorageFixture):
    def test_fields_categories_and_totals(self):
        self.write_file("documents", "a.pdf", b"12345")
        self.write_file("documents", "b.txt", b"abc")
        self.write_file("media", "c.png", b"0123456789")
        (self.uploads / "up.bin").write_bytes(b"zz")
        self.add_history(
            _file_ref("documents", "a.pdf"),
            _file_ref("documents", "ghost.pdf"),
        )

        data = storage.storage_summary()
        self.assertEqual(data["kind"], "fields")
        fields = _field_map(data)
        self.assertEqual(
            list(fields.keys()), ["输出文件", "占用空间", "历史记录", "临时上传"]
        )
        self.assertEqual(fields["输出文件"], "3 个")
        self.assertEqual(fields["占用空间"], "18 B")
        self.assertEqual(fields["历史记录"], "1 条")
        self.assertEqual(fields["临时上传"], "2 B")

        categories = data["categories"]
        self.assertEqual(
            [category["id"] for category in categories],
            ["documents", "conversions", "transcriptions", "media"],
        )
        self.assertEqual(categories[0]["label"], "文档")
        self.assertEqual(categories[0]["files"], 2)
        self.assertEqual(categories[0]["bytes"], 8)
        self.assertEqual(categories[0]["human"], "8 B")
        self.assertEqual(categories[1]["files"], 0)
        self.assertEqual(categories[3]["files"], 1)
        self.assertEqual(sum(c["bytes"] for c in categories), data["total"]["bytes"])
        self.assertEqual(sum(c["files"] for c in categories), data["total"]["files"])
        self.assertEqual(data["total"], {"files": 3, "bytes": 18, "human": "18 B"})
        self.assertEqual(data["history"], {"count": 1, "missing": 1})
        self.assertEqual(
            data["uploads"], {"files": 1, "bytes": 2, "human": "2 B"}
        )
        self.assertEqual(data["files"], [])
        self.assertIsNone(data["text"])
        self.assertIsNone(data["html"])
        self.assertEqual(data["meta"], [])
        self.assertIsNone(data["preview"])

    def test_missing_directories_tolerated(self):
        for directory in self.dirs.values():
            directory.rmdir()
        data = storage.storage_summary()
        self.assertEqual(data["total"], {"files": 0, "bytes": 0, "human": "0 B"})

    def test_human_size_units(self):
        self.write_file("documents", "big.bin", b"k" * 2048)
        data = storage.storage_summary()
        self.assertEqual(data["categories"][0]["human"], "2.0 KB")
        self.assertTrue(data["total"]["human"].endswith(("B", "KB", "MB", "GB")))


class StorageCleanTests(_StorageFixture):
    def test_clean_uploads_only(self):
        self.write_file("documents", "keep.pdf", b"1")
        (self.uploads / "up1.bin").write_bytes(b"12")
        (self.uploads / "up2.bin").write_bytes(b"345")
        self.add_history(_file_ref("documents", "keep.pdf"))

        data = storage.clean_storage(["uploads"])
        fields = _field_map(data)
        self.assertEqual(data["kind"], "fields")
        self.assertEqual(fields["删除文件"], "2")
        self.assertEqual(fields["释放空间"], "5 B")
        self.assertEqual(fields["保留历史"], "1 条")
        self.assertEqual(data["categories"], [])
        self.assertEqual(list(self.uploads.iterdir()), [])
        self.assertTrue((self.dirs["documents"] / "keep.pdf").is_file())

    def test_clean_categories_keeps_history_file(self):
        self.write_file("documents", "a.pdf")
        self.write_file("documents", "b.pdf")
        self.write_file("media", "c.png")
        self.add_history(_file_ref("documents", "a.pdf"))

        data = storage.clean_storage(["documents"], preview_id=storage.storage_summary()["preview_id"])
        self.assertEqual(_field_map(data)["删除文件"], "2")
        self.assertEqual(list(self.dirs["documents"].iterdir()), [])
        self.assertTrue((self.dirs["media"] / "c.png").is_file())
        self.assertTrue(self.store.path.is_file(), "历史文件不得被分类清理删除")
        self.assertEqual(self.store.list(10)["total"], 1)

    def test_clean_history_resets_but_keeps_files(self):
        self.write_file("documents", "a.pdf")
        self.add_history(_file_ref("documents", "a.pdf"))
        data = storage.clean_storage(["history"])
        self.assertEqual(_field_map(data)["保留历史"], "0 条")
        self.assertEqual(self.store.list(10)["total"], 0)
        self.assertTrue((self.dirs["documents"] / "a.pdf").is_file())

    def test_failed_history_write_reports_failure_before_deleting_outputs(self):
        path = self.write_file("documents", "a.pdf")
        self.add_history(_file_ref("documents", path.name))
        with mock.patch.object(self.store, "_write", side_effect=PermissionError("locked")):
            with self.assertRaises(ToolError) as error:
                storage.clean_storage(["documents", "history"], preview_id=storage.storage_summary()["preview_id"])
        self.assertEqual(error.exception.code, "history_clear_failed")
        self.assertEqual(self.store.list(10)["total"], 1)
        self.assertTrue(path.is_file())

    def test_clean_orphans_uses_abandoned_work_and_confirmed_ids(self):
        recent = self.write_file("documents", "ref.pdf")
        legacy = self.write_file("documents", "pre-upgrade.txt")
        self.add_history(_file_ref("documents", recent.name))
        directory = self.output / ".toolbox-work" / ("a" * 32)
        directory.mkdir(parents=True)
        (directory / ".lease").write_bytes(b"\0")
        candidate = directory / "partial.png"
        candidate.write_bytes(b"incomplete")
        preview = storage.storage_summary()["orphans"]
        self.assertEqual([entry["name"] for entry in preview], [candidate.name])
        later = directory / "after-preview.txt"
        later.write_bytes(b"later")

        with mock.patch.object(self.store, "list", side_effect=OSError("unreadable history")):
            data = storage.clean_storage(["orphans"], [preview[0]["id"]])
        self.assertEqual(_field_map(data)["删除文件"], "1")
        self.assertFalse(candidate.exists())
        self.assertTrue(later.is_file())
        self.assertTrue(recent.is_file())
        self.assertTrue(legacy.is_file())
        self.assertEqual(self.store.list(10)["total"], 1)

    def test_clean_uploads_skips_leased_work(self):
        directory = self.uploads / ".toolbox-work" / ("b" * 32)
        directory.mkdir(parents=True)
        candidate = directory / "queued.wav"
        candidate.write_bytes(b"queued")
        with (directory / ".lease").open("w+b") as lease:
            lease.write(b"\0")
            lease.flush()
            storage._lock_work_file(lease)
            self.assertEqual(_field_map(storage.clean_storage(["uploads"]))["删除文件"], "0")
            self.assertTrue(candidate.is_file())
        self.assertEqual(_field_map(storage.clean_storage(["uploads"]))["删除文件"], "1")
        self.assertFalse(candidate.exists())

    def test_null_targets_rejected(self):
        with self.assertRaises(ToolError) as ctx:
            storage.clean_storage(None)
        assert_tool_error(self, ctx, status=400, code="invalid_targets")

    def test_clean_category_from_disk_not_referenced_kept_when_empty(self):
        self.write_file("media", "a.gif")
        storage.clean_storage(["media"], preview_id=storage.storage_summary()["preview_id"])
        self.assertFalse((self.dirs["media"] / "a.gif").exists())

    def test_unknown_target_400(self):
        with self.assertRaises(ToolError) as ctx:
            storage.clean_storage(["documents", "bogus"])
        error = assert_tool_error(self, ctx, status=400, code="invalid_target")
        self.assertIn("bogus", error.message)

    def test_empty_targets_400(self):
        with self.assertRaises(ToolError) as ctx:
            storage.clean_storage([])
        assert_tool_error(self, ctx, status=400, code="invalid_targets")

    def test_non_list_targets_400(self):
        with self.assertRaises(ToolError) as ctx:
            storage.clean_storage("documents")
        assert_tool_error(self, ctx, status=400, code="invalid_targets")


class StorageDeleteTests(_StorageFixture):
    def test_delete_removes_file_and_drops_empty_entry(self):
        self.write_file("documents", "a.pdf")
        self.add_history(_file_ref("documents", "a.pdf"))

        data = storage.delete_output_file("documents", "a.pdf")
        self.assertEqual(data["kind"], "data")
        self.assertEqual(data["files"], [None], "files 变空的历史条目应被删除")
        self.assertFalse((self.dirs["documents"] / "a.pdf").exists())
        self.assertEqual(self.store.list(10)["total"], 0)

    def test_delete_keeps_entry_with_remaining_files(self):
        self.write_file("documents", "a.pdf")
        self.write_file("documents", "b.pdf")
        self.add_history(_file_ref("documents", "a.pdf"), _file_ref("documents", "b.pdf"))

        data = storage.delete_output_file("documents", "a.pdf")
        updated = data["files"]
        self.assertEqual(len(updated), 1)
        self.assertEqual(
            [entry["name"] for entry in updated[0]["files"]], ["b.pdf"]
        )
        self.assertTrue((self.dirs["documents"] / "b.pdf").is_file())
        self.assertEqual(self.store.list(10)["total"], 1)

    def test_delete_missing_404(self):
        with self.assertRaises(ToolError) as ctx:
            storage.delete_output_file("documents", "no-such.pdf")
        assert_tool_error(self, ctx, status=404, code="file_not_found")

    def test_delete_unknown_category_400(self):
        with self.assertRaises(ToolError) as ctx:
            storage.delete_output_file("not-a-category", "a.pdf")
        assert_tool_error(self, ctx, status=400, code="invalid_category")

    def test_delete_name_with_separator_400(self):
        for name in ("a/b.pdf", "..\\evil.txt", "..", "", "."):
            with self.assertRaises(ToolError) as ctx:
                storage.delete_output_file("documents", name)
            assert_tool_error(self, ctx, status=400, code="invalid_name")

    def test_delete_symlink_escape_rejected(self):
        outside = Path(self._tmp.name) / "outside-secret.txt"
        outside.write_bytes(b"secret")
        link = self.dirs["documents"] / "escape.pdf"
        try:
            os.symlink(str(outside), str(link))
        except (OSError, NotImplementedError) as exc:  # Windows 无权限时跳过
            self.skipTest("当前环境无法创建符号链接：%s" % exc)
        with self.assertRaises(ToolError) as ctx:
            storage.delete_output_file("documents", "escape.pdf")
        assert_tool_error(self, ctx, status=400, code="invalid_path")
        self.assertTrue(outside.is_file(), "符号链接目标不允许被删除")

    def test_delete_with_corrupt_history_still_deletes_and_backs_up(self):
        self.write_file("documents", "a.pdf")
        self.store.path.write_text("{broken", encoding="utf-8")

        data = storage.delete_output_file("documents", "a.pdf")
        self.assertEqual(data["files"], [None])
        self.assertFalse((self.dirs["documents"] / "a.pdf").exists())
        backups = list(self.output.glob(".history.corrupt-*.json"))
        self.assertEqual(len(backups), 1, "损坏历史应先备份再重建")
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "{broken")
        self.assertEqual(self.store.list(10)["total"], 0)


class HistoryRecoveryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="toolbox-unit-history-")
        self.path = Path(self._tmp.name) / "output" / ".history.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.store = storage.HistoryStore(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def _entry(self, entry_id: str = "e1") -> dict:
        return {"id": entry_id, "files": [], "meta": [], "title": "t"}

    def test_read_error_preserves_history_and_blocks_mutations(self):
        self.store.append(self._entry("original"))
        original = self.path.read_bytes()
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError("busy")):
            for action in (self.store.list, self.store.clear, lambda: self.store.append(self._entry())):
                with self.assertRaises(ToolError) as ctx:
                    action()
                assert_tool_error(self, ctx, status=503, code="history_unavailable")
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.store.list()["items"], [self._entry("original")])
        self.assertFalse(list(self.path.parent.glob(".history.corrupt-*")))

    def test_backup_failure_never_replaces_unreadable_history(self):
        self.path.write_bytes(b"{broken")
        with mock.patch.object(storage.os, "replace", side_effect=PermissionError("busy")) as replace:
            with self.assertRaises(ToolError) as ctx:
                self.store.append(self._entry())
        assert_tool_error(self, ctx, status=503, code="history_backup_failed")
        self.assertEqual(replace.call_count, 1)
        self.assertEqual(self.path.read_bytes(), b"{broken")

    def test_lock_failure_never_writes_unlocked(self):
        self.store.append(self._entry("original"))
        with mock.patch("toolbox.storage.open", side_effect=PermissionError("lock unavailable")):
            with self.assertRaises(ToolError) as ctx:
                self.store.clear()
        assert_tool_error(self, ctx, status=503, code="history_unavailable")
        self.assertEqual(self.store.list()["items"], [self._entry("original")])

    def test_corrupt_json_backed_up_then_new_entry_written(self):
        self.path.write_text("{not json", encoding="utf-8")
        self.store.append(self._entry("new"))
        self.assertEqual(self.store.list(10)["total"], 1)
        backups = list(self.path.parent.glob(".history.corrupt-*.json"))
        self.assertEqual(len(backups), 1, "损坏文件必须备份为 .history.corrupt-*.json")
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "{not json")
        self.assertEqual(self.store.list(10)["items"][0]["id"], "new")

    def test_structurally_invalid_payload_backed_up(self):
        self.path.write_text('"just-a-string"', encoding="utf-8")
        self.store.append(self._entry("new"))
        self.assertEqual(self.store.list(10)["total"], 1)
        backups = list(self.path.parent.glob(".history.corrupt-*.json"))
        self.assertEqual(len(backups), 1)

    def test_dirty_items_filtered_without_backup(self):
        self.path.write_text(
            '{"version": 1, "items": [{"id": "good"}, "junk", 5, null]}',
            encoding="utf-8",
        )
        payload = self.store.list(10)
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["items"][0]["id"], "good")
        self.assertEqual(
            list(self.path.parent.glob(".history.corrupt-*.json")),
            [],
            "合法结构里的脏条目只需过滤，不应整库备份",
        )

    def test_missing_file_is_not_corrupt(self):
        self.assertEqual(self.store.list(10)["total"], 0)
        self.assertEqual(list(self.path.parent.glob(".history.corrupt-*.json")), [])

    def test_append_caps_at_history_limit(self):
        for index in range(int(config.HISTORY_LIMIT) + 5):
            self.store.append(self._entry("id-%d" % index))
        payload = self.store.list(int(config.HISTORY_LIMIT))
        self.assertEqual(payload["total"], int(config.HISTORY_LIMIT))
        self.assertEqual(payload["items"][0]["id"], "id-%d" % (config.HISTORY_LIMIT + 4))

    def test_atomic_write_leaves_no_tmp(self):
        self.store.append(self._entry())
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_remove_file_reference_partial_and_full(self):
        self.path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "items": [
                        {
                            "id": "both",
                            "files": [
                                _file_ref("documents", "a.pdf"),
                                _file_ref("documents", "b.pdf"),
                            ],
                        },
                        {"id": "only-a", "files": [_file_ref("documents", "a.pdf")]},
                    ],
                }
            ),
            encoding="utf-8",
        )
        updated = self.store.remove_file_reference("documents", "a.pdf")
        self.assertEqual(len(updated), 2)
        kept = [entry for entry in updated if entry is not None]
        self.assertEqual(len(kept), 1)
        self.assertEqual([f["name"] for f in kept[0]["files"]], ["b.pdf"])
        self.assertIsNone(updated[1], "files 删空的记录返回 None（整条删除）")


# ================================================================== 二轮缺陷修复（task-8）
class HistoryBadEncodingTests(unittest.TestCase):
    """H1：历史文件含非法 UTF-8 字节时先备份再重建，且后续写入恢复正常。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="toolbox-unit-history-encoding-")
        self.path = Path(self._tmp.name) / "output" / ".history.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.store = storage.HistoryStore(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def test_invalid_utf8_backed_up_then_new_entry_written(self):
        bad = b"\xff\xfe\x00bad-history"
        self.path.write_bytes(bad)
        self.store.append({"id": "new", "files": [], "meta": [], "title": "t"})
        payload = self.store.list(10)
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["items"][0]["id"], "new")
        backups = list(self.path.parent.glob(".history.corrupt-*.json"))
        self.assertEqual(len(backups), 1, "非法 UTF-8 历史必须先备份为 .history.corrupt-*.json")
        self.assertEqual(backups[0].read_bytes(), bad)

    def test_list_on_invalid_utf8_is_empty_not_crash(self):
        self.path.write_bytes(b"\xff\xfe")
        self.assertEqual(self.store.list(10)["total"], 0)
        self.assertEqual(len(list(self.path.parent.glob(".history.corrupt-*.json"))), 1)


class NumberParseGuardTests(unittest.TestCase):
    """A1：畸形超大数字参数返回 400，而不是 OverflowError → 500。"""

    def test_parse_int_huge_float_suffix_is_400(self):
        from toolbox.helpers import parse_int

        with self.assertRaises(ToolError) as ctx:
            parse_int("1" + "0" * 400 + ".0", "质量")
        assert_tool_error(self, ctx, status=400, code="invalid_field")

    def test_parse_int_huge_digits_is_400(self):
        from toolbox.helpers import parse_int

        with self.assertRaises(ToolError) as ctx:
            parse_int("9" * 5000, "宽度")
        assert_tool_error(self, ctx, status=400, code="invalid_field")

    def test_parse_float_overflow_is_400(self):
        from toolbox.helpers import parse_float

        with self.assertRaises(ToolError) as ctx:
            parse_float("1" + "0" * 400 + ".0", "帧率")
        assert_tool_error(self, ctx, status=400, code="invalid_field")

    def test_normal_values_still_parse(self):
        from toolbox.helpers import parse_float, parse_int

        self.assertEqual(parse_int("3.0", "份数"), 3)
        self.assertEqual(parse_int(" 42 ", "宽度"), 42)
        self.assertEqual(parse_float("2.5", "时长"), 2.5)


class JsonBodyGuardTests(unittest.TestCase):
    """A3：JSON 数组/标量体 → 400 invalid_body，不得 AttributeError 500。"""

    @classmethod
    def setUpClass(cls):
        cls.client = make_client()

    def _assert_invalid_body(self, path: str, payload):
        resp = self.client.post(path, json=payload)
        self.assertEqual(
            resp.status_code, 400, "%s 收到 JSON 数组体应 400，实际 %s" % (path, resp.status_code)
        )
        body = resp.get_json() or {}
        self.assertFalse(body.get("ok"))
        self.assertEqual(body.get("code"), "invalid_body")
        self.assertTrue(
            any("\u4e00" <= ch <= "\u9fff" for ch in body.get("error") or ""),
            "错误文案应为中文：%r" % body.get("error"),
        )

    def test_qrcode_array_body(self):
        self._assert_invalid_body("/api/tools/qrcode", [{"text": "hi"}])

    def test_markdown_array_body(self):
        self._assert_invalid_body("/api/tools/markdown-preview", ["# hi"])

    def test_reveal_array_body(self):
        self._assert_invalid_body("/api/reveal", ["/api/files/media/x.png"])

    def test_model_switch_array_body(self):
        self._assert_invalid_body("/api/model", ["base"])

class StorageCleanRouteGuardTests(unittest.TestCase):
    """A2：破坏性清理端点解析失败/缺 targets 必须 400，绝不隐式按「全部」清理。"""

    @classmethod
    def setUpClass(cls):
        cls.client = make_client()

    def _assert_400(self, resp, code: str):
        self.assertEqual(resp.status_code, 400, resp.get_data(as_text=True)[:500])
        body = resp.get_json() or {}
        self.assertFalse(body.get("ok"))
        self.assertEqual(body.get("code"), code)
        self.assertTrue(
            any("\u4e00" <= ch <= "\u9fff" for ch in body.get("error") or "")
        )

    def test_truncated_json_body_is_400_and_does_not_clean(self):
        with mock.patch.object(storage, "clean_storage") as clean_mock:
            resp = self.client.post(
                "/api/storage/clean",
                data='{"targets": ["uploads"]',
                content_type="application/json",
            )
        self._assert_400(resp, "invalid_body")
        clean_mock.assert_not_called()

    def test_form_encoded_body_is_400(self):
        with mock.patch.object(storage, "clean_storage") as clean_mock:
            resp = self.client.post(
                "/api/storage/clean",
                data="targets=uploads",
                content_type="application/x-www-form-urlencoded",
            )
        self._assert_400(resp, "invalid_body")
        clean_mock.assert_not_called()

    def test_empty_body_is_400(self):
        with mock.patch.object(storage, "clean_storage") as clean_mock:
            resp = self.client.post(
                "/api/storage/clean", data=b"", content_type="application/json"
            )
        self._assert_400(resp, "missing_targets")
        clean_mock.assert_not_called()

    def test_missing_targets_key_is_400(self):
        with mock.patch.object(storage, "clean_storage") as clean_mock:
            resp = self.client.post("/api/storage/clean", json={})
        self._assert_400(resp, "missing_targets")
        clean_mock.assert_not_called()

    def test_valid_targets_reaches_clean_storage(self):
        fake = {"kind": "fields", "fields": []}
        with mock.patch.object(storage, "clean_storage", return_value=fake) as clean_mock:
            resp = self.client.post("/api/storage/clean", json={"targets": ["uploads"]})
        self.assertEqual(resp.status_code, 200)
        clean_mock.assert_called_once_with(["uploads"], None)
        with mock.patch.object(storage, "clean_storage", return_value=fake) as clean_mock:
            resp = self.client.post("/api/storage/clean", json={"targets": []})
        self.assertEqual(resp.status_code, 200)
        clean_mock.assert_called_once_with([], None)


class DeleteOrderTests(_StorageFixture):
    """A5：先删文件再修正历史；删除失败时历史引用必须保持原样。"""

    def test_unlink_failure_keeps_history(self):
        self.write_file("documents", "a.pdf")
        self.add_history(_file_ref("documents", "a.pdf"))
        with mock.patch.object(Path, "unlink", side_effect=OSError("文件被占用")):
            with self.assertRaises(ToolError) as ctx:
                storage.delete_output_file("documents", "a.pdf")
        assert_tool_error(self, ctx, status=500, code="delete_failed")
        self.assertTrue((self.dirs["documents"] / "a.pdf").is_file(), "删除失败时文件应保留")
        payload = self.store.list(10)
        self.assertEqual(payload["total"], 1)
        self.assertEqual(
            len(payload["items"][0]["files"]), 1, "删除失败时历史引用不得被移除"
        )

    def test_successful_delete_removes_reference(self):
        self.write_file("documents", "a.pdf")
        self.write_file("documents", "b.pdf")
        self.add_history(_file_ref("documents", "a.pdf"), _file_ref("documents", "b.pdf"))
        data = storage.delete_output_file("documents", "a.pdf")
        self.assertFalse((self.dirs["documents"] / "a.pdf").exists())
        kept = self.store.list(10)["items"]
        self.assertEqual(len(kept), 1)
        self.assertEqual([item["name"] for item in kept[0]["files"]], ["b.pdf"])
        self.assertEqual(data["kind"], "data")
        self.assertIsInstance(data["files"], list)


class PdfLongTokenTests(unittest.TestCase):
    """A6：超长数字页码/份数 token → 400，不得 ValueError → 500。"""

    @classmethod
    def setUpClass(cls):
        from toolbox.blueprints import pdf as pdf_mod

        cls.pdf_mod = pdf_mod
        cls.client = make_client()

    def test_parse_page_groups_long_token_400(self):
        with self.assertRaises(ToolError) as ctx:
            self.pdf_mod._parse_page_groups("9" * 5000, 10)
        assert_tool_error(self, ctx, status=400, code="invalid_pages")

    def test_parse_page_groups_long_range_400(self):
        with self.assertRaises(ToolError) as ctx:
            self.pdf_mod._parse_page_groups("9" * 5000 + "-10", 10)
        assert_tool_error(self, ctx, status=400, code="invalid_pages")

    def test_split_parts_long_token_route_400(self):
        sample = ROOT / "tests" / "fixtures" / "sample.pdf"
        if not sample.is_file():
            self.skipTest("缺少 tests/fixtures/sample.pdf")
        with sample.open("rb") as handle:
            resp = self.client.post(
                "/api/pdf/split",
                data={
                    "file": (io.BytesIO(handle.read()), "sample.pdf"),
                    "mode": "parts",
                    "pages": "9" * 5000,
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(resp.status_code, 400, resp.get_data(as_text=True)[:500])
        self.assertEqual((resp.get_json() or {}).get("code"), "invalid_parts")


class ImageOutputBudgetTests(unittest.TestCase):
    def test_batch_pixel_limit_prevents_decoding_the_next_image(self):
        from PIL import Image

        payload = io.BytesIO()
        with Image.new("RGB", (20, 20)) as source:
            source.save(payload, format="PNG")
        files = [(io.BytesIO(payload.getvalue()), name) for name in ("one.png", "two.png")]
        with mock.patch.object(config, "IMAGE_PDF_PIXEL_LIMIT", 600):
            response = make_client().post("/api/image/to-pdf", data={"file": files})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json["code"], "image_too_many_pixels")


class PdfImageOutputTests(unittest.TestCase):
    def setUp(self):
        self.client = make_client()

    def submit(self, endpoint, content, filename, **fields):
        response = self.client.post(endpoint, data={"file": (io.BytesIO(content), filename), **fields})
        self.assertEqual(response.status_code, 200, response.json)
        return response.json["data"]

    def download(self, result, index=0):
        response = self.client.get(result["files"][index]["url"])
        self.addCleanup(response.close)
        return io.BytesIO(response.data)

    def test_png_conversion_and_resize_keep_print_metadata(self):
        from PIL import Image, ImageCms

        icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        payload = io.BytesIO()
        with Image.new("RGB", (300, 200)) as image:
            image.save(payload, "PNG", dpi=(75, 125), icc_profile=icc)
        for route, fields in (("convert", {"format": "jpg"}), ("resize", {"percent": "50"})):
            with self.subTest(route=route):
                data = self.submit(f"/api/image/{route}", payload.getvalue(), "source.png", **fields)
                with Image.open(self.download(data)) as image:
                    self.assertEqual(image.info["icc_profile"], icc)
                    self.assertAlmostEqual(image.info["dpi"][0], 75, delta=0.1)
                    self.assertAlmostEqual(image.info["dpi"][1], 125, delta=0.1)

    def test_image_pdf_can_follow_original_dpi_or_fixed_paper(self):
        from PIL import Image
        from pypdf import PdfReader

        buffers = []
        for dpi in (100, 200):
            payload = io.BytesIO()
            with Image.new("RGB", (2 * dpi, dpi), "white") as image:
                image.save(payload, "PNG", dpi=(dpi, dpi))
            buffers.append(payload.getvalue())
        for paper, expected in (("source", (144, 72)), ("a4", (595.276, 841.89)), ("letter", (612, 792))):
            with self.subTest(paper=paper):
                files = [(io.BytesIO(content), f"scan-{i}.png") for i, content in enumerate(buffers)]
                response = self.client.post("/api/image/to-pdf", data={"file": files, "paper": paper})
                self.assertEqual(response.status_code, 200, response.json)
                with PdfReader(self.download(response.json["data"])) as reader:
                    self.assertEqual(len(reader.pages), 2)
                    for page in reader.pages:
                        self.assertAlmostEqual(float(page.mediabox.width), expected[0], delta=0.1)
                        self.assertAlmostEqual(float(page.mediabox.height), expected[1], delta=0.1)

    def test_large_pdf_can_export_a_range_and_smaller_parts(self):
        from pypdf import PdfReader, PdfWriter

        source = io.BytesIO()
        writer = PdfWriter()
        for _ in range(config.PDF_PAGE_LIMIT + 1):
            writer.add_blank_page(width=100, height=100)
        writer.write(source)
        total = config.PDF_PAGE_LIMIT + 1
        part = self.submit("/api/pdf/split", source.getvalue(), "large.pdf", mode="range", pages=f"{total-1}-{total}")
        with PdfReader(self.download(part)) as reader:
            self.assertEqual(len(reader.pages), 2)
        parts = self.submit("/api/pdf/split", source.getvalue(), "large.pdf", mode="parts", pages="2")
        self.assertEqual([file["pages"] for file in parts["files"]], [total - total // 2, total // 2])

    def test_pdf_reorder_keeps_original_page_labels(self):
        from pypdf import PdfReader, PdfWriter

        source = io.BytesIO()
        writer = PdfWriter()
        for _ in range(3):
            writer.add_blank_page(width=100, height=100)
        writer.set_page_label(0, 1, style="/r")
        writer.set_page_label(2, 2, style="/D", start=1)
        writer.write(source)
        pages = json.dumps([{"page": 3}, {"page": 1, "rotation": 90}])
        data = self.submit("/api/pdf/pages", source.getvalue(), "labels.pdf", pages=pages)
        with PdfReader(self.download(data)) as reader:
            self.assertEqual(reader.page_labels, ["1", "i"])
            self.assertEqual(reader.pages[1].rotation, 90)

    def test_scanned_pdf_without_ocr_does_not_export_empty_text(self):
        from PIL import Image

        source = io.BytesIO()
        with Image.new("RGB", (30, 20), "white") as image:
            image.save(source, "PDF")
        data = self.submit("/api/pdf/extract-text", source.getvalue(), "scan.pdf")
        self.assertEqual(data["files"], [])
        self.assertEqual(data["pages_without_text"], [1])
        self.assertEqual(data["ocr_pages"], [])
        self.assertTrue(data["warnings"])

    def test_scan_compression_is_opt_in_and_keeps_bookmark_and_labels(self):
        import random

        from PIL import Image
        from pypdf import PdfReader, PdfWriter

        photo = io.BytesIO()
        with Image.frombytes("RGB", (250, 200), random.Random(7).randbytes(250 * 200 * 3)) as image:
            image.save(photo, "PDF", quality=98)
        source = io.BytesIO()
        writer = PdfWriter(clone_from=photo)
        writer.add_outline_item(title="Scan", page_number=0)
        writer.set_page_label(0, 0, style="/r")
        writer.write(source)
        original = source.getvalue()
        lossless = self.submit("/api/pdf/compress", original, "scan.pdf")
        self.assertEqual(self.download(lossless).getvalue(), original)
        compressed = self.submit("/api/pdf/compress", original, "scan.pdf", profile="balanced")
        payload = self.download(compressed)
        self.assertLess(len(payload.getvalue()), len(original) // 2)
        with PdfReader(payload) as reader:
            self.assertEqual(reader.outline[0].title, "Scan")
            self.assertEqual(reader.page_labels, ["i"])
            self.assertEqual(len(reader.pages[0].images), 1)


class TranscribeAdmissionTests(unittest.TestCase):
    def test_capacity_error_drops_saved_upload(self):
        from toolbox.blueprints import transcribe

        with (
            mock.patch.object(whisper_service, "package_available", return_value=True),
            mock.patch.object(whisper_service, "model_is_cached", return_value=True),
            mock.patch.object(transcribe, "_probe_duration", return_value=3),
            mock.patch.object(jobs, "create", side_effect=ToolError("已满", "too_many_tasks", 503)),
        ):
            response = make_client().post(
                "/api/transcribe", data={"file": (io.BytesIO(b"sample"), "queued.wav")}
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(storage.storage_summary()["uploads"]["files"], 0)

    def test_failed_worker_start_drops_job_and_upload(self):
        from toolbox.blueprints import transcribe

        started_with = jobs.count()
        with (
            mock.patch.object(whisper_service, "package_available", return_value=True),
            mock.patch.object(whisper_service, "model_is_cached", return_value=True),
            mock.patch.object(transcribe, "_probe_duration", return_value=3),
            mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("no threads")),
        ):
            response = make_client().post(
                "/api/transcribe", data={"file": (io.BytesIO(b"sample"), "queued.wav")}
            )
        self.assertEqual(response.status_code, 500)
        self.assertEqual(jobs.count(), started_with)
        self.assertEqual(storage.storage_summary()["uploads"]["files"], 0)


class TranscribeStatusRetentionTests(unittest.TestCase):
    """A4：done 任务重复轮询返回同一 result，不再首次轮询就删除。"""

    @classmethod
    def setUpClass(cls):
        cls.client = make_client()

    def test_done_task_survives_repeated_polls(self):
        jobs.clear()
        result = {"kind": "transcript", "files": [{"name": "a.txt"}], "text": "hi"}
        jobs.create("qa-done", {"model": "base", "duration": 2.0})
        jobs.update("qa-done", status="done", result=result)
        try:
            first = self.client.get("/api/transcribe/qa-done")
            second = self.client.get("/api/transcribe/qa-done")
            self.assertEqual(first.status_code, 200, first.get_data(as_text=True))
            self.assertEqual(second.status_code, 200)
            d1 = first.get_json()["data"]
            d2 = second.get_json()["data"]
            self.assertEqual(d1["status"], "done")
            self.assertEqual(d1["result"], d2["result"])
            self.assertIsNotNone(jobs.get("qa-done"), "done 任务应由 TTL 回收而非首次轮询删除")
        finally:
            jobs.remove("qa-done")

    def test_unknown_task_still_404(self):
        jobs.remove("qa-missing")
        resp = self.client.get("/api/transcribe/qa-missing")
        self.assertEqual(resp.status_code, 404)


class DocEmptyDocumentTests(unittest.TestCase):
    """H2：0 字节文档 → 400 invalid_doc（而不是 pandoc 的 process_failed 500）。"""

    @classmethod
    def setUpClass(cls):
        cls.client = make_client()

    def test_empty_docx_returns_400(self):
        from toolbox.blueprints import documents as documents_mod

        with tempfile.TemporaryDirectory(prefix="toolbox-unit-empty-doc-") as tmp:
            empty = Path(tmp) / "empty.docx"
            empty.write_bytes(b"")
            outputs = Path(tmp) / "output" / "documents"
            outputs.mkdir(parents=True)
            with mock.patch.object(
                documents_mod.capabilities, "require_engine", lambda *a, **k: None
            ), mock.patch.object(
                documents_mod.storage, "save_upload", lambda *a, **k: empty
            ), mock.patch.dict(
                documents_mod.storage.config.OUTPUT_DIRS,
                {"documents": outputs},
                clear=False,
            ):
                resp = self.client.post(
                    "/api/doc/convert",
                    data={"file": (io.BytesIO(b""), "empty.docx"), "format": "md"},
                    content_type="multipart/form-data",
                )
        self.assertEqual(resp.status_code, 400, resp.get_data(as_text=True)[:500])
        self.assertEqual((resp.get_json() or {}).get("code"), "invalid_doc")


# ================================================================== TESSDATA 扩展路径
class TessdataPathTests(unittest.TestCase):
    """task-10：OCR 语言包目录优先级与 TESSDATA_PREFIX 三态。"""

    def test_tessdata_dirs_prefer_user_data_dir(self):
        self.assertEqual(config.TESSDATA_DIRS[0], config.DATA_DIR / "bin" / "tessdata")

    def test_tessdata_dirs_order(self):
        self.assertEqual(
            list(config.TESSDATA_DIRS),
            [
                config.DATA_DIR / "bin" / "tessdata",
                config.COMPONENTS_DIR / "bin" / "tessdata",
                config.COMPONENTS_DIR / "tessdata",
                config.APP_DIR / "bin" / "tessdata",
            ],
        )

    def test_configure_environment_prepends_engine_paths_once(self):
        import toolbox as toolbox_pkg

        with tempfile.TemporaryDirectory(prefix="toolbox-unit-path-") as tmp:
            bundled = Path(tmp) / "app bin"
            components = Path(tmp) / "component bin"
            bundled.mkdir()
            components.mkdir()
            system = str(Path(tmp) / "system bin")
            path = os.pathsep.join([system, str(bundled)])
            with (
                mock.patch.object(config, "BIN_DIRS", [bundled, components, Path(tmp) / "missing"]),
                mock.patch.dict(os.environ, {"PATH": path, "TESSDATA_PREFIX": "custom"}),
            ):
                toolbox_pkg._configure_environment()
                toolbox_pkg._configure_environment()
                self.assertEqual(
                    os.environ["PATH"].split(os.pathsep),
                    [str(bundled), str(components), system],
                )
                self.assertEqual(os.environ["TESSDATA_PREFIX"], "custom")

    def test_configure_environment_sets_prefix_when_unset(self):
        import toolbox as toolbox_pkg

        with tempfile.TemporaryDirectory(prefix="toolbox-unit-tessdata-") as tmp:
            tessdata = Path(tmp) / "tessdata"
            tessdata.mkdir()
            with mock.patch.object(config, "TESSDATA_DIR", tessdata), mock.patch.dict(
                os.environ, {}, clear=False
            ):
                os.environ.pop("TESSDATA_PREFIX", None)
                toolbox_pkg._configure_environment()
                self.assertEqual(os.environ.get("TESSDATA_PREFIX"), str(tessdata))

    def test_configure_environment_respects_existing_prefix(self):
        import toolbox as toolbox_pkg

        with tempfile.TemporaryDirectory(prefix="toolbox-unit-tessdata-") as tmp:
            tessdata = Path(tmp) / "tessdata"
            tessdata.mkdir()
            with mock.patch.object(config, "TESSDATA_DIR", tessdata), mock.patch.dict(
                os.environ, {"TESSDATA_PREFIX": "D:/custom/tessdata"}, clear=False
            ):
                toolbox_pkg._configure_environment()
                self.assertEqual(os.environ.get("TESSDATA_PREFIX"), "D:/custom/tessdata")

    def test_configure_environment_skips_when_tessdata_dir_missing(self):
        import toolbox as toolbox_pkg

        with mock.patch.object(config, "TESSDATA_DIR", None), mock.patch.dict(
            os.environ, {}, clear=False
        ):
            os.environ.pop("TESSDATA_PREFIX", None)
            toolbox_pkg._configure_environment()
            self.assertNotIn("TESSDATA_PREFIX", os.environ)


class TesseractLanguagesTessdataTests(unittest.TestCase):
    """task-10：--list-langs 在未设置环境变量时带上 config.TESSDATA_DIR。"""

    def test_list_langs_passes_tessdata_prefix_to_subprocess(self):
        captured = {}

        class _Result:
            stdout = "List of available languages in /tmp/tessdata (2):\neng\nchi_sim\n"
            stderr = ""
            returncode = 0

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["env"] = kwargs.get("env")
            return _Result()

        with tempfile.TemporaryDirectory(prefix="toolbox-unit-tessdata-") as tmp:
            tessdata = Path(tmp) / "tessdata"
            tessdata.mkdir()
            with mock.patch.object(
                capabilities, "_which", return_value="tesseract"
            ), mock.patch.object(
                capabilities, "run", side_effect=fake_run
            ), mock.patch.object(
                config, "TESSDATA_DIR", tessdata
            ), mock.patch.object(
                capabilities, "_lang_cache", {"ts": 0.0, "languages": None}
            ), mock.patch.dict(
                os.environ, {}, clear=False
            ):
                os.environ.pop("TESSDATA_PREFIX", None)
                languages = capabilities.tesseract_languages(force=True)

        self.assertIn("chi_sim", languages)
        self.assertIsNotNone(captured.get("env"), "未设置环境变量时应显式传入 TESSDATA_PREFIX")
        self.assertEqual(captured["env"].get("TESSDATA_PREFIX"), str(tessdata))


class EngineDiagnosticsTests(unittest.TestCase):
    def tearDown(self):
        capabilities.invalidate()

    def test_missing_broken_and_no_languages(self):
        with mock.patch.object(capabilities, "_which", return_value=None):
            data = capabilities.probe(force=True)
            self.assertEqual(capabilities.tesseract_languages(), [])
            missing = next(item for item in data["engines"] if item["id"] == "ffprobe")
            self.assertFalse(missing["found"])
            self.assertFalse(missing["available"])
        with mock.patch.object(capabilities, "_which", return_value="broken"), mock.patch.object(
            capabilities, "_run_version", return_value=""
        ):
            broken = capabilities.get_engine("ffprobe", force=True)
            self.assertTrue(broken["found"])
            self.assertFalse(broken["available"])
            self.assertIn("检查失败", broken["hint"])

    def test_filter_and_language_refresh(self):
        def answer(cmd, **kwargs):
            output = "eng" if "--list-langs" in cmd else " ... ass V->V Render ASS"
            return mock.Mock(returncode=0, stdout=output, stderr="")

        with mock.patch.object(capabilities, "_which", return_value="program"), mock.patch.object(
            capabilities, "validated_version", return_value="1.2"
        ), mock.patch.object(capabilities, "run", side_effect=answer) as runner:
            first = capabilities.probe(force=True)
            self.assertFalse(capabilities.get_engine("ffmpeg")["subtitles"])
            self.assertEqual(capabilities.get_engine("tesseract")["languages"], ["eng"])
            first["engines"].clear()
            self.assertEqual(len(capabilities.probe()["engines"]), 5)
            self.assertEqual(runner.call_count, 2)
            runner.side_effect = lambda cmd, **kw: mock.Mock(
                returncode=0, stderr="", stdout="chi_sim" if "--list-langs" in cmd else " ... subtitles V->V Render"
            )
            self.assertTrue(capabilities.get_engine("ffmpeg", force=True)["subtitles"])
            self.assertEqual(capabilities.tesseract_languages(), ["chi_sim"])
        with mock.patch.object(capabilities, "_which", return_value=None):
            self.assertEqual(capabilities.get_engine("tesseract", force=True)["languages"], [])
            self.assertEqual(capabilities.tesseract_languages(), [])


class FavoritePreferencesTests(unittest.TestCase):
    def test_favorites_accept_ordered_unique_tool_ids_and_empty_list(self):
        from toolbox.preferences import valid

        self.assertTrue(valid("favorites", ["qrcode", "pdf-merge"]))
        self.assertTrue(valid("favorites", []))
        for invalid in ["pdf", None, {}, ["../x"], ["x", "x"], [1], [[]], ["a%d" % i for i in range(65)]]:
            self.assertFalse(valid("favorites", invalid), invalid)


if __name__ == "__main__":
    unittest.main(verbosity=2)




