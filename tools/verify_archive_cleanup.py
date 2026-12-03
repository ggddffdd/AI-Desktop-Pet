#!/usr/bin/env python
"""从 build.ps1 里抽取「归档清理」段原文，注入测试目录后实跑。

为什么要抽原文而不是照抄：照抄的那份不会随 build.ps1 改动而失效，
一旦 build.ps1 后来又改坏了，抄本照样 PASS。这里每次都从源文件抽。

做法：定位 `if (-not $KeepArchives) {` 到 `} else {` 之间的块，把它内部的
`(Join-Path $root "dist")` 全部替换成测试目录，其余原样保留，然后在
一个干净的 PowerShell 进程里执行。
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = r"D:\AI-Desktop-Pet"
BUILD = os.path.join(ROOT, "build.ps1")
REPORT = []


def log(msg):
    print(msg)
    REPORT.append(msg)


def extract_segment(text):
    """抽出整个 `if (-not $KeepArchives) { ... } else { ... }` 段（含两分支）。

    必须连带 else 分支一起抽，否则测不到 `-KeepArchives` 那条「一份都不删」的路径。
    """
    start = text.index("if (-not $KeepArchives) {")
    i = text.index("{", start)
    depth = 0
    in_str = False
    quote = ""
    end = None
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == "`":
                i += 2
                continue
            if ch == quote:
                in_str = False
        else:
            if ch in "\"'":
                in_str = True
                quote = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        i += 1
    if end is None:
        raise RuntimeError("没有找到 if (-not $KeepArchives) 的闭合花括号")
    # if 块结束后如果紧跟 else { ... }，要一并吞进来——`-KeepArchives` 分支在那里
    rest = text[end + 1:]
    m = re.match(r"\s*else\s*\{", rest)
    if m:
        j = end + 1 + m.end() - 1  # 指向 else 的左花括号
        depth = 0
        in_str = False
        quote = ""
        while j < len(text):
            ch = text[j]
            if in_str:
                if ch == "`":
                    j += 2
                    continue
                if ch == quote:
                    in_str = False
            else:
                if ch in "\"'":
                    in_str = True
                    quote = ch
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        end = j
                        break
            j += 1
    body = text[start:end + 1]
    for token in ("清理旧归档", "cleanup_probe", "-KeepArchives", "手动清理"):
        if token not in body:
            raise RuntimeError("抽出来的段里缺少 %r，可能抽错块了" % token)
    return body


def make_fixture(parent, stamps, locked_index=None):
    """建假归档目录；locked_index 指定哪一个里放被独占锁定的文件。"""
    handles = []
    for idx, stamp in enumerate(stamps):
        d = os.path.join(parent, "AI-Desktop-Pet.old-" + stamp)
        os.makedirs(os.path.join(d, "sub"), exist_ok=True)
        with open(os.path.join(d, "sub", "f.txt"), "w", encoding="utf-8") as fh:
            fh.write("x" * 100)
        if locked_index is not None and idx == locked_index:
            p = os.path.join(d, "locked.bin")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("x")
            handles.append(open(p, "rb+"))  # 保持句柄 -> Windows 下不可删
    os.makedirs(os.path.join(parent, "AI-Desktop-Pet"), exist_ok=True)
    return handles


def run_segment(body, parent, keep_archives=False):
    """把抽出的段包成完整脚本执行，返回 (returncode, stdout)。"""
    # dist 路径在段里出现两种写法，都必须换成测试目录：
    #   ① (Join-Path $root "dist")   ② $distDir = Join-Path $root "dist"
    inner = body.replace('Join-Path $root "dist"', "$testDist")
    if "Join-Path $root" in inner:
        raise RuntimeError("替换没生效，段里还有原始 $root 拼接")
    script = "\n".join([
        "$ErrorActionPreference = \"Stop\"",
        '$testDist = "%s"' % parent.replace("\\", "\\\\"),
        "$KeepArchives = [switch]::new($%s)" % ("true" if keep_archives else "false"),
        # 让 PowerShell 以 UTF-8 输出，否则中文在管道里按 GBK 出来会乱码
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
        inner,
        'Write-Output ("SEG_DONE")',
    ])
    tmp = tempfile.NamedTemporaryFile(
        mode="wb", suffix=".ps1", delete=False, dir=os.path.join(ROOT, "build"))
    try:
        # PowerShell 5.1 读无 BOM 文件按 ANSI 解码，中文会乱码 -> 必须写 BOM
        tmp.write(b"\xef\xbb\xbf" + script.encode("utf-8"))
        tmp.close()
        cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
               "-File", tmp.name]
        proc = subprocess.run(cmd, capture_output=True)
        out = proc.stdout.decode("utf-8", "replace")
        err = proc.stderr.decode("utf-8", "replace")
        return proc.returncode, out + err
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


def case(name, stamps, locked_index, keep_archives, expect_old_left, expect_msgs):
    parent = os.path.join(tempfile.gettempdir(), "cleanup_case_" + name)
    if os.path.isdir(parent):
        shutil.rmtree(parent, ignore_errors=True)
    os.makedirs(parent, exist_ok=True)
    handles = make_fixture(parent, stamps, locked_index)
    try:
        code, out = run_segment(EXTRACTED, parent, keep_archives)
    finally:
        for h in handles:
            h.close()
    left = sorted(d for d in os.listdir(parent)
                  if d.startswith("AI-Desktop-Pet.old-"))
    has_current = os.path.isdir(os.path.join(parent, "AI-Desktop-Pet"))
    ok = True
    if len(left) != expect_old_left:
        ok = False
        log("  [FAIL] 旧归档剩余 %d 个，期望 %d 个：%s"
            % (len(left), expect_old_left, left))
    if not has_current:
        ok = False
        log("  [FAIL] 当前包目录 AI-Desktop-Pet 被误删！")
    for msg in expect_msgs:
        if msg not in out:
            ok = False
            log("  [FAIL] 输出里缺少预期文字：%r" % msg)
    if "SEG_DONE" not in out:
        ok = False
        log("  [FAIL] 段没跑完（缺 SEG_DONE），可能有语法/运行时错误")
        for line in out.strip().splitlines()[-5:]:
            log("         | " + line)
    log("  %s  case=%s  returncode=%d  旧归档剩=%d  当前目录在=%s"
        % ("PASS" if ok else "FAIL", name, code, len(left), has_current))
    if not ok:
        log("  ---- 输出 ----")
        for line in out.strip().splitlines():
            log("    " + line)
    shutil.rmtree(parent, ignore_errors=True)
    return ok


def main():
    global EXTRACTED
    with open(BUILD, "r", encoding="utf-8-sig") as fh:
        text = fh.read()
    EXTRACTED = extract_segment(text)
    log("已从 build.ps1 抽出清理段 %d 字符（含可写探测与逐目录删除）\n"
        % len(EXTRACTED))

    results = []
    # 正常：3 份旧归档 -> 保留最近 1 份（按名字倒序，20260103 最新）
    results.append(case("normal", ["20260101-000001", "20260102-000002",
                                   "20260103-000003"], None, False, 1,
                        ["清理旧归档:", "归档清理完成"]))
    # 只有 1 份：不该删任何东西
    results.append(case("only_one", ["20260103-000003"], None, False, 1,
                        ["归档清理：无需清理"]))
    # 一份都没有
    results.append(case("none", [], None, False, 0,
                        ["归档清理：无需清理"]))
    # 删除真失败：最新的那份（locked 里）保留，另两份删掉；必须警告 + 给手动命令。
    # 期望剩 2 份是正确行为——"最近 1 份"本来就该保留，另 1 份是删失败的。
    results.append(case("locked", ["20260101-000001", "20260102-000002",
                                   "20260103-000003"], 1, False, 2,
                        ["清理旧归档:", "没删掉", "原因:", "手动清理"]))
    # -KeepArchives：一份都不删
    results.append(case("keep", ["20260101-000001", "20260102-000002",
                                 "20260103-000003"], None, True, 3,
                        ["-KeepArchives"]))

    log("")
    log("总计 %d/%d 通过" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
