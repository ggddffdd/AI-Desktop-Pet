"""精确系统音量读写（v0.79.0）：默认输出设备的 0-100 百分比。

背景：原 `adjust_volume` 只能发 up/down/mute 按键，无法「调到 30%」。
本模块用 pycaw 的 Core Audio 接口精确读写默认扬声器音量，真机已实测
（读 49 → 设 42 读回 42 → 还原 49）。pycaw 是纯 Python，仅依赖 comtypes
和 psutil（两者都已进包），不引入任何外部 exe 或额外服务。

设计：
- get_volume() / set_volume(level) 是薄封装，纯逻辑（数值钳制、类型）可单测，
  COM 调用集中在 _speaker()，便于 mock。
- 所有 COM 失败降级为 RuntimeError 的可读中文，不吞异常、不谎报音量已改。
- 不缓存设备指针：Windows 默认输出设备可能切换（插耳机/蓝牙），每次重新取，
  避免写到已经不是默认设备的旧指针上。
"""
import os

# 沙箱/CI 无音频设备时设为 1，让导入与单测仍能跑（真机读写测试会自行跳过）。
DISABLE_VOLUME = os.environ.get("AI_DESKTOP_PET_DISABLE_VOLUME", "").strip() in ("1", "true", "True")


def clamp_level(value):
    """把输入归一为 0-100 的整数；非法输入抛 ValueError（供 validate 复用）。"""
    if isinstance(value, bool):
        raise ValueError("音量必须是 0 到 100 的整数")
    try:
        level = int(value)
    except (TypeError, ValueError):
        raise ValueError("音量必须是 0 到 100 的整数")
    if isinstance(value, float) and abs(value - level) > 1e-9:
        raise ValueError("音量必须是 0 到 100 的整数")
    if not 0 <= level <= 100:
        raise ValueError("音量必须在 0 到 100 之间")
    return level


def _speaker():
    """取默认输出设备。导入延迟到调用时，避免无 pycaw 环境导入即失败。"""
    if DISABLE_VOLUME:
        raise RuntimeError("本机已禁用音量控制（AI_DESKTOP_PET_DISABLE_VOLUME）")
    try:
        from pycaw.pycaw import AudioUtilities
    except ImportError as exc:
        raise RuntimeError("缺少音量控制运行库（pycaw/comtypes）。") from exc
    try:
        return AudioUtilities.GetSpeakers()
    except Exception as exc:
        raise RuntimeError("无法读取默认扬声器，请检查系统声音设备。") from exc


def get_volume():
    """读取默认输出设备当前音量，返回 0-100 的整数。"""
    speaker = _speaker()
    try:
        return int(round(float(speaker.volume_percent)))
    except Exception as exc:
        raise RuntimeError("无法读取当前音量。") from exc


def set_volume(level):
    """把默认输出设备音量设为 level（0-100），返回设置后的整数值。"""
    target = clamp_level(level)
    speaker = _speaker()
    try:
        speaker.volume_percent = float(target)
    except Exception as exc:
        raise RuntimeError("设置音量失败，请检查系统声音设备。") from exc
    return get_volume()
