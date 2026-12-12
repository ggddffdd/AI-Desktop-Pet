# AI Desktop Pet 路线图

> **⚠ 权威来源提示（2026-11-28 补）**：本文档的「版本演进总览」只记到 v0.34.0，
> 「下一步」「测试」「变异测试纪律」几节的具体数字（如"1236 项单元测试"
> "累计 179 轮变异"）也停在同一时间点附近，没有跟上后续版本——v0.35.0 起直到
> 最新版本（v0.72.0+）的全部进展只写在 `CHANGELOG.md` 里，那里逐版本认真维护、
> 数字可信（例如全量测试数、变异点数都在每条记录里写明）。**判断某项能力是否
> 已完成、或查当前测试/变异测试规模，以 `CHANGELOG.md` 为准，不要以本文档这几节
> 的旧数字为准。** 下方 Phase 3 验收口径已按实际情况修正（离线唤醒/记忆 RAG/清空
> 回收站均已完成），其余章节保留原文作历史记录，不逐条重写。

更新：2026-11-26（v0.33.0 视角：**系统级 AI 转向**——v0.27.0 纯大脑收口锁起的 27 项
亲手干活能力全部解封回到工具面，大脑工具面 32→59（40 动作+19 只读）。起因：派单链路
从没跑通（审计 delegate_* 零记录、名册只有 dsh），纯大脑定位导致「大部分软件控制不了」。
解封一处开关（_BRAIN_DISABLED_ACTIONS 清空）全局生效、有界可逆；派单降级为可选
（用户点名或需专门 Agent 时才用）。安全闸门独立保留：is_high_risk 不参与解封，
删文件/结束进程/发送付款永远逐项弹窗、auto 不豁免。全量 1282/1282、变异 5/5、
E2E tools/e2e_system_ai.py 全过。下一有界组：解封后实机观察模型是否真用回手脚能力、
需要的话再优化工具选择提示；第 12 Agnes PAT 轮换仍待大哥定方向）

原则（2026-11-26 大哥重新定义）：**雪糕 = 能控制电脑一切的系统级 AI（大脑兼手脚）。**
大哥明确「我要的是系统级 AI、AI 电脑，应该可以控制电脑上的一切」，v0.27.0 的
「纯大脑、干活全转派」是误区——派单没跑通 + 能力被锁 = 两头落空。现在：
① 普通电脑操作（开软件/点按钮/填表/键鼠/文件办公/网页）雪糕自己直接做；
② 需要专门 Agent 的能力或用户点名 X 时，才派单（可选，不再唯一路径）；
③ 系统感知（CPU/磁盘/进程真数据）仍是本职体感。

派单语义（大哥明确）：**不自动挑人**。大哥说"让 X Agent 干 Y"，雪糕就派给 X、回传 Y 的结果，
绝不自己换人或用自己工具代替被派 Agent。名册只负责"找得到、喊得应"，不做智能路由。
高风险动作与所有副作用仍需逐项确认，这条护栏不因解封放松。

历史原则仍然有效：先做闭环再扩能力；计划批准只覆盖低风险步骤（或显式 all_once），
高风险步骤始终单独确认。

## 战略转向：v0.21.0 起的主线（2026-11-25 定）

### 为什么要拐

大哥原话：陷入误区、在重复造车轮。电脑上已有海量更专业的 Agent（TRAE / Qoder /
Grok Bot / 小臭玩AI / dsh / claude / codex / Kimi / 千问 / 智谱 / ima / NovelFactory…），
雪糕自己做文件/办公/系统优化的每一分投入都在跟它们重叠。真正稀缺的是**一个常驻、
了解这台电脑、能把这些 Agent 串起来调度的入口**——即"大脑+手脚"里的前者。

### 实地核查结论（决定地基，不照抄知微的分析）

- **AgentHub 确实扫到了 30 个 Agent**（大哥 2026-11-25 截图实证：全部 30 /
  桌面应用 23 / 命令行 7 / 上次扫描 12:16:41；Kimi、豆包、豆包工作、千问、
  智谱清言、TRAE CN 等卡片带"发布商·类别"标签）。本体在
  `C:\Users\xyb\.dsh\bot\workspace\agent-hub`（多 Agent 圆桌导演台，Electron + TS，活跃）。
  **更正早前误判**：曾只查配置文件的 `chatMembers`（8 个模型成员）就断言"没有名册"，
  错了——那是聊天成员，不是第一页的扫描结果。
- **但这 30 个不能直接读**：`src/main/scanner.ts` 的 `scanAgents()` 每次启动全量重扫，
  结果只放内存 `cachedAgents`；落盘的只有 `lastScanAt` 时间戳，配置里 `customAgents` 为空。
  唯一出口是 Electron 内部 IPC（`IPC.agentsList`），只有 AgentHub 自己的界面能调，
  雪糕从进程外够不着。**结论**：扫描逻辑（`scanner.ts`：快捷方式 / Program Files /
  npm bin / PATH 四路收集 + 排除词）可以照着移植成 Python 版给雪糕用，不必重造扫描器；
  但要雪糕自己的名册文件落盘，才记得住谁擅长什么、谁被大哥确认过可派单。
- **派单通道分三档**（名册必带此字段，否则会派给够不着的 Agent）：

  | 档位 | 代表 | 能力 | 是否本轮范围 |
  |---|---|---|---|
  | CLI 全自动 | dsh / claude / codex | 任务送进去、stdout 回执带回来；dsh 已在 AgentHub 验证 `dsh --profile headless {{prompt}}` | ✅ 本轮先做 |
  | GUI 半自动 | TRAE / Qoder / 豆包 / 千问 / Kimi / 小臭玩AI | 打开→填提示词→人工点发送，回执靠 UIA/OCR 读回 | ✅ v0.25.0（G4） |
  | 只读观察 | 无可调用入口的 | 仅登记，不派单 | ⏸ 后置 |

- **大哥否掉"自动路由"**：以前确有过马维斯/小臭/Grokbot 分工，现在不需要。
  交互形态定为"我点名谁干什么，你把结果拿回来"，不做模型自选执行者。

### 主线任务（新第 6-9 项，替换原 6-8 项）

6. **CLI 派单闭环**（v0.21.0）：名册（本地 JSON，记录可执行命令/参数模板/能力标签/
   禁区）+ 派单工具（`delegate_cli`：只允许名册内、注入任务文本、超时杀进程树）+
   结果回传（stdout/stderr 结构化进 ActionResult，失败如实报）+ 设置页教学与开关。
   安全：默认关闭；命令模板禁止 shell 元字符注入；工作目录白名单；不代管 Key。
7. **回执账本与验收**：派单结果进任务记录（谁派的/派给谁/回执摘要/退出码），
   雪糕用现有只读系统感知做验收（派 dsh 清完，自己读磁盘核对），不重复实现副作用。
8. **GUI 半自动派单**（v0.25.0 已完成，G4 方向 A）：名册扩 channel=gui 登记 GUI Agent
   （app_name/输入框/回执 locator）；`delegate_gui` 复用 open_app/ui_fill 护栏打开→填提示词→
   **停下等人工发送（绝不自动点发送）**；UIA 残缺填不了如实标需人工，不降级坐标。回执靠
   UIA/OCR 读取（大脑编排），读不到就如实标"需人工确认"。权限默认关且须同时持有填词权限。
9. **名册自维护**（v0.26.0 已完成，G5）：移植 AgentHub 扫描发现逻辑为只读 Python 扫描器，
   定期提醒（设置页开关，默认关）+ 大脑只读 `agent_scan` 现扫现报新增/失效；**扫描只提示，
   绝不自动入册/启用/停用/删除**，候选由大哥点名确认入册（`agent_register` 逐项确认，只接受
   现扫候选）；GUI 候选入册即「待配置」，locator 绝不猜，人工补全前不能派单。

