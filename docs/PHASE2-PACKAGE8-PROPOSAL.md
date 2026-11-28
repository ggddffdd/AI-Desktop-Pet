# 阶段 2 第八包方案：蓝屏/转储分析（纯只读诊断）

> 状态：**已开工**（大哥「先推，再继续第八包」） ｜ 日期：2026-11-28 ｜ 目标版本：v0.65.0
> 顺序依据：代码审查报告第五节「故障排查」缺口 + P1 第 6 条「蓝屏/转储分析目前完全空白」。

---

## 一、范围

纯只读诊断，**无提权、无副作用、无确认**。不解析 .dmp 二进制内容（那是 WinDbg + 符号表的专业活，超出桌宠范围）——只做两件安全的事：

1. **转储文件清单**：`C:\Windows\Minidump\*.dmp` + `C:\Windows\MEMORY.DMP` 的文件名/大小/修改时间（只读列元数据，不动文件）。
2. **蓝屏事件摘要**：System 日志里 EventID 1001（BugCheck，含 bugcheck 码 + 参数）和 6008（意外关机）的精简记录。

现有 `get_recent_fault_events` 只给 1001/6008 的 event_id + 时间，太浅；本包做**专项深挖**：把 1001 的 BugCheckCode 和四个参数从事件 XML 里取出来，配可读说明（不翻译错误码含义，原样带回）。

---

## 二、方案

### 2.1 新增只读工具 `analyze_blue_screen`

`environment.py` 新增 `blue_screen_report()`：
- 转储清单：glob Minidump 目录 + 检查 MEMORY.DMP，只取 name/size/修改时间，**不读内容**。
- 事件摘要：EvtQuery System 日志筛 1001/6008，EvtRender 成 XML，纯函数解析 bugcheck 码/参数/时间（隐私精简：不返回 Computer 名/用户路径）。
- 分项独立降级：转储目录读不到、事件日志读不到各自标 unavailable，绝不说成「没有蓝屏」。
- 纯解析函数 + runner 注入，可单测。

### 2.2 接入六接触点

照 v0.60 只读工具模式：`environment`（实现）+ `prompts._READONLY_TOOLS`（schema）+ `TOOL_LABELS` + `SYSTEM_PROMPT`（行为指引）+ `ai_client.run_readonly_tool`（分派）+ 两个计数测试（工具数 81→82）。

**不碰** capabilities/elevation/maintenance/settings_panel/config（纯只读无需权限开关）。

### 2.3 提示词指引要点

- 用户问蓝屏/死机/重启时先调用；
- 有转储文件只如实告诉位置 + 大小 + 时间，**明确说不做内容解析、需要 WinDbg 等专业工具**；
- bugcheck 码/参数原样带回、不翻译含义、不猜根因；
- 查不到事件 ≠ 没蓝过屏（日志可能被清/轮转），如实说。

---

## 三、验证

- 新测试：解析纯函数（中英文/有参无参/垃圾输入）、转储清单降级、事件降级、分派。
- 真机：这台机器无转储、无 1001 事件——验证「干净机器如实报没有 + 不伪造」；转储/事件解析用真 XML 样例单测覆盖。
- 全量绿 + 变异全红全绿 + 打包验包（无新权限键，纯只读）+ 提交 → 问大哥推不推。
