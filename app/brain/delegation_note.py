"""GUI 派单验收提示（v0.56 S1 自 ai_client 拆出，逻辑未改）。"""
from .. import delegate_gui


def gui_acceptance_note(arguments):
    """GUI 派单回执指引；模式归一化与执行器共用 is_open_only。"""
    if delegate_gui.is_open_only(arguments):
        return (
            "这是仅打开模式：没有填词，也没有发送（needs_manual_send=false）。"
            "ok=true 只表示应用已打开且窗口已核对；ok=false 时如实说明打开失败"
            "或窗口未确认，需人工核对。不要声称已派任务或已拿到结果。"
        )
    return (
        "GUI 派单只完成了打开应用与填写提示词，**尚未发送**（needs_manual_send=true）。"
        "请告诉用户「已填入，请你点发送」，绝不要自己点发送/回车。"
        "若 filled=false，如实说「填不了，需人工填写」，不要硬降级坐标点击。"
        "人工发送后，用 ui_read_control 读该 Agent 的回执控件（response_locator）拿结果，"
        "UIA 读不到就用本地 OCR 或 observe_screen 兜底；仍读不到就如实标「需人工确认」，"
        "绝不冒充已拿到结果，也不要把这一步当成任务已完成。"
    )
