"""已核实的网站入口表：把品牌名/中文别名解析成官方网址。

背景（v0.35.0）：模型按读音把「艾根尼斯」拼成 aigenesis.com，实际那是
GoDaddy 挂售页；Agnes 官方平台是 platform.agnes-ai.com / api.agnes-ai.cn。
这里只放人工核实过的入口，纯本地查表，不发网络请求、不访问浏览器。

站点表可以按需增补，但新增条目必须写清核实来源，禁止凭读音猜域名。
"""

from __future__ import annotations

import urllib.parse

# (展示名, 别名, 官方网址, 用途说明)
_SITES = (
    (
        "Agnes AI 国际站",
        ("agnes", "agnes ai", "艾根尼斯", "艾格尼丝", "agnes国际", "agnes international"),
        "https://platform.agnes-ai.com",
        "国际站平台：API Key、余额/账单、用量。对应 apihub.agnes-ai.com/v1 通道。",
    ),
    (
        "Agnes AI 国内站",
        ("agnes国内", "agnes国内站", "agnes cn", "国内站", "艾根尼斯国内站", "api.agnes-ai.cn"),
        "https://api.agnes-ai.cn",
        "国内站平台：订阅套餐、剩余配额、用量。对应 api.agnes-ai.cn/v1 通道。",
    ),
    (
        "Agnes AI 文档",
        ("agnes文档", "agnes docs", "agnes wiki", "艾根尼斯文档"),
        "https://agnes-ai.com/zh-Hans/docs/quickstart",
        "官方接入文档，不是登录后台；查余额不要来这里。",
    ),
    (
        "DeepSeek 开放平台",
        ("deepseek平台", "deepseek开放平台", "deepseek api", "深度求索平台"),
        "https://platform.deepseek.com",
        "API Key、余额、用量。",
    ),
    ("DeepSeek 对话", ("deepseek", "深度求索"), "https://chat.deepseek.com", "网页版对话。"),
    ("GitHub", ("github", "吉特哈布"), "https://github.com", "代码仓库。"),
    ("知乎", ("zhihu", "知乎"), "https://www.zhihu.com", "问答社区。"),
    ("小红书", ("xiaohongshu", "小红书", "xhs"), "https://www.xiaohongshu.com", "内容社区。"),
    ("微信公众平台", ("公众号后台", "微信公众平台", "mp.weixin.qq.com"), "https://mp.weixin.qq.com", "公众号文章与数据后台。"),
    ("腾讯文档", ("腾讯文档", "docs.qq.com"), "https://docs.qq.com", "在线文档。"),
    ("哔哩哔哩", ("bilibili", "b站", "哔哩哔哩"), "https://www.bilibili.com", "视频站。"),
    ("淘宝", ("taobao", "淘宝"), "https://www.taobao.com", "购物。"),
    ("京东", ("jd", "京东"), "https://www.jd.com", "购物。"),
    ("百度", ("baidu", "百度"), "https://www.baidu.com", "搜索。"),
    ("QQ 邮箱", ("qq邮箱", "qq mail"), "https://mail.qq.com", "网页版邮箱。"),
    ("163 邮箱", ("163邮箱", "netease mail"), "https://mail.163.com", "网页版邮箱。"),
    ("Gmail", ("gmail", "谷歌邮箱"), "https://mail.google.com", "网页版邮箱。"),
    ("YouTube", ("youtube", "油管"), "https://www.youtube.com", "视频站。"),
    ("豆包", ("doubao", "豆包"), "https://www.doubao.com", "AI 对话。"),
    ("智谱开放平台", ("zhipu", "智谱", "bigmodel"), "https://open.bigmodel.cn", "GLM API 控制台。"),
    ("硅基流动", ("siliconflow", "硅基流动"), "https://cloud.siliconflow.cn", "模型 API 控制台。"),
)


def _normalize(text):
    return "".join(str(text or "").lower().split())


def _host(url):
    return (urllib.parse.urlsplit(str(url or "")).hostname or "").lower()


_ALL_HOSTS = frozenset(_host(url) for _, _, url, _ in _SITES if _host(url))

# API 网关域名 → 对应控制台入口。网关和控制台常是兄弟域，不能靠父子域猜。
_CHANNEL_TO_SITE = {
    "apihub.agnes-ai.com": "platform.agnes-ai.com",
    "api.agnes-ai.cn": "api.agnes-ai.cn",
    "api.deepseek.com": "platform.deepseek.com",
}


def known_hosts():
    """返回站点表里所有官方域名（供日志/测试核对，不含外部输入）。"""
    return frozenset(_ALL_HOSTS)


def is_known_url(url):
    """网址是否是站点表里已核实的官方域名（含子域）。"""
    host = _host(url)
    return bool(host) and any(
        host == known or host.endswith("." + known) for known in _ALL_HOSTS
    )


def lookup(query, host_hint=None):
    """把品牌名/别名解析成已核实入口；没收录就如实返回空，不猜网址。

    host_hint 是当前配置的 API 域名（如 apihub.agnes-ai.com），用于同品牌
    多站点时把匹配的那个排前面；它只影响排序，不影响是否收录。
    """
    text = _normalize(query)
    if not text:
        return {"query": str(query or ""), "found": False, "sites": [],
                "hint": "名称不能为空；请提供平台名称或完整网址。"}

    exact, partial = [], []
    for display, aliases, url, note in _SITES:
        norm = [_normalize(alias) for alias in aliases]
        if text in norm:
            exact.append((display, url, note))
        elif any(len(a) >= 2 and (a in text or text in a) for a in norm):
            partial.append((display, url, note))

    found = []
    seen = set()
    for item in exact + partial:
        if item[1] in seen:
            continue
        seen.add(item[1])
        found.append({"name": item[0], "url": item[1], "note": item[2]})

    hint = _host(host_hint) if host_hint else ""
    if hint:
        preferred = _CHANNEL_TO_SITE.get(hint, hint)
        found.sort(key=lambda site: 0 if _host(site["url"]) == preferred else 1)

    if not found:
        # v1.0.26：文字对不上时按读音再找一遍（「深度求锁」→「深度求索」）。
        # 候选只可能来自这张已核实表，仍然不猜域名；唯一的按 found 返回，让
        # 模型能直接进确认框，多个就列出来让用户点名。
        from . import name_resolver

        near = name_resolver.site_candidates(text)
        if len(near) == 1:
            return {
                "query": str(query), "found": True, "sites": near,
                "matched_by": "读音相近",
                "hint": "名称没有完全对上，按读音匹配到这一个已核实入口；"
                        "可以用它给的官方网址，并在回复里说明是按读音对上的。",
            }
        if near:
            return {
                "query": str(query), "found": False, "sites": near,
                "hint": "站点表里没有完全对上的名称，sites 是读音相近的已核实入口。"
                        "向用户确认是哪一个；确认后只用这里给出的网址，禁止按读音猜域名。",
            }
        return {
            "query": str(query), "found": False, "sites": [],
            "hint": "站点表未收录这个名称。禁止按读音猜域名、不要拼写域名，请让用户给出准确网址。",
        }
    return {
        "query": str(query), "found": True, "sites": found,
        "hint": "只用这里给出的官方网址导航；未收录的平台请向用户要准确网址，禁止按读音猜域名。",
    }
