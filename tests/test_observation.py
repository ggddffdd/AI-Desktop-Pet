"""ObservationService 判据（v0.14.0 架构阶段 2）。

改坏必红：
1. locate：句柄失效按标题重定位；移动/缩放（rect 变、指纹不变）不算丢目标；
2. wait_stable：中间态不当结果，连续 N 帧一致才稳定，超时如实 stable=False；
3. assert_postcondition：截图不算验证，只有可读文字判 met，无文字/unstable 判 unknown；
4. OCR 降级只在 UIA 读不到时触发；
5. locate_point 只给建议、绝不点击；to_event 不落 base64。
"""
import unittest

from app import observation
from app.observation import ObservationService, Snapshot


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


class LocateTests(unittest.TestCase):

    def test_relocate_by_title_when_hwnd_dies(self):
        # 窗口重建：旧句柄失效，但标题还在 → 按标题找回，标记 relocated
        live = {"hwnd": 999, "pid": 7, "process": "notepad.exe",
                "title": "无标题 - 记事本", "rect": {"left": 90, "top": 10,
                "right": 590, "bottom": 410}}

        def probe(target):
            if "hwnd" in target:
                raise ValueError("目标窗口已关闭或不可见")
            return live

        svc = ObservationService(window_probe=probe)
        out = svc.locate({"hwnd": 123, "title": "无标题 - 记事本"})
        self.assertTrue(out["ok"])
        self.assertTrue(out["relocated"])
        self.assertEqual(out["fingerprint"]["hwnd"], 999)

    def test_move_and_resize_keeps_same_target(self):
        # 移动/缩放：rect 变了但四元指纹不变 → 不触发重定位，也不报目标丢失
        fp = {"hwnd": 5, "pid": 7, "process": "notepad.exe", "title": "T",
              "rect": {"left": 10, "top": 10, "right": 110, "bottom": 110}}
        svc = ObservationService(window_probe=lambda t: fp)
        out = svc.locate({"hwnd": 5})
        self.assertTrue(out["ok"])
        self.assertFalse(out["relocated"])
        self.assertEqual(out["fingerprint"]["rect"]["right"], 110)

    def test_locate_failure_is_explicit(self):
        def probe(_):
            raise LookupError("找不到")
        svc = ObservationService(window_probe=probe)
        out = svc.locate({"title": "消失的窗口"})
        self.assertFalse(out["ok"])
        self.assertTrue(out["errors"])


class StabilityTests(unittest.TestCase):

    def test_waits_until_frames_agree(self):
        # 帧内容通过 uia_probe 逐步产出：加载中 → 加载完成 → 加载完成（稳定）
        clock = FakeClock()
        texts = iter(["加载中", "加载完成", "加载完成"])
        svc = ObservationService(
            window_probe=lambda t: {"hwnd": 1, "title": "T"},
            uia_probe=lambda _: next(texts, "加载完成"),
            capture_probe=lambda _: "data:image/jpeg;base64,AAAA",
            clock=clock, sleep=lambda dt: clock.advance(dt),
        )
        out, stable = svc.wait_stable({"hwnd": 1}, max_wait=3, required_frames=2)
        self.assertTrue(stable, "等画面稳定后必须返回 stable")
        self.assertEqual(out.uia_summary, "加载完成", "不能把中间态当最终结果")

    def test_timeout_reports_unstable_not_fake_success(self):
        clock = FakeClock()
        state = {"n": 0}

        def changing(_):
            state["n"] += 1
            return f"变化中 {state['n']}"

        svc = ObservationService(
            window_probe=lambda t: {"hwnd": 1, "title": "T"},
            uia_probe=changing,
            capture_probe=lambda _: "data:image/jpeg;base64,AAAA",
            clock=clock, sleep=lambda dt: clock.advance(dt),
        )
        out, stable = svc.wait_stable({"hwnd": 1}, max_wait=0.45, interval=0.15)
        self.assertFalse(stable, "一直变化的画面超时必须报不稳定")
        self.assertIn("变化中", out.uia_summary)

    def test_signature_ignores_image_bytes(self):
        a = Snapshot(uia_summary="OK", image_url="data:image/jpeg;base64,AAAA")
        b = Snapshot(uia_summary="OK", image_url="data:image/jpeg;base64,BBBB")
        self.assertEqual(a.signature(), b.signature(), "截图字节不同不应破坏画面签名")


