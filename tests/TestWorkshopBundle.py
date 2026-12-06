"""工坊队伍代码包的完整性守卫。"""

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestWorkshopBundle(unittest.TestCase):
    def setUp(self):
        self.index = json.loads((ROOT / 'workshop_bundle' / 'teams.json').read_text(encoding='utf-8'))

    def test_index_matches_zip_files(self):
        listed = {c['filename'] for team in self.index['teams'] for c in team['codes']}
        actual = {p.name for p in (ROOT / 'workshop_bundle' / 'codes').glob('*.zip')}
        self.assertEqual(listed, actual)
        self.assertEqual(len(listed), self.index['totalCodes'])

    def test_aemeath_mon1_fix_included(self):
        import zipfile
        from src.char.CustomCharLoader import inspect_team_archive

        aemeath = next(t for t in self.index['teams'] if t['slug'] == 'Aemeath_Lynae_Mornye')
        names = {c['filename'] for c in aemeath['codes']}
        self.assertIn('Aemeath_Lynae_Mornye_楽山_3.2.0-mon1.zip', names)

        archive_path = ROOT / 'workshop_bundle' / 'codes' / 'Aemeath_Lynae_Mornye_楽山_3.2.0-mon1.zip'
        info = inspect_team_archive(archive_path)
        mornye_code = info['codes']['Mornye']
        self.assertIn('self.task.mouse_up()', mornye_code)
        self.assertIn('self.last_heavy = time.time()', mornye_code)
        self.assertIn('time_out=5', mornye_code)
        self.assertNotIn('self,self.click_echo()', mornye_code)
        linnai_code = info['codes']['Linnai']
        self.assertIn('lambda: self.con_both(self), post_action=self.click, time_out=5', linnai_code)
        with zipfile.ZipFile(archive_path) as zf:
            self.assertIn('Mornye.py', zf.namelist())
            self.assertIn('Linnai.py', zf.namelist())


if __name__ == '__main__':
    unittest.main()
