# MCP 真机 EXE 验收清单（v0.85.0）

代码侧的 MCP 判据已全部通过（stdio 29 项 + streamable-http / sse 65 项，全量 2397 单测）。
**还没验证的只有一件事**：PyInstaller 打出来的 EXE 里，`mcp` SDK 能不能被真加载并跑通一次调用。
这件事只能在真机 EXE 上做（沙箱里 EXE 会被回收），所以留给你。清单尽量短。

## 第 0 步：已自动验完（2026-11-30 08:36 打包后，不用你操作）

| 检查项 | 结果 |
|---|---|
| `_internal\mcp` 已进包 | ✅ `True` |
| 三种传输客户端模块齐全 | ✅ `stdio\__init__.py` / `sse.py` / `streamable_http.py` |
| EXE 是新版本 | ✅ 08:36:28 构建，27.6 MB |
| zip | ✅ `AI-Desktop-Pet-0.85.0-win64.zip`，436.9 MB |
| 包内 config 无明文密钥 | ✅ `api_key` 为空、无疑似密钥键 |
| 配置继承 | ✅ 沿用上一版包内 config（11 个顶层键，SHA-256 回读一致） |
| 桌面快捷方式 | ✅ 指向 `dist\AI-Desktop-Pet\AI-Desktop-Pet.exe`（本次新包，非 `.old-` 归档） |

**注意：包内 `mcp.enabled = false`、`servers` 为空** —— 你之前没在 EXE 里配过 MCP，
所以下面第 1 步不能省。

## 第 1 步：config.json 里配一个最稳的 stdio server

打开 `D:\AI-Desktop-Pet\dist\AI-Desktop-Pet\config.json`，找到 `mcp` 段，改成：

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

改完**重启桌宠**（MCP 配置是启动时读一次）。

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
