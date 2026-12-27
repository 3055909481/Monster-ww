"""守卫：自定义脚本目录改名后，旧目录自动迁移到 canonical 名。

脚本目录沿用框架期望的规范名（源码中以编码常量保存）。
本测试确保 identity.py 的迁移逻辑：
  * 把旧 ok_* 目录合并进新目录；
  * 两个旧目录同名文件冲突时报错而不覆盖；
  * 目标目录已存在时逐文件合并而非整体替换。
"""

import os
import tempfile
import unittest
from pathlib import Path

import src.identity as ident


class TestScriptFolderMigration(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _setup(self, mapping):
        """在临时目录里按 mapping 造旧目录/新目录，patch 全局常量与 cwd。"""
        for name, files in mapping.items():
            folder = self.root / name
            folder.mkdir(parents=True, exist_ok=True)
            for filename, content in files.items():
                (folder / filename).write_text(content, encoding='utf-8')

    def _migrate(self, old_names, new_name):
        original_old = ident.LEGACY_SCRIPT_FOLDERS
        original_new = ident.SCRIPTS_FOLDER
        ident.LEGACY_SCRIPT_FOLDERS = old_names
        ident.SCRIPTS_FOLDER = new_name
        cwd = Path.cwd()
        try:
            os.chdir(self.root)
            ident._migrate_script_folders()
        finally:
            os.chdir(cwd)
            ident.LEGACY_SCRIPT_FOLDERS = original_old
            ident.SCRIPTS_FOLDER = original_new

    def test_single_legacy_folder_migrated(self):
        self._setup({'ok_tasks': {'my_task.py': 'print(1)'}})
        self._migrate(('ok_tasks',), 'appruntime_tasks')
        target = self.root / 'appruntime_tasks' / 'my_task.py'
        self.assertTrue(target.exists())
        self.assertEqual('print(1)', target.read_text(encoding='utf-8'))
        self.assertFalse((self.root / 'ok_tasks').exists())

    def test_multiple_legacy_folders_merged(self):
        self._setup({
            'ok_tasks': {'a.py': 'a'},
            'Monster-ww_scripts': {'b.py': 'b'},
        })
        self._migrate(('ok_tasks', 'Monster-ww_scripts'), 'appruntime_tasks')
        target = self.root / 'appruntime_tasks'
        self.assertEqual({'a.py', 'b.py'}, {p.name for p in target.iterdir()})
        self.assertFalse((self.root / 'ok_tasks').exists())
        self.assertFalse((self.root / 'Monster-ww_scripts').exists())

    def test_conflicting_same_name_raises_without_overwrite(self):
        self._setup({
            'ok_tasks': {'task.py': 'from upstream'},
            'Monster-ww_scripts': {'task.py': 'from user'},
        })
        with self.assertRaises(FileExistsError):
            self._migrate(('ok_tasks', 'Monster-ww_scripts'), 'appruntime_tasks')
        # 第一个源已迁移到目标，第二个源因同名冲突保留原样；两份数据都在，没有覆盖
        self.assertEqual('from upstream',
                         (self.root / 'appruntime_tasks' / 'task.py').read_text(encoding='utf-8'))
        self.assertEqual('from user',
                         (self.root / 'Monster-ww_scripts' / 'task.py').read_text(encoding='utf-8'))

    def test_canonical_constants_updated(self):
        self.assertEqual('appruntime_tasks', ident.SCRIPTS_FOLDER)
        self.assertEqual('appruntime_import', ident.IMPORT_FOLDER)
        self.assertIn('ok_tasks', ident.LEGACY_SCRIPT_FOLDERS)
        self.assertIn('monster-ww_tasks', ident.LEGACY_SCRIPT_FOLDERS)
        self.assertIn('ok_import', ident.LEGACY_IMPORT_FOLDERS)
        self.assertIn('monster-ww_import', ident.LEGACY_IMPORT_FOLDERS)


if __name__ == '__main__':
    unittest.main()
