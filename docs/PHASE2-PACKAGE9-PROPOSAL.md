# 阶段 2 第九包方案：DISM 组件存储只读扫描（ScanHealth）

> 状态：**已开工**（大哥「先推，再继续第九包」） ｜ 日期：2026-11-28 ｜ 目标版本：v0.66.0
> 顺序依据：代码审查报告第五节「故障排查」缺口「系统文件检查(SFC/DISM)」——SFC 已做，DISM 未做。

---

## 一、范围决策：只做只读 ScanHealth，不做 RestoreHealth

大哥清单写的是「DISM 系统文件修复」，但本包刻意只做 **`/ScanHealth`（只读扫描）**：

| 命令 | 行为 | 本包 |
|---|---|---|
| `/ScanHealth` | 扫描组件存储是否损坏，**不改任何东西** | ✅ 做 |
| `/CheckHealth` | 快速检查（只读） | ❌ 不做（ScanHealth 已覆盖，少一个面） |
| `/RestoreHealth` | **改写 WinSxS 组件存储**、耗时十余分钟、可能找不到修复源失败 | ❌ 不做（红区） |

理由和 v0.59 的 SFC 完全一致：当时 SFC 只做 `/verifyonly`、明确拒绝 `/scannow`（会改写系统文件、耗时、不可撤销）。`/RestoreHealth` 同样改写系统核心存储、不可逆性更高，属于报告自己划的红区（「写 System32 / 改系统」）。用户需要修复时，如实告诉他 DISM 扫描结果 + 给出手动执行 RestoreHealth 的步骤指引，小伴不代做。

**两者互补**：SFC 查「受保护系统文件」，DISM 查「组件存储」——系统文件损坏排查需要两个视角，补上 DISM 正好填缺口。

---

## 二、方案

### 2.1 提权动作 `dism_scan`（高风险 + allow 开关默认关 + UAC + 逐项确认）

真机实测 DISM 命令存在、但直接跑返回错误 740「需要提升权限」——所以必须走提权通道。

- 照 v0.59 `sfc_verify` 的**零参数提权任务**模式：`elevation.ELEVATED_JOBS["dism_scanhealth"] = (("dism", "/Online", "/Cleanup-Image", "/ScanHealth"),)`。命令写死、shell=False，模型/调用方传不进任何参数。
- `maintenance` 四件套：`_validate/_revalidate/_execute/_verify_dism_scan`。执行后把原始输出转述，**不自动解读退出码**（DISM 的退出码语义跨版本不一致，猜错比不猜糟）。
- 高风险档（auto 不豁免）+ 新开关 `allow_dism_scan` 默认关 + UAC 弹窗 + 逐项确认。

### 2.2 接触点

elevation（零参数白名单 + ELEVATED_ACTIONS）/ maintenance（四件套 + 四表）/ capabilities（spec + 风险档 + 权限闸 + 审计 + ACTION_NAMES）/ prompts（标签 + 行为指引）/ config + config.example + settings_panel + permission_audit（开关 + 审计）/ maintenance_health（集合 + acceptance_note）/ actions.ACTION_NAMES / tests + mutation。

SFC 的动作名→任务名映射在 `_validate_sfc_scan` 返回 `"sfc_verify"`；DISM 同理返回 `"dism_scanhealth"`。注意 test_v049_elevation 里 `ELEVATED_JOBS - NETWORK_ACTIONS == {"sfc_verify"}` 的差集断言要同步成 `{"sfc_verify", "dism_scanhealth"}`（零参数非网络任务新增一个）。

## 三、验证

- 新测试：validate/revalidate/execute/verify、命令模板固定、无参数、高风险、权限闸、失败降级、提示词指引。
- 变异：风险档/命令写死防篡改/权限闸/退出码不误判。
- 真机：DISM 需要管理员授权，沙箱内 UAC 无法自动点（照旧挂账）；真机已确认命令存在 + 返回 740 需提权。
- 全量绿 + 打包验包（新权限键手工补 + 重打 zip）+ 提交 → 问大哥推不推。
