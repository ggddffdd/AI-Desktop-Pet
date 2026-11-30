# 《AI-Desktop-Pet-架构升级意见》有用条目汇总

> 来源：`C:\Users\xyb\Documents\Qoder\2026-11-24\f9f38a60\AI-Desktop-Pet-架构升级意见.md`
> 审查基线：v0.10.3（2026-11-24）。本文汇总于 v0.12.0 发布之后（2026-11-25），
> 逐条对照当前代码状态，标注「已修复 / 仍有用 / 采纳建议 / 不采纳」。

## 一、总评

意见书结论「不需要从零重写，缺的是独立于 Qt 的可持久化 AgentRuntime」——
**方向判断正确，值得作为后续主路线**。它建议的修复项恰好就是 v0.12.0 做的事，
说明诊断精准；但更大的 Runtime 抽象建议（阶段 1-4）尚未落地，是下一轮迭代的
核心候选。

## 二、已修复项（v0.12.0 已完成，意见书 P0/P1 大部分命中）

| 意见书条目 | v0.12.0 对应修复 |
|---|---|
| **P0** resolve_action 签名断链（image_url 缺参 → 全部成功动作 TypeError） | ✅ 已修：签名补参 + 全链透传（app/chat_panel.py L1071） |
| **P1** undo 凭据被丢弃，写入类动作批量回滚失效 | ✅ 已修：execute_verified 4 元组 + Signal 6 参数 + 凭据入回滚栈 |
| **P1** fill_verified 丢弃，读回不一致仍标 completed | ✅ 已修：不一致加「⚠」警告前缀，无法验证加「目视核对」后缀 |
| **P1** 上限偏小（6 步/12 轮/6 副作用）撑不起十步任务 | ✅ 已修：max_steps 默认 12 上限 32；side_effects 默认 16 上限 32 |
| **P1** 完成判定只看剩余步骤，不看工作流失败 | ✅ 已修：has_failure/abort → 任务记 incomplete |
| **P1** 视觉路由硬编码 deepseek-flash，换供应商必炸 | ✅ 已修：ai.vision_model 可配置（ai_client._vision_model_override） |
| 模型少发步骤任务就停住 | ✅ 已修：收尾催办（恰好一次系统 nudge） |
| 建议「从 ActionWorker.ok 到 ChatWorker 跨层回归测试」 | ✅ 已做：E2E 真链路冒烟 3/3（tools/e2e_smoke_v012.py） |

## 三、仍有用、未落地的条目（按价值排序）

### 1. unknown 状态截图被丢弃 —— 小改动，高价值 ⭐⭐⭐

意见书 P1 指出：`ai_client.py` 里 `if not ok: action_image = None`——结果越
不确定（unknown/failed）越需要画面帮助模型判断，反而把截图扔了。
**当前代码核实：仍存在**（ai_client.py L1466 附近）。
改动量小（删一行 + 加 note），建议下轮顺手修。

### 2. 统一 ActionResult 契约 —— 中等改动，架构价值高 ⭐⭐⭐

意见书建议把三类结果（UI dict / file dict / str）统一为 ActionResult：
execution_status / verification_status / observation / undo_receipt / idempotency_key。
v0.12.0 只做了「凭据不丢 + 警告可见」，但三类结果并存的结构没有变，main.py
的字符串拼装还会继续膨胀。**建议作为 AgentRuntime 抽取的前置工作**。

### 3. 事件日志持久化运行状态（可精确恢复） ⭐⭐

现在 task_actions 只存动作名+参数摘要，task_resume 按「动作名集合」防重放
（过度阻塞同名动作）。意见书建议追加式事件日志（started/result/observation/
undo_receipt），恢复时按任务/步骤/幂等键对账。**对「十步任务中途崩溃可续跑」
是刚需**，比现在的「读日志让模型重新猜」强得多。

> **✅ 已落地（v0.88.0，2026-12-01）**：`EventJournal` 每条事件 write+flush+fsync
> 同步落盘到 `%LOCALAPPDATA%\AI-Desktop-Pet\journal\<任务号>__<短号>.jsonl`，
> 跳过被截断的末行、重启后 seq 接续；`AgentRuntime.bind_task()` 把 uuid 运行号与
> memory.db 任务号绑上（没任务号不落盘）；续跑改用纯函数 `recover_advice()` **只凭
> 事件序列**算逐步建议（skip/replan/reobserve/pending），不再依赖内存字典，
> `task_resume` 把它写进续跑提示并标注「上次没有正常收尾」。
> 验证：`tests/test_v088_journal.py` 20 条 + `tools/e2e_v088_journal_crash.py`
> 17/17（真子进程 `os.kill -9` 后按任务号找回日志）+ 变异 9/9。详见 CHANGELOG
> v0.88.0。
>
> **后续补齐（v0.88.1 / v0.88.2，2026-12-01）**：
> ①`prune_journals` 接定时（启动 + 24h QTimer + 退出各清一次，保留 7 天），并加固成
> **只删 `<任务号>__<短号>.jsonl` 命名**——`journal_dir()` 能被 `PET_JOURNAL_DIR`
> 指向任意目录，只按 `*.jsonl` 通配会误删用户文件。
> ②单测 20→**25 条**、变异 9→**14 点（14/14 全红）**。
> ③**真机验证的真实结论**：在桌面上真跑了 4 轮对话（任务 361–364），一次都没生成
> journal 文件——根因是模型全程走 MCP 外部工具、`planned_steps=0`，而 runtime 只在
> **计划批准**时创建，这条路径没走到（顺带发现内置 `docs` MCP 只授权了 `docs` 一个
> 目录）。改用更强的证据：`tools/_pyz_loader.py` 从 EXE 解出 `PYZ.pyz` + `MetaPathFinder`，
> 在**包内字节码**环境跑完整生命周期，`tools/e2e_v088_packaged_journal.py` **25/25 PASS**。
> **遗留**：让真实对话走到计划路径（改提示词或补 MCP 授权）后仍应补一次手动真机验证。

