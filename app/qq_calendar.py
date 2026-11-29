"""QQ 邮箱日历集成（v0.74.0）：CalDAV（RFC4791），通过第三方 caldav 库。

认证复用 qq_mail.py 的授权码存储（腾讯官方说明：同一个授权码对
IMAP/SMTP/CalDAV 通用），不新增一套凭据配置。

**这是本项目第一次引入非标准库的第三方依赖**（caldav 库，新增到
requirements.txt）。CalDAV 本身是 WebDAV + XML + iCalendar 的组合协议，
没有 Python 标准库支持；caldav 库是维护活跃、实现了 RFC4791 标准的成熟库，
官方示例本身就以 QQ 邮箱 dav.qq.com 作连接示例，自己手写协议细节的风险
明显更高，所以选择引入依赖而不是重新发明。

服务器地址：QQ 邮箱 CalDAV 的「日历主页」挂在 /calendar/<邮箱> 这一层，**不是根路径**。
真机踩坑（v0.74.1 修复）：根路径 https://dav.qq.com/ 返回 **404**，caldav 库 principal()
从根路径探测 current-user-principal 直接抛 NotFoundError，导致「连日历列表都读不到」。
按社区实测（2026-09-13，微信公众号叁笙早安「Mac 安卓日历同步」+ 本机 WebFetch 复核）：
    /                 -> 404
    /.well-known/caldav -> 跳转 /calendar/
    /calendar/        -> 401（要求授权码登录）
    /calendar/<邮箱>   -> 日历主页（principal 层），CalDAV 服务本身是活着的
所以连接 URL 必须带上邮箱地址：https://dav.qq.com/calendar/<邮箱>（结尾不加斜杠）。

只读/写入的权限设计（与 qq_mail.py 保持一致的思路）：
    list_calendars/list_events 只读，走 ai_client.run_readonly_tool 分发。
    create_event 有真实副作用，走 capabilities 四件套，高风险、需要逐项确认。

关于「默认聚合日历只读」这件事（已用真实开源项目的踩坑记录佐证，QQ 邮箱的
默认聚合日历在服务端层面就是只读的，不是客户端权限问题）：本模块**不做
任何预先的权限探测**——caldav 库本身也没有 WebDAV ACL 支持，没有现成的
「问一下这个日历能不能写」的调用。设计选择是直接尝试写入，服务器拒绝就
如实把原始错误转述给用户，并提示去 QQ 邮箱网页版手动建一个独立的可写日历
分类——不代替用户创建日历，不猜测、不重试其他日历。

已知的真机不确定性（写在这里是诚实而非偷懒）：caldav 库在「写入被拒绝」时
具体抛出的异常类型，调研阶段没能从公开资料和库源码里确认（文档站点对外部
抓取不友好，云端沙箱也无法安装这个库来直接验证）。本模块采用保守策略——
捕获所有异常的通用基类，再检查异常文本里是否包含「403」「Forbidden」这类
特征来判断是否为权限拒绝；这个判断逻辑的准确性需要真机连接 QQ 邮箱 CalDAV
服务器之后才能真正验证，不能假装已经锁定。
"""
import datetime

_PROVIDER_LABEL = "QQ 邮箱日历"
_CALDAV_BASE = "https://dav.qq.com/calendar/"
# 真正的日历集（列出全部日历分类的地方）在 /calendar/，不是 /calendar/<邮箱>。
# 本机诊断（v0.74.2）：/calendar/<邮箱> 的 PROPFIND depth=1 返回 0 个结果（那是
# principal 层，QQ 不在那层暴露 calendar-home-set）；/calendar/ 返回 8 个结果，
# 其中 5 个是 caldav:calendar（日历/好友生日/Tasks/自建分类/principal 自身）。
# caldav 库 client.get_calendars() 从 principal.url 重新探测 calendar-home-set，
# QQ 不返回该属性导致回退到 /calendar/<邮箱> 而永远读到空——必须直接用
# CalendarSet(url=/calendar/)，不能走 principal.get_calendars()。
_CALENDAR_SET_URL = "https://dav.qq.com/calendar/"
_CONNECT_TIMEOUT = 15.0
MAX_DAYS_AHEAD = 60
MAX_EVENTS = 50
MAX_SUMMARY_CHARS = 200
MAX_DESCRIPTION_CHARS = 2000