### 被重新定位的存量（不删代码）

- 36 个现有动作（clean_temp_files / end_process / xlsx_write / mouse_click …）：
  **保留但降级为验收工具 + 兜底**，默认是"派给 Agent 做"而非"雪糕亲自做"。
- 系统感知、观察闭环、全双工语音、ActionResult/AgentRuntime、任务面板：
  这些正是"大脑"的地基，继续保留并作为派单闭环的支撑。
- 文档读取增强（原第 6 项）：降级为按需能力，不占主线；派单后被派 Agent 更擅长。

## 版本演进总览（v0.2.0 → v0.34.0）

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
| v0.20.0 | 后台任务队列 | 独立调度器 + SQLite 持久化 + 定时任务管理页；到点只提醒，续跑需显式开启 |
| v0.33.0 | 系统级 AI 解封 | 大哥定调「要能控制电脑一切的系统级 AI」；v0.27 锁起的 27 项亲手干活能力全解封（收回集合清空，一处开关可逆），工具面 32→59（40 动作+19 只读）；派单降级为可选（点名或需专门 Agent 时才用）；提示词重写为「亲手干活优先」但嘴炮/真验收/红区/高危逐项弹窗护栏全保留；高危闸门 is_high_risk 独立于解封、auto 不豁免。1282 测试＋变异 5/5＋E2E 真启动记事本/真写剪贴板 |
| v0.34.0 | BrowserSkill 接入（当前版本） | 大哥问「接 BrowserSkill 会不会更好」→ 先真机验证 daemon/扩展/VOM 读回全绿再动手。`app/browser_skill.py` 包装 bsk CLI：argv shell=False、daemon 非 detached 随雪糕进程、Agent Window 隔离、写动作绑 session、页面文字不可信、拒密码验证码。六工具（3 低风险/1 只读/3 高风险逐项确认），独立开关 allow_browser_skill 默认开；旧 browser_* CDP 通道保留兜底。工具面 59→65（45+20）；1304 测试＋变异 7/7＋E2E 15/15 真会话真页面读回 |
| v0.32.0 | 三处真 bug 修复 | 视觉硬编码 deepseek-flash 致 Agnes 404→ProviderAdapter 按配置解析；打字「小臭文AI」无 ASR 纠错→打字/语音共用保守纠错 ＋ agent_scan query 返回 exact/near 同音候选；delegate_cli GBK 回执乱码→乱码特征+gbk 回退；收编另一会话意图识别改动。937→1281 测试 |
| v0.31.0 | 点名 Agent 打开修复 | ASR 本机候选单字“文/玩”保守纠错、精确名称与普通文章/引用/重命名语境保护；点名缺失立即只读扫描、不索要路径不改派；delegate_gui open/prompt 双模式，未入册精确候选仅打开且不写名册，扫描目标执行前与 revalidate 双重绑定、已登记目标确认字段绑定、停用不可绕过；仅打开不借用填词权限，验收模式归一化与账本语义明确；31 判据＋变异 M92–M107，工具面与确认闸门不变 |
| v0.30.0 | 纯大脑 UI 收口 | 权限页移除 13 组已收回控件，保留维护/只读感知/派单/工作流/信任；原始权限字典无损保留；allow_ui_fill 收窄为 GUI 派单内部填词且双闸门不变；电脑管家 8 卡只预填不发送；15 判据＋变异 M85–M91，工具面与执行闸门不变 |
| v0.29.0 | 系统维护加强 | 新增只读 maintenance_checkup：统一资源/进程/启动项/网卡/故障统计，证据化建议、单项降级、故障脱敏；六类维护动作定向验收，不自动回读/重放；索引执行时间锚点、DNS unknown、IP 仅网卡验证、部分清理/回收站语义纠正；35 判据＋变异 M72–M84，工具面 31→32 |
| v0.28.0 | 派活思路加强 | 五步工作流：意图澄清（关键缺口最多 3 问）→任务拆解（依赖/冲突）→可复制派单提示词（目标/上下文/边界/交付/验收）→按真实名册建议→等点名；新增只读 list_agents（脱敏名册、停用/pending/通道未开启隔离、suggestion_only、auto_selected=None）；不自动选人/派单/发送，安全闸门不变；20 判据＋变异 M62–M71，工具面 30→31 |
| v0.27.1 | 纯大脑加固·硬拒幻觉守卫 | 执行边界两处硬拒被收回的手脚能力（agent 循环前置守卫＋_prepare_plan._validate）：模型幻觉直调被砍动作回 brain_disabled 只读回执并引导派单，绝不触发执行/产生副作用；含被砍步骤的计划校验即拒。引擎机制测试载体迁到保留动作（rebuild_index/open_settings/network_repair/ui_read_control），机制断言原样保留；5 条新守卫判据＋变异 M58–M61 |
| v0.27.0 | 纯大脑转向·先砍干活能力 | 收回大脑工具面：capabilities brain 子集过滤（27 手脚工具），TOOLS/propose_plan enum 57→30（13 动作＋17 只读），SYSTEM_PROMPT 纯大脑定位重写（思考/派活/验收/维护，帮用户想清楚再派）；注册表与引擎完整保留，delegate_gui 内部 open_app/ui_fill 不断，工作流/观察引擎零破坏 |
| v0.26.1 | 计划快照漂移容错（后置第 11 项） | _match_planned_action 计划身份比对只忽略 snapshot 新鲜度指纹（同文件多步 append/overwrite、同工作簿多步写单元格不再误判计划外），其余字段严格相等；value_key/revalidate/高风险逐项确认目标复核一概不放宽 |
| v0.26.0 | G5 名册自维护 | 只读扫描器（移植 AgentHub scanner.ts：CLI npm/PATH + GUI 快捷方式，危险宿主护栏）+ 定期提醒（默认关、指纹去重、只提醒不执行）+ 大脑只读 agent_scan；agent_register 逐项确认入册（只接受现扫候选，CLI basename+{{task}}，GUI 待配置 locator 绝不猜）；设置页名册管理/补全 locator |
| v0.25.0 | G4 GUI 半自动派单 | 薄编排+GUI 名册（channel=gui）：delegate_gui 复用 open_app/ui_fill 护栏打开→填词→停下等人工发送（绝不自动点发送）；UIA 残缺如实标需人工不降级坐标；权限默认关且须同时持有填词权限；回执 UIA/OCR 由大脑读回；G3 账本扩 GUI |
| v0.24.0 | G3 回执账本与真验收 | 结构化回执账本（派给谁/退出码/stdout摘要/谁派的）+ 任务面板独立展示 + 大脑驱动只读验收钩子（代码不自动回读/重放） |
| v0.23.4 | P3 鲁棒性/一致性/文档 | 执行态如实（recover 据实对账）+ 流式 tool_calls 缺 index/截断鲁棒 + 派单默认值一致 + 名册通道字段/forbidden 变活 + 静态杂项核实清理 |
| v0.23.3 | G2 嘴炮硬兜底 | 零工具调用却承诺/谎称已发起 → 催办一次，再空转硬改如实「我没有发起任何操作」，不强制 tool_choice |
| v0.23.2 | G1 优先派单通用化 | 未点名一般任务也优先派单（先问派给谁，绝不自己挑 Agent），自用工具降兜底，只读感知仍直接做 |
| v0.23.1 | 护栏与承诺一致（P2） | 预算闸全覆盖 + 模型轮数接线 + all_once 透传 + 信任按目标记账 + 叫停免确认 + 自动发现护栏 + 动作协作取消 |
| v0.23.0 | 派单闭环如实性 | 回执带回真 stdout/状态 + 中文乱码兜底 + 超时/叫停/失败标志不冒充 + worker 竞态 |
| v0.22.1 | 防嘴炮铁律 | 「已发起请求」必须真调了工具；open_website 与 browser_navigate 分工 |
| v0.22.0 | open_app 任意应用 + 打字停下修复 | 四路应用发现（开始菜单/桌面 lnk + App Paths + PATH）+ 打字「停下」busy 生效 |
| v0.21.1 | 点名就派 + 叫停机制 | 拆白名单 + PATH 自动发现 + delegate_stop 叫停杀树；派单默认开，每单仍逐项确认 |
| v0.21.0 | CLI 派单闭环 | 战略转向后首个版本：Agent 通信录 + delegate_cli + 真回执/超时/失败如实报 |

