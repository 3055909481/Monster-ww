"""计划任务只列出当前应用的任务，不再混入其他 ok-* 应用（Mon-script fork 改动）。

防止框架升级回退到上游"列出所有 ok-* 目录"的行为（旧版 OK-WW 残留删不掉）。
"""

import unittest
from pathlib import Path
from unittest.mock import Mock

from Mon.util.windows_schedule import WindowsScheduleManager

from src.schedule_patch import schedule_delete_candidates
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


if __name__ == '__main__':
    unittest.main()
