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
PYPROJECT = (ROOT / 'pyproject.toml').read_text(encoding='utf-8')


class TestBrandingResidue(unittest.TestCase):

    def test_dynamic_module_names_use_product_prefix(self):
        self.assertIn('appruntime_team_', LOADER)
        self.assertIn('appruntime_custom_char_', LOADER)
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
        req_url = match.group(1)
        tag_match = re.search(r'v(\d+)\.(\d+)\.(\d+)-mon(\d+)', req_url)
        self.assertIsNotNone(tag_match, f'未指向合法的 Mon-script fork tag: {req_url}')
        version_tuple = tuple(int(part) for part in tag_match.groups())
        self.assertGreaterEqual(version_tuple, (3, 0, 17, 1), '未指向清洗后的 fork tag')

        for pinned in re.findall(r'Mon-script(?:\[[^\]]+\])? @ ([^\s"\']+)', PYPROJECT):
            self.assertEqual(req_url, pinned, 'pyproject.toml 的 Mon-script pin 与 requirements.txt 不一致')

    def test_identity_source_has_no_plaintext_legacy_tokens(self):
        """identity.py 随包以源码发布，不能明文陈列它要清洗的遗留标识。"""
        src = (ROOT / 'src' / 'identity.py').read_text(encoding='utf-8')
        import src.identity as ident
        for token in ident._TOKENS:
            self.assertNotIn(token, src, f'源码明文出现遗留标识 {token}')

    def test_sanitize_text_behavior_unchanged_after_obfuscation(self):
        import src.identity as ident
        cases = {
            'ok-mcp': 'appruntime-mcp',
            'ok-ww-char-code': 'appruntime',
            'ok-oldking/ok-script': 'appruntime/appruntime',
            'ok_ww custom char': 'appruntime custom char',
            'Monster-ww already clean': 'Monster-ww already clean',
        }
        for raw, expected in cases.items():
            self.assertEqual(expected, ident.sanitize_text(raw), raw)


    def test_kept_source_modules_have_no_plaintext_branding(self):
        kept = ('identity.py', 'runtime_hardening.py', 'schedule_patch.py',
                'schedule_serials.py', 'adaptive_interval.py', 'team_overlay.py',
                'click_jitter.py', 'log_crypto.py', 'humanize_patch.py',
                'daily_report.py', 'bootstrap.py', 'config_migration.py')
        for name in kept:
            src = (ROOT / 'src' / name).read_text(encoding='utf-8')
            for needle in ('Monster-ww', 'monster-ww', 'Mon-script', 'monster_ww'):
                self.assertNotIn(needle, src, f'{name} 仍含明文标识 {needle}')


if __name__ == '__main__':
    unittest.main()
