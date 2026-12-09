"""v1.0.19 变异验证：日志隔离的每条判据都必须能抓住对应改坏。

M1 把 handler 挂回模块级 → 「import 不装 handler」「import 后写 0 字节」两条必须红。
M2 去掉幂等保护 → 「幂等」那条必须红。
M3 把 main() 里的安装调用删掉 → 静态兜底那条必须红（真行为判据抓不到，
   因为探针是直接调 _install_swallow_log_handler，不走 main()）。
M4 让 install 装完立刻把 handler 摘掉 → 「挂载后真写入」必须红。

还原一律写回原文 + 字节级核对，绝不用 git restore。
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
MAIN = ROOT / "main.py"
TESTS = "tests.test_log_isolation_v119"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "把 handler 挂回模块级（回到 v1.0.18 的污染状态）",
        "file": MAIN,
        "old": (
            '_swallow_logger.setLevel(_logging.WARNING)\n'
            '_swallow_logger.propagate = False\n'
        ),
        "new": (
            '_swallow_logger.setLevel(_logging.WARNING)\n'
            '_swallow_logger.propagate = False\n'
            '_h = _logging.FileHandler(os.path.join(_BASE, "app.log"), encoding="utf-8", delay=True)\n'
            '_h.setFormatter(_logging.Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(message)s"))\n'
            '_swallow_logger.addHandler(_h)\n'
        ),
        "tests": [
            f"{TESTS}.ImportMustNotTouchProductionLogTests.test_import_main_installs_no_file_handler",
            f"{TESTS}.ImportMustNotTouchProductionLogTests.test_warning_after_import_writes_nothing_to_production_log",
        ],
    },
    {
        "id": "M2",
        "desc": "去掉幂等保护（重复挂载会叠第二个 handler，日志写两遍）",
        "file": MAIN,
        "old": '    if _swallow_logger.handlers:\n        return False\n',
        "new": '    # MUTATION: 幂等保护被删\n',
        "tests": [
            f"{TESTS}.RealStartupStillLogsTests.test_install_is_idempotent",
        ],
    },
    {
        "id": "M3",
        "desc": "删掉 main() 入口的安装调用（真启动不再写日志）",
        "file": MAIN,
        "old": (
            '    # 真启动才装 app.log 处理器：测试/e2e 只 import main，绝不能往生产日志里灌桩告警。\n'
            '    _install_swallow_log_handler()\n'
        ),
        "new": '    # MUTATION: 入口安装调用被删\n',
        "tests": [
            f"{TESTS}.ModuleLevelHandlerIsGoneTests.test_install_call_present_in_main_entry",
        ],
    },
    {
        "id": "M4",
        "desc": "装完立刻摘掉 handler（留证据机制被修成哑巴）",
        "file": MAIN,
        "old": '        _swallow_logger.addHandler(handler)\n        return True\n',
        "new": (
            '        _swallow_logger.addHandler(handler)\n'
            '        _swallow_logger.removeHandler(handler)  # MUTATION: 装完就摘\n'
            '        return True\n'
        ),
        "tests": [
            f"{TESTS}.RealStartupStillLogsTests.test_warning_after_install_really_lands_in_file",
        ],
    },
]


def run_tests(test_ids):
    proc = subprocess.run(
        [PY, "-m", "pytest", *test_ids, "-q", "--no-header", "-p", "no:cacheprovider"],
        capture_output=True, text=True, timeout=900, cwd=str(ROOT),
    )
    return proc.returncode != 0, proc.stdout[-1500:]


def _baseline_targets():
    """把各条变异登记的测试 id 还原成目标测试文件——基线跑整份文件。

    工单要求基线跑「脚本自己的目标测试文件」；只跑 id 的话，往目标文件里
    新加的用例不在基线里，闸门会漏（破坏性验证就测不出来）。
    """
    files = []
    for mut in MUTATIONS:
        for test_id in mut["tests"]:
            head = test_id.split("::")[0]
            if not head.endswith(".py"):
                parts = head.split(".")
                head = ""
                for size in range(len(parts), 0, -1):
                    candidate = "/".join(parts[:size]) + ".py"
                    if (ROOT / candidate).exists():
                        head = candidate
                        break
                if not head:
                    head = test_id  # 认不出来就原样交给 pytest，让它自己报错
            if head not in files:
                files.append(head)
    return files


def main():
    # 开局基线闸门（照抄 v117/v114）：基线本身红（环境病/判据坏）时，每条变异
    # 都会显示「抓住」，那是假红。必须在任何变异注入、任何源码修改之前跑；
    # 基线不绿直接拒跑，不输出任何 RED/MISS 变异结论。
    baseline_targets = _baseline_targets()
    try:
        baseline_red, baseline_tail = run_tests(baseline_targets)
    except RuntimeError as exc:
        print("基线不绿，变异无意义，先修判据（判据没跑起来：%s）" % exc)
        return 2
    baseline_rc = 1 if baseline_red else 0
    print("基线 %s returncode=%d（应为 0）" % (baseline_targets, baseline_rc))
    if baseline_rc != 0:
        print("基线不绿，变异无意义，先修判据")
        print(baseline_tail[-1500:])
        return 2

    original = MAIN.read_bytes()
    results = []
    try:
        for m in MUTATIONS:
            src = MAIN.read_text(encoding="utf-8")
            n = src.count(m["old"])
            assert n == 1, f"{m['id']} 锚命中 {n} 次（必须恰为 1）"
            MAIN.write_text(src.replace(m["old"], m["new"], 1), encoding="utf-8")

            red, tail = run_tests(m["tests"])
            results.append((m["id"], m["desc"], red))
            print(f"{'RED  OK' if red else 'MISS!!'} {m['id']} {m['desc']}")
            if not red:
                print("  判据没变红：", tail[-600:])

            # 还原：写回原文 + 字节级核对
            MAIN.write_bytes(original)
            assert MAIN.read_bytes() == original, f"{m['id']} 还原不干净"
    finally:
        MAIN.write_bytes(original)

    # 还原后必须复绿
    all_ids = [t for m in MUTATIONS for t in m["tests"]]
    green, tail = run_tests(all_ids)
    print(f"\n还原后全绿: {green}")
    if not green:
        print(tail[-1200:])

    missed = [r for r in results if not r[2]]
    print(f"\n变异 {len(results) - len(missed)}/{len(results)} 全红")
    return 1 if (missed or not green) else 0


if __name__ == "__main__":
    sys.exit(main())
