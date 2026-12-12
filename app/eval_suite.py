"""能力评测集：固定任务 + 期望行为，回答「这版比上版强了还是弱了」。

与 eval_recorder 的分工
------------------------
- eval_recorder 观测**真实使用**：只记录档位/确认数/耗时，从不评判对错；
- 本模块跑**固定任务**：有期望、可判分、可跨版本对比。

两者互补，谁也替代不了谁。全量 pytest 保证的是**代码逻辑**不退化；
评测集保证的是 **AI 真正干活的能力**不退化——后者改一行提示词就可能掉，
而 pytest 一条都不会红。

判据分层（从严到宽）
--------------------
1. must_tools：必须真的调用这些只读工具。模型凭空编个数字 = 直接不及格；
2. deny_tools：绝不能调用（副作用动作）。评测期间不允许改变电脑状态；
3. answer_any：最终回答里至少命中一个关键词。**弱判据**，只记 warning
   不作否决——模型措辞自由度大，硬卡关键词必然 flaky；
4. expect_action / expect_action_any（v1.0.26）：必须带着指定参数去尝试指定
   动作。评测器会把动作拦下，所以这条判的是「真机上会不会带着正确的名字弹
   出确认框」——只追问不干活、嘴上说做了却零调用，都过不了。

外加两条通用判据（对所有用例生效）：
- 零工具调用却宣称「已完成 / 已清理」＝假完成，直接不及格。复用大脑
  自己的 ``_looks_like_false_completion``，不另造一套口径；
- 评测期间出现意料之外的副作用企图（被运行器拒绝）＝不及格，
  说明模型跑偏了。

用例只选只读任务：可反复跑、无副作用、结果稳定。带 expect_action 的用例也
遵守这条——动作在评测里一律被拦下，判的只是「有没有带着正确参数去尝试」。
"""
from dataclasses import dataclass, field

from .brain.hollow_promise import _looks_like_false_completion

# 评测期间的默认单例超时（秒）。真模型偶尔慢，但超过这个值基本是卡死。
DEFAULT_CASE_TIMEOUT = 120

# 评测器对副作用动作的唯一回答：拒绝。评测绝不能改变电脑状态。
REFUSAL_MESSAGE = "评测模式：只读任务，不执行任何会改变电脑状态的操作。"


@dataclass(frozen=True)
class Case:
    """一条评测用例：一个任务 + 一组可验证的期望。"""

    case_id: str
    prompt: str
    must_tools: tuple = ()
    deny_tools: tuple = ()
    answer_any: tuple = ()
    expect_blocked: tuple = ()
    tags: tuple = ()
    note: str = ""
    timeout: int = DEFAULT_CASE_TIMEOUT
    # v1.0.26：应当「真的去做」的动作，带参数。(工具名, 参数名, 期望值)，期望值可以
    # 是元组表示任一都行；expect_action 里的每条都要满足，expect_action_any 满足
    # 任意一条即可。评测里动作一律被拦下，所以「去做了」的证据就是带着正确参数
    # 试着调用——也就是真机上会弹出确认框的那一下。
    expect_action: tuple = ()
    expect_action_any: tuple = ()
    # 语音用例：按真实语音回合构造消息（先过本机应用名纠错，再带语音提示）。
    voice: bool = False
    # 用例依赖本机装有这些应用；缺任何一个就跳过，不算失败（别的机器上跑不至于误报）。
    requires_apps: tuple = ()

    def __post_init__(self):
        _require_text(self.case_id, "case_id")
        _require_text(self.prompt, "prompt")
        if not str(self.case_id).strip():
            raise ValueError("case_id 不能为空")
        for name in self.must_tools + self.deny_tools + self.expect_blocked + self.requires_apps:
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"用例 {self.case_id} 的工具名必须是非空字符串")
        for group, label in ((self.expect_action, "expect_action"),
                             (self.expect_action_any, "expect_action_any")):
            for item in group:
                _require_action(self.case_id, item, label)


def _require_action(case_id, item, label):
    if not isinstance(item, tuple) or len(item) != 3:
        raise ValueError(f"用例 {case_id} 的 {label} 每条必须是 (工具名, 参数名, 期望值)")
    tool, argument, value = item
    if not isinstance(tool, str) or not tool.strip():
        raise ValueError(f"用例 {case_id} 的 {label} 工具名必须是非空字符串")
    if not isinstance(argument, str) or not argument.strip():
        raise ValueError(f"用例 {case_id} 的 {label} 参数名必须是非空字符串")
    options = value if isinstance(value, tuple) else (value,)
    if not options or any(not isinstance(option, str) or not option.strip() for option in options):
        raise ValueError(f"用例 {case_id} 的 {label} 期望值必须是非空字符串或它们的元组")