## v0.31.0 — 点名 Agent 打开修复：ASR 纠错＋仅打开模式

修复真实故障链：“小臭玩AI”被 ASR 听成“小臭文AI”，目标未入册后大脑没有扫描桌面，
反而反复索要路径或改派 dsh。只补派单恢复与打开语义，不恢复大脑手脚工具：

- **ASR 本机候选纠错（`voice`）**：只接受真实 GUI 名称的单字“文/玩”差异，名称至少
  4 字符且含字母/数字；先收集所有精确名称片段，原文精确命中时保持原样，两个同音候选
  并存也不互改。短名、多字差异、普通文章、引号内名称、重命名语境与扫描失败均保留原文。
- **点名缺失恢复（`ai_client.SYSTEM_PROMPT`）**：`list_agents` 查不到点名目标时立即调用
  只读 `agent_scan`，同时核查开始菜单与桌面；不索要 `.exe/.lnk` 路径、不改派其他 Agent。
  精确同名且用户仅要求打开时进入确认，近似候选只列出供用户选择。
- **GUI 双模式（`delegate_gui`）**：`open` 只打开并核对窗口，不填词、不发送、不读取 locator；
  `prompt` 保持打开→填词→人工发送。工具 schema 的 `task` 可选、`mode` 为显式枚举，动作仍高风险。
- **未入册目标边界**：`open` 仅接受本轮精确扫描候选，不写名册；扫描器内部可附带快捷方式
  路径用于执行前绑定，普通 `agent_scan` 不暴露该路径。执行前清应用发现缓存并复核精确名称与
  原快捷方式，变化即取消；`revalidate` 返回新确认值前也比较原扫描绑定，单项确认不能借目标
  偷换绕过；已登记目标同样绑定原应用、窗口标题与输入/回执 locator，`execute` 再次复核窗口与
  回执绑定。显示名解析不会绕过停用记录；pending 仅可打开，填词仍要求 locator。
- **权限与兼容**：仅打开只要求 `allow_delegate_gui`，不借用 `allow_ui_fill`，不受 `ui_mode=off`
  影响；填词模式双闸门不变。验收提示统一归一化模式；账本明确“仅打开、未填词、未发送”，
  不写成已派任务。旧确认值无 `registered` 字段时按已登记兼容。代码不自动改安全配置。
- **验证**：31 条新判据（点名打开 30＋G5 扫描 1），相关回归 **208/208**，全量
  **1236/1236**（skipped=3，基线 1205＋31）。变异 M92–M107（ASR 不纠错/精确名被改/
  删扫描铁律/open 调 filler/未入册状态谎报/近似目标放行/仅打开借用填词权限/无窗口报验证通过/
  引号内名称被改/revalidate 接受目标偷换/验收模式不归一化/仅打开账本谎报派单/已登记绑定被绕过/
  改名为语境被改/普通文章被改/execute 接受窗口偷换）全部改坏必红＋字节级还原复绿。
  大脑工具面仍 32、执行注册表仍 40，27 个已收回工具与逐项确认不变。
- **后续**：第 10 文档读取增强仍后置且需另行授权；第 12 Agnes PAT 轮换需大哥定方向。

## v0.30.0 — 纯大脑 UI 收口：权限页与电脑管家卡片

大哥「继续推进」释放的下一有界组。只清理会诱导雪糕亲自干活的可见 UI 与文案，
不删除注册表或引擎、不恢复 27 个已收回工具、不自动选 Agent/派单/发送，执行与确认闸门不变：

- **权限页只留纯大脑入口（`settings_panel`）**：移除应用、网站、独立 Edge、剪贴板、开始菜单、
  窗口、媒体、本地文件、文件写入、快捷键、点击、选择、坐标点击 13 组控件；保留系统维护、
  只读控件感知、GUI 派单填词、CLI/GUI 派单、名册、工作流、会话信任与自动执行档位。新增
  「雪糕只思考、派活、收执验收和做系统维护」说明，旧权限不回退为亲自执行。
- **无损保存（`settings_panel._save`）**：以 `cfg.load()` 返回的原始权限字典为底，只更新页面
  可见字段；不用仅含已知字段的 `permission_audit.snapshot()` 当保存源，旧键与未知引擎选项
  原样保留。网站 UI 已移除，失效旧域名不再阻断其他设置保存；审计 diff 仍只看已知字段。
- **GUI 派单填词权限收窄**：`allow_ui_fill` 页面文案明确只用于 `delegate_gui` 给点名的 GUI Agent
  填提示词；仍需同时开启 `allow_delegate_gui` 且 `ui_mode != off`。密码/验证码永不读取或填写，
  填完等人工发送，UIA 读不到不降级坐标，绝不自动点发送。`capabilities`/`delegate_gui` 未改。
- **电脑管家卡片文案收口（`card_panel`）**：8 张卡片与既有路由不变（6 绿只读、2 黄维护）；
  副标题改为“只读感知与系统维护；亲自干活交给点名的 Agent”，底部明确“只预填需求，仍需你发送”。
  点击只发预填信号，不派单、不发送、不触发额外采样。
- **验证**：15 条新 UI 判据（删除 1 条过期域名 UI 判据，净 +14），覆盖控件/文案不出现、保留面、
  旧权限与未知键、失效域名、双向保存、GUI 双闸门、旧权限不恢复大脑工具、卡片分级与只预填；
  相关回归 **229/229**，全量 **1205/1205**（skipped=3）。变异 M85–M91 全部改坏必红＋字节级
  还原复绿。真实 Qt 控件 E2E 通过，AST 计数无新增（SILENT_SWALLOW 74、STR_IN_TUPLE 17），
  f-string 混合为 0，ruff/py_compile/diff check 通过。大脑工具面仍 32、执行注册表仍 40。
- **下一组（需另行授权）**：第 10 文档读取增强；第 12 Agnes PAT 轮换仍需大哥定方向。

## v0.29.0 — 系统维护加强：统一只读体检＋定向验收

大哥「系统维护加强开工」释放的下一有界组。只增强维护感知与验收，不新增维护执行动作，
不恢复被收回的手脚，不自动修复、不自动选人/派单/发送，执行与确认闸门不变：
- **统一只读体检（`maintenance_health` + `ai_client`）**：新增无参数 `maintenance_checkup`，
  汇总 CPU、内存、固定磁盘、进程数/短时高占用、启动项数量、活动网卡、开机时长与近 24 小时
  故障统计；`ok=True` 仅表示报告生成成功，整体状态 critical/attention/no_flagged_issues/unknown。
  报告恒 `read_only=True`、`auto_fix=False`，明示未扫描临时清理、未检查索引、未测试因特网、
  未检查回收站；综合体检/优化建议先体检，针对性修复仍走各自诊断工具。
- **证据与隐私**：CPU 0.3 秒瞬时采样；磁盘 critical＝剩余 <10GB 或已用 ≥95%，warning＝
  剩余 <25GB 或已用 ≥90%；启动项 ≥20 只建议复核；单进程短时 CPU ≥80 先读真实 PID；故障
  ≥1 只建议按应用/时间核查。故障仅返回数量、达到上限标志、不可用日志名/异常类型，不返回
  source/application/fault_module/exception_code/events；`evaluate()` 再次脱敏。
