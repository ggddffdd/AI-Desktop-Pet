"""v0.72.0 聊天区 markdown 渲染。

模型输出是 markdown（**加粗**/## 标题/列表/```代码块```/引用），此前 append 只做
HTML 转义 + 换行，markdown 符号全部裸露（大哥反馈「聊天内容格式有点乱」）。改用
Qt 原生 QTextDocument.setMarkdown 渲染成富文本（无新依赖）。本测试只测渲染核心
`_render_markdown`（纯静态方法，隔离可测）；append/流式块的集成由真机对话验证。
"""

import unittest

from PySide6.QtWidgets import QApplication

from app.chat_panel import ChatPanel


class MarkdownRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # QTextDocument 需要 QApplication，否则可能段错误。
        cls.app = QApplication.instance() or QApplication([])

    def test_render_heading_bold_and_body_stripped(self):
        html = ChatPanel._render_markdown("# 标题\n**加粗** 文字")
        self.assertIn("标题", html)
        self.assertIn("加粗", html)
        self.assertIn("700", html)  # Qt 加粗 = font-weight:700
        # 剥壳：不应残留 html/body 标签
        self.assertNotIn("<html", html.lower())
        self.assertNotIn("<body", html.lower())

    def test_render_list_and_code_block(self):
        html = ChatPanel._render_markdown("- 甲\n- 乙\n\n```\ncode line\n```")
        self.assertIn("<ul", html)
        self.assertIn("<li", html)
        self.assertIn("<pre", html)
        self.assertIn("code line", html)

    def test_render_inline_code_kept(self):
        html = ChatPanel._render_markdown("用 `pip install` 安装")
        self.assertIn("pip install", html)

    def test_render_link_kept(self):
        html = ChatPanel._render_markdown("[文档](https://example.com)")
        self.assertIn("https://example.com", html)

    def test_render_quote_not_lost(self):
        html = ChatPanel._render_markdown("> 引用内容")
        self.assertIn("引用内容", html)

    def test_render_plain_text_preserved(self):
        html = ChatPanel._render_markdown("普通文字没有格式")
        self.assertIn("普通文字没有格式", html)

    def test_render_empty_and_none_return_empty(self):
        self.assertEqual(ChatPanel._render_markdown(""), "")
        self.assertEqual(ChatPanel._render_markdown(None), "")
        self.assertEqual(ChatPanel._render_markdown("   \n  "), "")

    def test_render_does_not_drop_content_on_long_mixed(self):
        # 混排长文本：内容必须都在，不被截断或丢失。
        text = "# 标题\n\n正文段落\n\n- 项1\n- 项2\n\n**重点** 和 *斜体*\n\n```\nx=1\n```"
        html = ChatPanel._render_markdown(text)
        for needle in ("标题", "正文段落", "项1", "项2", "重点", "斜体", "x=1"):
            self.assertIn(needle, html)


if __name__ == "__main__":
    unittest.main()