### 4. AgentRuntime 独立任务状态机（意见书核心主张） ⭐⭐

把「模型工具循环」和「任务调度」拆开：Scheduler 消费 workflow.actionable_steps()，
模型只负责规划/解释/重规划。v0.12.0 的收尾催办只是补丁——运行时还不能自动
推进可执行步骤，仍依赖模型逐个重发匹配的工具调用。**这是阶段 1 主工程**，
收益最大、风险也最大（动 ChatWorker 主循环），需要单独排期。

### 5. ObservationService 观察闭环 ⭐

动作前基线 + 画面稳定等待 + 语义差异分析。当前截图是动作后立刻拍，异步窗口
可能拍到中间态。工作量不小，且 v0.10.x 已有 observe_screen 观察工具打底，
**建议等 AgentRuntime 落地后再做**（观察是为重规划服务的）。

### 6. 全双工语音（三 lane + turn_id + 打断传播） ⭐

现状确实是半双工（busy 时 voice_queue 排队、播完再采集）。但 v0.11.0 已做
语音插话控制通道，当前体验可用。**建议放后**，等任务自主执行（阶段 1）成熟后
做「执行中持续播报 + 可打断」才有意义。
**落地（v0.15.0）**：阶段 1/2 成熟后已做——进度播报期间保持麦克风采集，
连续人声帧打断播报，turn_id 作废旧回调，打断后走 v0.11 既有插话路由。

### 7. 提升权限执行代理（阶段 4） ⭐

意见书说得对：requireAdministrator 清单 ≠ 可靠提权；UIPI/完整性级别边界
真实存在。**当前无此需求**（桌宠操作的都是普通权限应用），留作远期参考，
其中「DesktopWorker 与桌宠分离 + IPC」的拆分思路值得记住。

## 四、意见书中不采纳/已过时的点

- 「计划步骤请求执行前就从 _approved_plan_steps 弹出，取消后不计剩余」——
  v0.12.0 后剩余步骤按 actionable_steps() 实时计算（last_remaining_plan_steps），
  问题已缓解，无需单独修。
- 「verified is None 被映射为 completed 把没验证和成功混为一谈」——v0.12.0
  把 None 显式标为 "unknown" 状态返回（execute_verified L700 附近），且
  fill_verified None 有「目视核对」提示，混淆已大幅缓解。彻底分离
  execution/verification 状态归入上面第 2 条。

## 五、采纳结果（v0.13.0 已全量落地，2026-11-25）

| 优先级 | 条目 | 状态 |
|---|---|---|
| ✅ 已做 | ① unknown 截图保留 | v0.13.0：失败/unknown 保留截图 + 视觉模型切换 |
| ✅ 已做 | ② 统一 ActionResult | v0.13.0：app/action_result.py 单一契约，None 不再冒充成功 |
| ✅ 已做 | ④ AgentRuntime（阶段 1） | v0.13.0：app/agent_runtime.py 状态机 + ChatWorker 真接线 |
| ✅ 已做 | ③ 事件日志 | v0.13.0：EventJournal 幂等键/验证结论/恢复对账(recover) |
| ✅ 已做 | ⑤ 观察闭环（意见书阶段 2） | v0.14.0：ObservationService + ProviderAdapter + unknown 再观察闭环 |
| ✅ 已做 | ⑥ 全双工语音 | v0.15.0：TurnTracker + 进度播报节流 + 说话打断，播报时麦克风不关 |
| ⏸ 远期 | ⑦ 提权代理 | 当前无需求，未动 |

**一句话**：意见书的 P0/P1 诊断（8 条）v0.12.0 全修完；阶段 0/1 主项 v0.13.0 全量落地；
阶段 2 观察闭环 v0.14.0 落地、阶段 3 全双工语音 v0.15.0 落地、
评测缺口清零 v0.16.0 落地、L2 UIA 逐类放量 v0.17.0 落地、
L3 坐标几何护栏 v0.18.0 落地（决策维持试验档，不放默认档）
（820/820 全量绿 + 累计 34 轮变异全红 + 五套真链路/真入口冒烟，
其中逐类真机 7/7、坐标护栏真机 10/10）；提权代理按结论搁置远期。
