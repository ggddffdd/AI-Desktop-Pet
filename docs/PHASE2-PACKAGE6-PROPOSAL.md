# 阶段 2 第六包方案：电源计划管理（只读诊断 + 提权切换）

> 状态：**已开工**（大哥「按顺序推进」＝清单第一项直接做，不再单独拍板） ｜ 日期：2026-11-28 ｜ 目标版本：v0.63.0
> 顺序依据：`Downloads/AI Desktop Pet 代码审查报告.md` 第五节能力缺口表「系统优化」第一项＝电源计划管理。
> 门禁：全量绿 → 变异改坏必红 → 打包验包 → 提交 → 大哥点头才推。

---

## 一、要解决的问题

代码审查报告第五节「系统优化」缺口第一列：**电源计划管理**——当前只有只读体检 + 结束进程 + 启动项 + 重建索引，不能查/改电源计划。用户说「电脑费电」「想省电」「要性能模式」时，雪糕只能给手动步骤。

---

## 二、方案：一个只读工具 + 一个提权动作

### 2.1 只读 `get_power_plan_report`（普通权限，无提权、无确认）

照 v0.60 `get_boot_time_report` 六接触点模式接入，`environment.py` 新增 `power_plan_report()`：

| 读取项 | 命令（写死、shell=False） | 产出 |
|---|---|---|
| 当前激活计划 | `powercfg /getactivescheme` | GUID + 计划名 |
| 全部可用计划 | `powercfg /list` | 计划名 + GUID 列表 |
| 睡眠超时 | `powercfg /query SCHEME_CURRENT SUB_SLEEP` | AC/DC 睡眠超时分钟 |

失败逐项降级 `unavailable=True`，绝不把「查不到」说成「没有计划」。解析做纯函数（可单测）。

### 2.2 提权动作 `set_power_plan`（高风险 + allow 开关默认关 + 逐项确认 + UAC）

照 v0.59 `firewall_rule_lookup` 参数化提权模式接入：

- 参数 `plan` 只收语义关键词：`balanced` / `high` / `power_saver`（+ 中文别名「平衡」「高性能」「节能」）。
- `maintenance._validate_set_power_plan` 把关键词映射成 Windows 内置计划 GUID（固定常量表，**不收任意 GUID**），校验不通过直接拒绝。
- `elevation.PARAMETERIZED_JOBS["set_power_plan"]` = `(("powercfg", "/setactive", "{PARAM}"),)`，validator 严格 GUID 正则 + 必须属于内置白名单集合。
- 执行完用只读 `powercfg /getactivescheme` 回读核对当前计划＝目标 GUID（验成功，不嘴炮）。
- 走提权通道（改电源计划需要管理员权限）：弹一次 UAC，用户点否＝「未完成」不算失败。

**安全红线**：模型传不进任意 GUID / 命令 / 参数结构；只认三个内置计划关键词；`auto` 档不豁免（高风险硬闸门）；用户可在设置里整族关闭。

---

## 三、接触点清单

1. `app/environment.py`：`power_plan_report()` + 纯解析函数
2. `app/maintenance.py`：`_validate/_revalidate/_execute/_verify_set_power_plan` + 四表注册
3. `app/elevation.py`：`PARAMETERIZED_JOBS` + GUID validator + `_PARAM_VALIDATORS` + `ELEVATED_ACTIONS`
4. `app/capabilities.py`：`_ACTION_TOOL_SPECS` + `_ACTION_META` + `_MAINTENANCE_ACTIONS` + PermissionPolicy + `check_toggle` + `policy_from_config` + `scope_label`
5. `app/brain/prompts.py`：`_READONLY_TOOLS` schema + `TOOL_LABELS` + SYSTEM_PROMPT 行为指引
6. `app/ai_client.py`：`run_readonly_tool` 分派
7. `app/config.py` + `config.example.json`：权限键（默认关）
8. `app/settings_panel.py`：勾选框三处（创建/加载/保存）
9. Tests：判据数字同步（动作数 52→53、工具数 77→79）+ 新增 `tests/test_v063_power_plan.py`
10. 变异 `tools/mutation_check_v063.py`

---

## 四、验收

- 全量 pytest 绿；
- 变异脚本全红全绿；
- 只读工具真机（隔离桌面）跑 `get_power_plan_report` 返回真实计划；
- 提权切换真机需要管理员授权窗口，大哥在场时验（沙箱内 UAC 无法自动点）；
- 打包 + 验包（api_key 空、权限键继承、快捷方式指向新目录）；
- 提交后问大哥推不推。
