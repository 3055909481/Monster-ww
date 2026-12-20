"""Tests that DeviceManager remembers the user's selected Windows capture method."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

_MON_SCRIPT = Path(__file__).resolve().parents[2] / 'Mon-script'
if str(_MON_SCRIPT) not in sys.path:
    sys.path.insert(0, str(_MON_SCRIPT))

from Mon.device.DeviceManager import DeviceManager


def _make_manager(saved_config=None):
    dm = DeviceManager.__new__(DeviceManager)
    dm.config = dict(saved_config or {})
    dm.windows_capture_config = {
        'capture_method': ['BitBlt_RenderFull', 'WGC', 'WGC_HDR', 'BitBlt', 'DXGI'],
        'interaction': ['PostMessage', 'Pynput', 'PyDirect'],
    }
    dm.child_session_config = None
    dm.in_child_session = False
    dm.device_dict = {
        'pc': {'device': 'windows', 'imei': 'pc', 'connected': False},
        'browser': {'device': 'browser', 'imei': 'browser', 'connected': False},
    }
    dm.config.setdefault('preferred', 'pc')
    dm.start = lambda: None
    return dm


class TestCapturePersistence(unittest.TestCase):
    def test_windows_capture_choice_survives_browser_switch(self):
        dm = _make_manager({'capture': 'BitBlt_RenderFull'})
        dm.set_capture('WGC')
        self.assertEqual(dm.config['capture'], 'WGC')
        self.assertEqual(dm.config['windows_capture'], 'WGC')

        # Switch to browser and back to Windows.
        dm.config['capture'] = 'browser'
        dm.config['preferred'] = 'pc'
        self.assertEqual(dm.get_preferred_capture(), 'WGC')

    def test_windows_capture_choice_survives_restart(self):
        dm = _make_manager({'capture': 'BitBlt_RenderFull'})
        dm.set_capture('WGC_HDR')
        persisted = dict(dm.config)

        # Simulate a fresh DeviceManager instance loading the saved config.
        restarted = _make_manager(persisted)
        self.assertEqual(restarted.get_preferred_capture(), 'WGC_HDR')

    def test_invalid_saved_windows_capture_falls_back_to_first_available(self):
        dm = _make_manager({'capture': 'browser', 'windows_capture': 'NonExistent'})
        dm.config['preferred'] = 'pc'
        self.assertEqual(dm.get_preferred_capture(), 'BitBlt_RenderFull')

    def test_config_exposes_all_windows_capture_methods(self):
        import config as project_config
        methods = project_config.config['windows']['capture_method']
        for name in ('BitBlt_RenderFull', 'WGC', 'WGC_HDR', 'BitBlt', 'DXGI'):
            self.assertIn(name, methods)


if __name__ == '__main__':
    unittest.main()
