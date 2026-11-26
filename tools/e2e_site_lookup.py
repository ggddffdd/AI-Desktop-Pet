"""Real-machine E2E for site lookup (v0.35.0).

1) Resolve 艾根尼斯 through the real read-only tool dispatcher.
2) Open the resolved official URL in a real BrowserSkill Agent Window, read it
   back, and confirm it landed on Agnes (not a parked domain).
Never logs in, fills forms or touches the user's own tabs. Always closes the
isolated session in a finally block.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ai_client, browser_skill as bs

RESULTS = []


def check(label, condition, detail=""):
    ok = bool(condition)
    RESULTS.append((label, ok, detail))
    print(("  PASS " if ok else "  FAIL ") + label + (" | " + str(detail)[:180] if detail else ""))
    return ok


def main():
    session_id = None
    try:
        print("== 1. 本地解析 ==")
        resolved = ai_client.run_readonly_tool("site_lookup", {"query": "艾根尼斯"})
        url = resolved["sites"][0]["url"] if resolved["found"] else ""
        check("中文名解析出官方入口", url == "https://platform.agnes-ai.com", url)
        check("没有解析到挂售域名", "aigenesis" not in str(resolved).lower(), url)

        print("== 2. 真机隔离会话 ==")
        check("bsk CLI 可用", bool(bs.executable()), bs.executable())
        check("daemon 就绪", bs.ensure_daemon())
        try:
            instance = bs.ensure_browser()
        except bs.BrowserSkillError as exc:
            print("  SKIP 真机部分：浏览器扩展未连接（" + str(exc) + "）")
            passed = sum(1 for _, ok, _ in RESULTS if ok)
            print(f"\nE2E 结果：本地 {passed}/{len(RESULTS)} 通过；真机部分未执行（环境未就绪）")
            return 2
        check("发现已连接浏览器", bool(instance), instance)
        _, value = bs.validate("bsk_session_start", {})
        session_id = bs.execute("bsk_session_start", value)[1].get("session_id")
        check("会话创建成功", bool(session_id), session_id)

        print("== 3. 真导航 + 真读回 ==")
        _, nav_value = bs.validate("bsk_navigate", {"url": url, "session": session_id})
        nav_result = bs.execute("bsk_navigate", nav_value)
        check("官方入口导航成功", "已在隔离窗口打开" in nav_result, nav_result[:100])
        ok, verify_text = bs.verify("bsk_navigate", nav_value)
        check("导航读回验证成功", ok, verify_text[:100])

        page = bs.read_page(session_id, max_chars=6000).lower()
        check("落地页面属于 Agnes", "agnes" in page, page[:160])
        check("没有落在域名出售页", "godaddy" not in page and "forsale" not in page, page[:160])

        print("== 4. 收尾 ==")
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

    failed = [label for label, ok, _ in RESULTS if not ok]
    print(f"\nE2E 结果：{len(RESULTS) - len(failed)}/{len(RESULTS)} 通过")
    if failed:
        print("失败项：" + "、".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