class QQCalendarError(RuntimeError):
    """CalDAV 连接/认证/操作失败，统一用这个类型，便于上层识别。"""


class QQCalendarReadOnlyError(QQCalendarError):
    """明确识别为「目标日历不可写」这一类失败，和其他失败分开，便于上层给出
    「去网页端新建可写日历」这条具体建议，而不是一句笼统的失败提示。"""


def is_configured():
    from . import qq_mail

    address, code = qq_mail.credentials_for_caldav()
    return bool(address and code)


def _client():
    """建立 CalDAV 连接。caldav 库未安装时给出清晰的安装提示而不是裸 ImportError。"""
    from . import qq_mail

    try:
        import caldav
    except ImportError as exc:
        raise QQCalendarError(
            "日历功能需要安装 caldav 库（pip install caldav），还没装的话先装一下。"
        ) from exc

    address, code = qq_mail.credentials_for_caldav()
    if not address:
        raise QQCalendarError("还没配置 QQ 邮箱；日历功能和邮箱用同一套地址 + 授权码。")
    # QQ 邮箱 CalDAV 日历主页在 /calendar/<邮箱>（根路径 404，见模块说明）。
    # 邮箱里的 @ 保持原样（社区实测 Mac 端直接填 @ 成功；企业微信才需 %40）。
    url = _CALDAV_BASE + address
    try:
        client = caldav.DAVClient(url=url, username=address, password=code, timeout=_CONNECT_TIMEOUT)
        return client
    except Exception as exc:  # noqa: BLE001 — 连接期异常来源未定，保守全捕获，如实转述
        raise QQCalendarError(f"连接 QQ 邮箱日历服务器失败：{exc}") from exc


def _is_permission_error(exc):
    """保守的权限错误识别——caldav 库的异常类型未经真机验证确认，不敢精确断言，
    靠异常文本里的状态码/关键词特征判断，宁可漏判也不敢编一个不存在的异常类名。
    """
    text = str(exc)
    return "403" in text or "Forbidden" in text or "forbidden" in text


def _fix_mojibake(text):
    """修复 QQ 邮箱 CalDAV 返回的日历名乱码（v0.74.2 真机诊断）。

    QQ 服务器把 UTF-8 中文按 GBK 解释返回，displayname 里的中文名会变成
    '宸ヤ綔' 这类乱码。修复方式：乱码字符串按 GBK 编码、再按 UTF-8 解码
    （'宸ヤ綔'.encode('gbk').decode('utf-8') == '工作'，本机已实证）。
    若文本不含中文、或不是这种双重编码的产物（例如正常中文 / 纯英文名字），
    encode 或 decode 会抛 UnicodeError，此时原样保留——不猜、不乱改。
    """
    if not text:
        return text
    try:
        return text.encode("gbk").decode("utf-8")
    except UnicodeError:
        return text


def _display_name(cal):
    """日历显示名，统一走 mojibake 修复；空名给占位符「(未命名)」。"""
    return _fix_mojibake(cal.get_display_name() or "") or "(未命名)"


def _get_calendars(client):
    """列出账号下所有日历。

    必须用 CalendarSet(url=_CALENDAR_SET_URL)，不能走
    client.get_calendars(principal)——caldav 库会从 principal.url 重新探测
    calendar-home-set，QQ 不返回该属性，导致回退到 /calendar/<邮箱> 而永远
    读到空（v0.74.2 真机诊断，见模块说明）。
    """
    import caldav

    return caldav.CalendarSet(client, url=_CALENDAR_SET_URL).get_calendars()


def list_calendars():
    """只读：列出账号下所有日历的名字（不含默认聚合日历是否可写的判定——
    这件事只有真正尝试写入才能知道，见模块说明）。"""
    client = _client()
    try:
        calendars = _get_calendars(client)
    except Exception as exc:  # noqa: BLE001
        raise QQCalendarError(f"读取日历列表失败：{exc}") from exc
    return [
        {"name": _display_name(cal), "url": str(cal.url)}
        for cal in calendars
    ]


