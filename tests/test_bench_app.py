# -*- coding: utf-8 -*-
"""v1.0.29：基线测量工具（tools/bench_app.py）的安全边界与输出。

不启动应用、不联网：只测纯函数与环境构造。真正启动的那部分由开发者手动跑
（``python tools/bench_app.py``），单测里绝不拉起桌宠。
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_bench():
    path = os.path.join(ROOT, "tools", "bench_app.py")
    spec = importlib.util.spec_from_file_location("bench_app_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BenchEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.bench = _load_bench()

    def test_child_data_dir_is_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.bench._child_env(tmp)
            self.assertEqual(env["LOCALAPPDATA"], tmp)
            self.assertNotIn(self.bench.MARK_ENV, env)

    def test_mark_is_only_set_explicitly(self):
        with tempfile.TemporaryDirectory() as tmp:
            mark = os.path.join(tmp, "ready.json")
            env = self.bench._child_env(tmp, mark)
            self.assertEqual(env[self.bench.MARK_ENV], mark)

    def test_mark_file_is_read_as_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ready.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"pid": 1}, handle)
            self.assertEqual(self.bench._read_mark(path), {"pid": 1})
            self.assertIsNone(self.bench._read_mark(os.path.join(tmp, "missing.json")))


class BenchRenderTests(unittest.TestCase):
    def setUp(self):
        self.bench = _load_bench()

    def test_startup_render(self):
        text = self.bench.render({
            "startup_seconds": 3.5, "rss_mb": 252.0,
            "idle_cpu_percent": 0.4, "idle_seconds": 10.0,
        })
        self.assertIn("启动到界面可见：3.50 秒", text)
        self.assertIn("252 MB", text)
        self.assertIn("空闲 CPU：0.4%", text)

    def test_asr_render(self):
        text = self.bench.render({
            "load_seconds": 2.1, "process_seconds": 2.4,
            "rss_before_mb": 20.0, "rss_after_mb": 325.0, "rss_delta_mb": 305.0,
        })
        self.assertIn("转写模型加载：2.10 秒", text)
        self.assertIn("内存增量：305 MB", text)

    def test_error_render_includes_hint(self):
        text = self.bench.render({"error": "已有实例", "hint": "先退出桌宠"})
        self.assertIn("失败：已有实例", text)
        self.assertIn("先退出桌宠", text)


if __name__ == "__main__":
    unittest.main()
