"""守卫：运行时可见的上游拼写已清理。

覆盖用户指出的 6 项里可清理的两项：
  ① CustomCharLoader 动态模块名前缀（进 sys.modules / __module__ / traceback）
  ⑥ CI 提交身份（仓库可见）

其余项之所以不改，见对应代码注释：
  ② ok_tasks/ok_import 已改名并迁移（TestIdentityScriptFolders）
  ③ 框架内字符串在 Mon-script fork v3.0.17 清洗
  ④ identity.py 是 patch 入口，必须源码
  ⑤ 资产同构是 fork 固有属性
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOADER = (ROOT / 'src' / 'char' / 'CustomCharLoader.py').read_text(encoding='utf-8')
REQS = (ROOT / 'requirements.txt').read_text(encoding='utf-8')


class TestBrandingResidue(unittest.TestCase):

    def test_dynamic_module_names_use_product_prefix(self):
        self.assertIn('monster_ww_team_', LOADER)
        self.assertIn('monster_ww_custom_char_', LOADER)
        self.assertNotIn('ok_ww_team_', LOADER)
        self.assertNotIn('ok_ww_custom_char_', LOADER)

    def test_ci_commit_identity(self):
        for name in ('build.yml', 'test.yml'):
            text = (ROOT / '.github' / 'workflows' / name).read_text(encoding='utf-8')
            self.assertIn('monster-ww-bot@users.noreply.github.com', text, name)
            self.assertIn('"Monster-ww Bot"', text, name)
            self.assertNotIn('ok-oldking@users.noreply.github.com', text, name)

    def test_mon_script_dependency_pinned_to_rebranded_tag(self):
        match = re.search(r'Mon-script\[ocr,qt\] @ (\S+)', REQS)
        self.assertIsNotNone(match, 'requirements.txt 缺 Mon-script 依赖')
        self.assertIn('v3.0.17-mon1', match.group(1), '未指向清洗后的 fork tag')


if __name__ == '__main__':
    unittest.main()
