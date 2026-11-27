# -*- coding: utf-8 -*-
"""网络诊断只读工具（v0.54.0，阶段 3「网很卡帮我看看」的诊断环）。

补齐现有工具面的缺口：``get_system_status`` 只给网卡名和 0.5 秒流量，
``network_repair`` 只做 flush_dns / renew_ip，中间没有可判定的诊断证据。
本模块提供只读诊断：

- connectivity：ping 默认网关 + 一个写死的公共 IP，测延迟/丢包，能区分
  「本地链路断」和「内网通但外网不通」。
- dns：getaddrinfo 解析一个写死的公共域名，测解析耗时，判断 DNS 是否异常。
- route（可选）：tracert 到公共 IP，数跳数，定位在哪一段中断。
- ports（可选）：psutil 列出本机监听端口 top N，排查端口占用。

安全边界（护城河，不能省）：
1. 全部只读，不写任何配置、不发任何包体之外的请求、不提权。
2. 目标主机全部写死为模块常量，**不接受调用方传入任意 host**——防止被当成
   任意主机探测/内网扫描工具。模型只能选「跑哪几项」，不能选「打谁」。
3. 外部命令一律 ``shell=False`` + 参数列表 + 超时有界；ping/tracert 用 Windows
   原生命令的写死参数，不拼字符串、不经过 shell。
4. 解析逻辑写成纯函数，坏输出/超时/缺命令一律降级为 ``unavailable`` 字段，
   绝不把「测不到」说成「网络正常」，也不编造延迟数值。
5. 端口只回监听端口与进程名（限量），不回外部连接地址、不回用户可以身份信息，
   保护隐私。
"""
import concurrent.futures
import re
import socket
import subprocess
import time

# 写死的诊断目标：模型/用户都传不进来，只能选检查项。
PUBLIC_IP = "223.5.5.5"          # 公共 DNS 的任播 IP，用于判断外网 ICMP 通不通
PUBLIC_DOMAIN = "www.baidu.com"  # 写死的公共域名，用于 DNS 解析耗时
VALID_CHECKS = ("connectivity", "dns", "route", "ports")
DEFAULT_CHECKS = ("connectivity", "dns")

_PING_COUNT = 4
_PING_TIMEOUT_MS = 1000
_PING_WALL_TIMEOUT = 12.0
_TRACERT_MAX_HOPS = 10
_TRACERT_WALL_TIMEOUT = 40.0
_DNS_TIMEOUT = 4.0
_PORTS_LIMIT = 10

# ping 输出里的时间与丢包，中英文都要认（中文 Windows 显示「已接收/丢失/平均」）。
_RE_PING_RECV = re.compile(r"(?:已接收|Received)\s*=\s*(\d+)", re.I)
_RE_PING_SENT = re.compile(r"(?:已发送|Sent)\s*=\s*(\d+)", re.I)
_RE_PING_LOSS = re.compile(r"(\d+)\s*%\s*(?:丢失|loss|packet loss)", re.I)
_RE_PING_AVG = re.compile(r"(?:平均|Average)\s*=\s*(\d+)\s*ms", re.I)
_RE_GATEWAY = re.compile(
    r"(?:默认网关|Default Gateway)[^\n]*?:\s*((?:\d{1,3}\.){3}\d{1,3})", re.I
)
_RE_HOP = re.compile(r"^\s*(\d{1,2})\s", re.M)


def decode_output(raw):
    """把命令的字节输出解成文本：中文 Windows 是 GBK，英文是 ASCII（GBK 超集）。"""
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("gbk", errors="replace")
    return str(raw)


def parse_ping_output(text, target=None):
    """纯函数：把 ping 输出解析成判定数据。解析不出来返回 unavailable。"""
    body = decode_output(text)
    sent = _RE_PING_SENT.search(body)
    recv = _RE_PING_RECV.search(body)
    loss = _RE_PING_LOSS.search(body)
    avg = _RE_PING_AVG.search(body)
    if not (sent and recv):
        return {"target": target, "available": False,
                "reason": "无法从命令输出解析 ping 统计"}
    sent_n, recv_n = int(sent.group(1)), int(recv.group(1))
    loss_pct = int(loss.group(1)) if loss else (
        round(100.0 * (sent_n - recv_n) / sent_n) if sent_n else 100
    )
    return {
        "target": target,
        "available": True,
        "sent": sent_n,
        "received": recv_n,
        "loss_percent": loss_pct,
        "avg_rtt_ms": int(avg.group(1)) if avg else None,
        "reachable": recv_n > 0,
    }


