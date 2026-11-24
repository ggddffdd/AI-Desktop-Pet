"""Regression: auto-mode free pass on a NON-plan action must not loop.

2026-11-24 L3 live incident: ask_confirmation's auto_mode branch called
run_action_async(batch_approved=True) for a plain (non-plan) open_app.
ActionWorker.run then compared value_key against an empty plan_value_key,
emitted target_changed, the main thread re-ran ask_confirmation, auto_mode
approved again ... forever (~400 audit rows/sec, 5.6w rows before kill).

Fix: value_key comparison only applies when plan_value_key exists; plus a
one-shot fuse in on_target_changed.
"""
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import importlib.util


def _load_main():
    if "pet_main_mod" in sys.modules:
        return sys.modules["pet_main_mod"]
    spec = importlib.util.spec_from_file_location(
        "pet_main_mod", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules["pet_main_mod"] = mod
    return mod


class ActionWorkerNoPlanKeyTests(unittest.TestCase):
    """batch=True 但没有 plan_value_key 的动作不得走 target_changed。"""

    def test_batch_without_plan_value_key_executes(self):
        main = _load_main()
        with patch("app.capabilities.revalidate") as rv:
            rv.return_value = ("打开 记事本", {"app": "notepad"})
            executed = []

            def executor(name, value):
                executed.append((name, value))
                return ("ok", "completed", None)

            worker = main.ActionWorker(
                "open_app",
                {"label": "打开 记事本", "value": {"app": "notepad"}, "batch_approved": True},
                policy=None,
                executor=executor,
                batch=True,
            )
            changed = []
            worker.target_changed.connect(lambda label, value: changed.append(label))
            worker.ok.connect(lambda *a: None)
            worker.run()

        self.assertEqual(executed, [("open_app", {"app": "notepad"})])
        self.assertEqual(changed, [])

    def test_batch_with_matching_plan_value_key_executes(self):
        main = _load_main()
        with patch("app.capabilities.revalidate") as rv:
            value = {"app": "notepad"}
            rv.return_value = ("打开 记事本", value)
            with patch("app.capabilities.value_key", return_value="KEY-1") as _vk:
                executed = []
                worker = main.ActionWorker(
                    "open_app",
                    {
                        "label": "打开 记事本",
                        "value": value,
                        "batch_approved": True,
                        "plan_value_key": "KEY-1",
                    },
                    policy=None,
                    executor=lambda n, v: (executed.append((n, v)) or ("ok", "completed", None)),
                    batch=True,
                )
                changed = []
                worker.target_changed.connect(lambda label, value: changed.append(label))
                worker.ok.connect(lambda *a: None)
                worker.run()

        self.assertEqual(len(executed), 1)
        self.assertEqual(changed, [])

    def test_batch_with_changed_target_still_requires_reconfirm(self):
        main = _load_main()
        with patch("app.capabilities.revalidate") as rv:
            rv.return_value = ("打开 计算器", {"app": "calc"})
            with patch("app.capabilities.value_key", return_value="KEY-2") as _vk:
                executed = []
                worker = main.ActionWorker(
                    "open_app",
                    {
                        "label": "打开 记事本",
                        "value": {"app": "notepad"},
                        "batch_approved": True,
                        "plan_value_key": "KEY-1",
                    },
                    policy=None,
                    executor=lambda n, v: (executed.append((n, v)) or ("ok", "completed", None)),
                    batch=True,
                )
                changed = []
                worker.target_changed.connect(lambda label, value: changed.append(label))
                worker.ok.connect(lambda *a: None)
                worker.run()

        self.assertEqual(executed, [])
        self.assertEqual(changed, ["打开 计算器"])


if __name__ == "__main__":
    unittest.main()
