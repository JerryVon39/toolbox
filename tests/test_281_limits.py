"""HTTP port selection and multipart byte limits, including the desktop pipe."""

import contextlib
import hashlib
import io
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.test import EnvironBuilder

import launcher
from toolbox import config, create_app, desktop_server, storage


class PortTests(unittest.TestCase):
    def test_cli_override_and_range(self):
        with patch.dict(os.environ, TOOLBOX_PORT="invalid"), patch("toolbox.create_app"):
            parse = runpy.run_path(str(Path(launcher.__file__).with_name("app.py")))["_parse_args"]
            self.assertEqual(parse(["--port", "5055"]).port, 5055)
            with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
                parse([])
            self.assertIn("TOOLBOX_PORT", err.getvalue())
            for port in ("0", "-1", "65536", "bad", ""):
                with self.assertRaises(ValueError):
                    config.http_port(port)
            self.assertEqual(config.http_port("65535"), 65535)

    def test_only_launcher_http_reads_port(self):
        with (patch.dict(os.environ, TOOLBOX_PORT="invalid"),
              patch.object(launcher, "_setup_environment"),
              patch.object(launcher, "_load_config_module", return_value=config),
              patch.object(launcher, "_ensure_writable_dir"),
              patch.object(launcher, "_setup_logging"),
              patch.object(launcher, "_acquire_single_instance", return_value=True),
              patch.object(launcher, "reload_app_entry") as load):
            # No parent: reaching the pipe branch returns 2 without starting any server.
            self.assertEqual(launcher.main(["--desktop-pipe", "unused"]), 2)
            load.assert_called_once()
            with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
                launcher.main([])
            self.assertIn("TOOLBOX_PORT", err.getvalue())
            with patch.object(launcher, "_free_port", side_effect=StopIteration) as select:
                with self.assertRaises(StopIteration):
                    launcher.main(["--port", "5500"])
                select.assert_called_once_with(5500)


class UploadTests(unittest.TestCase):
    limit = 4096
    route = "/api/tools/checksum"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for scope in (
            patch.multiple(config, DATA_DIR=root, OUTPUT_DIR=root / "output", UPLOAD_DIR=root / "uploads",
                           OUTPUT_DIRS={name: root / "output" / name for name in config.CATEGORIES},
                           IS_PACKAGED=False, MULTIPART_OVERHEAD=1024),
            patch.object(storage, "history_store", storage.HistoryStore(root / "output/.history.json")),
        ):
            scope.start()
            self.addCleanup(scope.stop)
        self.addCleanup(storage._close_work_dirs)
        self.app = create_app({"TESTING": True, "MAX_CONTENT_LENGTH": self.limit})

    def body(self, *sizes):
        files = [(io.BytesIO(b"x" * size), "中文文件.bin") for size in sizes]
        builder = EnvironBuilder(path=self.route, method="POST", data={"file": files, "tool": "checksum"})
        with contextlib.closing(builder) as request:
            environ = request.get_environ()
            return environ["CONTENT_TYPE"], environ["wsgi.input"].read()

    def test_exact_single_and_combined_boundaries(self):
        client = self.app.test_client()
        for sizes, status in [((4096,), 200), ((4097,), 413), ((4095, 1), 200), ((2048, 2049), 413)]:
            with self.subTest(sizes=sizes):
                content_type, body = self.body(*sizes)
                self.assertGreater(len(body), self.limit)
                response = client.post(self.route, data=body, content_type=content_type)
                self.assertEqual(response.status_code, status, response.json)
                if status == 200:
                    expected = hashlib.sha256(b"x" * sizes[0]).hexdigest()
                    self.assertEqual(response.json["data"]["digests"]["sha256"], expected)
                else:
                    self.assertEqual(response.json["code"], "file_too_large")

    def test_allowance_excludes_non_multipart_and_has_a_ceiling(self):
        client = self.app.test_client()
        for mime, length in [("application/json", 4097), ("multipart/form-data; boundary=qa", 5121)]:
            response = client.post(self.route, data=b"x" * length, content_type=mime)
            self.assertEqual(response.status_code, 413)

    def dispatch(self, body, headers, method="POST", path=route):
        request = {"method": method, "path": path, "token": "test", "headers": list(headers.items())}
        frames = iter([json.dumps(request).encode(), b"\1" + body, b"\0"])
        result = []

        class Pipe:
            def recv_bytes(self, limit):
                frame = next(frames)
                assert len(frame) <= limit
                return frame

            def send_bytes(self, data):
                result.append(data[4:])

        desktop_server._dispatch(self.app, Pipe(), "test")
        return json.loads(result[0])["status"]

    def test_pipe_and_staged_webview_uploads(self):
        key = "1" * 32
        for size, status in ((4096, 200), (4097, 413)):
            content_type, body = self.body(size)
            headers = {"Content-Type": content_type}
            self.assertEqual(self.dispatch(body, headers), status)
            for offset in range(0, len(body), 1024):
                self.assertEqual(self.dispatch(body[offset:offset + 1024], {"X-Toolbox-Offset": str(offset)},
                                               "PUT", "/_toolbox/upload/" + key), 204)
            headers.update({"X-Toolbox-Upload": key, "X-Toolbox-Upload-Length": str(len(body))})
            self.assertEqual(self.dispatch(b"", headers), status)
            self.assertFalse(list(config.UPLOAD_DIR.rglob("desktop-upload-*")))
