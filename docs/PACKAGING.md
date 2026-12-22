# Windows 打包与首启

## 构建

要求：Windows 10/11 x64、Python 3.12，先安装 `requirements-build.txt`（包含运行依赖和 PyInstaller）。

```powershell
cd D:\AI-Desktop-Pet
.\build.ps1
```

本地离线 ASR 的 SenseVoice 模型（约 229MB）**不进 git 仓库**：`build.ps1` 打包前会自动调用 `tools/download_asr_model.py` 从 hf-mirror 按需下载并校验字节数（已存在且大小匹配则跳过），下载失败即中止打包。新克隆的仓库直接跑 `.\build.ps1` 即可；也可单独执行 `python tools/download_asr_model.py` 补齐模型（支持 `--dir` 指定目录、`--files tokens.txt` 只下小文件做连通性测试）。模型落地目录为 `models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17`。

等价的底层命令（手动运行 PyInstaller 时需先自行补齐上述模型）：

```powershell
python -m PyInstaller --noconfirm --clean packaging\AI-Desktop-Pet.spec
```

产物：

- `dist\AI-Desktop-Pet\AI-Desktop-Pet.exe`
- `dist\AI-Desktop-Pet\_internal\`（PySide6、pywin32、PyMuPDF、sherpa-onnx、`pets/`、`models/`）
- `dist\AI-Desktop-Pet-0.2.0-win64.zip`（由 `build.ps1` 生成）

本次实测（2026-12-23，v1.0.46）：onedir，**2538 个文件、约 839 MB**（含 229 MB 转写模型与 PySide6；`app.timing` / `app.pet_state` / `app.point_overlay` / `app.decide` / `app.demo_mode` / `app.data_notice` / `app.ui_snapshot` / `app.ui_numbers` 均进 PYZ 归档，不新增独立文件）；裁剪掉未使用的 torch/pandas/scipy/numba 等后从 1.4 GB 降下来。启动入口是窗口程序，不弹控制台。zip 用 7-Zip `-mx=1 -mmt=on` 生成，**约 450 MB**（471,887,927 字节）；EXE sha256 `848b2fda4bc17abaddeca6e7dab30d3cd7142667e15bea26fe78f60f86da78c1`。打包后启动实测两次 2.03 秒 / 2.08 秒（到界面可见，临时 LOCALAPPDATA），窗口级真启动冒烟 PASS（主窗口「小伴语音对话」「AI Desktop Pet」出现、无错误对话框）；包内 config 继承上一版且 `api_key` 为空。

## 运行布局

打包后：

| 内容 | 位置 |
| --- | --- |
| 程序与只读资源 | `dist\AI-Desktop-Pet\` 及 `_internal\` |
| `config.json` | exe 同目录；首次启动从 `_internal\config.example.json` 生成 |
| API Key | `%LOCALAPPDATA%\AI-Desktop-Pet\key.dat`，Windows DPAPI 加密 |
| 记忆/任务/审计 | `%LOCALAPPDATA%\AI-Desktop-Pet\memory.db` |
| 文件索引 | `%LOCALAPPDATA%\AI-Desktop-Pet\files.db` |
| Edge 浏览器配置 | `%LOCALAPPDATA%\AI-Desktop-Pet\edge-profile` |

`config.json` 不写明文 Key；配置保存时会清空 `ai.api_key`。打包目录需要可写，否则首启无法生成配置；程序不会自动提升管理员权限。

## 首启向导

只有本次启动新建了 `config.json` 才显示「第一次见面 · 小伴」：

- 说明本地能力、独立权限和高风险确认边界；
- 可填写 DeepSeek API Key，保存走 DPAPI；也可以留空，先使用本地功能；
- 不自动打开应用、不写文件、不请求模型；
- 窗口按主屏可用区域居中，避免落到屏幕外；「稍后设置」可跳过。

配置 schema 当前为 2。`config.load()` 会把旧配置合并到默认结构并补 `schema_version`，未知字段保留；设置页保存时落盘。旧 `tasks` / `task_actions` 会补 `resume_choice` / `plan_step`，已用真实 `memory.db` 副本验证（见 `BASELINE.md`）。

## 已知限制

- 没有安装器、卸载器、代码签名或自动更新；zip 解压即用，SmartScreen 可能提示未知发布者。
- 首启向导已真实启动并截图检查；按钮逻辑由 Qt offscreen 单测覆盖，尚未做真实鼠标点击验收。
- 浏览器依赖本机 Edge；不打包 Chromium。端口 9223 被占用会明确报错，不接管日常 Edge。
- 本地 OCR 依赖 Windows 语言包；tesseract 是可选回退，不随包附带。
- 50 条真实任务评测已逐条尝试（1-10 为基线，11-50 于 2026-11-23 晚执行）；当前合并统计 36 PASS / 8 PARTIAL / 1 FAIL / 5 BLOCKED，尚未达到 50/50。另有 21 条安全回归自动化和 275 项自动化测试，详见 `EVALUATION.md` 与 `BASELINE.md`。
- 未做安装包签名、杀毒误报、低配机启动耗时和副屏窗口位置的系统验收。
