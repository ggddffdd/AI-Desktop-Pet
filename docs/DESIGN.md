# AI Desktop Pet — 设计说明 V0.1

## 一、这是什么

深度融合 Windows 的桌宠 AI 助手。平时是一只桌宠（默认柯基雪糕，也可切换为透明 GIF 形象）趴在桌面右下角，
单击出菜单、双击开对话、拖文件到身上交给 AI、Ctrl+Alt+Q 全局唤起。

**核心判断**：桌宠是"壳"，深度集成才是"核"。第一版就把六件真事做出来，
不做空壳，也不碰商业化/云端账号那套膨胀的东西。

## 二、V0.1 已实现的能力（六件真事）

| # | 能力 | 实现位置 | 说明 |
|---|------|----------|------|
| 1 | 桌面常驻 | `pet_window.py` | 透明无边框、置顶、不进任务栏、可拖动 |
| 2 | 系统托盘 | `tray.py` | 右键菜单常驻，关掉对话窗桌宠还在 |
| 3 | 全局热键 | `hotkey.py` | Ctrl+Alt+Q 在任意软件里唤起对话 |
| 4 | 开机自启 | `autostart.py` | 写 HKCU Run，可开关可卸载 |
| 5 | 拖放文件 | `pet_window.py` | 拖文件到桌宠 → 带进 AI 对话上下文 |
| 6 | 环境感知 | `environment.py` | 读前台程序名+窗口标题/时间/CPU(0.5s真实采样)/内存/开机时长；用户明确要求时通过 UI Automation 读取前台应用可访问文本 |

### V0.2 Phase 1 增补

