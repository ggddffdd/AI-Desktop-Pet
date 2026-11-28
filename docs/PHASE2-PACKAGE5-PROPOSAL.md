# 阶段 2 第五包方案：看屏幕通用流程串成一个动作

> 状态：**方案待拍板** ｜ 日期：2026-11-28 ｜ 目标版本：v0.62.0
> 实施分工：后续代码改动由 WorkBuddy 全程代工（不再走「它改、我跑回归」）；每轮仍按门禁：全量绿 → 变异改坏必红 → 真机 → 打包验包 → 提交 → 大哥点头才推。

---

## 一、要解决的问题

阶段 2 第一包（v0.58.0）CHANGELOG 原文留下的待做：

> 看屏幕通用流程（截图→找字→点→再截图核对）串成一个动作。

现在的实际做法是模型自己拼两步：

1. `find_text_on_screen`（只读）→ 拿到中心点坐标；
2. `mouse_click`（高风险）→ 传入坐标点击；
3. 靠提示词催促 + `observe_screen` 事后核对。

三步拼有三个真实坑：

| 坑 | 后果 |
|---|---|
| 坐标裸露给模型 | 模型可能猜坐标 / 抄旧坐标，绕过「坐标来自真实截图」的铁律 |
| 两步之间窗口漂移 | 确认后窗口被移动/遮挡/分辨率变化，坐标打到别的软件上 |
| 核对靠自觉 | 两步没有共享「点后该看到什么」，容易嘴炮「已打开」 |

已有的 `open_chat_conversation` / `search_chat_conversation` 是**会话专用**动作（左列约束 + 标题栏核对），很好地解决了会话场景；但任意自绘软件的任意按钮仍只能两步拼。**第五包就是补这个通用兜底。**

---

## 二、方案：新增一个动作 `click_text_in_window`

中文标签：**点击窗口里的文字**。一次确认，内部把「绑定→截图→找字→唯一命中→几何护栏→点击→复扫核对」做成一个原子动作。

### 参数（schema）

| 参数 | 必填 | 说明 |
|---|---|---|
| `title` | 是 | 目标窗口标题（精确，走现有四元指纹绑定） |
| `text` | 是 | 要点击的文字（1–80 字，复用 `screen_text.validate_target_name`） |
| `region` | 否 | `full`（默认）/ `top` / `left-top`，复用 `screen_text.relative_region` |
| `expect_text` | 否 | 点后期望出现的文字（如点「确定」后期望「保存成功」），用于强核对 |

**关键：参数里没有 x / y。** 坐标在内部由本次 OCR 的 `found["best"]["cx/cy"]` 产生，模型既看不到也传不进来——从根上堵住猜坐标。

### 执行流程（一个函数内完成）

| 步 | 动作 | 复用现有件 | 失败即 |
|---|---|---|---|
| 1 | 四元指纹绑定 + 置前台 | `_check_fingerprint` / `_ensure_foreground` | 拒绝，不点 |
| 2 | 目标窗口截图 + 多倍数 OCR + 投票 | `_scan_window` / `screen_text.locate` | 拒绝，不点 |
| 3 | 唯一命中判定 | `found["found"]` / `found["ambiguous"]` | 歧义/没找到 → 停手，不猜 |
| 4 | 点击瞬间重采几何 + 红区判定 | `coord_guard.guard_point` / `still_valid` | 拒绝，不点 |
| 5 | 下发左键单击 | `pywinauto.mouse.click` | 捕获异常 |
| 6 | 复扫窗口做点后核对 | 二次 `_scan_window` + `expect_text` / 目标文字变化 | 如实记 `verified` |
| 7 | 返回带 evidence 的结果 | `_capture_evidence` | — |

### 点后核对的诚实分档（和 v0.57 证据闸衔接）

| 情形 | `verified` | 含义 |
|---|---|---|
| `expect_text` 在复扫里出现 | `true` | 强核对，算已确认 |
| 无 `expect_text`，但目标文字点击后消失/画面变化 | `"partial"` | 弱核对，如实说「画面已变，未确认具体效果」 |
| 画面无变化 / 复扫失败 | `false` | 如实说「点击已下发，未确认」；证据闸继续催 `observe_screen` |

**绝不**把「点击成功」等同于「效果达成」。

---

## 三、安全设计

| 护栏 | 做法 |
|---|---|
| 风险档 | `("high", "input", False)` —— 高风险、输入类、不可撤销；`auto` 档不豁免，逐项确认 |
| 权限闸 | 复用 `allow_mouse_click`，**不新增权限开关**（大哥设置页不用多勾一个） |
| 坐标来源 | 只来自本次 OCR 投票结果；无 x/y 参数；几何护栏 `guard_point` 限窗口矩形内 + 屏幕红区/任务栏外 |
| 确认→执行漂移 | execute 阶段重采指纹 + `still_valid`，漂移即取消（复刻 `mouse_click` 的做法） |
| 危险词 | `text` 命中 `_DANGEROUS_WORDS`（发送/删除/支付/卸载/下单…）→ **直接拒绝， fail closed**，守住「微信发送」「支付」禁区 |
| 歧义停手 | `ambiguous=true` → 返回「有多处相近文字，未点击」，列出候选，不猜 |
| 窗口绑定 | 只截/只点目标窗口客户区，绝不切到桌面/文件管理器找字 |
| 只点左键 | 不右键、不双击、不拖动、不输入——输入类另有 `ui_fill` 专用闸 |

