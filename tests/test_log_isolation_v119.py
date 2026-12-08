"""v1.0.19 判据：测试不得污染生产日志 app.log。

背景（实测）：`main.py` 早先把吞异常 logger 的 FileHandler 挂在**模块级**，
任何 `import main`（测试、e2e 脚本）都会打开生产日志文件 `app.log`。
实测当时那份 app.log 667 行里 **602 行是测试桩告警**（server=srv / tool=x /
simulated Invoke failure），真实生产告警 **0 条** —— 大哥真机出问题时翻的
日志被噪声淹没，等于这套「留证据」机制白装。

判据抓的是**真行为**，不是源码字符串：
- 干净子进程里 import main + 真发一条 warning → 生产 app.log 必须 0 字节增长；
- 真启动路径 `_install_swallow_log_handler()` 必须真把告警写进文件；
- 重复挂载必须幂等（否则日志写两遍）。

改坏必红：把 handler 挂回模块级、去掉幂等、把安装调用从 main() 里删掉，
下面都有对应用例会红。
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

# 子进程里跑：隔离 handler 全局状态，避免本进程已装 handler 造成假绿。
_PROBE = r'''
import os, sys, pathlib
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, {root!r})
tmp = pathlib.Path({tmp!r})
log = tmp / "app.log"

import main
# 关键：把 _BASE 指向临时目录。否则探针自己就会往生产 app.log 写 PROBE 行
# ——判据自己犯它要防的病（实测第一版就这么污染了 10 行）。
main._BASE = str(tmp)
before = log.stat().st_size if log.exists() else 0

n_after_import = len(main._swallow_logger.handlers)

# 真发一条告警（不是读源码，是走 logging 真实链路）
main._swallow_logger.warning("PROBE-import")
grew_on_import = (log.stat().st_size if log.exists() else 0) - before

installed = main._install_swallow_log_handler()
n_after_install = len(main._swallow_logger.handlers)
again = main._install_swallow_log_handler()
n_after_again = len(main._swallow_logger.handlers)

before2 = log.stat().st_size if log.exists() else 0
main._swallow_logger.warning("PROBE-installed")
grew_after_install = (log.stat().st_size if log.exists() else 0) - before2

print("RESULT", n_after_import, grew_on_import, int(bool(installed)), n_after_install,
      int(bool(again)), n_after_again, grew_after_install)
'''


def _run_probe():
    """在干净子进程里跑探针，返回 7 个整数。"""
    with tempfile.TemporaryDirectory() as tmp:
        code = _PROBE.format(root=str(ROOT), tmp=tmp)
        proc = subprocess.run(
            [PY, "-c", code], capture_output=True, text=True, timeout=180, cwd=str(ROOT)
        )
        if proc.returncode != 0:
            raise AssertionError(f"探针子进程失败：{proc.stderr[-2000:]}")
        line = [ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT")]
        if not line:
            raise AssertionError(f"探针无 RESULT 行：{proc.stdout[-1000:]}")
        return [int(x) for x in line[0].split()[1:]]


class ImportMustNotTouchProductionLogTests(unittest.TestCase):
    """import main 绝不能往生产 app.log 里写东西。"""

    def test_import_main_installs_no_file_handler(self):
        n_after_import = _run_probe()[0]
        self.assertEqual(
            n_after_import, 0,
            "import main 后 logger 已带 handler —— 测试会往生产 app.log 灌桩告警",
        )

    def test_warning_after_import_writes_nothing_to_production_log(self):
        grew = _run_probe()[1]
        self.assertEqual(
            grew, 0,
            f"仅 import main 后发一条 warning，生产 app.log 竟增长 {grew} 字节 —— 污染未修",
        )


class RealStartupStillLogsTests(unittest.TestCase):
    """真启动路径必须仍然把吞掉的异常写进 app.log（不能修过头变成哑巴）。"""

    def test_install_returns_true_and_attaches_one_handler(self):
        vals = _run_probe()
        installed, n = vals[2], vals[3]
        self.assertEqual(installed, 1, "首次挂载应返回 True")
        self.assertEqual(n, 1, f"挂载后应恰好 1 个 handler，实测 {n}")

    def test_warning_after_install_really_lands_in_file(self):
        grew = _run_probe()[6]
        self.assertGreater(
            grew, 0,
            "挂载后发 warning，app.log 必须真增长 —— 修过头会把留证据机制修没了",
        )

    def test_install_is_idempotent(self):
        vals = _run_probe()
        again, n = vals[4], vals[5]
        self.assertEqual(again, 0, "重复挂载应返回 False")
        self.assertEqual(n, 1, f"重复挂载后 handler 数应仍为 1（否则日志写两遍），实测 {n}")


class ModuleLevelHandlerIsGoneTests(unittest.TestCase):
    """静态兜底：模块级不得再出现往 app.log 装 handler 的代码。

    这条是弱判据（靠源码），只作兜底；上面的真行为判据才是主力。
    """

    def test_no_module_level_file_handler_for_app_log(self):
        src = (ROOT / "main.py").read_text(encoding="utf-8")
        # 模块级（缩进为 0 的行）不得直接 FileHandler(...app.log...)
        for i, line in enumerate(src.splitlines(), 1):
            if "FileHandler" in line and "app.log" in line:
                self.assertTrue(
                    line.startswith((" ", "\t")),
                    f"main.py:{i} 在模块级直接装 app.log 处理器：{line.strip()}",
                )

    def test_install_call_present_in_main_entry(self):
        src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn(
            "_install_swallow_log_handler()", src,
            "main() 入口必须调用 _install_swallow_log_handler()，否则真启动也不写日志",
        )


if __name__ == "__main__":
    unittest.main()
