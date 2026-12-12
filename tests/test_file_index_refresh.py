# -*- coding: utf-8 -*-
"""v1.0.30：正文索引默认 1500 + 启动后空闲增量刷新的保护。

判据：
1. 每次正文索引默认处理 1500 个文件（原 400），上限仍是 5000；
2. 后台刷新只启动一次（重复调度不会并发跑两个索引）；
3. 刷新失败静默，不影响主程序。
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import file_index


class _SyncThread:
    """把后台线程改成同步执行，测试不依赖线程调度。"""

    def __init__(self, target=None, name=None, daemon=None, **_kwargs):
        self.target = target

    def start(self):
        self.target()


class _FakeIndex:
    instances = []

    def __init__(self, *args, **kwargs):
        self.ensured = False
        self.indexed = None
        self.closed = False
        _FakeIndex.instances.append(self)

    def ensure_indexed(self):
        self.ensured = True

    def index_content(self, max_files=None):
        self.indexed = max_files

    def close(self):
        self.closed = True


class ContentLimitTests(unittest.TestCase):
    def test_default_is_1500_with_5000_cap(self):
        self.assertEqual(file_index.CONTENT_DEFAULT_MAX_FILES, 1500)
        self.assertEqual(file_index.CONTENT_MAX_FILES_CAP, 5000)

    def test_index_content_default_comes_from_the_constant(self):
        import inspect

        signature = inspect.signature(file_index.FileIndex.index_content)
        self.assertEqual(signature.parameters["max_files"].default,
                         file_index.CONTENT_DEFAULT_MAX_FILES)


class BackgroundRefreshTests(unittest.TestCase):
    def setUp(self):
        file_index._refresh_started = False
        _FakeIndex.instances = []

    def tearDown(self):
        file_index._refresh_started = False

    def test_refresh_runs_once_and_indexes(self):
        with patch.object(file_index, "FileIndex", _FakeIndex), \
             patch.object(file_index.threading, "Thread", _SyncThread):
            self.assertTrue(file_index.refresh_in_background())
            self.assertFalse(file_index.refresh_in_background(), "只启动一次")
        self.assertEqual(len(_FakeIndex.instances), 1)
        index = _FakeIndex.instances[0]
        self.assertTrue(index.ensured)
        self.assertEqual(index.indexed, file_index.CONTENT_DEFAULT_MAX_FILES)
        self.assertTrue(index.closed)
        # 第二次调用返回 False，不产生第二个索引对象。
        self.assertEqual(len(_FakeIndex.instances), 1)

    def test_failure_is_swallowed_and_index_is_closed(self):
        class Boom(_FakeIndex):
            def ensure_indexed(self):
                raise RuntimeError("index locked")

        with patch.object(file_index, "FileIndex", Boom), \
             patch.object(file_index.threading, "Thread", _SyncThread):
            self.assertTrue(file_index.refresh_in_background())   # 不抛异常
        self.assertTrue(_FakeIndex.instances[0].closed)


if __name__ == "__main__":
    unittest.main()