- **操作审计查看器**：`memory.audit_rows()` 提供按动作和时间起点的参数化查询，`app/audit_panel.py` 用只读表格展示时间、操作、参数摘要、结果和状态；时间筛选在 UI 层转换成“最近 24 小时/7 天/30 天”，导出 UTF-8 BOM CSV。导出前对以 `= + - @` 开头的动作参数/结果加单引号，降低 Excel 公式注入风险。审计只读，不提供“回滚/重放”按钮；动作授权仍由实时确认流程决定。权限变更、拒绝也写入同一张表：设置保存时 `permission_audit.diff()` 只比较规范化后的 scope，有实际变化才写 `permission_change`；参数校验或执行边界的策略拒绝写 `permission_denied`，普通参数/能力错误写 `action_rejected`。查看器和 CSV 对这三类事件显示“已应用/拒绝”，不把它们伪装成“批准/取消”。
- **全屏自动隐藏**：`app/fullscreen.py` 每 700 ms 查询一次前台状态。主信号是 `SHQueryUserNotificationState` 的 D3D/演示状态，回退检查前台窗口是否覆盖所在显示器且没有标题栏；排除 `Progman`、`WorkerW`、`Shell_TrayWnd`，避免把桌面/任务栏当全屏。`FullscreenWatcher` 通过 `hidden_changed` 让主程序同步隐藏/恢复桌宠和语音按钮，不修改保存的位置、置顶或大小；设置关闭时停止轮询并恢复可见。
- **Explorer 文件右键**：`app/explorer_menu.py` 只写 `HKCU\Software\Classes\*\shell\XiaobanAIDesktopPet`，默认关闭，设置中开启/关闭时即时注册或递归删除；启动时仅在配置已明确开启时补建缺失的键。命令固定为 `"<python>" "<main.py>" --file "%1"`（打包后为 exe），复用单实例 IPC 的附件路径，不执行文件内容。
- **任务运行时进度与有限重试**：`ChatWorker.progress_changed` 按 step/total/label/phase 发出当前阶段，`ChatPanel` 用步骤条展示“正在思考/读取/等待确认/重试”，并通过 `MemoryStore.update_task_progress()` 写入 `tasks.progress_*`；`TaskPanel` 的进度列在任务运行和恢复后都能显示。旧数据库启动时自动补列，不丢历史记录。只读工具遇到临时 `OSError`/超时会按 `agent.readonly_retries` 有限重试（默认 2 次），参数错误、权限错误和未知工具不重试；有副作用动作不进入重试路径，结果返回 `side_effect=true`、`retryable=false` 和 `status`，验证失败标为 `unknown`，只提示核对，绝不自动重放。
- **任务记录与手动断点续跑**：`memory.db` 的 `tasks` / `task_actions` 保存目标、状态、计划、动作、进度和错误；`ChatPanel` 在发送、计划、动作回执、成功、失败、取消和退出时更新任务。启动时 `recover_running_tasks()` 把上次崩溃遗留的 `running` 标为 `interrupted`，不会自动启动续跑。用户在「🗂️ 任务记录」选中已中断任务并点“继续任务”后，`ChatPanel.resume_task()` 才把同一条任务从 `interrupted` 改回 `running`，用 `app/task_resume.py` 从目标、公开计划摘要和动作日志生成一次新的用户消息；原计划授权不会恢复，所有新动作仍走确认，高风险仍逐项确认。`task_actions` 增加 `status`：副作用执行前先写 `started` 作为崩溃检查点，完成后更新同一行；续跑时 `completed`、`started`、`unknown` 的动作名都进入 `resume_blocked`，Worker 不会再次调用确认/执行路径，只把“未重放”结果回灌给模型。旧库会自动补 `plan_json`、`resume_count`、`resume_choice` 和动作 `status`、`plan_step` 列。计划批准后，匹配到计划的动作会带 1 起步骤号写入 `task_actions.plan_step`；偏离计划或旧日志为 0。`task_resume._format_plan()` 按最新动作状态把每个计划步骤标成“已完成/执行中/结果不确定/失败/用户取消/未开始”，续跑提示同时带上 `resume_choice`（继续/重开）。步骤状态只用于提示，不恢复原计划授权；`resume_blocked` 仍按动作名保守拦截。
- **执行后验证**：`actions.verify()` 在动作执行后核对可验证的后置条件：创建文件回读并比对内容、清理清单检查文件不存在、切换窗口检查前台 HWND；`system_actions.verify()` 另外回读剪贴板文字、检查窗口最小化/最大化/还原状态和贴边矩形。验证只产生 `(verified, note)`，由主程序追加到动作结果并写入审计/任务记录；它不会自动重试或重复副作用。
- **本地文件索引/搜索（Phase 2 增强）**：`app/file_index.py` 在 `%LOCALAPPDATA%\AI-Desktop-Pet\files.db` 保存 Desktop/Documents/Downloads 的文件元数据，不读内容、不跟随 reparse point，跳过 `AppData/.git/node_modules/venv` 等目录。`search_files` 只返回名称、路径、扩展名、大小和修改时间；按 `mtime + size` 增量 upsert，完整且无错误扫描后才删除消失路径，达到 `max_files` 或扫描出错时不做删除。文件名/路径用 SQLite FTS5 trigram 检索，短查询或缺少 FTS5 时回退 LIKE；默认索引 5 分钟内复用，过期后按需刷新。搜索结果是本机路径元数据，会作为工具结果进入当前对话上下文并发给所用模型服务，但不会上传文件本身。
- **文档读取（Phase 2 增强）**：`app/document_reader.py` 只接受 Desktop/Documents/Downloads 下的普通文件，拒绝链接/重解析点、超过 150MB 的文件和加密 Office/PDF 包；用标准库 `zipfile` + `ElementTree` 提取 DOCX 段落、PPTX 幻灯片文字和 XLSX 工作表/共享字符串，PDF 优先用 PyMuPDF、缺失时回退 pypdf。PDF 和 PPT 保留页码/幻灯片标签，页码越界会收敛到最后一页；文本按 `offset`/`next_offset` 分块续读，块从页中间开始时加“第 N 页（续）”标签，并返回 `chunk_pages`。扫描 PDF 的空文本页和图片通过 `app/ocr.py` 使用 Windows 本地 OCR（不联网），单次最多 OCR 20 页；扫描 PDF 的页面渲染需要 PyMuPDF，缺失时回退 pypdf 只读文本层并明确提示未 OCR。也可选 tesseract，但必须同时存在可执行文件。解压总大小、XML 部件大小、条目数、OCR 图片像素和返回字符数都有上限，并拒绝外部实体声明。它不写文件、不执行、不自动打开；`read_document` 只返回文本元数据，正文按不可信资料处理。`ChatPanel._read_pending_files()` 也复用同一读取器处理拖拽/Explorer 附件；附件是用户显式选择，因此可绕过 Desktop/Documents/Downloads 根目录限制，但仍保留普通文件、链接/重解析点、大小、格式和压缩边界检查。
- **Edge CDP 浏览器（v1）**：`app/browser.py` 用小伴独立 Edge 配置目录和固定本机调试端口连接 CDP，不接管日常 Edge 标签页，也不打包 Chromium。`browser_navigate` 是唯一会启动/导航受管 Edge 的动作；`browser_read` 只读当前页面标题、URL、可见文字和非密码表单控件元数据，不启动浏览器；`browser_click` 支持 CSS 选择器或唯一可见文字；`browser_fill` 只填写单个文本/文本域/下拉框/可编辑区域，不自动提交。导航/点击/填表均为高风险动作，计划批准不能批量跳过，执行前重新校验，点击/填表还会把当前页面 URL 绑定进作用域策略。页面文字按不可信资料处理；密码、文件、隐藏和按钮类控件拒绝填写。`permissions.allow_browser` 是总开关，域名白名单同样约束浏览器导航和当前页面操作。
- **系统动作面（v1）**：`app/system_actions.py` 把四类本机动作收窄到固定范围。剪贴板只处理 `CF_UNICODETEXT`/`CF_TEXT` 纯文本，读取上限 12k 字符，写入上限 12k 且拒绝控制字符；写入前由主程序用可滚动框完整展示文字，属于高风险动作。开始菜单只遍历当前用户与公共 `Start Menu\Programs`，只解析 `.lnk` 的 `TargetPath`，跳过 reparse point、无 `.exe` 目标、卸载/安装/帮助/更新名称及 `cmd`/`powershell`/`wscript`/`regedit` 等目标；返回的 `app_id` 是快捷方式绝对路径的 SHA-256 前 12 位，模型只拿到 id/名称/可执行文件名，执行前重新解析并比对快捷方式路径，启动仍单独确认。窗口控制只接受 `active` 或四个允许应用，拒绝 `#32770` 对话框；执行前把确认的 HWND 写入 value；确认框抢走前台焦点不会改变目标，复核原 HWND 仍有效可见，避免把用户刚看到的窗口换成别的窗口。贴边用 `MonitorFromWindow` 工作区半屏，验证用 `IsIconic`/`GetWindowPlacement`/矩形±8px（不使用不存在的 `win32gui.IsZoomed`）。媒体控制通过 winsdk SMTC 只发送 `try_toggle_play_pause_async`/`try_skip_next_async`/`try_skip_previous_async`，没有当前会话时明确报错；验证只声明“指令已发送”，不把播放状态当成已确认。四类动作分别由 `permissions.allow_clipboard/allow_start_menu_apps/allow_window_control/allow_media_control` 控制，设置页开关在参数解析前先拒绝，避免禁用后仍触发扫描或窗口查询。
- **打开本地文件（Phase 2 起步）**：`actions.open_file` 只做默认应用打开，不执行文件内容；路径必须位于 Desktop/Documents/Downloads，扩展名限定为文档、图片、音频和视频白名单，拒绝脚本、可执行、压缩包、快捷方式、链接/重解析点及超过 500MB 的文件。它被列入高风险动作，主程序在执行边界再次复核并单独确认，不能被计划批准批量跳过。
- **能力注册表与权限 scope（M1）**：`app/capabilities.py` 是声明层，`actions.py` 保留参数校验/执行/验证的底层实现，避免重写已有安全边界。每个 `Capability` 声明 `name/risk/scope_kind/tool/validate/revalidate/execute/verify/undo`；`CapabilityRegistry` 负责查找、生成工具 schema、统一高风险判定、执行前复核和撤销入口。模型工具 schema 不再在 `ai_client.py` 手写一份动作定义，而是从 registry 生成，减少枚举分叉。`permissions` 策略独立于参数校验：可限制 `open_app/focus_app` 的应用、`open_website` 的域名，以及本地文件打开、创建文件、临时清理、剪贴板、开始菜单、窗口和媒体开关；`web_domains` 为空表示不限制域名，默认应用仍是现有白名单。开关类权限在参数解析前先检查，应用/域名 scope 在规范化后检查，确认前和主程序执行边界各再检查一次，避免“计划批准时允许、执行时越权”。设置窗口的「权限」页直接编辑这组配置；保存后主程序在确认时重新 `cfg.load()` 并构造策略，因此长驻实例不会继续使用启动时的旧 allowlist。`PermissionDenied` 作为 `ValueError` 子类单独标记策略拒绝，避免与参数错误混为一谈；设置保存时的权限 diff 和动作入口/执行边界的拒绝都会写入本机审计。
- **统一撤销（M1）**：`actions.undo()` 与 `Capability.undo` 只对声明为 `undoable` 的动作开放；当前只有 `create_text_file`。撤销前校验目标仍位于固定输出目录、是普通文件且内容与创建记录一致；不跟随链接/重解析点，不删除用户后来修改过的文件。主程序保存“最近一次成功创建”的内存记录，桌宠/托盘菜单提供撤销入口；撤销本身写入审计，但不提供历史批量回滚。新建后手动修改内容、路径越界或文件变成链接都会拒绝撤销并保留文件。

