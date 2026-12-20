"""服务端审查回归用例：python3 -m unittest discover -s tests -v

用真实 ThreadingHTTPServer + 本地模块，验证鉴权缓存、请求体校验、
数值归一化与 URL scheme 白名单等修复，不依赖第三方测试框架。
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server import server as srv  # noqa: E402


class ServerRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="df-test-")
        cls.orig = {k: getattr(srv, k) for k in ("CONFIG_DIR", "CONFIG_FILE", "HISTORY_FILE", "LOG_FILE")}
        srv.CONFIG_DIR = cls.tmp
        srv.CONFIG_FILE = os.path.join(cls.tmp, "config.json")
        srv.HISTORY_FILE = os.path.join(cls.tmp, "history.json")
        srv.LOG_FILE = os.path.join(cls.tmp, "server.log")
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.DownloadHandler)
        cls.httpd.daemon_threads = True
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        for k, v in cls.orig.items():
            setattr(srv, k, v)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        srv._config_cache["data"] = None
        srv._config_cache["mtime"] = 0.0
        srv._rate_limit_times.clear()
        with open(srv.CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"auth_token": "secret", "download_dir": self.tmp}, f)

    def request(self, path, token=None, method="GET", body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        r.add_header("Origin", "chrome-extension://abcdefghijklmnop")
        if token:
            r.add_header("Authorization", "Bearer " + token)
        if data is not None:
            r.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    def test_failed_config_save_does_not_disable_auth(self):
        """POST /config 保存失败时，不能因就地修改缓存 dict 而清空 auth_token。"""
        from unittest import mock

        self.assertEqual(self.request("/history")[0], 401)
        with mock.patch.object(srv, "save_config", return_value=False):
            status, _body = self.request(
                "/config", token="secret", method="POST", body={"auth_token": ""}
            )
            self.assertEqual(status, 500)
        # 磁盘与缓存都必须仍是原令牌；否则一次失败的配置更新就绕过全部鉴权
        self.assertEqual(srv.load_config()["auth_token"], "secret")
        self.assertEqual(self.request("/history")[0], 401)
        self.assertEqual(self.request("/ping")[1]["auth_required"], True)

    def test_config_get_does_not_mutate_cached_config(self):
        """GET /config 曾把缓存 dict 里的 auth_token pop 掉，导致鉴权整体失效。"""
        self.assertEqual(self.request("/ping")[1]["auth_required"], True)
        self.assertEqual(self.request("/history")[0], 401)
        status, body = self.request("/config", token="secret")
        self.assertEqual(status, 200)
        self.assertNotIn("auth_token", body)
        self.assertEqual(body["auth_enabled"], True)
        # 关键：缓存仍持有令牌，后续无 token 请求依旧 401
        self.assertEqual(self.request("/history")[0], 401)
        self.assertEqual(self.request("/ping")[1]["auth_required"], True)
        self.assertEqual(srv.load_config()["auth_token"], "secret")

    def test_config_update_does_not_persist_display_fields(self):
        status, _ = self.request("/config", token="secret", method="POST", body={"program": "curl"})
        self.assertEqual(status, 200)
        with open(srv.CONFIG_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        for key in ("status", "available_programs", "auth_enabled"):
            self.assertNotIn(key, saved)
        self.assertIn("auth_token", saved)

    def test_non_object_json_body_returns_400(self):
        for payload in ([1, 2], "hello", 42):
            status, body = self.request("/download", token="secret", method="POST", body=payload)
            self.assertEqual(status, 400, f"payload={payload!r}")
            self.assertIn("object", body["message"])

    def test_as_int_normalizes_strings(self):
        self.assertEqual(srv._as_int("100"), 100)
        self.assertEqual(srv._as_int("oops", 7), 7)
        self.assertEqual(srv._as_int(None, 3, 1), 3)
        self.assertEqual(srv._as_int(-5, 0, 0), 0)

    def test_build_command_accepts_string_speed_limit(self):
        """字符串限速曾让 `speed_limit > 0` 抛 TypeError 并断连。"""
        handler = srv.DownloadHandler
        cmd = handler._build_command(
            None,
            "https://example.com/a.zip",
            "wget",
            "",
            "",
            self.tmp,
            "100",
        )
        self.assertIsNotNone(cmd)
        self.assertIn("--limit-rate", cmd)

    def test_validate_url_scheme_requires_scheme(self):
        for url in ("//example.com/a.zip", "example.com/a.zip", "file:///etc/passwd"):
            with self.assertRaises(ValueError, msg=url):
                srv._validate_url_scheme(url)
        for url in ("https://example.com/a.zip", "http://example.com/a.zip"):
            srv._validate_url_scheme(url)

    def test_download_rejects_scheme_less_url(self):
        status, body = self.request(
            "/download", token="secret", method="POST", body={"url": "//example.com/a.zip", "program": "wget"}
        )
        self.assertEqual(status, 400)
        self.assertIn("scheme", body["message"])

    def test_tempfile_failure_does_not_raise_unbound_local(self):
        """mkstemp 失败时旧代码在 except 里引用未定义的 tmp_path。"""
        import tempfile as tf

        original = tf.mkstemp

        def boom(*_args, **_kwargs):
            raise OSError("disk full")

        tf.mkstemp = boom
        try:
            srv.save_config({"program": "wget"})
            srv.append_history_batch([{"url": "https://example.com", "status": "success"}])
        finally:
            tf.mkstemp = original


if __name__ == "__main__":
    unittest.main()


class ReviewFollowups(ServerRegression):
    """AI 评审意见对应的回归覆盖。"""

    def test_as_int_infinite_value_falls_back(self):
        self.assertEqual(srv._as_int(float("inf"), 7, 1), 7)
        self.assertEqual(srv._as_int(float("-inf"), 7, 1), 7)

    def test_config_save_reports_failure(self):
        import tempfile as tf
        original = tf.mkstemp
        def boom(*_args, **_kwargs):
            raise OSError("disk full")
        tf.mkstemp = boom
        try:
            self.assertFalse(srv.save_config({"program": "wget"}))
            self.assertFalse(srv.append_history_batch([{"url": "https://example.com"}]))
        finally:
            tf.mkstemp = original

    def test_config_update_returns_500_when_persist_fails(self):
        import tempfile as tf
        original = tf.mkstemp
        def boom(*_args, **_kwargs):
            raise OSError("disk full")
        tf.mkstemp = boom
        try:
            status, _ = self.request("/config", token="secret", method="POST", body={"program": "curl"})
            self.assertEqual(status, 500)
        finally:
            tf.mkstemp = original

    def test_cross_origin_and_content_type_are_rejected(self):
        payload = json.dumps({"url": "https://example.com/a.zip"}).encode()
        r = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/download", data=payload, method="POST")
        r.add_header("Origin", "https://evil.example")
        r.add_header("Content-Type", "text/plain")
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                self.fail(f"应拒绝跨站请求: {resp.status}")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 403)

        r2 = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/download", data=payload, method="POST")
        r2.add_header("Origin", "chrome-extension://abcdefghijklmnop")
        r2.add_header("Content-Type", "text/plain")
        r2.add_header("Authorization", "Bearer secret")
        try:
            with urllib.request.urlopen(r2, timeout=5) as resp:
                self.fail(f"应拒绝非 JSON Content-Type: {resp.status}")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 415)

    def test_negative_concurrent_limit_does_not_reject_all(self):
        from unittest import mock
        srv._tasks.clear()
        with mock.patch.object(srv.DownloadHandler, "_start_download",
                               return_value={"status": "success", "task_id": "x"}):
            status, body = self.request(
                "/download", token="secret", method="POST",
                body={"url": "https://example.com/a.zip", "concurrent_limit": -9},
            )
        self.assertNotEqual(status, 429, body)
        srv._tasks.clear()

    def test_reserve_task_slot_is_atomic(self):
        srv._tasks.clear()
        a = srv._reserve_task_slot(1)
        self.assertIsNotNone(a)
        self.assertIsNone(srv._reserve_task_slot(1))
        srv._release_task_slot(a)
        self.assertIsNotNone(srv._reserve_task_slot(1))
        srv._tasks.clear()

    def test_max_supported_retries_is_bounded(self):
        self.assertLessEqual(srv.MAX_SUPPORTED_RETRIES, 5)
