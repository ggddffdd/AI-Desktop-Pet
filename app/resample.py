"""重采样（v1.0.26）：带抗混叠低通的降采样，给本地转写和声纹确认用。

此前两处（local_asr.wav_to_float16k、voice._pcm_to_float）都用 np.interp 做
线性插值。线性插值没有低通：麦克风常见的 44.1k/48k 降到 16k 时，8 kHz 以上
的成分会原样折叠进语音频带，变成高频噪声——擦音（s/sh/x/c）的能量恰好集中在
这一带，容易和别的音听混。

这里换成「Kaiser 窗 sinc」的有限冲激响应：每个输出采样点取左右各 HALF_TAPS
个输入采样点做加权，权重是加了窗的 sinc，截止频率压在目标奈奎斯特频率以下；
权重逐点归一化，直流增益恒为 1。

采样率都是整数，比值必是有理数：第 i 个输出点落在第 (i·step)//phases 个源
采样点之后再 (i·step)%phases/phases 处（step=源/gcd，phases=目标/gcd）。小数
部分只有 phases 种取值，所以权重表只算 phases 行；同一相位的输出点在输入上
等距（每隔 step 个采样点），用滑窗视图每 step 行取一行，直接做矩阵乘。

只依赖 numpy。输出长度恒为 round(输入长度 × 目标采样率 ÷ 源采样率)，和旧的
线性插值一致；开头补 HALF_TAPS 个零，所以最初一两毫秒是淡入。
"""
import math

DEFAULT_TARGET_RATE = 16000
HALF_TAPS = 64          # 每侧 taps 数；128 taps 时 48k→16k 的通带平到约 7.5 kHz
KAISER_BETA = 8.0       # 约 80 dB 阻带衰减
ROLLOFF = 0.945         # 截止压到目标奈奎斯特的 94.5%，给过渡带留余量
MAX_PHASES = 4096       # 相位数超过它（现实里碰不到）才退回逐点算权重的慢路径
_BLOCK = 8192           # 慢路径每批处理的输出点数


def output_length(count, source_rate, target_rate=DEFAULT_TARGET_RATE):
    """重采样后的采样点数——旧实现的口径，必须保持不变。"""
    source_rate, target_rate = int(source_rate), int(target_rate)
    if source_rate <= 0 or target_rate <= 0:
        raise ValueError("采样率必须是正整数")
    return max(1, round(int(count) * target_rate / source_rate))


def _window(unit, beta=KAISER_BETA):
    """Kaiser 窗 w(u) = I0(β√(1−u²)) / I0(β)，|u| ≤ 1，中心为 1、两端为 0。"""
    import numpy as np

    shape = np.sqrt(np.clip(1.0 - unit * unit, 0.0, 1.0))
    return np.i0(beta * shape) / np.i0(beta)


def _weights(frac, cutoff, half=HALF_TAPS):
    """给定小数位置的一行权重：sinc(cutoff·(frac − offset)) × 窗，归一化到和为 1。"""
    import numpy as np

    offsets = np.arange(-half + 1, half + 1, dtype=np.float64)
    arg = np.asarray(frac, dtype=np.float64).reshape(-1, 1) - offsets[None, :]
    weights = np.sinc(cutoff * arg) * _window(arg / half)
    return weights / weights.sum(axis=1, keepdims=True)


def _cutoff(source_rate, target_rate):
    """以源奈奎斯特归一的截止频率：降采样压在目标奈奎斯特之下；升采样取 1。"""
    return min(1.0, ROLLOFF * target_rate / source_rate)


def resample(samples, source_rate, target_rate=DEFAULT_TARGET_RATE):
    """把一维波形从 source_rate 变换到 target_rate，返回 float32 数组。

    降采样时带抗混叠低通；升采样只做 sinc 插值。不改变调用方的数组。
    """
    import numpy as np
    from numpy.lib.stride_tricks import sliding_window_view

    source_rate, target_rate = int(source_rate), int(target_rate)
    data = np.ascontiguousarray(samples, dtype=np.float32).reshape(-1)
    count = output_length(len(data), source_rate, target_rate)
    if source_rate == target_rate:
        return data.copy()
    if not len(data):
        return np.zeros(count, dtype=np.float32)

    divisor = math.gcd(source_rate, target_rate)
    step, phases = source_rate // divisor, target_rate // divisor
    cutoff = _cutoff(source_rate, target_rate)
    half = HALF_TAPS
    # 开头补 half 个零：第 i 个输出点用 padded[base+1 : base+2·half+1]，即第 base+1 行滑窗。
    padded = np.concatenate([np.zeros(half, dtype=np.float32), data,
                             np.zeros(half + step, dtype=np.float32)])
    windows = sliding_window_view(padded, 2 * half)
    out = np.empty(count, dtype=np.float32)
    if phases > MAX_PHASES:
        # 慢路径：相位太多，建不了小权重表，退回逐点算。
        offsets = np.arange(-half + 1, half + 1, dtype=np.int64)
        for start in range(0, count, _BLOCK):
            index = np.arange(start, min(count, start + _BLOCK), dtype=np.int64)
            position = index * (source_rate / target_rate)
            base = np.floor(position).astype(np.int64)
            cols = base[:, None] + offsets[None, :] + half
            rows_weights = _weights(position - base, cutoff, half).astype(np.float32)
            out[start:start + len(index)] = (padded[cols] * rows_weights).sum(axis=1)
        return out

    table = _weights(np.arange(phases) / phases, cutoff, half).astype(np.float32)
    # 按输出序号对 phases 取余分组：同组的小数位置相同、在输入上每隔 step 个采样点。
    for first in range(min(phases, count)):
        base, phase = divmod(first * step, phases)
        rows = windows[base + 1::step]
        groups = min(len(rows), (count - first + phases - 1) // phases)
        out[first:first + groups * phases:phases] = rows[:groups] @ table[phase]
    return out
