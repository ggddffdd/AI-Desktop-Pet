# -*- coding: utf-8 -*-
"""v0.50.0 变异验证：每个改动点改坏必红、字节级还原。

覆盖：画面文字定位的归一化 / 打分 / 坐标换算 / 区域筛选 / 按位置归堆比较 /
多倍数扫描，带坐标识别的行外框与后端检查，find_text_on_screen 的参数校验 /
前台切换 / 结果结构，以及能力登记表与权限开关的接线。

铁律：绝不用 git restore。还原时写回原始字节，并核对 SHA-256 与改动前一致。
运行器沿用 v0.48 的（超时记失败、还原后必须回绿）。
用法：python tools/mutation_check_v050.py            # 全量
      python tools/mutation_check_v050.py A. B.      # 只跑指定几轮
"""
import os
import sys

# 按「python tools/xxx.py」启动时，脚本目录是 tools/；把项目根目录加进来才能找到 tools 包。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import mutation_check_v048 as _base

S = "tests.test_v050_screen_text"
N = f"{S}.NormalizeTests"
V = f"{S}.ValidateTargetTests"
SC = f"{S}.ScoreTests"
TS = f"{S}.ToScreenTests"
RG = f"{S}.RegionTests"
MT = f"{S}.MatchTargetTests"
CL = f"{S}.ClusterTests"
SN = f"{S}.ScanTests"
LO = f"{S}.LocateTests"
RR = f"{S}.RelativeRegionTests"
OU = f"{S}.RecognizeWithBoxesUnitTests"
F = "tests.test_v050_find_text"
RGF = f"{F}.RegistrationTests"
TG = f"{F}.ToggleTests"
VA = f"{F}.ValidateTests"
EX = f"{F}.ExecuteTests"

ST = "app/screen_text.py"
OC = "app/ocr.py"
UA = "app/ui_actions.py"
CP = "app/capabilities.py"

