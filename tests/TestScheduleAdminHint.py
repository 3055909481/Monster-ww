"""非管理员创建计划任务失败时给出可操作的权限提示。"""

import types
import unittest
from unittest.mock import patch

from src import schedule_patch as sp

_ORIGINAL_ON_TASK_CREATED = None


def setUpModule():
    global _ORIGINAL_ON_TASK_CREATED
    from Mon.ui.qt.tasks import ScheduleTaskTab as mod
    _ORIGINAL_ON_TASK_CREATED = mod.ScheduleTaskTab.on_task_created


def tearDownModule():
    from Mon.ui.qt.tasks import ScheduleTaskTab as mod
    if _ORIGINAL_ON_TASK_CREATED is not None:
        mod.ScheduleTaskTab.on_task_created = _ORIGINAL_ON_TASK_CREATED


class _Cache:
    def __init__(self, entries):
        self._entries = list(entries)

    def get_all(self):
        return list(self._entries)


class _Manager:
    def __init__(self, entries=None):
        self.cache = _Cache(entries or [])


def _task(name, path):
    return types.SimpleNamespace(name=name, path=path)


class TestScheduleAdminHint(unittest.TestCase):
    def setUp(self):
        sp._reset_extras()
        from Mon.ui.qt.tasks import ScheduleTaskTab as mod
        mod.ScheduleTaskTab.on_task_created = _ORIGINAL_ON_TASK_CREATED

    def tearDown(self):
        from Mon.ui.qt.tasks import ScheduleTaskTab as mod
        mod.ScheduleTaskTab.on_task_created = _ORIGINAL_ON_TASK_CREATED
        sp._reset_extras()

    def _install(self, before=(), after=()):
        from Mon.ui.qt.tasks import ScheduleTaskTab as mod

        tab = mod.ScheduleTaskTab.__new__(mod.ScheduleTaskTab)
        tab.schedule_manager = _Manager(before)
        tab.errors = []
        tab.show_error = lambda message: tab.errors.append(message)

        def fake_original(self, *args, **kwargs):
            self.schedule_manager.cache._entries = list(after)

        mod.ScheduleTaskTab.on_task_created = fake_original
        sp._patch_task_created()
        return tab

    def test_non_admin_failure_shows_admin_hint(self):
        tab = self._install(before=[], after=[])
        with patch.object(sp, '_is_admin', return_value=False):
            tab.on_task_created('日常', 1, None, 0, 21, 30, True)
        self.assertTrue(tab.errors)
        self.assertIn('管理员', tab.errors[-1])

    def test_non_admin_success_does_not_show_hint(self):
        tab = self._install(
            before=[],
            after=[_task('日常', '\\AppRuntime\\T0001')],
        )
        with patch.object(sp, '_is_admin', return_value=False):
            tab.on_task_created('日常', 1, None, 0, 21, 30, True)
        self.assertEqual(tab.errors, [])

    def test_admin_failure_does_not_show_hint(self):
        tab = self._install(before=[], after=[])
        with patch.object(sp, '_is_admin', return_value=True):
            tab.on_task_created('日常', 1, None, 0, 21, 30, True)
        self.assertEqual(tab.errors, [])

    def test_same_name_old_task_does_not_count_as_success(self):
        old = _task('日常', '\\AppRuntime\\T0001')
        tab = self._install(before=[old], after=[old])
        with patch.object(sp, '_is_admin', return_value=False):
            tab.on_task_created('日常', 1, None, 0, 21, 30, True)
        self.assertTrue(tab.errors)
        self.assertIn('管理员', tab.errors[-1])

    def test_default_task_name_is_matched(self):
        tab = self._install(
            before=[],
            after=[_task('AutoTask_1', '\\AppRuntime\\T0002')],
        )
        with patch.object(sp, '_is_admin', return_value=False):
            tab.on_task_created('', 1, None, 0, 21, 30, True)
        self.assertEqual(tab.errors, [])


if __name__ == '__main__':
    unittest.main()
