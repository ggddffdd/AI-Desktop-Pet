"""变异校验公共工具：让"红"是可信的红，"不可用"不会被当成"红"。

## 为什么需要它

每个 `mutation_check_v*.py` 都在做同一件事：改源码 → 跑测试 → 还原 → 看红没红。
但"没绿"其实有三种完全不同的含义，早期脚本把它们混在一起报「红(期望)」：

| 真实情况 | pytest 退出码 | 早期脚本的判定 |
|---|---|---|
| 测试全部通过 | 0 | 绿 |
| **测试真的有断言失败** | **1** | 红 ✅ |
| **测试收集/导入就崩了**（缺 libEGL、缺 DLL、插件报错） | **2 / 3** | 也报红 ❌ 假的 |
| **一个测试都没收集到**（路径写错、类名改名） | **5** | 也报红 ❌ 假的 |

后两种必须报「环境不可用 / 用例不存在」，否则**变异脚本会变成一台自我安慰机器**：
只要环境一坏，每条变异都"红"，结论照样"全部变异都能被抓住"。

## 另一个隐蔽缺陷：结论行取错了

实测 `pytest -q` 的**最后一行是非空输出永远是 warning**：

```
........                                        [100%]
=============================== warnings summary ===============================
  ...RequestsDependencyWarning: urllib3 ... doesn't match a supported version!
    warnings.warn(...)
-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
9 passed, 1 warning in 17.51s
```

`tail[-1]` 拿到的是 `warnings.warn(PytestDeprecationWarning...`)——
v0.99 脚本报出来的每条结论都是这一行，等于**结论字段从来没信息量**。
本模块用正则从输出里捞真正的 `N passed / N failed / N error` 行。

## 用法

    from _mutation_harness import Harness, Mutation

    h = Harness(title="v0.99.0 变异校验", spec="tests/test_chat_files.py")
    h.run([
        Mutation("1 塞回 wait 死等", CHAT, old, new),
        ...
    ])
    return h.exit_code()
"""
import os
import re
import subprocess
import sys

# pytest 退出码语义（官方文档 + 实测）
OK = 0            # 全部通过
FAILED = 1        # 有用例失败 —— 这才是"变异被抓住"
INTERRUPTED = 2   # 被中断 / 内部错误 / 收集失败
INTERNAL = 3      # 内部错误
NO_TESTS = 4      # 用法错误
NO_COLLECTED = 5  # 一个用例都没收集到

#: 这些状态说明「测试根本没跑起来」，红了也不算数
UNUSABLE = {INTERRUPTED, INTERNAL, NO_COLLECTED, NO_TESTS}

_SUMMARY_RE = re.compile(
    r"(?:\d+\s+(?:passed|failed|error|errors|skipped|xfailed|xpassed|warning|warnings)"
    r"|no tests ran|errors? during collection|ERROR)"
)


def summary_line(output):
    """从 pytest 输出里捞出真正的结论行。

    优先取 `N passed, M failed in ...` 这种汇总行；退而求其次取含收集错误信息
    的行；都没有就返回空串（不要拿 warning 行凑数——那会让报告看起来有信息，
    实际全是噪声）。
    """
    lines = [ln.strip() for ln in (output or "").splitlines() if ln.strip()]
    best = ""
    for ln in lines:
        if re.search(r"\b\d+ (passed|failed|error|errors)\b", ln):
            best = ln          # 越靠后越可能是最终汇总
        if " in " in ln and re.search(r"\d+ (passed|failed|error|errors|skipped)", ln):
            best = ln
    if best:
        return best
    for ln in lines:
        if re.search(r"errors? during collection|no tests ran|INTERNALERROR", ln, re.I):
            return ln
    return ""


#: 环境不可用的诊断表：**按特异性从强到弱**排，先判真实异常类型，再退到关键词。
#: 之前把 "libegl" 排在前面，导致一个 `import libegl_absent_xyz` 的普通导入错误
#: 被误报成「Qt 平台插件加载失败」——诊断要说实话，否则误导排查方向。
_DIAGNOSES = (
    # (正则, 说明) —— 越明确的原因放越前
    (r"ModuleNotFoundError: No module named '([\w.]+)'", "缺模块：{0}"),
    (r"could not load the qt platform plugin|qt\.qpa\.\w+", "Qt 平台插件加载失败（常见于缺 libEGL）"),
    (r"ImportError: ([^\n]{0,80})", "导入错误：{0}"),
    (r"errors? during collection", "测试收集阶段就报错（多半是缺依赖/环境）"),
    (r"no tests ran", "一个测试都没收集到"),
    (r"INTERNALERROR", "pytest 内部错误"),
    (r"libegl", "缺 libEGL"),
)


def _diagnose(output):
    """从失败输出里给出**最具体**的原因，判断不出来就返回空串（不瞎猜）。"""
    low = (output or "")
    for pattern, template in _DIAGNOSES:
        m = re.search(pattern, low, re.I)
        if m:
            groups = [g for g in (m.groups() or ()) if g]
            try:
                return template.format(*groups) if groups else template
            except (IndexError, KeyError):
                return template
    return ""


class Mutation:
    """一条变异：把 `old` 换成 `new`（必须唯一命中）。"""

    def __init__(self, name, path, old, new):
        self.name = name
        self.path = path
        self.old = old
        self.new = new

    def locate(self, source):
        """返回命中次数。0 = 锚文本过时，>1 = 锚文本不唯一，都不是有效变异。"""
        return source.count(self.old)


