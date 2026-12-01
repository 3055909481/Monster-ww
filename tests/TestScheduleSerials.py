"""Windows 计划任务序列号映射：纯逻辑测试，不依赖 COM / Qt。"""

import json
import tempfile
import unittest
from pathlib import Path

from src.schedule_serials import (
    SERIALS_NAME, SERIAL_TAG, allocate_serial, decode_original_name,
    encode_original_name, normalize_serial, serial_from_path,
)


class TestSerialHelpers(unittest.TestCase):
    def test_normalize_serial(self):
        self.assertEqual('T0001', normalize_serial('T1'))
        self.assertEqual('T0012', normalize_serial('t12'))
        self.assertEqual('', normalize_serial('日常任务'))
        self.assertEqual('', normalize_serial(''))

    def test_serial_from_path(self):
        self.assertEqual('T0007', serial_from_path(r'\Monster-ww\T0007'))
        self.assertEqual('', serial_from_path(r'\Monster-ww\MONSTER-WW 1_abcd1234'))

    def test_name_roundtrip_and_legacy_plain(self):
        for name in ('MONSTER-WW 1', '日常一条龙', '带"引号"与空格', ''):
            encoded = encode_original_name(name)
            self.assertTrue(encoded.startswith('b64:'))
            self.assertEqual(name, decode_original_name(encoded))
        # 旧版明文 JSON 仍可解析（升级前创建的任务）
        self.assertEqual('MONSTER-WW 1', decode_original_name('"MONSTER-WW 1"'))
        self.assertEqual('', decode_original_name('not json'))
        self.assertEqual('', decode_original_name('b64:!!!'))


class TestSerialAllocation(unittest.TestCase):
    def test_allocates_increasing_serials(self):
        with tempfile.TemporaryDirectory() as folder:
            first, _ = allocate_serial('任务A', folder)
            second, _ = allocate_serial('任务B', folder)
            self.assertEqual('T0001', first)
            self.assertEqual('T0002', second)

    def test_skips_taken_and_persists(self):
        with tempfile.TemporaryDirectory() as folder:
            serial, _ = allocate_serial('任务A', folder, taken=('T0001', 'T0002'))
            self.assertEqual('T0003', serial)
            data = json.loads((Path(folder) / SERIALS_NAME).read_text(encoding='utf-8'))
            self.assertEqual('任务A', data['serials']['T0003']['name'])

    def test_reload_continues_from_max(self):
        with tempfile.TemporaryDirectory() as folder:
            allocate_serial('任务A', folder)
            allocate_serial('任务B', folder)
            self.assertEqual('T0003', allocate_serial('任务C', folder)[0])

    def test_same_name_gets_new_serial(self):
        # replace_task 依赖新旧路径不同，同名重建必须分配新号
        with tempfile.TemporaryDirectory() as folder:
            first, _ = allocate_serial('任务A', folder)
            second, _ = allocate_serial('任务A', folder)
            self.assertNotEqual(first, second)


class TestSchedulePatchSourceGuards(unittest.TestCase):
    def test_serial_name_and_description_patched(self):
        source = (Path(__file__).resolve().parents[1]
                  / 'src' / 'schedule_patch.py').read_text(encoding='utf-8')
        self.assertIn('_patch_serialized_task_name()', source)
        self.assertIn('_patch_description()', source)
        self.assertIn('allocate_serial(', source)
        self.assertIn('encode_original_name(', source)
        self.assertIn('decode_original_name(', source)
        self.assertIn(r'\n{SERIAL_TAG}{serial}', source)


if __name__ == '__main__':
    unittest.main()