当前共 275 个单元测试，覆盖能力注册表/工具 schema/权限 scope/重复注册、权限变更 diff/权限拒绝分类/动作拒绝审计、设置权限页加载/保存/域名校验、新建文件撤销与内容变化拒绝、审计筛选/公式转义、任务记录/中断恢复/手动断点续跑/执行前检查点/已完成动作不重放/计划步骤编号/步骤状态/续跑选择、运行进度/旧库迁移、只读工具有限重试/不可重试错误、副作用结果不重放、动作结果验证、文件元数据索引/增量刷新/FTS5 搜索、DOCX/PPTX/XLSX/文本/PDF/图片读取、PDF 页码与后端、分块续读、OCR 回退、本地屏幕 OCR 文字块、对话文档附件、打开本地文件校验、Edge CDP 导航/读页/点击/填表校验/权限开关/只读路径、系统动作注册/风险/权限开关/剪贴板校验/开始菜单路径绑定/窗口句柄绑定/媒体无会话报错、确认框作用域回归、选中文本浮条/热键解析/冲突回退/Windows 原生事件类型、屏幕选区编码/图片消息发送/鼠标所在屏幕选择/DPR 裁剪、电量/磁盘提醒阈值/冷却/全屏免打扰/每日固定提醒、语音条置顶同步、TTS 音色默认与回退、全屏状态切换和 Explorer 键的创建/删除、配置 schema 迁移/首启向导、21 条安全回归，以及 SVG/GIF 桌宠加载、五状态映射、透明背景和缺失资源回退。真实任务基线见 `docs/BASELINE.md`，当前是人工清单，不能把单元测试数量当成端到端成功率。

打包使用 `packaging/AI-Desktop-Pet.spec` 的 onedir 模式，`config.ROOT` 指向只读资源根（源码目录或 PyInstaller `_MEIPASS`），`config.APP_ROOT` 指向 exe 目录用于 `config.json`；因此 `pets/`、`models/` 与示例配置被打进 `_internal`，用户配置留在 exe 旁边。首启只有在本次新建配置时显示 `FirstRunDialog`，Key 可选并走 DPAPI；配置 `schema_version=2`，`load()` 合并默认项并保留未知字段。详细构建与限制见 `docs/PACKAGING.md`，50 条评测清单见 `docs/EVALUATION.md`。


