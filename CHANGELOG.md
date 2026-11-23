# 更新日志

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
