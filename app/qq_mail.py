"""QQ 邮箱集成（v0.73.0）：纯标准协议 IMAP/SMTP，无第三方依赖。

认证用 QQ 邮箱的「授权码」（用户在网页 mail.qq.com 设置 -> 账户 -> 开启
IMAP/SMTP 服务 -> 生成授权码），不是 QQ 密码本身；授权码复用项目现有的
config.save_provider_key/provider_key（Windows DPAPI 加密落盘），provider
名固定为 "qq_mail"，不新造存储逻辑。

连接参数（腾讯官方文档固定值，不接受调用方覆盖）：
    IMAP：imap.qq.com:993（SSL）
    SMTP：smtp.qq.com:465（SSL）

邮件主题/发件人常见 RFC2047 编码（=?utf-8?Q?...?=），用标准库
email.header.decode_header 解析；不是 UTF-7（那是邮箱文件夹名用的）。

读写分工：
    list_mails/read_mail 是只读，走 ai_client.run_readonly_tool 分发。
    send_mail 有真实副作用（发出去就真的发了，收件人能看到），走
    capabilities 四件套引擎，高风险、逐项确认，确认框必须展示完整收件人/
    主题/正文——不接受「确认要发邮件吗」这种空泛问法。

安全边界：
    不读取/转述邮件正文里出现的密码、验证码等敏感信息（与「截图不读密码框」
    同一条红线，在 read_mail 的结果里做提示，交给上层处理；本模块不做内容
    过滤，过滤逻辑和既有的截图/确认框脱敏统一在上层处理，这里只负责如实
    传回原文）。
    连接/认证失败一律如实报错，不伪装成功、不返回假数据。
"""
import email
import imaplib
import smtplib
import time
from email.header import decode_header
from email.mime.text import MIMEText
from email.utils import parseaddr, formataddr

IMAP_HOST = "imap.qq.com"
IMAP_PORT = 993
SMTP_HOST = "smtp.qq.com"
SMTP_PORT = 465
_PROVIDER_NAME = "qq_mail"
_CONNECT_TIMEOUT = 15.0
MAX_LIST_LIMIT = 50
MAX_BODY_CHARS = 20000
MAX_SUBJECT_CHARS = 200
MAX_RECIPIENTS = 10


def _sanitize_search_keyword(keyword):
    """清洗 IMAP TEXT 搜索词：去引号/反斜杠/控制字符（防命令注入），截断到 120。

    v0.77.0：搜索词来自模型参数，conn.search(None, "TEXT", f'"{keyword}"') 直接
    拼接会让 `"`, `\\`, CRLF 破坏 IMAP 字面量语法甚至注入命令。这里一律剥离
    （这些字符对中文/英文搜索词没有实际语义），清洗后为空则返回空串（调用方
    退化为 ALL，不发起畸形搜索）。
    """
    text = str(keyword or "").strip()[:120]
    cleaned = "".join(ch for ch in text if ch not in '"\\' and ord(ch) >= 32 and ord(ch) != 127)
    return cleaned.strip()


class QQMailError(RuntimeError):
    """QQ 邮箱连接/认证/操作失败，统一用这个类型，便于上层识别。"""


def _credentials():
    """取邮箱地址 + 授权码；缺任一项都算未配置，不猜测、不用旧值兜底。

    复用 config.provider_key（公开函数，env_name 查不到 "qq_mail" 时
    直接落到 DPAPI 映射，不会误触发任何环境变量逻辑）而不是内部的
    _read_key_map——不跨文件依赖私有实现细节，这个项目里没有先例这么做。
    """
    from . import config as cfg

    raw = cfg.provider_key(_PROVIDER_NAME)
    # 存储格式："地址||授权码"（同一个 DPAPI 映射值里塞两段，用项目里
    # 从未出现在邮箱地址或授权码字符集里的分隔符，避免引入新的存储字段）。
    if "||" not in raw:
        return None, None
    address, code = raw.split("||", 1)
    address, code = address.strip(), code.strip()
    if not address or not code:
        return None, None
    return address, code


def save_credentials(address, auth_code):
    """保存邮箱地址 + 授权码（DPAPI 加密落盘，复用现有机制）。"""
    from . import config as cfg

    address = str(address or "").strip()
    auth_code = str(auth_code or "").strip()
    if not address or "@" not in address:
        raise ValueError("邮箱地址格式不对")
    if not auth_code:
        raise ValueError("授权码不能为空")
    cfg.save_provider_key(_PROVIDER_NAME, f"{address}||{auth_code}")