class Harness:
    """跑一组变异，如实区分「红 / 绿 / 不可用 / 不存在」。"""

    def __init__(self, title, spec, env=None, timeout=300, py=None):
        self.title = title
        self.spec = spec
        self.py = py or sys.executable
        self.timeout = timeout
        self.env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        if env:
            self.env.update(env)
        self.root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.results = []      # [(name, status, detail)] status: red/green/unusable/skip
        self._originals = {}

    # ---------- 文件 ----------
    def _read(self, path):
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read()

    def _write(self, path, text):
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)

    # ---------- 跑测试 ----------
    def run_tests(self):
        """返回 (code, 输出, 结论行)。"""
        proc = subprocess.run(
            [self.py, "-m", "pytest"] + self.spec.split()
            + ["-q", "--no-header", "-p", "no:cacheprovider"],
            cwd=self.root, capture_output=True, text=True,
            timeout=self.timeout, env=self.env,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode, out, summary_line(out)

    def classify(self, code):
        """退出码 → red / green / unusable。"""
        if code == OK:
            return "green"
        if code == FAILED:
            return "red"
        return "unusable"

    # ---------- 基线闸门 ----------
    def check_baseline(self):
        """先确认「不改任何东西时测试是绿的」。

        两道闸门缺一不可：
        - 基线必须**绿**：否则后面任何"红"都不知是变异造成的还是本来就红；
        - 基线不能是**不可用**：libEGL/DLL 这类环境下测试压根没跑起来，
          此时所有变异都会"红"，但那跟变异无关。

        返回 (可用?, 说明)。不可用时调用方应直接中止，**不要**继续跑变异。
        """
        code, out, summary = self.run_tests()
        kind = self.classify(code)
        if kind == "unusable":
            hint = _diagnose(out)
            return False, "基线不可用（exit=%d%s）：%s" % (
                code, ("，" + hint) if hint else "", summary or "无结论行")
        if kind == "red":
            return False, "基线就是红的（exit=%d）：%s —— 先修好再跑变异" % (
                code, summary or "无结论行")
        return True, "基线绿：%s" % (summary or "0 failed")

    # ---------- 主流程 ----------
    def run(self, mutations):
        print("=" * 68)
        print(self.title)
        print("=" * 68)

        usable, message = self.check_baseline()
        print("[基线] %s" % message)
        if not usable:
            print("=" * 68)
            print("结论：环境不可用/基线不绿，本轮变异未执行（不产出任何'红'的结论）")
            return self
        print("")

        for mute in mutations:
            if mute.path not in self._originals:
                self._originals[mute.path] = self._read(mute.path)
            original = self._originals[mute.path]

            hits = mute.locate(original)
            if hits != 1:
                reason = "锚文本过时（0 次命中）" if hits == 0 else "锚文本不唯一（%d 次命中）" % hits
                print("[SKIP] %s：%s" % (mute.name, reason))
                print("       锚文本首行：%r" % mute.old.splitlines()[0][:70])
                self.results.append((mute.name, "skip", reason))
                continue

            self._write(mute.path, original.replace(mute.old, mute.new, 1))
            try:
                code, out, summary = self.run_tests()
            finally:
                self._write(mute.path, original)

            kind = self.classify(code)
            detail = summary or ("exit=%d" % code)
            if kind == "red":
                print("[红(期望)] %s :: %s" % (mute.name, detail))
            elif kind == "green":
                print("[绿(预期红!)] %s :: %s —— 改坏了测试还是绿的，判据不够用"
                      % (mute.name, detail))
            else:
                print("[环境不可用] %s :: exit=%d %s" % (mute.name, code, detail))
                print("       这条红不算数：测试根本没跑起来，与变异无关")
            self.results.append((mute.name, kind, detail))

        # 还原核对：源码逐字节比对，与测试环境无关
        dirty = [p for p, text in self._originals.items() if self._read(p) != text]
        print("=" * 68)
        if dirty:
            print("[还原后] 不干净：" + ", ".join(dirty))
        else:
            print("[还原后] 干净（%d 个目标文件逐字节一致）" % len(self._originals))
        return self

    def counts(self):
        c = {"red": 0, "green": 0, "unusable": 0, "skip": 0}
        for _, status, _ in self.results:
            c[status] = c.get(status, 0) + 1
        return c

    def exit_code(self):
        """0 只在「每条变异都真的红了、且一条都没跳过」时返回。"""
        c = self.counts()
        return 0 if (c["red"] == len(self.results) and self.results) else 1

    def verdict(self):
        c = self.counts()
        total = len(self.results)
        if not total:
            return "没有可执行的变异（全部跳过或基线不可用）"
        parts = []
        if c["red"] == total:
            return "全部 %d 条变异都能被抓住，源码已完整还原" % total
        if c["green"]:
            parts.append("%d 条改坏仍是绿（判据不足）" % c["green"])
        if c["unusable"]:
            parts.append("%d 条因环境不可用未验证" % c["unusable"])
        if c["skip"]:
            parts.append("%d 条锚文本过时被跳过" % c["skip"])
        return "红 %d/%d；%s —— 需修判据或更新锚文本" % (c["red"], total, "；".join(parts))

    def report(self):
        print("=" * 68)
        print("结论：%s" % self.verdict())
        return self
