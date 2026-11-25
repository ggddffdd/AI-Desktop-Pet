# AI Desktop Pet 路线图

更新：2026-11-25（v0.20.0 视角，按当前代码实地状态重写）

原则：桌宠是入口和人格，深度集成才是核心；先做闭环，再扩能力；所有副作用仍需用户确认。计划批准只覆盖低风险步骤（或显式开启 all_once 后按批准范围），高风险步骤始终单独确认。

## 版本演进总览（v0.2.0 → v0.20.0）

| 版本 | 主题 | 核心内容 |
|---|---|---|
| v0.2.0 | 语音 | edge-tts 回退、声纹抗噪、KWS 修复、EXE 构建 |
| v0.3.0 | 系统维护闭环 | diagnose/fix/verify/undo（磁盘/进程/启动项/索引/网络处方） |
| v0.4.0 | 任意软件操作 | 快捷键/UIA/坐标五能力 + 六道护栏（窗口指纹/黑名单/敏感输入等） |
| v0.5.0 | 工作流编排 | DAG 依赖、失败策略、all_once（每步仍 revalidate）、整体回滚 |
| v0.6.0 | 删除可撤销 | 回收站删除 + 会话信任（P1/P2） |
| v0.7.0 | 评测记录 | eval_run 记录器（档位/权限快照/确认次数/延迟/安全命中） |
| v0.8.0 | 自动执行档位 | auto_mode 策略 + 物理打断热键 Ctrl+Alt+End + 批量回滚 |
| v0.9.0 | 文件/办公全家桶 | 文件操作 7 项（含回收站删除）+ xlsx/docx 编辑，写入族可撤销 |
| v0.10.x | 桌宠皮肤/观察 | 皮肤系统导入热换 + 动作结果标准化 + 操作后截图进模型 |
| v0.11.x | 观察循环/语音控制 | observe_screen 观察工具 + 语音插话控制通道 + 启动即崩修复 |
| v0.12.0 | 长任务扩展 | 见下节 |
| v0.13.0 | 架构审查落地 | unknown 截图保留 + ActionResult 契约 + AgentRuntime |
| v0.14.0 | 观察闭环（阶段 2） | ObservationService + ProviderAdapter + unknown 再观察 |
| v0.15.0 | 全双工语音（阶段 3） | 执行中进度播报 + 说话打断 + turn_id 防串台 |
| v0.16.0 | 评测缺口清零 | 开始菜单 UWP + 四项真入口复测 |
| v0.17.0 | L2 UIA 逐类放量 | 菜单/树/表格选择 + 只读控件读取 + UIA 残缺四条退路 |
| v0.18.0 | L3 坐标几何护栏 | 屏幕几何基线 + 坐标红区 + 稳定性实测；决策维持试验档 |
| v0.19.0 | all_once 教学与 T3 批量可视化 | 设置页三段教学 + 任务面板执行方式列/配色/逐步明细 |
| v0.20.0 | 后台任务队列 | 独立调度器 + SQLite 持久化 + 定时任务管理页；到点只提醒，续跑需显式开启（当前版本） |

## v0.20.0 — 后台任务队列（当前版本）

按路线图第 5 项推进，只补「独立调度器 + 队列」，不放宽任何执行闸门：
- `app/task_scheduler.py`（无 Qt）：once/daily/interval 三类规则、槽位幂等、
  错过默认不补跑、模式门禁（notify 默认 / resume 需双重开关），事件只有文本与目标 id。
- `memory.py` 新增 `scheduled_tasks` 表；任务面板新增「定时任务」页（新增/暂停/
  恢复/立即开始/删除），降级原因可见；设置页三段教学 + 开关真实落盘。
- `main.py` QTimer 周期 tick：到点通知；只有显式开启且目标为已中断任务时，
  才调用既有 `resume_task`，高风险步骤仍逐项确认。
- 真链路 E2E 5/5：跨重启不重复、错过不补跑、事件无可执行字段、续跑开关即时生效。

## v0.19.0 — all_once 教学与 T3 批量可视化

按路线图第 4 项推进，只做「让用户看清授权范围」，不放宽任何权限闸门：
- `app/batch_presentation.py`（纯逻辑）：教学文案 + 批量执行事实解析
  （整条授权 / 批量 / 单项 / 重确认 / 跳过 / 失败 / 待执行）。
