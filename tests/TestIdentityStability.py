"""进程身份稳定性：默认固定标识，``Randomize Startup Identity`` 配置项才启用随机化。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
from src import identity


def _write_basic_options(root, payload):
    folder = Path(root) / 'AppRuntime' / 'configs'
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / 'Basic Options.json'
    if payload is None:
        return target
    if isinstance(payload, str):
        target.write_text(payload, encoding='utf-8')
    else:
        target.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    return target


class TestRandomIdentityOption(unittest.TestCase):
    def setUp(self):
        identity._reset_random_identity_cache()

    def tearDown(self):
        identity._reset_random_identity_cache()

    def _enabled_with(self, payload):
        with tempfile.TemporaryDirectory() as root:
            _write_basic_options(root, payload)
            with patch.dict(os.environ, {'APPDATA': root}):
                identity._reset_random_identity_cache()
                return identity._random_identity_enabled()

    def test_option_key_name(self):
        self.assertEqual(identity.RANDOM_IDENTITY_OPTION, 'Randomize Startup Identity')

    def test_missing_file_means_stable(self):
        with tempfile.TemporaryDirectory() as root:
            with patch.dict(os.environ, {'APPDATA': root}):
                identity._reset_random_identity_cache()
                self.assertFalse(identity._random_identity_enabled())

    def test_missing_key_means_stable(self):
        self.assertFalse(self._enabled_with({'Lazy Window Polling': True}))

    def test_explicit_false_means_stable(self):
        self.assertFalse(self._enabled_with({'Randomize Startup Identity': False}))

    def test_explicit_true_enables_randomization(self):
        self.assertTrue(self._enabled_with({'Randomize Startup Identity': True}))

    def test_malformed_json_means_stable(self):
        self.assertFalse(self._enabled_with('{ not json'))

    def test_non_dict_payload_means_stable(self):
        self.assertFalse(self._enabled_with('[1, 2, 3]'))

    def test_missing_appdata_means_stable(self):
        env = {k: v for k, v in os.environ.items() if k not in ('APPDATA', 'APP_CONFIG_DIR')}
        with patch.dict(os.environ, env, clear=True):
            identity._reset_random_identity_cache()
            self.assertFalse(identity._random_identity_enabled())

    def test_app_config_dir_override(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as custom:
            _write_basic_options(root, {'Randomize Startup Identity': False})
            Path(custom, 'Basic Options.json').write_text(
                json.dumps({'Randomize Startup Identity': True}),
                encoding='utf-8',
            )
            with patch.dict(os.environ, {'APPDATA': root, 'APP_CONFIG_DIR': custom}):
                identity._reset_random_identity_cache()
                self.assertTrue(identity._random_identity_enabled())

    def test_result_is_cached(self):
        with tempfile.TemporaryDirectory() as root:
            path = _write_basic_options(root, {'Randomize Startup Identity': True})
            with patch.dict(os.environ, {'APPDATA': root}):
                identity._reset_random_identity_cache()
                self.assertTrue(identity._random_identity_enabled())
                path.write_text(json.dumps({'Randomize Startup Identity': False}), encoding='utf-8')
                # Cached: the option must not flip mid-process.
                self.assertTrue(identity._random_identity_enabled())
                identity._reset_random_identity_cache()
                self.assertFalse(identity._random_identity_enabled())


class TestStartupIdentityResolution(unittest.TestCase):
    def setUp(self):
        identity._reset_random_identity_cache()
        self._title = identity.WINDOW_TITLE
        self._class = identity.OVERLAY_WINDOW_CLASS

    def tearDown(self):
        identity.WINDOW_TITLE = self._title
        identity.OVERLAY_WINDOW_CLASS = self._class
        identity._reset_random_identity_cache()

    def test_stable_identity_by_default(self):
        with patch.object(identity, '_random_identity_enabled', return_value=False):
            title = identity._apply_startup_identity()
        self.assertEqual(title, identity.APP_TITLE)
        self.assertEqual(identity.WINDOW_TITLE, identity.APP_TITLE)
        self.assertEqual(identity.OVERLAY_WINDOW_CLASS, f'{identity.APP_SLUG}.Overlay')

    def test_random_identity_when_option_enabled(self):
        with patch.object(identity, '_random_identity_enabled', return_value=True):
            title = identity._apply_startup_identity()
        self.assertNotEqual(title, identity.APP_TITLE)
        self.assertIn('-', title)
        self.assertTrue(identity.OVERLAY_WINDOW_CLASS.startswith(f'{title}.Overlay.'))
        self.assertNotEqual(identity.OVERLAY_WINDOW_CLASS, f'{identity.APP_SLUG}.Overlay')

    def test_build_profile_disabled_when_option_off(self):
        with patch.object(identity, '_random_identity_enabled', return_value=False):
            self.assertIsNone(identity._load_build_identity_profile())


class TestIdentityOptionRegistered(unittest.TestCase):
    def test_default_is_disabled(self):
        defaults = config.basic_config_option.default_config
        self.assertIs(defaults.get('Randomize Startup Identity'), False)

    def test_type_and_description(self):
        types = config.basic_config_option.config_type or {}
        self.assertEqual(types['Randomize Startup Identity'].get('group'), 'Game')
        desc = config.basic_config_option.config_description
        self.assertTrue(desc.get('Randomize Startup Identity'))


if __name__ == '__main__':
    unittest.main()
