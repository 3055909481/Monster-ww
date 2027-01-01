"""Tests for the opt-in PEB scrubbing / module-unlinking layer.

These cover the pure helpers, the option lookup and the apply() wiring; the
actual PEB mutation is platform-specific and exercised only through mocks.
"""

import ctypes
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

from src import peb_stealth
from src import peb_stealth_native as native


class TestHelpers(unittest.TestCase):
    def test_has_marker(self):
        self.assertTrue(peb_stealth._has_marker(r'D:\Program Files\AppRuntime\python\pythonw.exe'))
        self.assertTrue(peb_stealth._has_marker('x app-instance-123 pid'))
        self.assertFalse(peb_stealth._has_marker(r'C:\Windows\System32\notepad.exe'))

    def test_neutral_command_line_drops_original_args(self):
        # The executable path itself stays (it has to remain runnable-looking);
        # what gets replaced is the script/argument tail.
        line = peb_stealth._neutral_command_line(r'D:\Program Files\AppRuntime\python\pythonw.exe')
        self.assertIn('pythonw.exe', line)
        self.assertIn('entry-', line)
        self.assertNotIn('main.py', line)

    def test_neutral_name_format(self):
        name = peb_stealth._neutral_name('worker')
        self.assertTrue(name.startswith('worker-'))
        self.assertEqual(len(name), len('worker-') + 4)

    def test_filter_environment_drops_python_and_app_paths(self):
        app_dir = r'D:\Program Files\AppRuntime\working'
        entries = [
            (0, 'PYTHONPATH', r'D:\somewhere\Lib'),
            (20, 'PATH', r'C:\Windows\System32;D:\Program Files\AppRuntime\python;C:\Tools'),
            (100, 'APP_CONFIG_DIR', r'C:\Users\x\AppData\Roaming\AppRuntime\configs'),
            (160, 'USERPROFILE', r'C:\Users\x'),
            (200, 'TEMP', app_dir + r'\tmp'),
            (240, 'SystemRoot', r'C:\Windows'),
        ]
        kept, dropped = peb_stealth._filter_environment(entries, app_dir)
        names = [name for _o, name, _v in kept]
        self.assertNotIn('PYTHONPATH', names)
        self.assertNotIn('APP_CONFIG_DIR', names)
        self.assertNotIn('TEMP', names)
        self.assertIn('USERPROFILE', names)
        self.assertIn('SystemRoot', names)
        path_value = dict((n, v) for _o, n, v in kept)['PATH']
        self.assertEqual(path_value, r'C:\Windows\System32;C:\Tools')
        self.assertEqual(dropped, 4)

    def test_filter_environment_clean_block_unchanged(self):
        entries = [(0, 'SystemRoot', r'C:\Windows'), (40, 'PATH', r'C:\Windows\System32')]
        kept, dropped = peb_stealth._filter_environment(entries, r'D:\AppRuntime')
        self.assertEqual(kept, entries)
        self.assertEqual(dropped, 0)


class TestOptionLookup(unittest.TestCase):
    def setUp(self):
        peb_stealth._reset_option_cache()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._old = os.environ.get('APP_CONFIG_DIR')

    def tearDown(self):
        if self._old is None:
            os.environ.pop('APP_CONFIG_DIR', None)
        else:
            os.environ['APP_CONFIG_DIR'] = self._old
        peb_stealth._reset_option_cache()

    def _write(self, payload):
        path = os.path.join(self._tmp.name, 'Basic Options.json')
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write(payload)
        os.environ['APP_CONFIG_DIR'] = self._tmp.name

    def test_default_off(self):
        os.environ['APP_CONFIG_DIR'] = self._tmp.name
        self.assertFalse(peb_stealth._read_option())

    def test_option_on(self):
        self._write(json.dumps({peb_stealth.OPTION_KEY: True}))
        self.assertTrue(peb_stealth._read_option())

    def test_option_off(self):
        self._write(json.dumps({peb_stealth.OPTION_KEY: False}))
        self.assertFalse(peb_stealth._read_option())

    def test_malformed_json_means_off(self):
        self._write('{not json')
        self.assertFalse(peb_stealth._read_option())