- 设置页工作流区出现可选取的教学块：1 开启（默认关）→ 2 发起（确认框出现
  「整条授权，执行前仍复核目标」才生效）→ 3 验证（任务记录「执行方式」列）。
- 任务面板新增「执行方式」列，进度条按语义配色，选中行列出每步确认方式；
  T3 被拆成三次单步就显示「单项 3」，不伪造批量。

真链路 E2E（`tools/e2e_all_once_ui.py`，4/4 PASS）暴露一条真实限制：
同一文件 `append_text_file` 的计划值含文件快照，前步覆盖后快照漂移 →
计划步骤匹配失败 → 降级逐项确认；面板如实显示「整条授权 1 · 单项 1」。
本轮不改匹配语义，列为下一轮待办（不虚报全批量）。

## v0.18.0 — L3 坐标点击几何护栏

最不稳的 `mouse_click` 从"裸绝对坐标"升级为"绑定屏幕几何的坐标"：
- `app/coord_guard.py`（无 Qt、可注入探针）：采集分辨率/DPI/工作区/窗口矩形/显示器数；
  `still_valid` 逐字段比对，任一变化 fail closed；`guard_point` 拦屏幕外/任务栏/
  窗口外/非整数坐标；`stability_check` + `tier_recommendation` 做档位决策。
- `ui_actions` 三段接线：validate 记几何基线 + 红区校验；revalidate 三重核对
  （四元指纹 + 几何 + 坐标）；execute 执行前最后一次复核。真机采集失败一律拒绝。
- 真机稳定性实测（tools/e2e_l3_coord.py，10/10 PASS）：15 帧 0 漂移/0 分辨率变化/
  0 DPI 变化；三类红区坐标拒绝；注入几何漂移 revalidate/execute 双拒；真窗口内点击成功。
- **档位决策：维持默认关闭 + 仅试验档，不放默认档。** 单机稳定 ≠ 跨设备稳定；
  绝对坐标跨分辨率/缩放/多显示器/主题仍会错位，护栏也挡不住"确认时坐标本就是猜的"。

## v0.17.0 — L2 UIA 逐类放量

按控件类型放量，不做"一个 ui_click 打天下"：
- 读：`read_ui_tree` 看全树；`diagnose_uia` 判可用性并给退路；`ui_read_control` 读单控件文字（树/表格项也能读），敏感框拒读。
- 写：`ui_click` 只碰按钮；`ui_select` 只碰菜单/树/表格/列表/选项卡；`ui_fill` 只碰 Edit/Document/ComboBox。
- 每类动作有自己的类型白名单，`locator.control_type` 确认前后都核对真实类型，
  漂移即拒绝；UIA 残缺只给提示，不静默降级到坐标。
- 权限：两项只读默认开，`ui_select` 默认关，均在"设置 → 权限"可切换。

真机逐类 E2E（`tools/e2e_uia_tiers.py`）7/7 PASS：资源管理器真读 182 控件、
真读树节点、真选菜单项；隔离 Edge 地址栏真写并读回；计算器真点按钮；
Chromium 诊断给出四条建议。真机过程中修掉 3 个既有 bug（UIA 深度参数、
VK_NULL、iface_value 属性形态），详见 CHANGELOG。

## v0.16.0 — 评测剩余缺口清零

按路线图第 1 项推进：`docs/EVALUATION.md` 从 36 PASS / 8 PARTIAL / 1 FAIL /
5 BLOCKED 推到 **41 PASS / 7 PARTIAL / 0 FAIL / 2 BLOCKED**。

1. **开始菜单 UWP 覆盖**（app/system_actions.py）：`Shell.Application` 的
   `AppsFolder` 枚举打包应用（计算器这类无 `.lnk` 的 UWP/MSIX），只收严格
   AUMID 格式 + 危险名/危险 AUMID 黑名单；确认与执行前按 app_id + AUMID
   双重绑定。顺带修掉真安全问题：60 秒缓存会让目标变化复核漏检，复核与
   执行现在强制刷新后再对账。13 条判据含真 Shell COM 枚举。
