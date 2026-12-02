"""v0.80.0 变异必红检查（联网检索：SSRF 拦截 / URL 校验 / 解析 / 降级）。

每个变异点：备份 → 改坏源码 → 跑对应判据测试必须返回非 0 → 还原 → 跑测试必须绿。
脚本自行还原，绝不用 git restore（避免误伤其它改动）。
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

# (文件, 备份后缀, 原串, 改坏串, 判据测试模块, 说明)
MUTATIONS = [
    # ---- SSRF 拦截 ----
    ("app/web_tools.py", ".bak-v080a1",
     "    if literal is not None:\n"
     "        if not _is_public_ip(literal):\n"
     '            raise ValueError("拒绝访问内网或本机地址")\n'
     "    elif not all(_is_public_ip(ip) for ip in addresses):\n"
     '        raise ValueError("拒绝访问内网或本机地址")\n'
     '    return text\n',
     "    if literal is not None:\n"
     "        if False:\n"
     '            raise ValueError("拒绝访问内网或本机地址")\n'
     "    elif not all(_is_public_ip(ip) for ip in addresses):\n"
     '        raise ValueError("拒绝访问内网或本机地址")\n'
     '    return text\n',
     "tests.test_web_tools",
     "A1 字面量内网 IP 拦截失效（127.0.0.1 被放行）"),
    ("app/web_tools.py", ".bak-v080a2",
     '    if parsed.scheme not in ("http", "https") or not parsed.hostname:\n'
     '        raise ValueError("只支持 http 或 https 网址")\n',
     '    if False:\n'
     '        raise ValueError("只支持 http 或 https 网址")\n',
     "tests.test_web_tools",
     "A2 非 http(s) 协议拦截失效（file:// 被放行）"),
    ("app/web_tools.py", ".bak-v080a3",
     '    if parsed.username or parsed.password:\n'
     '        raise ValueError("网址中不能带账号密码")\n',
     '    if False:\n'
     '        raise ValueError("网址中不能带账号密码")\n',
     "tests.test_web_tools",
     "A3 URL 账号密码拦截失效"),
    ("app/web_tools.py", ".bak-v080a4",
     # web_tools 里有两个函数（_assert_public_url / _pin_resolved）都做 DNS 结果校验，
     # 原文不唯一。带上下面的 pinned_ip 行钉在 _pin_resolved 那一处。
     "    if not all(_is_public_ip(ip) for ip in addresses):\n"
     '        raise ValueError("拒绝访问内网或本机地址")\n'
     "    pinned_ip = addresses[0]\n",
     "    if False:  # MUTATION\n"
     '        raise ValueError("拒绝访问内网或本机地址")\n'
     "    pinned_ip = addresses[0]\n",
     "tests.test_web_tools",
     "A4 域名解析 IP 校验失效（DNS 指向内网被放行）"),
    # ---- 解析与正文提取 ----
    ("app/web_tools.py", ".bak-v080b1",
     '        if not title or not url.startswith(("http://", "https://")):\n'
     "            continue\n",
     "        if False:\n"
     "            continue\n",
     "tests.test_web_tools",
     "B1 结果 URL 校验失效（相对链接漏进结果）"),
    ("app/web_tools.py", ".bak-v080b2",
     "    for tag in soup(list(_DROP_TAGS)):\n"
     "        tag.decompose()\n",
     "    for tag in []:\n"
     "        tag.decompose()\n",
     "tests.test_web_tools",
     "B2 正文去噪失效（脚本/导航混进正文）"),
    ("app/web_tools.py", ".bak-v080b3",
     "    truncated = len(text) > max_chars\n"
     "    if truncated:\n"
     "        text = text[:max_chars]\n",
     "    truncated = False\n",
     "tests.test_web_tools",
     "B3 正文截断失效（超长正文不截断）"),
    # ---- 降级 ----
    ("app/web_tools.py", ".bak-v080c1",
     '    except RuntimeError as exc:\n'
     '        return {"ok": False, "error": str(exc), "query": text, "results": []}\n',
     "    except RuntimeError as exc:\n"
     '        raise exc\n',
     "tests.test_web_tools",
     "C1 检索依赖缺失时抛异常而非结构化降级"),
]


def run_test(module):
    return subprocess.run(
        [PY, "-m", "unittest", module], cwd=ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode


def main():
    results = []
    for rel, bak, old, new, test_module, desc in MUTATIONS:
        path = os.path.join(ROOT, rel)
        backup = path + bak
        if os.path.exists(backup):
            print(f"FAIL {desc}: 备份已存在 {backup}")
            return 1
        with open(path, "r", encoding="utf-8") as f:
            original = f.read()
        if old not in original:
            print(f"FAIL {desc}: 注入点未找到")
            return 1
        shutil.copy2(path, backup)
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(original.replace(old, new, 1))
            red = run_test(test_module)
            with open(path, "w", encoding="utf-8") as f:
                f.write(original)
            green = run_test(test_module)
            ok = red != 0 and green == 0
            results.append(ok)
            print(f"{'OK  ' if ok else 'FAIL'} {desc}: red={red} green={green}")
        finally:
            if os.path.exists(backup):
                if not os.path.exists(path):
                    shutil.copy2(backup, path)
                os.remove(backup)
    passed = sum(results)
    print(f"\n{passed}/{len(results)} mutations detected")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