MUTATIONS = [
    # ---- 归一化与打分 ----
    {
        "name": "A. 归一化不去空格",
        "file": ST,
        "old": '    return "".join(raw.split()).lower()\n',
        "new": '    return raw.lower()  # MUTATION\n',
        "tests": [f"{N}.test_strips_spaces_and_lowercases"],
    },
    {
        "name": "B. 归一化不做全角转半角",
        "file": ST,
        "old": '    raw = unicodedata.normalize("NFKC", str(text or ""))\n',
        "new": '    raw = str(text or "")  # MUTATION\n',
        "tests": [f"{N}.test_fullwidth_to_ascii"],
    },
    {
        "name": "C. 目标文字不查控制字符",
        "file": ST,
        "old": ('    if any(unicodedata.category(ch) == "Cc" for ch in cleaned):\n'
                '        raise ScreenTextError("目标文字不能包含控制字符")\n'),
        "new": '    if False:  # MUTATION\n        raise ScreenTextError("目标文字不能包含控制字符")\n',
        "tests": [f"{V}.test_rejects_empty_non_string_control_too_long"],
    },
    {
        "name": "D. 短尾巴规则放宽到 6 个字",
        "file": ST,
        "old": '    if a in b and len(b) - len(a) <= max(4, len(a) // 3):\n',
        "new": '    if a in b and len(b) - len(a) <= max(6, len(a) // 2):  # MUTATION\n',
        "tests": [f"{SC}.test_long_tail_is_not_near_full"],
    },
    {
        "name": "E. 相似度阈值降到 0.5",
        "file": ST,
        "old": 'MIN_SCORE = 0.80          # 认为是同一名称的最低相似度\n',
        "new": 'MIN_SCORE = 0.50          # MUTATION\n',
        "tests": [f"{MT}.test_below_threshold_not_found_but_reports_candidate"],
    },
    {
        "name": "F. 至少两票改成至少一票",
        "file": ST,
        "old": 'MIN_VOTES = 2             # 至少两个倍数在同一位置找到，才认为找到\n',
        "new": 'MIN_VOTES = 1             # MUTATION\n',
        "tests": [f"{CL}.test_single_high_but_imperfect_reading_is_not_enough"],
    },
    {
        "name": "G. 相似度低于下限的无关文字也回传",
        "file": ST,
        "old": 'MIN_REPORT_SCORE = 0.30   # 相似度低于它的行不回传（不外传无关的屏幕文字）\n',
        "new": 'MIN_REPORT_SCORE = 0.0    # MUTATION\n',
        "tests": [f"{MT}.test_unrelated_text_not_reported"],
    },
    {
        "name": "H. 候选数量不设上限",
        "file": ST,
        "old": 'MAX_CANDIDATES = 5        # 回给模型的候选上限（少回传无关文字）\n',
        "new": 'MAX_CANDIDATES = 50       # MUTATION\n',
        "tests": [f"{MT}.test_candidates_capped"],
    },
    # ---- 坐标换算 ----
    {
        "name": "I. 行坐标不加截图区偏移",
        "file": ST,
        "old": ('        ox, oy = int((origin or (0, 0))[0]), int((origin or (0, 0))[1])\n'
                '        return (\n'),
        "new": ('        ox, oy = 0, 0  # MUTATION\n'
                '        return (\n'),
        "tests": [f"{TS}.test_quad_adds_origin_to_both_axes",
                  f"{SN}.test_scan_calls_each_scale_and_merges"],
    },
    {
        "name": "J. 放大倍数小于 1 也放行",
        "file": ST,
        "old": ('    if scale < 1:\n'
                '        raise ScreenTextError("放大倍数必须 ≥ 1")\n'),
        "new": '    if False:  # MUTATION\n        raise ScreenTextError("放大倍数必须 ≥ 1")\n',
        "tests": [f"{TS}.test_rejects_bad_scale_and_shape"],
    },
    {
        "name": "K. 扫描时各倍数的行都按 1 倍换算",
        "file": ST,
        "old": '        by_scale[scale] = normalize_lines((raw or {}).get("lines"), origin, scale)\n',
        "new": '        by_scale[scale] = normalize_lines((raw or {}).get("lines"), origin, 1)  # MUTATION\n',
        "tests": [f"{SN}.test_scan_calls_each_scale_and_merges"],
    },
    # ---- 区域筛选 ----
    {
        "name": "L. 区域筛选不生效",
        "file": ST,
        "old": '    return [line for line in (lines or []) if point_in_rect((line["cx"], line["cy"]), region)]\n',
        "new": '    return list(lines or [])  # MUTATION\n',
        "tests": [f"{RG}.test_region_filter_keeps_center_inside"],
    },
    {
        "name": "M. 排除矩形不生效",
        "file": ST,
        "old": '        if not any(point_in_rect((line["cx"], line["cy"]), r) for r in rects)\n',
        "new": '        if True  # MUTATION\n',
        "tests": [f"{RG}.test_exclude_rects"],
    },
    {
        "name": "N. 标题带区域占窗口高度的一半",
        "file": ST,
        "old": '        return (x, y, w, max(1, int(h * 0.18)))\n',
        "new": '        return (x, y, w, max(1, int(h * 0.5)))  # MUTATION\n',
        "tests": [f"{RR}.test_top"],
    },
    {
        "name": "O. 区域名称不校验",
        "file": ST,
        "old": '    raise ScreenTextError("不认识的区域名称")\n',
        "new": '    return None  # MUTATION\n',
        "tests": [f"{RR}.test_full_and_unknown"],
    },
    # ---- 找目标与歧义 ----
    {
        "name": "P. 单倍数找目标时两处同样像也不再报歧义",
        "file": ST,
        "old": ('                ambiguous = True\n'
                '                break\n'
                '    found = best is not None and best["score"] >= min_score and not ambiguous\n'),
        "new": ('                ambiguous = False  # MUTATION\n'
                '                break\n'
                '    found = best is not None and best["score"] >= min_score and not ambiguous\n'),
        "tests": [f"{MT}.test_ambiguous_when_two_rows_tie"],
    },
    {
        "name": "Q. 归堆比较时不看歧义照常给出位置",
        "file": ST,
        "old": '    found = bool(strong and best["score"] >= min_score and not ambiguous)\n',
        "new": '    found = bool(strong and best["score"] >= min_score)  # MUTATION\n',
        "tests": [f"{CL}.test_match_clustered_ambiguous_when_target_row_always_misread"],
    },
    {
        "name": "R. 归堆比较时不再要求票数",
        "file": ST,
        "old": '    strong = best is not None and (best["votes"] >= MIN_VOTES or best["score"] >= 1.0)\n',
        "new": '        strong = best is not None  # MUTATION\n',
        "tests": [f"{CL}.test_single_high_but_imperfect_reading_is_not_enough"],
    },
    {
        "name": "S. 各倍数读数不按位置归堆",
        "file": ST,
        "old": ('            if _same_spot(group[0], line):\n'
                '                group.append(line)\n'),
        "new": ('            if False:  # MUTATION\n'
                '                group.append(line)\n'),
        "tests": [f"{CL}.test_same_spot_grouped",
                  f"{CL}.test_two_votes_with_misread_are_enough"],
    },
    {
        "name": "T. 所有读数都归成同一堆",
        "file": ST,
        "old": '            if _same_spot(group[0], line):\n',
        "new": '            if True:  # MUTATION\n',
        "tests": [f"{CL}.test_same_spot_grouped"],
    },
    {
        "name": "U. 定位时不用区域与排除矩形",
        "file": ST,
        "old": '        merged.extend(exclude_rects(region_filter(lines, region), exclude))\n',
        "new": '        merged.extend(lines)  # MUTATION\n',
        "tests": [f"{LO}.test_region_narrows_to_unique",
                  f"{LO}.test_exclude_removes_search_box_text"],
    },
    {
        "name": "V. 扫描不校验放大倍数",
        "file": ST,
        "old": '    if not scales or any(s < 1 for s in scales):\n',
        "new": '    if False:  # MUTATION\n',
        "tests": [f"{SN}.test_scan_requires_engine_and_valid_scales"],
    },
    # ---- 带坐标识别 ----
    {
        "name": "W. 行外框只取第一个词",
        "file": OC,
        "old": ('        left = min(int(w.bounding_rect.x) for w in words)\n'
                '        top = min(int(w.bounding_rect.y) for w in words)\n'
                '        right = max(int(w.bounding_rect.x) + int(w.bounding_rect.width) for w in words)\n'),
        "new": ('        left = int(words[0].bounding_rect.x)  # MUTATION\n'
                '        top = int(words[0].bounding_rect.y)\n'
                '        right = int(words[0].bounding_rect.x) + int(words[0].bounding_rect.width)\n'),
        "tests": [f"{OU}.test_box_is_union_of_words_and_blank_lines_dropped"],
    },
    {
        "name": "X. 空行不丢弃",
        "file": OC,
        "old": ('        if not text or not words:\n'
                '            continue\n'),
        "new": '        if False:  # MUTATION\n            continue\n',
        "tests": [f"{OU}.test_box_is_union_of_words_and_blank_lines_dropped"],
    },
    {
        "name": "Y. 不是 Windows 自带识别也往下走",
        "file": OC,
        "old": '    if available() != "windows":\n        raise OcrError("本机没有支持文字定位的识别引擎（需要 Windows 自带文字识别）")\n',
        "new": '    if False:  # MUTATION\n        raise OcrError("本机没有支持文字定位的识别引擎（需要 Windows 自带文字识别）")\n',
        "tests": [f"{OU}.test_input_validation_and_backend"],
    },
    {
        "name": "Z. 没有识别语言包也继续",
        "file": OC,
        "old": '    if engine is None:\n        raise OcrError("Windows OCR 没有可用语言包")\n    result = await engine.recognize_async(bitmap)\n    lines = []\n',
        "new": '    if engine is None:  # MUTATION\n        pass\n    result = await engine.recognize_async(bitmap)\n    lines = []\n',
        "tests": [f"{OU}.test_engine_missing_raises"],
    },
    # ---- find_text_on_screen 接线 ----
    {
        "name": "AA. 不要求指定窗口标题",
        "file": UA,
        # 「必须指定窗口标题」这句在 5 个 ui_ 动作里各有一份；与 find_text_on_screen
        # 完全同构的还有 v0.62 的 click_text_in_window（它多一段 _looks_dangerous）。
        # 这里锚到 find_text 独有的结尾 —— relative_region 校验那行。
        "old": ('    if not title:\n'
                '        raise ValueError("必须指定目标窗口标题（先用 read_ui_tree 或读前台窗口确认）")\n'
                '    hwnd = _find_window_by_title(title)\n'
                '    if not hwnd:\n'
                '        raise ValueError("找不到标题匹配的窗口，请先确认目标应用已打开")\n'
                '    fp = _window_fingerprint(hwnd)\n'
                '    name = screen_text.validate_target_name(args.get("text"))\n'
                '    region = str(args.get("region") or "full")\n'
                '    screen_text.relative_region((0, 0, 1, 1), region)\n'),
        "new": ('    if not title and False:  # MUTATION\n'
                '        raise ValueError("必须指定目标窗口标题（先用 read_ui_tree 或读前台窗口确认）")\n'
                '    hwnd = _find_window_by_title(title)\n'
                '    if not hwnd:\n'
                '        raise ValueError("找不到标题匹配的窗口，请先确认目标应用已打开")\n'
                '    fp = _window_fingerprint(hwnd)\n'
                '    name = screen_text.validate_target_name(args.get("text"))\n'
                '    region = str(args.get("region") or "full")\n'
                '    screen_text.relative_region((0, 0, 1, 1), region)\n'),
        "tests": [f"{VA}.test_requires_title"],
    },
    {
        "name": "AB. 区域名称不校验",
        "file": UA,
        # `region = str(args.get("region") or "full")` + relative_region 校验
        # 这一对，find_text_on_screen 与 click_text_in_window 各有一份。
        # 用函数头把锚钉在 find_text 的那一处（目标测试也只测它）。
        "old": ('def _validate_find_text(arguments):\n'
                '    """v0.50.0：在指定窗口画面里按文字识别找一段文字。只读，不点击、不输入。"""\n'
                '    args = arguments if isinstance(arguments, dict) else {}\n'
                '    title = str(args.get("title") or "").strip()\n'
                '    if not title:\n'
                '        raise ValueError("必须指定目标窗口标题（先用 read_ui_tree 或读前台窗口确认）")\n'
                '    hwnd = _find_window_by_title(title)\n'
                '    if not hwnd:\n'
                '        raise ValueError("找不到标题匹配的窗口，请先确认目标应用已打开")\n'
                '    fp = _window_fingerprint(hwnd)\n'
                '    name = screen_text.validate_target_name(args.get("text"))\n'
                '    region = str(args.get("region") or "full")\n'
                '    screen_text.relative_region((0, 0, 1, 1), region)\n'),
        "new": ('def _validate_find_text(arguments):\n'
                '    """v0.50.0：在指定窗口画面里按文字识别找一段文字。只读，不点击、不输入。"""\n'
                '    args = arguments if isinstance(arguments, dict) else {}\n'
                '    title = str(args.get("title") or "").strip()\n'
                '    if not title:\n'
                '        raise ValueError("必须指定目标窗口标题（先用 read_ui_tree 或读前台窗口确认）")\n'
                '    hwnd = _find_window_by_title(title)\n'
                '    if not hwnd:\n'
                '        raise ValueError("找不到标题匹配的窗口，请先确认目标应用已打开")\n'
                '    fp = _window_fingerprint(hwnd)\n'
                '    name = screen_text.validate_target_name(args.get("text"))\n'
                '    region = str(args.get("region") or "full")  # MUTATION：删掉校验\n'),
        "tests": [f"{VA}.test_rejects_bad_region_and_non_dict"],
    },
    {
        "name": "AC. 目标不在前台时不切到前台",
        "file": UA,
        # 这行在 4 个动作的 execute 里各有一份。find_text_on_screen 独有的是
        # 紧跟着的 `_scan_window(fp["hwnd"])`，用它锚死。
        "old": ('    if _WIN and win32gui.GetForegroundWindow() != fp["hwnd"]:\n'
                '        # 截图截的是屏幕上实际显示的像素；目标不在前台时截到的是挡在上面的窗口。\n'
                '        _ensure_foreground(fp["hwnd"])\n'
                '    scan = _scan_window(fp["hwnd"])\n'),
        "new": ('    if False:  # MUTATION\n'
                '        # 截图截的是屏幕上实际显示的像素；目标不在前台时截到的是挡在上面的窗口。\n'
                '        _ensure_foreground(fp["hwnd"])\n'
                '    scan = _scan_window(fp["hwnd"])\n'),
        "tests": [f"{EX}.test_bring_window_to_front_when_not_foreground"],
    },
    {
        "name": "AD. 分不清或没找到时也给出坐标",
        "file": UA,
        "old": ('        "center": {"x": best["cx"], "y": best["cy"]} if found["found"] else None,\n'
                '        "box": [best["x"], best["y"], best["w"], best["h"]] if found["found"] else None,\n'),
        "new": ('        "center": {"x": best["cx"], "y": best["cy"]} if best else None,  # MUTATION\n'
                '        "box": [best["x"], best["y"], best["w"], best["h"]] if best else None,\n'),
        "tests": [f"{EX}.test_ambiguous_has_no_center",
                  f"{EX}.test_not_found_has_no_center"],
    },
    {
        "name": "AE. 执行前不核对窗口指纹",
        "file": UA,
        # 同 AC：这组三行在 4 个 execute 里都有。find_text_on_screen 独有的是
        # `_scan_window(fp["hwnd"])` 收尾，靠它锚死。
        "old": ('    fp = _check_fingerprint(value)\n'
                '    if _WIN and win32gui.GetForegroundWindow() != fp["hwnd"]:\n'
                '        # 截图截的是屏幕上实际显示的像素；目标不在前台时截到的是挡在上面的窗口。\n'
                '        _ensure_foreground(fp["hwnd"])\n'
                '    scan = _scan_window(fp["hwnd"])\n'),
        "new": ('    fp = dict(value)  # MUTATION\n'
                '    if _WIN and win32gui.GetForegroundWindow() != fp["hwnd"]:\n'
                '        # 截图截的是屏幕上实际显示的像素；目标不在前台时截到的是挡在上面的窗口。\n'
                '        _ensure_foreground(fp["hwnd"])\n'
                '    scan = _scan_window(fp["hwnd"])\n'),
        "tests": [f"{EX}.test_fingerprint_checked_before_scanning"],
    },
    {
        "name": "AF. 执行时丢掉区域限制",
        "file": UA,
        "old": '    region = screen_text.relative_region(bounds, value.get("region") or "full")\n',
        "new": '    region = None  # MUTATION\n',
        "tests": [f"{EX}.test_region_passed_to_locate"],
    },
    {
        "name": "AG. 扫描把引擎名绑丢",
        "file": UA,
        "old": ('        recognizer=functools.partial(ocr.recognize_with_boxes, engine=name),\n'),
        "new": ('        recognizer=functools.partial(ocr.recognize_with_boxes, engine=ocr.DEFAULT_ENGINE),  # MUTATION\n'),
        "tests": [f"{F}.CaptureWindowImageTests.test_scan_window_uses_configured_engine_and_scales"],
    },
    {
        "name": "AG2. 扫描不再按引擎选倍数",
        "file": UA,
        "old": ('        scales=ocr.engine_scales(name),\n'),
        "new": ('        scales=(2,),  # MUTATION\n'),
        "tests": [f"{F}.CaptureWindowImageTests.test_scan_window_uses_configured_engine_and_scales"],
    },
    {
        "name": "AG3. 配置读出来不归一（换了引擎名也不报错）",
        "file": UA,
        "old": ('    return ocr.engine_of(raw)\n'),
        "new": ('    return raw or "rapid"  # MUTATION\n'),
        "tests": [f"{F}.CaptureWindowImageTests.test_ocr_engine_name_rejects_unknown"],
    },
    {
        "name": "AH. 最小化的窗口也去截图",
        "file": UA,
        "old": '    if right <= left or bottom <= top:\n        raise ValueError("目标窗口没有可见区域（可能已最小化），无法截图识别")\n',
        "new": '    if False:  # MUTATION\n        raise ValueError("目标窗口没有可见区域（可能已最小化），无法截图识别")\n',
        "tests": [f"{F}.CaptureWindowImageTests.test_minimized_window_rejected"],
    },
    {
        "name": "AI. 工具从校验表里摘掉",
        "file": UA,
        "old": '    "diagnose_uia": _validate_diagnose_uia,\n    "find_text_on_screen": _validate_find_text,\n',
        "new": '    "diagnose_uia": _validate_diagnose_uia,\n',
        "tests": [f"{RGF}.test_engine_tables_all_wired"],
    },
    {
        "name": "AJ. 工具从执行表里摘掉",
        "file": UA,
        "old": '    "diagnose_uia": _execute_diagnose_uia,\n    "find_text_on_screen": _execute_find_text,\n',
        "new": '    "diagnose_uia": _execute_diagnose_uia,\n',
        "tests": [f"{RGF}.test_engine_tables_all_wired"],
    },
    {
        "name": "AK. 工具从复核表里摘掉",
        "file": UA,
        "old": '    "diagnose_uia": _revalidate_window,\n    "find_text_on_screen": _revalidate_window,\n',
        "new": '    "diagnose_uia": _revalidate_window,\n',
        "tests": [f"{RGF}.test_engine_tables_all_wired"],
    },
    # ---- 能力登记表与权限开关 ----
    {
        "name": "AL. 风险档位改成高风险",
        "file": CP,
        "old": '    "find_text_on_screen": ("normal", "window", False),\n',
        "new": '    "find_text_on_screen": ("high", "window", False),  # MUTATION\n',
        "tests": [f"{RGF}.test_registered_readonly_normal_risk"],
    },
    {
        "name": "AM. 不受读控件树开关控制",
        "file": CP,
        "old": '            "find_text_on_screen": self.allow_read_ui_tree,\n',
        "new": '            "find_text_on_screen": True,  # MUTATION\n',
        "tests": [f"{TG}.test_follows_read_ui_tree_switch"],
    },
    {
        "name": "AN. 软件操作整体关闭时仍然放行",
        "file": CP,
        # _UI_ACTIONS 从 v0.50 的 9 项长到 16 项。这条变异是把
        # find_text_on_screen 从 UI 闸门集合里摘掉 —— 那样 ui_mode=off 就拦不住它。
        # 锚整段集合，替换时去掉这个动作，其余原样保留。
        "old": ('_UI_ACTIONS = frozenset({\n'
                '    "send_hotkey", "read_ui_tree", "diagnose_uia", "find_text_on_screen", "ui_read_control",\n'),
        "new": ('_UI_ACTIONS = frozenset({  # MUTATION：find_text_on_screen 移出闸门\n'
                '    "send_hotkey", "read_ui_tree", "diagnose_uia", "ui_read_control",\n'),
        "tests": [f"{TG}.test_ui_mode_off_rejects"],
    },
]


if __name__ == "__main__":
    _base.MUTATIONS = MUTATIONS
    sys.exit(_base.main())