def parse_gateway(text):
    """纯函数：从 ipconfig 输出里取默认网关 IP；取不到返回 None。"""
    body = decode_output(text)
    match = _RE_GATEWAY.search(body)
    if not match:
        return None
    ip = match.group(1)
    parts = ip.split(".")
    if len(parts) != 4 or any(not p.isdigit() or int(p) > 255 for p in parts):
        return None
    return ip


def parse_tracert_hops(text):
    """纯函数：从 tracert 输出数出实际打印的跳数。"""
    body = decode_output(text)
    hops = [int(m.group(1)) for m in _RE_HOP.finditer(body)]
    return max(hops) if hops else None


def _run(cmd, wall_timeout):
    """唯一的外部命令出口：shell=False + 超时 + 限量输出。"""
    proc = subprocess.run(
        cmd, shell=False, capture_output=True, timeout=wall_timeout, check=False
    )
    return decode_output(proc.stdout), decode_output(proc.stderr), proc.returncode


def ping(target, runner=None):
    """ping 一个写死目标。runner 可注入便于测试；返回判定数据或 unavailable。"""
    if runner is None:
        runner = _run
    cmd = ["ping", "-n", str(_PING_COUNT), "-w", str(_PING_TIMEOUT_MS), target]
    try:
        out, err, _rc = runner(cmd, _PING_WALL_TIMEOUT)
    except (OSError, subprocess.SubprocessError, subprocess.TimeoutExpired) as exc:
        return {"target": target, "available": False,
                "reason": "ping 无法执行：" + type(exc).__name__}
    result = parse_ping_output(out or err, target)
    if result.get("available") is False:
        result["reason"] = "ping 命令无有效输出，可能目标禁 ICMP 或命令不可用"
    return result


def default_gateway(runner=None):
    """只读解析默认网关。runner 可注入；取不到返回 None。"""
    if runner is None:
        runner = _run
    try:
        out, _err, _rc = runner(["ipconfig"], 8.0)
    except (OSError, subprocess.SubprocessError, subprocess.TimeoutExpired):
        return None
    return parse_gateway(out)


def dns_resolve(domain, resolver=None):
    """测域名解析耗时。resolver 可注入；超时降级为 unavailable。"""
    if resolver is None:
        resolver = socket.getaddrinfo

    def work():
        started = time.monotonic()
        infos = resolver(domain, None)
        elapsed = (time.monotonic() - started) * 1000.0
        return {"domain": domain, "available": True, "resolved": bool(infos),
                "elapsed_ms": round(elapsed, 1),
                "addresses": sorted({i[4][0] for i in infos})[:3]}

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(work)
            return future.result(timeout=_DNS_TIMEOUT)
    except concurrent.futures.TimeoutError:
        return {"domain": domain, "available": False,
                "reason": "DNS 解析超时（%.0f 秒）" % _DNS_TIMEOUT}
    except (OSError, socket.gaierror) as exc:
        return {"domain": domain, "available": False,
                "reason": "DNS 解析失败：" + type(exc).__name__}
    except Exception as exc:  # 解析器注入的任意异常也要降级，不能冒出去
        return {"domain": domain, "available": False,
                "reason": "DNS 解析异常：" + type(exc).__name__}


def tracert(target, runner=None):
    """可选：tracert 数跳数。runner 可注入。"""
    if runner is None:
        runner = _run
    cmd = ["tracert", "-d", "-h", str(_TRACERT_MAX_HOPS), "-w", "1000", target]
    try:
        out, err, _rc = runner(cmd, _TRACERT_WALL_TIMEOUT)
    except (OSError, subprocess.SubprocessError, subprocess.TimeoutExpired) as exc:
        return {"target": target, "available": False,
                "reason": "tracert 无法执行：" + type(exc).__name__}
    hops = parse_tracert_hops(out or err)
    if hops is None:
        return {"target": target, "available": False,
                "reason": "无法从 tracert 输出解析跳数"}
    return {"target": target, "available": True, "hops": hops,
            "note": "到达上限跳数不代表目标不可达，需结合连通性判断"}


