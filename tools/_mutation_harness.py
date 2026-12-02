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

#: Windows 下进程被 C 运行库 abort() 结束时的退出码（0xC0000409 =
#: STATUS_STACK_BUFFER_OVERRUN）。**实测它会盖掉 pytest 原本的 0/1**：
#: 用例已经跑完、结论行写着 `1 failed`，但解释器退出阶段因残留 QThread 未回收
#: 而 abort，于是 `returncode` 变成 3221226505。这时如果只按退出码判，
#: 一条真实抓住的变异会被误报成「环境不可用」——必须先看输出里的汇总行。
CRASH_CODES = {0xC0000409, 0xC0000005, 0xC00000FD}

_SUMMARY_RE = re.compile(
    r"(?:\d+\s+(?:passed|failed|error|errors|skipped|xfailed|xpassed|warning|warnings)"
    r"|no tests ran|errors? during collection|ERROR)"
)

#: 项目根目录（本文件在 tools/ 下）
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


def _module_to_path(head):
    """`tests/test_x.py` / `tests.test_x` / `tests.test_x.py` → `tests/test_x.py`。"""
    if "/" in head or "\\" in head:
        return head
    # 已经带 .py 后缀的：先把后缀去掉再按点拆，避免把 ".py" 拆成 "/py"
    stem = head[:-3] if head.endswith(".py") else head
    return stem.replace(".", "/") + ".py"


def _to_pytest_specs(spec):
    """把老脚本写的 spec 转成 pytest 能吃的形式。

    老脚本用 unittest 风格的点分名：`tests.test_x.Class.method`。
    **pytest 收到点分模块名会直接 exit=4（一个用例都没跑）**，实测：
        pytest tests.test_v049_elevation   → exit=4, "no tests ran"
        pytest tests/test_v049_elevation.py → exit=0, 48 passed
    所以必须把模块部分换成路径，类名/方法名保留（pytest 支持 `路径::Class::method`）。

    已经是 `路径.py::Class::method` 或 `tools/e2e_x.py::...` 的原样保留。
    """
    out = []
    for token in (spec or "").split():
        if "::" in token:
            head, tail = token.split("::", 1)
            out.append(_module_to_path(head) + "::" + tail.replace(".", "::"))
            continue
        if token.endswith(".py") or "/" in token or "\\" in token:
            out.append(token)
            continue
        parts = token.split(".")
        # 从最长前缀开始试，找到「换成路径后真存在」的那个模块
        found = None
        for i in range(len(parts), 0, -1):
            cand = "/".join(parts[:i]) + ".py"
            if os.path.isfile(os.path.join(_ROOT, cand)):
                found = (cand, parts[i:])
                break
        if not found:
            out.append(token)
            continue
        path, tail = found
        out.append(path + ("::" + "::".join(tail) if tail else ""))
    return " ".join(out)