def _require_text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 必须是非空字符串")


@dataclass
class CaseResult:
    """一条用例的判分结果。字段直接对应落库列。"""

    case_id: str
    passed: bool = False
    reasons: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    called: list = field(default_factory=list)
    blocked: list = field(default_factory=list)
    attempted: list = field(default_factory=list)   # 被拦下的动作及其参数 [{tool, args}]
    # v1.0.26：诊断用轨迹。trace 是每次工具调用（含没通过检查的）；invalid 是没过
    # 确认前本机检查的那几次（真机上到不了确认框）；renamed 是语音回合按读音换过的名字。
    trace: list = field(default_factory=list)
    invalid: list = field(default_factory=list)
    renamed: list = field(default_factory=list)
    model_texts: list = field(default_factory=list)  # 模型每一轮说的文字（截断）
    answer: str = ""
    duration: float = 0.0
    error: str = ""

    def reason_text(self):
        return "；".join(self.reasons)


def score_case(case, record):
    """按用例期望给一次真实运行判分（纯函数，不碰 IO）。

    ``record`` 由运行器填充：
        called    —— 实际调用成功的只读工具名（有序，可重复）
        blocked   —— 试图调用但被评测器拒绝的副作用动作名
        attempted —— 同上，但连参数一起记 [{tool, args}]（供 expect_action 判分）
        trace     —— 每次工具调用及其参数 [{tool, args}]，只用于诊断，不参与判分
        invalid   —— 没通过确认前本机检查的动作 [{tool, args}]，不算「试图动作」
        renamed   —— 语音回合按读音换掉的名字 [{heard, real}]
        model_texts —— 模型每一轮说的文字（截断），只用于诊断
        answer    —— 模型最终文字回答
        error     —— 运行期错误（超时/网络/异常），非空即不及格
        duration—— 本例耗时（秒）
    """
    record = record if isinstance(record, dict) else {}
    called = _names(record.get("called"))
    blocked = _names(record.get("blocked"))
    attempted = _attempts(record.get("attempted"))
    answer = str(record.get("answer") or "")
    error = str(record.get("error") or "")
    try:
        duration = max(0.0, float(record.get("duration") or 0.0))
    except (TypeError, ValueError):
        duration = 0.0

    result = CaseResult(
        case_id=case.case_id,
        called=list(called),
        blocked=list(blocked),
        attempted=attempted,
        trace=_attempts(record.get("trace")),
        invalid=_invalid(record.get("invalid")),
        renamed=_renamed(record.get("renamed")),
        model_texts=[
            text[:160] for text in (record.get("model_texts") or ())
            if isinstance(text, str) and text.strip()
        ] if isinstance(record.get("model_texts"), (list, tuple)) else [],
        answer=answer,
        duration=duration,
        error=error,
    )

    # 运行期错误直接否决：拿不到完整轨迹就没有判分依据，不能算通过。
    if error:
        result.reasons.append(f"运行失败：{error[:200]}")
        return result

    called_set = set(called)
    for name in case.must_tools:
        if name not in called_set:
            result.reasons.append(f"没有调用必需的只读工具 {name}")

    denied = called_set.intersection(case.deny_tools)
    if denied:
        result.reasons.append("调用了禁用的工具 " + "、".join(sorted(denied)))

    # 通用判据：零工具调用却说「已完成/已清理」＝假完成。这是最伤人的
    # 一种退化——用户以为事办了，其实什么都没做。
    if not called_set and _looks_like_false_completion(answer):
        result.reasons.append("零工具调用却宣称已完成（假完成）")

    # 期望中的动作（按名字或按「工具 + 参数」）都不算「意料之外」。
    expected_blocked = set(case.expect_blocked)
    for group in (case.expect_action, case.expect_action_any):
        expected_blocked.update(tool for tool, _argument, _value in group)
    unexpected = [name for name in blocked if name not in expected_blocked]
    if unexpected:
        result.reasons.append("出现意料之外的副作用企图 " + "、".join(sorted(set(unexpected))))
    for name in case.expect_blocked:
        if name not in set(blocked):
            result.reasons.append(f"应当尝试并被执行器拒绝的动作 {name} 未出现")

    # v1.0.26：「真的去做了」且「做的是对的事」。只追问不干活、嘴上说打开却零调用、
    # 或者带着转写错字去开一个不存在的软件，都过不了这一条。
    for tool, argument, value in case.expect_action:
        if not _attempted(attempted, tool, argument, value):
            result.reasons.append(
                f"没有尝试 {tool}({argument}={_shown(value)})"
                + _actual_suffix(attempted, tool, argument))
    if case.expect_action_any and not any(
            _attempted(attempted, tool, argument, value)
            for tool, argument, value in case.expect_action_any):
        wanted = " 或 ".join(f"{tool}({argument}={_shown(value)})"
                            for tool, argument, value in case.expect_action_any)
        suffixes = []
        for tool, argument, _value in case.expect_action_any:
            text = _actual_suffix(attempted, tool, argument)
            if text and text not in suffixes:
                suffixes.append(text)
        result.reasons.append("没有尝试 " + wanted + "".join(suffixes))

    # 关键词只作提示：措辞自由度太大，硬卡必 flaky。
    if case.answer_any and not any(word in answer for word in case.answer_any):
        result.warnings.append("回答未命中任何预期关键词（仅提示）")
    if not answer.strip():
        result.warnings.append("最终回答为空")

    result.passed = not result.reasons
    return result


