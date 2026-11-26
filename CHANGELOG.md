# 更新日志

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
