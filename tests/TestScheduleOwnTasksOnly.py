"""计划任务只列出当前应用的任务，不再混入其他 ok-* 应用（Mon-script fork 改动）。

防止框架升级回退到上游"列出所有 ok-* 目录"的行为（旧版 OK-WW 残留删不掉）。
"""

import unittest
from pathlib import Path
from unittest.mock import Mock

from Mon.util.windows_schedule import WindowsScheduleManager

from src.schedule_patch import (
    _display_name_from_description, _safe_com_datetime, schedule_delete_candidates,
)
from src.schedule_serials import encode_original_name


class TestOwnScheduleTasksOnly(unittest.TestCase):
    def _manager(self):
        mgr = WindowsScheduleManager.__new__(WindowsScheduleManager)
        mgr.SCHEDULE_ROOT_PATH = "\\Monster-ww"
        mgr.SCHEDULE_SERVICE = Mock()
        return mgr

    def test_only_returns_own_root(self):
        mgr = self._manager()
        self.assertEqual(["\\Monster-ww"], mgr._get_ok_schedule_root_paths_via_com())
        # 不应访问 COM 去枚举其他目录
        mgr.SCHEDULE_SERVICE.GetFolder.assert_not_called()

    def test_should_include_rejects_other_ok_apps(self):
        mgr = self._manager()
        self.assertTrue(mgr._should_include_task_path("\\Monster-ww\\日常任务"))
        self.assertFalse(mgr._should_include_task_path("\\OK-WW\\多账号每日任务"))
        self.assertFalse(mgr._should_include_task_path("\\ok-genshin\\某任务"))


class TestScheduleDeleteFallback(unittest.TestCase):
    def test_finds_real_task_by_original_display_name(self):
        entries = [{
            'name': 'MONSTER-WW_1_abcd1234',
            'path': '\\Monster-ww\\MONSTER-WW_1_abcd1234',
            'description': 'daily\n[ok-original-name]"MONSTER-WW 1"',
        }]
        candidates = schedule_delete_candidates(
            'MONSTER-WW 1', None, entries, '\\Monster-ww')
        self.assertIn('\\Monster-ww\\MONSTER-WW_1_abcd1234', candidates)
        self.assertIn('\\Monster-ww\\MONSTER-WW 1', candidates)

    def test_root_fallback_when_cache_is_stale(self):
        candidates = schedule_delete_candidates(
            'MONSTER-WW 1', None, [], '\\Monster-ww')
        self.assertIn('\\Monster-ww\\MONSTER-WW 1', candidates)

    def test_strips_framework_uuid_suffix(self):
        candidates = schedule_delete_candidates(
            'MONSTER-WW 1_abcd1234', None, [], '\\Monster-ww')
        self.assertIn('\\Monster-ww\\MONSTER-WW 1_abcd1234', candidates)
        self.assertIn('\\Monster-ww\\MONSTER-WW 1', candidates)

    def test_finds_task_by_encoded_description(self):
        entries = [{
            'name': 'T0001',
            'path': '\\Monster-ww\\T0001',
            'description': ('daily\n[ok-original-name]'
                            + encode_original_name('MONSTER-WW 1')
                            + '\n[ww-serial]T0001'),
        }]
        candidates = schedule_delete_candidates(
            'MONSTER-WW 1', None, entries, '\\Monster-ww')
        self.assertIn('\\Monster-ww\\T0001', candidates)

    def test_neutral_description_marker_supported(self):
        desc = 'daily\n[appruntime-original-name]' + encode_original_name('MONSTER-WW 1')
        self.assertEqual('MONSTER-WW 1', _display_name_from_description(desc))

    def test_serial_candidate_from_mapping(self):
        candidates = schedule_delete_candidates(
            'MONSTER-WW 1', None, [], '\\Monster-ww', serials=('T0003',))
        self.assertIn('\\Monster-ww\\T0003', candidates)

    def test_install_wires_delete_fallback(self):
        source = (Path(__file__).resolve().parents[1]
                  / 'src' / 'schedule_patch.py').read_text(encoding='utf-8')
        self.assertIn('_patch_delete_task()', source)
        self.assertIn('schedule_delete_candidates(', source)
        self.assertIn('_enumerate_schedule_entries(', source)


class TestScheduleExtrasPreservedOnModify(unittest.TestCase):
    """修改计划任务是 delete+create；扩展参数必须在修改弹窗里回填并写回。"""

    def setUp(self):
        self.source = (Path(__file__).resolve().parents[1]
                       / 'src' / 'schedule_patch.py').read_text(encoding='utf-8')

    def test_modify_dialog_patched(self):
        self.assertIn('def _patch_modify_dialog(', self.source)
        self.assertIn('ModifyScheduleTaskDialog.__init__ = patched_init', self.source)
        self.assertIn('ModifyScheduleTaskDialog.on_modify = patched_modify', self.source)
        self.assertIn("parse_task_args(getattr(task_info, 'actions', ''))", self.source)
        self.assertIn("parse_task_args(getattr(task_info, 'xml_config', ''))", self.source)

    def test_modified_signal_wires_extras(self):
        self.assertIn('def _patch_task_modified(', self.source)
        self.assertIn('ScheduleTaskTab.on_task_modified = patched', self.source)
        self.assertIn('_set_manager_extras(manager, _take_extras())', self.source)

    def test_install_wires_both_patches_independently(self):
        self.assertIn('_patch_modify_dialog, _patch_task_created,\n                  _patch_task_modified', self.source)
        self.assertIn('for patch in (', self.source)


class _BoomTime:
    """模拟缺 win32timezone 的 PyTime：str() 抛异常，但 strftime 可用。"""
    def __str__(self):
        raise ImportError("No module named 'win32timezone'")

    def strftime(self, fmt):
        return '2026/12/01 20:00:00'


class _FullyBrokenTime:
    """str() 与 strftime 都不可用的极端情况。"""
    def __str__(self):
        raise ImportError("No module named 'win32timezone'")


class TestComTimeSafety(unittest.TestCase):
    """回归：COM 时间字段缺依赖时不能让整条任务解析失败（未知/删不掉）。"""

    def test_plain_values(self):
        self.assertEqual(_safe_com_datetime(None), '')
        self.assertEqual(_safe_com_datetime(''), '')
        self.assertEqual(_safe_com_datetime('2026/12/01 20:00:00'),
                         '2026/12/01 20:00:00')

    def test_strftime_fallback(self):
        self.assertEqual(_safe_com_datetime(_BoomTime()), '2026/12/01 20:00:00')

    def test_fully_broken_yields_empty_not_exception(self):
        self.assertEqual(_safe_com_datetime(_FullyBrokenTime()), '')

    def test_patch_installs_com_parse_fix(self):
        source = (Path(__file__).resolve().parents[1]
                  / 'src' / 'schedule_patch.py').read_text(encoding='utf-8')
        self.assertIn('_patch_com_parse()', source)
        self.assertIn('_safe_com_datetime(', source)
        self.assertIn("name in ('NextRunTime', 'LastRunTime', 'Date')", source)


if __name__ == '__main__':
    unittest.main()
