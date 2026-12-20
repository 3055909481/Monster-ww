"""计划任务根目录固定为 \\Monster-ww，不随启动级随机 gui_title 变化。

配置文件目录（%APPDATA%/Monster-ww/configs）是固定的，计划任务目录也必须
固定，否则每次启动窗口标题随机后旧计划任务在 UI 里全部消失，用户不得不
重新配置。
"""

import tempfile
import unittest
from pathlib import Path

from Mon.util.windows_schedule import WindowsScheduleManager

from src import runtime_hardening as rh


class TestScheduleRootFixed(unittest.TestCase):
    def test_schedule_root_constant(self):
        self.assertEqual(rh.SCHEDULE_ROOT_PATH, "\\Monster-ww")

    def test_manager_root_ignores_random_gui_title(self):
        rh._patch_schedule_root()
        with tempfile.TemporaryDirectory() as td:
            mgr = WindowsScheduleManager(
                config={"gui_title": "Random-Title-Ab3x", "config_folder": td}
            )
            self.assertEqual(mgr.SCHEDULE_ROOT_PATH, "\\Monster-ww")

    def test_index_sync_root_ignores_random_gui_title(self):
        rh.apply_schedule_index_root_patch()
        from Mon.ui.qt.tasks import schedule_index_sync
        import Mon

        had_og = hasattr(Mon, "og")
        old_og = getattr(Mon, "og", None)

        class _FakeOg:
            config = {"gui_title": "Random-Title-Ab3x"}

        Mon.og = _FakeOg()
        try:
            self.assertEqual(schedule_index_sync._schedule_root_path(), "\\Monster-ww")
        finally:
            if had_og:
                Mon.og = old_og
            else:
                delattr(Mon, "og")

    def test_schedule_patch_installs_root_patch(self):
        source = (
            Path(__file__).resolve().parents[1] / "src" / "schedule_patch.py"
        ).read_text(encoding="utf-8")
        self.assertIn("_patch_schedule_root_path", source)
        self.assertIn("apply_schedule_index_root_patch", source)

    def test_window_title_identity_still_dynamic(self):
        source = (
            Path(__file__).resolve().parents[1] / "src" / "identity.py"
        ).read_text(encoding="utf-8")
        self.assertIn('cfg["gui_title"] = WINDOW_TITLE', source)
        self.assertIn("OVERLAY_WINDOW_CLASS = f\"{title}.Overlay.", source)


if __name__ == "__main__":
    unittest.main()