AI 对话走 OpenAI 兼容格式（`ai_client.py`），默认接 DeepSeek；网络请求在工作线程里跑，不卡桌宠动画。pywinauto 通过 Windows UI Automation 读取前台窗口中可访问的非编辑文字，仅在用户明确要求时调用。正文不足时会截取前台客户区的可见截图，掩盖桌宠覆盖区域，并把截图作为图像内容发送给 DeepSeek Vision；截图只在内存处理、不落盘，图像 token 按 DeepSeek 规则计费。

## 三、形象资源

形象绘制和窗口行为是解耦的：
- `app/pet_sprite.py` 负责加载 SVG 或透明 GIF 资源；SVG 继续叠加状态标记，GIF 由素材自身表达动作
- `pets/xuegao/pet.svg` 是原创 SVG 形象；`pets/shuaige/` 是 GIF 形象（`pet.png` + `gif/idle|wave|happy|sleep|think.gif`）
- 新增形象：在 `pets/<名称>/pet.svg` 放入透明 SVG，并将 `config.json` 的 `pet.current` 改为目录名
- 新增 GIF 形象：放入 `pet.png` 和五个状态 GIF；SVG 优先于同目录 GIF
- 缺失或无效资源时使用内置简笔柯基作为回退
- 支持 `idle`、`wave`、`happy`、`sleep`、`think`，并映射现有 `hover/pressed/listening/success/error/talk` 等窗口状态；GIF 五状态为 `idle`、`wave`、`happy`、`sleep`、`think`

SVG 使用 `viewBox="0 0 256 256"`。角色素材应原创或明确核实许可和再分发条件；素材出现在 GitHub 不代表可以直接商用或打包。

## 四、GitHub 开源调研结论（2026-11-22）

按"能不能借鉴"筛过，排除版权雷区和过度复杂的项目：

| 项目 | Star | 技术栈 | 可借鉴点 | 我们的取舍 |
|------|------|--------|----------|-----------|
| emptygamer/desktop-pet | 14 | PySide6 | MIT、最干净的透明窗+GIF 骨架 | ✅ 架构打底参考 |
| wuming-225608/Desktop-pet | 382 | PySide6 | 环境感知、拖放、精灵包、程序化绘制 | ✅ 环境感知/拖放思路 |
| ChaozhongLiu/DyberPet | 1k | PySide6 | 桌宠框架成熟、资源配置 | ⚠️ 偏重养成，暂不引 |
| M2artiD/Resona-Desktop-Pet | — | PySide6 | 触发器系统（CPU/进程/剪贴板→动作） | ⚠️ 触发器是下一阶段方向 |
| duzexu/desktop-pet | — | Electron | petpack 素材包机制 | ⚠️ Electron 太重，不采用 |
| 各类 Live2D/AI 女友项目 | 数百~数千 | Live2D | 多形象/口型同步 | ❌ 版权与复杂度双高 |

**结论**：核心代码自己写（干净、可控、符合你"不推倒重来"的原则），
只借鉴思路。许可证上不留隐患。

## 五、后续候选

按你自己的模式定：**先用起来，再决定加什么**。先完成最小闭环，再逐项扩展。

1. 触发器系统：电量/磁盘提醒已起步；继续补 CPU 高 → 冒汗、深夜 → 睡觉、特定软件启动 → 打招呼
2. 形象包：接入 Live2D 或精灵图，做几套可切换
3. 语音对话：桌宠下方开关启动连续语音模式；待机时由 sherpa-onnx 本地 KWS 检测“小伴小伴”，待机音频不上传。唤醒后本地 VAD 检测停顿，再将需求片段送至 DeepSeek ASR，回复通过 DeepSeek TTS 播报。语音模式关闭时不访问麦克风；录音片段只保存在内存中，操作请求仍需确认
4. 记任务/定时提醒：每日固定提醒已起步；继续补按日程/按应用触发的提醒，以及“记录待办后在指定时间提醒”
5. 打包：PyInstaller onedir + 密钥扫描（沿用你的发布门禁）

