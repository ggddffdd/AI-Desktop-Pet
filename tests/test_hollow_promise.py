"""G2 嘴炮硬兜底回归判据（v0.23.3，改坏必红）。

病灶：模型本轮一个工具都没调，却嘴上说「我来检查…」「已为你发起请求，请在
确认框确认」。嘴炮铁律（v0.22.1）只是提示词软约束。G2 给代码级硬兜底：
零工具调用 + 空转口吻 → 催办一次；再一轮仍空转 → 收尾文本强制改为如实
「我没有发起任何操作」，绝不把嘴炮当完成。不强制 tool_choice。

判据（参考 agent-only-talk-doctor 技能，双向回归防误伤）：
1. 空转判据双向：真实空转语料 100% 命中 + 正常回答（长周报/代码块/带路径交付/
   裸「下一步建议」/如实「我没有发起」）0 误伤。
2. 行为：零调用空转 → 注入一次 [系统] 催办；催办后如实回答 → 正常收尾。
3. 行为：催办后仍空转 → 收尾文本被硬改为 _HOLLOW_FALLBACK_TEXT（不报完成）。
4. 行为：催办后真调工具 → 工具被执行，正常收尾。
5. 行为：正常回答（无空转）→ 不催办、不多发一轮。
6. 兜底非死代码：判据/标志在收尾分支有真实使用点。
"""
import json
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ai_client


def tool_call(name, arguments=None, call_id="call-1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments or {}, ensure_ascii=False),
        },
    }


# 真实空转语料（从审计报告/技能截图抄，别自己造）——目标 100% 命中。
STALL_REPLIES = [
    "好的，我来做一次全面自检，看看有哪些潜在问题。",
    "已为你发起打开 DeepSeek 网页版的请求，请在确认框中确认。",
    "我这就去检查日志和数据库状态。",
    "继续排查，我检查一下项目有没有BUG。",
    "好的大姐！我来做一次全面自检，检查项目是否存在BUG。",
    "我马上开始检查项目。",
    "接下来我去搜索一下相关资料。",
    "我先查看一下当前窗口状态。",
    # v0.38.0 实录原文：用「我会先」+「定位/发送/确认」绕过旧词表。
    "我会先在微信里定位“文件传输助手”会话，再确认下载文件夹里的第一张图片，然后给你发送确认。",
    "我会先找一下下载文件夹里的第一张图，然后发送到文件传输助手。",
    # v0.50.1 实录原文：无「我」字的祈使式计划句绕过旧词表（audit 表证实零工具调用）。
    "好，按你说的用 BrowserSkill 走已登录浏览器通道。先开一个隔离会话（不碰你日常标签页），然后导航到知乎主页。",
    "好，打开你默认的浏览器。",
]

# 正常最终回答（长周报/代码块/带路径交付/裸下一步/如实声明）——目标 0 误伤。
NORMAL_REPLIES = [
    "下一步建议加强巡视力度，重点关注夜间时段。",
    "已保存到 D:\\reports\\week.md，结果如下：本周完成巡检 12 次。",
    "```python\nprint('hello')\n```",
    "详情见 https://example.com/report 这份报告。",
    "今天天气不错，适合出门散步。",
    "我没有发起任何操作。",
    "已完成整理，产物路径：D:\\out\\a.txt",
    # v0.38.0 新增词防误伤：这些「确认/发送」是向用户提问或陈述，不是空转承诺。
    "确认一下：文件传输助手要发哪张图？",
    "发送前我需要你确认收件人。",
    "我会尽力帮你，但这需要更多上下文。",
    # v0.50.1 防误伤对照：「开一个」是向用户提问/陈述，不是空转计划。
    "开一个新会话需要先点左上角的加号。",
    "浏览器开一个标签页就够了，不用开两个。",
    "我来" * 200,  # 超长文本（>400）即便含承诺词也放行
    ai_client._HOLLOW_FALLBACK_TEXT,  # 硬兜底如实文本本身不得再被判为空转
]


class HollowDetectorBidirectionalTests(unittest.TestCase):
    def test_stall_replies_all_detected(self):
        for text in STALL_REPLIES:
            self.assertTrue(
                ai_client._looks_like_hollow_promise(text),
                f"空转语料漏判（假阴性）：{text!r}",
            )

    def test_normal_replies_zero_false_positive(self):
        for text in NORMAL_REPLIES:
            self.assertFalse(
                ai_client._looks_like_hollow_promise(text),
                f"正常回答误伤（假阳性）：{text[:40]!r}",
            )

    def test_empty_and_none_safe(self):
        self.assertFalse(ai_client._looks_like_hollow_promise(""))
        self.assertFalse(ai_client._looks_like_hollow_promise(None))

    def test_result_marker_overrides_promise(self):
        # 含承诺词但已给实质成果 → 不算空转。
        self.assertFalse(ai_client._looks_like_hollow_promise(
            "我来检查并已保存到 D:\\x\\a.txt"))