class Mutation:
    """一条变异：把 `old` 换成 `new`（必须唯一命中）。

    `spec` 可选：老脚本里每条变异都有自己的目标测试（`{"tests": [...]}` 或
    元组最后一列），粒度比「整个测试文件」细得多。传入后 harness 会按这条变异
    自己的 spec 跑基线、跑变异，**不同变异之间互不干扰**——否则一条变异的红会
    把另一条的基线染红，两种结论都不可信。
    """

    def __init__(self, name, path, old, new, spec=None):
        self.name = name
        self.path = path
        self.old = old
        self.new = new
        self.spec = spec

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

    def _resolve(self, mute):
        """把登记路径按共有定位器重新解析；解析不出唯一目标就返回 None。

        为什么不直接用登记路径：`app/ai_client.py` 被拆成 `app/brain/*` 之后，
        大量老脚本的 `file` 字段只是历史登记，原文早已搬走。老脚本靠
        `_mutation_locate.resolve_mutation_path` 自动重定位，harness 也必须走同一条
        逻辑，否则同一份 MUTATIONS 在两边跑出不同结果。
        """
        try:
            from _mutation_locate import resolve_mutation_path
        except ImportError:  # 兜底：定位器不可用时退回登记路径
            return os.path.join(self.root, mute.path)
        registered = os.path.join(self.root, mute.path)
        try:
            text = self._read(registered)
        except OSError:
            text = None
        if text is not None and text.count(mute.old) == 1:
            return registered
        moved = resolve_mutation_path(self.root, mute.path, mute.old)
        try:
            body = self._read(moved)
        except OSError:
            return None
        return moved if body.count(mute.old) == 1 else None

    def _write(self, path, text):
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)

    # ---------- 源码洁净度守卫 ----------
    _PROTECTED_PREFIX = os.path.join("app", "")

    def _git_dirty(self):
        """返回被 git 认为有内容改动的 app/ 文件列表（行尾假 M 会自动排除）。"""
        try:
            proc = subprocess.run(
                ["git", "diff", "--numstat", "--", "app"],
                cwd=self.root, capture_output=True, text=True, timeout=60,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        dirty = []
        for line in (proc.stdout or "").splitlines():
            parts = line.split("\t")
            if len(parts) >= 3 and parts[2].strip():
                dirty.append(parts[2].strip())
        return dirty

    def check_sources_clean(self):
        """跑变异前先确认 app/ 没有未提交的真实改动。

        **这条守卫是踩过大坑加上的**：`_originals` 缓存的是"第一次读到的内容"。
        如果某次运行中途被杀（Ctrl-C、超时 SIGTERM），`finally` 不会执行，
        文件就留在被改坏的状态；**下一次**运行时缓存记下的是已改坏的版本，
        于是它"还原"成了改坏的版本 —— 源码污染会跨运行传播，越跑越脏。

        所以基准不能只信内存缓存，必须先用 git 核验源码是干净的。
        发现脏就中止，绝不继续变异（否则等于在污染的源码上叠加变异）。

        放行通道：`AI_DESKTOP_PET_ALLOW_DIRTY=app/x.py,app/y.py`。
        用于「我正在改这个产品文件、同时要跑别的组的变异」——只放行**点名**
        的文件，其余照旧中止。守卫不能为了跑得顺就被整体关掉。
        """
        dirty = self._git_dirty()
        if dirty is None:
            # 不是 git 仓库或 git 不可用：无法核验，但也不能假装没事
            print("[源码守卫] 无法通过 git 核验（不是仓库或 git 不可用），跳过检查")
            return True
        allowed = {
            item.strip().replace("\\", "/")
            for item in os.environ.get("AI_DESKTOP_PET_ALLOW_DIRTY", "").split(",")
            if item.strip()
        }
        if allowed:
            skipped = [p for p in dirty if p.replace("\\", "/") in allowed]
            dirty = [p for p in dirty if p.replace("\\", "/") not in allowed]
            if skipped:
                print("[源码守卫] 已按环境变量放行：%s（其余文件照旧核验）"
                      % ", ".join(skipped))
        if dirty:
            print("[源码守卫] ✗ 以下文件有未提交改动，先处理干净再跑变异：")
            for path in dirty:
                print("           %s" % path)
            print("           继续跑会在污染源码上叠加变异，结论不可信。已中止。")
            return False
        print("[源码守卫] ✓ app/ 无未提交改动（行尾差异不计）")
        return True

    # ---------- 跑测试 ----------
    def run_tests(self, spec=None):
        """返回 (code, 输出, 结论行)。spec 为空时用构造时的全局 spec。"""
        target = (spec or self.spec or "").split()
        proc = subprocess.run(
            [self.py, "-m", "pytest"] + target
            + ["-q", "--no-header", "-p", "no:cacheprovider"],
            cwd=self.root, capture_output=True, text=True,
            timeout=self.timeout, env=self.env,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode, out, summary_line(out)

    def classify(self, code, output=""):
        """退出码 → red / green / unusable。

        **崩溃码要按输出救回来**：Windows 上 QThread 没回收时解释器退出会 abort，
        退出码变成 0xC0000409，但用例其实已经跑完、汇总行明明白白写着
        `1 failed` / `5 passed`。只看退出码会把这两种情况都判成"环境不可用"，
        于是「变异被抓住」被抹成「无法判定」，「基线绿」被抹成「基线不可用」。
        所以遇到崩溃码先看汇总行，判得出来就以汇总行为准。
        """
        if code in CRASH_CODES and output:
            if re.search(r"\b[1-9]\d* (failed|error|errors)\b", output):
                return "red"
            if re.search(r"\b\d+ passed\b", output) and not re.search(
                    r"\b[1-9]\d* (failed|error|errors)\b", output):
                return "green"
        if code == OK:
            return "green"
        if code == FAILED:
            return "red"
        return "unusable"

    # ---------- 基线闸门 ----------
    def check_baseline(self, spec=None):
        """先确认「不改任何东西时测试是绿的」。

        两道闸门缺一不可：
        - 基线必须**绿**：否则后面任何"红"都不知是变异造成的还是本来就红；
        - 基线不能是**不可用**：libEGL/DLL 这类环境下测试压根没跑起来，
          此时所有变异都会"红"，但那跟变异无关。

        返回 (可用?, 说明)。不可用时调用方应直接中止，**不要**继续跑变异。
        """
        code, out, summary = self.run_tests(spec)
        kind = self.classify(code, out)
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

        # 第一道闸门：源码必须干净。跑之前就把污染拦掉，避免"在脏源码上叠变异"。
        if not self.check_sources_clean():
            self.results.append(("<源码守卫>", "unusable", "源码有未提交改动"))
            return self

        # 老脚本用 unittest 的点分模块名（tests.test_x.Class.method），pytest 直接吃
        # 会 exit=4（一个用例都没跑）。这里统一换成路径式写法。
        prepared = []
        for mute in mutations:
            spec = mute.spec or self.spec
            specs = _to_pytest_specs(spec) if spec else ""
            prepared.append([mute, specs])

        # ---- 基线：先合并跑一次（省时间），红了才按组合细分 ----
        # 之前是「所有变异的目标合并跑一次基线，红了就整批中止」。问题是：只要
        # 有**一条**目标用例本身早就红了（比如 v015 那条依赖真实 QThread 的老 e2e，
        # 在 offscreen 下线程不启动），整批几十条变异全部作废——这跟"环境一坏每条
        # 都红"是同一个病的反面。正确做法是分组：哪组红，只废那一组。
        # 但逐组跑太慢（v015 五条变异五组基线要 41s），所以先合并一次快速通过。
        groups = {}
        for item in prepared:
            groups.setdefault(item[1], []).append(item)

        dead_specs = {}
        merged = self.spec if len(groups) == 1 and "" in groups else " ".join(
            s for s in groups if s)
        usable, message = self.check_baseline(merged) if merged else (True, "无 spec")
        if usable:
            print("[基线绿] %s" % message)
        else:
            print("[基线红-合并] %s —— 逐组细分定位" % message)
            for spec_key in groups:
                ok, msg = self.check_baseline(spec_key)
                label = spec_key or "（全局 spec）"
                if ok:
                    print("[基线绿] %s :: %s" % (label, msg))
                else:
                    print("[基线红] %s :: %s" % (label, msg))
                    dead_specs[spec_key] = msg

        if dead_specs and len(dead_specs) == len(groups):
            print("=" * 68)
            print("结论：所有目标测试的基线都不绿，本轮变异无法判定（不产出任何'红'的结论）")
            for item in prepared:
                self.results.append((item[0].name, "unusable", "基线不绿"))
            return self
        print("")

        for item in prepared:
            mute, specs = item
            if specs in dead_specs:
                reason = "目标测试本身已是红的，无法用它判定变异：%s" % dead_specs[specs]
                print("[SKIP-目标已红] %s" % mute.name)
                self.results.append((mute.name, "skip", reason))
                continue

            # 登记路径可能过时（代码被拆到 app/brain/ 之后大量出现）。
            # 交给共有定位器按「原文唯一命中」重新找文件，与老脚本行为一致。
            resolved = self._resolve(mute)
            if resolved is None:
                print("[SKIP] %s：原文在登记文件与全项目里都不唯一，无法确定改哪里" % mute.name)
                self.results.append((mute.name, "skip", "路径/锚无法唯一定位"))
                continue
            mute.path = resolved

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
                code, out, summary = self.run_tests(specs)
            finally:
                self._write(mute.path, original)

            kind = self.classify(code, out)
            detail = summary or ("exit=%d" % code)
            if kind == "red":
                print("[红(期望)] %s :: %s" % (mute.name, detail))
            elif kind == "green":
                print("[绿(预期红!)] %s :: %s —— 改坏了测试还是绿的，判据不够用"
                      % (mute.name, detail))
            else:
                hint = _diagnose(out)
                print("[环境不可用] %s :: exit=%d %s%s"
                      % (mute.name, code, detail, ("（" + hint + "）") if hint else ""))
                print("       这条红不算数：测试根本没跑起来，与变异无关")
            self.results.append((mute.name, kind, detail))

        # 还原核对：内存缓存逐字节 + git 双保险。
        # 内存比对能证明"我把自己写进去的内容改回来了"，但证明不了"我写之前
        # 那份就是原始版本"——所以再用 git 核一遍 app/ 有没有残留改动。
        dirty = [p for p, text in self._originals.items() if self._read(p) != text]
        leftover = self._git_dirty() or []
        print("=" * 68)
        if dirty:
            print("[还原后] ✗ 内存比对不干净：" + ", ".join(dirty))
        elif leftover:
            print("[还原后] ✗ git 仍显示这些文件有改动：" + ", ".join(leftover))
            print("           若确认是行尾差异可忽略，否则需手动还原")
        else:
            print("[还原后] ✓ 干净（%d 个目标文件逐字节一致，git 无残留改动）"
                  % len(self._originals))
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