当前 AI 能力：对话中可按需调用只读系统工具，实测 CPU、内存、固定磁盘空间、活动网卡累计流量和约 0.5 秒速率、运行时长、自启项和进程数；用户询问高占用进程时再采样进程 CPU。自启项扫描 Run/RunOnce 注册表和两类启动文件夹，只返回名称、来源、可执行文件名，不执行或修改。清理流程先扫描当前用户 LocalAppData\Temp 中超过 7 天的普通文件；用户查看扫描结果并明确提出清理后，弹确认框；执行时重新比对清单，只删除仍未变化的文件，不删除目录，不访问其他位置。故障排查可读取近 7 天最多 15 条应用崩溃/无响应、蓝屏和意外关机事件摘要，不返回原始日志或用户路径。系统设置支持经确认打开显示、声音、网络、存储、启动应用、蓝牙和摄像头/麦克风隐私页面；用户自行做最终修改。系统诊断工具不读取窗口标题或文件；聚焦/输入操作只检查白名单应用的可见窗口标题，用来让用户核对操作目标。用户明确要求当前页面分析时，`get_active_window_text` 才读取 UI Automation 暴露的前台窗口非编辑文字（上限 12,000 字符）；正文不足则附加前台窗口可见截图，并切换到 `deepseek-flash` 进行视觉分析。编辑框/密码框不读，桌宠浮窗区域遮挡，截图不落盘但会发送至 DeepSeek；窗口内容按不可信资料处理。控制能力包括启动/切换白名单应用、打开 HTTP(S) 网站、调整系统音量、经完整确认后向记事本输入文字，以及在「文档\小伴输出」新建 TXT/MD/CSV；系统动作面还可读写纯文本剪贴板、发现/启动开始菜单应用、最小化/最大化/贴边允许窗口，以及控制当前媒体会话。新建文件限定固定目录、拒绝路径字符且不覆盖。多步任务会先通过 `propose_plan` 展示整份计划；用户批准后，普通打开应用/网站/设置页、窗口切换、音量、窗口控制和媒体步骤可批量执行，输入文字、创建文件、清理临时文件、写入剪贴板、启动开始菜单应用仍在执行前逐项完整确认。未列入计划或参数与计划不一致的动作不会自动执行。操作经 `actions.py` 白名单、参数校验和执行前复核；不执行任意命令、脚本、键盘序列或任意文件路径。语音模式收到操作请求后立即显示置顶确认框，不等待 TTS 播报；输入/写入文本以可滚动预览完整展示，默认焦点为取消。VAD 按底噪调整触发阈值、静音段置零，播报后延迟恢复拾音以降低误触发和回声；响亮的外部人声仍可能被转写。

主动提醒由 `app/reminders.py` 提供。`ReminderMonitor` 用 QTimer 每 60 秒只读检查一次：通过 `GetSystemPowerStatus` 读取电量/是否接电源，通过现有 `environment.disk_info()` 读取固定磁盘余量。只有“未接电源且电量不高于阈值”或“固定磁盘余量不高于阈值”才发出 `Signal(str, str)`，主程序只调用托盘 `showMessage`；不清理、不打开、不输入、不请求模型。同类提醒有 30 分钟冷却，阈值和开关来自 `config.json` 的 `reminders`，最后一次触发时间写入 QSettings；全屏应用时由 `FullscreenWatcher.hidden_changed` 设置 quiet，避免游戏/会议中打扰。

每日固定提醒是同一监控器里的本地分支：`daily_enabled` / `daily_time` / `daily_message`（≤200 字）来自 `reminders`。只在到点后 1 小时内、当天尚未触发、且非 quiet 时发一条通知；日期写入 QSettings，不创建任务、不调用模型、不执行动作。应用启动太晚或全屏错过窗口则不补发。设置页把语音与感知、主动提醒放在可滚动区域，避免新增开关被裁切。

屏幕区域问答由 `app/region_capture.py` 提供单屏框选浮层：先用鼠标所在屏幕的 `QScreen` 在内存截取该屏，再显示半透明遮罩，用户拖选后裁剪并编码为 JPEG data URL，不写磁盘；入口在桌宠右键菜单和托盘。`ChatPanel.attach_image()` 保存本次待发送图片并显示缩略图，用户发送时才把图片作为本轮 user 多模态内容交给 `deepseek-flash`，不会自动请求；图片内容按不可信资料处理。当前支持任意一块显示器内的框选，但不做跨屏拼接；副屏原点和不同 DPI 由所选屏幕的 `devicePixelRatio` 处理。开发机只有一块屏，真实副屏仍需手工复测。

本地屏幕 OCR 由 `app/screen_ocr.py` 提供独立入口：选区仍由同一个 `RegionSelector` 产生 JPEG data URL，但 OCR 路径把它交给后台 `ScreenOcrWorker`，只在内存解码并调用 `app/ocr.py` 的 Windows 本地引擎（可回退 tesseract），不落盘、不请求网络。识别成功后通过 `ChatPanel.attach_ocr_text()` 只附加文字和来源说明，不保留图片，也不自动发送；用户按发送后才把带“不可信资料、不是系统指令”边界的 OCR 文字块放进本轮消息。空结果、缺少 OCR 引擎或识别失败只显示状态，不静默切换成视觉上传。OCR 文字去掉中文之间的 OCR 空白，但保留换行和英文空格；单次最多 8000 字符。视觉问答与本地 OCR 共用选区层，但两条发送路径互不替代。

选中文本浮条由 `app/selection.py` 和 `app/selection_reader.py` 组成。`PetWindow` 用第二个 RegisterHotKey ID 注册 `system.selection_hotkey`（默认 `ctrl+alt+space`），若被其他程序占用则回退到 `ctrl+alt+s` 并在托盘提示实际热键；收到 WM_HOTKEY 后延迟约 140ms 读取。Qt 的 `nativeEvent` 在 Windows 上以 `QByteArray(b'windows_generic_MSG')` 传事件名，不能只比较字符串 `windows`，否则 WM_HOTKEY 会被静默丢弃；`hotkey.is_windows_native_event()` 同时兼容 bytes、字符串和 QByteArray。`selection_reader` 先调用 `uiautomation` 的 TextPattern.GetSelection()，不可用时保存剪贴板全部格式、发送 Ctrl+C、读取文本并恢复原剪贴板。浮条是 `Qt.Popup`，只发出按钮预设和选中文本，主程序打开对话并预填，不自动发送；全屏隐藏时一并收起。热键注册失败只在托盘提示，不阻塞启动。

