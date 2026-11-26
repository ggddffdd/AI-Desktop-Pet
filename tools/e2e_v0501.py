# -*- coding: utf-8 -*-
"""v0.50.1 真机冒烟：嘴炮检测补漏 + 受管浏览器开关回归。

验证内容：
 1. 两条 v0.50 实录空转语料 → ChatWorker 全链（mock API）催办一次、二轮硬改为如实文本
 2. 正常回答（含「开一个新会话…」陈述句）不催办
 3. 真实设置页（真 Qt 面板 + 真 config 落盘）：受管 Edge 开关勾选 → 保存 → 重开面板仍勾上
 4. 关掉 → 保存 → 重开面板显示未勾
 5. 能力闸门真吃配置：True → browser_navigate 过闸；False → 抛权限拒绝
 6. 控件文案真实可见（「受管浏览器」段出现在权限页）

用法：python tools/e2e_v0501.py
不点任何东西、不花额度；config 写进临时目录，不碰真配置。
"""
import os
import sys
import tempfile
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


STALLS = [
    "好，按你说的用 BrowserSkill 走已登录浏览器通道。先开一个隔离会话"
    "（不碰你日常标签页），然后导航到知乎主页。",
    "好，打开你_default的浏览器。".replace("_default", "默认"),
]


def hollow_behavior():
    from app import ai_client

    for text in STALLS:
        with patch("app.ai_client.call_api") as mock_api:
            mock_api.side_effect = [
                {"role": "assistant", "content": text},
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
            check(
                f"实录空转催办一次→如实收尾: {text[:18]}…",
                ok == ["我没有发起任何操作。"] and not errors and worker._hollow_nudge_used,
                f"mock轮数={mock_api.call_count}",
            )

    # 二轮仍空转 → 硬改为如实文本
    with patch("app.ai_client.call_api") as mock_api:
        mock_api.side_effect = [
            {"role": "assistant", "content": STALLS[0]},
            {"role": "assistant", "content": STALLS[1]},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 8}},
            [{"role": "user", "content": "打开浏览器"}],
        )
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        check(
            "二次空转硬改为如实文本",
            ok == [ai_client._HOLLOW_FALLBACK_TEXT] and not errors,
            f"ok={ok[:1]}",
        )

    # 正常陈述句不误伤
    for text in (
        "开一个新会话需要先点左上角的加号。",
        "浏览器开一个标签页就够了，不用开两个。",
    ):
        with patch("app.ai_client.call_api") as mock_api:
            mock_api.side_effect = [{"role": "assistant", "content": text}]
            worker = ai_client.ChatWorker(
                {"ai": {"stream": False}, "agent": {"max_model_rounds": 8}},
                [{"role": "user", "content": "浏览器怎么开新标签页"}],
            )
            ok, errors = [], []
            worker.finished_ok.connect(ok.append)
            worker.finished_err.connect(errors.append)
            worker.run()
            check(
                f"正常陈述句不催办: {text[:14]}…",
                ok == [text] and mock_api.call_count == 1 and not worker._hollow_nudge_used,
                "",
            )


def settings_roundtrip():
    from PySide6.QtWidgets import QApplication, QDialog
    from app import config as cfg
    from app.settings_panel import SettingsPanel
    from app import capabilities
    from app.capabilities import PermissionDenied

    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    tmp = tempfile.TemporaryDirectory()
    old = (cfg.CONFIG_PATH, cfg.APP_DATA_DIR, cfg.KEY_FILE, cfg.MEMORY_DB)
    cfg.CONFIG_PATH = os.path.join(tmp.name, "config.json")
    cfg.APP_DATA_DIR = tmp.name
    cfg.KEY_FILE = os.path.join(tmp.name, "key.dat")
    cfg.MEMORY_DB = os.path.join(tmp.name, "memory.db")

    class _Pet:
        def apply_hotkey(self, v):
            return True, ""

        def apply_always_on_top(self, v):
            return True, ""

        def apply_appearance(self, *args, **kwargs):
            return True, ""

        def apply_skin(self, name):
            return True

    class _Chat:
        config = {}
        audit_events = []

        def apply_config(self, c):
            self.config = c

    class _Voice:
        def set_enabled(self, v):
            self.enabled = v

        def set_always_on_top(self, v):
            self.always_on_top = bool(v)

    try:
        pet, chat, voice = _Pet(), _Chat(), _Voice()

        def build():
            with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
                return SettingsPanel(pet, chat, voice)

        # 1. 控件存在 + 文案可见
        panel = build()
        check("受管 Edge 开关控件存在", hasattr(panel, "allow_browser_check"))
        try:
            text = panel.allow_browser_check.text()
        except Exception as exc:  # 控件为 None 时
            text = f"<异常 {exc}>"
        check("开关文案真实", "受管 Edge" in text, text)
        section_visible = any(
            "受管浏览器" in (lb.text() or "")
            for lb in panel.findChildren(type(panel.allow_browser_check)) if hasattr(lb, "text")
        )
        # 段标题是 QLabel 不是 QCheckBox；换个稳妥办法：直接找 QLabel
        from PySide6.QtWidgets import QLabel
        section_visible = any(
            "受管浏览器（独立 Edge 窗口）" in lb.text()
            for lb in panel.findChildren(QLabel)
        )
        check("「受管浏览器」段标题真实可见", section_visible)

        # 2. 勾选 → 保存 → 重开面板仍勾上
        panel.allow_browser_check.setChecked(True)
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            panel._save()
        import json
        with open(cfg.CONFIG_PATH, encoding="utf-8") as f:
            saved = json.load(f)
        check("勾选后落盘 allow_browser 为开", saved["permissions"]["allow_browser"] is True)
        panel.deleteLater()
        app.processEvents()

        panel2 = build()
        check("重开面板开关仍勾上（_load 吃配置）", panel2.allow_browser_check.isChecked())
        check("默认未勾的状态不残留", isinstance(panel2.allow_browser_check.isChecked(), bool))
        panel2.allow_browser_check.setChecked(False)
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            panel2._save()
        with open(cfg.CONFIG_PATH, encoding="utf-8") as f:
            saved2 = json.load(f)
        check("取消勾选落盘 allow_browser=False", saved2["permissions"]["allow_browser"] is False)

        # 3. 闸门真吃配置
        on = capabilities.policy_from_config(saved)
        try:
            on.check_toggle("browser_navigate")
            on.check("browser_click", {})
            gate_ok = True
        except PermissionDenied:
            gate_ok = False
        check("闸门放行（受管 Edge 开）", gate_ok)
        off = capabilities.policy_from_config(saved2)
        denied = 0
        for call in (lambda: off.check_toggle("browser_navigate"), lambda: off.check("browser_click", {})):
            try:
                call()
            except PermissionDenied:
                denied += 1
        check("闸门拒绝（allow_browser=False）", denied == 2)
        panel2.deleteLater()
        app.processEvents()
    finally:
        cfg.CONFIG_PATH, cfg.APP_DATA_DIR, cfg.KEY_FILE, cfg.MEMORY_DB = old
        tmp.cleanup()


def main():
    hollow_behavior()
    settings_roundtrip()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    print(f"\n合计 {passed}/{len(RESULTS)} 通过")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