- **定向验收**：维护动作获批准后才注入 `acceptance_note`，代码不自动回读、不自动重放。
  清理复扫并区分回收站空间；结束进程按名称核对 PID；启动项回读且恢复走撤销；索引用实际
  搜索核对；DNS unknown 不声称恢复；IP 续租只验证网卡；打开设置页不代表改选项。用户拒绝
  执行时无验收提示。
- **验证语义**：索引执行写 `_rebuild_started_at`，verify 要求 `last_scan >= started_at`；
  flush_dns 退出码 0 仍 `verified=None`；renew_ip 只验证活动网卡；部分临时清理失败改报
  「清理部分完成」，只有清空回收站才真正释放空间。大脑工具面 31→32（13 动作＋19 只读），
  capabilities 执行注册表仍 40、27 个被收回工具未回归。
- 验证：35 新判据＋变异 M72–M84（删体检工具/武装清理/关 CPU 阈值/磁盘 critical 降级/
  删网络 finding/绕故障脱敏/核心缺失误报健康/删验收钩子/DNS 谎报恢复/绕索引锚点/删 DNS
  说明/部分清理谎报完成/拒绝仍注入验收）改坏必红＋字节级还原；focused **102/102**，全量
  **1191/1191**（skipped=3，基线 1156＋35）。AST/f-string 无新增高危项，真实只读 E2E 通过。
- **后续**：设置页权限开关/卡片面板干活卡片 UI 清理已在 v0.30.0 完成；第 10 文档读取增强仍后置。

## v0.28.0 — 派活思路加强：澄清、拆解、拟词、名册建议

大哥「继续推进」释放的下一有界组。只做派活思路，不碰执行闸门、不自动路由：
- **五步工作流（`ai_client.SYSTEM_PROMPT`）**：① 识别目标/范围/材料/交付物/验收/约束，
  只问会改变执行结果的关键缺口（一次最多 3 问，合理假设写明后继续）；② 拆可独立验收步骤、
  标依赖，有依赖串行、互不冲突才并行，避免多方同时改同一文件；③ 每步给可直接复制的提示词，
  含目标/上下文/步骤/边界/交付物/验收/失败如实报告，不编路径或能力、不写密码或 Key；
  ④ 建议前先读 `list_agents`，按真实 channel/category/capabilities/forbidden 给理由，停用/pending/
  通道未开启不能当可派对象；⑤ 输出结构化简报后请用户点名，只有点名才 delegate。GUI 仍人工发送。
- **只读名册视图（`agent_registry.delegation_view`）**：available/unavailable 分组，安全字段仅
  id/name/channel/category/capabilities/forbidden/status；command/args_template/work_dir/app_name/
  input_locator/response_locator 专用字段一律不暴露，可编辑自由文本中的路径/命令/参数/密钥样式
  整体脱敏。恒 `suggestion_only=True`、`auto_selected=None`，不选择、不派单、不改名册。
- **只读工具 `list_agents`（`ai_client`）**：无参数；CLI/GUI 任一客户端已注入即可读，并只把真实
  开启的通道标为 available，单开时另一通道标 channel_disabled；均未开启时如实报「通信录未就绪」。
  大脑工具面 30→31（13 动作＋18 只读）；capabilities 执行注册表、SIDE_EFFECT_TOOLS、
  delegate_cli/gui、确认与发送红线全不动。
- 验证：20 条新判据（名册状态/通道过滤/字段与自由文本脱敏/不改盘/CLI+GUI 回退/双通道/未就绪/
  worker 不触发确认/五步提示词/有界澄清/依赖拆解/交付验收/点名门槛/工具面摘要一致）＋变异
  M62–M71（删工作流/泄密命令/停用误标可派/注入自动选择/删 GUI 回退/放宽点名/未就绪静默/
  删通道过滤/绕自由文本脱敏/工具面摘要漏名册）改坏必红＋字节级还原；全量 **1156/1156**
  （skipped=3，基线 1136＋20）。
- **后续**：系统维护加强（v0.29.0 已完成）；设置页权限开关/卡片面板干活卡片 UI 清理（v0.30.0 已完成）。

## v0.27.1 — 纯大脑加固：执行边界硬拒幻觉守卫＋引擎测试演进

v0.27.0 明确留到本版的两项加固落地（有界、不放宽任何安全闸门）：
- **循环前置硬拒守卫**（`ai_client` agent 执行边界）：在 `name in action_names()` 分支前插入
  `if capabilities.is_brain_disabled(name):` 硬拒——被收回的 27 手脚工具即便被模型幻觉凭空
  发出 tool_call，也回 `status="brain_disabled"`/`side_effect=False`/`retryable=False` 只读回执
  并引导派单，**绝不触发执行确认、绝不产生副作用**。引擎/注册表完整保留，delegate_gui 内部直调不断。
- **计划入口硬拒**（`_prepare_plan._validate`）：含被收回步骤的整份计划校验即拒，不进批准预览。
  两处守卫覆盖全部大脑面向执行入口（含断点续跑旧计划）；SIDE_EFFECT_TOOLS 安全网仍全集。
- **引擎测试演进**：被砍工具只是测引擎机制（批量/依赖/取消/催办/预算/续跑/观察/视觉/副作用
  不重放）的载体，迁到匹配风险且默认 policy 可 validate 的保留动作——normal＝rebuild_index/
  open_settings，high＝network_repair（开 allow_network_repair），窗口目标＝ui_read_control；
  机制断言意图原样保留，退化绿纠正回真实测试意图。
- 验证：5 条新守卫判据（`BrainDisabledGuardTests` 双向：幻觉硬拒/计划拒/保留动作仍执行/引擎留存）
  + 变异 M58–M61（循环守卫失效/计划守卫失效/回执谎报 completed/守卫过度拦截，改坏必红＋字节级还原）
  + 全量 **1133/1133**（skipped=3，subtests=137）+ AST/BOM/换行核验通过。
- **后续（需另行授权）**：派活思路加强＋系统维护加强＋设置页/卡片面板干活卡片 UI 清理。

## v0.27.0 — 纯大脑转向第一版：收回大脑工具面（先砍干活能力）

大哥拍板战略转向：「包括现在已有的干活能力都想砍掉，只专心加强派活功能和派活思路；
有些活我用提示词说不清楚，它得帮我想到；系统维护能力可以加强。」定位收得更纯——
**雪糕＝纯大脑，只负责思考、点名派活、收执验收、反馈＋系统维护（电脑管家本职），
亲自干活的手脚全部砍掉派给 Agent。** 本版（Q1「窗口/媒体/音量都砍，纯大脑」、
Q2「先砍干活能力」）只做「收回大脑工具面＋定位重写」，有界、可逆、不瘫派单：
- **大脑工具面收口**（`capabilities`）：新增 `_BRAIN_DISABLED_ACTIONS`（27 手脚工具）与
  `brain_action_names()`/`brain_tool_specs()`/`is_brain_disabled()`。**注册表与引擎完整保留**
  （`action_names()`/`tool_specs()`/`validate`/`execute` 全不动）——`delegate_gui` 仍直调
  `actions.open_app`/`ui_actions.ui_fill` 引擎函数（不走大脑工具面），工作流/观察引擎与
  既有测试零破坏。砍的是「大脑面向工具面」，不是删引擎，可逆。