def _find_calendar(calendars_obj, name):
    for cal in calendars_obj:
        if _display_name(cal) == name:
            return cal
    return None


def list_events(days_ahead=7, calendar_name=None):
    """只读：列出未来 N 天的日程。calendar_name 为空则查所有日历合并结果；
    指定则只查那一个（名字要和 list_calendars 返回的 name 完全一致）。
    """
    days_ahead = max(1, min(MAX_DAYS_AHEAD, int(days_ahead or 7)))
    client = _client()
    try:
        calendars = _get_calendars(client)
    except Exception as exc:  # noqa: BLE001
        raise QQCalendarError(f"读取日历列表失败：{exc}") from exc

    if calendar_name:
        target = _find_calendar(calendars, calendar_name)
        if target is None:
            raise ValueError(f"没找到名为「{calendar_name}」的日历，先用 list_calendars 核对真实名字")
        calendars = [target]

    start = datetime.datetime.now()
    end = start + datetime.timedelta(days=days_ahead)
    results = []
    for cal in calendars:
        try:
            events = cal.search(start=start, end=end, event=True, expand=True)
        except Exception as exc:  # noqa: BLE001
            # 单个日历查询失败不影响其他日历，如实记录但不中断整体结果。
            results.append({
                "calendar": _display_name(cal),
                "error": f"查询失败：{exc}",
            })
            continue
        for event in events:
            try:
                for component in event.icalendar_instance.walk():
                    if component.name != "VEVENT":
                        continue
                    # v0.75.0：带上 url，供 delete_calendar_event 精确定位。
                    results.append(_format_event(component, _display_name(cal), _event_url(event)))
            except Exception as exc:  # noqa: BLE001
                results.append({
                    "calendar": _display_name(cal),
                    "error": f"解析一个事件失败：{exc}",
                })
        if len(results) >= MAX_EVENTS:
            break
    return results[:MAX_EVENTS]


def _to_local_iso(value):
    """把事件时间转成本地时间（不带时区后缀）。

    真机踩坑（v0.74.3）：QQ 邮箱 CalDAV 返回的 VEVENT 时间是 UTC
    （2026-11-30T08:00:00+00:00）。直接 isoformat() 交给模型，模型会当
    成本地时间念给用户——本地 16:00 被说成 08:00，差 8 小时。
    纯日期（如好友生日 2026-12-01）没有时区信息，原样返回。
    写入侧不受影响：create_event 收本地 naive 时间，caldav 正确带上时区。
    """
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        if value.tzinfo is not None:
            value = value.astimezone().replace(tzinfo=None)
        return value.isoformat()
    return str(value)


def _format_event(component, calendar_name, event_url=None):
    summary = str(component.get("summary") or "(无标题)")[:MAX_SUMMARY_CHARS]
    description = str(component.get("description") or "")[:MAX_DESCRIPTION_CHARS]
    start_dt = getattr(component, "start", None)
    end_dt = getattr(component, "end", None)
    result = {
        "calendar": calendar_name,
        "summary": summary,
        "description": description,
        "start": _to_local_iso(start_dt),
        "end": _to_local_iso(end_dt),
    }
    if event_url:
        result["url"] = str(event_url)
    return result


def _event_url(event):
    """取事件的 CalDAV 资源 URL（删除时按它精确定位）。取不到给空串，
    不猜、不编——URL 是删除的唯一可靠标识。"""
    try:
        url = getattr(event, "url", None)
    except Exception:  # noqa: BLE001
        url = None
    return str(url) if url else ""


def _to_local_naive(value):
    """把带时区的时间转成本地 naive datetime（用于幂等比较）。"""
    if isinstance(value, datetime.datetime) and value.tzinfo is not None:
        return value.astimezone().replace(tzinfo=None)
    return value


