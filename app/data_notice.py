# -*- coding: utf-8 -*-
"""首次启用云模型时的数据去向说明（v1.0.37，S6-b）。

纯函数生成说明文案与确认标记；GUI 包装只在 ``confirm_notice``。
确认标记写在 config 的 ``ai.data_notice_ack``（值为已确认的 provider 名）；
换了服务商需要重新确认。说明里只写 provider 与 base_url，不读取、不显示 Key。
"""
from __future__ import annotations

import copy

SENT_ITEMS = (
    "你输入的对话文字",
    "你主动附加的文件内容（若附加）",
    "屏幕选区截图与本地 OCR 文字（若使用截屏问答）",
    "语音转写文字（若使用语音）",
    "应用窗口标题与进程名（若启用环境感知/活动时间线）",
)


def provider_of(config) -> str:
    try:
        ai = (config or {}).get("ai", {}) if isinstance(config, dict) else {}
        return str(ai.get("provider", "deepseek") or "deepseek").strip() or "deepseek"
    except Exception:
        return "deepseek"


def destination(config) -> dict:
    provider = provider_of(config)
    try:
        from . import providers
        label = providers.label(provider)
    except Exception:
        label = provider
    ai = (config or {}).get("ai", {}) if isinstance(config, dict) else {}
    return {
        "provider": provider,
        "label": str(label or provider),
        "base_url": str(ai.get("base_url") or "").strip(),
    }


def notice_text(config) -> str:
    dest = destination(config)
    items = "\n".join("  - " + item for item in SENT_ITEMS)
    return (
        "启用云模型后，以下内容会发送给 %s（%s）用于生成回复：\n%s\n\n"
        "API Key 用 Windows DPAPI 加密保存在本机，不会写入 config.json；"
        "截图默认只留在内存，除非你主动附加发送。\n\n"
        "点「继续」表示你已知晓并同意发送上述内容；点「取消」不会启用云模型。"
        % (dest["label"], dest["base_url"] or "未填接口地址", items)
    )


def is_acknowledged(config, provider=None) -> bool:
    try:
        ai = (config or {}).get("ai", {}) if isinstance(config, dict) else {}
        ack = str(ai.get("data_notice_ack") or "").strip()
        return bool(ack) and ack == str(provider or provider_of(config))
    except Exception:
        return False


def needs_notice(config) -> bool:
    """已有 Key 但还没确认过数据去向（老配置/升级后）→ True。"""
    try:
        from . import config as cfg
        provider = provider_of(config)
        _source, state = cfg.api_key_status(provider)
        # v1.0.38：api_key_status 的已配置状态带后缀（「已配置（51 字符）」），
        # 不能用 == "已配置" 判等（真机实点发现老配置升级后永远不弹说明框）。
        return str(state).startswith("已配置") and not is_acknowledged(config, provider)
    except Exception:
        return False


def ack_config(config, provider=None) -> dict:
    """返回写入确认标记后的 config 副本（纯函数）。"""
    payload = copy.deepcopy(config if isinstance(config, dict) else {})
    ai = payload.setdefault("ai", {})
    if not isinstance(ai, dict):
        ai = payload["ai"] = {}
    ai["data_notice_ack"] = str(provider or provider_of(payload))
    return payload


def mark_ack(config, provider=None) -> bool:
    """就地写入确认标记（供设置页持有同一 dict 时用）。"""
    try:
        if not isinstance(config, dict):
            return False
        ai = config.setdefault("ai", {})
        if not isinstance(ai, dict):
            ai = config["ai"] = {}
        ai["data_notice_ack"] = str(provider or provider_of(config))
        return True
    except Exception:
        return False


def _build_notice_box(parent, config):
    """构造数据去向说明框（不分 Qt 事件循环地配置好置顶/模态/按钮文字）。

    v1.0.39：真机实点发现 parent=None 的 QMessageBox 会落在用户其它应用窗口
    后面（用户看不见）；这里钉成 ApplicationModal + WindowStaysOnTopHint，
    并在 exec 前显式 raise_/activateWindow。
    """
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMessageBox

    box = QMessageBox(parent)
    box.setWindowTitle("数据去向说明")
    box.setText(notice_text(config))
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    yes = box.button(QMessageBox.StandardButton.Yes)
    no = box.button(QMessageBox.StandardButton.No)
    if yes is not None:
        yes.setText("继续")
    if no is not None:
        no.setText("取消")
    box.setDefaultButton(QMessageBox.StandardButton.No)
    box.setWindowModality(Qt.WindowModality.ApplicationModal)
    box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    return box


def confirm_notice(parent, config, provider=None) -> bool:
    """弹「数据去向说明」框；点「继续」返回 True，取消或异常返回 False。"""
    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QMessageBox

        box = _build_notice_box(parent, config)
        box.show()
        box.raise_()
        box.activateWindow()
        QTimer.singleShot(100, box.raise_)
        QTimer.singleShot(100, box.activateWindow)
        return box.exec() == QMessageBox.StandardButton.Yes
    except Exception:
        return False