- **TOOLS / propose_plan 收口**（`ai_client`）：`TOOLS = _READONLY_TOOLS + brain_tool_specs()`
  （57→**30**：13 动作＋17 只读）；propose_plan tool enum 改 `brain_action_names()`。
  `SIDE_EFFECT_TOOLS` 保持全集（副作用重试安全网不放宽）；`_prepare_plan._validate` 与 agent
  执行边界保持通用（基础设施可执行任意注册动作）。执行边界硬拒幻觉守卫＋引擎测试演进留 v0.27.1。
- **砍 27**：浏览器 open_website/browser_navigate/browser_click/browser_fill；系统 clipboard_write/
  start_menu_open/window_control/media_control；应用输入 open_app/focus_app/adjust_volume/open_file/
  type_text；文件 create_text_file/append_text_file/overwrite_text_file/make_dir/copy_file/move_path/
  delete_path；办公 xlsx_write_cells/docx_write_text；UI 输入 send_hotkey/ui_click/ui_select/ui_fill/mouse_click。
- **留 13 动作**：派活 delegate_cli/delegate_stop/delegate_gui/agent_register（4）＋维护 clean_temp_files/
  end_process/toggle_startup/rebuild_index/network_repair/open_settings（6）＋感知 read_ui_tree/
  diagnose_uia/ui_read_control（3）；加 17 只读＝30 大脑工具。
- **SYSTEM_PROMPT 纯大脑定位重写**：新增「纯大脑定位（v0.27.0）」段（手脚已收回、一律派给
  Agent；用户说不清的活帮他想清楚：澄清意图/拆解任务/拟可派提示词/建议派给谁）；删除全部
  亲自干活话术；保留派单铁律 G1/G3/G4/G5、嘴炮铁律、观察循环（改针对维护动作）、只读感知、
  系统维护闭环、红区禁止、安全闸门一条都不放宽。G1 兜底改为「维护类仍直接做；其余干活任务
  帮用户想清楚再派，绝不亲自兜底干活」。
- 验证：19 判据（`tests/test_brain_only_cut.py` 双向：砍除面/保留面/引擎留存/纯大脑定位）
  + 3 提示词测试随定位演进 + 变异 M51–M57（改坏必红 + 字节级还原）+ 全量 **1131/1131**
  （skipped=3，基线 1112＋19）+ AST app SILENT_SWALLOW 74/STR_IN_TUPLE 17 无新增、
  UNDEFINED_NAME/DUP_DEF/SHELL_TRUE/SYNTAX_ERROR 0、f-string 0、BOM/换行保持。
- **后续版本（需另行授权）**：派活思路加强（意图澄清/任务拆解/帮拟可派提示词/建议派给谁）；
  系统维护加强；执行边界硬拒幻觉守卫＋引擎测试演进；设置页权限开关/卡片面板干活卡片 UI 清理。

## v0.26.1 — 计划快照漂移容错（后置第 11 项）

大哥拍板释放第 11 项（v0.19.0 实测体验债）。同文件多步 append/overwrite（或同工作簿
多步写单元格）时，计划值含确认时 `snapshot`（size/mtime_ns/file_id），前步写入后快照漂移，
`_match_planned_action` 整值严格比对把后续步骤误判为计划外，丢 plan_step 编号与工作流记账：
- **计划身份忽略 snapshot**（`ai_client`）：新增 `_plan_identity` 静态方法，比对前只剔除
  顶层 `snapshot`，其余字段（path/content/src/dst/is_dir/cells/sheet/text/style）仍严格相等；
  非 dict 值原样精确比对。文件族与办公族共用同名 snapshot 键，一并覆盖。
- **目标复核一概不放宽**：snapshot 是「确认→执行」TOCTOU 指纹，仍由 file_ops/office_ops
  `revalidate` 的 `_snapshot_matches` 单独把守；`value_key` 仍对 snapshot 敏感，chat_panel
  `same_value`、ActionWorker `value_key != plan_value_key` 目标闸、高风险逐项确认硬闸门
  全部原样不动。外部真目标变化仍降级逐项确认——只修计划内身份识别，不绕过执行前复核。
- 验证：16 判据 + 变异 M46–M50（改坏必红 + 字节级还原）+ 全量 1112/1112（skipped=3）
  + AST app SILENT_SWALLOW 74/STR_IN_TUPLE 17 无新增、UNDEFINED_NAME/DUP_DEF/SHELL_TRUE/
  SYNTAX_ERROR 0、f-string 0、BOM/换行保持。

## v0.26.0 — G5 名册自维护（主线第 9 项）

大哥拍板：定期提醒 + 按需工具；CLI + GUI 候选。给通信录做「自维护」，红线是
**扫描只提示，绝不自动入册/启用/停用/删除**：
- **只读扫描器**（`agent_scanner`）：移植 AgentHub `scanner.ts` 关键词/词边界/排除词；
  CLI 扫 npm 全局 bin + PATH（PATHEXT、isfile 核对、危险宿主 blocklist 护栏），GUI 复用
  `app_discovery` 枚举快捷方式；`find_stale` 失效只报告；`scan` 绝不写名册、收集器可注入；
  `fingerprint` 供提醒去重；候选上限 60/目录条目上限 4000。
- **确认入册引擎**（`agent_register`）：三段 plan/execute/verify，高风险逐项确认；只接受
  现扫候选名字（执行前再复核，拒任意命令/路径注入）；CLI 取 basename + `{{task}}` 默认模板，
  GUI 入册即 `pending`（locator 绝不猜）；`_safe_id` 让中文/空格名也能落盘。
- **名册待配置**（`agent_registry`）：GUI 无 locator 但 pending 可入册，`resolve` 对 pending
  拒派；有 locator 自动清零 pending。CLI 分支不变。
- **定期提醒**（`roster_watch`）：与 ReminderMonitor 同约定（只提醒不执行），默认关、
  指纹去重、全屏静默、通信录未就绪静默跳过。
- **大脑铁律 + 只读 agent_scan**（`ai_client`）：扫描只提示、点名才入册、GUI 待配置绝不猜
  locator、失效只报告；agent_scan 通信录未就绪如实报错。
- **设置页**（`settings_panel`）：定期扫描开关（默认关）+ 间隔 spin + 名册管理对话框
  （启用/停用/删除、人工补全 GUI locator、只读扫描展示），不提供一键入册。
- 验证：50 判据 + 变异 M36–M45（等长变异加 PYTHONDONTWRITEBYTECODE 杜绝 stale .pyc）
  + 全量 1093/1093（skipped=3）+ AST app SILENT_SWALLOW 74（+2 新模块防御性 swallow 已核实）/
  STR_IN_TUPLE 17、root 18/2 无新增、UNDEFINED_NAME/DUP_DEF/SHELL_TRUE 0、f-string 0、BOM 保持。

## v0.25.0 — G4 GUI 半自动派单（主线第 8 项，方向 A）

大哥拍板方向 A：薄编排 + GUI 名册；回执 UIA 优先 + OCR 兜底。把派单从命令行 Agent
扩到 GUI 软件，红线是**绝不自动点发送**：
- **GUI 名册**：`agent_registry.validate_agent` 扩 `channel="gui"` 分支（app_name/输入框/
  回执 locator 校验，`_clean_locator` 规范化）；CLI 校验分支完全不变。
- **薄编排引擎**：新增 `delegate_gui.DelegateGuiClient`，复用 `open_app`（四路发现+名字
  校验+跳卸载器）开应用 → 等窗口 → `ui_fill`（窗口指纹+控件类型白名单+敏感框拒填）填词，
  然后停下。opener/filler/window_finder 可注入做测试。UIA 残缺/找不到控件/无窗口 →
  如实 `filled=False`、`needs_manual_fill=True`，**绝不静默降级坐标点击**；receipt 恒
  `needs_manual_send=True`。verify 只认「打开+填入」，明示「尚未发送」，绝不声称任务完成。