def is_configured():
    address, code = _credentials()
    return bool(address and code)


def configured_address():
    """只返回已配置的邮箱地址（不返回授权码）——UI 展示用，减少敏感信息传递面。"""
    address, _code = _credentials()
    return address or ""


def credentials_for_caldav():
    """给 app/qq_calendar.py 用：同一个 QQ 邮箱授权码对 IMAP/SMTP/CalDAV 通用
    （腾讯官方说明：授权码适用于 POP3/IMAP/SMTP/Exchange/CardDAV/CalDAV 服务），
    日历模块不需要另存一套凭据，复用这里已经验证过的存储格式。公开这个函数而不是
    让 qq_calendar.py 跨模块访问 _credentials，避免之前确认过的「不跨模块调用
    私有实现细节」这条顾虑。返回 (address, code) 或 (None, None)。
    """
    return _credentials()


def _connect_imap():
    address, code = _credentials()
    if not address:
        raise QQMailError("还没配置 QQ 邮箱；请先在设置里填邮箱地址和授权码（不是 QQ 密码）。")
    try:
        conn = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=_CONNECT_TIMEOUT)
        conn.login(address, code)
    except imaplib.IMAP4.error as exc:
        raise QQMailError(f"QQ 邮箱登录失败（请确认授权码仍有效、IMAP 服务仍开启）：{exc}") from exc
    except OSError as exc:
        raise QQMailError(f"连接 QQ 邮箱服务器失败：{exc}") from exc
    return conn


def _decode_mime_words(raw):
    """解析 RFC2047 编码的邮件头（主题/发件人常见），解不出的片段保留原样。"""
    if not raw:
        return ""
    try:
        parts = decode_header(raw)
    except Exception:
        return str(raw)
    pieces = []
    for text, charset in parts:
        if isinstance(text, bytes):
            try:
                pieces.append(text.decode(charset or "utf-8", errors="replace"))
            except (LookupError, TypeError):
                pieces.append(text.decode("utf-8", errors="replace"))
        else:
            pieces.append(text)
    return "".join(pieces)


def list_mails(limit=10, keyword=None, folder="INBOX"):
    """只读：列出收件箱最新 limit 封的摘要（主题/发件人/时间/是否已读）。

    keyword 非空时按 IMAP SEARCH 的 TEXT 关键词过滤（服务端搜索，不拉全量
    邮件到本地再筛）。只返回摘要字段，不含正文——读正文要再调 read_mail。
    """
    limit = max(1, min(MAX_LIST_LIMIT, int(limit or 10)))
    conn = _connect_imap()
    try:
        status, _ = conn.select(folder, readonly=True)
        if status != "OK":
            raise QQMailError(f"打开邮箱文件夹「{folder}」失败")
        if keyword:
            # v0.77.0：IMAP SEARCH 的 TEXT 参数是引号包裹的字面量，关键词里带
            # 引号/反斜杠/CRLF 会破坏语法甚至注入指令（IMAP 命令注入面）。
            # 过滤掉引号和反斜杠（搜索词里的这些字符无实际语义），CRLF 和
            # 控制字符一并剥离——宁可让搜索词略有偏差，也不让协议被操控。
            keyword = _sanitize_search_keyword(keyword)
            if keyword:
                status, data = conn.search(None, "TEXT", f'"{keyword}"')
            else:
                status, data = conn.search(None, "ALL")
        else:
            status, data = conn.search(None, "ALL")
        if status != "OK":
            raise QQMailError("搜索邮件失败")
        uids = data[0].split()
        uids = uids[-limit:] if uids else []
        uids.reverse()  # 最新的在前
        results = []
        for uid in uids:
            # 拆成两次独立 fetch，不猜测「FLAGS 和 HEADER 组合响应里谁在前谁在
            # 后」——这个顺序是服务器实现相关的（不同 IMAP 服务端行为不同），
            # 分开请求让每次返回结构简单可预测，宁可多一次往返也不猜。
            status_f, flags_data = conn.fetch(uid, "(FLAGS)")
            seen = False
            if status_f == "OK" and flags_data and flags_data[0]:
                entry = flags_data[0]
                if isinstance(entry, bytes) and b"\\Seen" in entry:
                    seen = True
            status_h, header_data = conn.fetch(uid, "(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM DATE)])")
            if status_h != "OK" or not header_data or not header_data[0]:
                continue
            # header_data[0] 是 (响应描述, 实际字节) 的元组；取第二项才是头部内容。
            entry = header_data[0]
            raw_header = entry[1] if isinstance(entry, tuple) and len(entry) > 1 else b""
            msg = email.message_from_bytes(raw_header if isinstance(raw_header, bytes) else b"")
            results.append({
                "uid": uid.decode("ascii", "ignore"),
                "subject": _decode_mime_words(msg.get("Subject", ""))[:MAX_SUBJECT_CHARS],
                "from": _decode_mime_words(msg.get("From", "")),
                "date": msg.get("Date", ""),
                "seen": seen,
            })
        return results
    finally:
        try:
            conn.close()
        except Exception:
            pass
        try:
            conn.logout()
        except Exception:
            pass


