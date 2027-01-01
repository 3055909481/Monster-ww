"""同一支队伍换另一份代码(工坊导入 / 存档下拉), 队伍目录和存档目录带「只读」属性时也要换得过去。

GitHub issue 18: 换轴报 [WinError 5] 存取被拒 'configs\\custom_team_variants\\<队伍键>\\<存档 id>'。
目录只读时 shutil.rmtree 删得掉里面的文件、删不掉目录本身; copytree 又会把只读属性一起复制, 所以之后每次都失败。

configs 指到临时目录, 不碰真实的 configs。
在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_team_variants
"""
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from Mon.util.config import Config  # noqa: E402
from src.char import CustomCharLoader as loader  # noqa: E402
from src.char import TeamVariants as variants  # noqa: E402
from src.char.CharFactory import char_dict  # noqa: E402

TEAM = ('Hsin', 'Lily', 'Suoming')
CLASSES = {info['cls'].__name__: info['cls'] for info in char_dict.values()}


def archive(version):
    codes = {name: f"from {CLASSES[name].__module__} import {name} as _Base\n\n\n"
                   f"class {name}(_Base):\n    MARK = '{version}'\n" for name in TEAM}
    manifest = {'name': 'Hsin_Lily_Suoming', 'author': '楽山', 'version': version, 'description': '心锁莉',
                'team': 'Hsin, Lily, Suoming'}
    return {'manifest': manifest, 'team': TEAM, 'codes': codes}


def remove_readonly(func, path, _error):
    os.chmod(path, stat.S_IWRITE)
    func(path)


class ReadonlyFolderTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp()
        self.saved_folder = Config.config_folder
        Config.config_folder = self.temp
        loader.clear_team_char_cache()
        self.live = loader.get_custom_team_folder(TEAM)
        self.root = variants.get_variant_root(TEAM)

    def tearDown(self):
        loader.clear_team_char_cache()
        Config.config_folder = self.saved_folder
        shutil.rmtree(self.temp, onexc=remove_readonly)

    def mark(self, folder):
        return (Path(folder) / 'Hsin.py').read_text(encoding='utf-8').split("MARK = '")[1].split("'")[0]

    def leftovers(self):
        """换完不该剩下的临时目录(都以 . 开头)。"""
        return [item.name for folder in (self.live.parent, self.root) for item in folder.iterdir()
                if item.name.startswith('.')]

    def test_switch_back_and_forth(self):
        variants.import_archive_as_active(archive('1.0.0'))
        first = variants.active_variant_id(TEAM)
        second, _stashed = variants.import_archive_as_active(archive('2.0.0'))
        for folder in (self.live, self.root / first, self.root / second):
            os.chmod(folder, stat.S_IREAD)

        for variant_id, version in ((first, '1.0.0'), (second, '2.0.0'), (first, '1.0.0')):
            self.assertTrue(variants.activate_variant(TEAM, variant_id))
            self.assertEqual(variants.active_variant_id(TEAM), variant_id)
            self.assertEqual(self.mark(self.live), version)
        self.assertEqual(self.mark(self.root / second), '2.0.0')
        self.assertEqual(self.leftovers(), [])

    def test_import_after_a_failed_switch(self):
        """旧版报错那次已经把存档里的文件删光, 只剩一个只读空目录: 更新后再点导入要能换过去, 原来那份也收得回来。"""
        variants.import_archive_as_active(archive('1.0.0'))
        first = variants.active_variant_id(TEAM)
        empty = self.root / first
        empty.mkdir(parents=True, exist_ok=True)
        os.chmod(empty, stat.S_IREAD)

        second, stashed = variants.import_archive_as_active(archive('2.0.0'))
        self.assertTrue(stashed)
        self.assertEqual(variants.active_variant_id(TEAM), second)
        self.assertEqual(self.mark(self.live), '2.0.0')
        self.assertEqual(self.mark(self.root / first), '1.0.0')
        self.assertEqual(self.leftovers(), [])


if __name__ == '__main__':
    unittest.main()
