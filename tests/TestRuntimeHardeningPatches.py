"""runtime_hardening.apply() 必须安装全部反检测补丁（含 WGC 守卫）。"""
import ast
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / 'src' / 'runtime_hardening.py'

REQUIRED_PATCHES = {
    '_patch_process_lookup_cache',
    '_patch_adb_scan_guard',
    '_patch_bitblt_capture',
    '_patch_wgc_guard',
    '_patch_schedule_root',
    '_patch_schedule_author',
    'apply_schedule_index_root_patch',
}


def _apply_patch_names():
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != 'apply':
            continue
        for inner in ast.walk(node):
            if not isinstance(inner, ast.For):
                continue
            iter_node = inner.iter
            if not isinstance(iter_node, ast.Tuple):
                continue
            names = set()
            for element in iter_node.elts:
                if isinstance(element, ast.Name):
                    names.add(element.id)
            if names:
                return names
    return set()


class TestRuntimeHardeningApply(unittest.TestCase):
    def test_every_anti_detect_patch_is_installed(self):
        names = _apply_patch_names()
        self.assertTrue(names, 'apply() patch tuple not found')
        missing = REQUIRED_PATCHES - names
        self.assertFalse(missing, f'missing hardening patches: {sorted(missing)}')

    def test_wgc_guard_is_defined(self):
        tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
        defined = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
        self.assertIn('_patch_wgc_guard', defined)


if __name__ == '__main__':
    unittest.main()