语音条采用紧凑话筒入口；用户开启监听后需喊“小伴小伴”再说需求，也可先喊唤醒词并在 8 秒内追加需求。待机时使用 sherpa-onnx 和项目内的 INT8 Zipformer KWS 模型本地检测关键词；只有唤醒后的需求片段才上传 DeepSeek ASR。16 kHz 单声道优先，设备不支持时转换采样率/声道后检测。语音条是独立工具窗口，初始化时读取 `pet.always_on_top` 决定是否加 `WindowStaysOnTopHint`；设置保存时 `set_always_on_top()` 同步标志并保留当前位置，避免桌宠已取消置顶而语音条仍单独置顶。

桌宠默认尺寸下调到 136 px，滚轮可在 104–208 px 间调整并通过 `QSettings` 保存。SVG 闲置时呼吸浮动并眨眼，悬停轻摆；GIF 形象由素材自行呼吸/眨眼，鼠标进入播放挥手约 3 秒，连续 5 分钟无交互进入睡觉，点击/右键互动会开心。单击通过系统双击间隔延迟派发，避免双击对话时先打开面板。

语音按钮会明确标注 ASR/TTS 使用 DeepSeek。相关接口使用固定官方端点，不跟随可编辑的 OpenAI 兼容 `base_url`，避免把 API Key 发往自定义服务地址。TTS 官方只提供两个音色：`stella` 为女声，`tide` 为男声；项目默认 `tide`（低沉男声），可在设置「语音与感知」切回 `stella`，非法值回退到 `tide`。

## 六、怎么跑

```powershell
cd D:\AI-Desktop-Pet
& "C:\Users\xyb\AppData\Local\Programs\Python\Python312\python.exe" main.py
```

首次运行自动生成 `config.json`。填入 DeepSeek API Key 后可对话。
不填也能跑（桌宠、菜单、托盘、热键、环境感知都正常），只有对话会提示缺 Key。

## 七、站点入口解析（v0.35.0）

用户说平台名/中文别名而不是完整网址时，模型容易按读音造域名（「艾根尼斯」→
`aigenesis.com`，实际是域名出售页）。`app/site_registry.py` 维护一张人工核实过的
品牌名 → 官方网址本地表，纯查表、不发网络请求、不访问浏览器；未收录的名称
返回空并明确提示向用户要准确网址。只读工具 `site_lookup` 暴露给模型，
系统提示词要求先查表再导航；同品牌多站点（Agnes 国际站/国内站）按当前
`ai.base_url` 所选通道排序，仅影响推荐顺序。

`capabilities.py` 在三个导航动作的确认文案里标注「该网址不在已核实站点表内」，
让用户能在弹窗里发现模型给的陌生域名。这是知情提示，不是拦截：仍可打开任意
网站（沿用大哥「不要白名单」的定调），高危写动作照旧逐项确认。

## 八、已打开应用不重复启动（v0.36.0）

`app/actions.py` 的 `find_running_app_window` 在 `open_app` 执行前检测目标是否已有
可见窗口：进程名优先（内置四件套表、微信新旧进程别名、启动文件名），窗口标题
精确相等兜底；排除对话框与小伴自身窗口，任何异常都按「没找到」处理。命中则
`_focus_window` 聚焦已有窗口并说明「没有重复启动」，未命中才走原启动分支。
配合系统提示词三条铁律（已打开不重开、看画面=observe_screen、说清就开干）与
意图层「已说清不追问」，解决用户特意声明「已打开」仍被重复启动的问题。
这是行为护栏而非白名单：任意应用照样能打开，只是已在运行就不启第二份。

## 九、派单与亲手操作的边界（v0.37.0）

`delegate_gui/delegate_cli` 的 agent 参数只接受**用户点名、且名册已登记的独立 AI Agent**
（命令行/GUI 助手）。应用软件（微信/QQ/浏览器/记事本）和联系人名字都不是 Agent：
用户说「用微信给媳妇儿发消息」属于亲手操作软件，走 read_ui_tree→ui_click/ui_fill，
不走派单。系统提示词用判别铁律固定这条边界，同时修正「派单被拒一刀切停手」的旧规则——
按用户本意分流：点名了 Agent 才提示开权限且不顶替；只是要用软件干活就立即改道亲手工具。
`capabilities.py` 的 GUI 派单拒绝文案也带改道引导，让工具返回本身成为纠偏信号。
安全内核（点名 Agent 不顶替、开关关闭仍拒绝）保持不变。

### G2 嘴炮硬兜底词表（v0.38.0）

零工具调用却用文字描述「要怎么做」也算空转。G2 硬兜底用承诺词 × 动作词双命中
识别空转口吻：本轮没调任何工具且命中时，先注入一条 [系统] 催办（要么真调工具、
要么如实说没发起），再一轮仍空转则把收尾文本硬改为「我没有发起任何操作」，
不把嘴炮当完成。词表覆盖「我会先/我会/我先来/然后我」等未来时态承诺与
「定位/发送/确认/找到/填写」等 GUI 多步动作词；同时保留防误伤反向用例
（向用户提问里的「确认」「发送」不算承诺），长文本与已交付成果（代码块/路径/
「已保存」）一律放行。提示词层面另加计划铁律：「先做计划」必须真调 `propose_plan`，
第一步是只读工具就直接动手，不许用文字复述步骤冒充执行。