2. **四项真入口复测**（tools/eval_gap_check.py，5/5 绿）：#45 真输入框承载
   12001 字→工具层拒绝、真剪贴板未变；#46 临时 .lnk 故障注入验证改目标/
   删除均拒绝；#47 真 `#32770` 对话框置前台阻断 `target=active`；
   #22 两个独立进程经 SQLite `last_undo` 真撤销；#25 真启动计算器后关停。
3. 只隔离系统状态，不 mock 安全判据；5 轮变异全红，累计 22 轮。

仍未清零：#10（满电接电，无法安全触发低电量）、#33（UI 入口未复现批准后
目标变化，工具层 revalidate 已由 e2e_smoke_v012.py 覆盖）；另有 7 条 PARTIAL
（#9/#13/#14/#23/#30/#32/#40）保留原状，不虚报。

## v0.15.0 — 阶段 3 全双工语音

架构意见书第 ⑥ 条落地：任务自主执行（v0.13）与观察闭环（v0.14）成熟后，
语音从「播完再听」升级为「播报时也在听，开口即可打断」。

1. **app/full_duplex.py（新模块）**：TurnTracker（单调 turn_id，打断作废旧回调）、
   ProgressAnnouncer（2.5s 间隔 + 同名步骤 8s 抑制 + 重试标记）、
   BargeInDetector（连续 3 帧人声 + 1.5s 冷却）。纯逻辑、可注入时间、无 Qt。
2. **播报 lane**：ChatPanel 真发 `progress_announce`，main 接
   `voice_bar.announce_progress`；只在语音会话播，`enable_progress_voice` 可关；
   不叠加、卡死 20s 兜底释放。
3. **说话打断**：进度播报期间麦克风保持开启；命中打断立刻闭嘴、turn 失效、
   进入 8 秒指令采集；识别结果走 v0.11 插话路由（停止/紧急/排队），不另造通道。
   旧 ASR/TTS 结果按 turn 丢弃，唤醒词命中也停播报。

验证：753/753 全量绿 + 5 轮变异全红 + E2E 真链路 3/3。

## v0.12.0 — 长任务扩展

七项修复 + 18 条新判据 + 5 轮变异验证 + 655/655 全量绿 + 端到端真实链路冒烟：

1. **P0 resolve_action 断链修复**：main.on_ok 带 `image_url` 调用，chat_panel/worker 签名缺参数 → 所有成功动作 TypeError 断链。签名补参 + 全链透传。
2. **undo 凭据链修复**：execute_verified 返回 4 元组（新增 undo_backup），ActionWorker ok Signal 扩 6 参数，批量回滚按 `value["result"]["backup"]` 恢复写入类动作原文件——此前批量回滚对文件/Office 写入实际失效。
3. **fill_verified 不再丢弃**：读回验证不一致加「⚠」警告前缀、无法自动验证加「请目视核对」后缀，模型与用户都能看到"写入成功但内容可能不对"。
4. **上限提升**：max_steps 默认 12 / 上限 32；workflow_max_side_effects 默认 16 / 上限 32；workflow.MAX_STEPS=32。
5. **视觉模型可配置**：`ai.vision_model` 覆盖两处截图硬编码，切供应商不再把 DeepSeek 模型名发给别家 API；空/缺省回落 deepseek-flash。
6. **收尾催办**：模型宣告完成但已批准计划还有可执行步骤时，注入一次系统催办（每轮恰一次防死循环），漏步任务不再静默烂尾。
7. **任务完成判定**：收尾时上报工作流失败/中止状态；有失败步骤的任务记「部分失败」而非 completed。

端到端实测（tools/e2e_smoke_v012.py，3/3 绿）：真 ChatWorker → 真计划批准 → 真 ActionWorker（revalidate/execute/verify）→ 真实文件写入 → .bak 备份凭据落地 → 催办补完 → completed；被拒步骤 → last_workflow_has_failure=True 且文件不被改动。

## v0.14.0 — 架构意见书阶段 2：持续视觉观察与重规划

按 docs/ARCH-REVIEW-2026-11-25.md 的阶段 2（持续视觉观察与重规划）全量落地。
铁律：截图是证据不是验证——只有 UIA/OCR 可读文字才判后验达成；未知绝不重放副作用。