def read_mail(uid, folder="INBOX"):
    """只读：读一封邮件的正文（纯文本优先，HTML 邮件剥标签取文字）。

    正文原样传回，不做敏感信息过滤——密码/验证码类内容的脱敏/不复述规则
    由上层（提示词行为指引）负责，这里只负责如实取回邮件实际内容。
    """
    uid = str(uid or "").strip().encode("ascii", "ignore")
    if not uid:
        raise ValueError("缺少邮件 uid")
    conn = _connect_imap()
    try:
        status, _ = conn.select(folder, readonly=True)
        if status != "OK":
            raise QQMailError(f"打开邮箱文件夹「{folder}」失败")
        status, msg_data = conn.fetch(uid, "(BODY.PEEK[])")
        if status != "OK" or not msg_data or not msg_data[0]:
            raise QQMailError(f"读不到 uid={uid.decode()} 的邮件，可能已被删除或移动")
        # 标准单条 fetch 响应：data[0] 是 (响应描述字符串, 实际字节) 的二元组。
        entry = msg_data[0]
        if not isinstance(entry, tuple) or len(entry) < 2 or not isinstance(entry[1], bytes):
            raise QQMailError(f"邮件内容格式异常，读不到 uid={uid.decode()} 的正文")
        raw = entry[1]
        msg = email.message_from_bytes(raw)
        subject = _decode_mime_words(msg.get("Subject", ""))[:MAX_SUBJECT_CHARS]
        sender = _decode_mime_words(msg.get("From", ""))
        body = _extract_body(msg)
        return {
            "subject": subject,
            "from": sender,
            "date": msg.get("Date", ""),
            "body": body[:MAX_BODY_CHARS],
            "truncated": len(body) > MAX_BODY_CHARS,
        }
    finally:
        try:
            conn.close()
        except Exception:
            pass
        try:
            conn.logout()
        except Exception:
            pass


def _extract_body(msg):
    """纯文本优先；只有 HTML 部分时做最简单的标签剥离（不引入 bs4 依赖）。"""
    plain, html = "", ""
    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            disposition = str(part.get("Content-Disposition") or "")
            if "attachment" in disposition:
                continue
            try:
                payload = part.get_payload(decode=True)
            except Exception:
                continue
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset, errors="replace")
            except (LookupError, TypeError):
                text = payload.decode("utf-8", errors="replace")
            if content_type == "text/plain" and not plain:
                plain = text
            elif content_type == "text/html" and not html:
                html = text
    else:
        try:
            payload = msg.get_payload(decode=True)
            charset = msg.get_content_charset() or "utf-8"
            text = payload.decode(charset, errors="replace") if payload else ""
        except Exception:
            text = str(msg.get_payload() or "")
        if msg.get_content_type() == "text/html":
            html = text
        else:
            plain = text
    if plain.strip():
        return plain.strip()
    if html.strip():
        import re as _re

        stripped = _re.sub(r"<[^>]+>", " ", html)
        stripped = _re.sub(r"\s+", " ", stripped).strip()
        return stripped
    return "（这封邮件没有可读的文字内容）"


def _valid_recipients(raw):
    """校验收件人：必须是形如 user@domain 的地址，最多 MAX_RECIPIENTS 个。

    不接受显示名里带控制字符（防邮件头注入）；不限制域名，但要求基本的
    地址结构，交给 smtplib 做最终校验，这里只做格式层拦截。
    """
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ValueError("收件人不能为空")
    if len(raw) > MAX_RECIPIENTS:
        raise ValueError(f"收件人最多 {MAX_RECIPIENTS} 个")
    cleaned = []
    for item in raw:
        text = str(item or "").strip()
        name, addr = parseaddr(text)
        if not addr or "@" not in addr or "\n" in text or "\r" in text:
            raise ValueError(f"收件人地址格式不对：{text!r}")
        cleaned.append((name, addr))
    return cleaned


