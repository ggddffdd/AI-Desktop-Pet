# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir build for the Windows desktop pet.

Run from the project root:
    python -m PyInstaller --noconfirm --clean packaging/AI-Desktop-Pet.spec
The resulting folder is dist/AI-Desktop-Pet; config.json and the encrypted
key stay beside the exe (key.dat lives in %LOCALAPPDATA%).
"""
import os

from PyInstaller.utils.hooks import collect_all

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(SPEC)))


def _tree(source, prefix):
    rows = []
    for current, _dirs, files in os.walk(os.path.join(ROOT, source)):
        for name in files:
            path = os.path.join(current, name)
            relative = os.path.relpath(current, os.path.join(ROOT, source))
            dest = prefix if relative == "." else os.path.join(prefix, relative)
            rows.append((path, dest))
    return rows


datas = [
    (os.path.join(ROOT, "config.example.json"), "."),
    (os.path.join(ROOT, "README.md"), "."),
    # v1.0.11 补漏：CHANGELOG 在仓库根目录、不在 docs/ 下，原来只收 _tree("docs")
    # 导致包内无版本文件；load_version() 读它取版本号，补进来让包可自证版本。
    (os.path.join(ROOT, "CHANGELOG.md"), "."),
]
datas += _tree("pets", "pets")
datas += _tree("models", "models")
datas += _tree("docs", "docs")

binaries = []
hiddenimports = [
    "win32api",
    "win32clipboard",
    "win32com",
    "win32com.client",
    "win32com.shell",
    "win32con",
    "win32crypt",
    "win32evtlog",
    "win32gui",
    "win32process",
    "win32ui",
    "pythoncom",
    "pywintypes",
    "websocket",
    "fitz",
    "pypdf",
    "reportlab",
    "sherpa_onnx",
    "edge_tts",
    # send2trash 由 actions._trash_file 延迟导入，静态扫描扫不到，显式收录
    "send2trash",
    # v1.0.18：app.proc_snapshot 由 environment._snapshot_cpu_percent 在函数内
    # 延迟导入（失败要能静默回退 psutil，所以不能提到模块顶层），显式收录，
    # 否则包内体检会悄悄退回慢路径。同 send2trash 的教训。
    "app.proc_snapshot",
    # v0.54.0 network_diag.listening_ports 内延迟导入，显式收录确保进包
    "psutil",
    # v0.79.0 精确音量：system_volume 内延迟导入 pycaw，静态扫描扫不到，
    # 显式收录 pycaw 及其传递依赖 comtypes（psutil 已在上方）
    "pycaw",
    "pycaw.pycaw",
    "comtypes",
    "comtypes.client",
    # v0.80.0 联网检索：web_tools 内函数级延迟导入 bs4/requests，静态扫描
    # 可能漏掉；lxml 由 bs4 的解析器间接需要（.pyd 二进制已在包内），一并显式收录。
    "bs4",
    "bs4.element",
    "lxml",
    "lxml.etree",
    "requests",
    "aiohttp",
    # v0.50.0 画面文字定位默认引擎（离线开源 RapidOCR）
    "cv2",
    "pyclipper",
    "shapely",
    "rapidocr_onnxruntime",
    "pywinauto",
    "pywinauto.application",
    "pywinauto.keyboard",
    "pywinauto.mouse",
    # app 内部模块：maintenance / ui_actions 由 capabilities 静态 import，
    # workflow 由 ai_client 静态 import，显式列出以防漏收
    "app.maintenance",
    "app.ui_actions",
    "app.workflow",
    "app.trust",
    # v0.41.0 语音关键信息复核扫描器（chat_panel 静态 import，显式列出防漏收）
    "app.critical_utterance",
    # v0.9.0 文件操作 + 办公文档引擎
    "app.file_ops",
    "app.office_ops",
    # v0.56 S1：ai_client 拆出的 app/brain 子包 + v0.55.1 托盘撤销文案（均为静态 import，显式列出防漏收）
    "app.brain",
    "app.brain.cancel",
    "app.brain.history",
    "app.brain.sse",
    "app.brain.prompts",
    "app.brain.hollow_promise",
    "app.brain.transport",
    "app.brain.delegation_note",
    "app.brain.route_fallback",  # v0.57.0 失败换路线提示
    "app.undo_prompt",
    "app.app_profiles",  # v0.58.0 软件档案（run_readonly_tool 内延迟导入）
    "app.text_utils",  # v0.90.0 无 Qt 拼音工具（voice/memory 都从它导入）
    # v1.0.26～v1.0.28：新增的纯 Python 模块。name_resolver 由 run_readonly_tool /
    # chat_panel 在函数内延迟导入，静态扫描扫不到；resample / speech_queue /
    # capability_profiles 虽是静态导入，一并显式列出，防止包内静默缺模块。
    "app.name_resolver",
    "app.resample",
    "app.speech_queue",
    "app.capability_profiles",
    # v1.0.29：降帧规则与电源策略（静态导入，显式列出防漏收）。
    "app.pet_timing",
    "app.power",
    # v1.0.30：活动时间线与候选记忆（main/memory_panel/transport 静态导入，
    # chat_panel 里 activity 是函数内延迟导入）。
    "app.activity",
    "app.brain.memory_candidates",
    # v1.0.32：本地直通（chat_panel 函数内延迟导入）。
    "app.local_commands",
    # v1.0.34：分段计时 / 桌宠活动状态 / 瞄准环 / 有界决策（多为函数内延迟导入，
    # 显式收录防漏收：打包后静默退回无计时/无徽标/无瞄准环/无决策）。
    "app.timing",
    "app.pet_state",
    "app.point_overlay",
    "app.decide",
    # v1.0.37：离线演示 / 数据去向说明（首启、设置页与 ChatWorker 函数内延迟导入）。
    "app.demo_mode",
    "app.data_notice",
    # v0.71.0 _pinyin_of 内延迟导入（from pypinyin import lazy_pinyin），
    # 静态扫描扫不到，显式收录确保进包；否则打包后 L2 拼音兜底静默失效。
    # v0.90.0 该实现从 voice.py 挪到无 Qt 的 app/text_utils.py，延迟导入方式不变。
    "pypinyin",
    # v0.74.0 qq_calendar._connect_caldav 内延迟导入（import caldav），
    # 静态扫描扫不到，显式收录确保进包；否则打包后 QQ 日历功能静默失效。
    # 这是本项目首个非标准库第三方依赖，须与下方 collect_all 一起确保
    # caldav 及其传递依赖（niquests/icalendar/urllib3-future 等）全部进包。
    "caldav",
    "openpyxl",
    "openpyxl.utils.cell",
    "docx",
    "winsdk",
    "winsdk.windows.globalization",
    "winsdk.windows.graphics.imaging",
    "winsdk.windows.media.control",
    "winsdk.windows.media.ocr",
    "winsdk.windows.storage.streams",
    # v0.83.0 MCP 客户端：mcp_client 内延迟导入 mcp（ClientSession/stdio_client/streamable_http/sse），
    # 静态扫描扫不到，显式收录 mcp 及其传递依赖（anyio/httpx/pydantic/jsonschema 等），
    # 否则源码能跑、打包后 MCP 工具静默失效（项目多次踩过这类坑）。
    "mcp",
    "anyio",
    "httpx",
    "httpx_sse",
    "pydantic",
    "pydantic_settings",
    "jsonschema",
    "sse_starlette",
    "starlette",
    "uvicorn",
    "multipart",
    "app.mcp_client",
    "app.mcp_bridge",
    # v0.84.0 从零新建办公文档：document_creator 顶层导入 pptx（python-pptx），
    # reportlab/lxml/openpyxl/docx 已在上方。pptx 传递依赖靠 collect_all 全收。
    "pptx",
    "pptx.slide",
    "pptx.parts.slide",
    "app.document_creator",
]

for package in ("sherpa_onnx", "edge_tts", "rapidocr_onnxruntime", "shapely", "cv2", "caldav", "mcp", "pptx"):
    try:
        package_datas, package_binaries, package_hidden = collect_all(package)
        datas += package_datas
        binaries += package_binaries
        hiddenimports += package_hidden
    except Exception:
        # A missing optional package should fail at import time with a clear
        # message, not abort the build of the rest of the application.
        pass

a = Analysis(
    [os.path.join(ROOT, "main.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "matplotlib", "pytest", "IPython", "jupyter", "notebook",
        "torch", "torchvision", "torchaudio", "pandas", "scipy", "numba",
        # cv2 不能排除：v0.50.0 的 RapidOCR 顶层依赖它（同 lxml 的教训）。
        "llvmlite", "sklearn", "faiss", "pyarrow", "yt_dlp",
        "uvicorn", "opentelemetry", "grpc",
        # v0.85.1：jsonschema 移出排除清单——mcp SDK 的运行时依赖（mcp.server.lowlevel.server
        # import jsonschema），hiddenimports 已收录但 excludes 会覆盖它，导致 EXE 里
        # ModuleNotFoundError（大哥真机启动即崩）。同 lxml 的教训。
        # v0.9.0：lxml 从排除清单移出——python-docx 顶层依赖 lxml.etree，
        # 排除会导致包内 docx_write_text import 失败（v0.8 的文档读取走
        # stdlib zipfile+xml 不受影响，但 python-docx 写入必须真 lxml）。
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AI-Desktop-Pet",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="AI-Desktop-Pet",
)