class TestApply(unittest.TestCase):
    def setUp(self):
        peb_stealth._reset_option_cache()

    def tearDown(self):
        peb_stealth._reset_option_cache()

    def test_apply_does_nothing_when_off(self):
        with patch.object(peb_stealth, '_read_option', return_value=False), \
                patch.object(native, 'command_line', side_effect=AssertionError('must not run')):
            result = peb_stealth.apply()
        self.assertFalse(result['enabled'])
        self.assertEqual(result['steps'], [])

    def test_apply_runs_all_steps_when_on(self):
        entries = [(0, 'PYTHONPATH', r'D:\AppRuntime\Lib')]
        captured = {}

        def fake_set_command_line(text):
            captured['cmdline'] = text
            return True

        def fake_rebuild(kept):
            captured['kept'] = kept
            return True

        orig_init = threading.Thread.__init__
        try:
            with patch.object(peb_stealth, '_read_option', return_value=True), \
                    patch.object(native, 'command_line', return_value=r'"D:\AppRuntime\python.exe" main.py'), \
                    patch.object(native, 'set_command_line', side_effect=fake_set_command_line), \
                    patch.object(native, 'environment_entries', return_value=entries), \
                    patch.object(native, 'rebuild_environment', side_effect=fake_rebuild), \
                    patch.object(native, 'current_directory', return_value=r'D:\AppRuntime\working'), \
                    patch.object(native, 'unlink_module', return_value=True):
                result = peb_stealth.apply()
        finally:
            threading.Thread.__init__ = orig_init

        self.assertTrue(result['enabled'])
        steps = result['steps']
        self.assertIn('cmdline:rewritten', steps)
        self.assertTrue(steps[1].startswith('env:'))
        self.assertEqual(steps[1], 'env:rebuilt')
        self.assertEqual(steps[2], 'cwd:marked')
        self.assertEqual(steps[3], 'modules:python312.dll,python3.dll')
        self.assertEqual(steps[4], 'threads:patched')
        self.assertIn('entry-', captured['cmdline'])
        self.assertEqual(captured['kept'], [])

    def test_scrub_command_line_clean_when_no_marker(self):
        with patch.object(native, 'command_line', return_value='notepad.exe'), \
                patch.object(native, 'set_command_line', side_effect=AssertionError('must not write')):
            self.assertEqual(peb_stealth._scrub_command_line(), 'clean')

    def test_scrub_command_line_empty(self):
        with patch.object(native, 'command_line', return_value=''):
            self.assertEqual(peb_stealth._scrub_command_line(), 'empty')

    def test_scrub_thread_names_idempotent(self):
        orig_init = threading.Thread.__init__
        try:
            first = peb_stealth._scrub_thread_names()
            second = peb_stealth._scrub_thread_names()
            self.assertEqual(first, 'patched')
            self.assertEqual(second, 'already')
            thread = threading.Thread(target=lambda: None)
            self.assertTrue(thread.name.startswith('worker-'))
        finally:
            threading.Thread.__init__ = orig_init


class TestNativePure(unittest.TestCase):
    def test_ssn_from_prologue(self):
        data = b'\x4c\x8b\xd1\xb8\x19\x00\x00\x00'
        self.assertEqual(native._ssn_from_prologue(data), 0x19)
        self.assertEqual(native._ssn_from_prologue(b'\x90\x90\x90\x90\x90\x90\x90\x90'), 0)
        self.assertEqual(native._ssn_from_prologue(b''), 0)

    def test_write_unicode_fits_and_truncates(self):
        buf = ctypes.create_unicode_buffer(32)
        value = native.UNICODE_STRING(0, 16, ctypes.cast(buf, ctypes.c_void_p))
        self.assertTrue(native._write_unicode(value, 'abcd'))
        self.assertEqual(value.Length, 8)
        self.assertEqual(buf.value, 'abcd')
        # Does not grow past MaximumLength; ends on a code-unit boundary.
        self.assertTrue(native._write_unicode(value, 'x' * 100))
        self.assertLessEqual(value.Length, 16)
        self.assertEqual(value.Length % 2, 0)

    def test_write_unicode_empty_buffer(self):
        value = native.UNICODE_STRING(0, 0, None)
        self.assertFalse(native._write_unicode(value, 'abc'))


if __name__ == '__main__':
    unittest.main()
