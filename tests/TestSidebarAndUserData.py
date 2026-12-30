import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config as app_config
from src import user_data_transfer as udt
from src.gui.CharacterCodeTab import CharacterCodeTab
from src.gui.CustomFlowTab import CustomFlowTab
from src.gui.DailyReportTab import DailyReportTab
from src.gui.EndgameTab import EndgameTab
from src.gui.RoutineTab import RoutineTab
from src.gui.TaskMonitorTab import TaskMonitorTab
from src.gui.UserDataTab import UserDataTab, resolve_working_dir


class TestSidebarAndUserData(unittest.TestCase):

    def test_nav_sections_configured(self):
        keys = [k for k, _ in app_config.config['nav_sections']]
        self.assertEqual(keys, ['run', 'automation', 'combat', 'game', 'develop'])
        self.assertEqual(TaskMonitorTab.nav_section, 'run')
        self.assertEqual(RoutineTab.nav_section, 'automation')
        self.assertEqual(CustomFlowTab.nav_section, 'automation')
        self.assertEqual(DailyReportTab.nav_section, 'automation')
        self.assertEqual(CharacterCodeTab.nav_section, 'combat')
        self.assertEqual(EndgameTab.nav_section, 'combat')
        self.assertEqual(UserDataTab.nav_section, 'game')
        self.assertEqual(app_config.char_config_option.nav_section, 'combat')
        self.assertFalse(app_config.cloud_config_option.default_config['Enable Combat Axis'])

    def test_safe_replace_cross_drive_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'src.tmp'
            dst = Path(td) / 'dst.json'
            src.write_text('{"ok": 1}', encoding='utf-8')
            real_replace = udt.os.replace
            calls = {'n': 0}

            def fake_replace(a, b):
                calls['n'] += 1
                if calls['n'] == 1:
                    err = OSError(18, 'Cross-device link')
                    err.winerror = 17
                    raise err
                return real_replace(a, b)

            with patch.object(udt.os, 'replace', side_effect=fake_replace):
                udt._safe_replace(src, dst)
            self.assertEqual(dst.read_text(encoding='utf-8'), '{"ok": 1}')
            self.assertFalse(src.exists())

    def test_export_import_includes_cloud_profiles_only_when_opted_in(self):
        with tempfile.TemporaryDirectory() as td:
            working = Path(td) / 'working'
            (working / 'configs').mkdir(parents=True)
            (working / 'configs' / 'app.json').write_text('{"a": 1}', encoding='utf-8')
            (working / 'data' / 'cloud_profiles' / 'acct1').mkdir(parents=True)
            (working / 'data' / 'cloud_profiles' / 'acct1' / 'cookie.txt').write_text('secret', encoding='utf-8')

            zip_no_login = Path(td) / 'no_login.zip'
            stats = udt.export_config(working, zip_no_login, include_login=False)
            self.assertEqual(stats['files'], 1)

            zip_login = Path(td) / 'with_login.zip'
            stats2 = udt.export_config(working, zip_login, include_login=True)
            self.assertEqual(stats2['files'], 2)
            self.assertIn('data/cloud_profiles', stats2['dirs'])

    def test_resolve_working_dir(self):
        fake = Path('D:/app/working/src/gui/UserDataTab.py')
        self.assertEqual(resolve_working_dir(fake), Path('D:/app/working'))


if __name__ == '__main__':
    unittest.main()
