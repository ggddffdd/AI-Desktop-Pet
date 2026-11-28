# 阶段 2 第七包方案：Windows 服务管理（只读状态 + 白名单重启）

> 状态：**已开工**（大哥「先推，再继续第七包」） ｜ 日期：2026-11-28 ｜ 目标版本：v0.64.0
> 顺序依据：代码审查报告第五节「系统优化」缺口第二项 + P1 第 5 条「服务重启相对低风险高频」。
> 门禁：全量绿 → 变异改坏必红 → 真机 → 打包验包 → 提交 → 大哥点头才推。

---

## 一、为什么不照字面做「服务管理」

报告说的「服务管理」范围很广（启动/停止/重启/改启动类型/改依赖）。但**改启动类型、改依赖、停用系统服务**都属于报告自己划的红区（「关闭或修改系统服务」明确列为小伴不代做的禁项）。所以本包**只做两件安全的事**：

1. **只读查状态**：`get_service_status` —— 查一个服务的运行状态（普通权限 `sc query`）。
2. **白名单重启**：`restart_service` —— 重启一组**明确安全、可安全重启**的服务（提权 + 逐项确认 + 回读核对）。

不做启动/停止单独动作（重启已经覆盖高频需求，单独停止易留半截状态）；不做改启动类型/依赖（红区）。

---

## 二、方案

### 2.1 只读 `get_service_status`（普通权限，无提权无确认）

`environment.py` 新增 `service_status(name)`，照 v0.60 `device_driver_status` 的 WMI 模式：
- WMI `Win32_Service WHERE Name='<name>'` 读 Name/DisplayName/State/StartMode；服务名走字符白名单（字母数字点短线下划线，1-64）+ SQL 单引号转义。
- **不用 sc.exe**：沙箱把 sc.exe 列进程序黑名单拦普通命令执行（真机实测 WinError 5 / 黑名单），而 WMI 通道沙箱放行、可真机验证。
- 查不到服务/失败 → `available=False` + reason，绝不说成「服务正常」。
- 状态用 WMI 的 State（Running/Stopped/Start Pending…）原样带回，不翻译。

### 2.2 提权 `restart_service`（高风险 + allow 开关默认关 + UAC + 逐项确认）

- 参数 `service`：**只认白名单内的服务名**（小写规范名），白名单外一律拒绝。
  候选：`dnsclient`（DNS 缓存，配合网络排查）、`w32time`（Windows 时间）、`dhcp`（DHCP 客户端）、`spooler`（打印后台）。
- **危险黑名单**（即便白名单配错也绝不重启）：`rpcss`/`lsass`/`winmgmt`/`eventlog`/`windefend`/`plugplay`/`power`/`dcomlaunch`/`cryptsvc`/`termservice` 等系统核心。
- `elevation.PARAMETERIZED_JOBS["restart_service"]` = `(("sc","stop","{PARAM}"),("sc","start","{PARAM}"))`，validator 二次校验白名单。
- 执行：两步骤各自记 returncode（停止失败/启动失败如实区分），执行后只读回读服务状态核对是否 RUNNING。
- 高风险档（auto 不豁免）+ 新开关 `allow_restart_service` 默认关 + UAC 弹窗。

---

## 三、接触点

environment（解析+runner）/ maintenance（四件套+四表）/ elevation（参数化白名单+双重校验+动作集）/ capabilities（spec+风险档+权限闸+审计）/ prompts（schema+标签+指引）/ ai_client（只读分派）/ config+config.example+settings_panel+permission_audit（开关+审计）/ actions.ACTION_NAMES / maintenance_health（集合+acceptance_note）/ tests+mutation。

## 四、验收

- 全量绿 + 变异全红全绿 + 真机只读查状态（如 dnsclient RUNNING）+ 提权重启 UAC 真机待大哥在场；
- 打包验包（新权限键进包、api_key 空、快捷方式）；
- 提交后问大哥推不推。
