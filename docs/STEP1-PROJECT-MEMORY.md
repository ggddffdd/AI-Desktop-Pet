# Step 1：项目记忆（2026-11-23）

目标：让它记住「你在弄什么」，而不只是「聊过什么」。
备份：`.backup-20261123-2355.zip`

## 做了什么

### 1. 数据层（`app/memory.py`）
新增 `projects` 表：

| 字段 | 说明 |
|---|---|
| `name` | 项目名（唯一） |
| `root_path` | 项目根目录 |
| `note` | 一句话进度 |
| `last_file` | 最近动的文件 |
| `created_at / updated_at` | 时间戳 |

方法：`remember_project` / `project` / `list_projects` / `find_project_by_path`
/ `update_project_progress` / `delete_project` / `format_projects`。

两条刻意的设计：
- **空字段不覆盖旧值**：只补充进度时不会把目录和最近文件抹掉。
- **路径匹配取最长前缀**：`D:\Work` 和 `D:\Work\pet` 同时存在时，`D:\Work\pet\app\x.py` 归到子项目。

### 2. 工具层（`app/ai_client.py`）
- `remember_project(name, path, note, last_file)`：写本地项目表，属副作用工具（不自动重放），不需要确认框（与 `remember_fact` 同级，只写本地元数据）。
- `list_projects()`：只读，返回本机项目清单。
- 系统提示新增一段：提到项目/给目录/拖文件夹时记录；问「上次在弄啥」时先查记录再回答，别凭印象编。

### 3. 上下文注入（`app/chat_panel.py`）
每轮把 `format_projects()` 拼进上下文，和「较早对话摘要」「系统快照」「长期记忆」并列。
上限 900 字符，超出写「其余项目已省略」，并明确标注**不是指令**。

## 验证

| 项目 | 结果 |
|---|---|
| 新增测试 `tests/test_projects.py` | **10/10 OK** |
| 全量测试 | **Ran 293 tests — OK**（原 283 + 10） |
| 全项目 `compile()` | 0 错误 |
| `import main` + 工具清单 | OK，工具总数 31，两个新工具都在列 |
| **真实对话验收** | **PASS（2026-11-23）**：重启后问「我上次在弄啥」，答出项目名「桌宠AI电脑」、目录 `D:\AI-Desktop-Pet`、进度「V0.2 能力层+权限中心，今天完成项目记忆 Step1」、最近文件 `main.py` |

## 补齐的三小块（2026-11-23 第二轮）

### 1. 拖文件夹记为项目
`main.py` 的 `handle_drop`：拖来的是文件就照旧加附件；拖来的是**文件夹**，弹一句
「把「x」记为一个项目？」，确认后写入项目表并设为**当前项目**。
只记录路径，不读文件夹内容。

### 2. 项目面板（新窗口）
`app/project_panel.py`，入口：托盘菜单「📁 项目」、桌宠右键「📁 项目」。
功能：项目清单（★ 标出当前项目）、设为当前项目、改进度、查看该项目的任务、删除。
删除只删项目记录，不动磁盘、不删任务。

### 3. 任务按项目归档 + 过滤
- `tasks` 表新增 `project` 列（旧库启动时自动迁移：`ALTER TABLE`）。
- 开任务时自动读 `current_project` 写进任务行（`chat_panel` → `start_task(goal, project=...)`）。
- `TaskPanel.open_panel(project="X")` 只看某项目的任务；`project_task_counts()` 给面板统计。

## 第二轮验证

| 项目 | 结果 |
|---|---|
| 测试 `tests/test_projects.py` | **15/15 OK**（新增 5 条：当前项目、任务归档/过滤、无项目任务、面板列表、面板设当前） |
| 全量测试 | **Ran 298 tests — OK** |
| 真实库迁移 | `tasks` 已有 `project` 列 |
| 真实库冒烟 | 项目 1 个、当前项目=桌宠AI电脑、按项目过滤命中 1 条、项目面板显示「★ 桌宠AI电脑」 |

历史任务（86 条）没有项目归属，是加列之前的旧数据，属预期。

## 仍未做

1. **按项目过滤聊天历史**：目前过滤的是「任务记录」，对话正文还是整条时间线。
2. 「本项目相关的文件/文档」聚合视图。
3. 项目自动识别（比如按前台窗口路径猜当前项目）——现在是手动指定。
