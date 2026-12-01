"""v0.92.x 变异校验：SSRF 修复回归 + 本轮 6 个 bug 的关键判据，改坏必红。

铁律：真实改源码 → 跑对应测试 → 原文精确定位还原（不用 git restore、不用备份
文件覆盖）。每个变异对应一个真实会犯的错；判据必须翻红。

「还原干净」的判据是**源码逐字节比对**，不依赖测试能否跑绿：测试环境缺 Windows
组件（win32gui/pywinauto 等）时测试本身会红，但那与「源码有没有还原」无关。
早先用「还原后测试全绿」判还原，会在缺组件机器上假报「还原不干净」——已修正。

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


def verify_restored(originals):
    """逐字节比对所有变异目标文件与初始快照，返回不一致的路径列表。

    与测试环境无关：缺 Windows 组件只会让测试跑不起来，不影响源码是否还原。
    """
    return [path for path, text in originals.items() if read(path) != text]


def main():
    print("=" * 68)
    print("v0.92.x 变异校验（全红才是好测试）")
    print("=" * 68)
    ok_all = True
    # 变异前对全部目标文件拍原文快照，供结尾逐字节核验还原（不依赖测试环境）
    originals = {}
    for _name, path, _old, _new, _spec in MUTATIONS:
        if path not in originals:
            originals[path] = read(path)
    for name, path, old, new, spec in MUTATIONS:
        original = originals[path]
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
    dirty = verify_restored(originals)
    if dirty:
        print("[还原后] 不干净！以下文件与初始原文不一致：" + ", ".join(dirty))
        ok_all = False
    else:
        print(f"[还原后] 干净（{len(originals)} 个目标文件逐字节一致，与测试环境无关）")
    print("=" * 68)
    print("结论：" + ("全部变异都能被抓住，源码已完整还原" if ok_all
                     else "有变异没被抓住或源码还原不干净，需修判据"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
