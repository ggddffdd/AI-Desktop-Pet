"""v0.90.0：拼音工具挪到无 Qt 的 app.text_utils，记忆层不再依赖 PySide6。

判据重点：在**独立子进程**里拦掉所有 PySide6 导入，仍能 import app.memory、
跑通 similar_fact_keys（真用 pypinyin 算同音），且 voice 仍从 text_utils 拿到
同一个函数。子进程隔离是必需的——主进程可能已加载 Qt，拦不到。
"""
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def _run_isolated(script, env=None):
    """在干净子进程跑脚本，避免主进程已加载的模块干扰。"""
    child_env = dict(os.environ)
    child_env.pop("QT_QPA_PLATFORM", None)  # 不靠 offscreen 兜底：真无 Qt 环境
    if env:
        child_env.update(env)
    return subprocess.run(
        [PY, "-c", textwrap.dedent(script)],
        cwd=PROJECT_ROOT, env=child_env, capture_output=True, text=True, timeout=90,
    )


class NoQtDependencyTests(unittest.TestCase):
    def test_memory_imports_and_runs_with_pyside6_blocked(self):
        """拦掉 PySide6 后，记忆层仍能导入并跑通同音近似 key 匹配。

        这是本次改动的**核心判据**：改之前 memory.similar_fact_keys 里
        `from .voice import _pinyin_of`，voice 顶层 import PySide6 → 本测试必红。
        """
        script = """
            import sys, tempfile, os
            class _BlockQt:
                def find_module(self, name, path=None):
                    if name == 'PySide6' or name.startswith('PySide6.'):
                        return self
                    return None
                def load_module(self, name):
                    raise ImportError('PySide6 已被本测试拦截: ' + name)
            sys.meta_path.insert(0, _BlockQt())

            from app.memory import MemoryStore
            store = MemoryStore(path=os.path.join(tempfile.mkdtemp(), 'm.db'))
            store.set_fact('称呼', '叫我老张')
            hits = store.similar_fact_keys('称户')   # 同音错别字，真 pypinyin 计算
            assert '称呼' in hits, '同音近似 key 没命中: %r' % hits
            assert 'PySide6' not in sys.modules, '记忆层偷偷加载了 PySide6'
            print('OK', hits)
        """
        proc = _run_isolated(script)
        self.assertEqual(
            proc.returncode, 0,
            "无 Qt 环境跑记忆层失败：\nstdout=%s\nstderr=%s" % (proc.stdout, proc.stderr[-2000:]),
        )
        self.assertIn("OK", proc.stdout)

    def test_text_utils_has_no_qt_import(self):
        """text_utils 模块源码里不许出现 PySide6 import（防后人把 Qt 依赖搬回来）。"""
        path = os.path.join(PROJECT_ROOT, "app", "text_utils.py")
        with open(path, encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn("import PySide6", source)
        self.assertNotIn("from PySide6", source)

    def test_voice_reexports_same_function_object(self):
        """voice 里的 _pinyin_of 必须与 text_utils 的是同一个函数对象。

        保住 voice 内部调用与测试 patch 的兼容性——改完不能出现两份实现走样。
        """
        from app import text_utils, voice
        self.assertIs(voice._pinyin_of, text_utils._pinyin_of)

    def test_pinyin_real_values_unchanged_after_move(self):
        """搬移不能改变行为：中文转无声调拼音、非中文小写、异常返回 None。"""
        from app.text_utils import _pinyin_of
        self.assertEqual(_pinyin_of("称呼"), "chenghu")
        self.assertEqual(_pinyin_of("Name"), "name")
        self.assertIsNone(_pinyin_of(""))
        self.assertIsNone(_pinyin_of(None))


if __name__ == "__main__":
    unittest.main()
