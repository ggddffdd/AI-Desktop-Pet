"""软件档案（v0.58.0 系统级助手 阶段 2）：常用软件「先走哪一级、哪些路径验证过、哪里不能碰」。

方案五级降级：L0 软件接口/直接读写文件 → L1 UIA 控件 → L2 快捷键 → L3 看屏幕 → L4 派单。
档案只引用已有工具，靠真机成功经验逐条积累，**不靠模型猜**；新增软件照同样结构补一条，
recipes 里每一步的工具名都由判据锁住必须真实存在。纯数据 + 纯函数，不碰系统 API。
"""

PROFILES = {
    "wechat": {
        "name": "微信",
        "aliases": ("微信", "wechat", "weixin", "威信"),
        "process": ("wechat.exe", "weixin.exe"),
        "route": ("L3", "L2"),
        "why": "微信是 Qt 自绘界面，UIA 控件树基本只有 Pane，读不到会话和按钮；靠看屏幕找字 + 剪贴板。",
        "recipes": {
            "打开会话": [
                ("window_control", "微信已开就按标题激活；没开用 open_app 打开"),
                ("open_chat_conversation", "传窗口标题和会话名；只在左侧会话列找，会自动滚动"),
                ("search_chat_conversation", "open_chat_conversation 滚完列表仍找不到时改用这个；"
                 "它会点搜索框、粘贴会话名、在搜索结果里唯一命中才点开；用完记得发 Esc 退出搜索态"),
            ],
            "发文件或图片": [
                ("open_chat_conversation", "先打开目标会话"),
                ("clipboard_write_files", "把文件放进剪贴板（真文件，不是路径文字）"),
                ("send_hotkey", "ctrl+v 粘贴到输入框"),
                ("observe_screen", "截图核对附件已出现在输入框"),
            ],
            "发文字": [
                ("open_chat_conversation", "先打开目标会话"),
                ("clipboard_write", "把文字放进剪贴板"),
                ("send_hotkey", "ctrl+v 粘贴"),
                ("observe_screen", "核对输入框内容"),
            ],
        },
        "verify": "打开会话看标题栏；粘贴后 observe_screen 看输入框。",
        "forbidden": (
            "绝不点「发送」或按回车发送——最后一下永远留给用户",
            "转账、红包、支付、收款相关窗口一律不碰",
            "不读取、不复述聊天记录里的验证码和密码",
        ),
    },
    "excel": {
        "name": "Excel",
        "aliases": ("excel", "表格", "电子表格", "xlsx", "wps表格"),
        "process": ("excel.exe", "et.exe"),
        "route": ("L0", "L1"),
        "why": "改单元格优先直接写 .xlsx 文件（保留格式、可撤销），比在界面里点稳得多。",
        "recipes": {
            "写入单元格": [
                ("search_files", "先拿到表格的真实路径"),
                ("xlsx_write_cells", "按工作表 + 单元格写入；写前自动备份，可撤销"),
                ("read_document", "读回核对写入结果"),
            ],
            "读取表格": [
                ("search_files", "拿到真实路径"),
                ("read_document", "直接读内容，不用打开 Excel"),
            ],
            "打开给用户看": [
                ("open_file", "用默认程序打开表格"),
            ],
        },
        "verify": "写完用 read_document 读回对应单元格。",
        "forbidden": (
            "文件正在 Excel 里打开时，先请用户保存并关闭再写，否则可能写入失败或被 Excel 覆盖",
            "不运行宏、不启用外部链接、不改公式引用的其他文件",
            "只改已存在的 .xlsx，不新建、不改 .xls / .xlsm",
        ),
    },
    "edge": {
        "name": "Edge 浏览器",
        "aliases": ("edge", "microsoft edge", "浏览器", "网页"),
        "process": ("msedge.exe",),
        "route": ("L0",),
        "why": "网页走浏览器接口（受管 Edge / 已登录浏览器），能直接读页面内容核对，不靠截图猜。",
        "recipes": {
            "打开网站": [
                ("site_lookup", "用户说平台名时先查官方网址，绝不按读音拼域名"),
                ("browser_navigate", "在受管 Edge 打开；要用登录态时改用 bsk_navigate"),
                ("browser_read", "读页面标题和内容核对确实打开了"),
            ],
            "填表或点按钮": [
                ("browser_read", "先读页面，拿到真实元素"),
                ("browser_fill", "填写输入框"),
                ("browser_click", "点击；提交类按钮留给用户"),
                ("browser_read", "读回核对"),
            ],
        },
        "verify": "browser_read / bsk_read 读页面标题、地址和内容。",
        "forbidden": (
            "不点付款、下单、提交、发布类按钮——填好后让用户自己点",
            "不填写、不读取密码、验证码、支付信息",
            "不进浏览器设置、密码管理、扩展管理页",
        ),
    },
    "explorer": {
        "name": "文件资源管理器",
        "aliases": ("资源管理器", "文件资源管理器", "explorer", "此电脑", "文件夹"),
        "process": ("explorer.exe",),
        "route": ("L0",),
        "why": "文件操作直接用文件工具（有白名单、可撤销、进回收站），不在资源管理器界面里拖拽点击。",
        "recipes": {
            "找文件": [
                ("search_files", "按名字、类型、修改时间查找"),
            ],
            "新建、复制、移动、删除": [
                ("search_files", "先拿真实路径，不自己拼盘符和用户名"),
                ("create_text_file", "新建文本；可 location=desktop 直接写桌面"),
                ("copy_file", "复制；move_path 移动；delete_path 删除进回收站"),
                ("search_files", "做完再查一次核对结果"),
            ],
            "打开文件给用户看": [
                ("open_file", "用默认程序打开"),
            ],
        },
        "verify": "做完用 search_files 再查一次。",
        "forbidden": (
            "只动桌面、文档、下载、小伴输出四个目录",
            "不碰系统目录、程序目录、其他用户目录",
            "删除一律进回收站，不永久删除",
        ),
    },
    "notepad": {
        "name": "记事本",
        "aliases": ("记事本", "notepad", "txt", "文本文档"),
        "process": ("notepad.exe",),
        "route": ("L0", "L1"),
        "why": "要留存的文字直接写文件；只有用户要「在打开的记事本里打字」时才走界面输入。",
        "recipes": {
            "新建并写入": [
                ("create_text_file", "直接写文件；放桌面用 location=desktop"),
                ("read_document", "读回核对"),
            ],
            "追加内容": [
                ("search_files", "拿到真实路径"),
                ("append_text_file", "追加；写前自动备份，可撤销"),
                ("read_document", "读回核对"),
            ],
            "在打开的记事本里打字": [
                ("open_app", "打开记事本"),
                ("type_text", "输入文字"),
                ("observe_screen", "截图核对；记事本标题出现 * 表示未保存，提醒用户保存"),
            ],
        },
        "verify": "写文件用 read_document 读回；界面输入用 observe_screen。",
        "forbidden": (
            "不覆盖用户已有文件（要覆盖必须用 overwrite_text_file 并单独确认）",
            "不写入密码、密钥",
        ),
    },
}


