"""Real-machine E2E for the BrowserSkill bridge (v0.34.0).

Uses the installed bsk CLI, a live daemon and the connected Edge extension.
Opens a real isolated session, navigates a real public page, reads it back via
the semantic VOM snapshot, and ALWAYS closes the session in a finally block.
The pet's config.json is byte-backed-up and restored so E2E never pollutes it.
"""
import json
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import browser_skill as bs, capabilities, config

RESULTS = []


def check(label, condition, detail=""):
    ok = bool(condition)
    RESULTS.append((label, ok, detail))
    print(("  PASS " if ok else "  FAIL ") + label + (" | " + str(detail) if detail else ""))
    return ok


def config_paths():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    paths = [os.path.join(root, "config.json")]
    dist = os.path.join(root, "dist", "AI-Desktop-Pet", "config.json")
    if os.path.isfile(dist):
        paths.append(dist)
    return paths


def main():
    backups = {}
    for path in config_paths():
        with open(path, "rb") as handle:
            backups[path] = handle.read()
    session_id = None
    try:
        print("== 1. CLI 与 daemon ==")
        check("bsk CLI 可用", bool(bs.executable()), bs.executable())
        check("daemon 就绪", bs.ensure_daemon())
        instance = bs.ensure_browser()
        check("发现已连接浏览器", bool(instance), instance)

        print("== 2. 开隔离会话 ==")
        label, value = bs.validate("bsk_session_start", {})
        result = bs.execute("bsk_session_start", value)
        session_id = result[1].get("session_id")
        check("会话创建（Agent Window）", bool(session_id), session_id)
        check("确认文案不诱骗", "不动你的标签页" in label, label)

        print("== 3. 真导航 + 真读回 ==")
        url = "https://example.com/"
        nav_label, nav_value = bs.validate("bsk_navigate", {
            "url": url, "session": session_id,
        })
        check("导航确认带 session", nav_value["session"] == session_id, nav_label)
        nav_result = bs.execute("bsk_navigate", nav_value)
        check("真导航成功", "已在隔离窗口打开" in nav_result, nav_result[:80])
        ok, verify_text = bs.verify("bsk_navigate", nav_value)
        check("读回验证成功", ok, verify_text[:80])

        page = bs.read_page(session_id, max_chars=4000)
        check("VOM 快照含页面标题", "Example Domain" in page)
        check("页面内容标注不可信", "不可信" in page)

        print("== 4. 安全闸门 ==")
        for bad in ({"url": "file:///C:/Windows", "session": session_id},
                    {"url": "https://example.com", "session": "bad;rm"}):
            try:
                bs.validate("bsk_navigate", bad)
                check(f"拒绝危险参数 {bad}", False)
            except ValueError:
                check(f"拒绝危险参数 {str(bad)[:30]}", True)
        try:
            bs.validate("bsk_fill", {
                "target": "@e1", "text": "验证码 1234", "session": session_id,
            })
            check("拒绝填写验证码", False)
        except ValueError:
            check("拒绝填写验证码", True)
        policy = capabilities.policy_from_config({
            "permissions": {"allow_browser_skill": False}
        })
        try:
            policy.check_toggle("bsk_click", {"session": session_id, "target": "@e1"})
            check("权限关时闸门拦住点击", False)
        except capabilities.PermissionDenied:
            check("权限关时闸门拦住点击", True)

        print("== 5. 收尾 ==")
        closed = bs.execute("bsk_session_stop", {"session": session_id})
        session_id = None
        check("会话干净关闭", "已关闭" in closed[0], closed[0])
    finally:
        if session_id:
            try:
                bs.execute("bsk_session_stop", {"session": session_id})
                print("  cleanup: 已关闭遗留会话", session_id)
            except Exception as exc:
                print("  cleanup: 关闭会话失败", exc)
        for path, data in backups.items():
            with open(path, "wb") as handle:
                handle.write(data)
        print("  cleanup: config 字节级还原")

    failed = [label for label, ok, _ in RESULTS if not ok]
    print(f"\nE2E 结果：{len(RESULTS) - len(failed)}/{len(RESULTS)} 通过")
    if failed:
        print("失败项：", failed)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
