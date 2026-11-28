# 阶段 2 第十包方案：hosts 文件管理（只读查看 + 受控编辑）

> 状态：**已开工**（大哥明确选「推，做完整 hosts 管理」） ｜ 日期：2026-11-28 ｜ 目标版本：v0.67.0
> 顺序依据：代码审查报告第五节「网络优化」缺口「hosts 文件管理」。

---

## 一、风险定调

hosts 是本批**风险最高**的一项：写 `C:\Windows\System32\drivers\etc\hosts`（系统文件，需管理员权限），写错会让 DNS 解析异常甚至断网。这台机器真机 hosts 里还有 Docker 的两条映射（`192.168.43.7 host.docker.internal`），覆盖会破坏开发环境。所以：

- **只读查看**（普通权限）：随时可看，无副作用。
- **编辑**（提权 + 高风险 + 逐项确认 + fail-closed 备份 + 可撤销）：必须整体替换内容，且**编辑前强制先看当前内容**（带进确认框），防止盲写覆盖 Docker 映射。

---

## 二、方案

### 2.1 只读 `view_hosts`（普通权限）

`environment.py` 新增 `hosts_report()`：读 hosts 文本，解析出非注释行（IP + 主机名），返回原始行 + 精简条目 + 文件大小/修改时间。失败如实降级。照 v0.60 只读工具六接触点接入。

### 2.2 提权动作 `edit_hosts`（高风险 + 备份 + 撤销）

**elevation 扩展第三种任务类型 `FILE_WRITE_JOBS`**（受控、只此一例）：
- 任务名 → 固定目标路径（`hosts` → `C:\Windows\System32\drivers\etc\hosts`），**路径写死在代码里**，调用方传不进路径。
- 内容通过请求文件的 `param` 传递（复用现有 param 机制，不走命令行 argv——hosts 内容可能很长）。
- validator 校验内容：纯文本、≤64KB、≤2000 行、每行必须是注释（`#` 开头）或合法 hosts 行（IP + 1+ 主机名，字符白名单），拒绝任何可疑字符。
- 提权进程 `run_job` 遇到 `FILE_WRITE_JOBS` 任务时：读请求文件内容 → 写前备份到同目录 `.bak-时间戳`（fail closed）→ 原子写（临时文件 + os.replace）→ 回读核对 → 结果带回备份路径。

**maintenance 层**：
- `edit_hosts` 参数是完整新内容 `content` + 确认字段；`_validate` 强制要求本次会话已 `view_hosts`（用传入的 `observed` 摘要比对当前文件指纹，防止盲写/过期内容）。
- 回读核对：写后调 `hosts_report()` 确认内容一致。
- 撤销：`_undo_edit_hosts` 用备份路径恢复（备份 fail-closed、恢复后删备份）。

> 说明：由于「本次会话已 view_hosts」的状态跨工具调用难在纯函数层保证，实际用**指纹绑定**——validate 时重读当前 hosts 算指纹，confirm 文案带上，revalidate 再比对；内容变了就拒绝。用户传的 content 必须是「基于当前内容改的」，工具在确认框里展示新旧差异摘要。

### 2.3 接触点

environment（hosts_report + 解析）/ elevation（FILE_WRITE_JOBS + validator + run_job 分支 + ELEVATED_ACTIONS）/ maintenance（四件套 + undo）/ capabilities（spec/风险档/权限闸/审计/ACTION_NAMES/可撤销）/ prompts（schema/标签/指引）/ ai_client（只读分派）/ config+example+settings_panel+permission_audit（开关）/ maintenance_health / tests + mutation。

## 三、验证

- 新测试：只读解析、内容校验（合法/注入/过长/非法字符）、路径写死、指纹绑定、备份/撤销、回读核对、权限闸。
- 真机只读：view_hosts 读到 Docker 两条映射，正确呈现。
- 提权编辑：UAC 沙箱内无法自动点，挂账待大哥在场；备份/撤销逻辑用单测覆盖。
- 全量绿 + 变异 + 打包验包（新权限键补）+ 提交 → 问大哥推不推。
