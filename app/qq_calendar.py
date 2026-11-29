"""QQ 邮箱日历集成（v0.74.0）：CalDAV（RFC4791），通过第三方 caldav 库。

认证复用 qq_mail.py 的授权码存储（腾讯官方说明：同一个授权码对
IMAP/SMTP/CalDAV 通用），不新增一套凭据配置。

**这是本项目第一次引入非标准库的第三方依赖**（caldav 库，新增到
requirements.txt）。CalDAV 本身是 WebDAV + XML + iCalendar 的组合协议，
没有 Python 标准库支持；caldav 库是维护活跃、实现了 RFC4791 标准的成熟库，
官方示例本身就以 QQ 邮箱 dav.qq.com 作连接示例，自己手写协议细节的风险
明显更高，所以选择引入依赖而不是重新发明。

服务器地址：https://dav.qq.com/（CalDAV 和 CardDAV 共用同一地址）。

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
CALDAV_URL = "https://dav.qq.com/"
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
    try:
        client = caldav.DAVClient(url=CALDAV_URL, username=address, password=code, timeout=_CONNECT_TIMEOUT)
        return client
    except Exception as exc:  # noqa: BLE001 — 连接期异常来源未定，保守全捕获，如实转述
        raise QQCalendarError(f"连接 QQ 邮箱日历服务器失败：{exc}") from exc


def _is_permission_error(exc):
    """保守的权限错误识别——caldav 库的异常类型未经真机验证确认，不敢精确断言，
    靠异常文本里的状态码/关键词特征判断，宁可漏判也不敢编一个不存在的异常类名。
    """
    text = str(exc)
    return "403" in text or "Forbidden" in text or "forbidden" in text


def list_calendars():
    """只读：列出账号下所有日历的名字（不含默认聚合日历是否可写的判定——
    这件事只有真正尝试写入才能知道，见模块说明）。"""
    client = _client()
    try:
        principal = client.principal()
        calendars = principal.get_calendars()
    except Exception as exc:  # noqa: BLE001
        raise QQCalendarError(f"读取日历列表失败：{exc}") from exc
    return [
        {"name": cal.get_display_name() or "(未命名)", "url": str(cal.url)}
        for cal in calendars
    ]


def _find_calendar(calendars_obj, name):
    for cal in calendars_obj:
        if (cal.get_display_name() or "") == name:
            return cal
    return None


def list_events(days_ahead=7, calendar_name=None):
    """只读：列出未来 N 天的日程。calendar_name 为空则查所有日历合并结果；
    指定则只查那一个（名字要和 list_calendars 返回的 name 完全一致）。
    """
    days_ahead = max(1, min(MAX_DAYS_AHEAD, int(days_ahead or 7)))
    client = _client()
    try:
        principal = client.principal()
        calendars = principal.get_calendars()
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
                "calendar": cal.get_display_name() or "(未命名)",
                "error": f"查询失败：{exc}",
            })
            continue
        for event in events:
            try:
                for component in event.icalendar_instance.walk():
                    if component.name != "VEVENT":
                        continue
                    results.append(_format_event(component, cal.get_display_name() or "(未命名)"))
            except Exception as exc:  # noqa: BLE001
                results.append({
                    "calendar": cal.get_display_name() or "(未命名)",
                    "error": f"解析一个事件失败：{exc}",
                })
        if len(results) >= MAX_EVENTS:
            break
    return results[:MAX_EVENTS]


def _format_event(component, calendar_name):
    summary = str(component.get("summary") or "(无标题)")[:MAX_SUMMARY_CHARS]
    description = str(component.get("description") or "")[:MAX_DESCRIPTION_CHARS]
    start_dt = getattr(component, "start", None)
    end_dt = getattr(component, "end", None)
    return {
        "calendar": calendar_name,
        "summary": summary,
        "description": description,
        "start": start_dt.isoformat() if start_dt else None,
        "end": end_dt.isoformat() if end_dt else None,
    }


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
    if end <= start:
        raise ValueError("结束时间必须晚于开始时间")
    description = str(description or "").strip()[:MAX_DESCRIPTION_CHARS]

    client = _client()
    try:
        principal = client.principal()
        calendars = principal.get_calendars()
    except Exception as exc:  # noqa: BLE001
        raise QQCalendarError(f"读取日历列表失败：{exc}") from exc

    target = _find_calendar(calendars, calendar_name)
    if target is None:
        raise ValueError(f"没找到名为「{calendar_name}」的日历，先用 list_calendars 核对真实名字")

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
    }


# ---- Capability 引擎入口（四件套，CapabilityRegistry 按名字路由到这里）----
#
# 与 qq_mail.py 的 send_mail 同样的理由：CalDAV 写入是普通网络请求，不需要
# 管理员权限，不走 maintenance.py 的提权框架，自成一个引擎。

def validate(name, arguments):
    if name != "create_calendar_event":
        raise ValueError("不支持此日历操作")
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
    except (TypeError, ValueError) as exc:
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


def revalidate(name, value):
    if name != "create_calendar_event":
        raise ValueError("不支持此日历操作")
    if not isinstance(value, dict):
        raise ValueError("确认数据已损坏")
    return validate(name, dict(value))


def execute(name, value):
    if name != "create_calendar_event":
        raise ValueError("不支持此日历操作")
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
    return f"已在日历「{result['calendar']}」新建日程：{result['summary']}（{value['start']} ~ {value['end']}）"


def verify(name, value):
    # 和 send_mail 一样的诚实限度：add_event 调用本身没抛异常就是服务器已接受，
    # 但没有一个「回读确认事件真的在服务器上」的独立通道，不假装验证了。
    return None, "新建日程请求已发给 QQ 邮箱日历服务器；未做独立回读确认。"