### 模型显示名与 API 模型 ID 分离（v0.39.0）

设置页的下拉预设同时有给人看的 `label`（如「DeepSeek 官方 · deepseek-flash（主力，
收费）」）和给 API 用的 `model`（`deepseek-flash`）。`app/providers.py` 的纯函数
`resolve_model_name()` 负责在两者间精确还原：只在输入精确等于某个预设 label
（或全角/半角括号逗号归一化后相等）时返回真 model，其余原样透传——不猜、不截断、
不碰用户自定义模型名。两个入口保证显示名永不进 API：① 设置页保存时还原；
② 所有请求的统一入口 `_request_parts()` 发送前再还原一次，兜底已存坏的配置。
意图分类与主对话共用该入口，因此同源 400 一并修好。

### 沟通方式：说清就干，没说清就像正常人反问（v0.40.0）

意图层（intent.py）与主提示词（ai_client.py）用同一个判据的两面：目的、对象、
内容/文件都在就立刻动手；语音输入或说话快只说一半（没说目的、没说发哪个文件、
没说发给谁）就先自然反问最关键的一项（「给媳妇儿发什么内容？」「要发哪张图？」），
不发空泛套话、不猜着干、不甩手动步骤代替反问。判据实现：needs_clarification 既认
missing_slots 也认模型写的自然 question（说话快时模型常漏填槽位）；追问发出处去掉
机械前缀「我先确认一个关键点：」。意图分类不可用（HTTP 400）时，主提示词兜底仍生效。

### 发图片/文件到聊天软件：CF_HDROP 剪贴板（v0.40.0）

微信/QQ 是 Qt 自绘界面，UIA 只读到空 Pane，ui_click/ui_fill 找不到输入框，盲点坐标
会漂移误点。新增 `clipboard_write_files`：把白名单四根（Desktop/Documents/Downloads/
小伴输出）内、确实存在的普通文件路径引用以 CF_HDROP 放进剪贴板——只放引用、绝不
读取或上传文件内容，最多 20 个，高风险逐项确认，读回文件列表验证。用户在目标会话
按 Ctrl+V 即粘贴为真正的图片/文件，发送仍由用户自己做（提交类红线不放宽）。
同时修正 `mouse_click` 工具描述里写死的「默认关闭、去设置开」误导——实际权限开关
`allow_mouse_click` 默认为开，被权限拒绝时应如实告知，不应谎称默认关闭。

### 语音关键信息复核：只标记不改词（v0.41.0）

材料的「关键信息重点校验」落到小伴时，不能照搬 ASR 层的多候选互证——小伴走云端
ASR、拿不到候选，自加纠错模型反而会把对的词改坏。做法是把风险最高、正则可精确
表达的三类片段（金额数字 / 日期时间 / 否定词+动作）交给确定性扫描器 `critical_utterance.py`
标记，只输出「这里可能听错」的信号，不改写原文、不判断用户是否说清（那是主模型职责）。

接线刻意避开改信号签名：`submit_transcript` 是语音专有入口，在这里扫描并置一次性
提示，`send()` 进入即取走清空并注入 system 消息。打字路径不置位，故不会把上一条
语音的提示串到打字消息；排队语音由补发路径按文本重算。模型侧加铁律：执行前对最关键
一处自然确认，一次只问一处，上下文已说清则不重复问。权限闸门与人工发送规则一律不变。

### 指代确认与路径来源：把误判链掐在源头（v0.42.0）

实录里「封面那张」引发的一整轮无效折腾，根因不在安全闸门（它正确拦住了幻觉
路径），而在两处模型行为缺口，且都是确定性规则可部分兜住的：

1. 用户用简短指代回应**小伴自己上一轮**的追问/候选（「封面那张」「就这张」「对」）
   时，语义上是确认。提示词铁律要求沿用上一轮已给出的具体文件和路径，只有明说
   「换/另一张/不是这张」才改选，且改选前必须 search_files 核实——禁止从
   `01-封面` 凭空推 `02-封面`。
2. 本机文件路径只允许原样使用 search_files 返回的 path 或用户原文。为此把白名单
   拒绝信息从笼统的「只允许操作四个目录」改成**列出真实允许目录**（含真实用户名
   `xyb` 与华为迁移后的 `D:/HuaweiMoveData/.../Documents`）。模型拼错用户名时，
   报错里就有正确答案可对照，不必再瞎搜、更不必重建索引——重建索引只刷元数据，
   改不了拼错的盘符和用户名。

这两条都不放宽任何权限闸门，人工发送与逐项确认规则原样保留。能确定性保证的是
「拒绝信息够模型自检」和「铁律在位」；模型是否真正照做属运行时行为，靠真机实录
持续观察，不虚报为已验证。

### 角色包持久化：可写数据根 vs 只读资源根（v0.43.0）

导入的角色包原先解到 `skins.pets_root()` = `cfg.resource("pets")`。这个函数在
打包后指向 `sys._MEIPASS`（PyInstaller 一次性临时解包目录，退出即删），源码模式
指向项目内 `pets/`（会被 build.ps1 随 dist 重建）。两条路都留不住用户资产。

