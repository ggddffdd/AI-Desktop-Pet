"""v0.92.x 变异校验：SSRF 修复回归 + 本轮 6 个 bug 的关键判据，改坏必红。

铁律：真实改源码 → 跑对应测试 → 原文精确定位还原（不用 git restore、不用备份
文件覆盖）。每个变异对应一个真实会犯的错；判据必须翻红。

覆盖：
- v0.92.1 修复的回归：assert_hostname 不注入 / 换回失效的 requests-toolbelt /
  _get 不挂 adapter（三条都对应 web_tools 判据）
- v0.92.0 的 bug1 全文检索 executemany、bug2 窗口唯一性、bug3 文档权限闸
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
WEB = os.path.join(ROOT, "app", "web_tools.py")
UI = os.path.join(ROOT, "app", "ui_actions.py")
CAP = os.path.join(ROOT, "app", "capabilities.py")
IDX = os.path.join(ROOT, "app", "file_index.py")
TEST_WEB = "tests/test_web_tools.py"
TEST_UI = "tests/test_desktop_control.py"
TEST_CAP = "tests/test_document_creator.py"
TEST_IDX = "tests/test_content_index.py tests/test_file_index.py"


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def run_tests(spec):
    proc = subprocess.run(
        [PY, "-m", "pytest"] + spec.split() + ["-q", "--no-header", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen",
                 AI_DESKTOP_PET_SKIP_LIVE_NET="1"),  # 变异跑离线判据，真网另行验证
    )
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-1:] or [""]
    return proc.returncode == 0, tail[0]


MUTATIONS = [
    # ===== v0.92.1 本次修复的回归（核心）=====
    # 1. 建池时不注入 assert_hostname → 退回"按 IP 校验证书"，https 全挂。
    ("1 建池不注入 assert_hostname", WEB,
     '        pool_kwargs["assert_hostname"] = self._verify_hostname\n'
     '        return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)',
     '        return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)',
     TEST_WEB),
    # 2. 代理路径不注入 → 走代理时证书校验退回按 IP。
    ("2 代理不注入 assert_hostname", WEB,
     '        proxy_kwargs["assert_hostname"] = self._verify_hostname\n'
     '        return super().proxy_manager_for(proxy, **proxy_kwargs)',
     '        return super().proxy_manager_for(proxy, **proxy_kwargs)',
     TEST_WEB),
    # 3. 挂回已证实失效的 requests-toolbelt adapter。
    ("3 挂回失效的 toolbelt adapter", WEB,
     '    session.mount("https://", _PinnedCertAdapter(verify_hostname))',
     '    from requests_toolbelt.adapters.host_header_ssl import HostHeaderSSLAdapter\n'
     '    session.mount("https://", HostHeaderSSLAdapter())',
     TEST_WEB),
    # ===== v0.92.0 的 bug 判据 =====
    # 4. 窗口唯一性校验砍掉 → 多个同名窗口时返回第一个（可能点错）。
    ("4 窗口唯一性校验砍掉", UI,
     '    return found[0] if len(found) == 1 else None',
     '    return found[0] if found else None',
     TEST_UI),
    # 5. 文档权限闸漏掉 _CREATE_DOC_ACTIONS（check_toggle 处）。
    ("5 文档权限闸漏判", CAP,
     '        if name in (_FILE_OPS_ACTIONS | _CREATE_DOC_ACTIONS) and not self.allow_file_write:',
     '        if name in _FILE_OPS_ACTIONS and not self.allow_file_write:',
     TEST_CAP),
    # 6. 全文检索清理失效索引用回 execute（参数元组列表 → ProgrammingError）。
    ("6 executemany 改回 execute", IDX,
     '                self._conn.executemany(\n'
     '                    "DELETE FROM doc_chunks WHERE path=?", [(p,) for p in missing]\n'
     '                )',
     '                self._conn.execute("DELETE FROM doc_chunks WHERE path=?", [(p,) for p in missing])',
     TEST_IDX),
]


def main():
    print("=" * 68)
    print("v0.92.x 变异校验（全红才是好测试）")
    print("=" * 68)
    ok_all = True
    for name, path, old, new, spec in MUTATIONS:
        original = read(path)
        if original.count(old) != 1:
            print(f"[SKIP] {name}：原文定位失败/不唯一（{original.count(old)} 次）")
            ok_all = False
            continue
        write(path, original.replace(old, new, 1))
        try:
            passed, tail = run_tests(spec)
        finally:
            write(path, original)          # 精确还原原文
        status = "红(期望)" if not passed else "绿(预期红!)"
        print(f"[{status}] {name} :: {tail}")
        if passed:
            ok_all = False
    print("=" * 68)
    passed, tail = run_tests(TEST_WEB + " " + TEST_UI + " " + TEST_CAP + " " + TEST_IDX)
    print(f"[还原后] {'绿' if passed else '红!'} :: {tail}")
    print("=" * 68)
    print("结论：" + ("全部变异都能被抓住，测试有效" if ok_all and passed
                     else "有变异没被抓住或还原不干净，需修判据"))
    return 0 if (ok_all and passed) else 1


if __name__ == "__main__":
    sys.exit(main())
