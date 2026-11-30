# MCP 真机 EXE 验收清单（v0.85.4 — ✅ 已通过闭环）

> **✅ 2026-11-30 20:10 真机验收通过（v0.85.4）**：EXE 里对小伴说「用 MCP 的 list_directory 列
> D:\AI-Desktop-Pet\docs」，语音确认→允许→`{"ok": true, ...}` 返回 docs 全部 30 个文件清单。
> MCP 在 PyInstaller EXE 里「发现→挂载→确认→调用→回传」全链路打通，B 阶段闭环。

## 通过过程（4 轮修复，全部是真实缺陷，非环境误报）

| 版本 | 现象 | 根因 | 修复 |
|---|---|---|---|
| v0.85.1 | EXE 启动即崩 `No module named 'jsonschema'`（被 `NameError: exc` 掩盖） | spec excludes 残留 jsonschema + 降级文案 f-string 用未定义名 | 移出 excludes + `_exc` |
| v0.85.2 | 报 `ExceptionGroup`（只有摘要） | `str(ExceptionGroup)` 不展开子异常；npm 缓存 12 条目损坏 | `_describe_exception` 展开 + npm cache verify |
| v0.85.3 | 「本轮没有任何 mcp__ 工具」 | `enable_mcp` 先 unregister 再 discover，一次失败工具全丢 | 先 discover 成功再替换；失败写 app.log |
| v0.85.4 | 工具在，call 报 `McpError: Connection closed` | windowed EXE 的 `sys.stderr` 无效，stdio 子进程 stderr 重定向到无效句柄→node 崩 | stdio errlog 显式落盘文件（诊断即修复） |

代码侧判据：stdio 29 项 + streamable-http / sse 65 项，全量 2405 单测 + 变异 v0851 5/5。

> 历史说明（v0.85.1 时期）：下面第 0/1/2 步是当时的操作清单，现保留作对照；v0.85.4 已全通过。

## 第 0 步：已自动验完（2026-11-30 16:47 打包后，不用你操作）

| 检查项 | 结果 |
|---|---|
| `_internal\mcp` 已进包 | ✅ `True` |
| `jsonschema` 已进包（本次修复核心） | ✅ EXE 内嵌 PYZ 含 jsonschema 12 模块 + `jsonschema_specifications`，`mcp.server.lowlevel.server` present |
| 三种传输客户端模块齐全 | ✅ `stdio` / `sse.py` / `streamable_http.py` |
| EXE 是新版本 | ✅ 16:47:19 构建，29.1 MB |
| zip | ✅ `AI-Desktop-Pet-0.85.1-win64.zip`，437 MB |
| 包内 config 无明文密钥 | ✅ 明文密钥扫描 NONE |
| 配置继承 | ✅ 沿用上一版包内 config（11 个顶层键，SHA-256 回读一致；含 agent/delegate/mcp/permissions/pet/system 六自定义键） |
| 桌面快捷方式 | ✅ 指向 `dist\AI-Desktop-Pet\AI-Desktop-Pet.exe`（本次新包，fix_shortcut.py 独立复核） |
| 包内 `mcp` 段 | ✅ 已配好（下面第 1 步的 `docs` stdio server，`enabled=true`） |

## 第 1 步：config.json 已配好（无需你改，仅供核对）

打包时已把 `mcp` 段写进 `D:\AI-Desktop-Pet\dist\AI-Desktop-Pet\config.json`：

```json
"mcp": {
  "enabled": true,
  "servers": {
    "docs": {
      "transport": "stdio",
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "D:\\AI-Desktop-Pet\\docs"],
      "env": {},
      "cwd": "D:\\AI-Desktop-Pet"
    }
  }
}
```

（已用本机 `mcp_client.parse_servers` 回读核对通过。若你想换端口/路径，改完**重启桌宠**，MCP 配置是启动时读一次。）

## 第 2 步：在对话里触发一次，看四件事

对小伴说：「帮我看看 D 盘 AI-Desktop-Pet 里 docs 文件夹有哪些文件」。
然后逐项确认：

| # | 看什么 | 预期 | 不对时说明 |
|---|---|---|---|
| 1 | 弹出确认框 | 标题/内容里是**可读名** `docs.list_directory`，**不是** `mcp__docs__list_directory` | 确认框文案降级了，回看 `mcp_bridge._mcp_display` |
| 2 | 点「允许」后的回传 | 真实目录清单，包含 `DESIGN.md` | 工具调用失败，看第 3 步 |
| 3 | 若报错 | 错误文案里若有「会话堆积」字样 | HTTP 传输的已知限制，改用 stdio |
| 4 | 日志 | `app.log` 里搜 `mcp`，有发现/调用记录、没有崩溃栈 | 有栈就把那段贴出来 |

## 已知限制（打包前就知道，别当成新 bug）

- **stdio 每次调用新建 server 进程**，生命周期与调用绑定，不会堆积，可放心连续调用。
- **streamable-http / sse 都是有状态会话**，而当前实现每次调用都新建会话，server 端会堆积：
  实测 streamable-http 约 2 次、sse 约 4 次真调用后开始全部超时，**重试无效**。
  这类超时的文案会明说「会话堆积、建议改用 stdio」，不是瞬时网络故障。
- 根治方向是**会话复用**（常驻事件循环线程 + 按 server 缓存 session），属架构级改动，待办里。

## 如果全部通过

打包产物即可日常使用；把「EXE 侧 MCP 已验」这一条划掉，MCP 这条线就完整闭环了。