def _find_existing(cal, summary, start, end):
    """幂等检查：目标日历里是否已有「同标题 + 同时段」的事件（v0.75.0）。

    真机踩坑（2026-11-29）：诊断时用真机凭据跑过一次 create_event 验证写入侧，
    大哥又在真机里建了一次同标题同时段 → 服务器上出现两条完全重合的日程。
    这里在写入前先查一次，命中就如实报「已存在」而不重复写。时间比较全部转
    成本地 naive 再比对（写入传的是本地 naive，读回的是 UTC aware）。
    """
    try:
        events = cal.search(
            start=start - datetime.timedelta(minutes=1),
            end=end + datetime.timedelta(minutes=1),
            event=True, expand=True,
        )
    except Exception:  # noqa: BLE001 — 查不到就放行写入，不因查询失败而误拦
        return None
    for event in events:
        try:
            for component in event.icalendar_instance.walk():
                if component.name != "VEVENT":
                    continue
                if str(component.get("summary") or "") != summary:
                    continue
                if _to_local_naive(getattr(component, "start", None)) == start \
                        and _to_local_naive(getattr(component, "end", None)) == end:
                    return _format_event(component, "(幂等命中)", _event_url(event))
        except Exception:  # noqa: BLE001
            continue
    return None


def create_event(calendar_name, summary, start, end, description=""):
    """往指定日历写入一个新日程。不做权限预探测——直接尝试，失败就如实转述。

    calendar_name 必须是 list_calendars 返回过的真实名字，不接受空值/猜测：
    账号下可能有多个日历（默认只读聚合日历 + 用户自建的可写日历），不盲目
    选第一个，调用方必须明确说清楚写到哪一个。
    """
    if not calendar_name or not str(calendar_name).strip():
        raise ValueError("必须指定日历名字（先用 list_calendars 看一下有哪些日历）")
    summary = str(summary or "").strip()[:MAX_SUMMARY_CHARS]
    if not summary:
        raise ValueError("日程标题不能为空")
    if not isinstance(start, datetime.datetime) or not isinstance(end, datetime.datetime):
        raise ValueError("start/end 必须是 datetime 对象")
    # v0.77.0：统一时区——模型可能传带偏移的 ISO 串（+08:00/Z）而另一端 naive。
    # 混用会让 end<=start 抛未捕获 TypeError；aware 与 naive 比较也恒 False，
    # 使 _find_existing 的幂等判断失效。入口全部归一为本地 naive，一次修覆盖
    # 所有调用方（包括幂等比较和写入）。
    start = _to_local_naive(start)
    end = _to_local_naive(end)
    if end <= start:
        raise ValueError("结束时间必须晚于开始时间")
    description = str(description or "").strip()[:MAX_DESCRIPTION_CHARS]

    client = _client()
    try:
        calendars = _get_calendars(client)
    except Exception as exc:  # noqa: BLE001
        raise QQCalendarError(f"读取日历列表失败：{exc}") from exc

    target = _find_calendar(calendars, calendar_name)
    if target is None:
        raise ValueError(f"没找到名为「{calendar_name}」的日历，先用 list_calendars 核对真实名字")

    # v0.75.0 幂等：写入前先查「同标题 + 同时段」是否已存在，命中就不重复写。
    duplicate = _find_existing(target, summary, start, end)
    if duplicate is not None:
        return {
            "calendar": calendar_name,
            "summary": summary,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "url": duplicate.get("url", ""),
            "duplicate": True,
        }

    kwargs = {"dtstart": start, "dtend": end, "summary": summary}
    if description:
        kwargs["description"] = description
    try:
        event = target.add_event(**kwargs)
    except Exception as exc:  # noqa: BLE001
        if _is_permission_error(exc):
            raise QQCalendarReadOnlyError(
                f"日历「{calendar_name}」不可写入（{exc}）。QQ 邮箱的默认聚合日历是只读的，"
                f"要新建日程得先去 QQ 邮箱网页版自己建一个独立的可写日历分类，我不能代替做这一步。"
            ) from exc
        raise QQCalendarError(f"新建日程失败：{exc}") from exc
    return {
        "calendar": calendar_name,
        "summary": summary,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "url": str(getattr(event, "url", "")),
        "duplicate": False,
    }


