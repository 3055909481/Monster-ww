"""基础按键按压时长配置与开关的单元测试。"""

import unittest
from pathlib import Path
from unittest.mock import Mock

from src import humanize_patch as hp

REPO = Path(__file__).resolve().parents[1]


def _executor(custom_enabled=False, ms=50, humanized=False):
    ex = Mock()
    cfg = {
        hp.KEY_PRESS_ENABLED: custom_enabled,
        hp.KEY_PRESS_DURATION_MS: ms,
        hp.KEY_ENABLED: humanized,
    }
    gc = Mock()
    gc.get_config.return_value = cfg
    ex.global_config = gc
    return ex


class TestKeyPressDurationConfig(unittest.TestCase):
    def test_config_defaults_present(self):
        source = (REPO / 'config.py').read_text(encoding='utf-8')
        self.assertIn("'Enable Custom Key Press Duration': False", source)
        self.assertIn("'Base Key Press Duration (ms)': 50", source)


class TestResolveKeyDownTime(unittest.TestCase):
    def test_disabled_keeps_original_down_time(self):
        ex = _executor(custom_enabled=False, ms=80, humanized=False)
        self.assertEqual(hp._resolve_key_down_time(0.01, ex), 0.01)
        self.assertEqual(hp._resolve_key_down_time(0.02, ex), 0.02)

    def test_enabled_overrides_short_press_but_keeps_long_press(self):
        ex = _executor(custom_enabled=True, ms=50, humanized=False)
        self.assertEqual(hp._resolve_key_down_time(0.01, ex), 0.05)
        self.assertEqual(hp._resolve_key_down_time(0.02, ex), 0.05)
        self.assertEqual(hp._resolve_key_down_time(0.6, ex), 0.6)

    def test_clamps_out_of_range_and_invalid_values(self):
        self.assertEqual(hp._custom_key_down_time(_executor(True, ms=1)), 0.01)
        self.assertEqual(hp._custom_key_down_time(_executor(True, ms=999)), 0.15)
        self.assertEqual(hp._custom_key_down_time(_executor(True, ms='bad')), 0.05)

    def test_combined_with_humanize_stays_around_base_duration(self):
        ex = _executor(custom_enabled=True, ms=60, humanized=True)
        samples = [hp._resolve_key_down_time(0.02, ex) for _ in range(100)]
        self.assertTrue(all(0.048 <= v <= 0.072 for v in samples))
        self.assertGreater(len(set(samples)), 10)

    def test_key_hook_applies_custom_duration(self):
        op = Mock()
        op.executor = _executor(custom_enabled=True, ms=70, humanized=False)
        key, dt = hp._key_hook(op, 'e', 0.02)
        self.assertEqual(key, 'e')
        self.assertEqual(dt, 0.07)


if __name__ == '__main__':
    unittest.main()
