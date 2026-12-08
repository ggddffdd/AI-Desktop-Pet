"""v1.0.15 变异验证：把闸门改坏，判据必须红；还原后必须复绿。

纪律（踩过的坑）：
- 锚必须带行首缩进，且**断言命中次数恰为 1**（2 次命中比 0 次更危险）。
- 还原一律**直接写回 original + 字节级核对**，绝不用「反向 replace」推期望值
  （new 含 old 子串时会失真误报），更不用 git restore（会冲掉未提交改动）。
- 跑完必须查源文件语法。
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable
TEST = "tests/test_frame_stability_v115.py"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "稳定判定失效：连续一致也不返回稳定 → 等到超时",
        "file": "app/frame_stability.py",
        "old": "        if repeats >= repeats_needed:\n",
        "new": "        if False:\n",
    },
    {
        "id": "M2",
        "desc": "抓帧异常不再降级而是抛出去 → 动作被打断",
        "file": "app/frame_stability.py",
        # 锚必须覆盖整个 return 语句：只换第一行会留下孤立缩进，变异自己就语法错了，
        # 会被判成「不算数」而漏检（首轮就是这么打偏的）。
        "old": "        except Exception as exc:\n"
               "            return {\"ok\": False, \"frame\": None, \"stable\": False, \"frames\": frames,\n"
               "                    \"waited_ms\": int((clock() - start) * 1000),\n"
               "                    \"error\": f\"{type(exc).__name__}: {exc}\"}\n",
        "new": "        except Exception as exc:\n"
               "            raise\n",
    },
    {
        "id": "M3",
        "desc": "差异可靠性谎报：不管画面稳没稳都标可靠",
        "file": "app/ui_actions.py",
        "old": "        evidence[\"screen_changed_reliable\"] = bool(\n"
               "            evidence[\"stable\"] and diff[\"changed_ratio\"] is not None)\n",
        "new": "        evidence[\"screen_changed_reliable\"] = True\n",
    },
    {
        "id": "M4",
        "desc": "动态窗口仍白等稳定（去掉 dynamic 分支）",
        "file": "app/ui_actions.py",
        "old": "        if dynamic:\n            waited = {\n",
        "new": "        if False:\n            waited = {\n",
    },
    {
        "id": "M5",
        "desc": "空帧被当成相同 → 没截到图也误判稳定",
        "file": "app/frame_stability.py",
        "old": "    return bool(before) and bool(after) and before == after\n",
        "new": "    return before == after\n",
    },
    {
        "id": "M6",
        "desc": "没有基线时报「没变化」→ 谎称动作没生效",
        "file": "app/frame_stability.py",
        "old": "        return {\"known\": False, \"screen_changed\": None, \"changed_ratio\": None,\n",
        "new": "        return {\"known\": True, \"screen_changed\": False, \"changed_ratio\": 0.0,\n",
    },
    {
        "id": "M7",
        "desc": "基线抓取失败直接抛 → 动作被阻断",
        "file": "app/ui_actions.py",
        "old": "        second = environment._capture_window_data_url(hwnd)\n"
               "    except Exception:\n"
               "        return None\n",
        "new": "        second = environment._capture_window_data_url(hwnd)\n"
               "    except Exception:\n"
               "        raise\n",
    },
    {
        "id": "M8",
        "desc": "尺寸不同返回 0.0 → 窗口重排被当成没变化",
        "file": "app/frame_stability.py",
        "old": "        if a.size != b.size:\n            return None\n",
        "new": "        if a.size != b.size:\n            return 0.0\n",
    },
]


def syntax_ok(path):
    import ast

    try:
        ast.parse(pathlib.Path(path).read_text(encoding="utf-8"))
        return True
    except SyntaxError:
        return False


def run_tests():
    proc = subprocess.run(
        [PY, "-m", "pytest", TEST, "-q", "--no-header", "-x"],
        cwd=str(ROOT), capture_output=True, text=True,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main():
    # 先确认判据本身是绿的，否则变异全红毫无意义。
    code, out = run_tests()
    if code != 0:
        print("基线判据不是绿的，先修判据：")
        print(out[-2000:])
        return 1

    caught, missed = [], []
    for mut in MUTATIONS:
        path = ROOT / mut["file"]
        original = path.read_text(encoding="utf-8")
        hits = original.count(mut["old"])
        if hits != 1:
            print(f"[{mut['id']}] 锚命中 {hits} 次（必须恰为 1），跳过：{mut['desc']}")
            missed.append(mut["id"])
            continue
        mutated = original.replace(mut["old"], mut["new"], 1)
        if mutated == original:
            print(f"[{mut['id']}] 变异没注入（替换后与原文相同）")
            missed.append(mut["id"])
            continue
        path.write_text(mutated, encoding="utf-8")
        try:
            if not syntax_ok(path):
                print(f"[{mut['id']}] 变异本身语法就坏了，判据不算数")
                missed.append(mut["id"])
                continue
            code, _out = run_tests()
            if code == 0:
                print(f"[{mut['id']}] ❌ 判据没抓住：{mut['desc']}")
                missed.append(mut["id"])
            else:
                print(f"[{mut['id']}] ✅ 判据变红：{mut['desc']}")
                caught.append(mut["id"])
        finally:
            # 还原：直接写回原文 + 字节级核对（不用反向 replace）。
            path.write_text(original, encoding="utf-8")
            if path.read_text(encoding="utf-8") != original:
                print(f"[{mut['id']}] ⚠️ 还原后与原文不一致！")
                missed.append(mut["id"])
        if not syntax_ok(path):
            print(f"[{mut['id']}] ⚠️ 还原后语法坏了！")
            missed.append(mut["id"])

    code, out = run_tests()
    print("")
    print(f"变异被抓：{len(caught)}/{len(MUTATIONS)}  {caught}")
    if missed:
        print(f"未通过：{missed}")
    print(f"还原后判据复绿：{'是' if code == 0 else '否'}")
    for f in {m['file'] for m in MUTATIONS}:
        print(f"语法 {f}: {'OK' if syntax_ok(ROOT / f) else 'BROKEN'}")
    if missed or code != 0:
        print(out[-1500:])
        return 1
    print("全部变异被抓住，且还原后复绿。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