**与专用动作的关系（写进提示词）**：聊天会话优先用 `open_chat_conversation` / `search_chat_conversation`（左列约束 + 标题栏核对，更快更准）；其它自绘软件的按钮/菜单才用本动作；**任何时候都不许自己拼 `find_text_on_screen` + `mouse_click` 两步**。

---

## 四、接触点清单（照着改，不漏项）

| # | 文件 | 改什么 | 位置参考 |
|---|---|---|---|
| 1 | `app/capabilities.py` | `_ACTION_TOOL_SPECS` 加工具 spec（含 `expect_text`） | 约 42 行起 |
| 2 | 同上 | `_ACTION_META` 加 `("high","input",False)` | 693 行 |
| 3 | 同上 | `_UI_ACTIONS` frozenset 加名字（决定走 `ui_actions` 引擎） | 786–790 行 |
| 4 | 同上 | `ui_switches` 映射加一行 → 复用 `allow_mouse_click` | 约 972–985 行 |
| 5 | `app/ui_actions.py` | `_VALIDATORS` / `_EXECUTORS` / `_VERIFIERS` 三张表各加一行 | 795 / 1478 / 1540 行 |
| 6 | 同上 | 四个函数：`_validate_…`（校验+危险词拒绝+label）、`_revalidate_…`（复用指纹）、`_execute_…`（核心七步）、`_verify_…`（复核窗口仍在，转述执行时核对结论） | 仿 `open_chat_conversation` |
| 7 | `app/brain/prompts.py` | `TOOL_LABELS` 加中文标签 + `SYSTEM_PROMPT` 加行为指引（专用优先 / 通用兜底 / 禁止两步拼） | 399 / 453 / 570 行 |
| 8 | `tests/test_brain_only_cut.py` | 动作数 51→52、分区计数 51→52、工具数 76→77（**改数不删判据、方法名保留**） | 76 / 91 / 143 行 |
| 9 | `tests/test_maintenance_health.py` | 工具数 76→77 | 353–356 行 |
| 10 | 新增 `tests/test_click_text_in_window.py` | 纯函数级：危险词拒绝、歧义停手、无 x/y 参数、几何护栏 fail closed、核对三档 | — |
| 11 | `tools/mutation_check_v051.py` | 可选：加 2–3 个变异点（危险词分支 / 歧义分支 / 无坐标参数） | 按项目惯例 |

**不用改**：`app/confirm_detail.py`（非写入类，label 里写清「点窗口里的文字 X，点后期望 Y」即可）；`app/ai_client.py`（执行走 `capabilities` 统一注册，无专门分发分支）；PyInstaller spec（无新依赖，复用 PIL / pywin32 / screen_text / ocr）。

---

## 五、测试计划

1. **全量回归**：Python312 `pytest tests -q`，目标全绿（现基线 1908 passed / 3 skipped / 516 subtests → 加新测试后应增长）。
2. **新测试重点**（纯函数 + 注入探针，不碰真机）：
   - 危险词「发送/删除/支付」→ 拒绝且不产生点击；
   - `ambiguous` → 停手、返回候选、不点；
   - schema 里不存在 x/y；
   - 几何护栏拒绝时「没有点击任何东西」；
   - `expect_text` 命中→`verified=true`，无变化→`false`，画面变化→`partial`。
3. **变异「改坏必红」**：`mutation_check_v051.py` 跑通，确认新增判据非空谓词。

---

## 六、真机验证计划（隔离桌面通道，L323）

用已打通的 `open_app` 隔离桌面通道，不碰大哥主桌面。四个场景：

| 场景 | 操作 | 期望 |
|---|---|---|
| 唯一命中成功 | 记事本输入两行不同文字，点其中一行；或点窗口「文件」菜单 | 点中目标，`expect_text` 命中→`verified=true` |
| 歧义停手 | 记事本输入两行相同文字，点该文字 | 返回「有多处相近文字，未点击」，不点 |
| 危险词拒绝 | 对任意窗口点「发送」 | 直接拒绝，说明含高风险词，不点 |
| 核对诚实 | 点一个按钮但 `expect_text` 给不存在的文字 | 点成功但 `verified=false`，不谎报效果 |

每步截图核验，以真实画面为准，不采信 GUI 代理的文字报告。

---

## 七、发布清单

1. `build.ps1` 版本 → `0.62.0`；`CHANGELOG.md` 补 v0.62.0 一节。
2. 密钥扫描 → 打包 → 验包（包内 config / api_key 空 / 快捷方式指向固定目录 / zip 完整性）。
3. 全局 `LEARNINGS.md` 补一条：「通用看图点击动作 vs 专用动作的分工 + 坐标不裸露给模型的安全设计」；项目工作日志补记。
4. 提交 → **先问大哥再推 GitHub**。

---

## 八、风险与边界

- **通用动作天然比专用动作危险**：可以点任意软件的任意文字。靠「危险词拒绝 + 唯一命中 + 几何护栏 + 逐项确认 + 窗口绑定」五道闸兜住，任一失效即 fail closed。
- **OCR 识别可能认错字**：只差一两个字的文字须结合 candidates 核对；`expect_text` 强核对是主要防线。
- **不改现有工具**：`find_text_on_screen` / `mouse_click` 保留作为底层与回退；提示词引导优先用新动作，但不删旧路。
- **权限不放宽**：`auto` 档不豁免、仍逐项确认；`allow_mouse_click` 默认关的机器需大哥自己开。
- **不新增依赖、不动产品之外的项目**：只在 AI-Desktop-Pet 内实施。