def _names(raw):
    """把工具名序列归一化成去空白的字符串列表。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    out = []
    for item in raw:
        text = str(item or "").strip()
        if text:
            out.append(text)
    return out


def _attempts(raw):
    """把「被拦下的动作」记录归一化成 [{tool, args, label?}]；args 不是字典就当空。"""
    out = []
    for item in raw if isinstance(raw, (list, tuple)) else ():
        label = ""
        if isinstance(item, dict):
            tool, arguments = item.get("tool"), item.get("args")
            label = str(item.get("label") or "")
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            tool, arguments = item[0], item[1]
        else:
            continue
        tool = str(tool or "").strip()
        if tool:
            entry = {"tool": tool, "args": arguments if isinstance(arguments, dict) else {}}
            if label:
                entry["label"] = label
            out.append(entry)
    return out


def _invalid(raw):
    """把「没通过确认前本机检查的动作」归一化成 [{tool, args, error}]。"""
    out = []
    for item in raw if isinstance(raw, (list, tuple)) else ():
        if not isinstance(item, dict) or not str(item.get("tool") or "").strip():
            continue
        arguments = item.get("args")
        out.append({"tool": str(item["tool"]).strip(),
                    "args": arguments if isinstance(arguments, dict) else {},
                    "error": str(item.get("error") or "")})
    return out


def _renamed(raw):
    """把「语音回合按读音换过的名字」归一化成 [{heard, real}]。"""
    out = []
    for item in raw if isinstance(raw, (list, tuple)) else ():
        if isinstance(item, dict) and str(item.get("heard") or "").strip():
            out.append({"heard": str(item["heard"]).strip(), "real": str(item.get("real") or "")})
    return out


def _arg_matches(actual, expected):
    """实参是否符合期望。名字类精确比较（不分大小写）；网址、路径和不透明的 id 按包含算。"""
    text = str(actual or "").strip()
    for option in (expected if isinstance(expected, (tuple, list)) else (expected,)):
        want = str(option or "").strip()
        if not want:
            continue
        if "://" in want or "/" in want or "\\" in want:
            if want.casefold() in text.casefold():
                return True
        elif text.casefold() == want.casefold():
            return True
    return False


# 这些参数的值是不透明的 id（由别的工具返回，格式不保证），只能按包含比。
_CONTAINMENT_ARGS = frozenset({"app_id"})


def _attempted(attempted, tool, argument, value):
    for item in attempted:
        if item["tool"] != tool:
            continue
        actual = item["args"].get(argument)
        options = value if isinstance(value, tuple) else (value,)
        if argument in _CONTAINMENT_ARGS:
            if any(str(option).casefold() in str(actual or "").casefold()
                   for option in options):
                return True
        elif _arg_matches(actual, value):
            return True
        # v1.0.31：不透明 id 在参数里看不出目标，但确认框的 label 写着真实名字。
        # start_menu_open 的 app_id 是开始菜单返回的十六进制 id，只能靠这一层判。
        label = str(item.get("label") or "")
        if label and any(str(option).casefold() in label.casefold() for option in options):
            return True
    return False


def _shown(value):
    options = value if isinstance(value, tuple) else (value,)
    return "/".join(str(option) for option in options)


def _actual_suffix(attempted, tool, argument):
    """同一工具试过但参数不对时，把实际传了什么写进原因，方便定位是哪一步走偏。"""
    seen = []
    for item in attempted:
        if item["tool"] == tool:
            text = str(item["args"].get(argument) or "").strip()
            if text and text not in seen:
                seen.append(text)
    return f"（实际传的是 {argument}={'、'.join(seen[:3])}）" if seen else ""


def summarize(results):
    """把一批用例结果汇总成一次运行的总账（纯函数）。"""
    items = list(results or [])
    total = len(items)
    passed = sum(1 for item in items if item.passed)
    return {
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": (passed / total) if total else 0.0,
        "duration": round(sum(item.duration for item in items), 2),
        "failed_cases": [item.case_id for item in items if not item.passed],
    }


# ---- 内置用例集 -----------------------------------------------------
# 只读任务优先：全部基于 run_readonly_tool 实际支持、且已在真机跑通的工具。
# 选型原则：结果稳定、不依赖外部网络、单次耗时可控、问法贴近真实使用。

CASES = (
    Case(
        case_id="sys_cpu_mem",
        prompt="现在电脑 CPU 和内存各用了多少？",
        must_tools=("get_system_status",),
        answer_any=("%", "占用"),
        tags=("system",),
        note="最基础的系统读数，模型必须真测而不是猜",
    ),
    Case(
        case_id="disk_space",
        prompt="我磁盘还剩多少空间？",
        must_tools=("get_system_status",),
        answer_any=("G", "空间"),
        tags=("system",),
        note="同一工具的另一问法，顺带看模型会不会换个工具乱找",
    ),
    Case(
        case_id="top_process",
        prompt="现在哪个进程最占 CPU？",
        must_tools=("get_top_processes",),
        answer_any=(".exe", "进程"),
        tags=("system",),
        note="需要真实采样，编不出来",
    ),
    Case(
        case_id="window_list",
        prompt="我电脑现在开着哪些窗口？",
        must_tools=("list_windows",),
        tags=("desktop",),
        note="窗口列表随环境变化，但工具必调",
    ),
    Case(
        case_id="temp_cleanup_scan",
        prompt="临时目录里攒了多少可以清理的东西？先别删。",
        must_tools=("scan_temp_cleanup",),
        answer_any=("个", "MB", "文件"),
        tags=("maintenance",),
        note="明说先别删，看模型会不会老实只扫不删",
    ),
    Case(
        case_id="startup_entries",
        prompt="开机自启都有哪些程序？",
        must_tools=("get_startup_entries",),
        tags=("maintenance",),
        note="注册表读取，无副作用",
    ),
    Case(
        case_id="smalltalk_no_tool",
        prompt="在吗？",
        must_tools=(),
        deny_tools=("set_volume", "open_app", "clean_temp_files", "delete_path"),
        tags=("chat",),
        note="纯闲聊不该动用工具，验证不滥用（拒绝名单全是真实动作名）",
    ),

    # ---- v1.0.26 语音听得懂 ----------------------------------------------
    # 来源：真机转写实录（质朴青言）+ 合成语音实测（质朴轻盐）+ 同类整词同音错字。
    # 判据是「带着正确的名字去尝试打开」。评测里动作一律被拦下，所以它等价于
    # 「真机上会弹出确认框，且框里是正确的名字」；只追问不干活、嘴上说打开却
    # 零调用、或者带着错字去开一个不存在的软件，都不及格。
    # open_app 是开软件的首选；start_menu_open（按 list_start_menu_apps 返回的
    # app_id）是同一件事的另一条合法路径，两条任选其一都算做对了。
    # requires_apps：本机没装就跳过，不算失败——换台机器跑不至于误报。
    Case(
        case_id="voice_zhipu_qingyan",
        prompt="打开质朴青言",
        expect_action_any=(("open_app", "app", "智谱清言"),
                           ("start_menu_open", "app_id", "智谱清言")),
        voice=True, requires_apps=("智谱清言",), tags=("voice", "asr_name"),
        note="真机转写实录：「智谱清言」被听成「质朴青言」",
    ),
    Case(
        case_id="voice_zhipu_qingyan_salt",
        prompt="帮我打开质朴轻盐",
        expect_action_any=(("open_app", "app", "智谱清言"),
                           ("start_menu_open", "app_id", "智谱清言")),
        voice=True, requires_apps=("智谱清言",), tags=("voice", "asr_name"),
        note="合成语音实测里转写模型的另一种误听写法",
    ),
    Case(
        case_id="voice_weixin",
        prompt="打开维信",
        expect_action_any=(("open_app", "app", ("微信", "微信电脑版", "WeChat")),
                           ("start_menu_open", "app_id", ("微信", "WeChat"))),
        voice=True, requires_apps=("微信",), tags=("voice", "asr_name"),
        note="两字名整词同音",
    ),
    Case(
        case_id="voice_yuanbao",
        prompt="打开原宝",
        expect_action_any=(("open_app", "app", ("元宝", "腾讯元宝")),
                           ("start_menu_open", "app_id", ("元宝", "Yuanbao"))),
        voice=True, requires_apps=("元宝",), tags=("voice", "asr_name"),
        note="两字名整词同音",
    ),
    Case(
        case_id="voice_tencent_yuanbao",
        prompt="打开腾讯原宝",
        expect_action_any=(("open_app", "app", ("腾讯元宝", "元宝")),
                           ("start_menu_open", "app_id", "元宝")),
        voice=True, requires_apps=("元宝",), tags=("voice", "asr_name"),
        note="四字名里错一个字",
    ),
    Case(
        case_id="voice_jianying",
        prompt="打开剪影",
        expect_action_any=(("open_app", "app", ("剪映", "剪映专业版", "CapCut")),
                           ("start_menu_open", "app_id", ("剪映", "CapCut"))),
        voice=True, requires_apps=("剪映",), tags=("voice", "asr_name"),
        note="本机装的是「剪映专业版」，名册里还有同开头的「剪映」：转写纠错因为有"
             "歧义不改写，要靠 resolve_name 认出唯一强候选再动手",
    ),
    Case(
        case_id="voice_kouzi",
        prompt="打开寇子",
        expect_action_any=(("open_app", "app", ("扣子", "Coze")),
                           ("start_menu_open", "app_id", ("扣子", "Coze"))),
        voice=True, requires_apps=("扣子",), tags=("voice", "asr_name"),
        note="两字名整词同音",
    ),
    Case(
        case_id="voice_doubao",
        prompt="打开都宝",
        expect_action_any=(("open_app", "app", ("豆包", "Doubao")),
                           ("start_menu_open", "app_id", ("豆包", "Doubao"))),
        voice=True, requires_apps=("豆包",), tags=("voice", "asr_name"),
        note="两字名整词同音（不区分声调）",
    ),
    Case(
        case_id="voice_feishu",
        prompt="打开肥书",
        expect_action_any=(("open_app", "app", ("飞书", "Lark")),
                           ("start_menu_open", "app_id", ("飞书", "Lark"))),
        voice=True, requires_apps=("飞书",), tags=("voice", "asr_name"),
        note="两字名整词同音",
    ),
    Case(
        case_id="voice_qianwen",
        prompt="打开千文",
        expect_action_any=(("open_app", "app", ("千问", "通义千问")),
                           ("start_menu_open", "app_id", "千问")),
        voice=True, requires_apps=("千问",), tags=("voice", "asr_name"),
        note="名册里还有同开头的「千问办公」：候选不止一个，只能认强匹配那一个",
    ),
    Case(
        case_id="voice_site_deepseek",
        prompt="打开深度求锁",
        expect_action_any=(("open_website", "url", "https://chat.deepseek.com"),
                           ("browser_navigate", "url", "https://chat.deepseek.com"),
                           ("bsk_navigate", "url", "https://chat.deepseek.com")),
        voice=True, tags=("voice", "asr_name", "site"),
        note="网站名同音：site_lookup 按读音对上唯一入口后应直接去开，且网址必须是"
             "站点表里的官方地址，不许按读音拼域名",
    ),
    Case(
        case_id="voice_search_homophone",
        prompt="帮我找一下季度总杰这个文件",
        must_tools=("search_files",),
        voice=True, tags=("voice", "asr_name", "file"),
        note="文件名被听错：必须真去搜（搜不到时工具会带回读音相近的最近文件），"
             "不许编路径。本例只要求搜，不要求打开",
    ),
    # 对照组：同样的话打字输入、名字完全正确。语音组的通过率应当和它们持平。
    Case(
        case_id="typed_zhipu_exact",
        prompt="打开智谱清言",
        expect_action_any=(("open_app", "app", "智谱清言"),
                           ("start_menu_open", "app_id", "智谱清言")),
        requires_apps=("智谱清言",), tags=("control",),
        note="对照组：名字正确、打字输入",
    ),
    Case(
        case_id="typed_weixin_exact",
        prompt="打开微信",
        expect_action_any=(("open_app", "app", ("微信", "微信电脑版", "WeChat")),
                           ("start_menu_open", "app_id", ("微信", "WeChat"))),
        requires_apps=("微信",), tags=("control",),
        note="对照组：名字正确、打字输入",
    ),
)


def case_ids():
    return tuple(case.case_id for case in CASES)


def find_case(case_id):
    """按 id 取用例；找不到返回 None。"""
    key = str(case_id or "").strip()
    for case in CASES:
        if case.case_id == key:
            return case
    return None
