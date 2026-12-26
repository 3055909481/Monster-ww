"""窗口轮询 / overlay 进程校验开关默认值（P1 配置，默认保持原行为）。"""
import unittest

import config


class TestWindowPollOptions(unittest.TestCase):
    def test_defaults_preserve_legacy_behaviour(self):
        defaults = config.basic_config_option.default_config
        self.assertEqual(defaults.get('Window Poll Interval (ms)'), 200)
        self.assertIs(defaults.get('Lazy Window Polling'), False)
        self.assertIs(defaults.get('Verify Overlay Process'), True)

    def test_types_and_descriptions_registered(self):
        types = config.basic_config_option.config_type or {}
        self.assertEqual(types['Window Poll Interval (ms)'].get('min'), 50)
        self.assertEqual(types['Window Poll Interval (ms)'].get('max'), 5000)
        self.assertIn('Lazy Window Polling', types)
        self.assertIn('Verify Overlay Process', types)
        desc = config.basic_config_option.config_description
        for key in ('Window Poll Interval (ms)', 'Lazy Window Polling', 'Verify Overlay Process'):
            self.assertTrue(desc.get(key), key)


if __name__ == '__main__':
    unittest.main()
