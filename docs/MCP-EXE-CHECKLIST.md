# MCP 真机 EXE 验收清单（v0.86.1 — ✅ stderr 分段已真机生效）

> **✅ 2026-11-30 22:34 真机验收通过（v0.86.1，分段标记真机生效）**：新对话里连调
> 「列一下 D:\AI-Desktop-Pet\docs」返回 `{"ok": true}` + 30 文件清单，前两条排队后依次执行成功。
> 磁盘证据 `dist\AI-Desktop-Pet\mcp_server_stderr.log`（481 B，22:34）：
> **`[server=docs]` 分段标记 1 条 + `launch server=` 1 条**——**标记行确实由新代码在 launch 时写出**，
> 这是 v0.86.1 改动在打包产物里生效的直接证据（旧包只会写 launch 行、没有 `[server=]` 前缀）；
> `app.log` 未生成（无失败路径）。即「连续调用共用 1 个会话」与「errlog 分段」两条同时成立。
>
> **✅ 2026-11-30 21:01 真机验收通过（v0.86.0，A 阶段闭环）**：同一会话里连续 3 次
> 「列一下 D:\AI-Desktop-Pet\docs」全部 `{"ok": true}` 返回 30 文件清单，无 `Connection closed`、
> 无超时。磁盘证据 `dist\AI-Desktop-Pet\mcp_server_stderr.log`：**全程只有 1 条 launch（21:01:06）**、
> server 正常启动、无错误行；`app.log` 未生成（说明 discover/call 都没走失败路径）。
> 即 3 轮调用共用同一个 npx 会话——会话复用真机生效。
>
> **✅ 2026-11-30 20:10 真机验收通过（v0.85.4，B 阶段闭环）**：EXE 里调用 `docs.list_directory`
> 返回 docs 全部 30 个文件清单。MCP 在 PyInstaller EXE 里「发现→挂载→确认→调用→回传」全链路打通。
>
> **v0.86.1 改了 errlog 语义**：文件仍所有 stdio server 共用一个，但每条 launch 前打
> `[server=xxx]` 分段标记；call 失败时只附**该 server 最后一段**，不再把别家的报错当自己的。

## 通过过程（4 轮修复，全部是真实缺陷，非环境误报）

| 版本 | 现象 | 根因 | 修复 |
|---|---|---|---|
| v0.85.1 | EXE 启动即崩 `No module named 'jsonschema'`（被 `NameError: exc` 掩盖） | spec excludes 残留 jsonschema + 降级文案 f-string 用未定义名 | 移出 excludes + `_exc` |
| v0.85.2 | 报 `ExceptionGroup`（只有摘要） | `str(ExceptionGroup)` 不展开子异常；npm 缓存 12 条目损坏 | `_describe_exception` 展开 + npm cache verify |
| v0.85.3 | 「本轮没有任何 mcp__ 工具」 | `enable_mcp` 先 unregister 再 discover，一次失败工具全丢 | 先 discover 成功再替换；失败写 app.log |
| v0.85.4 | 工具在，call 报 `McpError: Connection closed` | windowed EXE 的 `sys.stderr` 无效，stdio 子进程 stderr 重定向到无效句柄→node 崩 | stdio errlog 显式落盘文件（诊断即修复） |
| v0.86.0 | HTTP 会话堆积、stdio 每次冷启动 2.3s | 每次调用新建事件循环 + 新建会话 | 按 server 复用常驻会话（开关 `mcp.reuse_sessions`）→ 21:01 真机 3 连调只起 1 进程 |
| v0.86.1 | A server 调用失败却附上 B server 的 stderr | errlog 共用一文件，`_tail_server_stderr()` 读整个文件尾部 | launch 时打 `[server=xxx]` 分段 + 读侧 `_extract_server_section` 只取本段 → 22:34 真机 errlog 出现标记行 |

代码侧判据：全量 2422 单测 + 变异 v0851 11/11；真 server E2E `tools/e2e_v086_session_reuse.py`（stdio）10/10
+ `tools/e2e_v0861_http_reuse.py`（streamable-http）10/10。

