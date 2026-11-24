"""会话信任分级（P2）：缓解确认疲劳，但高风险动作永不免确认。

设计原则（与 AgentDesktop 的会话信任同思路，但补上了它缺的两条硬闸门）：
- 同一动作累计确认 N 次后，本会话内不再逐个弹确认（N 默认 3）；
- 高风险动作（HIGH_RISK_ACTIONS）无论确认多少次，永远必须逐项确认；
- 会话 = 进程运行期：所有计数与信任纯内存，重启即清零，绝不落盘；
- 拒绝/取消不计数，只有真正点过「允许」才累计；
- 目标变化（revalidate 失败）不算一次确认——调用方只在确认边界记账。

本模块零 Qt 依赖、零副作用，便于行为级测试与「改坏必红」变异验证。
决策（decide）与记账（record）分离：UI 只负责弹窗和把结果喂回来。
"""
from collections import defaultdict

DEFAULT_THRESHOLD = 3


class TrustStore:
    """进程内会话信任状态。线程安全性由调用方保证（确认回执都在主线程）。"""

    __slots__ = ("threshold", "high_risk", "counts", "trusted")

    def __init__(self, threshold=DEFAULT_THRESHOLD, high_risk=()):
        self.threshold = max(1, int(threshold or DEFAULT_THRESHOLD))
        self.high_risk = frozenset(str(n) for n in (high_risk or ()))
        self.counts = defaultdict(int)
        self.trusted = set()

    def is_high_risk(self, name):
        return str(name) in self.high_risk

    def is_trusted(self, name):
        """该动作本会话是否已免确认。高风险恒为 False。"""
        name = str(name)
        if self.is_high_risk(name):
            return False
        return name in self.trusted

    def record(self, name, approved):
        """记录一次确认结果。返回本次是否「刚刚达成」免确认。

        - approved=False（取消/拒绝/执行失败）不计数、不放行；
        - 高风险动作可计数用于统计，但绝不进 trusted（硬闸门）；
        - 达阈值后加入 trusted，之后 is_trusted 恒 True 直到 reset。
        """
        name = str(name)
        if not approved:
            return False
        self.counts[name] += 1
        if self.is_high_risk(name):
            return False  # 硬闸门：高风险永不免确认
        if name in self.trusted:
            return False  # 已经免问，不是"刚刚达成"
        if self.counts[name] >= self.threshold:
            self.trusted.add(name)
            return True
        return False

    def count(self, name):
        return self.counts.get(str(name), 0)

    def remaining(self, name):
        """距离免确认还差几次确认；高风险恒返回 None（永不可达）。"""
        name = str(name)
        if self.is_high_risk(name):
            return None
        if name in self.trusted:
            return 0
        return max(0, self.threshold - self.counts.get(name, 0))

    def reset(self):
        """会话重置：清空全部计数与信任（进程重启也会自然走到这里）。"""
        self.counts.clear()
        self.trusted.clear()

    def snapshot(self):
        """供调试/审计的只读快照。"""
        return {
            "threshold": self.threshold,
            "trusted": sorted(self.trusted),
            "counts": dict(self.counts),
        }


def new_session_store(config=None):
    """按配置构造会话信任存储。

    配置项（permissions 下）：
    - allow_session_trust: 总开关，默认开；关掉则 threshold 设为极大值，等效免问永不可达。
    - trust_threshold: 免问所需确认次数，默认 3，下限 1。
    高风险集合始终注入，确保硬闸门不依赖配置。
    """
    from . import actions  # 延迟导入，避免与 capabilities 形成环

    permissions = (config or {}).get("permissions", {}) if isinstance(config, dict) else {}
    enabled = bool(permissions.get("allow_session_trust", True))
    threshold = permissions.get("trust_threshold", DEFAULT_THRESHOLD)
    if not isinstance(threshold, int) or isinstance(threshold, bool):
        threshold = DEFAULT_THRESHOLD
    threshold = max(1, min(99, threshold))
    # 关掉总开关时用一个不可达的大阈值（超过任何现实会话的确认次数）。
    if not enabled:
        threshold = 10 ** 9
    return TrustStore(threshold=threshold, high_risk=actions.HIGH_RISK_ACTIONS)
