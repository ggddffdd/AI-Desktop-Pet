# -*- coding: utf-8 -*-
"""确认边界的目标变化异常（v0.87.0）。

**它解决什么**

动作从「用户确认」到「真正执行」之间有一段时间，目标可能被别人改了。
这条链上有两道闸：

1. ``revalidate`` 的目标复核——发现变化时抛本异常；
2. ``ActionWorker`` 比对 ``value_key``——批准后值变了发 ``target_changed``。

问题在于第 1 道闸抛的是普通 ``ValueError``，被 ``ActionWorker`` 的泛化
``except Exception`` 兜住后统一发 ``failed``，于是 main.py 里已写好的
``on_target_changed``（重新弹确认框 + ``_target_changed_once`` 防循环保险）
**在真实链路里永远走不到**——用户只看到一句「操作失败：请重新确认」，
得自己重打一遍请求。PHASE3 的判据是「必须拒绝**并**重新确认」。

把「目标变了」从「参数不合法」里拆出来，执行层才能区分：该拒的拒，
该重弹的重弹。

**关键边界：哪些变化**能**重新确认，哪些只能拒绝**

* 可以重新确认——**目标身份没变，只是它的状态变了**。典型是文件：
  路径还是那个路径，只是内容被外部程序改了。此时丢掉旧快照、以当前状态
  重新校验并弹框，是安全的：用户看到的是「现在这个文件」，批准后写的也是它。

* 只能拒绝——**目标身份本身就变了**。典型是窗口操作：``ui_actions`` 发现
  窗口标题/PID/进程名变化时抛「目标窗口已变化」。若照搬重新确认，重新跑
  ``validate`` 会按名字重新指纹、**静默改指到另一个窗口**（可能就是另一个
  程序），等于把「用户批准的是 A 窗口」偷换成「B 窗口」。所以窗口类、坐标类
  的目标变化仍然抛普通 ``ValueError``，走 ``failed`` 明确拒绝，不重弹。

一句话：**内容变了可以重问一次，对象换了必须拒。**
"""


class TargetChanged(ValueError):
    """目标仍在但状态已变，需要用户基于当前状态重新确认。

    继承 ``ValueError``：既有调用方（含测试）按 ``ValueError`` 捕获的不受影响，
    只有想区分「该重弹确认」的执行层才需要单独 catch 本类型。

    ``arguments``：**重建当前确认值所需的原始参数**。执行层拿它重新跑一次
    ``validate``，就能得到「按目标现状」算出的新值和新确认文案——这正是
    「重新确认」要展示给用户的东西。取不到时保持 ``None``，执行层按失败处理
    （宁可不做，也不拿旧值硬执行）。
    """

    def __init__(self, message, arguments=None):
        super().__init__(message)
        # 显式标出来，避免将来有人在泛化 except 里悄悄吞掉它。
        self.target_changed = True
        self.arguments = arguments


def apply_reconfirm_target(details, label, value):
    """把「目标已变，请重新确认」的状态写回一个动作的 details（原地修改）。

    这段逻辑单独成函数，是因为它有三个**必须同时成立**的约束，任何一条漏掉
    都会让重新确认变成死路或者变成安全事故：

    1. ``details["value"]`` 换成**按目标现状重算**的新值——旧值里带着过期快照，
       拿它重试必然再次被拒；
    2. ``details["batch_approved"]`` 清掉——已经"批量授权"过一次的东西，
       目标变了就不能继续沿用那条授权；
    3. ``details["plan_value_key"]`` 清空——**最容易漏的一条**。不清的话，
       重新确认后新建的 worker 仍拿旧指纹比对新值，必然立刻再发一次
       ``target_changed``，被 ``_target_changed_once`` 保险丝当成「目标二次变化」
       直接终止。清空后该动作退回普通逐项确认：用户点「是」→ 用新值真执行。

    只动这三项，不碰 ``_target_changed_once``（保险丝存在就是为了防重复回弹）。
    """
    if not isinstance(details, dict):
        raise TypeError("details 必须是 dict")
    details["value"] = value
    details["label"] = label
    details["batch_approved"] = False
    details["plan_value_key"] = ""
    return details