def delete_event(calendar_name, event_url):
    """删除指定日历里的一个日程（CalDAV DELETE，真实副作用不可撤销）。

    event_url 必须是 list_calendar_events 返回过的 url（精确到唯一资源），
    不接受空值/猜测——URL 是删除的唯一可靠标识，按标题+时间匹配可能命中多条
    重复日程，反而删错。找不到该 URL 就如实报错，不猜、不重试别的日历。
    """
    if not calendar_name or not str(calendar_name).strip():
        raise ValueError("必须指定日历名字（先用 list_calendars 看一下有哪些日历）")
    event_url = str(event_url or "").strip()
    if not event_url:
        raise ValueError("必须指定要删除的日程 url（来自 list_calendar_events 的结果）")

    client = _client()
    try:
        calendars = _get_calendars(client)
    except Exception as exc:  # noqa: BLE001
        raise QQCalendarError(f"读取日历列表失败：{exc}") from exc

    target = _find_calendar(calendars, calendar_name)
    if target is None:
        raise ValueError(f"没找到名为「{calendar_name}」的日历，先用 list_calendars 核对真实名字")

    try:
        # 真机踩坑（v0.75.0）：expand=True 必须带 start/end，否则 caldav 直接抛
        # "can't expand without a date range"。按 url 精确删除不需要展开——返回
        # 真实资源对象（每个自带 .url），删的是「资源」而不是「实例」，语义正确。
        events = target.search(event=True)
    except Exception as exc:  # noqa: BLE001
        raise QQCalendarError(f"查询日历「{calendar_name}」的日程失败：{exc}") from exc

    matched = None
    for event in events:
        if _event_url(event) == event_url:
            matched = event
            break
    if matched is None:
        raise ValueError(
            f"日历「{calendar_name}」里没找到 url 为「{event_url}」的日程；"
            f"该日程可能已被删除，或不在这个日历里。先用 list_calendar_events 重新核对。"
        )

    summary = ""
    try:
        for component in matched.icalendar_instance.walk():
            if component.name == "VEVENT":
                summary = str(component.get("summary") or "(无标题)")
                break
    except Exception:  # noqa: BLE001 — 取标题失败不阻塞删除
        summary = "(未知标题)"

    try:
        matched.delete()
    except Exception as exc:  # noqa: BLE001
        if _is_permission_error(exc):
            raise QQCalendarReadOnlyError(
                f"日历「{calendar_name}」不可写入（{exc}）。删除日程需要在可写日历里进行；"
                f"QQ 邮箱的默认聚合日历是只读的，请确认目标日历不是它。"
            ) from exc
        raise QQCalendarError(f"删除日程失败：{exc}") from exc
    return {"calendar": calendar_name, "summary": summary, "url": event_url}


# ---- Capability 引擎入口（四件套，CapabilityRegistry 按名字路由到这里）----
#
# 与 qq_mail.py 的 send_mail 同样的理由：CalDAV 写入是普通网络请求，不需要
# 管理员权限，不走 maintenance.py 的提权框架，自成一个引擎。

def validate(name, arguments):
    if name == "create_calendar_event":
        return _validate_create(arguments)
    if name == "delete_calendar_event":
        return _validate_delete(arguments)
    raise ValueError("不支持此日历操作")


def _validate_create(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("新建日程的参数格式无效")
    if not is_configured():
        raise ValueError("还没配置 QQ 邮箱，日历功能和邮箱共用同一套配置。")
    calendar_name = str(arguments.get("calendar_name") or "").strip()
    summary = str(arguments.get("summary") or "").strip()[:MAX_SUMMARY_CHARS]
    start_raw = arguments.get("start")
    end_raw = arguments.get("end")
    description = str(arguments.get("description") or "").strip()[:MAX_DESCRIPTION_CHARS]
    if not calendar_name:
        raise ValueError("必须指定日历名字（先用 list_calendars 看一下有哪些日历）")
    if not summary:
        raise ValueError("日程标题不能为空")
    try:
        start = datetime.datetime.fromisoformat(str(start_raw))
        end = datetime.datetime.fromisoformat(str(end_raw))
        # v0.77.0：比较前先归一为本地 naive，避免 aware/naive 混合在 try 外
        # 抛未捕获 TypeError（报告③b）。归一后的值也用于 value/确认框展示。
        start = _to_local_naive(start)
        end = _to_local_naive(end)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"start/end 必须是 ISO 格式时间字符串，例如 2026-12-01T09:00:00：{exc}") from exc
    if end <= start:
        raise ValueError("结束时间必须晚于开始时间")
    label = (
        f"在日历「{calendar_name}」新建日程\n标题：{summary}\n"
        f"时间：{start.strftime('%Y-%m-%d %H:%M')} ~ {end.strftime('%Y-%m-%d %H:%M')}"
        f"{chr(10) + '备注：' + description if description else ''}\n"
        f"如果这个日历实际是只读的，写入会失败并如实告知，不会假装成功。"
    )
    value = {
        "calendar_name": calendar_name,
        "summary": summary,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "description": description,
    }
    return label, value


