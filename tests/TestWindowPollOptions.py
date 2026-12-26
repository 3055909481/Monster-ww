"""窗口轮询 / overlay 进程校验 / 空闲期设备刷新开关默认值（空闲安全默认）。"""
import unittest

import config


class TestWindowPollOptions(unittest.TestCase):
    def test_defaults_are_idle_safe(self):
        defaults = config.basic_config_option.default_config
        self.assertEqual(defaults.get('Window Poll Interval (ms)'), 1000)
        self.assertIs(defaults.get('Lazy Window Polling'), True)
        self.assertIs(defaults.get('Verify Overlay Process'), False)
        self.assertIs(defaults.get('Skip Device Refresh When Idle'), True)

    def test_types_and_descriptions_registered(self):
        types = config.basic_config_option.config_type or {}
        self.assertEqual(types['Window Poll Interval (ms)'].get('min'), 50)
        self.assertEqual(types['Window Poll Interval (ms)'].get('max'), 5000)
        self.assertIn('Lazy Window Polling', types)
        self.assertIn('Verify Overlay Process', types)
        self.assertIn('Skip Device Refresh When Idle', types)
        desc = config.basic_config_option.config_description
        for key in ('Window Poll Interval (ms)', 'Lazy Window Polling', 'Verify Overlay Process',
                    'Skip Device Refresh When Idle'):
            self.assertTrue(desc.get(key), key)

    def test_all_keys_are_in_the_game_group(self):
        types = config.basic_config_option.config_type or {}
        for key in ('Window Poll Interval (ms)', 'Lazy Window Polling', 'Verify Overlay Process',
                    'Skip Device Refresh When Idle'):
            self.assertEqual(types[key].get('group'), 'Game', key)


if __name__ == '__main__':
    unittest.main()