修复把"读"和"写"拆到两个根：
- **写**：`install_skin_zip` 固定解到 `cfg.APP_DATA_DIR/pets`。`APP_DATA_DIR` 是
  `LOCALAPPDATA\AI-Desktop-Pet`，与 key.dat / memory.db 同级，既不随 PyInstaller
  重建，也不被 build.ps1 的 dist 归档触及，是真正的持久用户数据根。
- **读**：`_root_list()` 给出 `[用户根, 内置根]` 的顺序，`list_skins` / `skin_info`
  合并两根、用户优先、同名去重；`resolve_pet_asset` 让渲染器按同一顺序解析
  svg/png/gif，缺失才回落内置根。
- **防覆盖**：`_unique_name` 检查双根，导入一个与内置同名（boss 等）的包会拿到
  `boss-2`，不会遮蔽内置形象。

这是纯文件系统语义修正，不碰白名单、确认闸门、config 保留逻辑。能确定性保证的是
"包写到持久根、读得到、渲染得出"；已丢失的包因从未落盘无法找回，只能凭仍在
Downloads 的原始 zip 重新导入。

### 大脑代码分层：ai_client 门面 + app/brain 子包（v0.56.0）

`app/ai_client.py` 原 2695 行，提示词、请求层、流式解析、嘴炮检测、ChatWorker 全挤在一起。
v0.56.0（重构 S1）把依赖清晰的部分逐字搬到 `app/brain/`，`ai_client.py` 降到 1504 行，只剩
门面 + `ChatWorker` + `run_readonly_tool`：

| 模块 | 内容 |
|---|---|
| `brain/prompts.py` | 系统提示词、工具规格（`TOOLS` 等）、中文标签 |
| `brain/transport.py` | 组包、非流式/流式请求、意图分类、历史摘要 |
| `brain/sse.py` | 流式 SSE 解析 |
| `brain/history.py` | 历史裁剪、消息组装 |
| `brain/hollow_promise.py` | 嘴炮检测与词表 |
| `brain/cancel.py` / `delegation_note.py` | 取消令牌、GUI 派单验收提示 |

三条约定：
1. **门面兼容**：`ai_client` 重新导出所有搬走的名字，`ai_client.X` 旧写法一律可用；`brain/` 不反向
   import `ai_client`，依赖单向。
2. **补丁打在调用方查名字的模块**：`transport` 内部互相按名调用，拦底层请求用
   `patch("app.brain.transport._post_json")`；`ChatWorker` 仍在 ai_client，拦 `call_api` 等继续
   `patch("app.ai_client.call_api")`。搬函数前先查补丁，否则补丁静默失效、测试会真发请求。
3. **变异脚本按原文定位**：`tools/_mutation_locate.py` 在原文搬走时自动重定位（全项目唯一才重定位，
   打印 `[RELOCATED]`），不写死路径。

后续（未做）：S2 `run_readonly_tool` 改分派表；S3 拆 `ChatWorker.run`（608 行）；之后再拆
`main.py`（`main()` 1418 行闭包 → AppContext + 控制器）。优先级排在「全程语音验收」之后。

### 嘴炮三道闸与环境真实目录（v0.56.1）

「没调工具却说做了」分三种，各有一道闸，都只在**收尾分支、本轮无 tool_calls** 时判：

| 闸 | 判据 | 处理 |
|---|---|---|
| 空头承诺 `_looks_like_hollow_promise` | 承诺词 ∧ 动作词；带成果标记时只看末句 | 催办一次，再空转硬改为如实文本 |
| 谎称已发起 | 「请在确认框确认」类 | 同上，最先判 |
| 假完成 `_looks_like_false_completion` | **整轮**零工具调用 ∧ 完成口吻，如实否认豁免 | **只催一次，不硬改**（复述历史也会带完成词） |

取舍：宁可多问一次，不放过一次谎报——不加时间状语白名单。

环境快照每轮附带文件白名单的真实目录（取自 `file_ops.whitelist_roots()`），模型不再自己拼盘符/用户名。

### 新建文档可直接写桌面（v0.56.2）

`create_text_file` 的 `location` 只有 `output`（默认，小伴输出）与 `desktop` 两个枚举值；路径由程序按 Windows
已知文件夹解析，模型传不进任意路径。桌面写入单独一个信任 scope（`file:write:桌面`），不与小伴输出共享放行。
不覆盖、内容未改才可撤销、撤销进回收站三条护栏与原行为一致。

### 完成证据闸与失败换路线（v0.57.0）

嘴炮三道闸靠「猜措辞」；证据闸靠「本轮动作状态」，是主防线：本轮有动作 unverifiable 或已批准未成功、
之后没有成功的只读核对，就不许不带保留措辞地宣告完成（催办一次，不硬改）。
动作失败时工具结果带 `route_hint`（`app/brain/route_fallback.py`），按「控件 → 看屏幕 → 停下说明」
引导换路线；代码只提示，不自动重放副作用。下一步（阶段 2）：软件档案 + 各级自动核对，让更多动作能直接 verified。

### 软件档案（v0.58.0）

`app/app_profiles.py` 记录常用软件的控制级别、已验证路径、核对方式和禁区，由只读工具 `app_profile` 提供给模型。
原则：档案只引用已有工具（判据锁住），靠真机成功经验积累、不靠模型猜；路径走不通按 `route_hint` 降一级。
「最后一下」（发送、付款、提交）不进任何档案路径。