> 历史说明（v0.85.1 时期）：下面第 0/1/2 步是当时的操作清单，现保留作对照；v0.85.4 已全通过。

## 第 0 步（v0.86.1）：已自动验完（2026-11-30 22:27 打包后，不用你操作）

| 检查项 | 结果 |
|---|---|
| EXE 是新版本 | ✅ 22:27:09 构建，29,090,455 B |
| zip | ✅ `AI-Desktop-Pet-0.86.1-win64.zip`，458,475,967 B |
| 包内字节码含新符号 | ✅ 从 EXE 实解 PYZ（4466 模块）取 `app.mcp_client`，`_extract_server_section` / `_ERRLOG_MARK` / `_ERRLOG_NAME` / `_SessionPool` / `shutdown_sessions` / `_tail_server_stderr` 全部 present |
| 包内 `mcp` 段 | ✅ `enabled=true`、`reuse_sessions=true`、servers=`['docs']` |
| 包内 config 无明文密钥 | ✅ `api_key` 为空；明文密钥扫描 0 命中 |
| 配置继承 | ✅ 6 个自定义键（agent/delegate/mcp/permissions/pet/system）原样保留 |
| 桌面快捷方式 | ✅ 指向 `dist\AI-Desktop-Pet\AI-Desktop-Pet.exe`（fix_shortcut.py 独立复核） |
| 真机 errlog 出现分段标记 | ✅ 22:34 调用后 `[server=docs]` × 1 + `launch server=` × 1（见文件顶部验收记录） |

## 第 0 步（v0.85.1 存档，仅供对照）：已自动验完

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
| 3 | 若报错 | 错误文案里有具体原因（v0.86.0 起失败必有 error，不再出现空错误） | 把文案贴出来 |
| 4 | 日志 | `app.log` 里搜 `mcp`，有发现/调用记录、没有崩溃栈 | 有栈就把那段贴出来 |
| 5 | **v0.86.0 新增**：连续说两次「列一下 docs」，第二次 | 应在 1 秒内返回、且不出现 `Connection closed` | 若第二次报会话断开，说明该 server 不兼容常驻会话，把 `mcp.reuse_sessions` 改成 `false` 重启即可回退 |

## 已知限制

- **stdio（v0.86.0 起）**：同一 server 的多次调用复用**同一个** server 进程，首次触发起一次
  npx（约 2.3s），之后每次约 4ms。进程在退出桌宠时关闭，不残留。
- **streamable-http / sse**：同样复用同一会话，v0.85.0 实测的「第 3/6 次调用起必然超时」
  的会话堆积问题已随之消失；现在这两类传输超时只意味着 server 慢或网络不通。
  **v0.86.1 已补真 server 证据**（此前只验过 stdio）：`py tools/e2e_v0861_http_reuse.py`
  在真 streamable-http server 上 10/10 PASS——6 次连续调用 6~8ms 全成功、后半段无超时、
  关闭干净；回退路径（另起新进程）3/3 成功。
- 若某个外部 server 与常驻会话不兼容（例如它自己会在空闲时关闭连接），把 config 里
  `mcp.reuse_sessions` 改成 `false` 即可回到 v0.85 的「每次新建」行为，其他功能不受影响。
- **`mcp_server_stderr.log` 是所有 stdio server 共用一个文件**（便于一次性回捞）。v0.86.1 起
  每次 launch 前打一行 `[server=xxx]` 分段标记，call 失败时只附**该 server 最后一段**；
  早于 v0.86.1 写的旧日志没有标记，此时不附加（宁可空着，也不把别家日志当自己的）。
- **HTTP server 不产生 stderr 落盘**（它没有 stdio 子进程），所以 HTTP 调用失败时
  errlog 区不会有内容——这是正常的，别误判成"没有日志就是没报错"。

## 如果全部通过

打包产物即可日常使用；把「EXE 侧 MCP 已验」这一条划掉，MCP 这条线就完整闭环了。