def _validate_delete(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("删除日程的参数格式无效")
    if not is_configured():
        raise ValueError("还没配置 QQ 邮箱，日历功能和邮箱共用同一套配置。")
    calendar_name = str(arguments.get("calendar_name") or "").strip()
    event_url = str(arguments.get("event_url") or "").strip()
    summary = str(arguments.get("summary") or "").strip()[:MAX_SUMMARY_CHARS]
    start_raw = arguments.get("start")
    if not calendar_name:
        raise ValueError("必须指定日历名字（先用 list_calendars 看一下有哪些日历）")
    if not event_url:
        raise ValueError("必须指定要删除的日程 url（来自 list_calendar_events 的结果）")
    start_text = ""
    if start_raw:
        try:
            start = datetime.datetime.fromisoformat(str(start_raw))
            start_text = start.strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError):
            start_text = str(start_raw)
    label = (
        f"在日历「{calendar_name}」删除日程\n"
        f"{('标题：' + summary) if summary else ''}"
        f"{('　时间：' + start_text) if start_text else ''}\n"
        f"url：{event_url}\n"
        f"⚠ 删除不可撤销（CalDAV DELETE）；删除前会先核对 url 是否真实存在，"
        f"不存在就如实报错，绝不假装成功。"
    )
    value = {
        "calendar_name": calendar_name,
        "event_url": event_url,
        "summary": summary,
        "start": start_raw if start_raw else "",
    }
    return label, value


def revalidate(name, value):
    if name not in ("create_calendar_event", "delete_calendar_event"):
        raise ValueError("不支持此日历操作")
    if not isinstance(value, dict):
        raise ValueError("确认数据已损坏")
    return validate(name, dict(value))


def execute(name, value):
    if name == "create_calendar_event":
        return _execute_create(value)
    if name == "delete_calendar_event":
        return _execute_delete(value)
    raise ValueError("不支持此日历操作")


def _execute_create(value):
    if not isinstance(value, dict):
        raise ValueError("确认数据已损坏")
    start = datetime.datetime.fromisoformat(value["start"])
    end = datetime.datetime.fromisoformat(value["end"])
    try:
        result = create_event(
            value["calendar_name"], value["summary"], start, end, value.get("description", "")
        )
    except QQCalendarError as exc:
        raise RuntimeError(str(exc)) from exc
    if result.get("duplicate"):
        return (
            f"日历「{result['calendar']}」里已经存在同标题同时段的日程："
            f"{result['summary']}（{value['start']} ~ {value['end']}），已按幂等处理，"
            f"没有重复新建。若想删掉其中一条，用 delete_calendar_event 按 url 精确删除。"
        )
    return f"已在日历「{result['calendar']}」新建日程：{result['summary']}（{value['start']} ~ {value['end']}）"


def _execute_delete(value):
    if not isinstance(value, dict):
        raise ValueError("确认数据已损坏")
    try:
        result = delete_event(value["calendar_name"], value["event_url"])
    except QQCalendarError as exc:
        raise RuntimeError(str(exc)) from exc
    return f"已在日历「{result['calendar']}」删除日程：{result['summary']}"


def verify(name, value):
    # 和 send_mail/create 一样的诚实限度：调用本身没抛异常就是服务器已接受，
    # 但没有一个「回读确认事件真的没了」的独立通道，不假装验证了。
    return None, "请求已发给 QQ 邮箱日历服务器；未做独立回读确认。"
