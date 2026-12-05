import gettext
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QLocale, QTranslator
from PySide6.QtWidgets import QApplication

import config as project_config
from Mon.ui.qt.common.config import Language, UiConfig
from src import bootstrap as app_bootstrap
from src import ui_i18n_patch
from src.gui.CharacterCodeTab import CharacterCodeTab

ROOT = Path(__file__).resolve().parents[1]


class TestUiChineseDefault(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._qapp = QApplication.instance() or QApplication(sys.argv)

    def test_config_locale_defaults_to_zh_cn(self):
        self.assertEqual(project_config.config.get('locale'), 'zh_CN')

    def test_bootstrap_registers_ui_i18n_patch_for_qt_only(self):
        self.assertIn(('src.ui_i18n_patch', True), app_bootstrap._POST_OK_EXTENSIONS)

    def test_ensure_default_chinese_ui_only_overrides_unconfigured_language(self):
        stub_unconfigured = SimpleNamespace(_read=lambda: {}, language=Language.AUTO)
        self.assertTrue(ui_i18n_patch.ensure_default_chinese_ui(stub_unconfigured))
        self.assertEqual(stub_unconfigured.language, Language.CHINESE_SIMPLIFIED)

        stub_explicit_en = SimpleNamespace(
            _read=lambda: {'language': 'en_US'},
            language=Language.ENGLISH,
        )
        self.assertFalse(ui_i18n_patch.ensure_default_chinese_ui(stub_explicit_en))
        self.assertEqual(stub_explicit_en.language, Language.ENGLISH)

        stub_explicit_auto = SimpleNamespace(
            _read=lambda: {'language': 'Auto'},
            language=Language.AUTO,
        )
        self.assertFalse(ui_i18n_patch.ensure_default_chinese_ui(stub_explicit_auto))
        self.assertEqual(stub_explicit_auto.language, Language.AUTO)

    def test_bundled_qt_qm_catalogs_load_and_translate_zh_cn(self):
        for code in ('zh_CN', 'zh_TW', 'ja_JP', 'ko_KR', 'es_ES'):
            qm = ui_i18n_patch.resolve_qt_qm_path(code)
            self.assertIsNotNone(qm, f'missing qt qm for {code}')
            self.assertTrue(qm.is_file(), f'qm not found on disk: {qm}')

        zh_qm = ui_i18n_patch.resolve_qt_qm_path('zh_CN')
        translator = QTranslator(self._qapp)
        self.assertTrue(translator.load(str(zh_qm)))
        self._qapp.installTranslator(translator)
        try:
            self.assertEqual(QCoreApplication.translate('MainWindow', 'Tasks'), '任务')
            self.assertEqual(QCoreApplication.translate('MainWindow', 'Settings'), '设置')
            self.assertEqual(
                QCoreApplication.translate('app', 'Exit App when Game Exits'),
                '游戏退出时, 自动退出应用',
            )
        finally:
            self._qapp.removeTranslator(translator)
            translator.deleteLater()

    def test_install_patches_qt_install_translator_to_translate_zh_cn(self):
        from Mon.ui.qt.common.config import cfg
        from Mon.ui.qt.util import app as qt_app_mod

        saved_lang = cfg.language
        ui_i18n_patch._INSTALLED = False
        try:
            with patch.object(cfg, '_read', return_value={}):
                self.assertTrue(ui_i18n_patch.install())
            self.assertEqual(cfg.language, Language.CHINESE_SIMPLIFIED)
            locale = qt_app_mod.install_translator(self._qapp)
            self.assertEqual(locale.name(), 'zh_CN')
            self.assertEqual(QCoreApplication.translate('MainWindow', 'Tasks'), '任务')
            self.assertEqual(QCoreApplication.translate('MainWindow', 'About'), '关于')
        finally:
            if qt_app_mod._translator is not None:
                self._qapp.removeTranslator(qt_app_mod._translator)
                qt_app_mod._translator.deleteLater()
                qt_app_mod._translator = None
            cfg.language = saved_lang

    def test_zh_cn_gettext_catalog_covers_all_ui_keys(self):
        i18n_dir = ROOT / 'i18n'
        tr = gettext.translation('ok', localedir=str(i18n_dir), languages=['zh_CN'])
        required_keys = (
            'Enable Click Jitter',
            'Click Jitter Radius (px)',
            'Enable Humanized Timing',
            'Exit Realm on Death',
            'Fallback Domain Region If Not Found',
            'Game Server',
            'CN Client Path',
            'Global Client Path',
            'Close Extra Wuthering Waves Clients',
            'Auto Accelerate Global Server with AK',
            'AK Accelerator Path',
            'Tacet Suppression Selection',
            'Auto Select Latest Tacet',
            'Forgery Region',
            'Weapon Type',
            'Auto Select Latest Forgery',
            'Region Selection',
            'Auto Select Latest Simulation',
            'Use Echo Box for Daily Echo',
            'Weekly Boss Selection',
            'Auto Select Latest Weekly Boss',
            'Auto Select Latest Domain',
            'Routine Plan',
            'Configure Routine Plans',
            'Custom Flow',
            'Configure Custom Flows',
            'Diagnostics',
            'Boss',
            'BOSS',
            'Info',
            'Value',
            'Running',
            'Time Elapsed',
            'Saved',
            'Delete',
            'Fetch Team Codes',
        )
        for key in required_keys:
            with self.subTest(key=key):
                translated = tr.gettext(key)
                self.assertNotEqual(translated, key)
                self.assertTrue(translated.strip())

    def test_character_code_tab_tr_uses_locale_fallbacks_when_zh_cn_active(self):
        zh_app = SimpleNamespace(
            config={'debug': False},
            tr=lambda text: text,
            locale=QLocale(QLocale.Language.Chinese, QLocale.Script.SimplifiedChineseScript),
        )
        with patch('src.gui.CharacterCodeTab.og.app', zh_app):
            tab = CharacterCodeTab()
            try:
                self.assertEqual(tab.tr('Saved'), '存档')
                self.assertEqual(tab.tr('Delete'), '删除')
                self.assertEqual(tab.tr('Fetch Team Codes'), '拉取同队配置')
                self.assertEqual(tab.save_button.text(), '保存')
            finally:
                tab.deleteLater()

    def test_character_code_tab_widgets_show_chinese_with_ok_translation(self):
        tr = gettext.translation('ok', localedir=str(ROOT / 'i18n'), languages=['zh_CN'])
        zh_app = SimpleNamespace(
            config={'debug': False},
            tr=tr.gettext,
            locale=QLocale(QLocale.Language.Chinese, QLocale.Script.SimplifiedChineseScript),
        )
        with patch('src.gui.CharacterCodeTab.og.app', zh_app):
            tab = CharacterCodeTab()
            try:
                self.assertEqual(tab.name, '角色代码')
                self.assertEqual(tab.save_button.text(), '保存')
                self.assertEqual(tab.delete_variant_button.text(), '删除')
                self.assertEqual(tab.fetch_variant_button.text(), '拉取同队配置')
            finally:
                tab.deleteLater()


if __name__ == '__main__':
    unittest.main()