1. **ObservationService**（app/observation.py，新模块）：目标重定位（窗口移动/缩放后
   按标题找回）、动作前基线、连续帧稳定等待（超时如实 stable=False）、语义后验断言、
   UIA 不可用时本地 OCR 降级；视觉定位只给坐标建议、绝不自动点击（mouse_click 闸门不动）。
   可注入探针、无 Qt；真 win32 窗口探针测试在列。
2. **ProviderAdapter**（app/provider_adapter.py，新模块）：修复真实 bug——当前 agnes 配置
   却把 deepseek-flash 发给它；显式 vision_model > 按供应商能力 > 历史默认。
3. **unknown 再观察闭环**：AgentRuntime.observe_and_resolve 对 reobserve 步骤重新观察+
   断言（met→skip / not_met→replan / unknown→reobserve，都不重放）；ChatWorker 收尾
   一次性注入观察提示；chat_panel 生产路径默认注入 ObservationService
   （`agent.enable_observation=false` 可关）。

验证：720/720 全量绿 + 5 轮变异全红 + E2E 真链路 3/3 + 开发版真启动无 crash。

## v0.13.0 — 架构审查落地

外部审查 docs/ARCH-REVIEW-2026-11-25.md 剩余三项全部完成（全双工语音/提权代理按结论放远期）：

1. **unknown 截图保留**：失败/不确定结果保留截图 + 视觉模型切换；只有用户拒绝（动作未执行）才丢图。
2. **统一 ActionResult 契约**（app/action_result.py）：三类历史结果归一化为单一真相源（execution / verification / observation / undo_receipt / idempotency_key / 时间戳）；`verified=None` 不再冒充成功。
3. **AgentRuntime 抽取**（app/agent_runtime.py）：独立于 Qt 的任务状态机 + 追加式事件日志 + 幂等恢复对账 + 三道预算闸；ChatWorker 真接线，催办携带运行时给定的精确步骤规格，调度不再由模型独扛。

验证：681/681 全量绿 + 7 轮变异全红 + 真链路冒烟含 Runtime 事件日志/恢复对账 + 真启动验证。

## Phase 1 — 把"一件事"做成闭环（已完成主体）

已完成：AgentRuntime 工具循环与确认握手；任务运行时（进度条/只读有限重试/副作用不重放）；断点续跑（步骤状态/续跑选择/已完成动作不重放）；计划预览与批量确认；设置窗口六页；单实例 + 命令行 IPC；流式输出；会话记忆（SQLite）；滚动摘要与长期记忆；费用统计与预算告警；操作审计 + 查看器；任务记录；执行后验证；全屏自动隐藏；Explorer 右键；桌宠 GIF 五状态 + 皮肤系统（v0.10）；Token/费用；网络策略；M1 能力注册表；M2 权限中心 v1；Edge CDP 浏览器 v1；系统动作面 v1；打包与首启 v1。

## Phase 2 — 让 AI 真正"懂这台电脑"（已完成主体）

已完成：文件索引（FTS5 trigram + 增量）；文档读取（PDF/DOCX/PPTX/XLSX/图片 OCR/分块续读）；打开本地文件白名单；选中文本浮条；屏幕区域问答；本地屏幕 OCR；触发器 + 每日提醒；M1 真实任务基线（10 条：9 PASS / 1 PARTIAL / 1 BLOCKED 记录在案）；文件操作 + 办公编辑全家桶（v0.9）；系统维护闭环（v0.3）；任意软件操作（v0.4）；工作流编排（v0.5）。

## Phase 3 — 系统级融合（部分完成）

已完成：语音闭环（edge-tts/KWS/声纹/插话控制通道 v0.11）+ 全双工进度播报与说话打断（v0.15）；观察循环 observe_screen（v0.11）；动作后截图进模型（v0.10.3）；紧急刹车 + 批量回滚（v0.8）；评测集 50 条（41 PASS / 7 PARTIAL / 0 FAIL / 2 BLOCKED，见 docs/EVALUATION.md）；21 条安全回归自动化。

## 下一步（按优先级，实地缺口）