def listening_ports(snapshot=None, limit=_PORTS_LIMIT):
    """可选：本机监听端口 top N。只回端口与进程名，不回外部地址。"""
    if snapshot is None:
        try:
            import psutil
            conns = psutil.net_connections(kind="inet")
        except Exception as exc:
            return {"available": False,
                    "reason": "无法读取本机连接：" + type(exc).__name__}
    else:
        conns = snapshot

    items = []
    for conn in conns or []:
        status = str(getattr(conn, "status", "") or "")
        if "LISTEN" not in status.upper():
            continue
        laddr = getattr(conn, "laddr", None)
        port = getattr(laddr, "port", None) if laddr is not None else None
        if not isinstance(port, int) or not 0 < port < 65536:
            continue
        pid = getattr(conn, "pid", None)
        proc_name = None
        if pid:
            try:
                import psutil
                proc_name = psutil.Process(pid).name()
            except Exception:
                proc_name = None
        items.append({"port": port, "process": proc_name})
    items.sort(key=lambda x: x["port"])
    return {"available": True, "count": len(items), "listening": items[:limit]}


def validate_checks(checks):
    """校验检查项：只接受写死的白名单子集，默认 connectivity+dns。"""
    if checks is None:
        return list(DEFAULT_CHECKS)
    if isinstance(checks, str):
        checks = [checks]
    if not isinstance(checks, (list, tuple)) or not checks:
        raise ValueError("诊断项目必须是列表，且不能为空")
    cleaned = []
    for item in checks:
        if not isinstance(item, str) or item not in VALID_CHECKS:
            raise ValueError("不支持的诊断项目，只支持：%s" % ", ".join(VALID_CHECKS))
        if item not in cleaned:
            cleaned.append(item)
    return cleaned


def diagnose(checks=None, _runner=None, _resolver=None, _port_snapshot=None):
    """主编排：按选定的检查项跑只读诊断，返回带证据的结果。

    任何单项失败都降级成 available=False，不影响其他项，也绝不说成「正常」。
    """
    selected = validate_checks(checks)
    report = {
        "checks": selected,
        "targets": {"public_ip": PUBLIC_IP, "public_domain": PUBLIC_DOMAIN},
        "connectivity": {}, "dns": {}, "route": {}, "ports": {},
        "evidence": [], "note": "只读诊断，不修改任何网络设置；未验证的项目一律标为不可用。",
    }
    if "connectivity" in selected:
        gateway = default_gateway(_runner)
        report["connectivity"]["gateway"] = gateway
        if gateway:
            report["connectivity"]["gateway_ping"] = ping(gateway, _runner)
            report["evidence"].append(
                "默认网关 %s ping：%s" % (
                    gateway,
                    "可达" if report["connectivity"]["gateway_ping"].get("reachable")
                    else "不可达/未测到",
                )
            )
        else:
            report["connectivity"]["gateway_ping"] = {
                "available": False, "reason": "取不到默认网关"}
            report["evidence"].append("默认网关：取不到")
        public_ping = ping(PUBLIC_IP, _runner)
        report["connectivity"]["public_ping"] = public_ping
        report["evidence"].append(
            "公共 IP %s ping：%s" % (
                PUBLIC_IP,
                "可达" if public_ping.get("reachable") else "不可达/未测到",
            )
        )
    if "dns" in selected:
        dns = dns_resolve(PUBLIC_DOMAIN, _resolver)
        report["dns"]["resolve"] = dns
        report["evidence"].append(
            "域名 %s 解析：%s" % (
                PUBLIC_DOMAIN,
                ("耗时 %s ms" % dns["elapsed_ms"]) if dns.get("available")
                else dns.get("reason", "未测到"),
            )
        )
    if "route" in selected:
        report["route"]["tracert"] = tracert(PUBLIC_IP, _runner)
    if "ports" in selected:
        report["ports"]["listening"] = listening_ports(_port_snapshot)
    return report