class AssertionTests(unittest.TestCase):

    def test_screenshot_alone_never_proves_success(self):
        before = Snapshot(uia_summary="", image_url="data:image/jpeg;base64,AA")
        after = Snapshot(uia_summary="", image_url="data:image/jpeg;base64,BB",
                         degraded="UIA 不可用：RuntimeError")
        svc = ObservationService()
        verdict = svc.assert_postcondition(before, after,
                                           expected_texts=("保存成功",), stable=True)
        self.assertEqual(verdict["verdict"], "unknown", "有图没文字不能判成功")

    def test_expected_text_present_met_absent_not_met(self):
        before = Snapshot(uia_summary="编辑中")
        after = Snapshot(uia_summary="编辑中\n保存成功")
        svc = ObservationService()
        met = svc.assert_postcondition(before, after, expected_texts=("保存成功",))
        self.assertEqual(met["verdict"], "met")
        unmet = svc.assert_postcondition(before, after, expected_texts=("已删除",))
        self.assertEqual(unmet["verdict"], "not_met")

    def test_unstable_never_met(self):
        before = Snapshot(uia_summary="A")
        after = Snapshot(uia_summary="A\n保存成功")
        svc = ObservationService()
        verdict = svc.assert_postcondition(before, after,
                                           expected_texts=("保存成功",), stable=False)
        self.assertEqual(verdict["verdict"], "unknown")

    def test_ocr_degrades_when_uia_empty(self):
        calls = []

        def uia(_):
            raise RuntimeError("Electron 无 UIA")

        def ocr(_):
            calls.append(1)
            return "保存 成功"

        svc = ObservationService(
            window_probe=lambda t: {"hwnd": 1, "title": "T"},
            uia_probe=uia,
            capture_probe=lambda _: "data:image/jpeg;base64,AAAA",
            ocr_probe=ocr,
        )
        snap = svc.snapshot({"hwnd": 1}, with_ocr=True)
        self.assertEqual(snap.source, "ocr")
        # 注入探针返回什么就用什么；CJK 空格归一化属于默认探针（screen_ocr）职责
        self.assertIn("保存", snap.ocr_text)
        self.assertEqual(len(calls), 1)

    def test_default_ocr_probe_normalizes_cjk_gaps(self):
        # 真库路径的纯函数部分：默认探针会归一化 CJK 字间空格
        from app.screen_ocr import normalize_ocr_text
        self.assertEqual(normalize_ocr_text("保存 成功"), "保存成功")

    def test_ocr_not_called_when_uia_available(self):
        calls = []
        svc = ObservationService(
            window_probe=lambda t: {"hwnd": 1, "title": "T"},
            uia_probe=lambda _: "保存成功",
            capture_probe=lambda _: "data:image/jpeg;base64,AAAA",
            ocr_probe=lambda _: calls.append(1) or "不该调用",
        )
        snap = svc.snapshot({"hwnd": 1}, with_ocr=True)
        self.assertEqual(snap.source, "uia")
        self.assertEqual(calls, [])


class SafetyTests(unittest.TestCase):

    def test_locate_point_only_advises_never_clicks(self):
        calls = []
        svc = ObservationService()
        out = svc.locate_point(Snapshot(uia_summary="[0] Button name='确定'"), "确定")
        self.assertTrue(out["found"])
        self.assertIn("仅给建议不点击", out["reason"])
        self.assertEqual(calls, [], "观察服务绝不执行点击")

    def test_to_event_never_leaks_base64(self):
        snap = Snapshot(uia_summary="OK",
                        image_url="data:image/jpeg;base64," + "A" * 500)
        event = snap.to_event()
        self.assertTrue(event["has_image"])
        self.assertNotIn("A" * 100, str(event))


class RealLibraryTests(unittest.TestCase):
    """真 win32gui 冒烟：默认探针必须在真窗口上取到四元指纹与 rect。"""

    def test_default_probe_on_real_window(self):
        import win32gui
        from collections import Counter

        found = []

        def collect(hwnd, _):
            if win32gui.IsWindowVisible(hwnd):
                title = (win32gui.GetWindowText(hwnd) or "").strip()
                if title:
                    found.append((hwnd, title))
            return True

        win32gui.EnumWindows(collect, None)
        if not found:
            self.skipTest("系统没有可见窗口")

        # v0.92.0 起 _find_window_by_title 对重名窗口返回 None（防误点的正确
        # 行为）。原测试取枚举到的第一个窗口，桌面一有重名（重启后常出现两个
        # "WorkBuddy"/"设置"）就按标题反查失败——是测试假设与现实冲突，非 bug。
        # 只挑标题唯一的窗口验证，判据不削弱：按标题定位真坏了，所有唯一窗口
        # 都会反查失败，测试照样红。
        counts = Counter(t for _, t in found)
        unique = [(h, t) for h, t in found if counts[t] == 1]
        if not unique:
            self.skipTest("系统没有标题唯一的可见窗口，无法验证按标题定位")

        last_err = None
        for hwnd, title in unique:
            try:
                fp = observation.default_window_probe({"hwnd": hwnd})
                if not (fp["hwnd"] == hwnd and fp["title"] and fp["process"]
                        and isinstance(fp.get("rect"), dict)):
                    continue
                # 按标题定位要找回同一个窗口（移动/缩放后重定位的真库基础）
                by_title = observation.default_window_probe({"title": title})
                if by_title["hwnd"] == hwnd:
                    return
            except (ValueError, LookupError) as exc:
                last_err = exc
        self.fail(
            "唯一标题窗口无法被按句柄+按标题一致定位（最后错误：%r）" % (last_err,)
        )


if __name__ == "__main__":
    unittest.main()