def send_mail(to, subject, body):
    """发邮件：真实副作用，调用方必须已经让用户看过完整收件人/主题/正文。

    本函数本身不做「确认」——确认发生在 capabilities 四件套的 validate 阶段
    （写进确认框文案）；这里收到调用就真的发，不重复问一遍。
    """
    recipients = _valid_recipients(to)
    subject = str(subject or "").strip()[:MAX_SUBJECT_CHARS]
    body = str(body or "").strip()
    if not subject:
        raise ValueError("邮件主题不能为空")
    if not body:
        raise ValueError("邮件正文不能为空")
    address, code = _credentials()
    if not address:
        raise QQMailError("还没配置 QQ 邮箱；请先在设置里填邮箱地址和授权码。")

    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = address
    msg["To"] = ", ".join(formataddr(pair) for pair in recipients)

    try:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=_CONNECT_TIMEOUT) as server:
            server.login(address, code)
            server.sendmail(address, [addr for _name, addr in recipients], msg.as_string())
    except smtplib.SMTPException as exc:
        raise QQMailError(f"发送失败：{exc}") from exc
    except OSError as exc:
        raise QQMailError(f"连接 QQ 邮箱发送服务器失败：{exc}") from exc
    return {
        "to": [addr for _name, addr in recipients],
        "subject": subject,
        "sent_at": time.time(),
    }



# ---- Capability 引擎入口（四件套，CapabilityRegistry 按名字路由到这里）----
#
# send_mail 不需要管理员权限——SMTP 是普通网络请求，和 maintenance.py 那套
# 「弹 UAC、提权执行」的机制语义不同，所以这里自成一个引擎而不是塞进
# maintenance.py。目前只有 send_mail 一个动作，不需要像 maintenance.py
# 那样用字典分发多个动作名，但函数签名保持一致（name, arguments/value），
# 便于以后这个模块再加别的邮件动作时复用同一套分发形状。

def validate(name, arguments):
    if name != "send_mail":
        raise ValueError("不支持此邮件操作")
    if not isinstance(arguments, dict):
        raise ValueError("发邮件的参数格式无效")
    if not is_configured():
        raise ValueError("还没配置 QQ 邮箱地址和授权码，请先在设置里填写。")
    recipients = _valid_recipients(arguments.get("to"))
    subject = str(arguments.get("subject") or "").strip()[:MAX_SUBJECT_CHARS]
    body = str(arguments.get("body") or "").strip()[:MAX_BODY_CHARS]
    if not subject:
        raise ValueError("邮件主题不能为空")
    if not body:
        raise ValueError("邮件正文不能为空")
    to_display = "、".join(addr for _name, addr in recipients)
    # 确认框必须带完整收件人 + 主题 + 正文——不是「确定要发邮件吗」这种空泛
    # 问法；正文预览交给上层 confirm_detail.augment_label 统一处理截断/脱敏，
    # 这里只保证 value 里带着完整原文供它取用。
    label = (
        f"发邮件给 {to_display}\n主题：{subject}\n正文：{body[:200]}"
        f"{'…（已截断，完整内容见确认详情）' if len(body) > 200 else ''}\n"
        f"发出后无法撤回，请确认内容无误。"
    )
    value = {
        "to": [addr for _name, addr in recipients],
        "subject": subject,
        "body": body,
    }
    return label, value


def revalidate(name, value):
    if name != "send_mail":
        raise ValueError("不支持此邮件操作")
    if not isinstance(value, dict):
        raise ValueError("确认数据已损坏")
    # 收件人/主题/正文在确认到执行之间不会被外部系统状态改变（不像文件/
    # 窗口那样有「目标漂移」的概念），重新跑一次内容校验即可，不需要像
    # edit_hosts 那样核对外部指纹。
    return validate(name, {"to": value.get("to"), "subject": value.get("subject"), "body": value.get("body")})


def execute(name, value):
    if name != "send_mail":
        raise ValueError("不支持此邮件操作")
    if not isinstance(value, dict):
        raise ValueError("确认数据已损坏")
    try:
        result = send_mail(value.get("to"), value.get("subject"), value.get("body"))
    except QQMailError as exc:
        raise RuntimeError(str(exc)) from exc
    to_display = "、".join(result["to"])
    return f"已发送邮件给 {to_display}，主题：{result['subject']}"


def verify(name, value):
    # 发送成功与否由 SMTP 的 sendmail 调用本身决定（失败会抛异常、execute
    # 不会正常返回）；没有独立的「回读确认」通道去查对方是否收到，所以
    # 这里诚实返回「无法进一步确认」，不假装验证了送达。
    return None, "邮件已交给 QQ 邮箱服务器发送；送达情况无法进一步核实。"