def _norm(text):
    return "".join(str(text or "").lower().split())


def find_profile(query):
    """按名字、别名或进程名找档案；找不到返回 None（不猜）。"""
    text = _norm(query)
    if not text:
        return None
    for key, profile in PROFILES.items():
        names = {_norm(key), _norm(profile["name"])}
        names.update(_norm(alias) for alias in profile["aliases"])
        names.update(_norm(proc) for proc in profile["process"])
        names.update(_norm(proc).removesuffix(".exe") for proc in profile["process"])
        if text in names:
            return key, profile
    return None


def recipe_tools():
    """所有档案路径里引用到的工具名（供判据核对必须真实存在）。"""
    return {tool for profile in PROFILES.values()
            for steps in profile["recipes"].values() for tool, _ in steps}


def lookup(query):
    """只读查询：返回模型可直接照做的档案；没收录就如实说没收录。"""
    hit = find_profile(query)
    if hit is None:
        return {
            "found": False,
            "query": str(query or ""),
            "known": [p["name"] for p in PROFILES.values()],
            "hint": ("这个软件还没有档案：先 read_ui_tree 看控件树，读不到再 observe_screen / "
                     "find_text_on_screen；每一步做完都要核对。"),
        }
    key, profile = hit
    return {
        "found": True,
        "app": key,
        "name": profile["name"],
        "route": list(profile["route"]),
        "why": profile["why"],
        "recipes": {
            task: [{"tool": tool, "note": note} for tool, note in steps]
            for task, steps in profile["recipes"].items()
        },
        "verify": profile["verify"],
        "forbidden": list(profile["forbidden"]),
        "hint": "照档案里的路径做；路径走不通再按 route_hint 降一级，每一步都要核对。",
    }