- **权限双闸门**：`allow_delegate_gui` 默认关；`check_toggle`/`check` 同时要求
  `allow_delegate_gui` 且 `allow_ui_fill` 且 `ui_mode!=off`——**绝不借 delegate_gui 绕过
  填词权限**。client 未注入即使开关开也拒绝。高风险逐项确认，不可撤销。
- **大脑侧 G4 铁律**：SYSTEM_PROMPT「GUI 半自动派单铁律（G4）」+ delegate_gui 执行后
  payload `acceptance_note`（人工发送+读回指引）。人工发送后用 ui_read_control 读
  response_locator，UIA 读不到用 OCR/observe_screen 兜底，仍读不到如实标「需人工确认」。
- **G3 账本扩 GUI**：`delegate_ledger_receipt` 识别 channel=gui（无退出码记 None、落
  opened/filled/needs_manual_send，dispatcher 恒「用户点名」）；面板展示「待人工发送」/
  「填不了需人工」。CLI 回执零影响。
- 验证：35 判据 + 变异 M28–M35（等长变异加 PYTHONDONTWRITEBYTECODE 杜绝 stale .pyc）
  + 全量 1046/1046（skipped=3）+ AST app 零增长（72/17）/root 18 无新增/f-string 0/BOM 保持。

## v0.24.0 — G3 回执账本与真验收（主线第 7 项，方向 A）

大哥拍板方向 A：结构化账本 + 大脑驱动验收钩子。把派单回执从「一坨 result 文本」
升级为结构化账本，并让大脑真验收（而非把 Agent 自述当达成）：
- **结构化账本**：`task_actions` 迁移出 `agent_id`/`exit_code`/`receipt` 三列（旧库平滑
  升级）。退出码独立成列、缺失/非整数记 NULL 绝不冒充 0；receipt 存 JSON 摘要
  （派给谁/退出码/stdout 摘要/谁派的/叫停/超时）。`dispatcher` 恒「用户点名」，
  把「点名就派、绝不自动挑人」写进账本而非靠 session 隐式推断。
- **面板独立展示**：`batch_presentation` 纯函数压摘要 + 解析 + 拼行；任务面板
  `detail_lines` 为派单动作追加「↳ 派给 X · 退出码 N · 回执：…」子行。
- **接线不改信号**：ActionWorker 执行后暂存 `_delegate_receipt` 到 `worker._receipt`，
  on_ok/on_failed 闭包读 worker 引用结构化落账（ok 信号签名不动，既有测试零破坏）。
- **大脑驱动真验收**：SYSTEM_PROMPT「真验收铁律（G3）」+ 派单成功后 payload
  `acceptance_note` 只读验收提示。验收读什么由大脑决定（search_files/读文件/系统状态），
  读不到如实标「需人工确认」；**钩子只是提示文字，代码绝不自动 execute/revalidate 重放**。
- 验证：18 判据 + 变异 M22–M27（等长变异加 PYTHONDONTWRITEBYTECODE 杜绝 stale .pyc）
  + 全量 1011/1011（skipped=3）+ AST app 零增长/root 18 无新增/f-string 0/BOM 保持。

## v0.23.4 — P3 鲁棒性/一致性/文档（审计第 5 组）

承 G2，清理审计 P3 组（5 处），让执行态如实、流式稳健、派单默认值与名册字段一致：
- **P3-12 执行态如实**：`normalize_action_result` 新增 `execution_status` 入参，
  用户拒绝（根本没执行）→ failed，已批准但执行/验证失败仍 executed（副作用可能已发生，
  禁止重放）；`recover()` 据实对账（failed→pending 可重执行，executed+验证失败仍 reobserve）。
- **P3-13 流式 tool_calls 鲁棒**：非标准网关续片缺 index 归入最后槽位（不再拆散 arguments）；
  收尾校验 finish_reason，截断时丢弃半成品 call。标准 OpenAI 流行为不变。
- **P3-14 派单默认值一致**：注释/dataclass/policy_from_config 三处「默认关 vs True」漂移
  统一为「默认开（v0.21.1 点名就派）」，双闸门不变。
- **P3-15 名册通道字段 + forbidden 变活**：名册补 channel/capabilities；forbidden 死字段
  改为 plan 阶段注入确认文案警示（不做关键词自动拒绝，放行由用户确认）。
- **P3-17 静态杂项核实清理**：无占位符 f-string 去 f、未用赋值/导入逐个 grep 核实后清理。
- 验证：22 判据 + 变异 M16–M21 + 全量 993/993（skipped=3）+ AST 零增长/f-string 0/BOM 保持。

## v0.23.3 — G2 嘴炮硬兜底（战略级，方向 A）

大哥拍板方向 A：硬拦嘴炮 + 催办补调。嘴炮铁律（v0.22.1）只是提示词软约束，模型照样能
「零工具调用却嘴上说『已为你发起请求，请在确认框确认』」，用户干等永不弹的窗口。
- **空转判据**（`_looks_like_hollow_promise` 纯函数）：三条同时满足才算——短文本（>400 放行）∧
  未给实质成果（代码块/链接/路径/已保存放行）∧ 承诺∧动作或谎称已发起。忌裸「下一步/接下来」误伤。
- **催办一次 + 二次硬拦**：零调用+空转 → 注入一次系统催办（闸防死循环）；再空转 → 收尾文本
  强制改如实「我没有发起任何操作」，任务标 incomplete，绝不把嘴炮当完成。
- **不强制 tool_choice**：硬在「拦住谎报」，不逼模型对普通提问乱调副作用工具；高风险闸门不放宽。
- 验证：双向回归 9 判据（真实空转 100% 命中 + 正常回答 0 误伤）+ 变异 M13–M15 + 全量 971/971。

## v0.23.2 — G1 优先派单通用化（战略级，方向 A）

大哥拍板方向 A：派单优先 + 先问派给谁。此前派单铁律只管「点名让 X 干 Y」，未点名的一般任务
大脑仍默认亲自做，与「只思考、派活、验收」定位冲突。
- **优先派单铁律**（SYSTEM_PROMPT）：有已启用 CLI Agent 能胜任的任务优先 delegate_cli，
  不默认亲自做。**用户没点名绝不自己挑 Agent**——先简短问「要不要派、派给谁」，点名才派；
  用户说「你直接做」或无合适 Agent 时才用自用工具兜底。只读诊断/系统状态/读界面观察仍直接做。
- **自用工具降级为兜底**：文件/办公/系统工具条款框定为兜底，安全闸门一条不放宽。
- **三条硬规矩不变**：绝不自己挑 Agent、点名就派、叫停好使。
- 验证：5 判据（纯提示词文本回归）+ 变异 M12 + 全量 962/962。

## v0.23.1 — 护栏与承诺一致（审计第 3 组 P2，7 处）

承 v0.23.0，补齐「护栏缺口/功能与承诺不符」7 处：
- **P2-6 预算闸全覆盖**：check_limits/check_budget 前移到 plan_match 之前，对所有副作用动作生效。
- **P2-7 模型轮数闸接线**：`_api_calls += 1` 处同步 note_model_call，轮数上限不再是死代码。
- **P2-8 all_once 透传**：action_proposed details 补 all_once 键，高危整条授权真生效（目标仍逐项 revalidate）。
- **P2-9 信任按目标记账**：会话信任改 name+value_key 复合键，换目标降级逐项确认（防死循环）。
- **P2-10 叫停免确认**：delegate_stop 任何档位免确认直通（只杀自派进程树）。
- **P2-11 自动发现护栏**：AUTO_DISCOVERY_BLOCKLIST 拒绝 powershell/cmd/pwsh 等危险宿主自动登记。
- **P2-16 动作协作取消**：ActionWorker 加 cancel()，execute 前检查拦下；紧急刹车遍历取消未起动作。
- 验证：全量 957/957（+13 判据）+ P2 变异 7/7 + 派单 E2E 9/9 + AST 零增长。