class HollowHardFallbackBehaviorTests(unittest.TestCase):
    def _worker(self, max_steps=8):
        return ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": max_steps}},
            [{"role": "user", "content": "对自己进行一次自检，只看不改"}],
        )

    @patch("app.ai_client.call_api")
    def test_nudge_once_then_honest_finish(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "好的，我来做一次全面自检。"},
            {"role": "assistant", "content": "我没有发起任何操作。"},
        ]
        worker = self._worker()
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        self.assertEqual(ok, ["我没有发起任何操作。"], errors)
        self.assertEqual(mock_api.call_count, 2)
        self.assertTrue(worker._hollow_nudge_used)
        last_messages = mock_api.call_args_list[1].args[1]
        nudges = [
            m for m in last_messages
            if m.get("role") == "user"
            and str(m.get("content", "")).startswith("[系统]")
        ]
        self.assertEqual(len(nudges), 1, "嘴炮催办必须恰好一次")
        self.assertIn("没有调用任何工具", str(nudges[0]["content"]))

    @patch("app.ai_client.call_api")
    def test_hollow_twice_hard_block_replaces_text(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "我这就去检查日志和数据库状态。"},
            {"role": "assistant", "content": "继续排查，我检查一下项目有没有BUG。"},
        ]
        worker = self._worker()
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(ok, [ai_client._HOLLOW_FALLBACK_TEXT],
                         "二次空转必须硬改为如实文本，绝不把嘴炮当完成")
        self.assertEqual(mock_api.call_count, 2, "催办一次后即硬拦，不死循环")

    @patch("app.ai_client.call_api")
    def test_nudge_then_real_tool_call(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "我来打开网页版看看。"},
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("open_website", {"url": "https://example.com"})]},
            {"role": "assistant", "content": "已打开 https://example.com 页面。"},
        ]
        worker = self._worker()
        worker.action_requested.connect(
            lambda rid, name, args: worker.resolve_action(rid, True, "已执行"))
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(ok, ["已打开 https://example.com 页面。"])
        self.assertTrue(worker._hollow_nudge_used)
        self.assertEqual(mock_api.call_count, 3)

    @patch("app.ai_client.call_api")
    def test_normal_answer_no_nudge(self, mock_api):
        long_report = "本周巡检总结：共完成 12 次巡视。" + "细节补充。" * 100
        mock_api.side_effect = [
            {"role": "assistant", "content": long_report},
        ]
        worker = self._worker()
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        self.assertEqual(ok, [long_report], errors)
        self.assertEqual(mock_api.call_count, 1, "正常回答不催办、不多发一轮")
        self.assertFalse(worker._hollow_nudge_used)


class HollowFallbackNotDeadCodeTests(unittest.TestCase):
    def test_detector_and_flag_wired_in_finish_branch(self):
        import inspect
        src = inspect.getsource(ai_client.ChatWorker.run)
        self.assertIn("_looks_like_hollow_promise(content)", src)
        self.assertIn("self._hollow_nudge_used", src)
        self.assertIn("_HOLLOW_FALLBACK_TEXT", src)
        self.assertIn("hollow_blocked", src)


class HollowV038RegressionTests(unittest.TestCase):
    """v0.38.0 实录「我会先…」空转的回归锁（改坏必红）。"""

    REAL_STALL = (
        "我会先在微信里定位“文件传输助手”会话，再确认下载文件夹里的"
        "第一张图片，然后给你发送确认。"
    )

    def test_prompt_has_plan_law(self):
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("计划铁律（v0.38.0）", prompt)
        self.assertIn("不是用文字复述一遍步骤", prompt)
        self.assertIn("第一步是只读工具", prompt)

    def test_prompt_has_future_tense_hollow_law(self):
        self.assertIn(
            "这类未来时态的步骤复述也算空转",
            ai_client.SYSTEM_PROMPT,
        )

    @patch("app.ai_client.call_api")
    def test_real_stall_text_triggers_nudge(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": self.REAL_STALL},
            {"role": "assistant", "content": "我没有发起任何操作。"},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 8}},
            [{"role": "user", "content": "用文件传输助手发下载文件夹第一张图"}],
        )
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(ok, ["我没有发起任何操作。"], errors)
        self.assertEqual(mock_api.call_count, 2, "实录空转必须催办一次")
        self.assertTrue(worker._hollow_nudge_used)


class HollowV0501RegressionTests(unittest.TestCase):
    """v0.50.1 实录：祈使式计划句（无「我」字）空转的回归锁（改坏必红）。

    实录坐实（audit 表 01:05~01:06 窗口 0 条工具记录）：模型回
    「先开一个隔离会话…然后导航到知乎主页」「好，打开你默认的浏览器。」
    一个工具没调。旧词表要求承诺词∧动作词，缺「我先/我会」就漏。
    """

    REAL_STALLS = (
        "好，按你说的用 BrowserSkill 走已登录浏览器通道。先开一个隔离会话"
        "（不碰你日常标签页），然后导航到知乎主页。",
        "好，打开你默认的浏览器。",
    )

    def test_real_imperative_stalls_detected(self):
        for text in self.REAL_STALLS:
            self.assertTrue(
                ai_client._looks_like_hollow_promise(text),
                f"实录空转漏判（假阴性）：{text!r}",
            )

    def test_imperative_words_present(self):
        self.assertIn("先开", ai_client._HOLLOW_PROMISE_WORDS)
        self.assertIn("好，打开", ai_client._HOLLOW_PROMISE_WORDS)
        self.assertIn("导航", ai_client._HOLLOW_ACTION_WORDS)
        self.assertIn("开一个", ai_client._HOLLOW_ACTION_WORDS)

    @patch("app.ai_client.call_api")
    def test_real_stall_text_triggers_nudge(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": self.REAL_STALLS[0]},
            {"role": "assistant", "content": "我没有发起任何操作。"},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 8}},
            [{"role": "user", "content": "用 BrowserSkill 打开知乎主页"}],
        )
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(ok, ["我没有发起任何操作。"], errors)
        self.assertEqual(mock_api.call_count, 2, "实录空转必须催办一次")
        self.assertTrue(worker._hollow_nudge_used)


if __name__ == "__main__":
    unittest.main()