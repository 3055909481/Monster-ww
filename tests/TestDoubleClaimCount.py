"""守卫：按次数副本的最后一次强制单倍领取，避免 3 次配置跑出 4 次。

背景：use_stamina 原本只看体力是否够双倍(current >= once*2)。模拟领域单次
40 体力、设置 3 次时，第一次双倍记 2 次、第二次又双倍记 2 次 → 累计 4 次，
超出用户配置。修复为调用方按剩余次数传 force_single，最后一次单倍收尾。

用 AST/源码守卫，不依赖 cv2/win32api，本地与 CI 都能运行。
"""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = (ROOT / 'src' / 'task' / 'BaseWWTask.py').read_text(encoding='utf-8')
DOMAIN = (ROOT / 'src' / 'task' / 'DomainTask.py').read_text(encoding='utf-8')
TACET = (ROOT / 'src' / 'task' / 'TacetTask.py').read_text(encoding='utf-8')


def _method(source, class_name, method_name):
    module = ast.parse(source)
    cls = next(n for n in module.body
               if isinstance(n, ast.ClassDef) and n.name == class_name)
    return next(n for n in cls.body
                if isinstance(n, ast.FunctionDef) and n.name == method_name)


def _call_with_keyword(node, func_name, keyword):
    """函数体内是否存在 func(..., keyword=...) 调用。"""
    for call in ast.walk(node):
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr == func_name
                and any(kw.arg == keyword for kw in call.keywords)):
            return call
    return None


class TestUseStaminaForceSingle(unittest.TestCase):
    def setUp(self):
        self.method_node = _method(BASE, 'BaseWWTask', 'use_stamina')

    def test_accepts_force_single_default_false(self):
        args = [a.arg for a in self.method_node.args.args]
        self.assertIn('force_single', args)
        defaults = self.method_node.args.defaults
        default_by_name = dict(zip(args[len(args) - len(defaults):], defaults))
        self.assertIsInstance(default_by_name['force_single'], ast.Constant)
        self.assertIs(default_by_name['force_single'].value, False)

    def test_both_double_branches_guarded(self):
        # 两个双倍分支都要加 not force_single，否则最后一次仍会双倍。
        source = ast.get_source_segment(BASE, self.method_node)
        self.assertEqual(source.count('not force_single'), 2, source)
        self.assertIn('if not force_single and current >= once * 2:', source)
        self.assertIn('elif not force_single and must_use > once', source)

    def test_single_branch_is_else(self):
        source = ast.get_source_segment(BASE, self.method_node)
        # 单倍领取必须落在 else 分支，force_single 时走这里。
        self.assertIn('else:\n            used = once', source)


class TestCallersPassRemainingRuns(unittest.TestCase):
    def test_domain_passes_force_single(self):
        method = _method(DOMAIN, 'DomainTask', 'farm_in_domain')
        call = _call_with_keyword(method, 'use_stamina', 'force_single')
        self.assertIsNotNone(call, 'DomainTask 未按剩余次数传 force_single')
        source = ast.get_source_segment(DOMAIN, method)
        self.assertIn('max_runs - runs', source)

    def test_tacet_passes_force_single(self):
        method = _method(TACET, 'TacetTask', 'farm_tacet')
        call = _call_with_keyword(method, 'use_stamina', 'force_single')
        self.assertIsNotNone(call, 'TacetTask 未按剩余次数传 force_single')
        source = ast.get_source_segment(TACET, method)
        self.assertIn('max_runs - runs', source)

    def test_only_last_run_forces_single(self):
        # remaining <= 1 才强制单倍；剩余 2 次仍可双倍收尾（2+2=4 次配置）。
        for source, label in ((DOMAIN, 'DomainTask'), (TACET, 'TacetTask')):
            with self.subTest(caller=label):
                self.assertIn('remaining_runs <= 1', source)


if __name__ == '__main__':
    unittest.main()
