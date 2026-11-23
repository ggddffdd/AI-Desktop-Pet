# 模型预设与免费兜底（2026-11-24）

目标：设置页的「模型」下拉里同时给出付费主力与免费兜底，小任务用免费档跑。

## 实测结论（2026-11-24，本机）

| 通道 | 模型 | 纯聊天 | 带 tools | 结论 |
|---|---|---|---|---|
| DeepSeek 官方 | deepseek-flash | 200 | 200 | 主力 |
| 智谱 | **glm-4-flash** | **200 / 0.4s** | **200 / 0.8s** | **免费兜底首选** |
| 智谱 | glm-4.7-flash | 429 限流 | 超时 | 不建议 |
| 智谱 | glm-4.6v-flash | 200（空回复） | 429 | 只适合看图 |
| Agnes | agnes-3.0-flash | 200 / 1.8s | 200 / 2.1s | 可用，吃 Agnes 额度 |
| OpenRouter | 15 个 :free 模型 | 200 | 200 | 需手填模型名 |
| OpenCode 免费池 | deepseek-v4.1-flash-free | **403（Cloudflare 1010）** | — | 外部客户端走不通 |

工具调用是按桌宠自己的代码路径实测的：`glm-4-flash` 与 `agnes-3.0-flash` 都正确返回了
`tool_calls: get_system_status`。

## 改了什么

1. **`app/providers.py`**：预设表（7 条），每条含 供应商 / 接口地址 / 模型名 / 是否需要 Key /
   `tools_ok`（本机实测，不是宣传口径）/ 一句说明。
2. **Key 按供应商分开存**：`key.dat` 从"单个字符串"升级为 DPAPI 加密的 `{provider: key}` 映射；
   旧格式自动按 deepseek 读。环境变量（`DEEPSEEK_API_KEY` / `ZHIPU_API_KEY` / `AGNES_API_KEY` /
   `OPENROUTER_API_KEY`）优先于文件。
3. **设置页 AI 标签**：模型下拉改为预设列表 + 「自定义」；选中预设自动填接口地址与模型名，
   并显示该通道的实测备注；Key 状态按当前供应商显示，点按钮填的就是这一家的 Key。
4. `config.api_key_status(provider)` 支持按供应商查询（仍然只回"来源/状态"，不回显 Key）。

## 验证

| 项目 | 结果 |
|---|---|
| `tests/test_providers.py` | **10/10 OK**（预设完整性、按 id/型号找回、多 Key 互不覆盖、旧格式迁移、状态不回显 Key） |
| 全量测试 | **Ran 322 tests — OK** |
| 真实通道冒烟 | glm-4-flash、agnes-3.0-flash 走桌宠自己的 `call_api` 均返回正确 `tool_calls` |
| Key 落盘 | 4 家（deepseek / zhipu / agnes / openrouter）分别加密写入，互不覆盖 |

## 怎么用

设置 → AI → 模型下拉 → 选「智谱 GLM-4-Flash（免费兜底，实测可用）」→ 保存。
小任务（问系统状态、总结一小段文字）用免费档；大任务切回 deepseek-flash。

注意：免费档的系统提示仍有约 5 千 token 的前缀，速度比 DeepSeek 慢，别拿它跑多步任务。

## 语音与聊天模型解耦（2026-11-24 补）

问题：`voice.py` 里原本写死 `if ai.provider != "deepseek": 抛错`，一换成智谱，连续语音就用不了。

改法：语音识别（ASR）与朗读（TTS）这两个接口**只有 DeepSeek 有**，所以这一步固定取
`provider_key("deepseek")`，与「当前聊天模型」无关。聊天换成智谱/Agnes 后，转写出来的文字
照常走当前配置的模型；缺少 DeepSeek Key 时给出可操作的提示（切回 DeepSeek 填一把再切回来）。

验证：`tests/test_voice_provider.py` 3/3 OK（聊天=智谱时语音可用、缺 Key 时提示、语音 Key 不会被
聊天 Key 顶替）；全量 325 tests OK。

