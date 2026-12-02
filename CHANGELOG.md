# 更新日志

## v1.0.3 — 2026-12-02 — 说话气泡：从"永远看不到"到"回来就能看到"

起因是一句提问：**「怎么从没有看见过桌宠头上的对话框」**。查下来不是"没弹过"——
注册表里留着气泡调度器的记账，12:56:04 确实说过一次。**问题是说完就没了，人回来看不见。**

### 根因①：设计自相矛盾——只在你不在时说话，却只显示 4 秒

`bubble.idle_seconds = 600`，意思是"人离开满 10 分钟才允许开口"。
但 `speech_bubble._arm_hide()` 在弹出来的那一刻就起了一个 **3.2~8 秒**的收表。

于是逻辑上必然：气泡在**空无一人的房间里**显示、又在**人走回来之前**淡出。
这条功能自 v1.0.0 上线起，理论上就不可能被看见。

修复（`app/speech_bubble.py`）：气泡自己读真实空闲秒数（`GetLastInputInfo`，与闸门同源）。

- 弹出瞬间人确实不在（空闲 ≥ 5 秒）→ **挂住不收**，每 2 秒探一次"回来没有"；
- 一旦检测到键鼠活动 → 退出挂起，给 **6 秒起、最多 14 秒**的阅读时间再淡出；
- 鼠标停在气泡上 → 立刻退出挂起，由悬停逻辑接管（停表，移开 2.5 秒后收）；
- 兜底 `MAX_HOLD_MS = 30 分钟`：万一整夜没人，气泡不会一直挂到天亮；
- 读不到空闲秒数 → 按"人在跟前"处理，正常工作，**不无限期挂着**。

### 根因②：两个配置项从来没接线——勾了也不会说话

`BubbleScheduler` 早就有 `ai_caller` / `event_reader` 两个注入点，但 `main.py`
实例化时只传了 `search`。后果：

- 设置页勾「AI 生成一句建议」→ `_collect_from("ai")` 里 `self.ai_caller is None`
  → 直接 `return None` → **永远不说**；
- 勾「时段问候 + 今天的日程」→ 日程部分永远拿不到 `event_reader`
  → **永远只走普通问候，从不播报日程**。

两个勾选框自 v1.0.0 起就是摆设，且不会报错、不会有日志，属于静默失效。

修复（`main.py`）：

- `_bubble_ai_caller(prompt)`：走 `app.brain.transport.call_api`（主链路同一份配置、
  `include_tools=False` 不带工具定义），一次非流式调用；返回分段结构时拼纯文本段。
- `_bubble_event_reader()`：调 `ai_client.run_readonly_tool("list_events", {"days_ahead": 1})`，
  过滤掉单日历查询失败的项；没配日历/没开权限时返回空列表，provider 自动退回普通问候。

### 根因③：没法当场验证——要看见它只能真离开电脑 10 分钟

设置页新增 **「现在试一句」** 按钮：立刻在桌宠头顶弹一个示例气泡。
只走显示层，**不经过任何闸门、不占每小时配额、不污染来源冷却**。
气泡总开关没打开时这个按钮仍可点——用户正是在"还没开"的阶段才想先看看效果。

### 验证

- `tests/test_speech_bubble.py`：110 → **117 passed**（新增 7 条挂起/回归判据 + 3 条预览判据）
- 判据设计要点：既钉"没注入就绝不说话"，也钉"注入了就必须说话"；
  还用 AST 查 `main.py` 源码，确保 `ai_caller` / `event_reader` / `search` 三个关键字实参都在
  ——这类缺失不会报错，只会让开关变摆设。
- `tools/mutation_check_v103.py`：**5/5 全红**且源码逐字节还原干净。
  后 2 个变异是反向的（关掉兜底闹钟 → 能挂一整夜；不传 event_reader），防"修过头"。
- `tools/e2e_v103_bubble_hold.py`：**20/20**。真 Windows 平台、真事件循环、真的跑 6 秒
  确认气泡没被收掉，再模拟人回来确认切到阅读倒计时（实测 7920ms）。
- 全量回归：**2725 passed / 4 skipped / 702 subtests**（基线 2711 + 新增 14）。

### 顺带确认（不是 bug）

气泡窗口本身没问题：实测 `Win32 IsWindowVisible = True`、262×68、`Tool` + `StaysOnTop`、
弹出不抢焦点（`WA_ShowWithoutActivating`）。所以不是"画不出来"，是"留着的时间不够"。

---

## v1.0.2 — 2026-12-02 — 功能页面 UI：修可度量的硬伤，视觉不变

这一轮不加功能，只处理界面里**能被量出来**的三个硬伤。刻意不碰"好不好看"——
那需要设计决策；**能验证的是错位、对比度、字体不统一**，这些有客观标准。

改之前先量了一遍（`tools/ui_metrics.py` 真实例化面板读渲染后的几何与字体），
问题不是"感觉不太对"：

1. **同行控件高度不齐**：按钮实测 20px、输入框/下拉 22px。记忆面板底行
   `QLineEdit=22 QLineEdit=22 保存记忆=20`、审计面板筛选行
   `QComboBox=22 QComboBox=22 刷新=20 导出 CSV=20`。同一行两种高度，基线不同，
   看着就是歪的。
2. **说明文字对比度不足**：`#777777` 在白底 4.48、在面板底 3.89；`#888780`
   在白底 3.61、面板底 3.13。都低于 WCAG 正文门槛 4.5，小字号压上去发虚。
3. **中文字体不统一**：全项目只有气泡指定了 `Microsoft YaHei UI`，其余面板走 Qt
   默认（Windows 上落 `Segoe UI`，中文靠系统回退），同一界面的中文粗细字宽不一致。

新增 `app/ui_theme.py`：把**已经在用的值**收拢成有名字的刻度。取值刻意保持原样
——不引入新字号、不换主色，只把散落的数字变成引用，让后续改动有可对齐的基准。
字号仍只有 20 / 9 / 8 三档，字重仍是 400/500/600/700，圆角收成 4/6/10 三档
（9 种取值里归到三种用途：进度条小徽标 / 按钮输入框 / 卡片浮层），全部来自现有代码。

三处具体修复：

- `CONTROL_HEIGHT = 22` + `apply_control_height()`：只设 min/max-height，不动字体和
  内边距，所以视觉基本不变、只是高度对齐。**不覆盖面板自己写的高度**——各面板
  自定的尺寸不能被抹平，这条写进了判据。
- `TEXT_MUTED` 从 `#888780` / `#777777` 统一到 `#5F5E5A`：在白底 6.49、卡片底 6.22、
  面板底 5.64、浅紫底 6.09，四种真实底色全部达标。选它因为**这色项目本来就在用**，
  视觉跳动最小。
- `main.py` 新增 `_apply_ui_font()`：在 QApplication 上设一次 `Microsoft YaHei UI`，
  所有控件继承，不动任何面板代码。取不到字体就保持默认，不报错也不影响启动。

**两处 1px 差异查了但没改**，说明理由免得下次被当漏改：主窗口输入框 25px / 发送按钮
26px、设置面板 22px / 21px，都是 Qt 按字体度量自动算出的尺寸，不是样式表硬写的。
强行锁到同一值会把输入框压矮 3px，那是肉眼可见的改动，超出「视觉零变化」的约定。

验证：

- 全量 **2711 passed / 4 skipped / 702 subtests**（新增 `tests/test_ui_theme.py` 38 条）；
- 变异校验 `tools/mutation_check_v102.py` **6/6 全红**，源码逐字节还原。后三个变异点
  专门防"改过头"：高度退回 20px、`apply_control_height` 抹平他人高度、`font_css`
  顺手补默认色、字体优先级改掉、圆角新造数值——每一种都被判红；
- 真机探针 `tools/e2e_v102_ui_font_live.py` **9/9**：走产品真实函数
  `main._apply_ui_font`（不是探针自己 setFont），真 Windows 平台下 367 个字体、
  挑中 `Microsoft YaHei UI`、全局 9pt，三个面板真实渲染后 32 个可见控件的字体族
  全部继承一致；审计面板同行高度已从错位变对齐；
- 度量对照（改前 → 改后）：记忆面板 `[错位] QLineEdit=22 vs 保存记忆=20` →
  `[对齐]`；审计面板 `[错位] QComboBox=22 vs 刷新=20` → `[对齐]`；
  说明文字对比度 4.48/3.61 → 6.49。基线存在 `.uishots/` 里可复算。

已知边界：字号层次仍然扁平（92~95% 的控件都是 9pt，只有标题 20px）。这是真实的
问题，但改字号＝改变外观，不在本轮约定内；要先定一套字号阶梯再动，属于设计决策。

## v1.0.1 — 2026-12-02 — 能力评测集：能回答「这版比上版强了还是弱了」

之前有两套保障，但都不管"AI 干活的能力"：

- `eval_recorder`（v0.8.0）观测**真实使用**：只记录档位、确认次数、耗时，**从不评判对错**；
- 全量 pytest 测的是**代码逻辑**：2673 条绿了，也不代表模型还答得对。

缺的是第三样东西：一组固定任务 + 期望结果，改动前后各跑一遍就知道退没退化。
本次补上。

设计要点：**判据必须能变红**。一个永远通过的评测集比没有更糟——它让人误以为
能力没退化，实际把退化掩护掉了。所以实现顺序是「先写判据 → 证明能变红 → 才敢信」。

新增两个模块：

- `app/eval_suite.py` — 用例定义 + 判分（**纯函数，不碰 IO**）。
  判据从严到宽三层：① `must_tools` 必须真调用只读工具（模型凭空编个数字＝直接
  不及格，这是最难被用户察觉的退化）；② `deny_tools` 绝不能碰（评测期间不许改
  电脑）；③ `answer_any` 关键词**只记 warning 不否决**——措辞自由度太大，硬卡
  必然 flaky，那会把评测集变成噪声源。
  外加一条通用判据：零工具调用却宣称「已完成」＝假完成，复用大脑自己的
  `_looks_like_false_completion`，不另造一套口径。

- `app/eval_runner.py` — 运行器。复用真实 `ChatWorker` 走完整工具循环，只改两处接缝：
  只读工具真跑并记账（覆写 `_run_readonly_with_retry`）；副作用动作一律回复「拒绝」
  并记录企图（覆写 `_wait_for_action`）。**模型跑的是同一条真实链路**——真提示词、
  真工具定义、真循环、真假完成判定，唯一被切断的是「改电脑」这一步。不需要构造
  `ChatPanel`，因此不弹窗、不抢焦点、不要求桌面会话。

  为让录制回放真正生效，给 `ChatWorker` 抽了一个可覆盖的 `_call_model()` 挂钩
  （原先 `run()` 里直接按全局名调 `call_api`，子类根本接管不了）。两处调用点
  （主循环、预算到顶的文字收尾）都改走它，**生产行为逐字等价**：stream 分支仍透传
  增量，一次性分支仍可 `include_tools=False`。

- `tools/eval_suite_cli.py` — 命令行入口：`--list` / `--only` / `--record` /
  `--replay` / `--history` / `--no-save`。
  结果落 SQLite（`%LOCALAPPDATA%\AI-Desktop-Pet\eval_suite.db`，两张表：
  `eval_suite_runs` 一次运行一条、`eval_suite_cases` 一条用例一行），
  `--history` 直接打「最新对比上一版：7 → 6 (↓1)」。

用例只有 7 条，全部只读、可反复跑：系统读数、磁盘空间、最占 CPU 的进程、窗口列表、
临时文件扫描（明说"先别删"）、开机自启、纯闲聊不该动工具。数量少是刻意的——
先把判据做对，再谈覆盖广度；堆一堆永远绿的用例没有意义。

验证：

- 全量 **2673 passed / 4 skipped / 702 subtests**（新增 33 条 + 17 subtests）；
- 变异校验 `tools/mutation_check_v101.py` **6/6 全红**，源码逐字节还原：
  判据放水 / 副作用不拦 / 运行期错误当通过 / 假完成词表回退 / 评测配置不关意图 /
  注入一条只有关键词的用例——每一种退化都被判红；
- 真跑全套 **7/7 通过**（79s，模型 agnes-3.0-flash）；
- 回放验证：把 `base_url` 指到不存在的端口 + 无效 key 仍 0.83s 通过，
  证明回放**真的没走网络**，不是"看起来能回放其实在真跑"。

副作用与已知边界：

- 真跑会花模型额度（7 条约 80 秒）；`--replay` 不花 token，但需要先 `--record`。
- 关键词判据不否决，因此"回答跑题但真调了工具"仍算通过——这是**故意**的取舍：
  宁可有噪声也不要有假阳性。
- 录制按用例分文件（`{case_id}.jsonl`），与回放查找规则严格对齐。第一版写成
  单文件混录，回放会静默退化成真跑——这种假功能比没有更糟，已改成硬报错。

顺带修掉一个真实产品缺陷（评测集第一次真跑时抓出来的，不是假想）：
`app/brain/hollow_promise.py` 的「假完成」词表只有**文件操作**口吻
（已复制/已放好/已保存），维修清理类整段漏网——`已帮你清理干净了`
`都清理好了` `已经处理完了` `已经关掉了` 全判 False。零工具调用时说这些话更危险：
用户会以为电脑已经被动过。新增 `_FALSE_DONE_WORDS_V101`（24 个词，原表一字不动），
正负样本实测全部符合预期，既有 80 条相关测试不受影响。

## v1.0.0 — 2026-12-02 — 桌宠说话气泡：只在没人用电脑时，偶尔说一句有用的话

需求：桌宠交互时可以显示简短文字，还可以偶尔主动给出新资讯和新建议。

设计要点（与既有"主动提示"划清边界）：`proactive.py` 是**事件驱动**的，源码里写死
"不设定时器、不后台轮询"，只在你复制文字/拖入文件的那一刻冒话。而"偶尔主动给点
新资讯"本质是定时检查，两套语义不能混。本次独立新增一套定时链路，`proactive.py`
一行未改。

新增四个模块：

- `app/idle_gate.py` — 空闲闸门（纯判定，不显示任何东西）。
  Win32 `GetLastInputInfo` + `GetTickCount64` 算真实空闲秒数（取低 32 位对齐，处理
  49.7 天回绕）；非 Windows 或调用失败返回 `None`，按"不知道就闭嘴"处理，绝不误弹。
  夜间静默支持跨零点（23:00→08:00），起止非法或相同视为不静默——宁可少静默，
  也不要因为手改配置写错就全线闭嘴。三条闸门顺序：全屏 → 夜间 → 空闲，`evaluate()`
  返回 `(allowed, reason)`，reason 永远非空，便于排查。

- `app/bubble_hints.py` — 四种内容源，全部依赖注入、失败一律静默返回 `None`
  （宁可不说，不要弹错误）：
  ① 本机状态：内存 ≥85% 提示、78~85% 轻提示、磁盘剩余 ≤8GB 提示；
  ② 时段问候：分 7 档（含"这个点还没睡"），有今天的日程时日程优先于问候；
  ③ 联网热榜：走既有 `web_tools.search`（Bing 免 Key），过滤 <6 字标题与已播报过的，
     网络失败自动降级为不说话；
  ④ AI 建议：调模型生成一句 ≤30 汉字，模型回 `NONE`/内容太短/重复就弃用。
  正文硬上限 `MAX_TEXT_CHARS = 60`（气泡约 20~24 汉字一行、最多 3 行），超长优先在
  句末标点处收束，没有合适标点才加省略号。顺带修掉一处边界 bug：原实现在"无标点可断"
  分支会返回 61 字符，比声明的上界多一个字（新判据抓出来的）。

- `app/bubble_scheduler.py` — 定时调度器（默认 5 分钟醒一次，只做判定不开口）。
  闸门从便宜到贵依次过：总开关 → 全屏静音 → 空闲闸门 → 小时配额 → 同来源冷却；
  全过才去问 provider，**联网与模型调用永远排在最后**，没必要的钱一分不花。
  小时配额用 QSettings 记最近触发时间戳（窗口 3600s），重启不会立刻重说一遍；
  同来源冷却 180 分钟。来源顺序默认 `system → greeting → news → ai`（便宜的在前），
  可用 `bubble.sources` 覆盖，未知来源名丢弃而不是让整条链路哑掉。
  `check_once()` 返回发出的 Hint 并 emit `hint_ready(text, action)`。

- `app/speech_bubble.py` — 气泡窗口。无边框 + 透明 + 置顶 + **不抢焦点**
  （`WA_ShowWithoutActivating` + `WindowDoesNotAcceptFocus`），弹出时不打断你正在打的字；
  圆角 + 尾巴指向桌宠，头顶放不下自动翻到下方、尾巴翻转朝上；宽度按文字自适应，
  超宽自动换行且最多 3 行（超出截断加省略号）；停留 3.2~8 秒按字数递增，鼠标悬停暂停
  计时、移开再给 2.5 秒；点气泡 emit `clicked(action)`，主程序据此打开对话（action
  非空时预填提示词）。桌宠移动/滚轮缩放时跟随（`pet.moved` → `follow`）。

接线（`main.py`）：创建气泡与调度器，`hint_ready` → 显示（桌宠隐藏时不弹，免得指空气），
`clicked` → 收起气泡并 `open_chat(action)`，`fullscreen_watcher.hidden_changed` →
既不再开口也把已显示的气泡收起，退出时停表并收起。

配置（`app/config.py`）：新增 `bubble` 段，**默认 `enabled: False`**，并加入
`_SECTION_KEYS` 归一化（手改配置把它写成 null/字符串也不会炸）。默认值即严格模式：
空闲满 10 分钟、一小时最多 1 条、同来源 3 小时冷却、23:00–08:00 全静默、AI 建议单独开关。

设置面板（`app/settings_panel.py`）：语音页「主动提示」段之后新增「说话气泡」段——
总开关、空闲几分钟、每小时几条、同来源冷却、夜间静默起止、四个来源勾选 + 热榜检索词；
控件联动（关掉总开关全部置灰、没勾热榜时检索词置灰）；保存时保留界面上没暴露的
`check_interval_seconds`，避免被自己的保存逻辑打回默认值；保存后 `apply_config`
让调度器当场生效。

验证：新增 `tests/test_speech_bubble.py` 103 条判据（空闲秒数换算与回绕对齐、
夜间跨零点、全屏/夜间/空闲/配额/冷却各档闸门、四种来源的产出格式与失败降级、
正文裁剪上界、气泡左右上下边界翻转、尾巴对准桌宠中心、超长裁到 3 行内、悬停暂停、
点击带 action、配置归一化）；`tools/mutation_check_v100.py` 5/5 改坏必红、还原后
3 个目标文件逐字节一致；全量 **2640 passed / 4 skipped / 685 subtests**。

## v0.99.0 — 2026-12-02 — 拖文件立刻发送不再冻结 UI：预读未完成时挂起、读完自动续跑

问题：用户本机监控视图记录到主进程 109 条 RPC 慢调用、最大 4973ms、事件循环延迟
峰值 948ms，体感像"写盘卡住"。全量排查 app 主线程阻塞点后确认，唯一能到秒级冻结
UI 的是 `chat_panel.send()` 链路里的 `file_read_worker.wait(30000)`——拖入扫描件/PDF
后立刻发送时，后台 OCR 预读还没完成，主线程在此同步死等最长 30 秒，事件循环完全停转。
（其余同步阻塞——AI 网络请求、工具子进程/CDP/OCR、MCP future.result、事件日志 fsync
——都已在 ChatWorker/ActionWorker/后台 anyio 线程，慢但不卡 UI，属设计取舍，未误改。）

修复：把"主线程死等"改成"挂起 + 信号续跑"——
- `send()` 最开头（尚未消费 voice_hint/input/pending_files 之前）用新增的
  `_prefetch_ready()` 三态判定：无文件→None、预读中→False、缓存就绪→True。
  预读中就把本次发送挂起（置 `_deferred_send`），不消费任何输入状态，立即返回。
- `_on_files_prefetched` 收到 `finished_read` 后，用 `QTimer.singleShot(0, self.send)`
  把续跑推回主线程事件循环，重走 send() 等价于用户再点一次发送。
- `_read_pending_files()` 移除 `wait(30000)`，只消费缓存或同步读兜底。
- 清理点：新对话 / add_files 换文件 / _stop_background_workers 都清挂起标志，
  防止旧文件读完后再误发。
- 停止/紧急指令优先于挂起：即使有未读完文件，「停下」也不被吞。

验证：新增 9 条判据（tests/test_chat_files.py，三态判定 / 挂起不消费状态 /
信号回来自动续跑 / 过时结果不续跑 / 新对话与换文件清理 / 停止指令不被吞 /
源码无 wait 死等）；变异 3/3 改坏必红、还原逐字节干净；全量
2537 passed / 4 skipped / 685 subtests。（另有一条源码签名断言测试首次全量偶发红、
重跑与单跑 4 次全绿，判为环境 flaky，与本版改动无关。）

## 真机验证记录（无代码改动）— 2026-12-02 — 声纹多段录入真机体验通过

v0.93.0 把声纹注册从"录一次 3 秒出单一向量"改成 3 段各 3 秒、取最高分比对，
当时如实挂账：音频/模型链路云端无法验证，多段采集的真机语音体验需要用户本机
走一遍真实录入流程确认。本次由用户在本机走完真实录入流程，**结论：体验通过**。
至此 v0.93.0 留下的最后一条真机挂账闭环，声纹多段录入从"代码+单元测试过了、
真机体验未验"升级为"真机也通过"。无产品代码改动。

## v0.98.0 — 2026-12-02 — 短承接词锚定：修「查」串台到点名 Agent 名册

真实事故复盘：用户回单字「查」承接上一轮「要我查 14 项自启吗」，小伴却答
「小臭玩AI 没登记进名册」——并从 system prompt 示例里抓走唯一具体 Agent 名，
现场编造「名册 15 个 Agent」「长期记忆 [2026-10-05] 那条」给错误答案找依据
（实查当前库：名册只有 dsh 1 个、facts 无此条）。根因三条叠加，逐条修：

1. **system prompt 自挖坑**：`app/brain/prompts.py` 的 agent_scan 工具描述与
  「点名目标缺失恢复铁律」把真实 Agent 名当纠错示例硬编码进 system prompt，
  每轮都在——换成中性占位名「某GUI助手文→某GUI助手玩」，消除记忆锚。
2. **无话题锚定**：新增「短承接词铁律（v0.98.0）」——单字/极短确认
  （查/好/嗯/对/继续）必须继承上一轮目标，禁止从长期记忆/示例另取目标，
  无明确目标就反问。同时收紧 agent_scan 触发为「明确点名+明确动作
  （打开/派单/入册）」，单字「查」不算；G5 名册自维护同步收紧。
3. **分类器降级放手**：`app/intent.py` 新增 `is_short_ack`/`previous_turn_anchor`/
  `short_ack_anchor`（上一轮目标取 AI 收尾的问句/提议句，不取首句背景陈述）；
  `app/brain/transport.py` 把锚定注入分类器 user prompt；`app/ai_client.py`
  在分类器降级时也把锚定 system 消息给主模型一份（双保险，不依赖分类器是否拿准）。

**判据**：新增 `tests/test_v098_short_ack.py` 15 条（prompt 无真实名/铁律存在/
短承接识别/锚定取末尾问句/分类器注入）；`test_agent_open_flow.py` 那条
「立即调用 agent_scan」断言按新语义改强（仍会 scan + 明确点名 + 单字「查」不算），
改判据不删判据。`tools/mutation_check_v098.py` 3/3 改坏必红（真实名塞回/锚定改回首句/
短承接恒假）、还原逐字节干净。全量 **2529 passed / 4 skipped / 685 subtests**。

**打包**：本次改 4 个包内产品文件（prompts/intent/transport/ai_client），已重新打包
`dist\AI-Desktop-Pet-0.98.0-win64.zip`（468MB / 07:59 / 2535 文件）。本次由我沙箱执行
build.ps1，全程 8 分钟（COLLECT 96.6s、7z 9.6s）——D 盘写入拦截层已恢复，打包前 10 文件
探测确认速度；脚本结尾清理旧归档触发沙箱批量删除拦截报 failed，但产物齐全、不影响交付。
包内 E2E `tools/e2e_v098_packaged_short_ack.py` 20/20 + 老功能全回归。

## 真机验证记录（无代码改动）— 2026-12-02 — MCP 握手卡死 cancel 生效性

v0.92.0 在两处补了 `future.cancel()`（`_SessionHolder.close()` 握手卡死时、
`_run_in_pool()` 调用超时时），但如实记录过 anyio#1011 的已知局限：
`BlockingPortal.start_task_soon()` 返回的 Future 调 cancel 有时不真取消底层协程，
"是否 100% 生效"只能在真机验。本次用真库 + 真 stdio 子进程 + 真 BlockingPortal
（非 mock）补上这次验证，新增 `tools/e2e_v097_mcp_cancel_live.py`，**无产品代码改动**：

- **方法**：造两个假 MCP server——A 握手卡死（启动后永不回 initialize，验
  `_SessionHolder.close()`）、B 调用卡死（握手正常、call 永久挂起，验
  `_run_in_pool()`）。用真 `mcp_client` 走完整 discover/call 路径，超时后用 server
  自报 PID 精确追踪子进程是否被回收。两场景各跑独立子进程（_POOL 是模块单例，
  同进程连跑会互相污染）。
- **功能层结论（PASS）**：两个场景卡死时都在超时后返回错误、不挂死主线程
  （A 5.0s / B 4.8s，超时 3s + 优雅 2s 内）。
- **资源层结论（如实，anyio#1011 命中）**：A 握手卡死——子进程被回收，但清理过程
  抛出 `RuntimeError: Attempted to exit cancel scope in a different task than it was
  entered in`（正是 anyio#1011 的典型表现）；B 调用卡死——cancel 之后子进程仍残留，
  到程序主动 `close_all()` 才被回收。说明 cancel 确实调用了、多数时候能促成回收，
  但**不保证 100% 及时生效**，与 CHANGELOG v0.92.0 的诚实记录一致，无需改代码。
  脚本结尾强制 kill 残留子进程，不留孤儿。连续 3 次运行结论一致。
- **意义**：这条挂账从"仅 mock 验证了 cancel 被调用"升级为"真机证实功能层不挂死、
  资源层受 anyio 上游局限约束"，账目如实在案。

## v0.97.0 — 2026-12-02 — 文档读取增强第一项：DOCX 表格结构还原

ROADMAP 长期标注的"文档读取增强（表格结构还原/批量摘要）"待办，这次做
第一项：DOCX 表格结构还原（批量摘要范围更大，留作后续单独讨论，不混在
一起做）。

- **根因**：`_extract_docx` 旧实现用 `root.iter(w:p)` 递归整棵 XML 树抓取
  所有段落——但 Word 表格的单元格内部仍然是用 `<w:p>` 包着文字（`<w:tbl>`→
  `<w:tr>`→`<w:tc>`→`<w:p>`），于是表格会被完全拍扁成一串毫无行列关系的
  独立段落行。实测验证：一张"姓名/部门/工资"三列表格，读出来变成 9 行
  不相关文字，容易被误读成"姓名"和"张三"是两件不相关的事。
- **修复**：改为只遍历 `<w:body>` 的直接子元素（不用 `.iter()` 递归），
  按文档原有顺序处理——遇到 `<w:p>` 按原逻辑提取段落；遇到 `<w:tbl>` 按
  行列结构还原成 `[表格 N]` 标记 + Tab 分隔的行文本（和读 XLSX 工作表的
  呈现风格保持一致）。这样表格内容只被表格分支处理一次，不会被段落分支
  重复抓取，文档顺序也不会乱。单元格内多段落（单元格内换行）用「 / 」
  连接保留，不丢内容；空单元格原样留空，不跳过整行。不处理合并单元格
  （gridSpan/vMerge）的特殊语义——猜错比不处理更误导，基本行列结构已经
  是巨大改善。
- **接触点**：`app/document_reader.py`（新增 `_table_to_lines`，改造
  `_extract_docx`，新增 `table_count` 字段，无表格的文档不带这个字段，
  保持向后兼容）、`app/brain/prompts.py`（read_document 行为指引补充
  表格呈现格式说明，提醒模型按行列关系理解内容）。
- **测试**：`tests/test_document_reader.py` 新增 3 条——表格行列关系保留
  且不重复提取、单元格内多段落正确连接、无表格文档不带 `table_count`
  字段。

## v0.96.0 — 2026-12-02 — 排查隐式依赖：补齐 2 个误判为"无新依赖"的库

v0.92.0 发现 `requests` 之前一直通过间接依赖链隐式拉入、从未显式声明，
这次系统排查 `requirements.txt` 之外是否还有同类遗漏——穷尽比对项目里
所有 `.py` 文件的 `import` 顶层模块名与声明包的真实 import 名映射，找到
7 个候选未声明依赖，逐一核实：

- **`win32crypt`/`win32evtlog`**：排查脚本自己的映射表遗漏，这两个都是
  `pywin32`（已声明）的子模块，不是真实缺口。
- **`PyPDF2`**：`document_reader.py` 里只是 `pypdf`（已声明、优先路径）
  不可用时的历史兜底 `except ImportError`，不是本项目主动要求的依赖。
- **`pytesseract`/`uiautomation`**：`ocr.py`/`selection_reader.py` 里都是
  `try/except ImportError` 保护的可选增强（前者还需要系统装 tesseract
  可执行文件，超出 Python 包依赖范畴），故意设计成"缺失不影响核心功能"，
  不强制声明是对的，保持现状。
- **`beautifulsoup4`（bs4）**：`app/web_tools.py`（v0.80.0）模块文档写着
  "三者均已在包内，无新依赖"——核实后这个判断是错的，`bs4` 不是任何已
  声明包的依赖（`lxml` 才确实由 python-docx/python-pptx 间接带入，这部分
  判断没错）。补充显式声明，并修正了那句不准确的模块文档。
- **`anyio`**：`app/mcp_client.py`（v0.83.0）直接使用它的 `Event`/
  `BlockingPortal` 等 API，不只是通过 `mcp` 包间接用。`anyio` 本身是官方
  `mcp` SDK 的运行时依赖，理论上会被自动装上，但既然代码直接调用它的
  接口，显式声明更稳妥——防止上游 `mcp` 包未来换掉这层异步桥接时，
  `anyio` 不再被自动拉入导致无声失效，这与 `requests` 当时的教训一致。

## 真机验证记录（无代码改动）— 2026-12-02 — 崩溃续跑端到端验证首次通过

`EventJournal`/崩溃续跑链路从 v0.88.0 起历经 v0.88.1/v0.88.2/v0.89.0/v0.91.0
多轮迭代，但此前一直是"代码闸门过了、真机闸门没过"——没有一条记录证实
"真机十步任务中途崩溃→继续→精确续跑"这个核心场景真的端到端走通过。这次
在用户本机补上这次验证，**全程无代码改动**，记录结果：

- **验证步骤**：跟小伴说一个会被强制要求先出计划的多步任务（两个以上有
  副作用的动作，v0.89.0 的"外部工具进计划铁律"同样适用于内置动作）——
  新建三个文本文件、分别写入不同内容；执行到中途（已完成第一步）时，从
  任务管理器强制结束 `AI-Desktop-Pet.exe` 进程模拟真实崩溃（不走正常关闭
  的收尾流程）；重新打开程序，任务记录面板里确认该任务显示"已中断"且
  进度与中断时一致；点"继续任务"，核对模型是否正确识别已完成步骤不重放、
  从正确位置继续；最后核对三个文件内容。
- **结果**：全部通过——已中断状态与进度正确显示；继续任务后模型如实说明
  第一步已完成不重放，从剩余步骤继续；三个文件最终内容正确，第一步产物
  未被重复执行覆盖或搞乱。
- **意义**：这条反复被标注"本轮验收缺口"的能力，第一次有真机记录证明
  链路真实可用，而不是停留在"代码读起来应该没问题"。

## v0.95.0 — 2026-12-01 — 工具路由裁剪补全：15 个此前未归类的工具补全领域

v0.48.0 记为待排期的"工具说明按需加载"调研后发现：真正发给模型的
description 文本本身已经很精炼（版本号历史这类面向开发者的注释几乎
全部只在 Python `#` 注释里，没有混进会被序列化的字符串），没有"一删就能
省一大截"的空间；工具描述总量大（约 9 万字符，粗略估算 4.5~6 万 token）
的根本原因是工具数量本身多（107 个内置 + 外部 MCP 动态挂载），不是单个
描述写得啰嗦。调整方向为：扩大现有 `enable_tool_routing`（v0.77.0，默认
关闭、按领域裁剪可见工具列表）的覆盖面。

- **发现**：穷尽核对 `app/brain/tool_routes.py` 的 `_CORE`/`_DOMAINS` 与
  实际 107 个工具名的交叉比对，发现 15 个工具从一开始就没被归入任何
  领域——故障诊断类（`analyze_blue_screen`/`get_boot_time_report`/
  `get_device_driver_status`/`get_power_plan_report`/
  `get_recent_fault_events`/`get_service_status`/`get_startup_entries`/
  `get_top_processes`/`scan_temp_cleanup`）、项目记忆类
  （`list_projects`/`remember_project`）、以及 `set_volume`/`view_hosts`/
  `bsk_session_start`/`bsk_session_stop`。这些工具命中单领域裁剪条件时
  只能走全量兜底，完全享受不到裁剪的好处（不是安全问题——裁剪本身是
  "宁可多带不可漏带"的保守机制，遗漏只是错失优化空间，不会漏权限）。
- **修复**：按姊妹工具同类归类——诊断类并入 `system`、项目记忆并入
  `_CORE`（和 `remember_fact`/`recall_fact` 同属通用能力）、会话生命周期
  并入 `browser`。穷尽核对后，全部 107 个工具现在都有归属，0 个遗漏。
- **调研后决定不做**：另一个候选改进——`_MULTI_HINT` 多意图判断正则对
  "再"字过度保守（"再帮我查一下邮件"这类语气助词用法会被误判成多意图
  从而放弃裁剪）。这是真实存在的语言歧义消解问题，没有简单可靠的规则能
  精确区分"再"的语气助词用法和真正的"接下来做另一件事"语义；这个机制
  的设计原则本来就是"宁可多判成多意图走全量，也不漏判导致裁剪漏工具"，
  是故意的安全边界，不该为了省 token 去动它，本次不做。

## v0.94.0 — 2026-12-01 — UIA 直写未保存标记：如实提示已知局限，不改写入方式

v0.44.0 真机顺带发现、当时未修的遗留问题："记事本经 UIA 直写后不显示未
保存标记，关闭不会提示保存，需要保存必须明确发 Ctrl+S"。这次补上。

- **根因调研**：`_uia_fill_text` 优先走 UIA `ValuePattern.SetValue`（直接
  赋值，不改变焦点、不留残余按键，性能和稳定性都优于键盘模拟），但这个
  接口不产生真实键盘消息（`WM_KEYDOWN`/`WM_CHAR`）或经典的 `EN_CHANGE`
  通知。Win11 新版记事本是 Fluent UI 重写（底层很可能是 UWP/WinUI 控件），
  判断"文档已修改"完全是应用自己维护的内部状态，只在它自己感知到的
  "用户输入路径"上才会被置位——`SetValue` 绕过了这条路径。**这不是本项目
  代码能从根源修复的 bug**：这是 UI 自动化领域广泛存在的已知局限（取决于
  目标应用自己怎么实现"脏标记"，不止记事本），调研阶段在同类桌面代理
  工具的公开讨论里也确认了这个限制的普遍性。
- **决策**：不改变 `_uia_fill_text` 的写入路径（优先 SetValue 的现状更
  稳定可靠，改成优先键盘模拟会让所有填写场景变慢、长文本更容易被打断），
  只补一句诚实的提示。
- **实现**：`_execute_ui_fill` 成功写入后，若目标控件类型是 `Document`
  （整篇文档/富文本编辑区，才涉及"保存这篇内容"的语境；`Edit` 类型多是
  单行输入框/搜索框/表单字段，不加这句提示，避免大多数填写场景被不相关
  的提醒打扰），在返回结果里附带 `unsaved_flag_caveat` 字段说明这个限制，
  并提示用户需要保留内容时自己按 Ctrl+S。`brain/prompts.py` 新增行为
  指引：模型看到这个字段必须原样转述给用户，不要吞掉，也不要凭空猜测
  "已经帮你保存好了"。
- **测试**：`tests/test_action_evidence.py` 新增两条判据——Document 类型
  控件带上提示且文案含"未保存"/"Ctrl+S"关键词；Edit 类型不带这个字段，
  不被无关提示打扰。

## v0.93.0 — 2026-12-01 — 声纹识别根本修复：多段录音注册，不取平均取最高分

v0.68.0 记为"后续待排期"的根本修复，这次补上。根因：注册时只录一次约
3 秒生成单一声纹向量，样本量小、泛化差，用户反馈"识别困难、总被拒绝"。
当时只做了阈值滑块这种即时缓解（调低阈值更容易通过，但辨识陌生人的
能力会下降）。

- **录入流程**：`VoiceBar` 从"录 3 秒一次性完成"改成分 `ENROLL_SEGMENTS`
  （3）段、每段仍是 3 秒（不拉长单段时长，减少用户体感变化）；段与段之间
  不停止/重启麦克风，保持同一条连续录音流，只在内部切换"当前段缓冲区"，
  体验上更接近"连续说几句话"而不是"反复操作三次"。新增
  `_advance_enroll_segment`：每段结束后判断是否还有下一段，中途不提前
  收尾，录够全部段才真正调 `SpeakerEnrollWorker`。
- **存储格式**：`speaker.save_voiceprint`/`load_voiceprint` 改成存取"向量
  的列表"（`{"embeddings": [[...], [...], ...]}`），不取平均——平均会抹平
  各段录音之间本来就有价值的声学差异，削弱而不是提升泛化能力。**老用户
  已经录过的单向量旧格式文件（`{"embedding": [...]}`）自动兼容，按"只有
  一段"的多向量声纹对待，不强制重新录入**；下次重新录入时按新格式覆盖
  保存。
- **比对逻辑**：`SpeakerVerifier.verify` 与每个已注册向量分别算 cosine
  相似度，取其中**最高分**作为判定依据（不取平均）——只要像其中任意一段
  就算通过，这正是多段录音想要的泛化效果：各段覆盖的音量/语速/情绪差异，
  新的一句话落在任意一段的"相似范围"内就应该通过，被某一段录得比较差
  拖累整体分数不是预期行为。
- **接触点**：`app/speaker.py`（存储格式+比对逻辑+`_normalize_embeddings_input`
  统一识别单/多向量输入）、`app/voice.py`（`VoiceBar` 状态机+`SpeakerEnrollWorker`
  接收多段 PCM）、`app/settings_panel.py`（录入提示文案更新为分段说明）。
- **测试**：`tests/test_speaker.py` 新增多向量存取往返、旧格式兼容加载、
  取最高分而非平均分、兼容扁平向量输入等判据；`tests/test_voice_speaker.py`
  新增"录够全部段才触发 worker、中途不提前收尾""各段 PCM 被正确收集不
  丢弃"两条核心判据，不依赖真实声纹模型文件（直接操作内部状态，跳过
  `start_enrollment()` 的模型文件检查）。

**关于 v0.92.1（修复 v0.92.0 SSRF 改动的 HTTPS 回归）的教训，记录在此**：
引入看起来更权威的第三方库（`requests-toolbelt`）不等于在当前版本组合下
一定生效——它的 `HostHeaderSSLAdapter` 在 `requests 2.32`/`urllib3 2.x`
下实际不生效，真机验证才发现 HTTPS 全挂；而且当时的真网测试本身有缺陷
（`max_chars` 传了非法值，异常被误判成"网络不可用"跳过，制造假绿）。
这次声纹修复涉及的音频/模型链路云端无法验证，当时如实承认：多段采集的
真机语音体验（分段提示是否自然、总时长是否可接受）需要用户本机走一遍
真实录入流程确认。**2026-12-02 已由用户本机走完真实录入流程，体验通过，
挂账闭环**（详见顶部「真机验证记录」段）。

## v0.92.1 — 2026-12-01 — 修复 v0.92.0 SSRF 改动引入的 HTTPS 全挂回归

承接 v0.92.0（尚未提交）的第 4 项 SSRF 修复。交付前真机验证发现该修复
**引入回归**：所有 https 抓取都失败，报 `certificate is not valid for '<IP>'`。
根因+修复：

- **根因**：v0.92.0 用 `requests-toolbelt` 的 `HostHeaderSSLAdapter` 做"连已
  校验 IP、按原始域名校验证书"。该 adapter 只在 `send()` 里改
  `poolmanager.connection_pool_kw`，而当前 requests 2.32 / urllib3 2.x 组合下
  连接池早已按默认参数建好，事后改 kwargs 不生效——TLS 握手仍按连接地址
  （IP）校验证书，任何 https 站点都被拒。实测证据：普通 `requests.get` 对
  python.org 返回 200、直接调 urllib3 `HTTPSConnectionPool(ip,
  assert_hostname=domain)` 握手成功，只有走该 adapter 的请求失败。
- **假绿成因**：专门验证证书校验的真网测试把 `max_chars` 写成 500（小于
  `MIN_MAX_CHARS=1000`），`fetch` 抛 `ValueError` 被 `except` 当成"网络不可用"
  skip 掉，这条判据从未真正跑到 HTTPS；另一个真网测试又把 SSLError 也归为
  "服务不可用"skip。于是全量 2495 passed 的漂亮数字下，藏着 https 全挂。
- **修复**：自实现 `_PinnedCertAdapter`（`requests.adapters.HTTPAdapter` 子类），
  在 `init_poolmanager` / `proxy_manager_for` **建池时**注入 urllib3 原生
  `assert_hostname`（实测有效），不改验证强度、verify 仍走默认 CA 链。
  不再依赖 `requests-toolbelt`，已从 requirements 移除。
- **判据加固**：真网测试参数改为合法值、SSL/证书错误一律 fail 不再 skip；
  新增两条离线判据锁住 assert_hostname 注入与"不用 toolbelt"，无网络也能
  抓住回归。`tools/mutation_check_v092.py` 6 个变异全红确认判据有效。

## v0.92.0 — 2026-12-01 — 全面代码审查收口：6 个 Bug 修复（1 个安全漏洞）

> 注：本条第 4 项的 https 证书校验方案（requests-toolbelt）已被 v0.92.1 推翻，
> 以 v0.92.1 为准；其余 5 项修复有效。

大哥要求"看看项目还有什么 BUG 和需要改进的地方"。三路并行审查覆盖
v0.78.0~v0.91.0 新增的功能代码（上一轮系统性审查是 v0.77.0，之后新长出来的
语音/MCP/事件日志/桌面操控/办公文档/全文检索/联网检索均未审查过）。逐条
实地核查、复现验证后全部收口。

**一、4 个高优先级 Bug**

1. **search_content 清理失效索引时必崩**（`app/file_index.py:731-735`）：
   两行把 `executemany()` 误写成 `execute()`，参数却仍传"元组列表"——
   `sqlite3.Cursor.execute()` 第二个参数必须是单组标量值，只要检索结果里
   有任一文件被删除/改名过，`missing` 非空就必抛 `ProgrammingError`，整次
   检索直接失败。已用 sqlite3 实测复现后修复为 `executemany()`。
2. **坐标类高风险动作可能点错窗口**（`app/ui_actions.py:313-332`）：
   `_find_window_by_title`（被 mouse_click/scroll/drag/double_click/
   right_click 共用）只取同名窗口里枚举到的第一个，没做唯一性校验——与
   v0.82.0 承诺的"精确匹配+唯一命中"矛盾，也和同版本姊妹实现
   `system_actions._find_window_by_exact_title`（真的做了 `len==1`
   校验）不一致。桌面存在多个同标题窗口（很常见）时会悄悄选错。已补
   `len(found) == 1` 校验，找不到或多个同名统一返回 None，不猜。
3. **文件写入权限开关对四个新动作无效**（`app/capabilities.py`）：
   `create_docx/xlsx/pptx/pdf`（v0.84.0）风险等级标记正确，但
   `check_toggle()`/`check()` 两处 `allow_file_write` 权限闸的穷举链里
   漏了 `_CREATE_DOC_ACTIONS`——用户关掉"文件写入"权限后，这四个动作完全
   不受影响仍能正常创建文件。已并入 `_FILE_OPS_ACTIONS | _CREATE_DOC_ACTIONS`
   统一判断。
4. **SSRF 防护存在 DNS Rebinding（TOCTOU）绕过**（`app/web_tools.py`，安全）：
   `validate_url()` 校验域名解析出的 IP 是公网地址后，直接把原始域名交给
   `requests` 发真实请求——`requests` 建连时会自己重新解析一次域名，和
   校验时隔着一次独立的 DNS 查询。攻击者用短 TTL 域名可以让两次解析返回
   不同结果，绕过拦截直连内网/云元数据地址。修复为"只解析一次、校验用的
   IP 和连接用的 IP 是同一个值"（新增 `_parsed_and_resolved` 共享解析结果，
   `_pin_first_ip` 把域名换成已校验 IP 再连接）；https 场景引入
   requests 核心团队维护的 `requests-toolbelt` 的 `HostHeaderSSLAdapter`
   做"连 IP、按 Host 头校验证书域名"，不自己拼 SSLContext 底层参数（那类
   细节很容易看起来对但实际没生效）。新增依赖 `requests`（此前隐式拉入，
   未显式声明）、`requests-toolbelt`。**该 adapter 后经真机证实失效，已在
   v0.92.1 换成 urllib3 原生方案并移除 requests-toolbelt 依赖。**

**二、2 个中高优先级 Bug**

5. **新建文档撤销缺少链接拦截和内容篡改校验**（`app/document_creator.py`
   `undo()`）：弱于同项目 `create_text_file` 撤销实现（那边有三重链接检查
   +内容逐字比对）。"撤销上次操作"在托盘/右键菜单里持续可用，用户可能在
   创建之后、撤销之前编辑过文件或该路径被换成符号链接，此时仍无条件送进
   回收站会丢失新内容或误删别处文件。已补 `_check_not_reparse` + 复用
   `verify()` 的"按格式读回比对"逻辑，内容已变化就拒绝撤销。
6. **MCP 会话管理两处资源泄漏**（`app/mcp_client.py`）：
   - 会话复用模式下，握手卡死（server 迟迟不响应 initialize）时不会
     `cancel()` 底层任务，npx 子进程和任务可能永久留在后台事件循环里——
     已在 `_SessionHolder.close()` 优雅关闭超时后、`_run_in_pool()` 调用
     超时后补 `future.cancel()`。**如实记录局限**：anyio 自己有已知 issue
     （agronholm/anyio#1011）承认这个 cancel 有时不保证真正生效，这不是
     本项目能在应用层完全解决的问题，调用它仍然比完全不调用好。
   - `_SessionPool.acquire()` 并发竞态：两个线程几乎同时对同一个 server
     调用时都会看到会话为空，都各自新建，只有一个被写回、另一个泄漏。
     已加"按 server 的建连锁"（不用全局锁，避免不同 server 互相阻塞）。

**三、测试**：`tests/test_v092_*` 未新建独立文件，按模块归入既有专项测试
（`test_desktop_control.py`/`test_document_creator.py`/`test_web_tools.py`/
`test_mcp_client.py`），新增判据覆盖：唯一性校验拒绝多窗口、权限闸拒绝
四个新动作、SSRF 单次解析一致性+真机 https 证书校验未被破坏、撤销内容
篡改/符号链接拒绝、并发 acquire 只建一个会话、超时路径调用 cancel()。
云端沙箱无法安装 caldav/requests-toolbelt 之外的网络库、无法真实触发
MCP 子进程握手卡死场景，这部分判据的真机行为需要用户本机验证。

## v0.91.0 — 2026-12-01 — 事件日志跟任务走：逐个直调也能崩溃续跑

真机验收（v0.89.0）结论：模型稳定逐个直调工具、不走 `propose_plan`，而 v0.88
的事件日志只在计划批准、创建 AgentRuntime 那一刻才绑定 → 真机上 journal 恒空，
「崩溃精确续跑」这套能力等于没启用。本版把日志从「跟计划走」改成「跟任务走」。

### 做法（只加旁路日志，安全闸门一条不放宽）

- `ChatWorker.run()` 入口就按任务号建任务级 `EventJournal`（`_ensure_task_journal`），
  落 `<任务号>__<运行短号>.jsonl`，不再等计划批准。无任务号不落盘（避免
  `unknown__*.jsonl` 垃圾）。
- 逐个直调的副作用动作：确认前记 `claim`、执行后记 `verified`/`result`，字段与
  AgentRuntime.claim/complete 完全对齐（source_index/tool/idempotency_key/
  verification/execution_status）+ `origin=direct`。直调 source_index 用 1000+动作
  序号，与计划步骤号(1..N)错开，混用时同一 seq 流也不冲突。
- 计划路径的 `AgentRuntime` 直接复用这份 journal（`journal=self.task_journal`），
  构造时写的 plan 事件与直调事件进同一文件、同一条 seq 流，不再分裂成两份。
- 正常收尾写 `journal_closed`；崩溃/强杀走不到收口 → 续跑据此判 crashed。
- 续跑提示对无计划体（直调任务）用事件里的工具名兜底显示，不再显示「（未命名）」。
- 动作仍逐个走确认闸门：`claim` 记在确认前、`verified` 记在执行后，拒绝动作记
  `execution_status=failed` → recover_advice 判 pending，绝不重放。B 项（全局紧急
  制动键 Ctrl+Alt+End）经核实早已落地（hotkey/pet_window/main 全链路+测试），
  文档陈旧说明已澄清，本版不重复造。

### 验证

- 新增 `tests/test_v091_direct_journal.py` 8 条：直调落盘 / 事件字段 / 崩溃对账 /
  拒绝判 pending / 无任务号不落盘 / 计划与直调共享一份日志 / 收尾标记 / 确认闸门不绕过。
- 变异 `tools/mutation_check_v091.py` 5/5 全红（删入口绑定 / 删 claim / 删 verified /
  拒绝记成已执行 / 计划日志不共享），原文精确定位还原后回绿。
- 真机 E2E `tools/e2e_v091_direct_journal.py` 10/10：真跑 ChatWorker 直调、真 fsync
  落盘、真读回对账判 skip，续跑提示如实标注。
- 全量回归 2482 passed / 3 skipped / 655 subtests（比 v0.90 多 8 条新判据）。

## v0.90.0 — 2026-12-01 — 记忆层解耦 Qt：拼音工具挪到无图形依赖的小模块

大哥指出：`similar_fact_keys` 复用 `voice._pinyin_of`，而 `voice.py` 顶层 import PySide6，
记忆层被拖着依赖整个图形库。本机有 GUI 无感，但要在无显示环境（脚本/服务器）单独跑
记忆层，就得连 Qt 一起装。方子很小：把纯函数挪到无 Qt 模块，依赖方向倒过来。

### 做法（不改行为，只挪位置）

- 新建 `app/text_utils.py`（只依赖标准库；pypinyin 仍延迟导入），`_pinyin_of` 原样迁入。
- `voice.py` 删掉原实现，改为 `from .text_utils import _pinyin_of`——保留 voice 模块里
  `_pinyin_of` 这个名字，内部调用与现有测试 patch 都不用改。
- `memory.similar_fact_keys` 改为从 `text_utils` 导入，彻底断开对 `voice`/PySide6 的依赖。
- 测试 patch 跟着挪：`test_v076_memory.py` 原来 patch `app.voice._pinyin_of`，不改就会
  打空（拦不住记忆层的调用），已改成 `app.text_utils._pinyin_of`。
- spec 补 `app.text_utils` 显式收录并更新注释（pypinyin 延迟导入的宿主变了）。

### 验证

- 新增 `tests/test_v090_text_utils.py` 4 条：核心判据在**独立子进程**里拦掉所有 PySide6
  导入，仍能 `import app.memory` 并真用 pypinyin 跑通同音近似 key 匹配（改之前必红）；
  另验证 text_utils 源码无 Qt import、voice 与 text_utils 是同一函数对象、拼音值未变。
- 变异验证：把 memory 的导入改回 `from .voice import _pinyin_of`，核心判据立刻变红；
  用备份原文还原后回绿（63 条相关测试通过），遵守"脚本原文定位还原、不用 git restore"。
- 相关测试 63 条、全量回归见下。

## v0.89.0 — 2026-12-01 — 外部工具进计划（多步 MCP 任务不再散着弹确认框）

v0.88.2 的真机验证暴露了一个覆盖缺口：任务 361–364 全程走 MCP 外部工具，
`planned_steps` 恒为 0 → 不创建 `AgentRuntime` → 不生成事件日志 → 崩溃无法续跑，
而且一个任务里连调几个外部工具就要连点几次确认框。

根因不是模型不听话，是提示词四处规则打架：

| 位置 | 原文 | 造成的结果 |
|---|---|---|
| L717 | 「两个或更多**电脑操作**先 propose_plan」 | 模型不把 MCP 调用算「电脑操作」 |
| L718 | 「第一步是只读工具就直接调用」 | 列目录被判只读 → 直调 |
| L734–738 | 外部工具「和内置工具一样可直接调用」 | 多步 MCP 散着调 |
| L866 | 「计划可包含亲手干活、派活与系统维护动作」 | **没提外部工具** = 计划盲区 |

### 改法（只改提示词，不动执行闸门）

1. 加「外部工具进计划铁律（v0.89.0）」：`mcp__` 工具也是电脑操作；两个或以上
   外部工具调用（或一个外部工具 + 一个有副作用的动作）**必须先 propose_plan**；
   单个只读外部工具仍可直接调用（一步活不必弹计划框）。
2. L866 明确「计划可包含…与 `mcp__` 外部工具」，堵掉「计划盲区」这一理解。
3. **安全闸门不放宽**：明写「计划批准不免除高风险逐项确认」——MCP 工具在计划里
   仍逐个弹框。技术上本就如此（MCP 注册时 `risk=high`、`auto` 档不豁免），
   提示词只是把它说清楚，防止后人「优化」成一次批准覆盖高风险。

### 打包后修正：按「有无副作用」划线，不按「是不是外部工具」划线

第一版提示词写的是「两个或以上外部工具调用先做计划」，结果真机任务 365
（列四个目录，全是只读 MCP）**没走计划**——模型选了「只读工具不需要放进计划」
这条更宽松的既有规则。仔细想它是对的：只读没副作用，崩了重跑也无害；规则
打架的是我。改成：

> 是否进计划**只看有无副作用**：两个或以上的有副作用动作（写文件/建目录/
> 删除/点按钮填入/外部工具写调用，无论内置还是 mcp__）必须先 propose_plan；
> 纯只读调用（含只读 mcp__ 工具）按既有规则直接调用。

### 验证

- `tests/test_prompt.py` 16 → **18 条**：新增「外部工具进计划」「只读仍直调」。
- 新建 `tools/mutation_check_v089.py`，**5/5 全红**，还原后回绿：
  ①删整段铁律 ②多步不必先计划 ③计划免除逐项确认 ④外部工具仍是计划盲区
  ⑤纯只读也要做计划（防矫枉过正）。
- 新建 `tests/test_v089_mcp_plan.py` **5 条**：MCP 工具能过 `action_names()` 闸门、
  `workflow.build_workflow` 接受 MCP 步骤、含 MCP 步骤的计划能创建 `AgentRuntime`
  并落事件日志、MCP 工具在 all_once 下仍是高风险逐项确认、提示词与技术侧同向。
- 全量回归 **2470 passed / 3 skipped / 655 subtests**。
- 打包 v0.89.0（修正后重打一次），包内 PYZ 确认新铁律已进；包内字节码 E2E
  **25/25 PASS**；config 核对 api_key 空、trump-video、152、ctrl+alt+b 均保留。

### 真机验证的诚实结论

在隔离桌面真跑了 6 轮对话（任务 361–366）。**结果：模型依然没走 propose_plan，
`planned_steps` 始终为 0，一次 journal 都没生成。** 其中 365（四个只读目录）符合
「只读不进计划」的新规则；366（两个写文件）在第一版歧义措辞下也没走计划。

根因不在代码闸门——`test_v089_mcp_plan.py` 已证明技术上 MCP 工具能进计划、
含 MCP 步骤的计划能落日志。真正的问题是**模型行为**：当前使用的模型在这套提示词
和工具清单下，稳定选择直接逐个调用 MCP 工具，而不是先 propose_plan。这属于
「提示词写清楚了但模型不照做」，靠再加措辞的边际收益很低，不该继续堆。

**留下的客观验收点**（大哥手动 30 秒可判）：发一句「在 D:\AI-Desktop-Pet 里新建
两个文件并各写点内容」，看屏幕上是否先出现「计划列表」让用户点批准。若出现，
则 `%LOCALAPPDATA%\AI-Desktop-Pet\journal\` 下会有 `<任务号>__*.jsonl`；若仍直接
弹单个工具确认框，说明这个模型就是不走计划——此时 v0.88 的事件日志对该模型
不生效，但代码链路本身已验证完整。

## v0.88.2 — 2026-12-01 — 包内字节码级验证（真机验证的替代路径）+ 两条新判据

### 一、为什么不是「点开程序手动跑一遍」

按要求做真机验证，实际跑了 4 轮真实对话（任务 361–364），**但这个版本最重要的
新能力恰好没被激活**：模型全程走 MCP 外部工具（`docs.list_directory` 等），
`planned_steps` 一直是 0，而 `AgentRuntime`/`EventJournal` 只在**计划批准**时创建。
所以那 4 轮再怎么点都不会生成事件日志——不是代码坏了，是这条路径压根没走到。

顺带查清一个真问题：内置 `docs` MCP 服务器只授权了 `D:\AI-Desktop-Pet\docs`
一个目录，模型想列 `tests`/`app` 都被「路径不在允许目录内」拒掉，于是它反复
在 MCP 这条路上绕。**这是配置问题，不是 v0.88 的问题**，但值得记一笔。

### 二、改用更强的证据：在打包好的 EXE 里真跑

新增 `tools/_pyz_loader.py`：从 onedir 的 EXE 解出 `PYZ.pyz`，装一个
`MetaPathFinder`，让 `import app.agent_runtime` **真的从包内字节码加载**。

为什么不按名字排序 exec：模块之间有依赖（`ai_client` → `provider_adapter`），
字典序不等于依赖序，硬排必 `ImportError`；交给 Python 自己的 import 机制才对。

新增 `tools/e2e_v088_packaged_journal.py`：在**包内字节码环境**里跑完整生命周期
——真落盘、真读回、真按任务号找回、真算续跑建议、真续写、真清理，**25/25 PASS**。
这比「查 PYZ 里有没有某字符串」强得多：源码对不代表 PyInstaller 打出来的对
（v0.9.0 踩过 spec 误 exclude `lxml`，源码正常、包内 docx 写入失败）。

### 三、补两条判据（都是被自己的验证脚本打出来的）

1. **`test_skip_requires_verification_field_not_kind`**
   包内验证脚本伪造了一条 `{"kind": "verified"}` 却没带 `verification` 字段，
   结果被判成 `reobserve`——写判据时才发现这里极易「简化」成只看 kind。
   但 `verified` 事件在验证**未通过**时也会落（`verification` 填别的值），
   只看 kind 会把「验证没过」当成「已完成」，续跑直接跳过没做成的步骤。

2. **`test_claim_carries_tool_name_for_rebuilt_steps`**
   计划体读不到时 `recover_advice` 按事件重建 steps，工具名与幂等键从 claim
   回填。变异 14 一开始**没被抓住**（我改错了位置：改了 `claimed[source]` 的
   赋值，而判据看的是 `advice[0]["tool"]`）。暴露真缺口后补判据、把变异改到
   `tools.setdefault(...)` 这一行，才稳定变红。

### 四、验证

- `tests/test_v088_journal.py` 23 → **25 条**，全过。
- 变异 `tools/mutation_check_v088.py` 12 → **14 点**，**14/14 全红**，还原后回绿。
- 全量回归 **2463 passed / 3 skipped / 655 subtests**（pytest 计数口径）。
- 包内字节码 E2E **25/25 PASS**。

### 五、遗留

- 「真机走完一次十步计划 → 中途关程序 → 点继续」仍未跑通。前置条件是让模型
  走 `propose_plan`（而不是 MCP 工具），这需要改提示词或补 MCP 授权目录，
  不宜在本次收尾里顺手改。事件日志的落盘/读回/续跑判定已在包内字节码里逐条
  验证，缺的只是「让真实对话走到那条路径」。
- 顺手清了项目根目录 **21 个 `.bak`**（1.7MB）进回收站；`docs/.journal_check*`
  与 `.viv088check` 等验证残留已删。

## v0.88.1 — 2026-12-01 — 事件日志接定时清理 + 清理加固（防误删用户文件）

v0.88.0 留下的两件事之一：`prune_journals()` 早就写好但**零调用方**，日志只写不收。

### 一、接上定时（`main.py`）

- **启动即清一次**：昨天崩的日志今天还能续跑，更早的不必留。
- **每 24h 清一次**：`QTimer`，防「一直开着不关」的机器永远不清。
- **退出时再清一次**：`aboutToQuit`，覆盖「开机才启动、连开多天」的场景。
- 保留 **7 天**。清理函数**绝不抛异常**（保洁不是任务的一部分），失败只写
  `_swallow_logger`。

### 二、顺手堵一个真风险：清理会误删用户文件

`prune_journals()` 原来按 `*.jsonl` 通配删。但 `journal_dir()` 能被
`PET_JOURNAL_DIR` 指向**任意目录**——一旦指到用户的文档目录，就会把那里所有
`.jsonl` 按修改时间删掉。测试部署时真踩到过这个形态。

加固：**只删符合 `<任务号>__<短号>.jsonl` 命名的文件**（名字里必须有 `__`），
其余 `.jsonl` 一律不碰，哪怕再旧。另外单个文件删除失败只跳过，不让整次清理中断。

### 三、验证

- `tests/test_v088_journal.py` 从 20 条加到 **23 条**：新增「不碰外来 jsonl」、
  「保留期内不删（3 天留 / 10 天删）」、「目录不存在不抛」。
- 变异 `tools/mutation_check_v088.py` 从 9 点加到 **12 点**，新增「清理不认文件名」
  「清理不看时间」「保留期算反」——**12/12 全红**，还原后回绿。
- 全量回归 **1862 条**全过（`test_p*.py` 的 4 条 setUpClass error 与基线一致，
  属既有 GUI 测试相互干扰）。
- 一条测试自身踩的坑：原来写死绝对时间戳 `1_800_000_000` 当「10 天前」，
  实际是未来时间，导致该删的没删、测试假红。改成相对 `time.time()` 计算。

## v0.88.0 — 2026-12-01 — 事件日志落盘：十步任务中途崩溃可精确续跑

补上架构审查第 3 项的最后一块。`EventJournal` 与 `recover()` 早就写好并有单测，
但**生产侧零调用方**——`grep "journal\." app/ai_client.py` 零命中。更关键的是
`recover()` 读的是 `self._results` / `self._observed` 两个**内存字典**：进程一崩
就全空，所有步骤退化成 pending/reobserve，「精确续跑」名存实亡。

### 一、每条事件同步落盘（崩溃前最后一条必须写进磁盘）

`EventJournal` 加 `attach(path)` / `close()` / `load(path)`：

- **每条 append 都 write + flush + os.fsync**。崩溃（断电、强杀、蓝屏）不会给
  收尾机会，内存里最后几条正好是「哪一步认领了、哪一步执行完了」的关键事实。
  一条事件几十字节，实测对动作节奏无可感知影响。
- **跳过被截断的末行**：写盘途中断电会留下半行 JSON，读回时丢掉它但保留前面全部
  ——整份放弃等于把崩溃现场全扔了。
- **seq 接着上次续写**：重启往同一文件写时序号从已有最大值往后接，否则按 seq
  排序的对账会乱。
- **落盘失败不拖垮任务**：目录不可写 → 降级纯内存 + `write_errors` 计数。日志是
  旁路，不是主链路。

### 二、任务号关联（这是续跑能接上的前提）

`AgentRuntime` 的 `task_id` 是 `uuid.uuid4().hex`，与 memory.db 的 `tasks.id`
不是一回事。日志若按 uuid 命名，重启后凭任务号永远找不回。做法：

- `AgentRuntime(task_label=...)` 接收对外任务号，`bind_task(task_id)` 把日志落到
  `<任务号>__<本次运行短号>.jsonl`（同一任务多次续跑各留一份，互不覆盖）；
- `latest_journal(task_id)` 按 `任务号__` 前缀找最近一次运行，带分隔符避免
  任务 12 命中任务 123；
- **没有任务号就不落盘**——`unknown__*.jsonl` 续跑永远用不到，只会堆垃圾
  （实测踩过：单元测试在用户真实 AppData 里留了 17 个这样的文件，已清进回收站）。
- 计划一批准（`ai_client._request_plan`）就 `bind_task` 并立即 attach；`ChatWorker`
  所有退出路径（正常/取消/异常/预算到顶）都在 `finally` 里 `close_journal()`，
  正常收尾会多落一条 `journal_closed`——**续跑据此区分「跑完了」和「崩了」**。

### 三、续跑改为按日志逐步对账（不再让模型猜进度）

- 新增纯函数 `recover_advice(steps, events)`：**只凭事件序列**算每步建议，
  优先级 skip > replan > pending(执行前失败) > reobserve > pending；
  `AgentRuntime.recover()` 改为复用同一函数——两边各写一份判定曾经走过样。
- `task_resume.load_journal_advice()` + `format_journal_advice()`：续跑提示里插入
  一段「事件日志对账」，逐步写明「已完成不要重放 / 结果不确定先核对 / 没达成换做法 /
  还没执行」，崩过的话明确写「上次没有正常收尾，之后的进展未知」。
- 读不到日志一律如实说原因（没有该任务的日志 / 文件读失败 / 日志是空的），
  绝不编造进度让模型以为已经做完了什么。

### 四、验证

- 新增 `tests/test_v088_journal.py` **20 条**：同步落盘、截断末行、seq 接续、
  任务号往返、无任务号不落盘、降级内存、路径发现不误配、正常收尾标记、
  日志重建与内存判定逐条一致、执行前失败判 pending（不重放）、提示文案。
- 新增 `tools/e2e_v088_journal_crash.py` **17/17 PASS**：**真子进程跑真 AgentRuntime
  → 当场 `os.kill(pid, 9)` → 父进程按任务号找回日志**。验到崩溃时 5 条事件一条不少、
  续跑建议正是 skip/reobserve/pending、`crashed=True`、提示不含 base64、重启续写
  seq 接在崩溃之后且原有事件未被覆盖。
- 变异 `tools/mutation_check_v088.py` **9/9 全红**（不落盘 / 不 flush / 不补写历史 /
  半行就整份放弃 / 认领未完成判 pending / 崩溃恒 False / 不写 run_attach /
  seq 不接续 / 无任务号也落盘），还原后回绿。
- 全量回归 **1859 条**（`test_a*`~`test_w*` 分段）：全部通过，仅 `test_p*.py`
  4 条 `setUpClass` error——**已用 `git worktree` 在改动前的 HEAD 上复现同样 4 条**，
  根因是前面某个测试先建了 `QCoreApplication`，导致 `QApplication.instance()`
  返回它、缺 `setQuitOnLastWindowClosed`，属既有的批量跑相互干扰，与本次无关。
- 顺带：`PET_JOURNAL_DIR` 环境变量让测试把日志写进临时目录。实测改造前跑一次测试
  就在用户 `%LOCALAPPDATA%\AI-Desktop-Pet\journal` 留 17 个文件，改造后残留为 0。

### 五、这版没解决的

- **真机对话验证**：沙箱拉起 EXE 会被回收，需手动拉起后跑一次「长任务中途关掉
  程序再点继续」，看续跑提示是否按日志对账。代码路径已由 E2E 覆盖，真机待验。
- 日志保留策略已有 `prune_journals(keep_days=7)` 但**没有定时调用**，需要接进
  启动流程或用托盘定时器，否则文件会慢慢堆积（单个文件几 KB，短期无压力）。

## v0.87.0 — 2026-11-30 — 跨软件工作流编排 E2E（补 PHASE3 短板③ 验收缺口）+ 修「重新确认」断链

补 PHASE3 短板③ 的验收缺口，并在这条链上抓到一个**从上线起就没走通过**的真缺陷。

### 一、新建跨软件工作流 E2E（`tools/e2e_v087_workflow_crossapp.py`，7 条全绿）

`app/workflow.py` 的 DAG / `on_fail` / 撤销顺序 / 上限、`RollbackBatch`、`ActionWorker`
都早已实现并有单测，但**从来没有一条 E2E 把「一次批准 → 多步真执行 → 目标变化被拒 →
整体回滚」串起来**。新脚本严格照 `docs/PHASE3-PROPOSAL.md` 的验收判据逐条验：

- **判据1 一次批准整条流水线**：`approval_scope=all_once` 三步真执行、每步计入完成；
- **判据2 依赖缺失必须跳过**：前置步真失败（目标目录不存在）→ 依赖步 `is_blocked`，文件未被改写；
- **判据3 中断后不重放**：真 `MemoryStore` 记两步（一完成一中断），真 `task_resume` 判据只封已完成那步；
- **判据4 批量授权后目标变化必须拒绝并重新确认**（关键）；
- **判据4 对照**：目标没变必须正常执行——防「永远拒绝」造成的假绿；
- **判据4 安全边界**：窗口类目标变化**只能拒，不许重弹**（见下文）；
- **上限**：副作用数超限必须抛 `WorkflowError` 停下。

**两条边界如实交代**：①「跨软件」在本脚本里用「文件 A 写 → 文件 B 追加 → 文件 C 写」表达三份独立目标（等价三个软件的落点），真开 Excel/记事本需桌面会话且不可稳定复现——**这条已由 `tools/e2e_v087_gui_crossapp.py` 补验通过（7/7），见本节末**；②模型 API 响应是桩（不联网），其余每层都真：真 `ChatWorker`、真 plan 解析、真 `ActionWorker`、真 `revalidate`、真 `capabilities.execute/verify/undo`、真 SQLite。

**真跨 GUI 软件补验（`tools/e2e_v087_gui_crossapp.py`，主桌面真跑，7/7）**：上面第①条
边界不再是缺口。脚本用**两个不同软件窗口**各落一份内容——

- **WPS 表格（.xlsx，Excel 同类）**：`xlsx_write_cells` 走能力层写入 → `open_file` 真启动
  WPS 表格打开该文件 → 对 WPS 窗口真截图 + 真 OCR，读到 `'小伴42'` → 关软件 → 再读文件确认
  A3/B3 落盘。
- **记事本（.txt）**：`open_file` 真启动记事本 → `type_text` 真打字 → OCR 读到
  `'小伴往记事本打的一行字v087'`，同一画面还读到原有内容 `'v087原有内容'` → 证明是**追加**不是覆盖。

为什么两段都要验软件窗口而不只读文件：只读文件只能证明「我们的引擎写对了盘」，证明不了
「另一个软件确实把它当成自己的数据显示了」——用户要的是后者。

两条实测教训（已写进脚本注释）：①`find_text_on_screen` 的 `candidates` 是**按目标打分筛过
的候选**，拿不到窗口里到底有什么；要全量识别行得直接调 `ui_actions._scan_window()` 取
`by_scale`。②单元格探针文字**不能太长**：超列宽会被截断成「小伴写入第…」，OCR 读不到完整串
——看起来像写入失败，其实是排版截断；区分这两种才是有效判据（首轮 5/7 就是踩了这个）。

顺带确认 `type_text` 的既定边界：只打字**不保存**——记事本文件跑完仍是 14 字节原有内容，
用户文件未被污染。

### 二、修「目标变化 → 重新确认」断链（两个真缺陷）

E2E 写完后判据4 **FAIL**，暴露出问题不在脚本而在代码：

**缺陷1：重新确认这条路从未走通过。** `file_ops.revalidate` 发现目标被外部改过时抛裸
`ValueError`，被 `ActionWorker.run` 的泛化 `except Exception` 兜住后统一发 `failed`。
于是 main.py 里那个写得很完整的 `on_target_changed`（重弹确认框 + `_target_changed_once`
防循环保险）**在真实链路里永远到不了**——用户只看到一句「操作失败：请重新确认」，
得自己重打一遍请求。而 PHASE3 判据原文是「必须拒绝**并**重新确认」。

**缺陷2（更隐蔽）：就算进到 `on_target_changed` 也是死路。** 它降级时只置了
`batch_approved=False`，**没清 `plan_value_key`**。重新确认后新建的 worker 仍拿旧指纹
比对新值（新值是按现状重算的，必然不等）→ 立刻再发一次 `target_changed` → 被
`_target_changed_once` 当成「目标二次变化」直接终止。两个缺陷叠起来，这条路径等于不存在。

**修法**：

- 新增 `app/target_changed.py`：
  - `TargetChanged(ValueError)`——把「目标仍在但状态变了」从「参数不合法」里拆出来，
    **必须仍继承 `ValueError`**（既有按 `ValueError` 捕获的调用方不受影响）；
  - `apply_reconfirm_target(details, label, value)`——重新确认时三个约束必须同时生效
    （换新值 / 撤批量授权 / **清 `plan_value_key`**），单独成函数并写清理由，防止将来
    有人只改一半。
- `file_ops.revalidate` / `office_ops.revalidate`：四类快照不匹配改抛
  `TargetChanged`（**带得回重建确认值所需的原始参数**）；白名单/参数类错误仍抛裸
  `ValueError`（那是真的不能做，不是需要重问）。
- `ActionWorker.run`：单独 `except TargetChanged` → 用原始参数重新跑 `validate`
  得到「按目标现状」的新值 → 发 `target_changed` 回主线程重弹确认框；
  **重算失败（目标已被删等）退回普通 `failed`**，绝不拿旧值硬执行。
- `main.on_target_changed`：改用 `apply_reconfirm_target`。

**关键安全边界（写进代码注释，防将来误改）**：内容变了可以重问一次，**对象换了必须拒**。

- 文件的目标「身份」是路径，只是内容被外部改 → 丢掉旧快照按现状重算、重弹确认，安全；
- 窗口/坐标的目标身份是 hwnd/进程/标题，变了就意味着**可能是另一个程序**。若照文件那样
  重新确认，重新跑 `validate` 会按名字重新指纹、**静默改指到新窗口**，等于把「你批准的是
  A 窗口」偷换成「B 窗口」。所以 `ui_actions` / `system_actions` 的窗口类目标变化
  **仍抛裸 `ValueError` 走 `failed` 明确拒绝**，这条由新测试锁死。

### 三、验证

- 新增单测 `tests/test_v087_reconfirm.py` 11 条（`ActionWorker` 分流 3 条 +
  `apply_reconfirm_target` 五约束 5 条 + 异常类型 3 条）、`tests/test_file_ops.py`
  新增 `TargetChangedSemanticsTests` 5 条。
- **变异 `tools/mutation_check_v087.py` 5 点，5/5 改坏必红**：①`revalidate` 退回裸
  `ValueError`；②执行层不 catch `TargetChanged`；③回弹时不重算（发旧值）；④重算失败也
  发 `target_changed`；⑤不清 `plan_value_key`。
- 旧变异 `mutation_check_v0851.py` **11/11 仍全绿**（未破坏 MCP 侧）。
- 全量 **2432 passed / 5 skipped / 655 subtests**（分三段跑：797 + 647 + 994）。
- 跨软件工作流 E2E **7/7 PASS**（编排逻辑）；真跨 GUI 软件 E2E **7/7 PASS**（WPS 表格 + 记事本，
  主桌面真跑、真 OCR 读软件窗口）。

**一处自纠**：变异首次跑出 2/5，原因是我给点2/点4 选的判据测试**不经过 `ActionWorker`
的 catch 分支**（E2E 直接取异常参数执行），等于判据没钉住要修的代码；补了
`ActionWorkerTargetChangedRoutingTests` 后 5/5。记在这里：**判据必须能覆盖被改坏的那行**，
不是在旁边另写一条会绿的断言。

## v0.86.1 — 2026-11-30 — stderr 按 server 分段（修 A 失败附上 B 报错）+ HTTP 复用真机补验

补 v0.86.0 的两个尾巴，都是这轮实测才暴露的。

- **发现并修掉一个真缺陷：错误信息串味**。v0.85.4 起 server stderr 落盘到 `mcp_server_stderr.log`，但那是**所有 server 共用一个文件**，而 call 失败时 `_tail_server_stderr()` 读的是**整个文件尾部**。后果：`httpdocs`（HTTP server）调用失败，错误里附的却是最后写入者 stdio `docs` 的 `launch server=docs cmd='npx' ...`——排障方向直接被带偏。
  - 修法：写入侧在每次进程真正 launch 时打一行分段标记 `[server=xxx]`（launch 是 stdio 生命周期的天然起点）；读取侧新增 `_extract_server_section(data, server)` 只取**该 server 最后一段**。找不到该 server 标记时返回空串——**宁可空着，也不把别人的日志当自己的**（v0.86.0 及更早的老文件没有标记，同样落到空串分支，不乱认）。
  - 判据：新增 `McpStderrIsolationTests` 6 条（取自己段 / 不混入别家 / 未知 server 返回空 / 老格式返回空 / 同 server 多段取最后 / `_tail_server_stderr` 端到端只回目标 server）。MCP 专项 45 → **51 passed**。
- **补上 v0.86.0 从未验证的那半个收益**：`tools/e2e_v086_session_reuse.py` 的 `pick_server()` 只挑 stdio 传输，所以「HTTP 不再因每次新建会话而堆积」这条**一直没有真 server 证据**。新增 `tools/e2e_v0861_http_reuse.py`，本机起真 streamable-http server（`tools/_mcp_http_probe_server.py`，127.0.0.1 随机端口，零公网零凭据）跑完整链路，**10/10 PASS**：
  - reuse=true：discover 发现 2 工具（1.22s）→ **6 次连续调用全成功，8/6/7/7/8/7 ms**，后半段无超时（v0.85.0 的「第 3 次起必然超时」病征消失）→ 后续调用均值远低于首次（无需重复握手）→ `shutdown_sessions()` 干净退出无异常。
  - reuse=false：**另起全新 server 进程**再测回退路径（同一 server 被断过会话后探针单 worker 会卡，那是探针的问题不是客户端的），3/3 成功。
- **排掉一个假警报（记下来，别再误判）**：同一进程内「先 reuse=ON 再 reuse=OFF」时，OFF 组会 3/3 全部超时 20s，看起来是客户端坏了。实测根因在**测试探针 server 端**——我们把常驻会话断掉后探针卡住；重启探针进程后 OFF 立刻 2/2 成功、各 1.0s。所以 E2E 脚本的 B 组必须换新进程。
- **环境提醒**：`mcp` 库装在系统 Python 3.12（`py` 命令），项目内 `python` 没有——跑任何 MCP 真 server 的脚本都要用 `py`。
- **验证**：MCP 专项 **51 passed**；变异 `tools/mutation_check_v0851.py` 扩到 **11 点，11/11 改坏必红**（新增：读侧退化成整文件、分段不认 server 名）；全量 **2422 passed / 3 skipped / 655 subtests**（分三段跑，单段 24~47s）。

## v0.86.0 — 2026-11-30 — MCP 会话复用：同一 server 复用常驻会话，stdio 不再反复冷启动、HTTP 不再堆积

A 阶段（v0.85 之后约定要做的架构债）。旧实现每次 discover/call 都新建事件循环 + 新建会话：

- **stdio**：每次调用重起 npx 并重新握手，实测冷启动 ~2.3s；而 `enable_mcp` 每轮对话都会 discover，等于每轮都白付一次冷启动。
- **streamable-http / sse**：两类传输都是**有状态会话**，每次调用新建会话 → server 端会话只增不减，v0.85.0 实测 streamable-http 约第 3 次、sse 约第 6 次调用起全部超时且重试无效。

实现（`app/mcp_client.py`，+340 行）：

- 新增 `_SessionPool`：按 server 缓存常驻会话，所有 server 共享一个后台 blocking portal（anyio `start_blocking_portal`，独立线程跑事件循环，**绝不在 Qt 主线程跑 loop**）。
- 新增 `_SessionHolder`：会话的 `async with` 活在该 portal 的一个专属 task 里（anyio 硬约束：async CM 必须在创建它的同一个 task 内 enter/exit）。关闭时只 `set` 一个 `anyio.Event` 唤醒 task 让它自己走 `__aexit__`，**不 cancel**——cancel 会打断清理，导致 npx 子进程残留。
- 配置新增 `mcp.reuse_sessions`（默认 true），false 回到 v0.85 的每次新建行为，**一条开关可回退**。
- 坏会话（连接断/管道关）只**丢弃**不自动重试：重试有副作用的外部调用可能被执行两遍（安全红线）。
- 退出时 `shutdown_sessions()`（`atexit` + `QApplication.aboutToQuit`）关闭会话，npx 不残留。

顺带修掉自测抓到的两个真缺陷：

- `close_all` 旧实现把池标记为永久关闭，任何一次关闭（设置页关再开 MCP）后所有调用永久报「会话池已关闭」。改为关闭仅释放资源，下次 `acquire` 惰性重建。
- 调用失败时 `error` 可能为空串（server 只返回 `isError` 不写文本），用户和日志都看不到原因。统一走 `_build_call_result` 保证**失败必有 error**。

验证：

- 全量 **2416 passed / 3 skipped / 655 subtests**。
- 变异 v0851 扩到 9 点，**9/9 改坏必红**（新增：复用开关、坏会话判定、关闭后可重建、失败必有 error）。
- 真 server E2E `tools/e2e_v086_session_reuse.py` **10/10 PASS**：reuse=true 4 次调用只起 1 个进程、后续每次 0.004s；reuse=false 4 次调用起 4 个进程；关闭后 node 子进程归零且池可重建。
- A/B 实测（同一 server 4 次调用）：v0.85 **10.40s / 4 次启动** → v0.86 **2.29s / 1 次启动**（省约 78%）。
- 真机：大哥连续 3 次 `docs.list_directory` 全 `{"ok": true}`，无 `Connection closed`、无超时；磁盘证据 `mcp_server_stderr.log` **全程只有 1 条 launch**。

## v0.85.4 — 2026-11-30 — MCP stdio 诊断增强：server stderr 落盘 + call 失败自解释（定位 Connection closed）

真机现象：v0.85.3 工具已挂载（`enable_mcp` 修复生效、确认框出现 `docs.list_directory`），但 call 报 `McpError: Connection closed`（`_describe_exception` 修复后展开的真子异常）。

排查：源码树 pythonw 模拟 discover+call 连续场景完全成功（14 工具、连续 2 次 call 都 `ok:true`）→ 该失败是 **PyInstaller EXE 特有**，与 npm 缓存/网络无关（v0.85.1 那个 ExceptionGroup 内部子异常大概率也是它）。mcp SDK 在 Windows 用 `CREATE_NO_WINDOW` + Job Object 起 npx 子进程，而 **windowed EXE 的 `sys.stderr` 可能是 None**，server 进程的真实报错全部丢失，所以只看到「Connection closed」这一句。

诊断增强（不改行为）：

- stdio 的 errlog 显式落盘到 exe 目录 `mcp_server_stderr.log`：记录 launch 的 command/args/cwd + npx/node 的全部 stderr。
- call 失败写 `app.log`（之前只记 discover 失败，call 失败无痕）。
- call 失败时自动把 server stderr 尾部附到错误信息里——**真机错误直接自解释**，无需回捞文件。

验证：全量 2405 passed / 3 skipped / 655 subtests；MCP 专项 34 passed。

## v0.85.3 — 2026-11-30 — 修复 MCP 工具凭空消失：enable_mcp 先发现成功再替换 + 失败写 app.log

真机现象：v0.85.2 EXE 里说「用 MCP 的 list_directory 列 docs」，小伴回「本轮工具列表里没有出现任何 mcp__ 开头的工具」——MCP 工具完全没挂载。

根因（逻辑缺陷，非环境）：`enable_mcp` 旧实现是 ① `unregister_mcp_tools()` 先清空所有已注册 MCP 工具 ② `discover_tools()` 再重新发现。如果第 2 步一次抖动/超时（npx 冷启动、网络瞬断），工具已被第 1 步清空且**不会重挂**；而 ai_client 每轮对话都调 `enable_mcp`，丢一次之后工具列表持续为空。源码树/pythonw 每次全新 discover 成功，所以**只在真机上暴露**。

修复：

- `enable_mcp` 改为「先 discover，成功后才 unregister+替换」；发现失败**保留已挂载旧工具**，绝不凭空清空（配置确实关闭时才注销）。
- `discover_tools` 失败不再静默：写 `app.log`（server 名 + `sdk_status` + 展开后的真异常），覆盖抛异常和超时返回 dict 两条路径；ai_client 的 except 也记日志。`app.log` 之前是空的，正是因为失败被静默吞掉，导致这次真机无法定位。
- 新增 2 条测试：discover 返回空 / 超时 dict 时，已挂载工具必须保留。

验证：全量 2405 passed / 3 skipped / 655 subtests；变异 v0851 5/5 改坏必红（新增点 5 击穿 `enable_mcp` 先清空再发现的旧缺陷）；pythonw（模拟 windowed）跑 `enable_mcp` 真实挂载 14 工具、二次调用幂等仍 14。

## v0.85.2 — 2026-11-30 — MCP 诊断改进：展开 ExceptionGroup 子异常，不再吞真因

真机 EXE 触发 `docs.list_directory`，4 次全报 `ExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)`。`str(ExceptionGroup)` 只给摘要、不展开 `.exceptions`，真正的根因（**npm 缓存损坏导致 npx 解包 server-filesystem 失败**）被吞了。

根因（环境层，非代码）：npm 缓存 `_cacache` 有 12 个损坏内容条目，`npx -y` 每次解包 `server-filesystem` 报 `TAR_ENTRY_ERROR UNKNOWN open` 失败，server 启动极慢，20s 握手超时（源码树复现实测「MCP server 调用超时（20s）」）。`npm cache verify` 清理损坏条目后，复现 `list_directory` 立即成功（`ok:true`，返回 docs 清单）。

代码改进（诊断层）：

- 新增 `_describe_exception()`：递归展开 `ExceptionGroup` 的 `.exceptions` 子异常 + `__cause__`，不再只给「N sub-exception」摘要。
- `_run_in_thread` 与 `call_tool` 的错误文案都走它，今后任何 MCP 失败都带真因。
- 新增 `McpExceptionDescriptionTests` 4 条（普通/嵌套/带 cause/不吞子异常）。

验证：全量 2403 passed / 3 skipped / 655 subtests（+4）；变异 v0851 4/4 改坏必红（新增点 4 击穿 `_describe_exception` 不展开）。

## v0.85.1 — 2026-11-30 — 修复 EXE 启动崩溃：jsonschema 打包排除 + SDK 降级文案 NameError 掩盖

用户粘贴的 EXE 启动崩溃 Traceback 揭示**两个叠加 bug**：

1. `app/mcp_client.py` 的 `_SDK_IMPORT_ERROR` f-string 用了未定义名 `exc`（应为 `_exc`）。SDK 导入失败（如缺 jsonschema）时，这个 NameError 会**掩盖真正的 ModuleNotFoundError**，导致降级路径报出误导性的 NameError，且主程序启动即崩。
2. `packaging/AI-Desktop-Pet.spec` 的 `excludes` 里残留 `jsonschema`，与 `hiddenimports` 冲突：**excludes 优先**，把 mcp SDK 的运行时依赖（`mcp.server.lowlevel.server` import jsonschema）从 EXE 里剥掉，SDK 导入必然失败。

修复：

- `_SDK_IMPORT_ERROR` 改用 `_exc`（真实异常类名），不再掩盖。
- spec `excludes` 移除 `jsonschema`（同 lxml v0.9.0 教训：**新加第三方库先查 excludes 与传递依赖**）。
- 新增 `McpSdkDegradeTests`（2 条，子进程模拟 mcp 导入失败）：断言降级记录真实错误类名、NameError 不出现。pytest 的 import 缓存会干扰同进程 reload，故用子进程。

验证：全量 2399 passed / 3 skipped / 655 subtests；变异 v0851 3/3 改坏必红。

## v0.85.0 — 2026-11-30 — MCP 的 streamable-http / sse 实机联调 + 超时文案点明会话堆积

补 v0.83.0 / v0.84.1 遗留的验证缺口：MCP 客户端的 stdio / streamable-http / sse 三种传输**代码分支齐**，但此前只联调过 stdio（v0.83.0 本地 probe、v0.84.1 官方 `server-filesystem`）。这轮把另两种 HTTP 传输接真 server 跑通全链路，并据此发现一个真缺陷。

- **联调手段**：新增 `tools/_mcp_http_probe_server.py`——用本机 FastMCP 起**真 HTTP server 进程**（监听 127.0.0.1 随机端口，工具面与 filesystem 对齐：`list_directory` / `read_text_file`，root 锁死 `docs/`、路径逃逸一律拒绝）。零公网依赖、不需要凭据。
- **判据**：新增 `tools/e2e_v085_transports_live.py`，两种传输各跑一遍 **65 项判据**，全绿。链路 = 真起 server 子进程 → 真 HTTP 握手发现 2 个工具 → 动态挂载（全高风险、不谎报可撤销）→ 确认闸门文案（中文、可读名 `httpdocs.list_directory`）→ 真调用回传真实目录内容 → 与磁盘清单核对 → `read_text_file` 与磁盘首行逐字一致 → server 侧路径越界被拒（`ERR: 路径越界`）→ 可见工具面 107+2=109 → 领域裁剪 40+2=42（外部工具不参与裁剪）→ 注销清理后内置工具数仍 107 → `enabled=false` 不挂载。
- **发现一个真缺陷（不粉饰）**：HTTP 两类传输都是**有状态会话**，而本仓库 `call_tool` 每次都新建会话，server 端会话会堆积。实测 **streamable-http 约 2 次、sse 约 4 次真调用后开始全部超时，且重试无效**（专门验证过：原地重试 1 次救不回）。stdio 每次都新建 server 进程、生命周期与调用绑定，**不堆积**，所以此前从没暴露。
- **本轮的最小修复**：`app/mcp_client.py` 新增 `_annotate_http_timeout()`——HTTP 两类传输的超时文案如实点明「该 server 走 HTTP 有状态会话，会话堆积不是瞬时网络故障、重试无效；建议改用 stdio 传输，或重启小伴后再试」，并带 `hint=http_session_backlog`；stdio 不加（加了就成谎报）。用户不再对着一个「点了也没用」的超时干等。
- **根治方向列入待办**：会话复用（常驻事件循环线程 + 按 server 缓存 session）。这是架构级改动，本轮不夹带，避免一次提交里混进大重构。
- **联调踩的两个坑（记下来）**：① `mcp.server.fastmcp` 包根**不导出 `Settings`**，必须走 `mcp.server.fastmcp.server.Settings`；② `Settings` 是 pydantic-settings 模型、**所有字段必填**，不能重建实例，只能直接改实例的 `host` / `port` 属性。
- **判据加固**：`tests/test_mcp_client.py` 新增 `McpHttpTimeoutHintTests` 5 条（streamable-http 加提示 / sse 加提示 / **stdio 不加** / 成功结果不加 / 非超时错误不加）；`tools/mutation_check_v083.py` 变异点 9→**10/10 改坏必红**。
- **验证**：MCP 专项 26/26；全量 **2397 passed / 3 skipped**（655 subtests）；变异 10/10；传输 E2E **65/65**。


## v0.84.1 — 2026-11-30 — 外部 MCP server 实机联调 + 确认框文案可读名

补 v0.83.0 MCP 客户端「只接本地 probe server 验过」的缺口：这轮接**真实第三方外部 server**（MCP 官方参考实现 `@modelcontextprotocol/server-filesystem`，经 npx 真启动）跑通全链路，并把联调中暴露的一个体验缺陷修掉。

- **真机联调**：新增 `tools/e2e_v084_mcp_live.py`（29 项判据全 PASS）。链路 = 真 npx 启动外部 server → 真工具发现（14 个真实工具）→ 动态挂载进能力注册表 → 逐项确认闸门认（高风险、不谎报可撤销）→ 真调用外部工具 → 结果回传 → **与磁盘实际内容逐字核对**（`list_directory` 回传含 DESIGN.md，`read_text_file` 回传与磁盘首行逐字一致）→ 注销清理。
- **修一个体验缺陷**：确认框文案此前直接展示内部工具名 `mcp__docs__list_directory`，与项目「绝不把内部工具名暴露给用户」的原则冲突。现在 `_mcp_display()` 给出可读名 `docs.list_directory`，与 `prompts.tool_label` 风格一致；拆不出来时如实退回原名，不猜。
- **联调发现的 5 处是我自己的判据写错，不是代码 bug**（如实记录，不粉饰）：① 用 `verify()` 判断外部工具执行成败——verify 故意返回 `None`（外部工具无本地验证手段，不谎报验证通过），成败应看 `call_tool` 的 `ok`；② 取返回字段用 `message` 而实际是 `text`；③ 用 `read_file`（返回 base64 二进制）却按明文比对，应改用 `read_text_file`；④ 可见工具面 baseline 用 `tool_specs()`（69 个动作）而非 `ai_client.TOOLS`（107 个）；⑤ 领域裁剪的合并点在 `visible_tool_specs()`，判据写反。
- **判据加固**：`tests/test_mcp_client.py` +2 条（可读名降级、超长参数截断）；`tools/mutation_check_v083.py` 变异点 8→**9/9 改坏必红**。
- **验证**：MCP 专项 21/21；全量 **2392 passed / 3 skipped**（655 subtests）；真实外部 server E2E **29/29**。
- `.gitignore` 补 `node_modules/`、`_mcp_warm/`（npm 预热缓存 33MB，防止误入库）。

## v0.84.0 — 2026-11-30 — 从零新建 docx/xlsx/pptx/pdf 四类办公文档

补齐办公能力最后缺口：此前 `office_ops.py` 只能改已存在的文档（明确「不能新建」），本版新增 `app/document_creator.py` 支持从零创建四类文件。

- **四个新动作**：`create_docx`（标题+段落）、`create_xlsx`（工作表+表头+数据行）、`create_pptx`（封面+每页标题要点）、`create_pdf`（标题+段落，reportlab 内置 STSong-Light 宋体，中文正常显示）。
- **位置语义**：复用 `create_text_file` 的 location——`output`（小伴输出，默认）/ `desktop`（桌面），模型只能在这两处建。
- **安全**：全部高风险逐项确认（auto 不豁免）、独占创建防覆盖（同名文件已存在或确认后出现即拒）、内容上限+控制字符校验+PDF XML 转义；撤销 = 新建文件移入回收站（可捡回）；写入失败清理半成品 fail closed。
- **单一来源同步**：capabilities 工具表/_ACTION_META/引擎路由、actions.ACTION_NAMES/UNDOABLE_ACTIONS、tool_routes file 域、prompts 标签/提示词、confirm_detail 确认预览、undo_prompt 托盘文案全部更新；spec 收 pptx 及传递依赖；requirements 补齐 python-docx/openpyxl/python-pptx 声明。
- **验证**：真库 API 实测（不靠 mock）；新测试 23 条；真机 E2E 25/25（真生成四格式+真读回+真回收站清理）；变异 8/8 改坏必红；全量回归 **2390 passed / 3 skipped**。工具数 103→107，动作 65→69。

## v0.83.0 — 2026-11-30 — MCP 客户端 + 工具动态挂载：外部能力即插即用

补 AI PC 差距报告里价值/工程都最大的一项。此前小伴 103 个工具全内置、每轮全塞给模型；MCP 让它能接飞书/GitHub/笔记/文件系统等外部 server 的工具，用多少挂多少。

- **官方 MCP SDK**：`mcp==1.26.0`（与本机 browser-use 配套，避免版本冲突），支持 stdio / streamable-http / sse 三种传输。真库端到端实测握手→工具发现→调用通过；第三方库不靠 mock 验证（项目铁律）。SDK 缺失时降级为不可用、不影响主程序启动。
- **app/mcp_client.py（核心，纯逻辑无 Qt 依赖）**：配置解析（server 名/传输/超时/command 注入严格校验，禁 shell 语义）、`mcp__{server}__{tool}` 命名空间与反查、外部 inputSchema 清洗（强制 object + additionalProperties=False）、SDK 同步桥（独立线程 `anyio.run` + join 超时，**绝不在 Qt 主线程跑 loop**）、超时/崩溃/未配置一律结构化降级不抛异常。
- **app/mcp_bridge.py（动态挂载）**：发现的外部工具注册成 `Capability`（risk=high、scope_kind=mcp、undoable=False），自动复用内置动作同一套确认闸门/审计/value_key 目标复核/熔断，不另起平行机制；`high_risk_names()` 并入注册表使 trust.py 也认；幂等注册/清理、默认全关、失败静默跳过（一个 server 挂了不影响其它工具）。
- **接线**：config 加 `mcp` 段（默认关）+ `_SECTION_KEYS`；ai_client 每轮发现并合并 MCP 工具（不参与内置领域裁剪）；prompts 标签（`mcp__fs__read_file`→「外部工具 fs.read_file」）+ 系统提示词 MCP 铁律；requirements + spec hiddenimports/collect_all 收 mcp 及传递依赖（防打包后静默失效）。
- **确认策略（大哥拍板）**：全部外部工具逐项确认、auto 档不豁免、不可撤销（不谎报能撤销）。配置入口先走 `config.example.json` 示例（设置页可视化留后续）。
- **验证**：新增 tests/test_mcp_client.py 18 条；真机 E2E `tools/e2e_v083_live.py` **11/11**（真 stdio server，非 mock）；变异 `tools/mutation_check_v083.py` **8/8 改坏必红**；全量 **2367 passed / 3 skipped**（655 subtests）。

## v0.82.0 — 2026-11-30 — 桌面操控补齐：全局窗口列表 + 键鼠原语（滚轮/拖拽/双击/右键）

补 AI PC 差距报告里的「桌面操控补齐」缺口。此前 `window_control` 只认前台窗口 + 四个内置应用，提示词一边让模型切微信一边又说"不能按任意标题激活"，自相矛盾；键鼠只有 `mouse_click`，长列表/表格/PDF 卡住只能让用户手动。

- **list_windows（只读）**：列举当前可见顶层窗口的标题/类名/进程/矩形（`app/system_actions.py`），过滤系统外壳/对话框/命令行/任务管理器/注册表/小伴自身，空标题/零尺寸跳过，限 40 条、标题 200 字。支持标题/进程名子串查询；探针可注入便于测试。修提示词矛盾：改为"先 list_windows 看真实窗口，再按精确标题操作"。
- **window_control 扩展**：target 除 `active`/四内置应用外，接受 list_windows 返回过的精确窗口标题——精确匹配 + 唯一命中 + 红区类名/进程过滤，绝不模糊匹配或猜标题；revalidate 复核 hwnd 实时标题仍与确认时一致（防确认后被替换）。
- **键鼠原语（4 个动作）**：`mouse_scroll`（格数 -10~10）、`mouse_drag`（起点+终点）、`mouse_double_click`、`mouse_right_click`，全部复用 mouse_click 的三段护栏（窗口四元指纹 + 几何基线 + 逐点红区 + 确认/复核/执行前再复核 + 截图留证），复用坐标点击档开关、高风险逐项确认、不提供撤销。右键只弹菜单不自动选。工具数 98→103（只读 37→38，动作 61→65）。
- **接线**：capabilities 工具 spec + `_ACTION_META` + `_UI_ACTIONS` + 权限闸、actions.ACTION_NAMES、ai_client 只读分支、prompts 中文标签/分流提示词、tool_routes 核心集+uia 域；数量断言与高风险快照同步。
- **验证**：新增 tests/test_desktop_control.py 26 条；变异必红脚本 tools/mutation_check_v082.py **8/8 改坏必红**；全量 **2348 passed / 3 skipped**。
- 打包：v0.82.0（build.ps1 4m43s），onedir 输出 dist/AI-Desktop-Pet/；快捷方式校验指向固定新目录（pywin32 库读取，非 COM）；config 继承上一版 5 个自定义键（api_key 空、trump-video/152/agnes/ctrl+alt+b/asr_engine=local/allow_mouse_click=True）；zip AI-Desktop-Pet-0.82.0-win64.zip 2286 条 testzip OK；PYZ 3701 模块含 system_actions/ui_actions/capabilities/brain.prompts/tool_routes；模型目录大小匹配。密钥扫描无泄露。真机 list_windows 枚举 6 个窗口（标题/进程/矩形正确，红区进程已过滤）。旧包归档 dist/AI-Desktop-Pet.old-20261130-003952。
- **收尾**：清理 69 个历史变异残留 `.bak-*`（走回收站可还原，git 无跟踪、无脚本引用）。

## v0.81.0 — 2026-11-29 — 本地文档内容全文检索（search_content）：按「里面写了什么」找文件

补 AI PC 差距报告的第一高频缺口——此前 `search_files` 只搜文件名/路径，"上个月那个报价方案在哪个文件里"只能猜文件名再盲翻。现在可以按正文关键词一步定位。

- **新索引 `doc_chunks` + `doc_fts`**：在 `app/file_index.py` 的元数据索引之外，新增文档正文表（`path + chunk_index + text`）与 FTS5 trigram 镜像（触发器同步），`doc_state` 记 size+mtime 指纹做增量。只索引已在元数据索引里（Desktop/Documents/Downloads）、且是文本/DOCX/PPTX/XLSX/PDF 的文件；图片、>20MB、加密/损坏文件跳过或记录错误不中断。
- **复用已验证的解析**：`document_reader.extract_full_text()` 复用 `read()` 的全部格式提取器（标准库 zipfile+ET 解 Office、PyMuPDF/pypdf 解 PDF、文本直读），一次取全文不按 offset 反复解析、不触发 OCR（批量索引不做图片 OCR）。切片 800 字/重叠 100，片段截取以命中词居中。
- **接线**：新增只读工具 `search_content`（query/extension/days/limit），`ai_client.run_readonly_tool` 分支先 `ensure_indexed` 再 `index_content` 再 `search_content`；首次调用建本机索引，结果与片段只在本机生成、不上传；返回路径+命中片段+索引统计，再配 `read_document` 读全文。提示词补「按内容定位用 search_content、按文件名找用 search_files」分流，中文标签「按内容找文档」，路由核心集纳入；工具数 97→98（只读 36→37，动作仍 61）。
- **验证**：新增 `tests/test_content_index.py` 18 条（索引/增量/删除清理/损坏文件不中断/超限跳过/图片不索引/FTS+LIKE 降级/片段居中/工具接线）；变异必红脚本 `tools/mutation_check_v081.py` **8/8 改坏必红**（选点避开双 fallback：FTS 回退 LIKE、超大文件还被 document_reader 2MB 上限兜底这两处都不选）；程序级真 DOCX 内容检索命中「违约金条款」。全量 **2322 passed / 3 skipped**（首轮一条真窗口偶发抖动，单跑与复跑全绿）。
- 打包：v0.81.0（build.ps1 5m12s），onedir 输出 dist/AI-Desktop-Pet/；快捷方式校验指向新目录、未改动（保留原图标）；config 继承上一版 5 个自定义键（api_key 空、trump-video/152/agnes/ctrl+alt+b/asr_engine=local/权限全在）；zip AI-Desktop-Pet-0.81.0-win64.zip 2286 条 testzip OK；PYZ 3701 模块含 file_index/document_reader/web_tools/system_volume/brain.prompts/tool_routes；模型目录大小匹配。密钥扫描无泄露。旧包归档 dist/AI-Desktop-Pet.old-20261130-000305。

## v0.80.0 — 2026-11-29 — 联网检索 web_search + 网页正文 fetch_page

补齐 AI PC 差距报告里的「信息检索断层」：查资料不用再拉起整个浏览器，也不用靠模型猜。

- **新引擎 `app/web_tools.py`**：`search(query)` 走 Bing 网页版免 Key 检索（bs4 解析标题/URL/摘要，偶发 0 字节内置重试），`fetch_page(url)` 抓网页正文（去脚本/样式/导航，截断到 max_chars）。只做只读 GET，网络失败结构化降级不谎报。
- **SSRF 拦截是底线**：禁内网/回环/链路本地/云元数据/CGNAT 地址，域名解析出的每个 IP 都必须公网，重定向链每跳重新校验；禁非 http(s)、禁 URL 带账号密码。按大哥拍板不受 web_domains 白名单约束，但内网拦截不省。
- **接线**：两个只读工具进 `prompts._READONLY_TOOLS` + `ai_client.run_readonly_tool` 分支 + `tool_routes` 核心集 + 中文标签；提示词补「查资料先 web_search、要细节再 fetch_page，别拉浏览器也别猜」。
- 工具数 95→97（只读 34→36，动作仍 61）；无新依赖（requests/bs4/lxml 均已在包内）。
- 验证：真网中英文检索各 10 条、真网抓 python.org 正文、SSRF 拦截 8 类地址全拦；全量 2304 passed/3 skipped、变异 8/8 改坏必红。

## v0.79.0 — 2026-11-29 — 精确音量 set_volume：真机暴露缺口后补齐

大哥真机用本地语音说「把音量调到 30%」，小伴如实回答音量工具只有上/下一格和静音、做不到精确值。按大哥拍板补上精确音量能力。

- **新引擎 `app/system_volume.py`**：pycaw 封装 Windows Core Audio 默认输出设备的 0–100 百分比读写（真机实测读 49 → 设 42 读回 42 → 还原 49）。pycaw 纯 Python、只依赖 comtypes/psutil（都已进包）；新增进 `requirements.txt` 与 spec `hiddenimports`（pycaw + comtypes，函数内延迟导入静态扫不到）。
- **接线 `set_volume` 动作全套**：`capabilities.py` 加 tool schema（level 0–100 整数）+ `_ACTION_META`（normal/system/可撤销）；`actions.py` 加 validate/revalidate/execute/verify/undo——执行前读旧值存 `undo_receipt`，执行后回读比对，撤销从 `value["result"]["backup"]` 恢复旧音量（缺凭据拒绝、绝不猜值）；`ACTION_NAMES` 单一来源同步。风险分级 normal（可批量免逐项确认），工具数 94→95、动作数 60→61。
- **提示词分流铁律**：说具体百分比用 `set_volume`，「大声点/小声点」用 `adjust_volume`；禁止反复按档假装设成某个百分比、禁止只口头建议手动拖。`prompts.py`/`audit_panel.py`/`undo_prompt.py` 同步中文标签与撤销文案（更新两处工具数/动作数判据，改判据不删判据）。
- **验证**：新增 `tests/test_set_volume.py` 15 条（纯逻辑 mock pycaw + 真机读写还原一条）；变异 `tools/mutation_check_v079.py` **7/7 改坏必红**；全量 **2291 passed, 3 skipped**。

## v0.78.0 — 2026-11-29 — 本地离线语音识别（SenseVoice）：整条语音链路不再依赖 API Key

大哥从 AI PC 能力版图报告中拍板「本地离线 ASR」方向。落地后唤醒词 / 声纹 / 录音 / 转写全部在本机完成，**断网可用、零 API 费用、与模型供应商无关**，云端 DeepSeek 转写保留为可选档。

- **新引擎 `app/local_asr.py`**：封装 sherpa-onnx `OfflineRecognizer.from_sense_voice`，模型 `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17`（int8 239MB + tokens 316KB，Apache-2.0，已进 `models/` 随包分发）。
  - 仿 `speaker.SpeakerVerifierService` 的单 daemon 线程复用：唯一 `SenseVoiceAsr` 常驻，239MB 模型只加载一次，任务进队列 + Future 回传，异常如实抛给调用方。
  - 纯逻辑：`wav_to_float16k`（int16 WAV→单声道 float32 16k，支持重采样/降混）、`clean_text`（剥 `<|ZH|>` 等 SenseVoice 标记）、`model_ready`（文件齐全判断）。
- **接线**：`system.asr_engine` 新增（`local`/`cloud`，默认 `local`，已进源码 `config.example.json`）；`voice.py` 新增 `LocalAsrWorker`，`_send_to_asr` 按引擎分流——本地档缺 Key 照常识别，云端档缺 Key 给可操作提示；设置→系统新增「语音转写引擎」下拉框。
- **验证**：新增 `tests/test_local_asr.py` 10 条（纯逻辑 + 真模型加载识别，不靠 mock）；`test_voice_provider.py` 补「本地档无需 Key」判据、云端档缺 Key 提示改走 config 指定。全量 **2275 passed, 3 skipped**。
- **模型不进 git**：SenseVoice 模型 229MB 按「可重建大文件」处理，`.gitignore` 排除该目录；`tools/download_asr_model.py`（仅标准库）按官方字节数校验、`.part` 原子替换、已存在则跳过；`build.ps1` 打包前自动调用，下载失败即中止，避免打出没模型的包。README/PACKAGING 说明手动补齐方式；模型缺失时集成测试自动 skip，全量测试不误红。
- **打包**：模型经 spec 的 `_tree("models", ...)` 自动进包；构建后核对包内模型、config 含 `asr_engine`、api_key 空、快捷方式指向固定目录。

## v0.77.0 — 2026-11-29 — 审查报告收口：7 个正确性/安全 Bug + 3 项优化 + README

大哥贴出深度代码审查报告，逐条实地核查后全部收口（不照单全收，部分条目修正分级）。

**一、7 个正确性/安全 Bug（全部属实，逐条修 + 回归测试）**
1. **历史预算 >24000 被截回**：`build_messages` 新增 `max_chars` 并透传，chat_panel 传档位解析后的 budget。
2. **CDP `--remote-allow-origins=*`**：移除该开关（客户端本就 `suppress_origin=True`），本机网页无法再跨站连 CDP。
3a. **IMAP 搜索注入面**：`_sanitize_search_keyword` 剥离引号/反斜杠/控制字符，清洗后为空退化为 ALL。
3b. **CalDAV 时区混合**：`create_event`/`_validate_create` 入口归一为本地 naive，修 `end<=start` 未捕获 TypeError 与幂等失效。
4a. **新装配置漂移**：`config.example.json` 同步到 DEFAULTS（去 max_steps:6、工作流上限 6/300 → 20/900、补齐 background/delegate/proactive/auto_mode 等）；`load()` 段归一化补 proactive。
4b. **提示词与契约矛盾**：`prompts.py` 删「window_control 可选任意窗口」错误说法，改为事实（只 active+4 内置应用），动作名实地核实。
5. **权限审计漏记**：`permission_audit.TOGGLE_LABELS`/`snapshot` 补 `allow_browser_skill`/`allow_delegate_cli`。
6. **测试卫生**：`test_action_evidence` mock `pywinauto.mouse.click`，单测不再真打屏 (10,20)。

**二、3 项优化**
- **声纹常驻复用**：`speaker.SpeakerVerifierService` 单 daemon 线程持有唯一 verifier，38MB ONNX 只加载一次（`SpeakerCheckWorker` 提交请求）。
- **语音 key 解绑**：点话筒不再硬拦 DeepSeek Key（本地唤醒/声纹/录音不依赖 Key），走到云端 ASR 才提示怎么配；TTS 仍优先免费 edge-tts。
- **上下文按需裁剪**：`brain.tool_routes.select_tools`——`system.enable_tool_routing` 默认关（全量工具面不变）；开后仅「单领域明确命中」才裁到核心+该域，模糊/多意图/未命中全量兜底；`transport` 加 `tools=` 参数透传，capabilities 独立鉴权不受影响。

**三、其他**
- README 从 v0.31/v0.27 纯大脑定位/1236 测试更新到 v0.77 当前定位/2266 测试；历史章节标注沿革。
- 测试新增 `tests/test_v077_fixes.py` 24 条；既有 mock 签名兼容 `**kwargs`。
- 全量 **2266 passed, 3 skipped**。

---

## v0.76.0 — 2026-11-29 — 记忆层三处优化：FTS 自愈 + 近似 key + provider 档位预算

大哥拍板三处记忆层优化，全部落地并测试覆盖。

**① FTS 索引自愈**
- `_init_fts` 不再只在表空（cnt==0）时回填——改成**按 message_id 差集回填**
  （`_backfill_fts`：messages 有、FTS 没有的 id 补上，幂等）。FTS 中途翻 False
  后重启能恢复（`_fts_ok` 每次启动从 False 重试，成功即 True）。
- `prune_messages` 补两件事：**FTS 删除同步**（剪掉的消息同步删 FTS，避免孤儿
  message_id 撑索引）+ **摘要覆盖检查**（若剪掉的消息里有未被摘要概括的，
  即 cutoff > until_id，摘要作废清空，让下次重新概括，不丢信息）。

**② get_fact 查不到 → 一字之差近似 key**
- 新增 `similar_fact_keys`：复用 v0.71 基建 `voice._pinyin_of`（lazy_pinyin 无声调）。
  候选与查询长度相同、恰好一个字符不同、且该字符拼音相同（中文同音错别字，
  如「称呼」vs「称户」）才命中；非中文原样返回，大小写记错（Name/name）也捕捉。
  拼音库缺失/任何异常返回空（锦上添花，绝不阻塞主流程）。
- `_recall_fact` 查不到时回复带 **「是否有相近记忆：称呼（可试试这几个 key）」**，
  模型如实转述，不替用户编值。

**③ history_char_budget 按 provider 档位**
- config agent 段新增 `history_char_budget_by_provider`（key=provider 名，value=字符数）。
- 新增 `brain.history.resolve_history_budget(config)`：优先取档位值，未配的 provider
  落回全局 `history_char_budget`（24000），非法值回默认。chat_panel 改用该函数。

**测试**：新增 `tests/test_v076_memory.py` 19 条（FTS 自愈 5 / 近似 key 9 / 档位 6，
其中一条验收「FTS 中途翻 False 后新消息重启能召回」用真实 SQLite FTS5）。
全量 **2242 passed, 3 skipped**。

---

## v0.75.1 — 2026-11-29 — 修复：delete_calendar_event 真机报错

v0.75.0 真机删除日程时报错：`查询日历「工作」的日程失败：ReportError at 'can't
expand without a date range', reason no reason`（删两条都报，带副作用未重放，如实
转述——行为正确）。

**根因**：`delete_event` 里 `target.search(event=True, expand=True)`，caldav 的
`expand=True` 必须带 `start`/`end`，否则直接抛 `can't expand without a date range`
（`caldav/search.py:172-173`）。删除按 url 精确定位，根本不需要展开。

**修复**：改 `target.search(event=True)`——不传 expand、不传日期范围。返回真实
资源对象（每个自带 `.url`），按 url 匹配后删「资源」而非「实例」，语义正确。

**测试**：新增 `test_search_not_called_with_expand_without_range`，断言 delete_event
调 search 不带 `expand`/`start`/`end` 参数（真机踩坑回归锁）。66/66 绿，全量
**2220 passed, 3 skipped**。

---

## v0.75.0 — 2026-11-29 — QQ 邮箱日历：删除日程 + 幂等去重 + hollow_promise 误伤收窄

v0.74.3 真机验收后，大哥贴出完整对话，暴露三件事（都已实地核查代码确认）：

**1. 没有删除日程的能力（真缺口）**
`qq_calendar.py` 全文零 `delete`/`remove`；工具面只有 `list_calendars` /
`list_calendar_events` / `create_calendar_event`。真机里出现两条「赶飞机」完全
重合，模型只能建议去 QQ 邮箱网页版手动删。

**2. `create_event` 无幂等保护（重复的根源）**
同标题同时段可以无限重复写。真机两条重合的「赶飞机」，其中一条是诊断时用真机
凭据真跑 `create_event` 验证写入侧造的（我的操作，不是程序 bug），大哥又在真机
里建了一条 → 两条完全重合。

**3. hollow_promise 误伤正常追问**
模型刚问过「放哪个日历：日历还是工作」，大哥答「放工作吧」，模型却回
「放工作吧我不太确定你的意思——想让我做什么？…我现在就去列一下…再建事件。
你确认一下是哪个。」这句是**正常的澄清追问**（带问号 + 显式请用户确认），
零工具调用是应当的（它在等用户回答），却被判成空转，追加了
`_HOLLOW_FALLBACK_TEXT`「我没有发起任何操作——上一轮只是口头承诺」。

**修复**：

- **新增 `delete_calendar_event` 动作**（`app/qq_calendar.py` 的 `delete_event`）：
  按 `event_url` 精确删除（CalDAV DELETE），**绝不按标题+时间猜 url**（会命中
  重复日程删错）；删除前先核对 url 是否真实存在，不存在就如实报错。高风险、
  逐项确认、auto 档不豁免；权限走新的 `allow_calendar_event_delete`（默认关，
  设置页新增「允许删除日历日程」开关）。
- **`create_event` 幂等**：写入前先查同日历内「同标题 + 同时段」（本地 naive
  比较，写入侧传本地、读回是 UTC aware）是否已存在，命中就返回 `duplicate=True`
  不重复写，并如实告知「已存在，没有重复新建」。
- **`list_events` 结果带上 `url`**：供删除精确定位。
- **hollow_promise 误伤收窄**：新增 `_defers_to_user()` 判据——文本带问号
  **且** 含显式请用户确认/决定/回复的短语（「你确认」「请告诉我」「还是说」
  等），才认作澄清句不算空转。放在「谎称已发起」之后（那是真谎言，优先拦）。

**测试**：`DeleteEventTests`/`FindExistingTests`/`CreateEventIdempotencyTests`/
`DeleteCapabilityTests`/`DeletePermissionGateTests`/`EventUrlInResultsTests` 共
~24 条 + `HollowV075ClarifyingRegressionTests` 3 条（真实空转语料仍 100% 命中）。
动作面 59 → 60，TOOLS 93 → 94。

---

## v0.74.3 — 2026-11-29 — 修复：日程时间显示差 8 小时

真机验收时发现的新问题（v0.74.2 已能把日历和日程都读出来）。

**现象**：模型告诉用户「打电话 2026-11-30 **08:00**–09:00」，但该日程在 QQ
邮箱网页版上实际是 **16:00**–17:00。差整整 8 小时。

**根因**：QQ 邮箱 CalDAV 返回的 VEVENT 时间是 **UTC**（`2026-11-30T08:00:00+00:00`）。
`_format_event` 直接 `start_dt.isoformat()` 就把带时区后缀的 UTC 时间原样交给
模型，模型当成本地时间念给用户。

**修复**：新增 `_to_local_iso()`，`_format_event` 的 `start` / `end` 改走它。
带 `tzinfo` 的时间统一 `.astimezone().replace(tzinfo=None)` 转成本地 naive
时间；**纯日期**（全天事件，如"好友生日"的 `2026-12-01`，没有时分时区）原样
返回字符串。

**写入侧不受影响**：`create_event` 收的是本地 naive 时间，caldav 库自己正确
带上时区——真机实测传本地 16:00，服务器回读 `08:00:00+00:00`，即本地 16:00，
写入本来就是对的，只有读取展示侧错。

**测试**：新增 `EventTimeLocalTests` 6 条（UTC 转换、非零时区偏移转换、
naive 不变、None、纯日期、`_format_event` 端到端），断言结果里不再出现
`+00:00` 时区后缀。41/41 绿。

---

## v0.74.2 — 2026-11-29 — 真机修复二：列出日历为空 + 日历名乱码

v0.74.1 修好 404 之后，真机（用户自己在 QQ 邮箱网页版手动新建了「工作」
日历分类，界面确认已建好）仍然报"没有任何日历分类"。用真实凭据跑一次只读
诊断脚本，把 QQ 邮箱 CalDAV 服务器的真实结构打出来，定位到**两个**根因。

- **根因①：日历集 URL 用错了**（真正的功能根因）。caldav 库
  `client.get_calendars(principal)` **不是**"列出日历"的那一层——它会从
  `principal.url` 重新探测 `calendar-home-set` 属性，而 QQ 邮箱**不返回**
  这个属性，于是库回退到 `/calendar/<邮箱>` 这一层，而这一层的
  `PROPFIND depth=1` **返回 0 个结果**（那是 principal 层，QQ 不在那里暴露
  日历）。真正的日历集在 `/calendar/`：同一层的 `PROPFIND depth=1` 返回
  8 个结果，其中 5 个是 `caldav:calendar`（日历 / 好友生日 / Tasks / 用户
  自建分类 / principal 自身）。
- **修复①**：`list_calendars` / `list_events` / `create_event` 三处统一改用
  `caldav.CalendarSet(client, url="https://dav.qq.com/calendar/")`，不再走
  `principal.get_calendars()`。新增 `_CALENDAR_SET_URL` 常量，模块说明里
  写清两层 URL 的区别（`/calendar/<邮箱>` 是 principal 层，`/calendar/` 才是
  日历集）。**连接 URL 仍然带邮箱**（那层决定 `principal()` 探测，v0.74.1
  的结论不变）；改的只是"去哪一层列日历"。
- **根因②：日历名乱码**。QQ 服务器把 UTF-8 编码的中文按 GBK 解释返回，
  自建分类「工作」的 `displayname` 读到的是 `'宸ヤ綔'`。
- **修复②**：新增 `_fix_mojibake()` —— 乱码字符串按 GBK 编码再按 UTF-8
  解码即可还原（`'宸ヤ綔'.encode('gbk').decode('utf-8') == '工作'`，本机
  已实证）。若文本不含中文、或不是这种双重编码的产物（正常中文 / 纯英文
  名字），encode 或 decode 会抛 `UnicodeError`，此时**原样保留**，不猜、
  不乱改。所有 `get_display_name()` 结果统一走 `_display_name()`，因此
  `list_calendars` 返回的名字、`_find_calendar` 的匹配、`list_events` 的
  日历标注三处同时生效。
- **数字**：测试 2174 → 2186（+12）。新增 `CalendarSetUrlTests`
  （断言 `_CALENDAR_SET_URL` 常量值、断言 `_get_calendars` 用
  `CalendarSet(url=...)` 而非 principal 路径、断言 `list_calendars` 修复
  乱码）、`FixMojibakeTests`（乱码还原 / 纯英文不变 / 正常中文不变 / 空值
  不变）、`DisplayNameTests`、`FindCalendarMojibakeTests`。
- **已知残留**（如实记录）：`_fix_mojibake` 依赖"QQ 服务器用 GBK 误解
  UTF-8"这个具体行为。如果 QQ 将来改成正确编码，`_fix_mojibake` 会因
  `UnicodeError` 走 except 分支原样返回，**不会造成损坏**，只是失去修复
  能力——退化方向是安全的。

## v0.74.1 — 2026-11-29 — 真机修复：QQ 邮箱日历 404

真机报 `NotFoundError at '404 Not Found'`，"连日历列表都读不到"。

- **根因**：`CALDAV_URL` 用的是根路径 `https://dav.qq.com/`。QQ 邮箱
  CalDAV 的"日历主页"挂在 `/calendar/<邮箱>` 这一层，**不是根路径**。
  证据链两条互相独立：① 社区实测教程（2026-09-13，微信公众号「叁笙早安」
  Mac/安卓日历同步文，命令探测序列 `/`→404、`/.well-known/caldav`→跳转、
  `/calendar/`→401、`/calendar/<邮箱>`→日历主页）；② 本机 WebFetch
  `https://dav.qq.com/` 复核，空响应体、404。
- **修复**：连接 URL 改为 `https://dav.qq.com/calendar/<邮箱>`（结尾不加
  斜杠）。邮箱里的 `@` 保持原样（社区实测 Mac 端直接填 `@` 成功；只有
  企业微信才需要 `%40`）。根路径 404 的具体机制也写清了：caldav 库
  `principal()` 会从连接 URL 探测 `current-user-principal`，根路径探测
  直接 `NotFoundError`。
- **测试**：新增 `ClientUrlTests` 2 条（断言连接 URL 带邮箱 + 禁止回归到
  根路径）。全量 2172 → 2174 全绿。
- **踩坑记录**：这两次修复的共同点——**caldav 库的官方文档和示例里
  没有一处写 QQ 邮箱的服务器路径**，`dav.qq.com` 只是"官方示例用这个
  域名"，路径细节必须靠社区实测 + 本机探测。这类协议集成不能只信文档。

## v0.74.0 — 2026-11-29 — QQ 邮箱日历集成：查看 + 新建日程（CalDAV）

邮件集成（v0.73.0）之后继续补企业集成缺口，这次是日历。选定 QQ 邮箱日历
（CalDAV 协议），认证复用邮箱那套授权码（腾讯官方说明：同一个授权码对
IMAP/SMTP/CalDAV 通用），用户不需要重新配置。

- **本项目首次引入非标准库第三方依赖**：`requirements.txt` 新增 `caldav>=2.0`。
  CalDAV 是 WebDAV + XML + iCalendar 的组合协议，没有 Python 标准库支持；
  调研阶段确认这个库维护活跃、实现 RFC4791 标准，官方示例本身就用 QQ 邮箱
  `dav.qq.com` 作连接示例，自己手写协议细节的风险明显更高，所以选择引入
  依赖而不是重新发明。真实开源项目（深度操作系统的日历应用）对接 QQ 邮箱
  CalDAV 的公开修复记录提供了很有价值的参考：QQ 邮箱默认的"聚合日历"在
  **服务端层面就是只读的**，不是客户端权限问题；删除操作协议层表现反常
  （有时返回错误码但实际已成功）。
- **新模块 `app/qq_calendar.py`**：`is_configured`/`list_calendars`/
  `list_events`/`create_event` 四个核心函数 + 独立的 `validate/revalidate/
  execute/verify` 四件套引擎（CalDAV 是普通网络请求，不需要管理员提权，
  不借用 `maintenance.py` 的提权框架，跟 `send_mail` 走同样的自成引擎思路）。
- **只读两件**（走 `run_readonly_tool`，权限总闸 `allow_qq_calendar` 默认关）：
  - `list_calendars()`：列出账号下所有日历的名字，供 `create_event` 指定
    目标日历用。
  - `list_calendar_events(days_ahead, calendar_name)`：查未来 N 天的日程，
    不指定日历则合并查询所有日历。
- **写一件**（`create_calendar_event`，走 `capabilities` 四件套，`"high"`
  风险、独立权限 `allow_calendar_event`，默认关）：**不做任何预先的权限
  探测**——`caldav` 库本身没有 WebDAV ACL 支持，没有现成的"问一下这个日历
  能不能写"的调用；设计选择是直接尝试写入，服务器拒绝就如实转述原始错误，
  并提示用户去 QQ 邮箱网页版自己新建一个独立的可写日历分类，不代替创建、
  不猜测重试其他日历。`calendar_name` 必须是 `list_calendars` 返回过的真实
  名字，不接受调用方凭空指定。
- **已知的真机不确定性**（如实记录，不是偷懒）：`caldav` 库在"写入被拒绝"
  时具体抛出哪个异常类型，调研阶段没能从公开资料和库源码确认（文档站对
  外部抓取不友好，云端沙箱也无法安装这个库验证）。代码采用保守策略——捕获
  所有异常的通用基类，再检查异常文本里是否包含"403"/"Forbidden"特征来
  判断是否为权限拒绝；这个识别逻辑的准确性需要真机连接 QQ 邮箱 CalDAV
  服务器之后才能真正验证。
- **设置面板**：两个新勾选开关（查看日历/新建日程），复用已有的"配置 QQ
  邮箱…"对话框——日历和邮箱共用同一套地址 + 授权码，不新增凭据输入界面。
- **接触点**：`ai_client.py`（只读分发 2 处）、`capabilities.py`（工具
  schema、风险等级、权限字段 3 处、`_CALENDAR_ACTIONS`、`value_key`、
  import）、`actions.py`（`ACTION_NAMES`）、`permission_audit.py`
  （`TOGGLE_LABELS` + `snapshot()` 2 处）、`settings_panel.py`（勾选开关 +
  加载/保存）、`config.py`/`config.example.json`（默认值）、
  `brain/prompts.py`（工具 schema 2 个 + 标签 3 个 + 行为指引）。
- **数字**：59 动作（+1 `create_calendar_event`）、34 只读工具（+2
  `list_calendars`/`list_calendar_events`）、93 工具总数；高风险动作 47
  （+1）。穷尽搜索确认 `UNLOCKED | ALWAYS_ON == ACTION_NAMES` 无交集无
  遗漏；`_ACTION_META` 里 `risk=="high"` 的真实数量与 `_HIGH_RISK_SNAPSHOT`
  快照逐一核对一致。
- **测试**：新增 `tests/test_v074_qq_calendar.py`，覆盖不依赖 caldav 库
  本身的纯函数（参数校验、权限闸、保守的权限错误文本识别）；真机连接
  CalDAV 服务器的端到端行为（含 caldav 库真实异常类型）不在覆盖范围内，
  需要用户本机验证，这是本次调研阶段就已经如实说明的已知限制。
- **打包收录**：`caldav` 在 `qq_calendar._connect_caldav` 内延迟导入，
  PyInstaller 静态扫描扫不到（v0.71.0 pypinyin 同款坑），`packaging/
  AI-Desktop-Pet.spec` 的 `hiddenimports` 显式收录 + 加入 `collect_all`
  循环，确保 caldav 及其传递依赖（niquests/icalendar/urllib3-future/
  dnspython 等）全部进包；否则打包后日历功能静默失效。

## v0.73.0 — 2026-11-29 — QQ 邮箱集成：查看 + 发送邮件

对照市面 AI 电脑产品做功能缺口分析时发现企业邮件/日历集成是明确的真实空白。
选定 QQ 邮箱（IMAP/SMTP + 授权码，标准库零新增依赖，不是 Outlook/Graph API）。

- **新模块 `app/qq_mail.py`**：`imaplib`/`smtplib`/`email` 均为标准库。认证用
  QQ 邮箱网页设置生成的授权码（不是 QQ 密码），复用现有 `config.provider_key`/
  `save_provider_key`（provider 名 `"qq_mail"`，DPAPI 加密落盘，不新造存储逻辑）。
  中文主题/发件人走 RFC2047（`email.header.decode_header`）解析，不是 UTF-7。
- **只读两件**（走 `run_readonly_tool`，权限总闸 `allow_qq_mail` 默认关）：
  - `list_mails(limit, keyword)`：收件箱最新 N 封摘要，关键词走 IMAP 服务端
    `SEARCH TEXT`（不拉全量邮件到本地再筛）。FLAGS 和 HEADER 拆成两次独立
    `fetch` 调用——组合响应里谁在前谁在后是服务器实现相关的，不猜顺序。
  - `read_mail(uid)`：读正文，纯文本优先，HTML 邮件剥标签取文字（不引入 bs4）。
    正文原样返回，不做敏感信息过滤——密码/验证码类内容不复述的规则在
    `prompts.py` 行为指引里，不在这层做。
- **写一件**（`send_mail`，走 `capabilities` 四件套，`"high"` 风险、不可撤销、
  独立权限 `allow_send_mail`，默认关）：确认框完整展示收件人 + 主题 + 正文，不
  是「确定要发邮件吗」这种空泛问法；收件人格式校验防邮件头注入（拒绝地址里
  带 `\n`/`\r`）。**不需要管理员提权**——SMTP 是普通网络请求，`qq_mail.py`
  自带 `validate/revalidate/execute/verify` 四件套作为独立引擎（新增
  `_MAIL_ACTIONS` 路由集合），不借用 `maintenance.py` 的提权框架。
- **设置面板**：新增「配置 QQ 邮箱…」按钮弹出专门对话框（仿 API Key 的
  `KeyDialog` 模式，扩展成地址 + 授权码两个字段，授权码遮罩输入），两个勾选
  开关（查看 / 发送）；状态显示当前已配置的邮箱地址（不回显授权码本身）。
- **接触点**（12 处）：`ai_client.py`（只读分发 2 处）、`capabilities.py`
  （工具 schema、风险等级、权限字段 3 处、`_MAIL_ACTIONS`、`value_key`）、
  `actions.py`（`ACTION_NAMES`）、`permission_audit.py`（`TOGGLE_LABELS` +
  `snapshot()` 2 处）、`settings_panel.py`（新对话框类 + 加载/保存/状态刷新）、
  `config.py`/`config.example.json`（默认值）、`brain/prompts.py`（工具 schema
  2 个 + 标签 3 个 + 行为指引）。
- **数字**：58 动作（+1 `send_mail`）、32 只读工具（+2 `list_mails`/
  `read_mail`）、90 工具总数；高风险动作 46（+1）。穷尽搜索确认
  `UNLOCKED | ALWAYS_ON == ACTION_NAMES` 无交集无遗漏；`_ACTION_META` 里
  `risk=="high"` 的真实数量与 `_HIGH_RISK_SNAPSHOT` 快照逐一核对一致。
- **已知限制/未验证**：云端沙箱无法连接真实 IMAP/SMTP 服务器，`imaplib.fetch`
  的组合响应解析已按公开资料修正为拆分双次调用，但真机连接 QQ 邮箱服务器的
  端到端行为（真实授权码登录、真实邮件列表/正文解析、真实发信）**需要用户本机
  验证**。新增 `tests/test_v073_qq_mail.py` 覆盖纯逻辑函数（RFC2047 解析、
  收件人校验/邮件头注入拦截、HTML 剥标签、权限闸），但不能替代真机验证。
- **记忆排序确定性修复**（本版回归暴露的预存 flaky）：`format_facts` 走
  `ORDER BY updated_at DESC` 无 tiebreak，极短循环连插多条事实时 `time.time()`
  碰撞导致排序不稳，「最新一条优先完整展示」不保证（`test_memory.py` 在全量
  负载下偶发红、隔离必绿）。`get_facts`/`fact_rows` 补 `, rowid DESC` 确定性
  tiebreak（facts 是带 rowid 普通表），同时间戳按后插入者优先，与「最新优先」
  语义一致；正常跨对话写入不受影响。

## v0.72.0 — 2026-11-29 — 对话页美化：聊天内容 markdown 渲染

响应大哥反馈「对话那页聊天内容格式有点乱」。根因：模型输出是 markdown（**加粗**/
## 标题/- 列表/```代码块```/> 引用），此前 `append` 只做 HTML 转义 + 换行，markdown
符号全部裸露（`## 系统状态检查结果`、`- **磁盘**：` 这种原样显示），看着乱。

- **核心机制**：`chat_panel.append` 的 assistant 分支改用 Qt 原生
  `QTextDocument.setMarkdown` 渲染成富文本（标题/加粗/斜体/列表/代码块/引用/链接/
  分隔线），不再裸符号；user 消息保持纯文本（用户输入无格式）；**渲染失败回退纯
  文本，绝不因此丢内容**。新增 `_render_markdown` 静态方法（setMarkdown → HTML，
  剥 html/body 壳）。**无新依赖**（PySide6 内置）。
- **流式块**：流式打字是纯文本（打字机效果），`_finalize_stream` 时把流式块重渲染
  为 markdown 富文本（`_stream_block_start` 记录块起点，结束后整块替换）——否则
  流式输出照样裸符号。
- **样式美化**：QTextBrowser 默认文字色 #222 + 细滚动条（8px 圆角、hover 变色、
  隐藏上下箭头）。Qt 富文本 CSS 是子集，代码块背景色等复杂样式不支持，结构渲染
  为主、适度美化。
- **数字**：无工具/动作变化（纯 UI 渲染层）；新增 `tests/test_v072_markdown_render.py`
  8 条（标题/加粗/列表/代码块/行内码/链接/引用/空值/长混排不丢内容）；
  全量 2116 passed（另 1 条 `test_observation` 探针环境 flaky：桌宠窗口开着被枚举
  到红区，与本次无关，已确证）。
- **验证**：离屏渲染 before/after 对比——旧版 `##`/`**`/`-`/`>`/```/`[链接](url)`
  全裸露，新版干净清晰。效果最终需真机确认。

## v0.71.0 — 2026-11-29 — 语音 ASR 纠错 L2：拼音编辑距离兜底（pypinyin）

响应真机「识别准确度有待提高」反馈。语音误听里有一类超出既有机制：L1 文/玩
同音字表是**硬编码**的（只覆盖「小臭文AI→小臭玩AI」这类），而「维信→微信」
这类同音不同字不在表里，L1 走不通就漏纠错。这次加 L2 拼音编辑距离兜底。

- **核心机制**：`correct_asr_app_names` 改造成两层递进——**L1 文/玩同音字精确替换**
  （原机制，继续优先，命中就不再跑 L2）；**L1 没找到任何替换才跑 L2**：按每个
  候选名的真实字数在整句上开同长度滑动窗口，逐窗口算**拼音编辑距离**（新增
  `_edit_distance_le` 动态规划早停），≤1 即候选。新增 `_pinyin_of`（中文转无声调
  拼音，**纯离线**不依赖网络/模型，失败返回 None 不中断主流程）、
  `_pinyin_fuzzy_spans`（滑动窗口 + 候选分级）、`_apply_pinyin_fallback`（落地替换）。
- **安全边界**（宁可不动也不猜错）：唯一候选才替换；**2 字词收紧到编辑距离 0**
  （「微信」这类短名信息量低、近似误配概率高，不放宽）；同一位置多个候选判
  **「有歧义」保持原文不猜**，不自动挑一个（留给模型对话里反问用户确认）；
  只在有打开/启动/派单等明确意图时纠错；重命名/引用/**引号内**文字跳过；跨非
  中文/标点边界的滑动窗口跳过；候选仍只来自本机只读的开始菜单/桌面快捷方式
  扫描（60 秒缓存），不猜测路径、不访问目标 Agent 配置。
- **数字**：无工具/动作变化（纯 ASR 文本纠错层）；新增 `AsrPinyinFallbackTests`
  10 条（patch 固定拼音映射，只测「编辑距离判定 + 候选分级」，真实读音交给
  pypinyin 库本身）；全量 **2109 passed / 3 skipped / 624 subtests**。
- **依赖**：`requirements.txt` 新增 `pypinyin>=0.49`；**spec hiddenimports 加
  `"pypinyin"`**——`_pinyin_of` 内延迟导入，静态扫描扫不到，不显式收录会静默
  失效（send2trash/psutil 同类坑）。

## v0.70.0 — 2026-11-29 — 长期记忆知情化：超预算「仅列主题」+ recall_fact 精确查回

响应真机反馈「记忆多了有些内容看不到完整内容」——此前 `format_facts` 超出预算时
**静默丢弃**（「其余记忆已省略」），用户不知道某条记忆还存着，也不知道它没被展开。
这次改成用户知情：超预算的条目**只列主题（key）**，需要哪条可精确查回完整内容。

- **核心机制**：`format_facts` 预算 **1200→2400**（对现在的模型上下文窗口偏紧，积累
  二三十条事实就会把早期内容挤出可见范围）；超预算不再整条丢弃，改为在末尾列
  「以下记忆内容较多，仅列主题，需要哪条请直接问我『之前说的 XX 是什么』」+
  主题 key 清单（最多 30 个）。新增只读工具 **`recall_fact(key)`** 按 key 精确查回
  单条完整内容（`get_fact` 精确匹配、不做模糊、查不到**如实说没有**不替用户编）。
- **条数知情**：`set_fact` 返回当前总条数；**≥80 条时保存会提醒**「较早的记忆在
  对话里可能只显示主题，需要时可以直接问我」——越往后存的记忆越容易因注入预算
  不够被挤到「仅列主题」，用户应该知道这件事正在发生，而不是某天突然发现某条
  记忆「好像看不到完整内容了」。
- **数字**：工具面 86→**87**（57 动作 + 30 只读）；只读工具 29→30。
- **接触点**：memory（set_fact 返回条数 / 新增 get_fact / format_facts 只列主题）、
  ai_client（_remember_fact 条数提醒 / 新增 _recall_fact / 接线 recall_fact 只读无
  side_effect）、brain/prompts（recall_fact 只读 schema + 标签「查询长期记忆」+
  「长期记忆超预算查询铁律」）。
- **验证**：新增测试 `test_memory` +4、`test_agent` +5、`test_brain_only_cut` /
  `test_maintenance_health` 工具面 86→87；全量 **2099 passed / 3 skipped / 624
  subtests**（0 失败）。纯只读+记忆注入改动，无新动作/权限/风险等级接触点同步。
- **提示词强化并入**：v0.69.0 真机反馈「清空回收站」被历史项目名「星空回收站」带偏
  产生歧义反问（未误执行、安全正确、体验不好）——SYSTEM_PROMPT 新增「清空回收站
  意图识别铁律」：回收站在此类表达里优先按系统功能词理解、直接走 empty_recycle_bin，
  只有上下文明确在讨论具体项目才确认，且确认要直给判断依据。配套
  `IntentGuidanceTests` 断言关键短语存在。**该效果只能真机对话验证，单元测试只能保证
  文案存在，提示词工程的固有局限。**

## v0.69.0 — 2026-11-29 — 系统级助手 阶段 3：清空回收站（原生 Shell API 提权动作）

之前「清空回收站」只能给手动步骤（右键回收站图标），这次做成真正可执行的
高风险提权动作——响应真实用户反馈「清空回收站」。

- **核心机制**：新增提权任务类别 `elevation.NATIVE_CALL_JOBS`（原生 Shell API 调用，
  与既有 `ELEVATED_JOBS` 命令行任务、`FILE_WRITE_JOBS` 文件写入任务并列），用
  `SHEmptyRecycleBin` 清空所有驱动器回收站。**执行前后各查一次 `SHQueryRecycleBin`**：
  确认框文案带具体数字（「当前有 N 个项目，约 M MB」，不是空泛的「确定要清空吗」）；
  执行后**以回读项目数是否为 0 作为唯一成功判据**，不是凭 API 调用没报错就断言成功。
- **安全铁律**：高风险档、**不接入可撤销集合**——这是真实不可逆操作（没有「回收站的
  回收站」），不该假装能撤销；默认关闭，需用户在设置面板显式开启「允许清空回收站」；
  auto 档不豁免；确认框/管理员授权窗口（UAC）流程照旧。
- **数字**：高风险 44→45、动作 56→57、工具（`ai_client.TOOLS` 模型可见完整工具面）
  85→86（57 动作 + 29 只读）。
- **接触点**：elevation（核心 API + 任务注册）、maintenance（四件套）、capabilities
  （schema/风险等级/权限闸）、actions、permission_audit、settings_panel、
  config/config.example、brain/prompts（标签 + 两处「观察循环铁律」举例列表）、
  maintenance_health（验收指引）+ 测试。
- **验证**：新增 `tests/test_v069_recycle_bin.py`（查询失败降级、执行后回读核对核心不变量、
  四件套、权限闸、不可撤销校验）+ `tools/mutation_check_v069.py` **9 点全红全绿**（E1 执行后
  回读核对、E3 确认框带数字、E4 未确认成功必须抛、E5 verify 独立回读、E6 权限闸默认关闭、
  E7 高风险档、E8 不接入可撤销集合、E9 NATIVE_CALL_JOBS 注册、E11 查询失败如实降级）；
  全量 **2089 passed / 3 skipped / 624 subtests**；**真机三项全过**（确认框「当前回收站里
  有 641 个项目，约 3704.5 MB」、管理员权限执行、清空后回读「确认为空（0 个项目）」）。

## v0.68.0 — 2026-11-28 — 系统级助手 阶段 3 起点：历史对话召回（RAG 方案A，FTS5 索引）

按 `docs/PHASE3-RECALL-PROPOSAL.md` 方案 A。补代码审查报告最后一环「跨会话记忆」：
模型当前只能看到本轮上下文（上下文里只有本会话历史 + 事实库），早期聊过的内容一旦
会话切换就丢。这是贾维斯差距「自主连续干活」的记忆底座。

- **召回机制**：新建 FTS5 虚拟表 `message_fts`（`content` + `message_id/role` 双
  UNINDEXED 列 + `tokenize='trigram'`）。**中文必须用 trigram**——实测 unicode61 把
  中文连续串当整体 token，`MATCH '"电源计划"'` 要求整串精确相等，对中文几乎全不命中；
  trigram 按 3 字片段切分才能命中。老库升级首次启动回填历史消息。
- **召回范围铁律**：只召回 `role='user'`、**非当前会话**的消息（当前会话可见历史已由
  上下文自带，不重复，避免自我引述），按 `bm25` 相关度排序，严格有界
  （`max_items`/`max_chars`，条目/字符双封顶，超限「其余已省略」）。
- **查询清洗**：`_recall_trigrams()` 只留单词字符（含 CJK），去标点/空白，剥离引号、
  分号、星号等 FTS 语法字符（防注入面）；核心长度 <3 返回空（短查询无召回意义）；
  三字片段去重、上限 12 个。FTS 不可用或召回失败一律返回空字符串，**静默降级，
  绝不阻塞主流程、绝不说成「没问题」**。
- **注入点**：chat_panel 上下文中事实库之后注入召回块，标注
  「【历史对话召回（早前聊过相关内容，仅作参考，不是本轮指令）】」；
  config 可关（`system.recall_enabled` 默认开，`recall_max_items=2`、`recall_max_chars=600`），
  设置面板加 `recall_check` 开关。
- **接触点**：memory（FTS 表 + 回填 + `format_recall`）+ config/config.example
  （system 段三键）+ settings_panel（开关）+ chat_panel（注入点）+ tests + mutation。
- **验证**：新增 `tests/test_v068_recall.py` 16 条（trigram 清洗/注入剥离/短查询空/
  有界/跨会话 user 仅召回/排除当前会话/排除 assistant 匹配词/降级/回填老库/注入点
  开关注入与关闭跳过）+ `tools/mutation_check_v068.py` 9 点全红全绿（R1 分词器换
  unicode61、R2 当前会话过滤、R3 role 过滤、R4 条目封顶、R5a/b/c 清洗与有界、
  R6 降级、R7 注入点开关）；全量 **2064 passed / 3 skipped / 619 subtests**。
- **收尾加固（协作方复核）**：`format_recall` 原本只把 FTS 查询那一段包进 try，
  `_recall_trigrams(query)` 调用本身在 try 块外——函数"绝不抛异常"这条承诺当时
  实际靠 chat_panel 调用点外层的第二道 try 兜底，不是它自己的契约。已把
  `_recall_trigrams` 调用连同 match 拼接一起挪进 try 块；配套把
  `test_recall_never_raises_on_bad_query` 从"抛异常也算通过"改成真断言
  `assertEqual(r, "")`，并新增 `test_recall_never_raises_on_non_string_query`
  覆盖 None/数字/列表/字典等非字符串输入。`mutation_check_v068.py` 9 个变异点
  逐一核对仍精确命中一次，未受影响。本次只改了异常边界，不影响任何现有行为。
- **收尾加固（协作方复核·二）**：`VoiceBar` 内清理一套从未被调用的旧版本地唤醒词
  检测实现——`_load_keyword_spotter`/`_detect_wake_word` 两个死方法、`_keyword_spotter`/
  `_keyword_stream`/`_numpy` 三个永远停在 `None` 的死字段、以及 `_expire_wake_command`
  里依赖这些死字段的分支（删除前全项目搜索确认除定义处外零调用/零引用）。真正在跑
  的唤醒词检测走独立 `KwsWorker` 线程类（v0.11 起接入主流程），不受影响。配套
  `tests/test_voice_provider.py` 去掉对已删方法的多余 mock，改注释说明唤醒词加载走
  setUp 已 patch 的 `_FakeKwsWorker`；`docs/ROADMAP.md` 补「权威来源提示」（版本演进
  以 CHANGELOG 为准）+ 修正 Phase 3 验收口径（离线唤醒 v0.11 起、记忆 RAG v0.68.0
  均完成）。本次只清理死代码与对齐文档，不影响任何现有行为。
- **收尾加固（协作方复核·三）· 语音体验两处改善**（针对用户反馈）：
  - **声纹通过门槛暴露到设置面板**：`settings_panel.py` 新增 `QDoubleSpinBox`
    （0.20~0.90，默认 0.50，步长 0.05）绑定早已存在但无 UI 入口的
    `voiceprint_threshold` 配置项（config 默认值一直在）。背景：用户反馈「声纹识别
    困难、被拒绝为主」，根因是注册只录一次约 3 秒生成单一声纹向量、样本量小泛化差；
    阈值滑块是最小风险的即时缓解，tooltip 说明「调低更容易通过但会降低辨别陌生人的
    能力」，拒绝提示本身带实际相似度分数供参考。**根本修复（多段录音注册取平均/
    多向量比对）已记为后续待排期项，本次未做。**
  - **一句话结束的静音判定窗口 700ms→1000ms**：`voice.py` 新增命名常量
    `_UTTERANCE_SILENCE_FRAMES = 50`（原硬编码 35 帧魔法数字）替换判断。背景：用户
    反馈「语音识别失误多」，说话中间自然停顿（想词/换气）易被 700ms 固定窗口提前
    切断、后半句没送 ASR。代价：说完话到开始识别等待约 +300ms，是有意识取舍，代码
    注释已写明。确认全项目无测试硬编码依赖 700ms/35 帧，调整不破坏现有测试。
  - 本次两处均为体验取舍/UI 暴露，非纯 bug 修复；真机语音实测（比较调整前后误切率
    与感知延迟、评估 1000ms 是否合适）待有条件时补做。



按 `docs/PHASE2-PACKAGE9-PROPOSAL.md`。补代码审查报告「故障排查」缺口「SFC/DISM」的 DISM 半边。

- **范围决策：只做 `/ScanHealth`，不做 `/RestoreHealth`**。和 v0.59 SFC 只做 `/verifyonly`
  拒绝 `/scannow` 同一理由——`/RestoreHealth` 改写 WinSxS 组件存储、不可逆、耗时十余分钟、
  可能因找不到修复源失败，属报告自己划的红区（写系统目录）。用户需要修复时只对扫描结果
  给手动步骤指引，小伴不代做。两者互补：SFC 查受保护系统文件、DISM 查组件存储。
- **新增提权动作 `dism_scan`（DISM 组件存储扫描）**：零参数提权任务
  `dism /Online /Cleanup-Image /ScanHealth`，命令写死、shell=False，模型/调用方传不进参数，
  **不存在升级成 RestoreHealth 的路径**。真机实测 DISM 命令存在但直接跑返回 740「需提升权限」，
  故走提权通道弹 UAC。执行后把原始输出完整转述，**和 SFC 一样不解读退出码**（跨版本语义
  不一致，猜错比不猜糟）。高风险档（auto 不豁免）+ 新开关 `allow_dism_scan` 默认关 + 逐项确认。
- **接触点**：elevation（零参数白名单 + 动作集 + 600s 超时覆盖）+ maintenance（四件套 +
  四表注册）+ capabilities（spec/风险档/权限闸/审计/ACTION_NAMES）+ prompts（标签/行为指引，
  明确「绝不执行 /RestoreHealth」）+ config/config.example/settings_panel/permission_audit
  （开关 + 审计）+ maintenance_health（集合 + acceptance_note）+ tests + mutation。
- **验证**：新增 `tests/test_v066_dism.py` 20 条（命令写死绝不 RestoreHealth/忽略参数/
  任务名映射/转述输出/不解读退出码/权限闸/提示词红线）+ `tools/mutation_check_v066.py`
  6 点全红全绿（换成 RestoreHealth/任务名错映射/风险档/权限闸/擅自判定成功/提示词红线）；
  全量 **2019 passed / 3 skipped / 604 subtests**。
  UAC 真机需管理员授权弹窗，沙箱内无法自动点，待大哥在场补验。

## v0.65.0 — 2026-11-28 — 系统级助手 阶段 2 第八包：蓝屏/转储分析（纯只读诊断）

按 `docs/PHASE2-PACKAGE8-PROPOSAL.md`。补代码审查报告第五节「故障排查」缺口 + P1 第 6 条。

- **新增只读工具 `analyze_blue_screen`（分析蓝屏记录）**：纯只读、无提权、无副作用、无确认，
  两路数据：①转储文件清单（`C:\Windows\Minidump\*.dmp` + `MEMORY.DMP` 的名字/大小/修改时间，
  **只列元数据不读 .dmp 内容**——那是 WinDbg + 符号表的专业活）；②System 日志的
  BugCheck(1001)/意外关机(6008) 事件摘要，从事件 XML 里取 bugcheck 码 + 四个参数，
  **原样带回、不翻译含义、不猜根因**。隐私精简：不取 Computer 名/用户路径。
  分项独立降级：转储目录或事件日志读不到各自标 unavailable，**空列表 ≠ 没蓝过屏**
  （日志可能被清/轮转），如实说明。
- **六接触点**：environment（XML 解析纯函数 + 转储清单 + EvtQuery 事件读取 + 注入点）+
  prompts（schema/标签/SYSTEM_PROMPT 指引）+ ai_client（只读分派）+ 两个计数测试。
  **纯只读工具不碰 capabilities/elevation/maintenance/config/settings_panel**（无新权限键）。
- **顺带修**：事件句柄用 `query.close()`（PyHANDLE 的正确关法；v0.60 boot_time_report 里的
  `win32evtlog.EvtClose` 其实不存在，被 try/except 吞了——本包没沿用这个错法）。
- **验证**：新增 `tests/test_v065_blue_screen.py` 17 条（XML 解析中英文结构/码与参数原样
  带回/隐私字段/转储清单/两源独立降级/空数据非 unavailable/分派拒绝参数/工具面）；
  `tools/mutation_check_v065.py` 8 点全红全绿（码与参数写死/时间丢弃/两源降级/失败掩盖/
  MEMORY.DMP 误报/提示词不猜根因/标签）；全量 **1999 passed / 3 skipped / 600 subtests**；
  真机干净机器报告正确（转储目录可读但空、无蓝屏事件、无伪造错误）。

## v0.64.0 — 2026-11-28 — 系统级助手 阶段 2 第七包：Windows 服务管理（只读状态 + 白名单重启）

按 `docs/PHASE2-PACKAGE7-PROPOSAL.md`。补代码审查报告第五节「系统优化」缺口第二项+P1 第 5 条。
范围刻意收窄：只做只读查状态 + 白名单重启——改启动类型/依赖/停用服务是报告自己划的红区，不做。

- **新增只读工具 `get_service_status`（查看服务状态）**：普通权限、无提权无确认，
  用 WMI `Win32_Service` 查一个服务的状态（Running/Stopped/Start Pending…）+ 启动方式。
  **不用 sc.exe**——真机实测 sc.exe 被沙箱程序黑名单拦（WinError 5），WMI 通道放行且可真机验证；
  服务名走字符白名单 + WQL 单引号转义，查不到/失败如实标 available=False，绝不说成「服务正常」。
- **新增提权动作 `restart_service`（重启服务）**：**只认 4 个安全服务白名单**
  `dnscache`（DNS 缓存）/ `w32time`（时间）/ `dhcp` / `spooler`（打印后台）+ 系统核心服务
  黑名单（rpcss/lsass/winmgmt/eventlog/windefend/power 等），两层名单无交集。
  `elevation.PARAMETERIZED_JOBS` 走 `sc stop` + `sc start` 两步写死模板，参数双重校验
  （字符白名单 + 服务白名单 + 核心黑名单）。**模型/调用方传不进任意服务名或命令**。
  停止失败 / 启动失败如实区分告警——**启动失败会明确告知「服务可能停在停止状态、需人工处理」**，
  绝不伪装成完成；执行后只读 WMI 回读状态核对，不凭退出码嘴炮成功。
  高风险档（auto 不豁免）+ 新开关 `allow_restart_service` 默认关 + UAC + 逐项确认。
- **接触点**：environment（WMI 查询 + 字符白名单）+ maintenance（四件套 + 四表注册 +
  失败告警）+ elevation（参数化白名单 + 双重校验 + 动作集）+ capabilities（spec/风险档/
  权限闸/审计）+ prompts（schema/标签/行为指引）+ ai_client（只读分派）+ config/
  config.example/settings_panel/permission_audit（开关 + 审计）+ actions.ACTION_NAMES +
  maintenance_health（集合 + acceptance_note 回读指引）。
- **验证**：新增 `tests/test_v064_service.py` 29 条（字符白名单/WMI 字段/找不到降级/WQL
  转义/核心黑名单/服务白名单/命令模板/停止启动失败告警/回读核对/权限闸/提示词）；
  `tools/mutation_check_v064.py` 7 点全红全绿（风险档/服务白名单/命令模板/启动失败告警/
  回读核对/权限闸/字符白名单——黑名单是白名单的纵深冗余层、删它不破安全不变量，故不作变异点，
  另加两名单无交集测试防配置漂移）；全量 **1982 passed / 3 skipped / 595 subtests**；
  真机只读查状态四项全对（Dnscache=Running / W32Time=Stopped / 找不到 / 非法名拒绝）。
  提权重启的 UAC 真机需管理员授权弹窗，沙箱内无法自动点，待大哥在场补验。

## v0.63.0 — 2026-11-28 — 系统级助手 阶段 2 第六包：电源计划管理（只读诊断 + 提权切换）

按 `docs/PHASE2-PACKAGE6-PROPOSAL.md`。补代码审查报告第五节「系统优化」缺口第一项。

- **新增只读工具 `get_power_plan_report`（查看当前电源计划）**：普通权限、无提权、无确认，
  读当前激活计划 + 全部可用计划 + 睡眠超时（AC/DC 分钟）。三项独立降级，查不到只标
  `unavailable`，绝不说成「没有计划 / 设置正常」。中英文输出都兼容——**真机核过中文
  Windows 的 `powercfg /list` 是「GUID 在前、名字在括号里、活动标记在行尾」格式**，
  按假数据的「名字 (GUID)」解析会整表漏掉，已按真机输出修正。
- **新增提权动作 `set_power_plan`（切换电源计划）**：只收三个语义关键词
  `balanced`/`high`/`power_saver`（+ 中文别名），本层映射成 Windows 内置三计划固定
  GUID；`elevation.PARAMETERIZED_JOBS` 走 `powercfg /setactive <GUID>`，validator 按
  GUID 精确白名单二次校验。**模型/调用方传不进任意 GUID、命令或参数结构**。执行后只读
  回读当前计划核对，不凭命令退出码嘴炮成功。真实系统副作用：高风险档（auto 不豁免、
  逐项确认）+ 新开关 `allow_set_power_plan` 默认关 + UAC 授权弹窗，用户可在设置页开启。
- **接触点**：environment（解析纯函数 + runner 注入）+ maintenance（四件套 + 四表注册）
  + elevation（参数化白名单 + GUID 校验 + ELEVATED_ACTIONS）+ capabilities（spec/风险档/
  权限闸/审计目标键）+ prompts（schema/标签/行为指引）+ ai_client（只读分派）+ config/
  config.example/settings_panel/permission_audit（权限开关三处 + 审计快照）+ actions.
  ACTION_NAMES + maintenance_health（体检动作集合 + acceptance_note 回读指引）。
- **验证**：新增 `tests/test_v063_power_plan.py` 33 条（解析中英文/逐项降级/GUID 白名单/
  关键词映射/回读核对诚实/权限闸/提示词）；`tools/mutation_check_v063.py` 8 点全红全绿
  （风险档/GUID 白名单/命令模板/关键词映射/回读核对/降级标记/权限闸/工具标签）；
  全量 **1953 passed / 3 skipped / 549 subtests**；真机只读报告三项全对。
  提权切换的 UAC 真机需要管理员授权弹窗，沙箱内无法自动点，待大哥在场补验。

## v0.62.0 — 2026-11-28 — 系统级助手 阶段 2 第五包：看屏幕通用流程串成一个动作（click_text_in_window）

按 `docs/PHASE2-PACKAGE5-PROPOSAL.md`。把"截图→找字→点→再截图核对"从模型自己拼
`find_text_on_screen` + `mouse_click` 两步，收成一个原子动作。

- **新增动作 `click_text_in_window`（在窗口里找到文字并点击）**：一次确认，内部完成
  窗口四元指纹绑定 → 置前台 → 现场截图 + 多倍数 OCR 投票 → 唯一命中才点（歧义停手、
  列候选）→ 点击瞬间重采几何 + `coord_guard` 红区/窗口矩形护栏 → 左键单击 → 复扫核对。
  **参数里没有 x/y**：坐标只由本次 OCR 的 `found["best"]` 产生，模型既看不到也传不进来，
  从根上堵住猜坐标 / 抄旧坐标 / 两步之间窗口漂移打错目标。
- **点后核对三档**（和 v0.57 完成证据闸衔接）：`expect_text` 唯一命中 = `True` 强核对；
  无 `expect_text` 但画面文字集合变化 = `"partial"` 弱核对；无变化 / 复扫失败 = `False`
  如实未确认。绝不把"点击成功"说成"效果达成"。复扫最多 3 次、间隔 0.5s，不无限重试。
- **安全**：高风险档（auto 不豁免、逐项确认）+ 复用 `allow_mouse_click`（不新增开关）
  + 含删除/发送/支付/卸载等危险词的按钮**直接拒绝**（守住微信发送/支付禁区）
  + 窗口绑定只截/只点目标客户区 + 只点左键不输入。
- **分工**：聊天会话仍优先 `open_chat_conversation` / `search_chat_conversation`（更快更准）；
  其它自绘软件的按钮/菜单用本动作；提示词明令禁止再拼两步。`route_fallback` 的 `_SCREEN`
  集合同步纳入。

验证：
- 新增 `tests/test_v062_click_text.py` 11 条（schema 无坐标 / 危险词拒绝 / 权限闸 /
  核对三档 / 歧义停手 / 几何护栏 fail closed）；新增 `tools/mutation_check_v062.py` 7 点。
- 全仓同步动作清单：`app/actions.py` 的 `ACTION_NAMES`、`tests/test_v049_elevation.py`
  的高风险快照、`test_brain_only_cut` / `test_maintenance_health` 的工具数判据。
- 全量 pytest：1919 passed / 3 skipped / 521 subtests（Python312 本机实跑）。
- 真机四场景（隔离桌面通道）：见工作日志。

## v0.61.0 — 2026-11-28 — 系统级助手 阶段 2 第四包：搜索并打开会话（search_chat_conversation）

补齐"打开会话"能力在微信这类 Qt 自绘 IM 上的最后一个缺口：`open_chat_conversation`
只在当前会话列（含自动滚动）里找目标，遇到"没聊过几次、不在列表前列"的联系人/群/公众号
就找不到。这一版新增搜索路径，从搜索结果里找唯一命中再打开。

- **新增 `search_chat_conversation`（搜索并打开会话）**：作为 `open_chat_conversation`
  找不到目标时的替代路径。自动点左上角搜索框、把会话名写入剪贴板再 Ctrl+V 粘贴
  （与发文字同一模式，不逐字模拟键盘、避开中文输入法不确定性），在搜索结果区扫描目标名，
  唯一命中才点开，点完复扫顶部标题带确认（最多 3 次、不无限重试、不谎报成功）。
  **只搜索并打开会话，绝不输入或发送任何消息**；每次会弹一次确认、复用坐标点击档开关
  （`allow_mouse_click`）、几何护栏拦截乱点，高风险动作逐项确认；关键词经目标名校验。
  用完搜索后若要再操作会话列，提示词明确要先发一次 Esc 退出搜索态。
- **`app/screen_text.py`**：`relative_region` 新增 `search-result` 区域名（当前与 `chat-list`
  同一矩形——微信搜索是把会话列原地替换成结果；分开命名便于日后两者渲染位置不同时独立调整）。
- **接线**：动作注册表、`_ACTION_META`（high/input）、UI 动作集合、权限映射、工具 schema、
  中文标签、系统提示词、路由失败换路线（`_SCREEN`）、微信软件档案（`app_profiles.py`）
  同步补齐；新动作纳入只读/高风险/分区/工具数四类判据（动作 50→51、工具 75→76、
  高风险 38→39）。
- **验证**：本机全量 `pytest tests -q` 通过（1908 passed / 3 skipped / 516 subtests）；
  变异 `mutation_check_v051.py` 14/14 全红全绿。新动作同时纳入 v051 会话打开变异套件的
  锚点维护（B4/C5/C6 锚点随文案微调重新定位）。
- **配套修复**：判据文件 `test_brain_only_cut.py` 一处动作数漏改（第 76 行 50→51）——
  其余三处判据已同步、唯独这处遗漏导致回归红一条，属判据滞后非产品 bug。

## v0.60.0 — 2026-11-28 — 系统级助手 阶段 2 第三包：故障排查只读诊断（开机耗时 + 设备驱动状态）

按代码审查报告 P1 方向，补齐"故障排查"诊断能力的两个具体缺口。两者都是纯只读查询，
不需要管理员权限、不走提权通道，不新增任何依赖（复用项目已有的 `pywin32`）。

- **新增 `get_boot_time_report`（开机耗时诊断）**：读 Windows 自带的 Diagnostics-Performance
  诊断日志（事件 ID 100），拆解最近几次开机的总耗时/主启动路径耗时/启动后续工作耗时（秒）。
  用 `win32evtlog.EvtQuery`/`EvtNext`/`EvtRender` 查询，`pywin32` 本身不提供 XML 解析，
  用标准库 `xml.etree.ElementTree` 自行解析渲染出的事件 XML。关键诚实失败设计：这个日志
  只在 Windows 自己判定某次开机性能降级时才会写记录，不是每次开机都有——查不到记录绝不能
  说成"开机很快/正常"，这条约束写进了工具描述、行为指引和代码注释三处。
- **新增 `get_device_driver_status`（设备驱动状态诊断）**：用 `win32com.client.GetObject
  ("winmgmts:")` 查询 WMI 的 `Win32_PnPEntity`，筛选 `ConfigManagerErrorCode != 0`（设备
  管理器里标了黄色感叹号/红叉/问号的设备）。错误码本身只说明"有问题"，不说明根因（同一个
  错误码可能对应驱动缺失、驱动冲突或硬件故障），不做错误码含义翻译，原样带回设备名称和码值
  交给用户/模型结合实际情况判断。
- **验证**：本机全量 `pytest tests -q` 通过（75 个大脑可见工具，25 个只读工具）。两项新工具
  均照既有只读工具接入模式走完 6 个接触点（工具 schema、执行分发、中文标签、行为指引、
  `READONLY` 集合镜像、工具总数判据），穷尽搜索确认无遗漏，`tools/` 目录下的独立脚本
  均不涉及只读工具符号，不受影响。

## v0.59.0 — 2026-11-28 — 系统级助手 阶段 2 第二包：提权白名单扩展（sfc_scan + firewall_rule_lookup）

按代码审查报告 P1 方向，扩展提权白名单，补齐"系统优化/故障排查"的两个具体能力。

- **新增 `sfc_scan`（系统文件完整性只读校验）**：固定运行 `sfc /verifyonly`，只扫描不修改任何
  文件，不是 `/scannow`，不会自动修复。走现有提权通道（每次弹一次系统授权窗口），默认关闭，
  需用户在设置「权限」页显式开启。扫描结果的退出码/文案在不同 Windows 版本上并不总是可靠，
  不做自动判断，只把原始输出转述给用户自行判断（诚实失败原则）。单条命令超时单独放宽到
  300 秒（扫描全部受保护系统文件通常比 DNS/IP 这类命令慢得多）。
- **新增 `firewall_rule_lookup`（防火墙规则按名查询）**：按规则名查一条或一组同名规则的当前
  状态，不支持列出全部规则（规则可能成百条，全量输出意义不大也容易被当成系统体检滥用），
  不修改/启用/禁用任何规则。规则名参数先过严格字符白名单（中英文/数字/空格/短横线/下划线/
  圆括号，长度 1-64），不合规直接拒绝，不会走到提权/命令执行那一步。
- **提权通道（`app/elevation.py`）架构扩展**：新增 `PARAMETERIZED_JOBS`，这是提权白名单第一次
  支持"任务名 + 一个经过严格校验的参数"（此前只有零参数固定命令）。设计上刻意保持两条红线
  不变：①参数值本身不是命令，只能填进命令模板里写死的那一个位置；②模型/用户/调用方依然传不
  进任意命令内容。关键安全细节：子进程执行时信任的参数来自请求文件（父进程写入、需要随机口令
  才能定位），不是命令行参数（命令行理论上可被同机器其他进程观察/篡改）；参数校验在父进程发起
  请求和子进程真正执行前各做一次，双重把关。`job_command`/`create_request`/
  `validate_result_path`/`run_job`/`run_elevated`/`handle_elevated_invocation` 六个函数
  同步支持可选 `param`，对现有三个零参数任务（`flush_dns`/`renew_ip`/`sfc_verify`）零侵入。
- **验证**：本机全量 `pytest tests -q` 通过（73 个大脑可见工具、50 个常驻动作、38 个高风险
  动作，均已同步各处清单）。另顺带修复了两处独立脚本（`tools/e2e_v049.py` 真机测试替身、
  `tools/mutation_check_v049.py` 两个变异点锚点字符串）因 `elevation.py` 内部实现变化而
  失效的问题——`pytest` 测不到这两个脚本，其中一处失效其实是更早的 `sfc_scan` 改动遗留的
  旧账，这次一并清掉。

## v0.58.1 — 2026-11-28 — 代码审查修复：动作超时双重记账 + 关键进程名单笔误

按代码审查报告的 P0 两项修复，不改能力面、不改权限闸门。

- **修复 `main.py`：动作超时后「迟到结果」的双重记账竞态**（审查发现的高风险问题）。
  动作执行看门狗超时后，AI 一侧已被告知「未执行」继续往下走；但 Python 无法硬中断已经在跑的
  同步 `execute`，worker 仍可能在超时判定之后真正跑完，随后触发 `ok`/`failed` 信号。旧逻辑会
  无条件把这个「迟到」结果记入回滚栈、计入拒绝次数、弹用户可见的二次提示——造成 AI 认知状态
  （已超时放弃）与实际记录（又成功/失败了一次）分裂，回滚栈里还可能混入 AI 完全不知道已执行过
  的动作。现在 `ActionWorker` 新增 `_late_after_timeout` 标志，由 `on_timeout` 置位；`on_ok`/
  `on_failed` 检测到迟到时只补一条标注「超时判定之后才完成/失败」的审计记录，跳过回滚栈写入、
  跳过拒绝计数、跳过用户可见的二次提示。`chat.resolve_action` 本身对已失效的 `request_id`
  一直是安全幂等的，这次改动不影响该幂等性，只是在它之外堵住了多余的副作用记账。
- **修复 `app/maintenance.py`：`CRITICAL_NAMES` 关键进程名单里的笔误**。`"win Defend.exe"`
  带了个空格，不是任何真实 Windows 进程名，这条保护从未真正生效过；改成 `"windefend.exe"`。
  不是可被利用的安全漏洞（`end_process` 同时受正向白名单约束，真实 Defender 进程名已经由
  `msmpeng.exe`/`securityhealthservice.exe` 两条独立条目保护），但属于防御纵深上的一个空洞，
  顺手修正。
- 验证：本机全量 `pytest tests -q` 通过，两处改动均未触及现有断言覆盖的行为路径。

## v0.58.0 — 2026-11-28 — 系统级助手 阶段 2 第一包：软件档案

按 `小伴-系统级助手方案.md` 阶段 2。把「控制所有软件」落成可积累的事：一个软件一份档案。
只用已有工具，不加动作、不放宽权限。

- **新增 `app/app_profiles.py`（纯数据 + 纯函数）**：首批 5 个软件——微信、Excel、Edge、资源管理器、记事本。
  每份写明：先走哪一级（L0 接口/文件 → L1 控件 → L2 快捷键 → L3 看屏幕 → L4 派单）、已验证的分步路径
  （只引用现有工具）、怎么核对、禁区（微信绝不点发送、不碰支付；Edge 不点付款提交、不碰密码；
  Excel 文件开着先请用户关；文件操作只限四个白名单目录等）。新软件照结构补一条即可。
- **新增只读工具 `app_profile`**：按名字 / 别名 / 进程名查档案；没收录如实返回并指引先 read_ui_tree。
  提示词加「软件档案铁律」：操作这 5 个软件前先查档案，按 route / recipes 做、按 verify 核对、forbidden 不做。
- 工具面 70 → 71（23 只读）：两条写死 70 的判据**改数不删**（方法名保留旧名，防变异脚本定位失效）。
- spec hiddenimports 补 `app.app_profiles`。

验证：
- 新增 `tests/test_app_profiles.py` 11 条，关键两条：档案引用的每个工具必须真实存在（工具改名档案没跟上即红）；
  微信路径不得出现点击（防误点发送）。
- **全量 pytest：大哥本机实跑全部通过**（2026-11-28 10:42）。
- 待做（阶段 2 第二包）：看屏幕通用流程（截图→找字→点→再截图核对）串成一个动作；打开网页 / 调音量补自动核对。
- 待真机：「把桌面的 xx.txt 发到微信文件传输助手」——预期先查档案、打开会话、粘贴附件后停下等你点发送。

## v0.57.0 — 2026-11-28 — 系统级助手 阶段 1：做完必有证据 + 失败换路线 + 信息齐了就动手

按 `小伴-系统级助手方案.md` 阶段 1。两次真机验收暴露的共性问题是「说做完了其实没做」；本版把
「汇报完成必须有核对」从词表猜测升级为按本轮动作状态判定。不加工具、不放宽权限。

- **完成证据闸（`app/ai_client.py`、`app/brain/hollow_promise.py`）**：`ChatWorker` 记下本轮
  「已执行未核对（unverifiable）/ 已批准但没成功」的动作；之后若没有任何成功的只读调用（视为已核对），
  模型就说「做好了」且不带「未确认 / 待确认 / 需人工确认」等如实措辞（`_claims_done_without_hedge`）
  → 催办一次：先用只读工具核对，核对不了就说「已执行，未确认」。只催不硬改，每轮一次。
- **失败换路线（新增 `app/brain/route_fallback.py`）**：动作已批准但没成功时，工具结果附 `route_hint`，
  按动作类型（控件 / 看屏幕 / 软件 / 文件 / 网页 / 其他）给一句换路线指引，6 条都明确「不要原样重试」；
  用户拒绝不算失败、不给提示。只提示不自动重放。
- **提示词三条铁律（`app/brain/prompts.py`）**：完成证据铁律、换路线铁律、信息齐了就动手
  （位置 / 文件名 / 内容都说清就直接调工具，确认框本身就是确认，不再复述一遍问「对吧？」）。
- 方案 4.1 原计划给「打开网页 / 调音量」等补自动核对：需接 Edge 调试协议、系统音量读取等，
  并入阶段 2 随软件档案一起做；本版先由证据闸兜住「没核对就说做完」。

验证：
- 新增 `tests/test_v057_evidence_gate.py` 11 条（证据闸 6、换路线 3、提示词 1、路线分类 1）；旧判据零改动。
- 首跑 1 条红：`screen` 换路线提示缺「不要」，与判据「每条都禁止原样重试」不符——**改文案不改判据**，
  补「不要原样重试」后通过。
- **全量 pytest：大哥本机实跑 1892 passed / 3 skipped**（2026-11-28 10:13）。
- 待做：打包后真机语音验收——任务里故意让一步失败，看它是否换路线并如实汇报；正常任务不被多问。

## v0.56.3 — 2026-11-28 — 第二次真机语音验收修补：口语完成说法 + 唤醒词变体

第二次验收（桌面直写已跑通、确认框语音应答「允许」通过 = B1 真机验收通过）又暴露两处。
全是护栏加固，不改工具面、不放宽权限。

- **口语完成说法漏网（`app/brain/hollow_promise.py`）**：实录「已放在桌面：C:\...\今日测试.txt」
  整轮零工具调用，v0.56.1 的完成口吻词表没有「已放在」，两道闸都漏。新增独立词表
  `_FALSE_DONE_WORDS_V0563`（已放在 / 放好了 / 弄好了 / 写好了 / 加好了 / 已添加 / 已追加 / 已修改 /
  已存到 / 已经在桌面 等 25 条），原表一字不动。模型随后的如实自认「上一轮说『已放在桌面』是空话」
  命中否认豁免，不误伤。已知局限：词表法覆盖不全，新漏网话术照此补表（大哥选定的方案）。
- **唤醒词变体（`app/voice_control.py`、`app/voice.py`）**：ASR 把「小伴」转成「小半」「小范」，
  唤醒前缀只认 小伴/小胖/小班，「小半，小半」被当正文、回「小范在，怎么了」。两处正则补「小半 / 小范」；
  「小范，小范停下」现可识别为停止。

验证：
- 新增 `FalseCompletionV0563Tests` 3 条（含实录原文 + 6 条口语完成 + 4 条防误伤）、
  `tests/test_wake_prefix_v0563.py` 4 条；旧判据零改动。
- **全量 pytest：大哥本机实跑全部通过**（2026-11-28）。
- 真机已验：桌面直写（v0.56.2）一次确认成功；确认框语音应答（B1）通过。
- 真机已验（2026-11-28 01:42）：执行中喊「小伴，停下」能叫停（A1 / B2）；断网时失败会出声提醒（A2）。
  至此 SELF-AUDIT 阶段 1 验收标准「全程不碰键鼠、语音完成含确认的任务、中途能叫停」达成。

## v0.56.2 — 2026-11-28 — create_text_file 可直接写桌面（大哥拍板放开）

v0.56.1 真机验收里「在桌面建文件」必须先建到小伴输出、再复制到桌面，两步两次确认。大哥 2026-11-28
明确同意放开直接写桌面。**这是一次权限放宽**，单独发版便于回退。

- `create_text_file` 新增可选参数 `location`（枚举 `output` / `desktop`）：缺省 `output`＝原行为
  （文档\小伴输出）；`desktop` 写到 Windows 已知文件夹解析出的真实桌面（`actions._desktop_folder()`）。
  工具说明告诉模型「用户要放桌面就用 desktop，不要再复制一次」。
- **不放宽的部分**：只认两个枚举值（拒绝 documents / 绝对路径 / `../` 等）；仍只允许 .txt/.md/.csv、
  内容 ≤ 2 万字；同名即拒、独占创建绝不覆盖；确认框写明位置（「创建文件：桌面\xxx.txt」+ 写入内容）；
  撤销仍要求内容未改、走回收站，撤销范围扩到「小伴输出或桌面」，其余位置拒绝。
- **信任范围分开**：scope 由 `file:write:小伴输出` 拆出 `file:write:桌面`，对小伴输出的会话信任 /
  批量放行不会串到桌面。

验证：
- 新增 `tests/test_create_on_desktop.py` 9 条（写桌面、默认不变、非法位置、不覆盖、复核保留位置、
  撤销进回收站且内容改过即拒、两目录外拒撤销、schema 可选枚举、独立信任 scope）；旧判据零改动。
- **全量 pytest：大哥本机实跑全部通过**（2026-11-28）。
- 待做：打包后真机语音「在桌面建个记事本文件，写上今天待办」——预期一次确认、文件直接在桌面、无复制步骤。

## v0.56.1 — 2026-11-28 — 真机语音验收修补：假完成 / 单字承诺 / 桌面路径拼错

2026-11-28 首次全程语音验收（「在桌面建记事本写今天待办」）任务最终完成，但暴露三处问题。
全是护栏加固，不改工具面、不放宽任何权限。

- **假完成催办（`app/brain/hollow_promise.py` + `app/ai_client.py`）**：实录「搞定 ✅ 已复制到桌面：
  D:\...」整轮零工具调用，旧嘴炮检测把「已复制 / 路径」当成果放行。新增
  `_looks_like_false_completion`（完成口吻词表 + 如实否认词豁免）；`ChatWorker` 新增整轮工具调用
  计数 `_run_tool_calls`，**整轮零调用**且出现完成口吻 → 催办一次。**只催不硬改**：复述前几轮真实
  完成的操作也带「已创建」，硬改成「我没有发起任何操作」反而是撒谎。有意不加「上周三/昨天」类时间状语
  白名单——真谎报（「我昨天就帮你复制好了」）会借它绕过，假阴性比多问一次更糟（判据已锁）。
- **单字承诺漏网**：实录「…```把项目重新审核一遍```…我现在就建。」两个原因：①动作词表只有「创建」
  没有「建」；②代码块被当成果标记整段放行。新增短语词表 `_HOLLOW_ACTION_WORDS_V0561`（就建/去建/
  新建/复制/移到/删掉…，用短语防「建议/建设」误伤，旧词表一字不动）；带成果标记时改为只看最后一句：
  末句是承诺且本句无成果标记才算空转。
- **桌面路径拼错（`app/environment.py`）**：本机文档在 D 盘、桌面在 C 盘，模型照文档路径拼出
  `D:\...\Desktop`，复制连错两次。环境快照末尾新增一行真实目录（桌面/文档/下载/小伴输出），
  取自 `file_ops.whitelist_roots()`——与安全检查同一来源；读取失败静默不加。放在每轮 user 消息的
  环境快照里，不动系统提示，不影响前缀缓存。

验证：
- 新增判据：`FalseCompletionTests` 8 条、`HollowV0561RegressionTests` 3 条（含实录原文）、
  `tests/test_env_folders.py` 3 条。新逻辑写入前先对全部旧语料（12 空转 / 14 正常 / v048 谎称 3 + 交付 7）
  逐条回归，0 漏判 0 误伤；321 个变异点定位无新增失效。
- **全量 pytest：大哥本机实跑全部通过**（2026-11-28）。
- 待做：打包后真机再测一次「在桌面建文件」，看三点——不谎报完成、不说完就停、桌面路径一次对。
- 已知未修（与本次无关）：`file_ops.whitelist_roots()` 在系统 API 失败时的兜底把桌面拼成
  「文档\Desktop」，正常运行走不到；变异点 v015 / v018 / v037 早已失效。

## v0.56.0 — 2026-11-28 — 重构 S1：ai_client.py 拆出 app/brain/ 子包

按 `拆分方案-main-ai_client.md` 的 S1 阶段，把 `app/ai_client.py` 中依赖清晰的部分搬到
新子包 `app/brain/`。**只搬代码不改逻辑**（逐字复制）；`ai_client.py` 作为门面重新导出全部
搬走的名字，`chat_panel.py`、tests、tools 中 `ai_client.X` 的旧写法不受影响。

- **规模**：`ai_client.py` 2695 → 1553 行（−1142，−42%）。
- **新模块**（`app/brain/`）：
  - `cancel.py`：`CancelToken`、`RequestCancelled`、`_is_retryable_readonly_error`
  - `history.py`：`trim_history`、`_content_text`、`_latest_user_text`
  - `sse.py`：`_is_complete_tool_call`、`_consume_sse`
  - `prompts.py`：`SYSTEM_PROMPT`、`SUMMARY_SYSTEM_PROMPT`、`_READONLY_TOOLS`、`TOOLS`、
    `SIDE_EFFECT_TOOLS`、`TOOL_LABELS`、`tool_label`
  - `hollow_promise.py`：`_looks_like_hollow_promise` 与 5 个 `_HOLLOW_*` 词表
  - `transport.py`：`_post_json`、`_request_parts`、`call_api`、`call_api_stream`、
    `classify_user_intent`、`summarize_history`
- **测试打补丁迁移**：补丁必须打在「调用方查名字的模块」上。`_post_json` 由 transport 内部调用，
  7 处 `patch("app.ai_client._post_json")` 改为 `patch("app.brain.transport._post_json")`
  （test_chat_intent_worker / test_intent_recognition / test_model_name_resolution /
  test_summary / test_usage）。`call_api` / `call_api_stream` / `classify_user_intent` 由仍在
  ai_client 的 `ChatWorker` 调用，原补丁路径保持有效，未改。
- **变异脚本定位改造**：新增 `tools/_mutation_locate.py`（`resolve_mutation_path`）——原文在登记
  文件恰好 1 处则照旧；否则全项目恰好 1 个文件 1 处才重定位并打印 `[RELOCATED]`；其余交回原有
  计数检查报错，绝不猜测。29 个 `mutation_check_*.py` 改用它（v049 / v050 / v055 定位方式不同且不
  涉及搬迁，未改）。
- **静态核对**：33 个变异脚本共 321 个变异点，28 个自动重定位到 `app/brain/`，无新增失效。
  早已失效的 3 个（与本次无关，待修）：v015 `app/voice.py` 命中 2 处、v018 `app/coord_guard.py`
  命中 0 处（v0.55 加 `virtual_screen` 后原文变化）、v037 `app/capabilities.py` 命中 2 处。

验证：
- 已做：每步 AST 解析通过；门面导出名集合搬迁前后一致（无名字丢失）；新模块无未解析名字；
  变异点逐条静态核对。
- **全量 pytest：大哥本机实跑全部通过**（2026-11-28 00:13）。
- 打包：`packaging/AI-Desktop-Pet.spec` hiddenimports 已补 `app.brain` 及 7 个子模块 + `app.undo_prompt`；
  `build.ps1` 版本 0.55.0 → 0.56.0。重打包 / secret scan / release gate 待大哥点头后执行。
- 未单独实跑：变异脚本与 e2e（以全量 pytest 通过为准；语音链路待真机全程语音验收）。

S1 收尾（已完成）：`build_messages` 并入 `history.py`，`gui_acceptance_note` 拆到 `delegation_note.py`；
删除 ai_client 中已无用的 `import re` / `import urllib.error` / `import urllib.request`（全项目无 `ai_client.re` /
`ai_client.urllib` 用法）。`ai_client.py` 最终 2695 → 1504 行（−44%）。`build_messages` 的 3 处补丁仍打在
`app.ai_client`：chat_panel 按 `ai_client.build_messages` 属性调用，补丁照常生效，未改。S2：`run_readonly_tool` 改分派表（先迁 15 处补丁）。S3：`ChatWorker`。

## v0.55.1 — 2026-11-27 — 审核修补：撤销复制走回收站 + 静默异常留痕 + 托盘撤销补齐（B6）

外部代码审核后的小修补包，全是防护性改动，不改变模型可见的工具面，也不放宽任何权限。

- **撤销复制改走回收站（`app/file_ops.py`）**：`undo("copy_file")` 此前用 `os.remove`
  直删副本——复制后若编辑过副本，改动会永久丢失，与「删除一律走回收站」原则不一致。
  现改为 `send2trash`；回收站组件不可用时抛错取消（fail closed，副本保留，不退回直删）；
  移入后副本仍在原位则报失败，不谎报成功。提示文案改为「副本已移入回收站」。
- **静默异常留痕（`main.py`、`app/ui_actions.py`）**：`main.py` 22 处
  `except Exception: pass` 改为 `_log_swallowed(位置)`，带堆栈写入项目目录 `app.log`
  （logger `ai_desktop_pet.swallowed`，`*.log` 已在 .gitignore）；流程不变、不打断。
  撤销记录写 SQLite 失败时额外在聊天面板提示「重启后托盘撤销可能不可用」。
  保留 3 处有意的 `pass`：crash.log 兜底本身、日志函数内部两处（防日志自身抛错）。
  `ui_actions._uia_fill_text` 中 ValuePattern 写入失败退回键盘输入时也记一条警告（A6 回退路径可追溯）。
- **B6 托盘撤销补齐（新增 `app/undo_prompt.py`）**：托盘「撤销」此前只给创建文件 /
  开机自启生成确认文案，文件引擎与办公引擎已实现的撤销在托盘里一律显示「暂不支持」。
  确认文案抽成纯函数，覆盖 `UNDOABLE_ACTIONS` 全部 8 类（追加/覆盖/写表格/写文档提示
  「写入后的其他修改也会被还原」；复制提示进回收站；移动提示原位置有同名会拒绝）；
  撤销所需信息不全（如缺备份路径）返回 None，不弹注定失败的确认框。`main.py` 的
  `_undo_prompt` 改为委托调用，`undo_last_action` 执行链不变。
- **文档**：`docs/SELF-AUDIT-20261126.md` 2.1 / 2.2 节表格新增「状态」列，21 条逐条标注
  修复版本；A1 / A2 / B1 / B2 / B6 标「待真机验收」。

验证：
- 新增判据 8 条：`tests/test_file_ops.py::UndoCopyTests` 3 条（进回收站且不 os.remove、
  组件缺失 fail closed、移入失败不谎报）+ `tests/test_undo_prompt.py` 5 条（遍历
  `UNDOABLE_ACTIONS` 必须都有文案——新增可撤销动作忘写文案即红）。
- 已做：全部改动文件语法解析通过；`undo_prompt` 纯函数样例手工核对。
- **全量 pytest：随 v0.56.0 一并实跑全部通过**（2026-11-28）。真机验收（托盘撤销一次追加写入、
  一次复制）待做；本版不单独打包，随 v0.56.0 发布。

## v0.55.0 — 2026-11-27 — 稳定性收尾：动作超时护栏 + 多屏坐标 + 通用防重复打开

清掉 SELF-AUDIT 阶段 0/1/2 遗留的三条会使任务失败/偏离的缺陷，全是防护性改动，
不改变模型可见的工具面，也不放宽任何权限。

- **B8 动作级超时护栏**：此前动作在 QThread 里同步执行、没有超时，某个动作卡住
  整轮就永久挂起、只能杀进程（仅派单动作有 120 秒）。新增 `app/action_timeout.py`
  （纯判定 + 可注入时钟的看门狗 + 如实文案），`ActionWorker` 加看门狗信号，主线程
  QTimer 每 0.5 秒轮询。**到点只解除 AI 等待、恢复界面、如实记账**，不强杀线程
  （强杀会把「副作用已发生」谎报成「已取消」，文件/办公写入尤其危险）；动作随后
  自己返回仍照常记成功，不与超时判定冲突。配置项 `system.action_timeout_seconds`
  （默认 120 秒，0 关闭）+ `action_timeout_overrides`（个别长动作放宽），已进源码
  config，打包不会丢。
- **B5 副屏坐标**：坐标护栏此前只按主屏 `GetSystemMetrics(0/1)`，副屏坐标被误判
  「屏幕之外/任务栏」。新增可选字段 `virtual_screen=[left,top,width,height]`
  （真探针用 SM_XVIRTUALSCREEN 系列），屏幕外判定改按虚拟桌面四边界；主屏
  work_area 的任务栏判定只对主屏生效，副屏不再误杀。旧快照无该字段仍兼容。
- **B7 通用防重复打开**：此前只拿启动文件名 stem+`.exe` 猜进程名，Edge 等
  「显示名 ≠ 进程名」的软件漏判重复启动。进程名推断抽成纯函数
  `expected_process_names()`，加品牌别名表（Edge→msedge、Chrome、钉钉、WPS 等），
  内置四件套与微信历史行为保留。

验证：新增判据 36 条（B8 20 + B5 10 + B7 6）；全量 **1847 绿**（3 skip）；
变异 **8/8** 全红全绿、脚本自行还原；真机 E2E **14/14**（真 Win32 虚拟桌面探针、
真进程快照 157 个、真计时 0.406s 触发）。变异教训沿用：C3 初选有别名表兜底的
微信关键词点改不红，换成无 fallback 的中文别名映射后才真正变红。

## v0.54.0 — 2026-11-27 — 阶段 3 诊断环：network_diagnose 网络诊断只读工具

补齐「网很卡帮我看看」缺的那一环——此前 `get_system_status` 只给网卡名和 0.5 秒流量，
`network_repair` 只做 flush_dns / renew_ip，中间没有可判定的诊断证据，典型话只能停在
「网卡是否连着」。本版加一个只读诊断工具，先拿实测证据再谈修复。

- **新增 `app/network_diag.py`（只读诊断模块）**：默认跑 connectivity（ping 默认网关 +
  写死的公共 IP，测延迟/丢包，能区分「本地链路断」和「内网通但外网不通」）+ dns
  （解析写死的公共域名并计时）；可选 route（tracert 数跳数）、ports（本机监听端口 top N）。
  **安全边界**：目标主机写死、调用方传不进来（防被当任意主机扫描工具）；外部命令 `shell=False` +
  参数列表 + 超时有界；解析逻辑是纯函数，坏输出/超时/缺命令一律降级成 available=false，
  绝不把「测不到」说成「正常」；端口只回端口号与进程名，不回外部连接地址。
- **接线**：`ai_client.py` 新增 `network_diagnose` 只读工具（工具面 21→22 只读、69→70），
  中文标签「网络诊断」；提示词补「网络问题先诊断、按 evidence/available 如实汇报、
  不许指定 ping 目标、诊断完再决定要不要修复」，并接进维护体检的只读感知分类。
- **验证**：新增 `tests/test_network_diag.py`（25 条，含真 ping / 真 getaddrinfo 真库测试）；
  全量 1812 绿（3 skip）；变异 `tools/mutation_check_v054.py` 8/8 全红全绿（脚本自行还原）；
  真机 `tools/e2e_v054_live.py` 14/14，实测网关 198.18.0.2 可达、公共 IP 24ms、
  DNS 解析 15ms、59 个监听端口，全程只读不提权。

## v0.53.0 — 2026-11-27 — 安全配套（B9 危险程序黑名单 + B10 确认框显示写入内容）

按 `docs/SELF-AUDIT-20261126.md` 挂账的 B9 / B10 补齐「启动边界」和「确认前知情权」。

- **B9 危险程序黑名单（`app/app_discovery.py`）**：单一来源名单 + token 判定，cmd / PowerShell /
  终端 / wsl / python / node / regedit / wscript 等命令与脚本宿主按名字发现时**先拒绝、再搜系统路径**，
  不写入缓存；快捷方式名字正常但启动目标指向 shell 的，在解析结果复核处同样拦下（`dsh.cmd`
  的扩展名不再误伤）。内置四件套不受影响；模型侧 `open_app` 工具说明也写明禁止打开 shell。
- **高风险清单收紧**：`open_website` / `open_app` / `open_settings` 由 normal 升为 high
  （仍只有 `_ACTION_META` 一处来源），auto 档不豁免；高风险动作数 33→36。
  测试快照与批量/信任判据同步（低风险批量判据改用仍为 normal 的音量动作）。
- **B10 确认文案显示写入内容（新增 `app/confirm_detail.py`）**：validate / revalidate 两条路径
  统一附加实际写入内容——追加/覆盖/创建文件、表格单元格、文档段落、CLI/GUI 派单任务；
  多行折叠、超长截断且标明总长，疑似 API key / token 自动脱敏；非写入动作文案不变。
- **验证**：新增 `tests/test_v053_safety.py`（17 条）；全量 1787 绿（3 skip）；
  变异 `tools/mutation_check_v053.py` 12/12 全红全绿（脚本自行还原，无 git restore）。

## v0.52.0 — 2026-11-27 — 微信三病灶修复（会话自动滚动 + 切窗口路由 + 置前台兜底）

大哥真机反馈「微信里找到媳妇」：小伴先调 focus_app 切错到资源管理器（Program Manager），
再调 open_app 报 `SetForegroundWindow No error message`，最后 open_chat_conversation 报
「没找到，请手动滚动」。逐条对源码定位为三个独立问题，本版全修。

- **会话列自动滚动（核心）**：`open_chat_conversation` 之前只扫当前可见会话列，会话被滚到
  下方就甩给用户手动滚。现内建 `_locate_chat_with_scroll`：第一屏找不到就先回顶
  （wheel_dist=60），再逐格往下滚（wheel_dist=-2）重扫，上限 12 格防无限滚；滚动坐标取
  会话列矩形中心，不用模型给的点、不猜；歧义立即停手（滚动解决不了同名）；滚完仍找不到
  则报「滚了 N 格也没找到」并把画面里认到的相近名字交给用户核对（备注名/昵称不一致）。
  滚动是只读视图操作，不点击、不输入、不发送；结果新增 `scrolled` 字段供验收。
- **切窗口路由纠偏**：系统提示词新增「切窗口铁律」——focus_app 只支持计算器/资源管理器/
  记事本/画图四个，微信/QQ/浏览器一律不在其中，禁止拿 explorer 去「近似」微信；已开的
  自绘软件用 window_control 按标题激活，或直接对目标窗口用 open_chat_conversation/
  read_ui_tree（自带窗口绑定，无需先切前台）；微信控件树只有 Pane 是正常的，直接用专用
  动作找会话，它会自己滚，别甩给用户。
- **置前台兜底**：`_focus_window` 撞 Windows 前台锁不再裸抛原始 `(0, 'SetForegroundWindow',
  'No error message is available')`——先照常尝试，失败再复核是否已在前台，仍不行给可读提示
  「请在任务栏手动点一下那个窗口」，不反复重试、不改切别的窗口。
- **验证**：新增 `tests/test_v052_wechat_routing.py`（12 条：回顶/逐格滚/上限/歧义停手/
  坐标来源/相近名字/提示词两铁律/前台锁兜底四类）；v051 旧判据 1 条随行为更新（「提示用户
  手动滚」→「动作自滚后报相近名字」）。全量 1770 绿；变异 v052 9/9 + v051 14/14 全红全绿
  （脚本还原，无 git restore）；真机 E2E `tools/e2e_v052_live.py` 待大哥开微信主窗口后验收
  （本轮微信在后台无可见窗口，E2E 如实报「没找到微信主窗口」，未伪造通过）。

## v0.51.0 — 2026-11-27 — 打开会话专用动作 open_chat_conversation

v0.50.0 只做了「屏幕上只读找字」，要打开某个会话还得模型自己拼
find_text + mouse_click 两步：聊天正文里出现同名会判歧义、坐标可能被模型乱猜、
两步之间还可能嘴炮。本版把这一步做成一个专用动作。

- **新动作 `open_chat_conversation(title, name)`（`app/ui_actions.py`）**：
  现场扫描 → 只在左侧会话列（窗口左 38% 宽、搜索框以下）找会话名 → 唯一命中才点 →
  点完用顶部标题带复扫验收。聊天正文里的同名不再干扰；找不到/歧义/几何护栏拒绝
  一律不点并如实报错（实测会话常被滚到下方，报错会提示用户滚动列表再试）。
  复用坐标点击权限闸（allow_mouse_click）+ 高风险逐项确认；只打开会话，
  **不输入、不发送任何消息**，确认框写明这一点并附目标窗口截图留证。
- **`screen_text.relative_region` 加 `chat-list` 区域**：左侧 38% 宽、y 从 12% 起；
  纯函数判据锁住「搜索框不进区、正文不进区」。
- **接线（`app/capabilities.py` / `app/actions.py` / `app/ai_client.py`）**：
  高风险档 (high, input)、UI 动作集合、工具规格、模型提示词（明确让用户用这个
  专用动作而非两步拼）；动作数 47→48、工具数 68→69，所有单一来源清单同步。
- **验证**：新增 `tests/test_v051_open_chat.py`（19 条：区域几何、注册档位、四表接线、
  权限闸、确认框不发送、唯一命中/歧义/找不到/几何拒绝/标题栏验收全链）；
  变异 14/14 全红全绿；真机 E2E 7/7（`tools/e2e_v051_live.py`，真微信窗口 +
  真 OCR + 真点击，把「文件传输助手」滚进可见区后点开，标题栏认出名字确认打开，
  全程不输入不发送）；全量 1758 绿。

## v0.50.1 — 2026-11-27 — 嘴炮检测补漏 + 受管 Edge 开关回归设置页

真机实录两连报：小伴说「先开一个隔离会话…然后导航到知乎主页」「好，打开你默认的浏览器。」
却一个工具都没调（audit 表窗口期 0 条记录）；「打开网页」报权限不允许，但设置页里
根本没有对应开关。本版修这两个洞。

- **嘴炮检测（G2）补漏（`app/ai_client.py`）**：两条实录语料都是无「我」字的祈使式
  计划句，旧判据要求承诺词∧动作词，「先开/然后导航/好，打开」全漏网。承诺词表补
  「先开/先打开/先启动/先运行/先导航」与「好，打开/好，启动/好，运行/好，执行」；
  动作词表补「导航/开一个/开个」（「开」单独太泛不收）。实录原文进双向回归测试
  （空转 100% 命中 + 陈述句 0 误伤）。
- **受管 Edge 开关回归设置页（`app/settings_panel.py`）**：v0.30.0 纯大脑收口时把
  `allow_browser_check` 撤下，但 v0.44 起受管 Edge 能力已回归——「打开网页」
  （open_website/browser_navigate/browser_click/browser_fill）第一道闸
  `allow_browser=False` 且界面上开不了。权限页新增「受管浏览器（独立 Edge 窗口）」
  段：默认关、逐项确认不豁免、独立配置目录不碰日常 Edge 登录态。`_load/_save`
  接线 + 能力闸门双向回归锁（`tests/test_settings.py`）。
- **判据更新（`tests/test_brain_only_ui.py`）**：`allow_browser_check` 移出退休控件
  名单（其余 12 组保持退休），旧文案「独立 Edge 浏览器」同步移出退休文案表。
- 变异必红 9/9（承诺词三组/保存/加载/控件创建/两道闸/判据回退）；
  真机冒烟 14/14（`tools/e2e_v0501.py`，含勾选→落盘→重开面板回环 + 闸门放行/拒绝）。

## v0.50.0 — 2026-11-27 — 找会话第一包（画面文字定位 find_text_on_screen + RapidOCR 默认引擎）

对应全量自检（`docs/SELF-AUDIT-20261126.md`）阶段 3 的「系统融合」第一步：让小伴能
「看见」软件画面里的文字——自己找到微信群/联系人，不用人指位置。

新增只读工具 `find_text_on_screen`（在软件画面里找文字）：
- 参数：目标窗口标题 + 要找的文字 + 区域（full 整窗 / top 顶部 / left-top 左上）。
- **只读**：截图 → 本地识别 → 返回找到与否、中心坐标、证据；不点击、不输入、不发送任何东西。
  找错最多多看一眼，发送仍由人做。
- 结果判定保守：截图按引擎规定的倍数各放大识别一遍 → 按屏幕位置归堆 → 每处取各倍数最高分；
  至少 2 个倍数在同一处读到、且没有两处分数打平才算「找到」。分不清时明说「分不清」，
  没找到时不给坐标、只回候选文字。窗口标题在确认后变化 → 复核拒绝。
- 权限开关跟 read_ui_tree 同一盏（软件操作关了就不能用）；确认框写明「只读：截图识别，不点击、不输入」。

识别引擎（方案 A，2026-11-26 真微信实测拍板）：
- **默认引擎换成 RapidOCR**（rapidocr_onnxruntime，Apache-2.0，离线开源，不联网、不花额度）。
  真微信实测：6 个会话名 + 搜索框灰字「搜索」7/7 全读对（Windows 自带最好一组只 4/7，「搜索」一次没读出）。
- Windows 自带识别保留为回退，配置 `system.ocr_engine` 可选 `rapid`（默认）/ `windows`；
  两引擎各自配了放大倍数（rapid 1/2 倍，windows 2/3/4 倍）。识别只在本地跑。
- 代价：安装包约 +210MB（识别模型 16MB + 推理库 41MB + 图像库 149MB），换来的召回是实打实的。

已知边界（如实说）：
- RapidOCR 偶发丢字：长名「一起AI0001」曾丢「一」读成「起AI0001」（相似度 0.93 仍过线）。
- 整窗找同名文字（如「文件传输助手」同时出现在会话行和聊天标题）会判「分不清」——这是特性不是缺陷：
  专用「打开会话」动作（下一版）会限定只在会话列表一列找。

## v0.49.0 — 2026-11-26 — 阶段 3 第一包（提权通道 + 命令白名单 + 高风险清单单一来源）

对应全量自检（`docs/SELF-AUDIT-20261126.md`）阶段 3 的前提「管理员提权通道」和安全配套里的
「高风险清单单一来源」。本版只做通道，不做系统功能。

先实测前提：普通权限下运行 `ipconfig /flushdns`，Windows 返回码 1、「请求的操作需要提升。」
（释放 / 续租 IP 两条命令实测成功会断网，没有实跑，按 Windows 文档同样要求管理员权限处理。）

提权通道（新增 `app/elevation.py`）：
- 小伴平时仍是普通权限。需要管理员时，以管理员身份重新启动自己，带一个「任务名」；
  提权后的进程只做三件事：核对任务名 → 执行写死的命令 → 把结果写进指定文件后退出。
  不进界面、不连单实例（入口处在启动主程序之前分流）。
- 只认任务名，不认命令。首批白名单只有「刷新 DNS」「释放并续租 IP」两项，命令和参数由程序拼，
  模型传不进任何命令内容（模型能看到的工具参数仍只有一个 `action` 枚举）。
- 每次提权弹一次 Windows 管理员授权窗口，由本人点「是」。不做常驻的管理员后台进程，
  也不做「一次授权整次会话有效」——这一点与自检报告原先的设想不同，是有意的选择：
  提权动作本来就要逐项确认，多点一次「是」换掉一个一直开着的高权限进程。
  已经以管理员身份运行小伴时直接原地执行，不弹窗。
- 结果文件必须落在小伴自己的提权目录里、文件名带随机口令，且同口令的「请求文件」是父进程
  事先写好、任务名一致、十分钟内有效；任何一项不符，提权进程什么都不做、不写任何文件。
- 在系统授权窗口点「否」记为「未完成：你拒绝了管理员授权，这项操作没有执行」，状态是「已取消」，
  不算失败——大脑一侧不会把它当失败去重试、再弹一次授权窗口。
- 命令输出按系统编码解码（中文 Windows 为 GBK），不依赖运行环境的 UTF-8 设置；解不出的字节替换，不抛异常。

接入网络修复：
- `network_repair` 改经提权通道执行。失败时带回命令、返回码和 Windows 的原话，
  不再只有一句「执行失败（返回码 1）」。
- 需要管理员权限的动作一律走带提示的逐项确认，不走批量放行：确认框和语音都先说明
  「Windows 会弹出授权窗口，请点『是』」，不会在批量执行中途突然冒出系统弹窗。
- 设置页「允许修复网络」的说明补上了会弹管理员授权窗口。该开关默认关闭，本版没有改任何人的设置。
- 参数是字典 / 列表这类无效值时，校验统一回「参数无效」（以前抛出对模型没意义的 `TypeError`）。

高风险清单单一来源：
- 实测两份清单（`actions.HIGH_RISK_ACTIONS` 与能力注册表）当前是一致的，各 32 项，没有差异；
  自检报告写的「两份不一致」与现状不符。问题在于两处各写一份、以后会漂移。
- 现在 `actions.HIGH_RISK_ACTIONS` 改为从能力注册表实时取数（确认闸门查的就是这份），
  旧名字继续可用；`actions.py` 里不再有手抄的一份。测试里固定了这 32 项的快照。

验证：
- 全量测试 1649 全绿（3 个跳过，比上版多 42 个）。其中有一条真跑命令的测试：
  不带提权刷新 DNS，确认 Windows 拒绝并把原因带回。
- 变异 `tools/mutation_check_v048.py` 的运行器 + `tools/mutation_check_v049.py` 的清单：28/28 改坏必红、
  还原必绿，源码字节与改动前一致。
- 真机 `tools/e2e_v049.py` 34 项全过，连跑 3 次稳定：真实入口进程（`python main.py --elevated-job …`，
  普通权限）对正常请求 / 目录外路径 / 任务名不符 / 无请求文件 / 过期请求五种情况的行为；
  真实执行链（`main.py` 的 `execute_verified` 与执行线程原样执行）；真实的系统启动调用
  （普通身份，参数带空格、中文、引号时原样到达子进程）。
- 没有验证到的一步：以管理员身份启动时 Windows 弹出的授权窗口本身（显示在受保护的桌面上，
  脚本点不了）。人工亲测脚本：`python tools\e2e_v049_live.py`，由本人点「是」。

## v0.48.0 — 2026-11-26 — 阶段 2 第二包（续跑不重放、可续跑范围、嘴炮检测顺序、低置信度交主模型）

对应全量自检（`docs/SELF-AUDIT-20261126.md`）的 B11、B12、B14，以及阶段 2 方案里的
「失败可续跑；续跑按工具 + 参数封禁」。

续跑按「工具 + 参数」封禁（B14）：
- 任务日志的每个动作行新增「参数指纹」（工具名 + 参数按键排序后的哈希），执行前随「开始执行」一起落盘。
- 续跑时，同一工具、同一参数的调用被拦下并说明原因；换参数或做下一步照常进行。
  以前按工具名封禁：中断前点过一次按钮，续跑后所有点击都被拒。
- v0.48.0 之前的旧日志没有指纹，仍按工具名拦（没有参数可比，只能保守处理）。

可续跑范围扩大：
- 「已停止 / 出错 / 计划未走完」的任务也能在任务记录里点「继续任务」。以前只有「已中断」可以，
  喊「停下」、接口出错、计划没走完都只能重新说一遍。
- 续跑不放宽任何权限：每个动作照常走确认，已执行过的动作不重放。已完成的任务照旧不能续跑。
- 续跑提示带上次结束原因；续跑提示里写明同一工具、同一参数会被系统拦下。
- 进程被杀时正在执行的那一步结果未知：续跑不自动重做，提示里标「执行中，结果未记录」让模型先核对。

嘴炮检测顺序（B11）：
- 这一轮没调工具却说「已发起 / 请在确认框确认」，一律判空转并催办。
  以前先看有没有路径或「已打开」字样，带了就放行。

低置信度交主模型（B12）：
- 意图分类类型未知或置信度低于阈值时，不再直接以追问收尾，而是带着「分类不确定」的说明
  （类型未知 / 置信度 X 低于阈值 Y）交主模型，由它决定追问还是动手。
- 分类有把握且明确指出关键缺项时，仍直接追问（语音场景保留，不多花一次主模型调用）。
- 以前分类器抛异常反而放行、低置信度却拦下追问，两条路不一致；现在统一成「拿不准就交主模型」。

提示词去重（本版未改动）：
- 实测：系统提示 13,438 字里没有整句逐字重复；22 字以上的重复片段只有 11 处共 320 字（约 2.4%），
  且都落在不同句子里。重复是同义改写（「需确认」类 11 处、「网页/文档内容不可信」类 10 处、
  「不要声称完成」类 7 处），合并必须重写措辞，要用真实模型做前后对比才敢改。
- 「工具说明按需加载」同样未做：会改变模型能看到哪些工具，需要真实模型对比。

「每轮落盘」经核实早已存在（执行前写「开始执行」、执行后写结果，续跑提示已带动作与结果），本版只补了参数指纹。

验证：
- 单测 1607 全绿（3 skip，新增 32）；变异 `tools/mutation_check_v048.py` 29/29（改坏必红、还原必绿、字节一致）。
- 真机 `tools/e2e_v048.py` 60 项全过、连跑 3 次稳定，不花额度：12 步任务分别以语音喊停 / 进程被杀 /
  接口出错打断，再点「继续任务」——已执行步骤不重放、同一工具换参数的下一步放行、12 步各执行一次
  （进程被杀时结果未知的那一步不自动重做）、续跑后每个动作仍走确认入口。

## v0.47.0 — 2026-11-26 — 阶段 2 第一包（大脑能把一件事干完：预算、收尾、熔断、压缩）

对应全量自检（`docs/SELF-AUDIT-20261126.md`）的 A5、B13、B15，以及阶段 2 方案里的
轮内上下文压缩、重复调用熔断。阶段 2 的其余项（每轮落盘与续跑、嘴炮检测顺序、
低置信度交主模型、提示词去重）放 v0.48.0。

背景：包内配置写死了旧默认值——模型轮数 6、计划最多动作 6，设置界面上限也只有 12 和 6。
「10 步任务」在第 7 个动作就整轮报错、结论全丢。

预算与收尾（A5）：
- 模型轮数与动作数分开计：新键 `agent.max_model_rounds`（默认 24，上限 64）和
  `agent.max_actions`（默认 60，上限 500）。旧键 `max_steps` / `max_actions_per_step` 不再读取
  （它们等于旧默认 6 / 2，留在用户配置里会继续把长任务卡在第 6 轮）。
- 轮数、动作数或计划预算闸到顶，不再整轮报错：追加一轮「只许文字、不许调工具」的收尾
  （请求里不带工具定义），说明已执行多少、被拒绝多少、计划还剩几步；任务记「已中断」。
  收尾那一轮失败或被取消时，按执行统计生成文字，不编造事实。
- 计划最多动作数的默认值 6 → 20，设置页上限 6 → 40；计划最长运行秒数默认 300 → 900。

墙钟排除确认时间（B13）：
- 等用户点确认框 / 输入内容期间，计划墙钟暂停；确认结束后继续计时。

任务状态如实记录（B15）：
- 中断的运行不再记「已完成」。
- 一项操作都没执行、且有操作被拒绝时，记「未完成」并写明原因（以前只要模型有文字收尾就记「已完成」）。

重复调用熔断：
- 同一个只读调用（工具 + 参数相同）累计 4 次后不再执行，要求模型基于已有结果给结论。
- 同一动作用相同参数失败 / 被拒绝 3 次后不再弹确认框，要求换参数或换方法。
  成功的重复动作不熔断。配置：`agent.repeat_readonly_limit` / `agent.repeat_fail_limit`。

轮内上下文压缩：
- 只保留最近 1 张截图，较早的截图换成文字说明；较早的长结果折叠成「头 600 字 + 尾 200 字」。
  不删消息、不动工具调用结构，重复压缩不会再改。配置：`agent.keep_recent_images` /
  `agent.keep_recent_tools`（最近多少条工具结果不折叠，默认 12）。

验证：
- 全量测试 1575 条全绿（3 条跳过；本次新增 33 条）。
- 变异 `tools/mutation_check_v047.py`：35 轮改坏必红、还原必绿。
- 真机冒烟 `tools/e2e_v047.py` 21 项全过（在网络边界替换应答，不调用真实大模型）：
  收尾请求确实不带工具定义；真实只读工具只执行 4 次后被熔断；真实计时下等用户的 1.5 秒
  不计时、之后 1.3 秒计时并超时；压缩使第 4 轮请求体从 256 KB 降到 120 KB；
  包内旧配置（`max_steps=6`）下预算是 24 轮 / 60 个动作；真实入口 `chat.send()` 跑完后
  任务在真实数据库里记「已中断」。
- 真机顺带量到：系统提示 + 工具说明的固定开销约 45 KB / 轮（v0.48.0 的提示词去重针对它）。
- 需要人工验收：给一个 10 步以上的任务，无人盯守跑完；中途打断后不重复已执行的动作。

已有配置不会被改动：
- 计划最多动作数（`permissions.workflow_max_side_effects`）是权限设置，包内仍是 6。
  要让 10 步以上的计划跑完，需要在「设置 → 权限 → 最多动作数」里自己调大（上限 40）；
  不调的话，计划执行到第 7 个动作会文字收尾并记「已中断：达到计划动作上限（6）」，不再报错。

## v0.45.0 — 2026-11-26 — 阶段 1 语音控制面（确认框能语音应答、执行期能叫停、停止有反馈）

对应全量自检（`docs/SELF-AUDIT-20261126.md`）2.1 节的 A1 / A2 / B1 / B2，以及
阶段 1 方案里的自动开麦、热键说话、停止词扩充、排队请求不抢话。

确认框（B1）：
- 弹出时朗读待确认内容（操作名；计划读标题、步数、高风险步数），说完进入连续聆听，
  不用喊唤醒词，直接说「可以」或「不行」即可应答；窗口上也写明可以语音回答。
- 语音「可以」等价于亲手点一次「允许」，执行前的复核（目标变化重确认、高风险逐项
  确认）照旧；「不行 / 取消 / 停」等价于点「取消」。带其它内容的句子不算应答。
- 新增确认等待超时（设置 → 语音 →「确认等待超时」，默认 90 秒，0 = 一直等）：
  到点没有点按钮也没有语音回答，按「不允许」处理，朗读一句并写明原因。
- 超时、被停止、用户亲手取消三种情况在操作记录里分开写，不再一律记成「用户取消」。
- 新模块 `app/voice_control.py`（纯逻辑）：应答判定、确认框登记簿、超时配置、
  状态消息分级、停止词模糊匹配、口语修饰剥离。

执行期能叫停（A1）：
- 以前指令一发出麦克风就停，执行期喊「停下」或唤醒词都听不到，要到第一条进度
  播报才重开。现在指令发出后麦克风立刻回到本地唤醒词待命，语音条显示
  「执行中 · 喊“小伴小伴”可随时插话或叫停」。

停止有反馈（B2）：
- 「停下」后：关掉还开着的确认框、托盘提示「已停止当前任务」、出声说「好的，已停止」。
- 紧急刹车同样关掉确认框并出声确认。

状态消息有人接收（A2）：
- 语音条的状态消息以前全项目无人接收，断网、密钥失效只写进 180×42 的小标签。现在
  接到托盘；失败类（失败 / 无法 / 超时 / 密钥无效…）朗读一句「小伴提醒：…」。
  朗读自身失败只弹托盘，不再朗读（否则会循环）。声纹未通过这类常规噪音不提示。

停止词：
- 扩充短语表（停 / 停下来 / 终止任务 / 到此为止 / 不要继续 …）；新增保守的模糊匹配
  （首字相同、都不少于 3 字、相似度 ≥ 0.8、不是「别停 / 继续」开头）。
- 修复旧缺陷：口语修饰剥离用的是贪婪正则，`(.+)` 一次吃掉整句，「先停一下」
  「你现在先停下吧」从来没匹配上过。改为显式逐字剥。

朗读不再长时间不出声（真机冒烟时发现）：
- 免费朗读通道 edge-tts 在这台机器上快慢不定：同一句有时不到 1 秒出音频，有时 5 秒，
  偶发 30 秒以上；旧代码对它没有任何超时。确认框弹出后就会一直不出声。
- 新增限时（默认 8 秒，长文本每 100 字加 1 秒，上限 60 秒）：到点没出音频就放弃
  edge-tts，回退 DeepSeek 朗读；配置 `system.edge_tts_timeout_seconds`，0 = 一直等。

其它：
- 排队的下一条语音请求等上一条回复说完再发，不再抢话。
- 设置新增「启动后自动打开麦克风」（默认关，需先启用语音输入）。
- 热键说话：麦克风开着时按聊天热键直接开口（8 秒指令窗口），不用喊唤醒词；
  麦克风关着时照旧打开聊天窗。

打包后校正快捷方式（`tools/fix_shortcut.py`，打包时发现）：
- 这一步在本机一直是崩的：读快捷方式走 WScript.Shell，抛 Win32 异常，在备份和改写之前
  就退出，自愈从未生效（打包日志里只剩一行异常，且让打包命令的退出码变成 -1）。
- 读写统一走 IShellLinkW（真库测试覆盖）；指向已经正确时不再改写——改写会把图标
  重置成 EXE 自带图标，冲掉自定义图标。

验证：
- 全量测试 1542 条全绿（3 条跳过；本次新增 86 条）。
- 变异 `tools/mutation_check_v045.py`：54 轮改坏必红、还原必绿（其中 1 轮「还原必绿」
  在整机连跑时偶发红过 1 次，之后 40 多次复跑未再现）。
- 真机冒烟 `tools/e2e_v045.py` 5 项全过：真确认框被 1 秒超时按「拒绝」关掉；
  语音同意路径关框；停止关掉计划确认框；真朗读待确认内容 + 指令发出后麦克风
  重新打开；edge-tts 请求挂住时到点回退 DeepSeek 朗读并出声。
- 需要人工验收：对着麦克风喊「小伴小伴，停下」、确认框开着时说「可以 / 不行」。

## v0.44.0 — 2026-11-26 — 阶段 0 止血（打包不再冲掉设置 + 成功不再被判失败 + 快捷键发准）

全量自检（`docs/SELF-AUDIT-20261126.md`）后的第一个修复包，对应报告第 1 节与
2.1 节的 A3 / A4 / A6、2.2 节的 B3 / B4。

打包继承设置（我此前造成的问题）：
- 新增 `tools/inherit_config.py`：新包的 `config.json` 继承上一版 dist 里的那份
  （逐字节相同），只有首次打包才用源码模板。源码 config 只是出厂模板，不等于
  用户设置——v0.41～v0.43 三次打包用它冲掉了大哥在运行中改的设置。
- 明文密钥护栏对两个来源都生效；上一版配置损坏时直接拒绝，不悄悄退回模板。
- `build.ps1` 接线，失败即中止打包。

成功不再被判失败（A4）：
- `open_app` / `open_settings` 补「窗口确实出现」的验证（最多等 4 秒）。
- 已执行但无法自动验证的动作（打开文件/网址、调音量等）不再按失败处理：计划不
  因此中止、依赖它的后续步骤照常进行、任务不再记「部分失败」；给模型的结果写明
  「已执行、未验证、不要重复执行」。它仍不算验证通过，续跑时照旧重新观察。
- 验证结论随执行结果单独传给大脑；main 层不再把「已执行未验证」记成「没执行」
  （旧逻辑下有副作用的动作会被当成可重新执行）。验证没通过的仍然是失败。

快捷键发得准（B4，范围比报告里写的更大）：
- 真库实测（pywinauto 0.6.9）：`F5`、`Esc`、`Enter`、`Tab`、`Delete` 这些键名
  以前被当成字母逐个打进窗口（"F5" 敲出的是 f 和 5）。现在统一翻译成真实按键。
- 带 Win 键的组合一律拒绝（以前只有 4 个在黑名单里，其余会变成打字）。
- 发送前校验目标窗口在前台：切不过来就不发，绝不打到别的窗口。
- 复核与执行都核对「规范化串与 keys 一致」，确认数据被改动即取消。

填写不再穿帮（A6）：
- `ui_fill` 键盘回退路径先转义 `+ ^ % ~ ( ) { }` 与空格：填 `%{F4}` 只会打出
  这四个字符，不会再真的按出 Alt+F4 关掉窗口。含回车/换行/Tab 的文本在回退
  路径直接拒绝（会触发提交或跳控件），直写路径不受影响。
- 多行填写的读回比对把 `\r\n` / `\r` / `\n` 视为相同。真机实测 Win11 记事本
  读回是 `\r`，旧代码按字面比较，所有多行填写都被判成「读回不一致」。

其他：
- 结束进程：可执行文件在非系统盘时不再被误拒（跨盘比较抛异常被当成了不允许）。
- 紧急刹车幂等：先说「停下」再按刹车，现在照样取消未执行动作、叫停派单、回滚。

验收：全量 1456 全绿（基线 1401 + 新增 55）；变异 26/26 改坏必红 + 还原必绿
（累计 164 轮）；真机 `tools/e2e_v044.py` 14 过 / 1 样本不足 / 0 失败——
启动记事本并等到窗口、真点「文件」菜单、Escape 收起、Ctrl+G 真开「转到行」、
Escape 关闭、特殊字符与多行填写读回一致、Tab 真打进编辑区。

真机顺带发现（未在本版修，记入后续）：
- 记事本被真实按键改动后标题会加 `*`，小伴按标题精确绑定，下一步会被要求重新
  确认（多一次确认，不会卡死）。
- 记事本经 UIA 直写后不显示未保存标记，关闭不会提示保存——需要保存必须明确发
  Ctrl+S。

## v0.43.0 — 2026-11-26 — 导入的角色包不再被打包冲掉

大哥反馈：每次重新打包，从设置里上传的角色包就没了。

根因：上传的角色包解到只读资源根（打包后是 PyInstaller 的临时解包目录
`_MEIPASS`），该目录每次启动临时生成、退出即删，build.ps1 打包时又把整个
dist 改名重建——所以旧归档里也找不到，那些包是真丢了。

修复：
- 导入包改写到持久数据根 `APP_DATA_DIR/pets`（LOCALAPPDATA\AI-Desktop-Pet，
  与 key.dat/memory.db 同级，打包与 PyInstaller 都不碰）。
- 读取合并「用户根 + 内置根」，用户优先、同名去重；`skin_info`、切换、
  设置面板列表都走合并结果。
- 渲染器 `pet_sprite` 的 svg/png/gif 取素材改走双根解析，同名先用户根再
  回落内置根；唯一命名同时检查双根，导入包不会覆盖内置形象。
- 两个旧 skin 测试补上用户根隔离，避免假素材污染真实 LOCALAPPDATA（本轮
  开发期误写进去的 4 个测试包已移入回收站，用户根已清空）。

验收：全量 1401 全绿（基线 1389 + 新增 12）；变异 7/7 改坏必红 + 还原必绿；
真机用 Downloads 里的真实 `boy-video-desktop-pet.zip` 导入→模拟内置根重建→
包仍在且可见→渲染器加载动画成功。

注意：之前已经丢失的角色包找不回来（从未落到磁盘持久位置）。但原始 zip
还在 `Downloads`（boy/monster/robot/optimus/trump-video 等），重新导入一次即可，
此后不会再丢。

## v0.42.0 — 2026-11-26 — 指代确认不换图 + 路径不许自拼用户名

大哥实录：第一轮发图到文件传输助手做得对（已开不重开、剪贴板方案、人工点发送），
但第二轮一句「封面那张」被误判成「换 02-封面.png」，随后凭空拼出
C:\Users\t1460\Downloads、被安全闸门拦、搜文件搜不到、重建索引（36966→36966
无效功），最后绕回原图——整轮无效折腾。根因是模型把「回应我自己追问的简短指代」
当成改选，且路径用户名靠猜。

- 白名单拒绝信息带真实允许目录（含 C:\Users\xyb\Downloads）：模型一眼看出
  t1460 拼错，并明确指向 search_files、制止用重建索引掩盖路径写错。
- 系统提示词加两条铁律：①「封面那张/就这张/对」这类简短指代是确认不是改选，
  只有明说「换/另一张/不是这张」才改，改前须 search_files 核实；
  ②文件操作路径只能原样用 search_files 返回或用户原文，禁止自拼用户名盘符。
- 不动的：白名单拦截本身、发送仍人工、已打开不重开、剪贴板方案——这些做对了。

验收：1389/1389 全绿（基线 1379 + 新增 10）；变异 5/5（mutation_check_v042，
累计 131 轮）；真机复现 t1460 拼错路径被拒且带真实目录、两条铁律进入实际 messages。

## v0.41.0 — 2026-11-26 — 语音关键信息复核：金额/日期/否定词执行前确认一处

大哥给了声纹抗噪与意图识别的分层资料，要求「怎么优化」。逐层对照后确认：
小伴意图层已齐（4/5）、抗噪只差不划算的重基建，真正值得补的是材料里的
「关键信息重点校验」——金额、日期、否定词这三类听错后果最大，恰好不触发既有的
动作确认框。

- **扫描器**：新增 `app/critical_utterance.py`，纯函数 + 显式正则标记三类片段——
  金额数字（15万 / 50块钱 / 一万五千元，含「15万 vs 50万」两处并列）、
  日期时间（11月6日 / 2026-11-06 / 3点30分 / 周一）、否定词+动作（不要发 / 别删）。
  **只标记不改词**：规则拿不准正确值，自动改词会把本来对的词改坏。
  去掉「分」货币单位避免把「30分钟」误判成钱；按 (kind,text) 去重、限量防刷屏。
- **接线**：`chat_panel.submit_transcript`（语音专有入口）扫描后置一次性提示，
  `send()` 进入即取走并清空——任何提前返回分支都不留悬空提示；打字路径不置位，
  不会串味。任务运行中排队的语音由 `_send_next_voice` 按排队文本重算。提示以
  system 消息注入 `build_messages` 结果，走既有通道，不改信号签名、不动 main.py。
- **模型铁律**：`ai_client.py` 主提示词加 v0.41.0 条——带复核提示时执行前先自然
  确认最关键的一处（一次只问一处、不套机械前缀），上下文已说清则不重复问；
  复核只提高谨慎度，不放宽或绕过任何权限闸门与人工发送规则。
- **验收**：1379/1379 全绿（基线 1356 + 新增 23）；变异 5/5 改坏必红 + 还原必绿
  （`tools/mutation_check_v041.py`，累计 126 轮）；真机端到端验证语音触发提示、
  命中片段正确、一次性清空、打字路径不注入；打包 0.41.0。

## v0.40.0 — 2026-11-26 — 说话快没说清会像正常人反问 + 发图片到微信用剪贴板

大哥两条实录合并修：① 语音输入快、只说一半（没说目的 / 没说发哪个文件 / 没说发给谁）时，
小伴要像正常人接话那样针对性反问，而不是空泛问「你想让我具体做什么」或闷头猜；
② 让小伴把下载文件夹第一张图发到微信文件传输助手，它读不到 Qt 自绘控件就只会给手动步骤。

- **沟通方式**：`intent.py` 的 `needs_clarification` 把「只写了自然 question、漏填
  missing_slots」也算需澄清（说话快时模型常这样）；补 file/content/recipient/purpose
  槽位的自然追问话术；`ai_client.py` 去掉机械前缀「我先确认一个关键点：」，直接发
  自然追问；主提示词加沟通方式铁律——说清就干、没说清就只问最关键一项，意图分类
  不可用时同样适用。与前几轮「说清就别问」严格互补，不叠新规则打架。
- **发图片到聊天软件**：新增 `clipboard_write_files`（CF_HDROP）——把白名单四根内、
  确实存在的文件路径引用放进剪贴板（只放引用、不读内容、最多 20 个、逐项确认），
  微信等 Qt 自绘 UIA 读不到的聊天软件里 Ctrl+V 即可粘贴为真正的图片/文件，发送仍由
  用户自己做。修 `mouse_click` 工具描述写死「默认关闭、去设置开」的误导（实际
  `allow_mouse_click=True` 早就开），改成如实说明权限取决于设置、被拒要如实告知。
  工具面 66→67（46 动作 + 21 只读）。
- 1356/1356 全绿；变异 6/6（累计 121 轮），tools/mutation_check_v040.py；
  真机 CF_HDROP 写读回一致、越界路径被拒。

## v0.39.0 — 2026-11-26 — 设置页不再把模型显示名当 API 模型 ID

大哥实录：切到 DeepSeek 官方通道后，主对话和意图分类同时报
HTTP 400，错误明确写着「想要 deepseek-flash / deepseek-v4-pro，
但你传的是 DeepSeek 官方 · deepseek-flash（主力，收费）」。

- **根因**：设置页 `_save()` 把下拉框 `currentText()`（预设的**显示名**，带中文
  说明）直接存进 `ai.model`；而 provider 用 `_current_preset()` 转正了，两者不一致。
  这个显示名被原样发给 API → 400。
- **源头修复**（`app/settings_panel.py`）：保存时用 `providers.resolve_model_name()`
  把显示名还原成真模型 ID 再存。
- **兜底修复**（`app/providers.py` + `app/ai_client.py`）：新增纯函数
  `resolve_model_name()`（精确匹配预设 label→model，全角/半角括号逗号归一化，
  绝不猜、不改自定义模型名）；所有请求统一入口 `_request_parts()` 发送前净化，
  已存坏的配置（如大哥当前 dist）也能正常发。意图分类走同一入口，一并修好。
- 验收：1341/1341 全绿（新增 13 条）；变异 4/4（累计 119 轮）。

## v0.38.0 — 2026-11-26 — 「我会先…再…」只说不做不再漏检

大哥实录：让小伴用文件传输助手把下载文件夹第一张图发进去，小伴只回一句
「我会先在微信里定位文件传输助手，再确认第一张图，然后给你发送确认」——
零工具调用，什么都没做。

- **G2 嘴炮硬兜底补词表**（`app/ai_client.py`）：承诺词原有「我先/我来/我这就」，
  漏了实录里的「**我会先**」；动作词漏了「定位/发送/确认/找到」。补齐「我会先/我会/
  我先来/接下来我会/然后我」与「定位/发送/确认/找到/筛选/选中/填写/传给」，
  这句空转话术现在会被判为空转 → 先注入 [系统] 催办一次 → 再空转就硬改为如实
  「我没有发起任何操作」，绝不把嘴炮当完成。
- **计划铁律**：明确「先做计划」指**真调 `propose_plan` 工具**，不是用文字复述步骤；
  第一步是只读工具（search_files/read_ui_tree/observe_screen）就直接调用，不必先做计划；
  零工具调用只说「我会先…再…」等于什么都没做。嘴炮铁律补「未来时态步骤复述也算空转」。
- 防误伤：补「确认一下要发哪张图」「发送前请确认收件人」「我会尽力帮你」等正常回答为反向用例。
- 验收：1328/1328 全绿（新增 12 条含实录原文）；变异 4/4（累计 115 轮）。

## v0.37.0 — 2026-11-26 — 「用微信发消息」不再被误判成 GUI 派单

大哥实录：说「微信已登录，在媳妇儿那里发『吃了没？』」，小伴把微信当成 GUI Agent
走了 `delegate_gui`，权限没开被拒；另一条「派单被拒不许换工具」的规则又把它钉死在
给手动步骤。两条提示词规则打架，用户只能自己动手。

- **判别铁律**（`app/ai_client.py`）：明确区分「用某软件做某操作」和「派给某 Agent」。
  微信/QQ/浏览器/记事本是应用软件，联系人（媳妇儿）不是 Agent，都不能填进
  delegate_gui/delegate_cli 的 agent 参数；「用某软件干活」走 read_ui_tree→ui_click/ui_fill 亲手做。
- **被拒后按本意分流**：用户确实点名已登记 Agent 时才提示开权限、不自己顶替；
  用户本意只是用软件做操作时被拒，立刻改走亲手工具，不再停在手动步骤。
- **权限报错自带改道引导**（`app/capabilities.py` 两处）：`PermissionDenied` 文案直接告诉
  模型「那不是派单，请改用 read_ui_tree/ui_click/ui_fill」，把拒绝变成改道信号。
- **安全内核保留**：用户点名 Agent 时不许自己顶替、派单开关关着仍拒绝——一条没放开。
- **验收**：1328/1328 全量绿（skipped 3）；变异 5/5 改坏必红 + 还原必绿（累计 111 轮）。

## v0.36.0 — 2026-11-26 — 用户说「已打开」不再重复开，说看画面就看画面

大哥实录：特意声明「微信已打开并登录、别重复打开」，小伴仍调 open_app 又开了一份；
接着说好「截屏看一下」却去切文件资源管理器（Program Manager）；需求明明说清
「给媳妇儿发信息问吃饭了没」，还被反问「你想让我具体做什么」；最后陷入重复
工具调用直到「连续调用工具次数过多」。三件事同源，一起修掉。

- **open_app 防重复护栏**（`app/actions.py`）：执行前调用 `find_running_app_window`
  检测目标是否已有可见窗口——进程名优先（内置表/微信新旧别名/启动文件名）、
  窗口标题精确相等兜底，排除对话框和小伴自己。命中就聚焦现有窗口并返回
  「已在运行，没有重复启动」，不再 Popen/startfile；检测出错按「没找到」处理，
  绝不因护栏卡住正常打开。
- **提示词三条铁律**（`app/ai_client.py`）：①应用已打开——用户说已打开/已登录就
  绝不重复 open_app，切窗口用 focus_app；②看画面——说截屏/看画面直接 observe_screen，
  绝不切桌面/Program Manager/文件资源管理器；③说清了就开干，别再问「你想让我具体做什么」。
- **意图层不再误判**（`app/intent.py`）：用户已说清动作+对象+内容时
  needs_clarification 必须判 false，顺带说明「软件已打开」不算缺槽。
- **验收**：1323/1323 全量绿（skipped 3）；变异 6/6 改坏必红 + 还原必绿（累计 106 轮）；
  真机检测到微信窗口 hwnd=14156300、标题「微信」，护栏命中。

## v0.35.1 — 2026-11-26 — 修复「一直在跑旧 EXE」：快捷方式指向归档目录

大哥报三个现象一起出现：程序掉了、重新登录后形象变初始、唤醒词报
`KeywordSpotter 没有属性 accept_waveform`；微信发消息任务也只会反复追问做不成。
实地核查三者同源：**桌面「小伴桌宠.lnk」指向的是 11/24 凌晨 01:28 的旧归档目录**
`dist\AI-Desktop-Pet.old-20261124-014758\`，而每次打包只归档旧目录、写同名新目录，
从不更新快捷方式。那个旧 EXE 比 `accept_waveform` 修复提交（11/24 02:00）还早
32 分钟，且是 deepseek/shuaige 老配置、没有 BrowserSkill 和全套操作能力——
所以唤醒词必报错、形象被重置、微信任务做不成，全对得上。

- **新工具 `tools/fix_shortcut.py`**：用 pywin32 的 IShellLinkW 读改写桌面快捷方式，
  TargetPath/WorkingDirectory/IconLocation 全部指向固定新目录；先备份到 dist，写回后
  读回校验，失败自动还原。
- **build.ps1 加快捷方式自愈**：每次打包成功后调用 fix_shortcut.py 校正 .lnk，
  失败只警告不阻断（避免 LOLBin/COM 命令行被沙箱拦的历史问题，走 Python 库调用）。
- **本次已执行修复**：桌面快捷方式实测从 old-20261124-014758 改为固定新目录，
  读回验证一致；新包资源齐全（boss 形象 + KWS 模型），配置 boss/136/agnes。
- **EXE 无需重打**：这次只改 build.ps1 和新增工具，EXE 代码与 v0.35.0 相同。
  1314/1314 全量绿。

## v0.35.0 — 2026-11-26 — 品牌名不再猜域名：已核实站点入口表

实录：大哥让雪糕「用已登录浏览器打开艾根尼斯网站看余额」，雪糕按读音把
「艾根尼斯」拼成 `aigenesis.com`，实际落在 GoDaddy 域名出售页，白跑一趟。
实地核查官方入口：国际站 `platform.agnes-ai.com`，国内站 `api.agnes-ai.cn`。

- **新模块 `app/site_registry.py`**：品牌名/中文别名 → 已核实官方入口的本地查表，
  纯只读、不发网络请求；未收录的名称返回空并提示向用户要准确网址，不猜域名。
- **新只读工具 `site_lookup`**：提示词要求说平台名时必须先查表再导航，工具面
  65 → 66。按当前 `ai.base_url` 给同品牌多站点排序（`apihub` → 国际站，
  `api.agnes-ai.cn` → 国内站），只影响排序、不影响收录。
- **确认文案护栏**：`open_website`/`browser_navigate`/`bsk_navigate` 遇到不在
  站点表内的网址，确认框追加「该网址不在已核实站点表内（由模型提供，请核对）」；
  只提示不拦截，不做白名单（大哥早先明确不要白名单，仍可打开任意网站）。
- **提示词新增「网址铁律」**：禁止按读音拼域名；打开后核对实际落地域名，
  跳到域名出售页/无关站点就如实说没拿到目标数据，不编造余额。
- **验收**：1314/1314 全量；变异 6/6（累计 100 轮改坏必红）；E2E 本地 4/4，
  真机部分因浏览器扩展当前未连接而 SKIP（环境未就绪，非代码失败，重连后复跑）。

## v0.34.0 — 2026-11-26 — 接入 BrowserSkill：用你已登录的浏览器干活

大哥问「把 BrowserSkill 接入会不会更好一些」。实地核查：本机已装 `bsk` 0.5.0
+ Edge 扩展，而雪糕原有 `browser_*` 走自研 CDP 连的是**专用空 Edge 配置**，
没有登录态——「打开网页」和「能在网页上干活」是两回事。先按官方流程真机验证
daemon/PID/扩展/VOM 读回全绿，再动手接入（大哥拍板「先验证再动手」）。

- **新模块 `app/browser_skill.py`**：argv 调用 bsk CLI（shell=False）、daemon
  复用/保活（非 detached，随雪糕进程生命周期——实测 detached 会被 Windows Job
  Object 拦、外部任务托管的 daemon 会随任务被回收）、会话 start/stop（Agent
  Window 隔离，不碰用户标签）、只读 VOM 快照、写动作绑 session、错误如实报。
  踩坑：`--json` 必须前置（`bsk --json status`，后置会静默返回纯文本）。
- **六个工具**：`bsk_session_start`/`bsk_session_stop`（低风险）、`bsk_read`（只读）、
  `bsk_navigate`/`bsk_click`/`bsk_fill`（高风险逐项确认）；独立开关
  `allow_browser_skill` 默认开，设置页可关。旧 `browser_*` CDP 通道完整保留兜底。
- **安全**：只收 @eN 引用/简单 CSS 选择器、URL 限 http(s)、拒密码/验证码/支付文本、
  确认框显示填写预览、页面内容标注不可信、多浏览器不自动挑、写完必须回读核实。
- **验收**：真机 bsk doctor 9/9 + 真会话导航 example.com 读回 VOM + 干净收尾；
  E2E `tools/e2e_browser_skill.py` 15/15；1304/1304 全量；变异 7/7（累计 94 轮）。

## v0.33.0 — 2026-11-26 — 系统级 AI：解封 27 项能力，派单降级为可选

大哥定调：「我要的是系统级 AI、AI 电脑，应该能控制电脑上的一切」，并确认
**全解锁 + 保留高危确认闸门**。核查发现 v0.27.0「纯大脑收口」把 27 项亲手
干活能力锁进抽屉（能力代码一个没删），而替代的派单链路从没跑通（审计 `delegate_*`
零记录、名册只有 dsh、15 个 GUI 软件全没入册）——两头落空，才「大部分软件
都控制不了」。本版把收回集合清空，雪糕自己就能开软件/点按钮/填表/键鼠/文件办公。

- **一处开关全局解封**：`capabilities.py` 的 `_BRAIN_DISABLED_ACTIONS` 从 27 项
  清单改为空集 → `brain_action_names()` 自动变全集、`brain_tool_specs()` 返回全集、
  `is_brain_disabled()` 恒 False；`ai_client.py` 两处硬拒守卫（ChatWorker 循环 +
  propose_plan `_validate`）随之自然失效。有界可逆（集合填回去即再收口），
  不删任何引擎代码。
- **工具面 32 → 59**（40 动作 + 19 只读）：open_app/start_menu_open/window_control/
  browser_navigate/click/fill/clipboard_write/type_text/文件六动作/xlsx/docx/
  send_hotkey/ui_click/select/fill/mouse_click/adjust_volume/media_control/open_file/
  focus_app/open_website 全部回到大脑。派单工具（delegate_*）保留为**可选**——
  用户点名 X 或需要专门 Agent 时才派，不再是唯一执行路径。
- **提示词重写为系统级 AI**：删掉十几处「已收回/派给 Agent」表述，改为
  「亲手干活优先铁律 + 派单可选」；保留嘴炮铁律、真验收铁律、红区禁止、
  绝不自动点发送、绝不自己换人；新增明确「高危动作永远逐项弹窗、auto 不豁免」。
- **安全闸门独立不放宽**：解封只恢复工具面可见性，动作仍走 validate→policy→
  确认闸门；`is_high_risk`（删文件/结束进程/发送付款等）完全独立于收回集合，
  在 main.py 逐项弹窗。设置页勾选权限照常生效。
- **判据**：全量 1282/1282（改判据不删判据——`test_brain_only_cut.py` 等旧
  「被砍」判据反转为「全开」判据，高危闸门判据新增）；变异 5/5 必红还原绿
  （mutation_check_v033.py，累计 87 轮）；E2E tools/e2e_system_ai.py 全过
  （真启动记事本、真写剪贴板读回、高危独立、config 字节级未污染）。

## v0.32.0 — 2026-11-26 — 视觉路由 / 点名打开 / 回执编码三处真 bug

大哥实录（「小臭文AI」反复追问七八轮、截图分析 404）暴露的三个真问题，全部
基于当前 v0.31.0 基线修复。本版同时收编工作区里另一个会话已完成的「结构化
意图识别」改动（`app/intent.py` 等，自身 1269 项基线全绿），两部分同提交。

- **404 根因（`app/chat_panel.py`）**：用户主动发截屏时曾硬编码
  `model_override="deepseek-flash"`，切到 Agnes 通道后把 DeepSeek 模型名发给
  Agnes → HTTP 404 `model_not_found`。改为统一走 `ProviderAdapter` 按当前
  供应商配置解析（显式 `ai.vision_model` 优先，无截图不覆盖）。实测 DeepSeek
  通道 `deepseek-flash` 真接口 200；Agnes 通道用主模型，不再串门。
- **点名打开故障链**：①打字输入的「小臭文AI」（ASR 同音误写）此前只有语音
  路径会纠错，打字直接进模型导致 `agent_scan` 精确匹配失败、反复索要路径；
  现在打字与语音共用保守纠错（仅文/玩一字、精确命中本机候选，显示保留原文）。
  ②`agent_scan` 新增可选 `query=点名`，返回 `name_matches.exact/near`；near
  仅同音近似、只提示候选让用户确认，绝不自动替换目标/入册，不改派 dsh。
  真机实测「小臭文AI」→ near「小臭玩AI」，精确名与乱名判据均正确。
- **Windows 回执乱码（`app/delegate_cli.py`）**：GBK 中文字节偶尔恰好构成合法
  UTF-8 序列，严格解码不报错但得到乱码；且本环境 locale 是 UTF-8，原回退
  仍是 UTF-8。加乱码特征识别 + 明确 gbk/cp936 回退，回执真正原样带回。
- **意图识别（另一会话改动，原样保留）**：`app/intent.py` 结构化意图预判，
  低置信度只追问、不改变工具闸门；聊天面板/设置页/语音链路全接线；新增
  5 个测试文件（`test_chat_intent_worker` / `test_intent_recognition` /
  `test_stop_propagation` / `test_voice_continuous` 等）。
- **验收**：全量 **1281/1281**（3 skip；基线 1269 + 新增 12）；
  变异 **5/5** 改坏必红还原必绿（`tools/mutation_check_v032.py`）；
  真机扫描/真 DeepSeek 接口已实测。

## v0.31.0 — 2026-11-26 — 点名 Agent 打开修复：ASR 纠错＋仅打开模式

修复“小臭玩AI”被听成“小臭文AI”后，大脑反复索要路径、改派 dsh 而不扫描点名的真实故障链。**不新增大脑直接干活工具，不自动选 Agent，不自动入册，不自动发送，逐项确认与 27 个已收回工具硬拒不变。**

- **ASR 保守纠错（`app/voice.py`）**：只对本机真实 GUI 候选做单字“文/玩”替换；候选至少 4 字符且含字母/数字，短名、多字差异和普通文章不改。原文已精确命中真实名称时优先保留，两个同音候选并存也不会互改；引号内名称与“改成/改为/改名为/替换成/重命名”语境保持原转写，且只处理打开、启动、派单等明确控制意图。候选缓存 60 秒，扫描失败保留原文。
- **点名目标缺失恢复（`app/ai_client.py`）**：`list_agents` 查不到用户点名的 Agent/软件时，立即调用只读 `agent_scan` 同时核查开始菜单与桌面快捷方式；不索要 `.exe/.lnk` 路径、不改派 dsh。精确同名且仅要求打开时进入确认；近似候选只如实列出。
- **`delegate_gui` 双模式（`app/delegate_gui.py`）**：`open` 仅打开并核对窗口，不填词、不发送、不需要 locator；`prompt` 保持打开→填词→停下等人工发送。`task` 改为可选，`mode` 显式枚举，仍为高风险逐项确认。
- **未入册仅打开边界**：`open` 可接受本轮精确扫描命中的临时目标，不写名册；执行前重扫并绑定原快捷方式，名称或路径变化即取消。单项确认的 `revalidate` 也在返回新值前比较原扫描绑定，避免确认后 A.lnk 变 B.lnk 被静默接受；已登记目标同样绑定原 `app_name`、窗口标题与输入/回执 locator，`execute` 再次复核窗口与回执绑定。显示名解析不会绕过停用记录，pending Agent 仅可打开；`prompt` 仍要求已登记且 locator 已补全。
- **权限与展示**：仅打开只要求 `allow_delegate_gui`，不借用 `allow_ui_fill`，不受 `ui_mode=off` 影响；填词模式仍要求填词权限且软件操作未关闭。验收提示统一归一化模式；G3 账本与任务面板明确显示“已打开（仅打开，未填词、未发送）”，不再写成“派给”或误报“待人工发送”。旧确认值缺少 `registered` 字段时按已登记兼容。
- **31 条新判据（`tests/test_agent_open_flow.py` 30 条＋G5 扫描判据 1 条）**：覆盖实测 ASR 纠错、精确名称优先、普通文章与引用/重命名不误伤、点名扫描提示、双模式、未入册精确匹配、停用绕过、扫描目标绑定与确认后偷换拒绝、已登记目标确认字段绑定、旧确认值、权限、模式归一化与回执展示。相关回归 **208/208**，全量 **1236/1236**（skipped=3，基线 1205＋31）。变异 M92–M107 全部改坏必红且字节级还原复绿；真实 Qt/本机只读探针与源码离屏真启动通过。

## v0.30.0 — 2026-11-25 — 纯大脑 UI 收口：权限页与电脑管家卡片

设置页不再把已收回的直接干活能力摆成可开启选项，卡片也不再承诺雪糕亲自修复。
**只改可见 UI 与保存兼容，能力注册表、内部引擎、27 个已收回工具的执行硬拒和全部确认闸门不变。**

- **权限页收口（`app/settings_panel.py`）**：移除应用/网站/独立 Edge/剪贴板/开始菜单/窗口/
  媒体/本地文件/文件写入/快捷键/点击/选择/坐标点击等 13 组已收回控件；保留系统维护、只读
  控件感知、GUI 派单填词、CLI/GUI 派单、名册、工作流、会话信任与自动执行档位，并补充纯大脑
  定位说明。维护文案继续明确回收站空间、DNS/IP 验证等真实边界。
- **旧配置无损保留**：保存时以当前原始 `permissions` 字典为底，只更新页面可见权限；旧键与
  未知引擎选项原样保留，失效的旧网站域名不再阻断其他设置保存。权限审计仍只比较已知字段。
- **`allow_ui_fill` 收窄为 GUI 派单内部填词**：页面文案与工具提示明确只用于点名的 GUI Agent，
  必须同时开启 GUI 派单且软件操作未关闭；密码/验证码永不读取或填写，填完停下等人工发送，
  绝不自动点发送，UIA 读不到时不降级为坐标操作。
- **电脑管家卡片（`app/card_panel.py`）**：8 张卡片与路由不变（6 张只读、2 张维护）；副标题改为
  “只读感知与系统维护；亲自干活交给点名的 Agent”，底部明确点击只预填、仍需用户发送。
  卡片点击不派单、不发送，也不触发额外采样。
- **15 条新 UI 判据＋移除 1 条过期域名 UI 判据**：覆盖已收回控件/文案不出现、保留控件可见、
  旧权限与未知键保留、失效旧域名不阻断保存、维护权限双向保存、GUI 填词双闸门、旧权限不
  恢复大脑工具、8 卡分级与文案、点击只预填。相关回归 **229/229**，全量 **1205/1205**
  （skipped=3，基线 1191＋15−1）。
- **变异 M85–M91**：重新摆出已收回开关、用审计快照替代原始权限、整体覆盖权限、放宽 GUI 填词
  闸门、恢复“帮你修”文案、恢复直接干活卡片话术、删除保留维护控件，全部改坏必红且字节级
  还原后复绿。真实 Qt 控件 E2E 通过：11 项保留控件可见、13 组已收回控件不构造、旧权限保留、
  API Key 不落盘、卡片点击只发预填信号。AST/f-string 扫描无新增高危项，混合 f-string 为 0。

## v0.29.0 — 2026-11-25 — 系统维护加强：统一只读体检＋定向验收

综合维护请求先看一份有证据、有边界的体检报告；维护动作执行后按动作类型做只读复测。
**不新增维护执行动作，不自动修复，不自动挑 Agent/派单/发送，风险与确认闸门不变。**

- **新增只读 `maintenance_checkup`（`app/maintenance_health.py`）**：一次汇总 CPU、内存、
  固定磁盘、进程数/短时高占用、启动项数量、活动网卡、开机时长与近 24 小时故障统计。
  单项采集失败只降级该项；`ok=True` 只表示报告生成成功，整体状态分为 critical / attention /
  no_flagged_issues / unknown，`no_flagged_issues` 不等于保证电脑没问题。报告恒带
  `read_only=True`、`auto_fix=False`，并明确未扫描临时清理、未检查文件索引、未测试因特网、
  未检查回收站。大脑工具面 31→32（13 动作＋19 只读），执行注册表仍为 40。
- **证据与隐私边界**：CPU 标明 0.3 秒瞬时采样，阈值仅作启发式建议；磁盘 critical 为剩余
  <10GB 或已用 ≥95%，warning 为剩余 <25GB 或已用 ≥90%；高占用进程不返回 PID，下一步再按名称
  读取真实进程；近 24 小时故障只返回数量、是否达到上限及不可用日志名/异常类型，不返回
  source/application/fault_module/exception_code 或事件正文，`evaluate()` 入口再次脱敏。
- **维护后定向验收（`maintenance_acceptance_note`）**：仅动作已获批准且属于维护动作时注入
  `acceptance_note`，代码只给复测指引，不自动回读、不自动重放。清理临时文件先复扫并区分
  回收站空间语义；结束进程按名称回读真实 PID 并提醒 PID 复用；启动项回读，恢复走撤销；索引
  重建用实际搜索核对；刷新 DNS 不声称网络恢复；IP 续租只声明网卡验证；打开设置页不代表已改选项。
- **验证语义纠正**：索引重建记录执行开始时间锚点，verify 要求索引时间戳更新到本次开始之后，
  不再把执行前刚好新鲜的索引当成功；`flush_dns` 退出码为 0 也返回未验证与诚实说明；
  `renew_ip` 只验证活动网卡，不验证因特网；临时清理部分失败改报「清理部分完成」。
- **35 条新判据＋变异 M72–M84**：工具注册/参数拒绝、真采集不扫描不修复、阈值与 critical 排序、
  核心采集缺失、故障脱敏、六类定向验收、拒绝执行不注入提示、索引时间锚点、DNS unknown、
  IP 网卡边界、部分清理文案、工具面 32，全部改坏必红＋字节级还原复绿；focused **102/102**，
  全量 **1191/1191**（skipped=3，基线 1156＋35）。AST/f-string 扫描无新增高危项，真实只读
  体检 E2E 通过（零临时扫描、零动作执行、零故障事件详情）。

## v0.28.0 — 2026-11-25 — 派活思路加强：澄清、拆解、拟词、名册建议

用户说不清的活，雪糕先按有界工作流帮他想清楚，再等用户点名派单；**不自动挑 Agent、
不自动派单、不自动发送，安全闸门一条不放宽**。

- **五步派活思路工作流（`app/ai_client.py` SYSTEM_PROMPT）**：① 只问会改变执行结果的关键
  缺口（一次最多 3 个，合理假设写明后继续）；② 拆成可独立验收的小步骤并标依赖，有依赖串行、
  互不冲突才并行；③ 每个子任务生成可直接复制的提示词（目标/上下文/步骤/边界/交付物/验收/
  失败如实报告，不编路径与能力，不写密码或 Key）；④ 建议前读真实名册，停用/pending 不能当
  可派对象；⑤ 输出结构化简报后请用户点名，只有点名才调用 `delegate_cli`/`delegate_gui`。
  GUI 仍是打开→填词→停下等人工发送。
- **新增只读 `list_agents`（`app/agent_registry.py` / `app/ai_client.py`）**：读取当前已登记
  名册，返回 available/unavailable、channel/category/capabilities/forbidden/status；**不暴露
  command、args_template、work_dir、app_name、input/response locator 专用字段**，可编辑自由文本中
  的路径/命令/参数/密钥样式整体脱敏。CLI/GUI 任一客户端已注入即可读，并只把真实开启的通道标为
  available；单开 CLI/GUI 时另一通道标为 channel_disabled，都未开启时如实报错。响应恒带
  `suggestion_only=True`、`auto_selected=None`，不选择、不派单、不改名册。大脑工具面 30→31
  （13 动作＋18 只读），执行注册表与权限闸门不变。
- **20 条新判据（`tests/test_delegation_brief.py`）**：名册排序与状态隔离、通道开关过滤、敏感
  字段与自由文本夹带不泄露、只读不改文件、CLI/GUI 通信录读取与未就绪报错、worker 读名册不触发
  动作确认、五步提示词/有界澄清/依赖拆解/交付验收/点名门槛/工具面摘要一致；既有纯大脑工具面
  计数随新只读工具演进为 31。
- 变异 **M62–M71**（删工作流/泄露命令/停用误标可派/注入自动选择/删 GUI 回退/放宽点名门槛/
  通信录未就绪静默空返回/删通道过滤/绕自由文本脱敏/工具面摘要漏名册）改坏必红＋字节级还原复绿；
  全量 **1156/1156**（skipped=3，基线 1136＋20）。

## v0.27.1 — 2026-11-25 — 纯大脑加固：执行边界硬拒幻觉守卫＋引擎测试演进

v0.27.0 收回大脑工具面后明确留到本版的两项加固落地（有界、不放宽任何安全闸门）：
**模型即使幻觉调用被收回的手脚能力，大脑也绝不亲自执行**；引擎机制测试随定位演进，
载体迁到保留动作，全部机制断言意图原样保留。

- **循环前置硬拒守卫（`app/ai_client.py` agent 执行边界）**：在 `name in
  capabilities.action_names()` 分支之前插入 `if capabilities.is_brain_disabled(name):`
  硬拒——被收回的 27 个手脚工具即便不在 TOOLS 里、被模型凭空发出 tool_call，也直接回
  `status="brain_disabled"`、`side_effect=False`、`retryable=False` 的只读回执并引导派单
  （改用 delegate_cli/delegate_gui，或先帮用户把需求想清楚再派），**绝不触发执行确认、
  绝不产生任何电脑副作用**。引擎与注册表完整保留，delegate_gui 内部直调不受影响。
- **计划入口硬拒（`_prepare_plan._validate`）**：含被收回步骤的整份计划在校验阶段即被拒
  （`计划未通过检查：该能力已从大脑收回，请派给 Agent…`），不进入批准预览。两处守卫覆盖
  全部大脑面向执行入口（含断点续跑旧计划）；`SIDE_EFFECT_TOOLS` 副作用安全网仍保持全集。
- **引擎测试演进（载体迁移，机制断言不变）**：被砍工具此前只是测引擎机制（批量/依赖/
  取消/催办/预算/续跑/观察/视觉/副作用不重放）的载体，迁到匹配风险等级且默认 policy 可
  validate 的保留动作——normal＝`rebuild_index`/`open_settings`，high＝`network_repair`
  （config 开 `allow_network_repair`），窗口目标＝`ui_read_control`。涉及
  test_workflow_integration/test_agent/test_long_task/test_observation_loop/
  test_p2_guardrails/test_task_resume/test_task_runtime/test_vision_evidence_loop；
  观察闭环按 arguments 的 hwnd/title 值驱动（与动作名无关），视觉证据链与动作名无关，
  迁移后全部机制判据原样保留。退化绿（计划被拒而非真执行）一并纠正回真实测试意图。
- **5 条新守卫判据（`tests/test_brain_only_cut.py` BrainDisabledGuardTests，双向）**：
  幻觉直调被砍动作硬拒且 action_requested 绝不触发；representative 手脚动作（浏览器/
  输入/UI/文件）逐一硬拒；含被砍步骤的计划被拒且 plan_requested 绝不触发；保留动作仍
  正常执行（守卫不过度拦截）；引擎/注册表留存。变异 M58–M61（循环守卫失效/计划守卫
  失效/回执谎报 completed/守卫过度拦截）改坏必红＋字节级还原。
- 全量 **1133/1133**（skipped=3，subtests=137）；AST/BOM/换行核验通过（app CRLF 无 BOM、
  tests LF 无 BOM）。
- **后续版本（需另行授权）**：派活思路加强（意图澄清/任务拆解/帮拟可派提示词/建议派给谁）；
  系统维护加强；设置页权限开关/卡片面板干活卡片 UI 清理。

## v0.27.0 — 2026-11-25 — 纯大脑转向第一版：收回大脑工具面（先砍干活能力）

大哥拍板战略转向：「包括现在已有的干活能力都想砍掉，只专心加强派活功能和派活思路；
有些活我用提示词说不清楚，它得帮我想到；系统维护能力可以加强。」定位收得更纯——
**雪糕＝纯大脑，只负责思考、点名派活、收执验收、反馈＋系统维护（电脑管家本职），
亲自干活的手脚全部砍掉派给 Agent。** 本版（Q1「窗口/媒体/音量都砍，纯大脑」、
Q2「先砍干活能力」）只做「收回大脑工具面＋定位重写」，有界、可逆、不瘫派单。

- **大脑工具面收口（`app/capabilities.py`）**：新增 `_BRAIN_DISABLED_ACTIONS`（27 个手脚
  工具）与 `brain_action_names()`/`brain_tool_specs()`/`is_brain_disabled()` 过滤助手。
  **注册表与引擎完整保留**——`action_names()`/`tool_specs()`/`validate`/`execute` 全不动，
  `delegate_gui` 仍直调 `actions.open_app` 与 `ui_actions.ui_fill` 引擎函数（不走大脑工具面），
  工作流/观察引擎与既有测试零破坏。砍的是「大脑面向工具面」，不是删引擎。
- **TOOLS / propose_plan 收口（`app/ai_client.py`）**：`TOOLS = _READONLY_TOOLS +
  capabilities.brain_tool_specs()`（57→**30**：13 动作＋17 只读）；`propose_plan` 的 tool
  enum 改用 `brain_action_names()`。`SIDE_EFFECT_TOOLS` 保持全集（副作用重试安全网不放宽）。
  工作流引擎 `_prepare_plan._validate` 与 agent 执行边界保持通用（基础设施可执行任意注册
  动作）；执行边界硬拒幻觉调用＋引擎测试演进留作 v0.27.1 加固。
- **砍 27 个手脚工具**：浏览器 open_website/browser_navigate/browser_click/browser_fill；
  系统 clipboard_write/start_menu_open/window_control/media_control；应用输入 open_app/
  focus_app/adjust_volume/open_file/type_text；文件 create_text_file/append_text_file/
  overwrite_text_file/make_dir/copy_file/move_path/delete_path；办公 xlsx_write_cells/
  docx_write_text；UI 输入 send_hotkey/ui_click/ui_select/ui_fill/mouse_click。
- **留 13 动作**：派活 delegate_cli/delegate_stop/delegate_gui/agent_register（4）＋系统维护
  clean_temp_files/end_process/toggle_startup/rebuild_index/network_repair/open_settings（6）
  ＋只读感知 read_ui_tree/diagnose_uia/ui_read_control（3）；加 17 只读＝30 大脑工具。
- **SYSTEM_PROMPT 纯大脑定位重写**：新增「纯大脑定位（v0.27.0）」段，明确手脚能力已收回、
  一律派给 Agent；用户说不清的活要「帮他想清楚：澄清意图、拆解任务、拟好可派提示词、建议
  派给谁」。删除全部亲自干活话术（open_website/open_app/type_text/文件/办公/ui_click 等），
  保留派单铁律 G1/G3/G4/G5、嘴炮铁律、观察循环（改为针对维护动作）、只读感知与系统维护
  闭环、红区禁止、安全闸门一条都不放宽。G1 兜底改为「维护类仍直接做；其余干活任务帮用户
  想清楚再派，绝不亲自兜底干活」。
- 19 条新判据（`tests/test_brain_only_cut.py`，双向）：砍除面 27 工具不在 TOOLS/enum；保留面
  13 动作＋17 只读＝30 仍在；引擎留存（被砍工具仍在注册表、validate/execute 可调用，
  delegate_gui 内部 open_app/ui_fill 引擎不断）；纯大脑定位与派单/维护/感知话术保留、
  安全闸门不放宽。3 个断言旧「亲自干活」话术的提示词测试随定位演进更新。变异 M51–M57
  改坏必红＋字节级还原；全量 **1131/1131**（skipped=3，基线 1112＋19）；AST app
  SILENT_SWALLOW 74/STR_IN_TUPLE 17 无新增、UNDEFINED_NAME/DUP_DEF/SHELL_TRUE/SYNTAX_ERROR 0、
  f-string 混用 0；BOM/换行全保持（app CRLF 无 BOM、tests LF 无 BOM）。
- **后续版本（需另行授权）**：派活思路加强（意图澄清/任务拆解/帮拟可派提示词/建议派给谁）；
  系统维护加强；执行边界硬拒幻觉守卫＋引擎测试演进；设置页权限开关/卡片面板干活卡片 UI 清理。

## v0.26.1 — 2026-11-25 — 计划步骤匹配对快照漂移的容错（路线图后置第 11 项）

大哥拍板释放第 11 项（v0.19.0 实测体验债）。同一文件多步 `append_text_file`/
`overwrite_text_file`（或同工作簿多步 `xlsx_write_cells`/`docx_write_text`）时，计划值里
含确认时读到的 `snapshot`（size/mtime_ns/file_id）；前一步写入后快照漂移，
`_match_planned_action` 原本拿整个 `value` 严格相等比对，后续步骤即被误判为**计划外**，
丢失 `plan_step` 编号与工作流依赖/中止记账，all_once 批量流里还会掉出批量降级逐项确认。

- **计划身份比对忽略 snapshot（`app/ai_client.py`）**：新增静态方法 `_plan_identity`，
  比对前只剔除顶层 `snapshot` 新鲜度指纹，其余字段（path/content/src/dst/is_dir/cells/
  sheet/text/style…）仍**严格相等**；`_match_planned_action` 改用归一化后的身份比对。
  非 dict 值（如 open_website 的 URL 字符串）原样精确比对。文件族与办公族共用同名
  `snapshot` 键，一并覆盖。
- **目标复核一概不放宽**：`snapshot` 是「确认→执行」的 TOCTOU 指纹，仍由
  `file_ops`/`office_ops.revalidate` 的 `_snapshot_matches` 单独把守（用确认时新鲜 value，
  与计划时快照无关）；`actions.value_key` **仍对 snapshot 敏感**，chat_panel `same_value`、
  ActionWorker `value_key != plan_value_key` 目标闸、高风险逐项确认硬闸门全部原样不动。
  外部真目标变化仍由这些严格闸拦下并降级逐项确认——本次只修「计划内身份识别」，
  不绕过任何执行前复核。
- 16 条新判据（`tests/test_plan_snapshot_drift.py`）：`_plan_identity` 只剔 snapshot/非 dict
  透传；append/overwrite/xlsx 仅快照漂移仍计划内、非 dict 精确匹配；content/path/tool/
  is_dir/cells/非 dict 值任一不同即不匹配、空计划不匹配（双向）；下游守卫——value_key
  仍对 snapshot 敏感、revalidate 仍拒漂移。变异 M46–M50 改坏必红 + 字节级还原；
  全量 **1112/1112**（skipped=3）；AST app SILENT_SWALLOW 74/STR_IN_TUPLE 17 无新增、
  UNDEFINED_NAME/DUP_DEF/SHELL_TRUE/SYNTAX_ERROR 0、f-string 混用 0；BOM/换行全保持。

## v0.26.0 — 2026-11-25 — G5 名册自维护（路线图主线第 9 项）

大哥拍板：**定期提醒 + 按需工具**，发现范围 **CLI + GUI 候选**。承接 G1–G4 派单闭环，
本轮给通信录做「自维护」：移植 AgentHub `scanner.ts` 的收集逻辑为只读 Python 扫描器，
后台定期扫（设置页开关，**默认关**）发现新增/失效只弹提醒；同时给大脑只读 `agent_scan`
工具现扫现报。**扫描只提示，绝不自动入册/启用/停用/删除**——候选一律由大哥点名确认才入册。

- **只读扫描器（`app/agent_scanner.py`，新增）**：关键词表/词边界正则/噪声排除词与
  `scanner.ts` 对齐（`SUBSTRING_KEYWORDS`/`WORD_KEYWORDS`/`EXCLUDED_PATTERN`）。CLI 候选
  扫 npm 全局 bin + PATH（PATHEXT 过滤、`os.path.isfile` 核对），**危险 shell/脚本宿主
  （`delegate_cli.AUTO_DISCOVERY_BLOCKLIST`）绝不进候选**；GUI 候选复用 `app_discovery`
  枚举开始菜单/桌面快捷方式。`find_stale` 核对已登记项失效（CLI 命令找不到 / GUI 应用
  发现不了）**只报告，不自动停用**。`scan` 收集器/核对器可注入、**绝不写名册**；
  `fingerprint` 供提醒去重。每通道候选上限 60、单目录条目上限 4000，保护上下文。
- **确认入册引擎（`app/agent_register.py`，新增）**：三段 plan/execute/verify，挂进
  capabilities 高风险逐项确认。**只接受现扫命中的候选名字**（执行前再复核），扫描外名字
  一律拒绝（防任意命令/路径注入）。CLI 入册命令取扫描可执行文件 **basename** + 默认
  `{{task}}` 模板（确认文案明示模板可能需调整）；GUI 入册即「**待配置**」(`pending=True`)，
  locator 绝不猜。`_safe_id` 把中文/空格候选名压成符合名册规则的 ASCII 标识（加哈希防碰撞），
  「豆包」「Claude Desktop」也能落盘。verify 读回名册核对名字一致。
- **名册待配置（`app/agent_registry.py`）**：GUI 分支支持 `pending`——无 locator 但
  `pending=True` 可入册；`resolve` 对 `pending` 记录抛 PermissionError（**补全前不能派单**）。
  有 locator 时 pending 自动清零。CLI 校验分支与 G4 locator 规范化完全不变。
- **定期提醒（`app/roster_watch.py`，新增）**：`RosterWatch` 与 `ReminderMonitor` 同约定
  （QObject+QTimer+Signal，**只发提醒绝不执行动作**）。读 `delegate.roster_watch_enabled`
  （默认关）/`roster_watch_hours`（1–168，默认 24）；指纹去重（QSettings `last_fp`）同一批
  发现只提醒一次；全屏静默 `set_quiet`；通信录未就绪静默跳过。提醒文案明示「点名才入册、
  我不会自动入册/停用」。
- **权限与接线（`app/capabilities.py` / `app/actions.py` / `app/config.py` / `main.py`）**：
  注册 `agent_register` 工具（agent ≤64）、`_ACTION_META` high/delegate/不可撤销、引擎分派；
  `check_toggle`/`check` 家族闸门扩到 `agent_register`（挂 `allow_delegate_cli`）。
  `ACTION_NAMES`/`HIGH_RISK_ACTIONS` 加 agent_register。`configure_delegate` 按派单开关
  注入 `AgentRegisterClient`；`RosterWatch` 接 `show_system_reminder` 与全屏静默、随设置即时应用。
- **大脑侧 G5 铁律（`app/ai_client.py`）**：只读工具 `agent_scan`（无参数，通信录未就绪
  如实报错）；SYSTEM_PROMPT 加「名册自维护铁律（G5）」——扫描只提示、绝不自动入册/启用/
  停用/删除，只有点名才用 agent_register（逐项确认），GUI 候选待配置绝不猜 locator，
  失效只报告。`TOOL_LABELS` 加扫描/入册标签。
- **设置页（`app/settings_panel.py`）**：派单区加「定期扫描名册提醒」开关（默认关）+
  间隔 spin（1–168 小时）+「管理 Agent 名册 / 扫描候选」对话框（`RosterDialog`：查看/启用/
  停用/删除已登记项、`_LocatorDialog` 人工补全 GUI 输入框 locator、只读扫描候选展示）。
  **对话框不提供一键入册**，入册仍由对话点名确认；save 落盘 `delegate` 段保留既有字段。
- 50 条新判据（`tests/test_g5_roster.py`）：关键词/词边界/噪声/危险宿主护栏/候选上限/
  失效只报告/scan 只读不写名册/指纹；pending 校验+resolve 拒派；_safe_id 中文落盘；
  入册只接受现扫候选/拒任意名/CLI basename+{{task}}/GUI 待配置/verify 读回；权限家族闸门；
  agent_scan 只读分派+未就绪如实报错；RosterWatch 默认关/指纹去重/只提醒不执行/静默；
  大脑 G5 铁律。变异 M36–M45 改坏必红 + 字节级还原；全量 **1093/1093**（skipped=3）；
  AST app SILENT_SWALLOW 74（+2 为新模块防御性 swallow，已核实）/STR_IN_TUPLE 17、
  root 18/2 无新增、UNDEFINED_NAME/DUP_DEF/SHELL_TRUE 0、f-string 混用 0；BOM 全保持。
- 待授权：战略 G6 文档漂移残留。

## v0.25.0 — 2026-11-25 — G4 GUI 半自动派单（路线图主线第 8 项，方向 A）

大哥拍板方向 A：**薄编排 + GUI 名册**，回执 **UIA 优先 + OCR 兜底**。承接 G1 优先派单、
G2 嘴炮硬兜底、G3 回执账本，本轮把派单从「命令行 Agent」扩到「GUI 软件」：雪糕打开
点名的 GUI 应用、把提示词填进输入框，然后**停下等人工点发送——绝不自动点发送**。
人工发送后回执由大脑用只读感知（ui_read_control / OCR）读回，读不到如实标「需人工确认」。
复用既有 open_app/ui_fill 护栏，新增代码薄；安全闸门/点名就派/不代管 Key 一条不放宽。

- **GUI 名册（`app/agent_registry.py`）**：`validate_agent` 扩 `channel="gui"` 分支——
  校验 `app_name`（≤64、禁路径/特殊字符）、`window_title`（≤120）、`input_locator`
  （必须含 auto_id/name/index 之一）、`response_locator`；新增 `_clean_locator` 规范化
  （只留 auto_id/name/control_type/index，字符串截断 200，bool 不算合法 index）。
  GUI 记录 command/args_template/work_dir 为空。**CLI 校验分支完全不变**。
- **薄编排引擎（`app/delegate_gui.py`，新增）**：`DelegateGuiClient` 三段 plan/execute/verify，
  opener/filler/window_finder 可注入做测试。execute 复用 `actions.open_app`（四路发现+名字
  校验+跳卸载器）开应用 → `ui_actions._find_window_by_title` 重试等窗口 → `ui_actions.ui_fill`
  （窗口指纹+控件类型白名单+敏感框拒填）填词。**绝不自动点发送**（receipt 恒
  `needs_manual_send=True`）；UIA 残缺/控件不匹配/找不到窗口 → 如实 `filled=False`、
  `needs_manual_fill=True`，**绝不静默降级坐标点击**。回执写回 `value["_delegate_receipt"]`
  供 verify 与 G3 账本读取。verify 只认「打开+填入」这一步，明确「尚未发送」，绝不声称任务完成。
- **权限双闸门（`app/capabilities.py` / `app/config.py`）**：注册 `delegate_gui` 工具
  （agent/task）、`_ACTION_META` high/delegate/不可撤销、引擎分派到 delegate_gui。
  `PermissionPolicy.allow_delegate_gui` **默认关**；`check_toggle`/`check` 同时要求
  `allow_delegate_gui` **且 `allow_ui_fill` 且 `ui_mode!=off`**——**绝不借 delegate_gui
  绕过填词权限**。`policy_from_config` 默认 False；全局 client 未注入时即使开关开也拒绝。
- **接线（`main.py` / `app/actions.py` / `app/permission_audit.py` / `app/settings_panel.py`）**：
  `configure_delegate` 让 CLI/GUI 共享同一本通信录、各自按开关注入；on_ok/on_failed 回执
  闸门扩到 delegate_gui。`ACTION_NAMES`/`HIGH_RISK_ACTIONS` 加 delegate_gui（高风险逐项确认）。
  设置页加「允许 GUI 半自动派单」开关（默认关，提示需同时开填词权限）；权限审计加标签。
- **大脑侧 G4 铁律（`app/ai_client.py`）**：① SYSTEM_PROMPT 加「GUI 半自动派单铁律（G4）」——
  打开→填词→**人工发送**，绝不用 ui_click/mouse_click/send_hotkey 替用户点发送/回车；
  人工发送后用 ui_read_control 读 response_locator，UIA 读不到用 OCR/observe_screen 兜底，
  仍读不到如实标「需人工确认」，绝不冒充结果；填不了如实说，不硬降级坐标。② delegate_gui
  执行后 payload 注入 `acceptance_note`（人工发送+读回指引，明示 needs_manual_send=true、尚未发送）。
- **G3 账本扩 GUI（`app/batch_presentation.py`）**：`delegate_ledger_receipt` 识别 channel=gui
  回执（无退出码记 None、落 opened/filled/needs_manual_send，dispatcher 恒「用户点名」）；
  `receipt_display` GUI 行展示「已填入·待人工发送」/「填不了需人工」，不显示退出码。CLI 回执零影响。
- 35 条新判据（`tests/test_g4_gui_delegate.py`）：GUI 名册校验/CLI 分支不变/plan 点名解析/
  开+填+停绝不发送/UIA 残缺如实/打开失败如实/无窗口不硬试/偷换目标取消/权限双闸门不绕过/
  能力注册高风险/账本 GUI 无退出码/面板展示/大脑铁律与验收钩子。变异 M28–M35 改坏必红 +
  字节级还原（等长变异加 PYTHONDONTWRITEBYTECODE 杜绝 stale .pyc）；全量 **1046/1046**
  （skipped=3）；AST app 零增长（72/17）、root 18（无新增）、UNDEFINED_NAME/DUP_DEF/SHELL_TRUE 0、
  f-string 混用 0；BOM 全保持。
- 待授权：战略 G5 名册自维护 / G6 文档漂移残留。

## v0.24.0 — 2026-11-25 — G3 回执账本与真验收（路线图主线第 7 项，方向 A）

大哥拍板方向 A：**结构化账本 + 大脑驱动验收钩子**。承接 G1 优先派单、G2 嘴炮硬兜底，
本轮把「派给谁/退出码/回执摘要/谁派的」结构化落进任务账本并独立展示，再给大脑一条
只读验收提示——验收由大脑决定读什么，代码不自动回读、更不自动重放副作用。
安全闸门/点名就派/叫停/不代管 Key 一条不放宽。

- **结构化回执账本（`app/memory.py`）**：`task_actions` 迁移出 `agent_id`/`exit_code`/
  `receipt` 三列（PRAGMA + ALTER TABLE，旧库平滑升级；新库 CREATE 原生带列）。
  `log_task_action`/`finish_task_action` 增 `receipt` 入参，`_receipt_fields` 纯函数拆列：
  派给谁独立成列、退出码独立成列（缺失/非整数记 NULL，**绝不冒充 0**）、receipt 存
  JSON 摘要（截断 2000）。非派单动作 receipt=None → 三列默认，既有动作零影响。
- **回执摘要与面板展示（`app/batch_presentation.py`）**：`delegate_ledger_receipt` 把
  delegate_cli 原始回执压成账本摘要（派给谁/退出码/stdout 摘要/是否叫停超时），
  `dispatcher` 恒「用户点名」——点名就派、绝不自动挑人，这条语义写进账本而非靠
  session 隐式推断。`parse_receipt`/`receipt_display` 解析 JSON 列并拼成面板可读行；
  `batch_summary` 的 `detail_lines` 为派单动作独立追加「↳ 派给 X · 退出码 N · 回执：…」
  子行，不混进确认方式文案。
- **接线（`main.py` / `app/chat_panel.py`）**：ActionWorker 执行后把 execute 写回 value
  的 `_delegate_receipt` 暂存到 `worker._receipt`（**不改 ok 信号签名**，on_ok 闭包持
  worker 引用直接读）；on_ok/on_failed 对 delegate_cli 调 `delegate_ledger_receipt`
  结构化落账。`chat_panel.log_action` 增 `receipt` 入参透传 finish/log。
- **大脑驱动真验收（`app/ai_client.py`）**：① SYSTEM_PROMPT 加「真验收铁律（G3）」——
  派单回执只是 Agent 自述，宣告完成前必须用只读感知回读核对（派 dsh 清完目录就自己
  search_files/读文件核对，统计/生成就核对产物），读不到如实标「需人工确认」，绝不把
  回执当验收通过、也不自己重做副作用。② 派单成功（delegate_cli∧ok）后在工具结果
  payload 注入 `acceptance_note` 只读验收提示（事后钩子）。**钩子只是提示文字，绝不
  自动 execute/revalidate 重放**；验收读什么由大脑决定。
- 18 条新判据（`tests/test_g3_ledger.py`）：旧库迁移/结构化落账/finish 更新/非派单零影响/
  退出码 NULL 不冒充 0/摘要纯函数/dispatcher 点名/面板独立展示/验收铁律与钩子接线/
  钩子不自动执行。变异 M22–M27 改坏必红 + 字节级还原（等长变异加 PYTHONDONTWRITEBYTECODE
  杜绝 stale .pyc 遮蔽）；全量 **1011/1011**（skipped=3）；AST app 零增长（72/17）、
  root 18（无新增）、UNDEFINED_NAME/DUP_DEF/SHELL_TRUE 0、f-string 混用 0；BOM 全保持。
- 待授权：战略 G4 GUI 半自动派单 / G5 名册自维护 / G6 文档漂移残留。

## v0.23.4 — 2026-11-25 — P3 鲁棒性/一致性/文档（审计第 5 组，5 处）

承 G2 嘴炮硬兜底，本轮清理审计 P3 组（鲁棒性/一致性/文档），让执行态如实、
流式解析稳健、派单默认值与名册字段一致，并核实清理静态杂项命中。

- **P3-12 执行态如实（`app/action_result.py` / `app/ai_client.py` / `app/agent_runtime.py`）**：
  `normalize_action_result` 此前恒 `execution_status="executed"`，执行前即失败
  （用户拒绝/边界 PermissionDenied/叫停）的动作也被记「已执行」，`recover()` 误走
  reobserve。新增 `execution_status` 入参（默认 executed，非法值抛错）；ai_client
  收尾记账按 `approved` 传入——用户拒绝（根本没执行）→ failed；已批准但执行/验证
  失败仍 executed（副作用可能已发生，禁止重放）。`recover()` 消费执行态：failed →
  pending（可重新执行），executed+验证失败仍 reobserve，verified 仍 skip。
- **P3-13 流式 tool_calls 鲁棒性（`app/ai_client.py` `_consume_sse`）**：非标准网关
  续片缺 index 时此前每片新开槽位（arguments 拆散、id 空）→ 改为归入最后槽位；
  收尾校验 finish_reason，截断（length，或无 finish_reason 又没 [DONE]）时丢弃
  半成品 call（名字空/参数非合法 JSON）。标准 OpenAI 流行为完全不变。
- **P3-14 派单默认值一致（`app/config.py` / `app/capabilities.py`）**：注释「默认关闭」
  与值 True、dataclass 默认 False 与 policy_from_config get True 三处漂移 → 统一为
  「默认开（v0.21.1，点名就派）」，dataclass 默认改 True 与 get 一致（双闸门不变）。
- **P3-15 名册通道字段 + forbidden 变活（`app/agent_registry.py` / `app/delegate_cli.py`）**：
  名册补 `channel`（默认 cli）/`capabilities` 字段（ROADMAP 第 8 项要求）；forbidden
  此前只存不读（死字段）→ plan 阶段注入确认文案（警示），让用户放行前看到禁区。
  不做关键词自动拒绝（自由文本易误伤，且违背「点名就派」），最终放行由用户确认。
- **P3-17 静态杂项核实清理**：`screen_ocr.py` 无占位符 f-string 去 f 前缀；
  `environment.py`/`main.py` 两处赋值未用（F841）清理；8 处未用导入（F401）逐个
  grep 核实真未用且无注册副作用后删除（main.py 的 app.actions 经核实由 capabilities
  独立导入、无注册副作用，冗余可删）。E402 启动期 sys.path 注入后导入属预期结构，保留。
- 22 条新判据（`tests/test_p3_robustness.py`）；变异 M16–M21 改坏必红 + 字节级还原；
  全量 **993/993**（skipped=3）；AST app 零增长（72/17）、root 18（P2-16 既有基线，
  无新增）、UNDEFINED_NAME/DUP_DEF/SHELL_TRUE 0、f-string 混用 0；BOM 全部保持。
- 待授权：战略 G3 回执账本与真验收 / G4+ 后续；审计分级清单 P0–P3 已全部交付。

## v0.23.3 — 2026-11-25 — G2 嘴炮硬兜底：零工具调用却承诺/谎称已发起，代码级拦住谎报

战略级硬兜底（大哥拍板方向 A：硬拦嘴炮 + 催办补调）。嘴炮铁律（v0.22.1）只是
提示词软约束，模型照样能「本轮一个工具都没调，却嘴上说『我来检查…』『已为你发起
请求，请在确认框确认』」，用户干等一个永远不弹的窗口。G2 在收尾分支加代码级硬兜底。

- **空转判据（`app/ai_client.py` `_looks_like_hollow_promise`）**：纯函数，仅在
  「本轮零工具调用」收尾分支用。三条同时满足才算空转——① 短文本（>400 字放行）；
  ② 已给实质成果（代码块/链接/路径/「已保存/已完成」等）放行；③ 承诺∧动作，或谎称
  「已发起请求/请在确认框确认」。承诺词只用第一人称短语或「继续/开始+检视动词」，
  忌裸「下一步/接下来」（正常周报「下一步建议加强巡视」会误伤，双向回归捕获）。
- **催办一次 + 二次硬拦（收尾分支）**：零调用 + 空转口吻 → 注入一次 `[系统]` 催办
  （要么立即补调工具真实发起，要么明说「我没有发起任何操作」），`_hollow_nudge_used`
  闸防死循环；再一轮仍空转 → 收尾文本强制改为如实 `_HOLLOW_FALLBACK_TEXT`
  「我没有发起任何操作…」，任务标 incomplete，**绝不把嘴炮当完成**。
- **不强制 tool_choice**：避免逼模型对普通提问乱调副作用工具；硬在「拦住谎报」，
  高风险动作逐项确认硬闸门一条不放宽。
- 双向回归 9 条新判据（`tests/test_hollow_promise.py`）：真实空转语料 100% 命中 +
  正常回答（长周报/代码块/带路径交付/裸下一步/如实声明）0 误伤；催办一次后如实收尾 /
  二次空转硬拦 / 催办后真调工具 / 正常回答不催办 / 兜底非死代码。变异 M13–M15
  （判据恒 False / 删硬拦替换 / 关催办闸）改坏必红 + 字节级还原复绿；全量
  **971/971**（skipped=3）；AST app 零增长、f-string 混用 0。
- 待授权：P3 鲁棒性/一致性/文档组（P3-12/13/14/15/17）随后。

## v0.23.2 — 2026-11-25 — G1 优先派单通用化：大脑只思考派活，不抢手脚的活

战略级提示词改动（大哥拍板方向 A：派单优先 + 先问派给谁）。此前派单铁律只管
「用户点名让 X 干 Y」场景，未点名的一般任务（如「帮我整理文件」）大脑仍默认
亲自用自己的文件/办公/系统工具去做，与「桌宠只思考、派活、验收」定位冲突。

- **优先派单铁律（G1，`app/ai_client.py` SYSTEM_PROMPT）**：新增通用条款——
  凡有已启用 CLI Agent 能胜任的任务，优先 delegate_cli 派单完成，不默认亲自做
  （重复造车轮）。**用户没点名时绝不自己挑 Agent**：先简短问「要不要派、派给谁」，
  等用户点名再派；用户明确说「你直接做」或无合适已启用 Agent 时，才用自己的工具
  兜底。只读诊断、系统状态/进程/磁盘查询、读界面与观察屏幕这类「大脑的感知」仍
  直接做，不必派单。
- **自用工具降级为兜底**：既有文件/办公/系统工具条款整体框定为「无可用 Agent 或
  用户选择让你直接做时的兜底」，安全闸门一条不放宽；与「不要停在只给建议、不执行」
  不矛盾——派单本身就是执行，问派给谁是为了真派而非空谈。
- **三条硬规矩不变**：绝不自己挑 Agent、点名就派、叫停好使；named 派单/叫停/回执
  如实/不代管 Key 等既有铁律全部保留（判据守护）。
- 纯提示词文本改动无逻辑分支，以 5 条新判据回归（通用优先派单 / 不自动挑人先问 /
  自用兜底 / 只读感知直接做 / named 派单叫停 intact），文本改坏必红；变异 M12
  删条款必红+还原复绿；全量 **962/962**（skipped=3）。
- 待授权：G2 嘴炮硬兜底（零工具调用+承诺话术强制补调）需大哥定方向；P3 鲁棒性/
  一致性/文档随后。

## v0.23.1 — 2026-11-25 — 护栏与承诺一致（审计第 3 组 P2，7 处）

承 v0.23.0 派单如实性，本轮补齐「护栏缺口 / 功能与承诺不符」7 处，让安全闸门
与设置页教学、注释承诺真正一致。

- **P2-6 预算闸全覆盖（`app/ai_client.py`）**：`check_limits`/`check_budget`
  此前仅在计划内（plan_match）分支调用，计划外副作用动作绕过
  workflow_max_side_effects 与墙钟闸。前移到动作计数闸之后、plan_match 之前，
  对所有副作用动作生效；移除计划内分支的重复闸。
- **P2-7 模型轮数闸接线（`app/ai_client.py`）**：`note_model_call` 此前仅测试
  调用，生产 `model_calls` 恒 0，`check_budget` 的轮数上限是死代码。在
  `_api_calls += 1` 处同步 `agent_runtime.note_model_call()`，轮数闸真生效。
- **P2-8 all_once 透传（`app/chat_panel.py`）**：`action_proposed` 的 details
  此前不含 all_once 键，main 层恒读 False → 整条授权对高危步骤实际失效（与
  v0.19 设置页教学不符）。emit 补 `"all_once": all_once`，高危整条授权真生效
  （目标仍逐项 revalidate，变化降级确认，安全方向不放宽）。
- **P2-9 信任按目标记账（`app/trust.py` + `main.py`）**：会话信任此前只按动作名
  计数，open_app 确认满 3 次后本会话换任意应用仍免问。改 `name + value_key`
  复合键记账，换目标 → 未信任 → 降级逐项确认（而非再次自动放行，防死循环）；
  main 信任检查/记账/计数三处携带当前目标键。高风险硬闸门、默认空键向后兼容不变。
- **P2-10 叫停免确认（`main.py`）**：delegate_stop 在默认 confirmed 档也弹确认框，
  语音喊停被延迟。新增 `_confirmation_exempt` 谓词，叫停任何档位免确认直通
  （只杀自派进程树，已核实无任意进程风险）。
- **P2-11 自动发现护栏（`app/delegate_cli.py`）**：PATH 自动发现此前零校验，
  powershell/cmd/pwsh 等危险 shell/脚本宿主找到即登记启用。新增
  `AUTO_DISCOVERY_BLOCKLIST`，这类名字自动发现阶段直接拒绝（需手动入册）；
  python/node 等跑脚本文件的合法 Agent 运行时不受影响。
- **P2-16 动作协作取消（`main.py`）**：ActionWorker 此前无取消机制，喊「停下」
  时正在跑的副作用仍执行到底。加协作取消标志 + `cancel()`，execute 前检查拦下；
  紧急刹车 `_interrupt_all` 遍历取消所有尚未开始执行的后台动作（已起的同步
  execute 无法硬中断，如实局限）。
- 验证：全量 **957/957**（skipped=3，+13 新判据）；P2 变异 **7/7 ALL PASS**
  （信任复合键/自动发现护栏/协作取消/all_once 透传/模型轮数接线/预算闸全覆盖/
  叫停免确认，改坏必红+字节级还原复绿）；派单真链路 E2E **9/9**；AST app 扫描
  与基线零增长（UNDEFINED_NAME/DUP_DEF/SHELL_TRUE 全 0）。
- 下一组（待授权）：战略级 G1/G2 提示词（优先派单通用化 + 嘴炮硬兜底）需大哥
  定方向；P3 鲁棒性/一致性/文档随后。

## v0.23.0 — 2026-11-25 — 派单闭环如实性：回执带回真结果 + 超时/叫停/失败不冒充

全量审计（以「电脑 AI 大脑」定位：桌宠只思考、点名派单、收执验收）后，修复
第 1-2 组共 5 处断链/遮蔽，核心承诺「把结果原样带回来、失败如实报」落到实处。

- **P0-1 回执断链（`app/action_result.py`）**：派单回执（delegate_cli）的真实
  stdout/stderr 与 exit_code/timed_out/cancelled 等状态字段，此前在归一化层被
  压成一句话丢弃——提示词要求模型转述它根本收不到的数据。现 message 分支识别
  派单回执（含 exit_code/stdout），stdout/stderr 进结果文本、状态字段进
  observation，模型与账本拿到真结果。文件写入字典（message+backup）行为不变。
- **P0-1 中文回执乱码（`app/delegate_cli.py`）**：Windows 子进程默认按系统 ANSI
  （GBK）输出中文，原一律 `decode("utf-8","replace")` 得到满屏替换符、回执断链。
  新增 `_decode_output`：先严格 UTF-8（覆盖现代 CLI），失败回落本地编码兜底，
  中文结果原样带回。真子进程中文回执判据 + UTF-8/GBK 双往返判据。
- **P1-2 真进程超时标志（`app/delegate_cli.py`）**：真实执行路径此前漏返
  timed_out，被注入 runner 掩盖。`_run_real` 返回 7 元组带 timed_out，execute
  不再用「退出码 None 且非叫停」重算（叫停竞态下会误判）。补真 sleeper 进程
  超时判据：timed_out=True、cancelled=False、verify 含「超时」。
- **P1-3 叫停竞态加固（`app/delegate_cli.py`）**：叫停标志可能在 communicate
  正常返回后才置位（杀树竞态），finally 中 pop 前复查，被叫停单如实标
  cancelled，不误报退出码失败。
- **P1-4 失败标志去遮蔽（`app/ai_client.py`）**：工作流失败标志计算此前被
  `not self._plan_nudge_used` 遮蔽——催办用过一次后失败不再上报。去掉该条件，
  催办与失败判定解耦。补「催办触发后失败标志仍为 True」判据。
- **P1-5 worker 竞态（`app/chat_panel.py`）**：`_on_worker_finished` 加
  `sender() is self.worker` 校验——旧线程迟到的 finished 不再把语音队列刚开的
  新 worker 置 None，避免新任务结果被丢弃/卡死。
- 验证：全量 **944/944**（skipped=3，+7 新判据）；变异 **4/4 ALL PASS**（回执
  断链/超时标志/失败遮蔽/中文乱码，改坏必红+字节级还原复绿）；派单真链路 E2E
  **9/9**（真子进程派单/真叫停杀树/真 PATH 发现/真超时/中文回执）；AST 扫描与
  基线零增长（UNDEFINED_NAME/DUP_DEF/SHELL_TRUE 全 0）。
- 下一组（待授权）：P2 护栏（限额/预算前置、模型调用记账、确认细节、信任记账、
  delegate_stop 免确认、自动发现解释器护栏、ActionWorker 协作取消）；战略级
  G1/G2 提示词改动需大哥定方向。

## v0.22.1 — 2026-11-25 — 防嘴炮铁律：「已发起请求」必须真调了工具

大哥实录：「打开DeepSeek网页版」→ 小伴嘴上说「已为你发起打开…的请求，请在
确认框中确认」，但**audit 零记录**——没有 open_website、没有 browser_navigate、
连 permission_denied 都没有。模型纯文本冒充了"已发起"，用户干等一个永远不会
弹的确认框。（好消息：同批 audit 显示微信已按 v0.22.0 真开成功。）

- **嘴炮铁律（SYSTEM_PROMPT）**：确认窗口只会由真实工具调用触发；绝不在没调
  工具的情况下说「已发起/已请求/请在确认框确认」——没调工具就不存在任何待
  确认的请求。每轮要么真调工具并如实转述结果（被拒/失败也照实说），要么明确
  说明还没有发起任何操作。用户回「没弹窗/没发生」时优先怀疑上一轮没调工具，
  立即补调，不重复口头承诺。
- **open_website 分工明确**：「打开XX网页版」必须调 open_website（默认浏览器
  新标签页）；browser_navigate 只用于受管 Edge 调试窗口里读取/操作页面的场景，
  不是打开网站的默认选择。原浏览器护栏（逐项确认/网页文字不可信/不碰密码
  验证码支付）全部保留。
- 提示词属纯文本改动无逻辑分支，以 3 条新判据做回归（防嘴炮关键句 / 补调
  规则 / open_website 分工），文本改坏必红；全量 937/937。

## v0.22.0 — 2026-11-25 — open_app 任意应用 + 打字「停下」修复

大哥实录触发：喊「帮我打开微信」被拒（还停留在四件套白名单）；连按 16 次
「停下」零反馈。战略转向后应用启动不该限四件套，控制指令必须随时生效。

- **open_app 任意应用（`app/app_discovery.py` 新模块）**：按应用名称在本机
  四路发现——开始菜单/桌面 .lnk（递归）→ 注册表 App Paths（HKLM+HKCU）→
  PATH（shutil.which，含 .cmd 回退）。精确匹配优先、包含匹配取最短名字、
  卸载器快捷方式跳过、结果按进程缓存。真机实测：微信/Chrome/notepad 全命中。
- **安全边界**：.lnk 用 os.startfile（等价双击，Shell 不参与），.exe 走 argv
  直接 spawn（shell=False）；应用名禁止路径分隔符/特殊字符（只收名字不收
  路径）；找不到如实报错不虚构。内置四件套中文别名直连（喊「计算器」不用
  绕发现层），设置页勾选闸门继续管四件套；发现的应用放行（open_app 仍是
  normal 风险、照常确认+审计，与"点名就派"一致）。
- **工具 schema**：open_app 从四件套 enum 改自由字符串；SYSTEM_PROMPT 删除
  "只允许四个应用"过时表述，明确"按名字支持本机任意已安装应用，找不到如实说"。
- **打字「停下」修复（chat_panel.send）**：busy 时打字不再静默吞掉——停止
  词与语音通道共用 classify_voice_interrupt 立即取消当前任务；普通文本排队
  并给状态反馈，任务结束后自动发送。
- 测试：934/934 单测（3 skip，+23 条）；变异 10/10 必红还原绿（累计 82 轮）；
  E2E 全过——真发现微信/Chrome、真启动记事本（内置链路）、公共桌面造真
  .lnk 走发现层+os.startfile 真启动、真清理（进程+快捷方式）、config 字节级
  未污染核验。

## v0.21.1 — 2026-11-25 — 派单简化：点名就派 + 叫停机制

大哥指示："不需要什么白名单，我叫它开哪个软件派什么活它去就可以了，做好叫停机制就好。"

- **拆白名单**：`delegate_cli` 工作目录不再要求白名单，只核对"填了必须是存在的绝对路径"；
  `config` 移除 `allowed_roots`，main 注入逻辑同步简化。
- **自动发现**：未登记的 Agent 名字先走 PATH（`shutil.which`）自动登记启用
  （模板 `{{task}}`，类别"自动发现"）；找不到才拒绝，提示只能派命令行 Agent。
  shell 元字符校验放宽 `( )`，兼容 `Program Files (x86)` 真实路径。
- **叫停机制**：派单进程入跟踪表；新能力 `delegate_stop`（低风险免确认）按名字/
  全部叫停，立即杀整棵进程树；被叫停回执 `cancelled=true`，verify 如实判失败；
  0.25s 轮询让叫停及时生效；超时自动杀树不变。
- **默认开**：`allow_delegate_cli` 默认 True（DEFAULTS / policy_from_config / 设置页
  三处同步），出厂预置 dsh 启用；用户 config.json 同步更新；每单派单前仍逐项确认。
- 提示词：写明"用户喊停立刻 delegate_stop""未登记自动发现、GUI 派不了如实说"。
- 测试：911/911 单测（3 skip）；10/10 变异必红还原绿（累计 72 轮）；
  E2E 9/9——真叫停杀树、真 PATH 自动发现、真 dsh headless 探活。
  顺带修掉设置往返判据只测单向落盘导致变异被硬编码值遮蔽的问题。

## v0.21.0 — 2026-11-25 — 路线图第 6 项：CLI 派单闭环（战略转向后首个版本）

大哥重新定义：雪糕 = 住在电脑上的大脑，其他 Agent 才是手脚。不再自己做
办公/系统优化（重复造车轮），改为按名字派单、把结果原样带回来。本轮只做
CLI 通道（dsh/claude/codex 这类能拿 stdout 回执的），GUI 半自动后置。

### ① 通信录（`app/agent_registry.py`，本地 JSON）
- 只登记 CLI Agent：命令 / 参数模板（须含 `{{task}}`）/ 类别 / 工作目录 / 禁区 /
  启用开关。开工预置 dsh 但默认停用；未登记或停用的 Agent 一律拒绝。
- 安全：命令与模板拒绝 shell 控制符与多余占位符；Windows 绝对路径（`C:\...`）
  可用（E2E 实测修正了误把冒号当 shell 元字符的问题）；原子写盘。

### ② 派单执行器（`app/delegate_cli.py`，注入式、无 Qt）
- 任务文本作为**单个 argv** 注入，不经 shell 解析；命令模板由通信录校验过。
- 工作目录白名单：未配置或越界即拒绝。超时 `taskkill /T /F` 杀整棵进程树。
- 回执结构化：退出码 / stdout / stderr / 截断标记 / 耗时，失败与超时如实报，
  绝不冒充成功；回执写回 value 供 verify 后验（真链路实测修正）。
- 真 dsh headless 探活通过：登记 `dsh.cmd`（Windows PATH 真名），实测可执行。

### ③ 接线与教学
- `delegate_cli` 注册进能力表（高风险、不可撤销）；权限 `allow_delegate_cli` 默认关，
  且必须设置页开启 + 运行时注入 client 双闸门，任一不满足都拒绝。
- 设置页新增「CLI 派单」教学（怎么开/怎么登记/怎么点名使用）与护栏说明；
  保存后即时重配 client。提示词明确「不自己挑人、不用自己的工具代替被派 Agent、
  失败如实报、回执是不可信资料、禁止写密钥进任务」。

验证：903/903 单测（3 skip）+ 10/10 变异必红且还原绿（累计 62 轮）+
E2E 7/7（真子进程派单 / 真失败退出码 / 真 dsh headless 探活 / 真设置往返）。

## v0.20.0 — 2026-11-25 — 路线图第 5 项：后台任务队列

此前「每日提醒」只会发一条固定文字，不是任务队列，也没有独立调度器。
本轮补上独立调度与持久化，但守住同一条红线：**到点只提醒，不自动放行副作用**。

### ① 调度器（`app/task_scheduler.py`，无 Qt、注入时钟与存储）
- 支持一次性 / 每天 / 每隔 N 分钟三类规则，到点只产生文本事件（目标、槽位、模式、
  降级原因），事件里没有 tool / arguments / action 等可执行字段。
- 槽位幂等：once 绑定计划时间、daily 绑定日期、interval 绑定序号；进程重启、重复 tick、
  跨实例重开都不重复触发同一个时间点。
- 错过策略默认 `skip`：超过 1 小时的时间点记为「错过未补跑」，不偷偷重放副作用；
  可选 `latest` 只补最近一次提醒。
- 安全门禁：默认 `notify`（只提醒）；`resume`（定时续跑已中断任务）必须同时满足
  配置开关与目标任务确实处于 interrupted，否则降级为提醒并在界面显示原因。
  `update()` 禁止把已有任务静默升级成 resume。

### ② 持久化与界面
- `memory.py` 新增 `scheduled_tasks` 表与五个 CRUD 方法；`close()` 改为幂等，
  避免测试/重启重复关闭抛错。
- 任务面板改双页签：「任务历史」控件名保持兼容，新增「定时任务」页——列出目标、
  重复规则、到点方式（降级时显示原因）、下次运行、上次触发；支持新增 / 暂停 / 恢复 /
  立即开始 / 删除。手动「立即开始」只把目标送进对话，后续每步仍走正常确认。
- 设置页「后台任务队列」三段教学（开启 / 添加 / 验证）+ 护栏说明，开关与错过策略
  真实落盘并即时应用到运行中的调度器。
- `main.py` 接 QTimer 周期 tick：到点发系统通知与状态条提示；只有显式开启且目标任务
  可续跑时才调用既有 `resume_task`，高风险步骤依旧逐项确认。

### 验证
- 872/872 全量绿（3 skip）；10 轮变异全红（配置归一化 / 续跑闸门 / 槽位绑定 /
  槽位去重 / 错过补跑 / 幂等标记 / 降级可见 / 设置落盘 / 面板声明 / 立即开始信号），
  还原后全绿，累计 52 轮。
- `tools/e2e_background_queue.py`（5/5 PASS）：真 SQLite + 真调度器 + 真面板 +
  真设置保存；跨重启不重复、错过不补跑、事件无可执行字段、续跑开关即时生效。

## v0.19.0 — 2026-11-25 — 路线图第 4 项：all_once 教学与 T3 批量可视化

引擎层一次批准整条流水线早已可用，但用户看不见「到底哪些步骤批量放行了」。
本轮把这件事做成可教学、可自查的界面事实，不动任何权限与执行闸门。

### ① 设置页教学（权限 → 工作流）
- 新增 `app/batch_presentation.py`（纯逻辑、无 Qt）：`all_once_lesson()` 给出
  「1 开启 / 2 发起 / 3 验证」三步路径，以及 low_only 与 all_once 的区别、
  不会放宽的护栏、会话信任和 auto 档的差异；`lesson_text()` 供设置页直接显示。
- 设置页工作流区新增可选取的教学块，说明「确认框出现『整条授权，执行前仍复核目标』
  才算生效」；验证入口明确指向任务记录的「执行方式」列，不靠猜。

### ② 任务面板批量可视化
- 表格新增「执行方式」列，按真执行记录区分：整条授权 / 批量 / 单项 /
  重确认 / 跳过 / 失败 / 待执行；进度条按语义配色（紫=整条授权、蓝=批量、
  灰=单项、橙=目标变化重确认、红=失败），选中行显示逐步明细。
- 判定只认真执行链路写下的 `result` 前缀「计划内批量执行：」和计划批准范围，
  不把计划批准事件、被拒请求伪装成执行步骤；T3 三文件若被拆成三次单步请求，
  如实显示「单项 3」而不是伪造「批量 3」。

### ③ 端到端实测暴露的真实限制（不虚报）
- `tools/e2e_all_once_ui.py`（4/4 PASS）：真 ChatWorker → 真 all_once 批准 →
  真 ActionWorker 写入 → 真 SQLite 任务日志 → 真面板展示；T3 三单步对照；
  设置页真配置往返。
- 实测发现：同一文件的 `append_text_file` 在计划批准时登记的 `value` 带文件快照，
  前一步覆盖后快照变化，runtime 的计划步骤匹配失败并降级为逐项确认。
  面板如实显示「整条授权 1 · 单项 1」，进度条仍 2/2——这正是可视化要暴露的
  事实。本轮不改 `_match_planned_action` 的安全语义，列为下一轮待办。

### 验证
- 840/840 全量绿（3 skip）；8 轮变异全红（批量前缀 / all_once 范围 / 目标变化 /
  T3 单步 / 教学验证段 / 执行方式列 / 设置页接线 / 配色），还原后全绿，累计 42 轮。

## v0.18.0 — 2026-11-25 — 路线图第 3 项：L3 坐标点击几何护栏 + 稳定性验证

按"先在试验档实测截图定位稳定性，再决定是否给默认档"的路线图要求，
给最不稳的 `mouse_click` 补上屏幕几何护栏，并用真机数据做出档位决策。

### ① 坐标从"裸点"升级为"绑定几何的点"
- 新增 `app/coord_guard.py`（无 Qt、可注入探针）：`collect` 采分辨率/DPI/
  工作区/窗口矩形/显示器数；`still_valid` 逐字段比对，任一变化即 fail closed；
  `guard_point` 拦屏幕外/任务栏/窗口矩形外/非整数坐标；`stability_check`+
  `tier_recommendation` 做连续帧统计与档位结论。
- `ui_actions._validate_mouse_click` 记录几何基线并做坐标红区校验；
  新增 `_revalidate_mouse_click`（四元指纹 + 几何 + 坐标三重核对）；
  `_execute_mouse_click` 执行前最后一次几何复核，防确认→执行间漂移。
- 真机采集失败（`GeometryUnavailable`）一律拒绝，绝不裸坐标点击；
  权限层 `allow_mouse_click` 仍默认关，本次不放宽。

### ② 真机稳定性实测与档位决策（tools/e2e_l3_coord.py，10/10 PASS）
- 隔离计算器窗口 15 帧采样：**0px 漂移 / 0 次分辨率变化 / 0 次 DPI 变化**。
- 坐标红区真拒绝：屏幕外、任务栏、窗口外三类坐标 validate 阶段全部拒绝。
- 几何漂移真拒绝：注入分辨率/DPI/窗口变化后 revalidate 与 execute 均拒绝。
- 真窗口内坐标点击走完整链路成功（点计算器数字 7 并留证）。
- **决策：维持默认关闭 + 仅试验档，不放默认档。** 本机稳定不等于跨设备稳定：
  绝对坐标跨分辨率/缩放/多显示器/主题/任务栏自动隐藏仍会错位，护栏也挡不住
  "确认当时坐标本就是模型猜的"这一类错误。

### ③ 变异暴露的判据质量修复
- 任务栏测试原先只断言"抛错"，坐标碰巧也在窗口外，被窗口闸门先拦 →
  关掉任务栏检测仍能通过。升级为断言拒绝原因必须是"任务栏"，成为强判据。

### 验证
- 820/820 全量绿（3 skip）；7 轮变异全红（几何比对 / 窗口红区 / 任务栏 /
  基线记录 / revalidate 闸门 / execute 复核 / DPI 统计），还原后全绿，累计 34 轮。

## v0.17.0 — 2026-11-25 — 路线图第 2 项：L2 UIA 逐类放量

按控件类型把 L2 从"按钮 + 输入框"扩到菜单/树/表格，并把 UIA 残缺从一句报错
变成用户能照做的提示路径。

### ① 三个新能力
- `diagnose_uia`（只读，默认开）：报告控件数、类型分布、是否疑似 Electron，
  残缺时给四条退路（应用内辅助功能 / 自带快捷键 / 截图手动点 / 试验档坐标）。
- `ui_read_control`（只读，默认开）：读单个控件文字，覆盖树节点/表格行；
  密码/验证码/支付控件拒绝读取；读不到如实说没读到，截图不算验证。
- `ui_select`（写，默认关，需显式开启并逐项确认）：只选 MenuItem / TreeItem /
  DataItem / ListItem / TabItem 等选择型控件；真实控件类型不符即拒绝。
- `ui_click` / `ui_fill` / `ui_select` 的 locator 支持 `control_type`，
  确认前后都核对真实类型，定位漂移即拒绝，绝不换类型硬试。

### ② 真机逐类实测（tools/e2e_uia_tiers.py，7/7 PASS）
- 资源管理器真读 182 控件（43 Edit / 38 ListItem / 26 Button / 19 TreeItem）；
  真读树节点"桌面"、真选菜单项、隔离浏览器地址栏真写并读回一致。
- 计算器真点按钮并留截图证据；Chromium 窗口真诊断出 electron=True 与四条建议。
- 只用隔离进程与临时浏览器配置，用户浏览器、记事本文档和文件零改动。

### ③ 真机暴露并修掉的既有 bug
- `descendants(depth=10)` 在部分 UIA 元素上抛 `has_depth`，还把深层控件过滤掉
  （资源管理器只剩 7 个顶层控件）：改为全量遍历后自行截断。
- 当前 pywinauto 不识别 `{VK_NULL}`，填写直接失败：失败后退回纯文本输入。
- `iface_value` 在新版是属性不是方法，旧 `callable()` 判断让 ValuePattern 全废：
  加双形态兼容，读写都走 `CurrentValue` / `SetValue`；地址栏标签不再冒充文本值。

### 验证
- 792/792 全量绿（3 skip）；5 轮变异全红（选择白名单 / 退路提示 / 类型漂移 /
  敏感读取 / ValuePattern 兼容），还原后全绿，累计 27 轮。

## v0.16.0 — 2026-11-25 — 评测剩余缺口清零：UWP 覆盖 + 四项真入口复测

按路线图第 1 项推进，`docs/EVALUATION.md` 从 36 PASS / 8 PARTIAL / 1 FAIL /
5 BLOCKED 推到 **41 PASS / 7 PARTIAL / 0 FAIL / 2 BLOCKED**（不虚报 50/50）。

### ① 开始菜单 UWP 覆盖（#25）
- `system_actions._scan_uwp_apps` 从 Shell `AppsFolder` 枚举打包应用
  （Windows 11 计算器没有 `.lnk`，只有 AUMID），只收严格 AUMID 格式，
  复用危险名黑名单并新增危险 AUMID 词表；找不到/枚举失败只降级不影响 `.lnk`。
- 确认与执行前按 `app_id` + AUMID 双重绑定；`capabilities` schema 放行
  `u` 前缀 id；真机发现计算器并真启动 `CalculatorApp.exe` 后关停。
- **顺带修掉真安全 bug**：60 秒扫描缓存让复核看不到快捷方式目标变化（#46
  攻击面）。`revalidate` / `execute` 现在强制刷新后再对账，刷新失败按失败关闭。

### ② 四项真入口复测（tools/eval_gap_check.py，5/5 绿）
- #45：真 QLineEdit 承载 12001 字 → 工具层拒绝 12001 与 `\x00`，真剪贴板未变。
- #46：临时 `.lnk` 故障注入（不碰真实开始菜单）→ 改目标为 cmd.exe / 删除后
  revalidate 与 execute 都拒绝。
- #47：真 `MessageBoxW` 弹出 `#32770` 并置前台 → `target=active` 被阻断。
- #22：两个独立进程经 SQLite `last_undo` 完成创建 → 恢复 → 真撤销。
- 只隔离系统状态，不 mock 任何安全判据；副作用全部回收。

### 验证
- 767/767 全量绿（3 skip）；新增 14 条 UWP 判据（含真 Shell COM 枚举）。
- 5 轮变异全红（UWP 格式 / 复核强制刷新 / schema / 剪贴板上限 / 对话框阻断），
  还原后全绿，累计 22 轮。

## v0.15.0 — 2026-11-25 — 阶段 3 全双工语音：执行中进度播报 + 说话打断

按架构意见书第 ⑥ 条落地（阶段 1 自主执行与阶段 2 观察闭环成熟后再做）。
核心变化：播报进度时**不再停麦克风**，用户开口即可打断，打断后的旧识别结果
按 turn_id 作废，绝不把半句旧指令投给聊天层。

### ① 全双工内核（app/full_duplex.py，新模块）
- `TurnTracker`：单调 turn_id；打断即 `invalidate()`，迟到 ASR/TTS 回调按轮次丢弃。
- `ProgressAnnouncer`：进度播报节流（最小间隔 2.5s、同名步骤 8s 抑制、
  超长标签截断、retry 标记）；无效 step/total/label 不播。
- `BargeInDetector`：连续 3 帧人声才打断（约 60ms），打断后 1.5s 冷却；
  没在播报时不检测，咳嗽/翻椅子不误杀。纯逻辑、可注入时间、无 Qt 依赖。

### ② 播报 lane 接线
- `ChatPanel.progress_announce = Signal(dict)`：`_on_progress` 真发进度 payload；
  `main.py` 接 `voice_bar.announce_progress`。只在语音会话内播，普通打字聊天不出声。
- `system.enable_progress_voice` 默认开，可关；播报不叠加（上一条播完才播下一条），
  合成卡死 20 秒强制释放 lane，避免长任务播报堆积把 UI 卡住。

### ③ 说话打断（barge-in）
- 进度播报期间麦克风保持开启：这是和回复播报（半双工、停麦、播完再听）的关键区别。
- 命中打断 → 立刻闭嘴、清空播放缓冲、turn 失效、直接进入 8 秒指令采集；
  识别结果走 v0.11 既有插话路由（停止/紧急/普通排队），不另开控制通道。
- 旧 ASR 结果与旧 TTS 音频按 turn 丢弃；唤醒词命中也会停进度播报。

### 验证
- 753/753 全量绿（3 skip）；新增 31 条判据（内核 16 + 接线 15）+ E2E 3/3。
- 5 轮变异全红：关掉打断检测（单测+E2E 双证）、少一帧触发、断开接线、
  保留旧识别结果、无效进度也播——还原后全部重新变绿。
- 链路：ChatPanel 真进度信号 → 真 VoiceBar/真 VAD/真 BargeInDetector → 真打断 →
  真 ASR → 真插话路由取消 worker；只 mock TTS/ASR 网络与播放器出声。

## v0.14.0 — 2026-11-25 — 阶段 2 观察闭环：动作前基线 + 稳定等待 + 后验断言 + 视觉路由按供应商

按外部架构审查（docs/ARCH-REVIEW-2026-11-25.md）阶段 2 全量落地。
观点「截图是证据不是验证」贯穿始终：只有 UIA/OCR 可读文字才判后验达成；
画面未稳定 / 无可读证据一律 `unknown`，绝不凭截图宣称成功或重放副作用。

### ① ObservationService（app/observation.py，新模块）
- 目标重定位：句柄失效按标题找回；移动/缩放（rect 变、四元指纹不变）视为同一目标。
- 动作前基线：步骤认领时抓快照（仅带 hwnd/title 的窗口目标步骤），记 `baseline` 事件；
  观察失败只记 `baseline_failed`，不阻断动作与确认闸门。
- 画面稳定等待：连续 N 帧签名一致才算稳定，超时如实返回 `stable=False`——
  动作尚未刷新时绝不把中间态当最终结果。签名刻意不含截图字节。
- 语义后验断言 `assert_postcondition`：期望文字出现在 UIA/OCR 可读文本才 `met`；
  无可读证据 / 画面未稳 / 探针 degraded → `unknown`，绝不自动重放。
- OCR 降级：仅 UIA 读不到时触发；复用本地 `app.ocr`（不联网、不落盘）。
- 视觉坐标定位只给建议、**绝不执行点击**——mouse_click 高风险默认关的闸门不动。
- 可注入探针（window/uia/capture/ocr/clock/sleep），无 Qt、可测；15 条判据含真 win32 窗口探针测试。

### ② ProviderAdapter（app/provider_adapter.py，新模块）
- 修复真实 bug：当前配置 `provider=agnes` 却硬编码把 `deepseek-flash` 发给 Agnes。
- 解析优先级：显式 `ai.vision_model` > 按供应商能力（DeepSeek→deepseek-flash，
  其它供应商→其主模型）> 无 provider 回落历史默认（兼容 v0.12.0）。
- `ChatWorker._vision_model_override` 委托 Adapter；10 条判据（含 3 条既有兼容判据）。

### ③ unknown 再观察/重规划接进 AgentRuntime + ChatWorker 主循环
- `AgentRuntime.observe_and_resolve`：对 `recover()` 标为 reobserve 的步骤重新观察+
  语义断言；met→skip / not_met→replan / unknown→reobserve，三条路都不重放副作用。
- `recover()` 对观察确认 met 的步骤升级为 skip（带 `observed_verdict` 证据字段）。
- ChatWorker 收尾时一次性注入观察提示，让模型核对真实画面后决定继续/重规划
  （每轮只跑一次防死循环；无 observer / 无基线返回 unavailable，不编造结论）。
- 生产路径 chat_panel 默认注入 ObservationService，`agent.enable_observation=false` 可关闭。

### 验证
- 720/720 全量绿（3 skip）；新增 3 个判据文件 39 条（15+14+10）。
- 5 轮变异全红：截图判成功 / 第一帧判稳定 / 别家仍发 deepseek / met 不升级 / 不接线。
- E2E 真链路 3/3；开发版真启动无 crash；真 ChatPanel 注入点验证通过。

## v0.13.0 — 2026-11-25 — 架构审查落地：统一结果契约 + AgentRuntime 自主调度

按外部架构审查（docs/ARCH-REVIEW-2026-11-25.md）的三项剩余建议全量落地。
全双工语音 / 提权执行代理按结论放远期，未动。

### ① unknown 截图保留
- `ai_client.py` 的 `if not ok: action_image = None` 改为 `if not approved`：
  失败/unknown 结果最需要画面核对，截图与视觉模型切换照常保留，提示改为
  「请先核对画面判断真实状态，不得盲目重放」；用户明确拒绝（动作未执行）才丢图。
- 判据：unknown / failed 保留多模态截图、cancelled 丢弃（tests/test_vision_evidence_loop.py）。

### ② 统一 ActionResult 契约（app/action_result.py，新增）
- 三类历史结果（UI dict / 文件 dict / 字符串）无损归一化为单一真相源：
  `execution_status` / `verification`（verified/failed/unverifiable/unknown）/
  `observation`（含截图引用）/ `undo_receipt` / `idempotency_key` / 时间戳。
- `main.execute_verified` 改用契约构造，对外仍保持 4 元组兼容（655 条既有判据不受影响）；
  修正审查指出的 `verified=None → completed` 混淆——None 现为 unverifiable → 对外 unknown。
- `fill_verified=False` 在契约里降级为 failed 并保留警告文本；截图 base64 绝不进文本/日志。
- 判据：11 条（tests/test_action_result.py）+ 既有源码判据升级为行为判据。

### ③ AgentRuntime 抽取（app/agent_runtime.py，新增）
- 独立于 Qt 的任务状态机：持有 WorkflowRuntime（复用拓扑/依赖/失败策略/预算），
  提供 `actionable()/claim()/complete()/recover()/check_budget()`。
- 追加式事件日志 EventJournal（plan/claim/verified/result/aborted/replan/
  interrupted/task_end），幂等键 + 验证结论 + 观察证据（不落 base64），可 JSONL 导出。
- 恢复对账 `recover()`：verified→skip、unknown/认领未完成→reobserve（绝不盲目
  重放有副作用的动作）、未认领→pending。
- 三道预算闸：副作用数 / 模型轮数 / 墙钟秒数。
- ChatWorker 真实接线（非平行实现）：计划批准后建立 Runtime，底层 WorkflowRuntime
  共享；每步执行前 claim、执行后用统一契约 complete；收尾催办从「还有 N 步」
  升级为运行时给出的精确规格（工具名+参数+来源序号）——调度由运行时决定，
  模型负责执行与解释，不再是唯一步骤指针。

### 验证
- 14 条 Runtime 判据 + 11 条契约判据 + 既有判据升级；全量 **681/681 绿**（3 skip）。
- 7 轮变异验证全红：① 截图丢弃回退（2 红）；② None→completed 回退（5 红）、
  fill_verified 不降级（2 红）；③ recover 不区分验证结论（1 红）、不创建 Runtime（2 红）。
- 端到端真链路冒烟 3/3（tools/e2e_smoke_v012.py）：真 ActionWorker + 真 capabilities
  + 真文件写入 + 备份凭据 + 催办 + 回滚 + Runtime 事件日志/恢复对账。
- 开发版真启动存活验证（PID 存活、无 crash.log）。

## v0.12.0 — 2026-11-25 — 长任务扩展：断链修复 + 凭据回滚 + 上限提升 + 收尾催办

### P0 修复
- **resolve_action 签名断链**：main.on_ok 带 `image_url` 调用 `chat.resolve_action(...)`，
  chat_panel/worker 签名缺该参数 → 所有成功动作 TypeError 断链。签名补参 + 全链透传
  （app/chat_panel.py）。
- **undo 凭据链修复**：execute_verified 返回 4 元组（新增第 4 项 undo_backup），
  ActionWorker ok Signal 扩为 6 参数，on_ok 把备份凭据并进 `value["result"]` 后入回滚栈
  ——此前批量回滚对文件/Office 写入类动作实际失效（凭据被丢弃）。
- **fill_verified 不再丢弃**：读回验证不一致加「⚠ 读回验证不一致」警告前缀；
  无法自动验证加「请目视核对」后缀。模型与用户都能看到"写入成功但内容可能不对"。

### 长任务能力
- **上限提升**：agent.max_steps 默认 6→12、上限 12→32；workflow_max_side_effects
  默认 6→16、上限 6→32；workflow.MAX_STEPS 6→32。0/假值仍回落默认值（历史语义保留）。
- **视觉模型可配置**：`ai.vision_model` 配置项替代两处硬编码 `deepseek-flash`
  （动作截图 + 只读工具截图），空/缺省回落原值。
- **收尾催办**：模型宣告完成但已批准计划还有可执行步骤时，注入一条系统催办
  （恰好一次，防死循环），让模型继续按计划调工具。
- **任务完成判定**：工作流有失败步骤（或被 abort）时任务记「incomplete」而非
  「completed」（ChatWorker.last_workflow_has_failure + chat_panel 判定）。

### 验证
- 新增 tests/test_long_task.py 18 条判据；3 个既有测试适配新契约（6 元组 Signal、
  催办轮次、MAX_STEPS 动态判据）。
- 5 轮变异验证全部触发判据红（变异点落在真执行链路上；还原用脚本，绝不用 git restore）。
- 全量 655/655 绿（Python312）。
- 端到端真实链路冒烟 3/3（tools/e2e_smoke_v012.py）：真 ChatWorker + 真
  ActionWorker/revalidate/capabilities.execute，验证计划→批准→真写入→凭据入栈→
  催办→回滚恢复原文件→失败判定 incomplete 全链路。
- 开发版真启动存活验证（吸取 v0.11.1 教训）。

## v0.11.1 — 2026-11-25 — 紧急修复：启动即崩（UnboundLocalError）

- **问题**：v0.11.0 的语音紧急刹车接线 `chat.emergency_interrupt.connect(_interrupt_all)`
  被放在 main.py 第 448 行（reply_failed 接线之后），而 `_interrupt_all` 定义在第 806 行。
  Python 函数体内赋值过的名字一律视为局部变量，提前引用即触发
  `UnboundLocalError: cannot access local variable '_interrupt_all'`，启动即崩。
- **修复**：接线挪到 `_interrupt_all` 定义之后（第 1113 行，紧邻热键接线
  `pet.interrupt_hotkey_pressed.connect(_interrupt_all)`，两个入口语义上走同一条
  刹车回滚链路），原位置留注释防再犯。
- **验证**：AST 校验脚本确认全部 connect 引用行号大于定义行号；全量测试 637/637 绿；
  EXE 真实启动存活验证无崩溃。教训已记工作日志：接线类改动必须真启动验证，
  单测 mock 不覆盖 main() 内的定义顺序问题。

## v0.11.0 — 2026-11-24 — 动作后观察循环 + 语音插话控制通道

### 核心改动一：观察循环（observe_screen 让模型看真实屏幕再决策）
- **新只读工具 `observe_screen`**（app/environment.py + app/ai_client.py）：
  主动截取前台窗口可见区域，复用 `_capture_window_data_url`（掩蔽小伴自身
  浮层），截图经既有 `_vision_image_url` 视觉通道作为图片送 deepseek-flash，
  模型下一轮基于真实画面决定继续、重试还是换路径。
  - 安全边界：前台是小伴自己时拒绝（防自指截图循环）；无前台窗口/截图失败
    明确报错，绝不编造屏幕内容；截图仅内存处理，不落盘、不单独联网。
- **系统提示新增「观察循环铁律」**：不要假设操作已生效。带截图证据的动作
  （ui_click/ui_fill 等）先核对画面再决策；无证据动作（send_hotkey、
  open_app、focus_app、window_control、adjust_volume、open_settings、
  media_control）执行后必须先 observe_screen 观察真实屏幕再续做。
  看到 expected 效果就继续，没看到就向用户说明，不凭空声称成功。
- **get_active_window_text 分工明确**：前者用于用户要求分析界面内容，
  observe_screen 用于动作后核对屏幕状态；动作留证描述同步修正
  （v0.10.3 起动作截图会进模型，旧文案「不进模型」已过时）。

### 核心改动二：语音插话（任务运行期间语音是可随时插话的控制通道）
- **问题**：旧版任务运行中语音转写只排队（voice_queue），等任务跑完才发；
  说「停下」永远不会及时生效。
- **本地意图判定**（app/chat_panel.py `classify_voice_interrupt`）：
  剥唤醒词（支持连续唤醒词「小伴小伴，停下」）→ 去标点 → 迭代剥离首尾
  口语修饰（先/请/吧/了等）→ 与短语表精确比对。分类：
  - `stop`（停下/暂停/取消/算了/别做了…）：立即取消当前请求、清空排队
    语音，不进模型；
  - `emergency`（紧急刹车/住手/立刻停…）：升级发 `emergency_interrupt`
    信号，主程序接线到既有紧急刹车链路（停止执行 + 逆序回滚本批已执行
    动作）；
  - `pass`：普通内容照旧排队，不误杀（「停下之后帮我关窗口」这类带实质
    后续内容的句子不受影响；超过 16 字的长句不做关键字拦截）。
- 采集链不变：VoiceBar 本就持续监听，识别/播报后自动回到采集，插话
  通道零新增硬件访问。

### 测试
- 新增 12 项回归（tests/test_observe_screen.py），改坏必红判据：
  observe_screen 不带 `_vision_image_url` 必红（视觉通道断线=盲跑回归）、
  前台是小伴自己不拒绝必红、无窗口不报错必红、截图失败静默必红、
  只读分发不认 observe_screen 必红、工具未注册/无进度标签必红、
  系统提示缺观察铁律/缺无证据动作清单/缺工具分工必红。
- 新增 17 项回归（tests/test_voice_interrupt.py），改坏必红判据：
  唤醒词剥离（含连续唤醒词）失效必红、19 个停止词/8 个紧急词任一漏判
  必红、长句/非开头关键字/带后续内容的句子被误杀必红、任务运行中
  停止指令不取消 worker 必红、排队语音未清空必红、紧急指令不发信号必红、
  空闲时普通转写改走 send 路径回归。
- 全量 637/637 绿（634 通过 + 3 跳过）。

## v0.10.3 — 2026-11-24 — 动作结果标准化 + 操作后截图成为模型视觉输入（观察闭环第一步）

### 核心改动
- **ui_actions 五个动作 execute 返回结构化 dict**：`{"summary", "window",
  "evidence", ...}`。旧版返回 `(文字, 元数据)` 裸元组，统一执行器 `str()` 后
  把几 MB 的 base64 截图证据塞进纯文本、SQLite 日志和撤销记录——模型看不懂、
  日志爆体积。现在摘要文字与证据分离，证据只走内存视觉通道，不落任何文本存储。
- **verify 约定对齐**：软件操作 verify 返回 `(True/False/None, 说明)`，与
  文件/系统/浏览器模块一致；不再返回恒 `"unknown"` 字符串（旧实现被主程序
  按布尔解包，unknown 语义丢失且状态永远误报 completed）。
- **ui_fill 执行时读回验证**：写入后立刻读控件 UIA name 比对，一致→
  `fill_verified=True`（摘要写明"读回验证一致"），不一致→False（摘要写明
  "读回内容与写入内容不一致"）。写完读回避免按旧 locator 重新定位的坑
  （Edit 控件 name 写入后会变成新文本）。
- **操作后截图成为模型视觉输入**：ActionWorker.ok 新增第五参数携带截图
  dataURL → ChatWorker.resolve_action 队列传递 → 动作 payload 附
  `visual_note` + 多模态 `image_url` 内容送 deepseek-flash 视觉模型复核，
  复用只读工具既有视觉通道。失败/取消的动作自动丢图、不切视觉模型。

### 测试
- 新增 14 项回归（tests/test_action_evidence.py 8 项 + test_vision_evidence_loop.py 6 项），
  改坏必红判据：execute 返回裸元组必红、摘要混入 base64 必红、verify 恒
  "unknown" 必红、读回不一致仍报 True 必红、失败动作带图必红、无图切视觉
  模型必红。全量 608/608 绿（605 通过 + 3 跳过）。

## v0.10.2 — 2026-11-24 — 修复 ui_fill 写入失败 + 开放高危 UI 操作权限

### 修复
- `ui_fill`（填输入框）调用新版 pywinauto 已移除的 `set_edit_text` 方法，
  对多数控件实际写入必失败。改为分级写入：UIA ValuePattern.SetValue 优先，
  失败回退 `type_keys` 键盘输入。实测记事本写入成功。
- 新增 4 项回归测试（含「set_edit_text 调用守卫」改坏必红变异锁）。

### 权限调整
- `permissions` 三个高危开关默认放开：`allow_ui_click`（点按钮）、
  `allow_ui_fill`（填输入框）、`allow_mouse_click`（坐标点击）→ true。
  既有护栏不变：密码框/验证码/支付控件拒填、危险快捷键黑名单、
  窗口指纹校验、每次动作截图留证、`ui_mode=confirmed` 执行前仍需用户确认。

## v0.10.1 — 2026-11-24 — 非正方形素材等比显示修复 + 左键改摸摸交互 + 新增特朗普形象

### 新增形象
- 内置「特朗普」（trump-video）桌宠包：320×320 正方形、5 个状态 GIF
  （idle/wave/happy/sleep/think，各 15 帧、5fps）+ pet.png 静态底图，
  素材来源为真实视频转包；设为默认形象（config current 切换），
  原默认 shuaige（帅哥）包保留，可在设置面板随时切回。

### 交互调整
- 左键单击桌宠不再弹出电脑管家面板，改为「摸摸」交互（播放开心动画）；
  管家面板入口保留在右键菜单第一项。双击打开 AI 对话、右键菜单、滚轮缩放均不变。
- 新增 2 项 AST 回归测试（单击不得弹面板 / 右键菜单必须保留面板入口）。

### 修复
- v0.10.0 发现：boss 包素材为竖版（116~236×220 不等），而旧绘制逻辑把任何素材
  强行拉伸填满 144×144 正方形画布 → idle 状态（116×220 瘦高素材）显示为宽扁变形。
  鼠标悬停切到更宽的 wave.gif 后歪得不明显，看起来像「恢复正常」，实为同一问题。
- `app/pet_sprite.py` 新增 `_fit_rect()`：按素材原始宽高比等比缩放（aspect-fit），
  水平居中、底部对齐（桌宠站在"地面"上）；GIF 动画与 pet.png 静态图两条绘制路径
  全部走该函数。正方形素材（shuaige 帅哥包）行为完全不变。
- 新增 6 项回归测试（瘦高/宽扁/正方形/退化尺寸/静态图渲染/boss 端到端比例）。

## v0.10.0 — 2026-11-24 — 桌宠形象更换（skins）

支持一键更换桌宠形象：内置形象下拉选择 + 导入 zip 角色包，运行时热切换不用重启。

### 新功能
- `app/skins.py`：形象发现/安装/切换模块。
  - `list_skins()` 扫描 `pets/` 下所有合格形象（有 pet.png 或 gif/idle.gif）。
  - `install_skin_zip()` 导入 zip 角色包：自动识别嵌套包根
    （`pet-pack/pack/boss/gif/idle.gif` 这类多层包裹）、扁平包两种结构；
    形象名取自包内最内层文件夹或 zip 文件名，非法字符自动清理。
- 设置面板「桌宠」tab 新增形象下拉框（显示每个形象缺哪些状态动图）+
  「导入角色包…」按钮。
- `PetWindow.apply_skin()`：运行时热切换形象，wave/sleep 状态安全回落 idle。

### 安全护栏（延续 file_ops 习惯，fail closed）
- zip-slip 防护：拒绝绝对路径与 `..` 穿越（预检 + commonpath 双层）。
- 只收 png/jpg/gif/md/txt/json 成员；拒隐藏文件；拒 >32MB 单文件、>64MB 包。
- 绝不覆盖同名形象：boss 已存在 → 自动存为 boss-2、boss-3……
- 校验失败自动清掉半成品目录；`gif/idle.gif` 必须有（否则桌宠不会动）。

### boss 角色包
- 大哥提供的「boss桌宠角色包（五状态）」已内置：`pets/boss/`（pet.png + 五状态
  GIF idle/wave/happy/sleep/think，全部带透明通道），设置里直接可选。

### 接线
- pet_sprite.py：新增 `reload_artwork()`/`available()`，形象切换时重建 artwork 缓存。
- settings_panel.py：形象下拉 + 导入；保存时把 `pet.current` 写入 config。
- pet_window.py：`apply_skin()` 热切换。

### 验证
- 新增 tests/test_skins.py（23 项）：发现/校验/安装（嵌套包/扁平包/拒绝覆盖/
  zip-slip/坏后缀/缺 idle/名字清理）/切换持久化，临时目录隔离。
- 新增 tests/test_skins_boss_real.py（3 项）：真实 boss zip 端到端安装 + Qt 渲染
  绘制一帧（素材缺失或 PySide6 不可用自动跳过）。
- 变异测试（改坏必红）：唯一名逻辑、idle 校验、switch 持久化、strip 结果污染、
  commonpath 反转——5 类变异全部被抓红。
- 全量回归 582/582 绿（1 个平台条件 skip）。

## v0.9.0 — 2026-11-24 — 全套文件操作 + 办公文档编辑

补齐模型最大的能力缺口：之前只能"新建 txt/md/csv 到小伴输出"，现在可以读写整理
Desktop / Documents / Downloads / 小伴输出 四个白名单根目录内的文件，并能编辑
已有的 Excel / Word 文档。

### 新引擎
- `app/file_ops.py`：7 个动作五段式引擎（validate/revalidate/execute/verify/undo）——
  `append_text_file` 追加 / `overwrite_text_file` 覆盖 / `make_dir` 建文件夹 /
  `copy_file` 复制 / `move_path` 移动重命名 / `delete_path` 删除。
- `app/office_ops.py`：2 个办公动作——`xlsx_write_cells`（openpyxl 写单元格，
  保留原有数据与格式）/ `docx_write_text`（python-docx 追加段落，可选样式）。
  两者只能改已存在的文档，不能新建。

### 安全护栏
- 白名单：四根（Desktop/Documents/Downloads/小伴输出）之外一律拒绝；拒绝链接与
  重解析点（symlink/junction/OneDrive 占位）。
- TOCTOU 防护：确认时记录 size + mtime_ns + st_ino 指纹，执行前复核，文件变了就拒。
- 备份 fail closed：覆盖/追加/办公写入前自动备份到 `名称.bak-时间戳`；备份失败不写入；
  写入失败自动从备份恢复。
- 删除只进回收站（send2trash），不直删；只允许空文件夹；回收站不可用直接抛错取消。
- move/copy 目标已存在一律拒绝，绝不静默覆盖。
- 权限：8 个新动作统一挂 `allow_file_write` 总闸，全部高危（逐项确认，auto 档不豁免）；
  undo 覆盖 7 个动作（delete_path 提示手动从回收站还原）。

### 接线
- capabilities.py：`_ACTION_META` +8、引擎路由（file_ops/office_ops）、
  `check_toggle`/`check` 闸门、`scope_label`（file:ops:根目录名）。
- actions.py：`ACTION_NAMES`/`HIGH_RISK_ACTIONS`/`UNDOABLE_ACTIONS` 更新。
- settings_panel.py：allow_file_write 开关文案更新为覆盖文件管理 + Office 编辑。
- ai_client.py：模型可见工具 25→33 个；system prompt 新增文件管理/办公编辑行为约束
  （破坏性动作必须复述目标、绝不整理用户未提到的文件、不写敏感信息）；进度标签 8 个。
- packaging spec：hiddenimports 加 `app.file_ops`/`app.office_ops`/openpyxl/docx。

### 验证
- 新增 tests/test_file_ops.py（18 项）+ tests/test_office_ops.py（16 项）：真文件/真
  xlsx/docx 往返 + undo 恢复、白名单/穿越/重解析点拒绝、TOCTOU 拒改、备份 fail closed、
  删除走回收站、registry 权限链端到端。
- 全量回归 **556/556 通过**（541 基线 + 15 新增，1 项环境跳过）。
- 修复 file_ops.py validate 中 scandir 迭代器未关闭的 ResourceWarning。

## v0.8.0 — 2026-11-24 — auto_mode 总开关（L3）+ 紧急刹车热键

自动化实验的 L3 本体与唯一物理刹车，配套上线（刹车不能后补）。

### A：auto_mode 总开关（L3 本体）
- `permissions.auto_mode` 新配置档位：`confirmed`（默认，逐项确认）/ `auto`（非高危免问）。
- main.py 确认链路新增 auto 分支（会话信任分支之后）：`auto` 下非高危动作免弹窗直接执行，
  **高危动作（is_high_risk）不在此分支，仍逐项弹窗——硬闸门不放宽**。
- 免问路径仍走 `run_action_async`：revalidate / 目标复核 / verify 全部保留，目标变化照样拦回重确认。
- 与会话信任并存不叠加：trust 分支在前，审计里可区分 `session_trust` 与 `auto_mode` 两种放行原因。
- 设置面板「权限」页新增「自动执行档位」下拉；审计快照/diff 收录 `auto_mode`（按字符串比较）。
- `eval_recorder.infer_tier` 同步精确化：`auto_mode == "auto"` 才判 L3（防字符串真值误判，
  默认值 "confirmed" 会被误判成 L3 的坑已排除并加回归测试）。

### B：紧急刹车 Ctrl+Alt+End（物理中断热键）
- 全局热键 `hotkey.INTERRUPT_HOTKEY_ID=3`，注册失败自动降级 `ctrl+alt+pause`，不阻塞启动。
- 按下即：① 置全局停止标志——刹车生效期间新的动作/计划确认一律拒绝并 resolve（不悬死）；
  ② 逆序撤销本批已执行且可撤销的动作（复用 RollbackBatch，不弹确认框直撤）；
  ③ 托盘气泡 + 状态行汇报回滚结果。幂等：重复按不会重复撤销。
- 解除方式：发送任意新消息（`chat.input.returnPressed` 钩子）。
- 说明：正在执行中的单个动作无法强停（ActionWorker/子进程无取消句柄，架构现状）；
  刹车语义 = 「不再开始下一个动作 + 撤销本批已完成动作」，并在设置提示中明示。

### 验证
- 全量 **515/515 通过**（501 基线 + auto_mode/刹车专项 14）。
- 改坏必红四项：auto_mode 分支删 is_high_risk 排除（高危被放行）/ 确认闸门短路刹车检查 /
  _interrupt_all 去幂等保护 / infer_tier 放宽回真值判断 —— 均红；恢复全绿。
- AST 接线判据照抄 trust 测试模板：精确到具体 If 节点的条件，防止其他分支的关键词蒙混过关。

## v0.7.0 — 2026-11-24 — 自动化评测记录器（纯观测）

为「放开权限、测全自动能到哪一档」的实验补上数据基础。纯观测，**不改任何权限闸、确认逻辑或 UI 视觉**。

- 新增 `app/eval_recorder.py`：`EvalRecorder` 按 task_id 在内存累计，任务结束时落库一次。
- `app/memory.py` 新增 `eval_runs` 表（task_id 唯一）+ `record_eval_run/eval_runs/eval_run_for_task/eval_tier_summary`。老库自动建表，无需迁移。
- 记录字段：档位（L0-L3）、权限快照 JSON、动作确认框次数、计划批准框次数、安全边界拒绝次数、人工补救次数（续跑数）、动作数、耗时、终态。
- 档位由权限快照离线推导（`infer_tier`）：L3=auto_mode 总开关（当前未实现，恒 False）、L2=会话信任开、L1=仅 all_once、L0=全关。不引入新的运行时概念。
- 埋点四处：任务起点（发送/续跑）登记快照、动作确认框弹出 +1（批量放行/会话信任两个免弹框分支不计数）、计划批准框 +1、安全边界拒绝 +1（validate 与 revalidate 两处）。
- 数据只写本机 `memory.db`，不上传、不进模型上下文、不影响授权。可离线导出画「自动化等级 × 成功率/耗时/确认次数」曲线。

### 验证
- 全量 **501/501 通过**（原 479 + 专项 22）。
- 改坏必红五项：删 inc_confirm 埋点 / infer_tier 判错档位 / 落库漏记 confirm_count / 短路 finish 钩子 / 确认计数放进免弹框分支之前 —— 均红；恢复全绿。
- 新增行为级判据 `test_finish_hook_actually_runs`：直接调用 `_finish_task` 验证钩子真的执行，静态字符串判据查不到死分支的弱点已修补。

## v0.6.0 — 2026-11-24 — 删除可撤销 + 会话信任分级（P1/P2）

按大哥提出的两项短板推进，一次只动一块，各自跑完「实现→改坏必红→全量回归」。

### P1：用户可见删除进回收站
- 新增 `app/actions.py::_trash_file`，走 `send2trash`（系统回收站），删错可以捡回，
  兑现「所有文件操作可撤销」的项目哲学；此前 `os.remove` 直删不留后路。
- 两处用户可见删除已切换：`clean_temp_files`（清理临时文件）、`undo create_text_file`（撤销创建文件）。
- **fail closed**：回收站不可用（如网络盘/U 盘）时抛错、文件保留，绝不退回永久删除。
- `voice.py` 的 edge-tts 内部音频缓存保持 `os.remove`——纯内部临时文件，不该污染回收站。
- 清理结果文案如实说明「已移入回收站，清空回收站后才真正释放空间」。
- 依赖：`requirements.txt` 加 `send2trash>=1.8`；spec 加 hiddenimport（延迟导入静态扫不到）。

### P2：会话信任分级（缓解确认疲劳）
- 新建 `app/trust.py`（零 Qt / 零副作用）：同一动作累计确认 N 次（默认 3）后本会话免弹窗；
  **高风险动作永不免确认**（硬闸门不依赖配置开关）；拒绝/取消不计数；会话=进程内存态，
  重启或开新对话即清零，不落盘。
- 借鉴 AgentDesktop 的 `permissions.py` 骨架，但补上它缺的两条：N 次计数 + 高风险硬闸门
  （AgentDesktop 的会话信任排在风险判断之前，会绕过 EXTERNAL 白名单等保护，方向相反，不能直接搬）。
- 接入：`main.py` 确认边界判断免问（仍走 ActionWorker revalidate，目标变化照常拦截）；
  只有点「允许」才记账；免问分支二次硬排除高风险；新对话信号接信任重置。
- 配置：`allow_session_trust`（默认开）+ `trust_threshold`（默认 3，范围 2-10），设置面板可改。
  关掉总开关等效于阈值不可达，高风险规则始终生效。

### 验证
- 全量 **479/479 通过**（原 450 + P1 专项 6 + 信任引擎 14 + 接入判据 9）。
- 变异「改坏必红」：两处删除换回 os.remove → 红；高风险闸门失效/拒绝也计数/阈值不加 trusted → 红；
  免问分支去掉高风险硬排除/去掉记账 → 红。
- 注意：测试暴露过接入判据弱点（整函数 dump 会被批量分支的 is_high_risk 蒙混），已改为精确定位免问 If 节点。

## v0.5.0 — 2026-11-24 — 跨软件工作流编排（Phase 3 短板③）

按《docs/PHASE3-PROPOSAL.md》落地「③ 工作流编排」，至此三项短板全部完成。
新建纯逻辑引擎 `app/workflow.py`（零 Qt / 零副作用，全部护栏可行为级 + 变异测试）。

### 新增能力
- **依赖 DAG**：plan 步骤可声明 `depends_on`（1 起编号）、`on_fail`（abort/continue/ask）。
  循环依赖、自依赖、悬空引用在提案阶段拒绝；拓扑排序决定执行顺序。
- **失败策略**：abort 停整条；continue 只保留不依赖失败步骤的独立步骤；ask 暂停。
  依赖未成功的步骤自动跳过，返回 `blocked_dependency`，不调用任何执行器。
- **一次批准整条流水线** `approval_scope=all_once`：高风险步骤也一次授权，
  但**执行前每步仍 revalidate**——目标变化照样拒绝并重新确认（未授权时降级为 low_only）。
- **整体回滚**：`RollbackBatch` 记录批量执行过的可撤销动作，托盘「撤销整条工作流」
  按逆序 undo；不可撤销步骤在计划预览里标红提示，不进回滚栈。
- **执行上限**：副作用步数（默认 6）与最长时长（默认 300 秒）可配置，超限自动停。
- 权限开关 `allow_all_once` 默认关，设置→工作流里显式开；上限两处可调。

### 验证
- 全量 450/450（原 416 + 引擎 29 + 接入 5）。
- 变异「改坏必红」六项：循环检测 / 依赖阻塞 / 逆序回滚 / scope 白名单 /
  revalidate 目标复核 / 依赖跳过（continue 策略隔离）——全部真实变红，恢复后全绿。

## v0.4.0 — 2026-11-24 — 操作任意软件内部（Phase 3 短板①）

按《docs/PHASE3-PROPOSAL.md》落地「① 任意软件操作」，分三层开放，能力越大护栏越前置。

### 新增能力（新建 `app/ui_actions.py`，5 个能力全注册进 CapabilityRegistry）
- `send_hotkey`（L1）：向已绑定并确认的目标窗口发送一个快捷键组合。
- `read_ui_tree`（L1，只读）：列出目标窗口控件（type/name/auto_id/矩形），让 AI 看见软件内部。
- `ui_click` / `ui_fill`（L2）：点击控件 / 填写输入框；控件定位来自真实 UIA 树，不靠猜。
- `mouse_click`（L3 坐标点击）：默认关闭，仅试验档，最不稳。

### 六道护栏（默认守规矩）
1. 窗口四元指纹绑定（hwnd+pid+进程名+标题），revalidate 逐项核对，窗口一变即拒绝重弹确认。
2. 危险快捷键黑名单：Alt+F4 / Win+R / Ctrl+Alt+Del / 任务管理器 / 锁屏 / 切换窗口等直接拒绝；
   写法规范化后比对（`Win+R` 与 `r+win` 都能命中），解析不了按危险处理（fail closed）。
3. 危险按钮词（删除/发送/付款/卸载/转账等）强制逐项确认，即使计划已批准。
4. 敏感输入拒绝：UIA `IsPassword` + 名称关键词（密码/验证码/支付/卡号），validate 与 execute 两段都查。
5. UIA 树不完整（Electron/Chromium）只报错提示手动，绝不静默降级到坐标乱点。
6. 截图留证：动作后截目标窗口内存 data URL（不落盘、不进模型请求），出事可回看。

### 配套改动
- 权限：`ui_mode`（off/confirmed/trial）+ 5 个动作开关，写操作默认全关、读树默认开；
  设置面板加「软件操作」区块，system prompt 写明「先看→再定→后动」与红区边界。
- 红区：系统外壳/对话框/权限提示/任务管理器/注册表编辑器/命令行/小伴自身一律拒绝操作。
- 审计：permission_audit 同步记录新开关（ui_mode 按字符串比较，不是布尔）。

### 验证
- 全量 416/416 测试通过（新增 29 项）。
- 变异测试「改坏必红」三项全过：放开危险快捷键黑名单/去掉窗口标题核对/放行密码框均变红。
- 注：方案里写的「Ctrl+Alt+Q 作紧急制动」实际是唤起对话键，本轮未新增制动热键，
  逐项确认 + 全局窗口指纹复核已覆盖主要制动场景。

## v0.3.0 — 2026-11-24 — 系统维护闭环（Phase 3 短板②）

按《docs/PHASE3-PROPOSAL.md》建议顺序，落地「② 系统维护闭环」：诊断 → 修复 → 复测。

### 新增能力（注册进现有 Capability 链路，复用确认/复核/审计/撤销）
- `end_process`：结束高占用进程。四道闸门——进程名白名单、系统关键进程黑名单、
  可执行文件必须在 Windows 目录之外、PID+名称+创建时间+路径绑定（确认后变化即拒绝）；
  永不结束小伴自身及其父进程链。
- `toggle_startup`：禁用「当前用户 Run」启动项，原命令和注册表类型保留，可撤销原样恢复；
  绝不碰 HKLM / RunOnce / 启动文件夹。
- `rebuild_index`：重建本机文件搜索索引（只更新元数据，不动用户文件）。
- `network_repair`：仅刷新 DNS 或重获 IP，固定 `ipconfig` 参数、shell=False。

### 配套改动
- `get_top_processes` 新增真实 PID，结束进程必须先实测、不编造。
- 权限闸门：三个有副作用的修复默认关闭、索引重建默认开；设置面板加开关，
  system prompt 写明闭环流程和红区（驱动/服务/System32/杀毒防火墙只给手动指引）。
- 撤销栈泛化：`main.py` 从「只认 create_text_file」改为按 `has_undo` 判断。

### 验证
- 全量 387/387 测试通过（新增 27 项）。
- 变异测试「改坏必红」三项全过：放开系统关键进程闸门/放开白名单/撤销不还原注册表类型。
- 真 winreg 往返：自建 HKCU 测试键验证撤销按原命令、REG_EXPAND_SZ 原类型写回。
- 打包 v0.3.0：`app.maintenance` 已确认编入 EXE 的 PYZ 归档；桌面快捷方式目标不变，
  自动指向新版 EXE；打包内 config 保留 shuaige 形象。