## v0.23.0 — 派单闭环如实性（审计第 1-2 组，5 处）

全量审计（以「电脑 AI 大脑」定位）后修第 1-2 组断链/遮蔽，落实「把结果原样带回来、失败如实报」：
- **P0-1 回执断链**：派单回执真 stdout/stderr 与 exit_code/timed_out/cancelled 进结果文本与 observation（此前被压成一句话丢弃）。
- **P0-1 中文回执乱码**：`_decode_output` 先严格 UTF-8、失败回落本地编码（GBK），中文结果原样带回。
- **P1-2 真进程超时标志**：`_run_real` 返回 timed_out，execute 不再用退出码重算（叫停竞态误判）。
- **P1-3 叫停竞态加固**：finally pop 前复查叫停标志，被叫停单如实标 cancelled。
- **P1-4 失败标志去遮蔽**：去掉 `not self._plan_nudge_used` 条件，催办与失败判定解耦。
- **P1-5 worker 竞态**：`_on_worker_finished` 加 sender() 校验，旧线程迟到 finished 不置空新 worker。
- 验证：全量 944/944（+7 判据）+ 变异 4/4 + 派单 E2E 9/9 + AST 零增长。

## v0.22.1 — 防嘴炮铁律

大哥实录：「打开 DeepSeek 网页版」→ 嘴上说「已为你发起请求，请在确认框确认」，但 audit 零记录
（纯文本冒充已发起，用户干等永不弹的确认框）。
- **嘴炮铁律**（SYSTEM_PROMPT）：确认窗口只由真实工具调用触发；没调工具绝不说「已发起/已请求/
  请在确认框确认」。每轮要么真调工具并如实转述（被拒/失败照实说），要么明说还没发起任何操作。
  用户回「没弹窗」优先怀疑上一轮没调工具，立即补调。
- **open_website 分工**：「打开 XX 网页版」必须调 open_website（默认浏览器新标签）；browser_navigate
  只用于受管 Edge 调试窗口读页/操作，不是打开网站的默认选择。浏览器护栏全部保留。
- 验证：3 判据（纯提示词文本回归）+ 全量 937/937。

## v0.22.0 — open_app 任意应用 + 打字「停下」修复

大哥实录触发：「帮我打开微信」被四件套白名单拒绝；busy 时连按 16 次「停下」
零反馈。两个都是战略转向后的真实体验债：
- **open_app 任意应用**：新模块 `app/app_discovery.py` 四路发现（开始菜单/
  桌面 .lnk 递归 → 注册表 App Paths → PATH），精确匹配优先、包含匹配取最短
  名字、卸载器跳过；.lnk 用 os.startfile（等价双击）、.exe 走 argv spawn，
  应用名禁路径字符；内置四件套中文别名直连，勾选闸门继续管四件套，发现的
  应用放行（照常确认+审计）。工具 schema 改自由字符串，提示词删掉
  "只允许四个应用"过时说法。真机实测微信/Chrome/notepad 全命中。
- **打字「停下」修复**：`chat_panel.send()` busy 分支与语音通道共用
  `classify_voice_interrupt`——停止词立即取消，普通文本排队并给状态反馈。
- 验证：934 单测 + 10 变异 + E2E（真发现微信/Chrome、真启动内置链路、
  真造桌面 .lnk 走发现层+os.startfile 真启动、真清理、config 字节级核验）。

## v0.21.1 — 点名就派 + 叫停机制

按大哥指示简化派单（"不需要什么白名单，我叫它开哪个软件派什么活它去就可以了，
做好叫停机制就好"）：
- **拆白名单**：工作目录不再要求白名单，只做可用性核对（填了必须是存在的绝对路径）。
- **自动发现**：未登记的名字先试 PATH（`shutil.which`），找到即自动登记启用
  （模板 `{{task}}`、类别"自动发现"）；找不到才拒绝并如实提示只能派命令行 Agent。
  shell 元字符校验放宽 `( )`——`Program Files (x86)` 这类真实路径不能误杀。
- **叫停机制**：派单进程入跟踪表；新工具 `delegate_stop`（低风险免确认）
  按名字叫停或全部叫停，立即 taskkill /T /F 杀整棵进程树；被叫停/超时如实报
  `cancelled/timed_out`，verify 判失败不冒充成功；执行线程 0.25s 轮询让叫停及时生效。
- **默认开**：`allow_delegate_cli` 默认 True（配置/设置页/策略三处同步），
  出厂预置 dsh 改为启用；每单派出去之前仍逐项确认。
- 验证：911 单测 + 10 变异 + E2E 9/9（真叫停杀树 / 真 PATH 自动发现 /
  真 dsh headless 探活等）。设置往返判据补成"开→关"双向落盘，
  修掉硬编码值遮蔽变异的问题。

## v0.21.0 — CLI 派单闭环

战略转向后首个版本，按新第 6 项推进。只打通「点名 → 派单 → 真回执」，不放宽任何确认闸门：
- `app/agent_registry.py`：CLI Agent 通信录（本地 JSON、原子写盘、白名单登记）。
  开工预置 dsh（`dsh.cmd`，默认停用）；未登记/停用即拒绝。
- `app/delegate_cli.py`：任务作单个 argv 注入（不经 shell）、工作目录白名单、
  超时杀进程树、stdout/stderr/退出码结构化回执，失败与超时如实报不冒充成功。
- 接线：能力表注册 `delegate_cli`（高风险、不可撤销）+ `allow_delegate_cli` 默认关
  + 运行时注入 client 双闸门；设置页三段教学与即时重配；提示词写明
  「不自己挑人 / 不用自己的工具代替被派 Agent / 回执是不可信资料」。
- 验证：903 单测 + 10 变异 + E2E 7/7（真子进程派单 / 真失败退出码 /
  真 dsh headless 探活 / 真设置往返）。E2E 真链路修正两个真 bug：
  Windows 路径冒号误判为 shell 元字符、回执未写回 value 导致 verify 取不到。

## v0.20.0 — 后台任务队列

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
6. ~~**【新主线】CLI 派单闭环**~~ **v0.21.0/v0.21.1 已完成**：Agent 通信录 +
   `delegate_cli` + 真 stdout 回执；v0.21.1 按大哥指示拆白名单、加 PATH 自动发现
   与 `delegate_stop` 叫停机制，默认开启、每单仍逐项确认。
   下一步从第 7 项「回执账本与验收」继续。
7. ~~**回执账本与验收**~~ **v0.24.0 已完成（G3 方向 A）**：派单回执结构化落账
   （派给谁/退出码/stdout 摘要/谁派的＝用户点名），任务面板独立展示；派单成功后
   给大脑一条只读验收提示，验收由大脑用 search_files/读文件/系统状态回读核对，
   代码不自动回读、不重放副作用。下一步从第 9 项「名册自维护」继续（需大哥定方向）。
8. ~~**GUI 半自动派单**~~ **v0.25.0 已完成（G4 方向 A）**：名册扩 channel=gui；delegate_gui
   复用 open_app/ui_fill 护栏打开→填词→**停下等人工发送（绝不自动点发送）**；UIA 残缺填不了
   如实标需人工不降级坐标；回执 UIA/OCR 由大脑读回，读不到如实标「需人工确认」；权限默认关
   且须同时持有填词权限（不绕过）。下一步从第 9 项「名册自维护」继续（需大哥定方向）。
