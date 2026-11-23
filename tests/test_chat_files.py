import os
import tempfile
import unittest
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app.chat_panel import ChatPanel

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


if __name__ == "__main__":
    unittest.main()
