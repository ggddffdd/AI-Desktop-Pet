import os
import tempfile
import unittest
import zipfile
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app.chat_panel import ChatPanel, FileReadWorker

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


class ChatFileAttachmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.chat = ChatPanel({
            "ai": {},
            "agent": {},
            "system": {"enable_env_awareness": False},
        })
        self.docx = os.path.join(self.tmp.name, "附件.docx")
        with zipfile.ZipFile(self.docx, "w") as zf:
            zf.writestr(
                "word/document.xml",
                '<w:document xmlns:w="%s"><w:body><w:p><w:r>'
                '<w:t>附件正文</w:t></w:r></w:p></w:body></w:document>' % W,
            )

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def test_pending_docx_is_read_as_attachment(self):
        self.chat.pending_files = [self.docx]
        blocks, notes = self.chat._read_pending_files()
        self.assertEqual(notes, [])
        self.assertEqual(len(blocks), 1)
        self.assertIn("【文件：附件.docx】", blocks[0])
        self.assertIn("附件正文", blocks[0])
        self.assertEqual(self.chat.pending_files, [])


class DeferredPrefetchSendTests(unittest.TestCase):
    """v0.99.0：预读未完成时不阻塞主线程，挂起发送、信号回来自动续跑。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.chat = ChatPanel({
            "ai": {},
            "agent": {},
            "system": {"enable_env_awareness": False},
        })
        self.txt = os.path.join(self.tmp.name, "a.txt")
        with open(self.txt, "w", encoding="utf-8") as f:
            f.write("hello")

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def _running_worker(self):
        """造一个 isRunning()=True、但绝不真启动线程的假 worker。"""
        w = mock.Mock(spec=FileReadWorker)
        w.paths = [self.txt]
        w.isRunning.return_value = True
        return w

    def test_prefetch_ready_tristate(self):
        # 无待发文件 → None（无需等待）
        self.assertIsNone(self.chat._prefetch_ready())
        # worker 在跑、无缓存 → False（仍在预读）
        w = self._running_worker()
        self.chat.pending_files = [self.txt]
        self.chat.file_read_worker = w
        self.assertIs(self.chat._prefetch_ready(), False)
        # 缓存就绪 → True
        self.chat._prefetched = ([self.txt], ["【文件：a.txt】\nhello"], [])
        self.assertIs(self.chat._prefetch_ready(), True)
        # worker 已结束、无缓存 → None（同步读兜底，绝不 wait）
        self.chat._prefetched = None
        w.isRunning.return_value = False
        self.assertIsNone(self.chat._prefetch_ready())

    def test_send_defers_without_wait_and_keeps_state(self):
        """预读未完成时 send 立即返回，不 wait、不消费 input/voice_hint/pending_files。"""
        w = self._running_worker()
        self.chat.pending_files = [self.txt]
        self.chat.file_read_worker = w
        self.chat.input.setText("请分析附件")
        self.chat._pending_voice_hint = "语音复核提示"
        with mock.patch.object(self.chat, "_start_worker") as start:
            self.chat.send()
        w.wait.assert_not_called()          # 关键：绝不主线程死等
        start.assert_not_called()           # 没有真正发起模型请求
        self.assertTrue(self.chat._deferred_send)
        self.assertEqual(self.chat.input.text(), "请分析附件")  # 输入没被清空
        self.assertEqual(self.chat._pending_voice_hint, "语音复核提示")  # 提示没被消费
        self.assertEqual(self.chat.pending_files, [self.txt])           # 文件没被取走

    def test_prefetched_signal_auto_resumes(self):
        """预读完成信号回来后，用 singleShot(0) 把续跑推回主线程。"""
        w = self._running_worker()
        self.chat.pending_files = [self.txt]
        self.chat.file_read_worker = w
        self.chat._deferred_send = True
        with mock.patch.object(self.chat, "sender", return_value=w), \
             mock.patch("app.chat_panel.QTimer.singleShot") as single:
            self.chat._on_files_prefetched(["【文件：a.txt】\nhello"], [])
        single.assert_called_once_with(0, self.chat.send)
        self.assertFalse(self.chat._deferred_send)  # 挂起已消费
        self.assertEqual(self.chat._prefetched[0], [self.txt])

    def test_stale_prefetch_does_not_resume(self):
        """过时结果（换过文件）不得触发续跑，避免把旧文件发给新对话。"""
        w = self._running_worker()
        w.paths = [os.path.join(self.tmp.name, "old.txt")]
        self.chat.pending_files = [self.txt]
        self.chat._deferred_send = True
        with mock.patch.object(self.chat, "sender", return_value=w), \
             mock.patch("app.chat_panel.QTimer.singleShot") as single:
            self.chat._on_files_prefetched(["old"], [])
        single.assert_not_called()
        self.assertTrue(self.chat._deferred_send)  # 挂起仍在，等正确的结果

    def test_new_session_clears_deferred(self):
        """新对话作废挂起，防止旧文件读完后再误发。"""
        self.chat._deferred_send = True
        self.chat.start_new_session()
        self.assertFalse(self.chat._deferred_send)

    def test_add_files_clears_deferred(self):
        """换文件作废旧的挂起。"""
        self.chat._deferred_send = True
        self.chat.add_files([self.txt])
        self.assertFalse(self.chat._deferred_send)

    def test_stop_command_not_swallowed_by_prefetch(self):
        """停止/紧急指令不能被预读挂起吞掉（最高优先级）。"""
        w = self._running_worker()
        self.chat.pending_files = [self.txt]
        self.chat.file_read_worker = w
        self.chat.input.setText("停下")
        self.chat._deferred_send = True
        with mock.patch.object(self.chat, "_start_worker"):
            self.chat.send()
        # 停止词不走挂起分支（_deferred_send 被清零，继续进入 busy/停止处理）
        self.assertFalse(self.chat._deferred_send)
        w.wait.assert_not_called()

    def test_read_pending_has_no_blocking_wait(self):
        """源码判据：_read_pending_files 里不再有 wait(30000) 死等。"""
        import ast
        import inspect
        import textwrap
        src = textwrap.dedent(inspect.getsource(ChatPanel._read_pending_files))
        tree = ast.parse(src)
        # 只看 AST 里的实际调用，忽略 docstring 中提到的 "wait(30000)" 字样
        calls = [n.func.attr for n in ast.walk(tree)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
        self.assertNotIn("wait", calls)


if __name__ == "__main__":
    unittest.main()