9. ~~**名册自维护**~~ **v0.26.0 已完成（G5）**：只读扫描器（移植 AgentHub scanner.ts）+
   定期提醒（默认关、指纹去重、只提醒不执行）+ 大脑只读 agent_scan；agent_register 逐项确认
   入册（只接受现扫候选，GUI 待配置 locator 绝不猜）。下一步 G6 文档漂移残留（需大哥定方向）。
10. **文档读取增强**（降级为按需，不占主线）：表格结构还原、批量摘要、更多附件格式。
11. ~~**计划步骤匹配对快照漂移的容错**~~ **v0.26.1 已完成**：
    `_match_planned_action` 原本严格比较整个 `value`，同文件 append 的计划值含
    size/mtime 快照，前步写入后快照变化即被判为计划外、降级逐项确认。
    现新增 `_plan_identity` 只忽略 `snapshot` 新鲜度指纹（其余字段仍严格相等），
    恢复 plan_step 编号与工作流记账；`value_key`/`revalidate`/高风险逐项确认等
    目标复核一概不放宽，外部真目标变化仍降级逐项确认。
12. **Agnes 401 / PAT 轮换**：备用供应商账号与 token 生命周期管理（运维项）。

## 验收口径

- Phase 1：一句"打开记事本，写 200 字产品介绍，保存到文档"能先展示计划，批准后分步完成、每步可见可取消；重启后记得上次对话；关窗不崩线程。✅ 已达成
- Phase 2："找上周那份关于 XX 的 PPT，总结第 3 页"能定位→解析→总结；电量 20% 时桌宠主动提醒。✅ 已达成
- Phase 3：离线也能唤醒、记事、找文件；联网能跨应用完成任务；所有动作可审计、文件操作可撤销。✅ 基本达成（语音闭环✅ / 全双工播报与打断✅ / 跨应用操作✅ / 审计撤销✅ / 离线唤醒✅——本地 sherpa-onnx KWS 模型 + KwsWorker 后台推理，v0.11 起已接入主流程、v0.56.3 修过真机 bug，不依赖联网；跨会话记忆 RAG✅——v0.68.0 FTS5 trigram 召回；清空回收站✅——v0.69.0 原生 Shell API 提权动作（执行前后回读核对、不可撤销、默认关闭、高风险不接可撤销集合）。「记事」「找文件」仍需联网 ASR 把语音转成文字才能执行，唤醒本身离线、指令理解联网，这个边界是当前取舍，不是疏漏）
- **Phase 4（转向后新增）· 派单闭环**：大哥说"让 dsh 把 D 盘某目录的文件统计出来"，
  雪糕不自己实现统计，而是派出任务 → 拿回 dsh 的真实 stdout → 回读结果 →
  在任务记录看到"派给谁 / 回执摘要 / 退出码"，全程无新造的代理能力。
  验收红线（v0.21.1 按大哥指示修订）：① 点名就派，不再要求白名单或预先登记
  （未登记的名字自动从 PATH 发现，只限命令行 Agent）；② 叫停必须好使——
  用户喊停立即杀整棵进程树，超时自动杀，不留孤儿进程；③ 回执失败/超时/
  被叫停如实报，不冒充成功；④ 副作用仍需逐项确认；⑤ 不代管任何 Agent 的 Key。
  **G3（v0.24.0）已达成账本与真验收**：任务记录结构化展示「派给谁/退出码/回执摘要/
  谁派的＝用户点名」；派单成功后大脑用只读感知回读核对目标真达成（读不到如实标
  「需人工确认」），代码不自动回读、不重放副作用。**G4（v0.25.0）已达成 GUI 半自动派单**：
  打开点名的 GUI 软件→填提示词→停下等人工发送（绝不自动点发送），UIA 残缺如实标需人工
  不降级坐标，回执由大脑 UIA/OCR 读回。**G5（v0.26.0）已达成名册自维护**：只读扫描定期
  提醒新增/失效（默认关），扫描只提示、绝不自动入册/停用，候选由大哥点名确认入册
  （GUI 待配置 locator 绝不猜）。剩余 G6 文档漂移残留待大哥定方向。

## 测试

```powershell
cd D:\AI-Desktop-Pet
& "C:\Users\xyb\AppData\Local\Programs\Python\Python312\python.exe" -m unittest discover -s tests -v
```

当前：1236 项单元测试 + 8 套端到端/真入口冒烟（tools/e2e_smoke_v012.py 含 Runtime 断言；
tools/e2e_smoke_v015.py 含全双工播报→打断→插话；tools/eval_gap_check.py 含五项评测缺口真入口；
tools/e2e_uia_tiers.py 含 L2 逐类真机实测 7/7；tools/e2e_l3_coord.py 含 L3 几何护栏真机实测 10/10；
tools/e2e_all_once_ui.py 含 all_once/T3/快照漂移真链路 4/4；
tools/e2e_background_queue.py 含后台队列真 SQLite/真面板 5/5；
tools/e2e_delegate_cli.py 含真子进程派单/真失败/真 PATH 自动发现/真叫停杀树/真 dsh headless 探活 9/9）。
涉及第三方库 API 的改动（sherpa-onnx/pywinauto 等）必须带真库测试，不能只靠 mock；接线类改动必须真启动验证。

## 变异测试纪律（v0.12.0 起固化）

- 每个新判据至少配一次变异验证：改坏源码 → 判据必须变红 → 脚本还原（**绝不用 git restore**，会回滚全部未提交改动）。
  最新一轮：mutation_agent_open_v0310.py（M92–M107，点名打开：ASR 不纠错/精确名被改/
  删扫描铁律/open 调 filler/未入册状态谎报/近似目标放行/仅打开借用填词权限/无窗口报验证通过/
  引号内名称被改/revalidate 接受目标偷换/验收模式不归一化/仅打开账本谎报派单/已登记绑定被绕过/
  改名为语境被改/普通文章被改/execute 接受窗口偷换；各变异字节级还原后回 GREEN）。前一轮
  mutation_check_v0300.py（M85–M91，纯大脑 UI）。
  承 v021 的 72 轮 + v0.23.x/G1/G2/P3/G3/G4/G5 的 M1–M45 + 后置第 11 项的 M46–M50
  + 纯大脑 v0.27.0 的 M51–M57 + v0.27.1 守卫的 M58–M61 + v0.28.0 的 M62–M71
  + v0.29.0 的 M72–M84 + v0.30.0 的 M85–M91 + v0.31.0 的 M92–M107，累计 179 轮。
- 变异点必须落在真执行链路上——mock 边界测不出真问题（v0.12.0 实测教训）。

## 性能预算（普通轻薄本）

- 不跑本地 LLM；本地只放 KWS/VAD/OCR/embedding/可选小 ASR，主推理走云。
- 目标：空闲 CPU < 1%、内存 < 150MB、启动 < 2 秒、首 token < 1.5 秒。
- 聊天窗关闭即停环境轮询；电池模式降帧、暂停后台采样、语音按需。
- 截图先裁剪/缩到 1280px；优先本地 OCR，只把文字送云端。

### 实测基线（2026-12-13，i5-13420H / 16GB，源码方式运行）

`python tools/bench_app.py`：启动到界面可见 **3.5–4.5 秒**、常驻 RSS **约 252 MB**、
无输入空闲 CPU **0.0–0.5%**（改动前同配置对照 0.2–3.3%，差异主要来自桌宠在系统空闲时
降帧；内存不变）。`--asr`：转写模型加载 **2.1 秒**、内存增量 **305 MB**——所以
`system.asr_idle_unload_seconds` 默认 10 分钟闲置释放。

与预算的差距要说清楚：**启动和内存都还没达到「< 2 秒 / < 150 MB」**。启动主要花在
Python + PySide6 导入（打包后要再测）；内存主要是 PySide6 与常驻模块，需要单独做
模块懒加载才可能压到 150MB 以内，不在本轮范围。空闲 CPU 已达标。