1. ~~**评测剩余缺口清零**~~ **v0.16.0 已完成主项**（41 PASS / 0 FAIL）；仅剩 #10 低电量环境不可复现、#33 UI 入口未复现目标变化，以及 7 条 PARTIAL 待逐条提升。
2. ~~**L2 UIA 逐类放量**~~ **v0.17.0 已完成**：按钮 / 输入框 / 菜单 / 树 / 表格逐类实测（真机 7/7），Electron/Chromium UIA 残缺有 `diagnose_uia` 四条退路提示。
3. ~~**L3 坐标点击 auto 档验证**~~ **v0.18.0 已完成**：几何护栏（分辨率/DPI/工作区/窗口矩形比对 + 坐标红区）+ 真机 15 帧稳定性实测（0 漂移/0 变化）；**决策维持默认关闭 + 仅试验档，不放默认档**（单机稳定 ≠ 跨设备稳定）。
4. ~~**all_once 教学与 T3 批量 UI**~~ **v0.19.0 已完成**：设置页三段教学（开启/发起/验证）+ 任务面板「执行方式」列、语义配色与逐步明细；T3 三单步如实显示「单项 3」。
5. ~~**后台任务队列**~~ **v0.20.0 已完成**：独立调度器 + SQLite 队列 + 定时任务管理页；到点只提醒，续跑需显式开启且每步仍复核。
6. **文档读取增强**：表格结构还原、批量文档摘要、更多附件格式。
7. **Agnes 401 / PAT 轮换**：备用供应商账号与 token 生命周期管理（运维项）。
8. **计划步骤匹配对快照漂移的容错**（v0.19.0 实测发现）：`_match_planned_action`
   严格比较整个 `value`，同文件 append 的计划值含 size/mtime 快照，前步写入后
   快照变化即被判为计划外、降级逐项确认。需在不放宽目标复核的前提下做
   「非安全字段忽略」匹配，并把降级原因写进执行方式列。

## 验收口径

- Phase 1：一句"打开记事本，写 200 字产品介绍，保存到文档"能先展示计划，批准后分步完成、每步可见可取消；重启后记得上次对话；关窗不崩线程。✅ 已达成
- Phase 2："找上周那份关于 XX 的 PPT，总结第 3 页"能定位→解析→总结；电量 20% 时桌宠主动提醒。✅ 已达成
- Phase 3：离线也能唤醒、记事、找文件；联网能跨应用完成任务；所有动作可审计、文件操作可撤销。⚠ 部分达成（语音闭环✅ / 全双工播报与打断✅ / 跨应用操作✅ / 审计撤销✅；离线唤醒与记忆 RAG 未做）

## 测试

```powershell
cd D:\AI-Desktop-Pet
& "C:\Users\xyb\AppData\Local\Programs\Python\Python312\python.exe" -m unittest discover -s tests -v
```

当前：872 项单元测试 + 7 套端到端/真入口冒烟（tools/e2e_smoke_v012.py 含 Runtime 断言；
tools/e2e_smoke_v015.py 含全双工播报→打断→插话；tools/eval_gap_check.py 含五项评测缺口真入口；
tools/e2e_uia_tiers.py 含 L2 逐类真机实测 7/7；tools/e2e_l3_coord.py 含 L3 几何护栏真机实测 10/10；
tools/e2e_all_once_ui.py 含 all_once/T3/快照漂移真链路 4/4；
tools/e2e_background_queue.py 含后台队列真 SQLite/真面板 5/5）。
涉及第三方库 API 的改动（sherpa-onnx/pywinauto 等）必须带真库测试，不能只靠 mock；接线类改动必须真启动验证。

## 变异测试纪律（v0.12.0 起固化）

- 每个新判据至少配一次变异验证：改坏源码 → 判据必须变红 → 脚本还原（**绝不用 git restore**，会回滚全部未提交改动）。
  最新一轮：tools/mutation_check_v020.py（10 轮，含配置归一化/续跑闸门/槽位绑定/槽位去重/错过补跑/幂等标记/降级可见/设置落盘/面板声明/立即开始信号；累计 52 轮）。
- 变异点必须落在真执行链路上——mock 边界测不出真问题（v0.12.0 实测教训）。

## 性能预算（普通轻薄本）

- 不跑本地 LLM；本地只放 KWS/VAD/OCR/embedding/可选小 ASR，主推理走云。
- 空闲 CPU < 1%、内存 < 150MB、启动 < 2 秒、首 token < 1.5 秒。
- 聊天窗关闭即停环境轮询；电池模式降帧、暂停后台采样、语音按需。
- 截图先裁剪/缩到 1280px；优先本地 OCR，只把文字送云端。
