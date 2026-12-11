"""Unit tests for in-game Resonator roster scanner and ScanRosterTask."""

import types
import unittest
from unittest import mock

import numpy as np

import config
from src.endgame.roster import RosterBook
from src.endgame.roster_scan import (
    CHAIN_NODE_RATIOS,
    count_lit_chain_nodes,
    merge_scanned_roster,
    parse_chain_count,
    parse_resonator_name,
)
from src.task.ScanRosterTask import ScanRosterTask


class RosterScanHelpersTest(unittest.TestCase):
    def test_parse_resonator_name_ignores_ui_labels(self):
        boxes = [
            types.SimpleNamespace(name='共鸣者'),
            types.SimpleNamespace(name='Lv.90'),
            types.SimpleNamespace(name='守岸人'),
        ]
        self.assertEqual(parse_resonator_name(boxes), 'ShoreKeeper')
        self.assertEqual(parse_resonator_name([types.SimpleNamespace(name='漂泊者·衍射')]), 'Rover')

    def test_parse_chain_count(self):
        self.assertEqual(parse_chain_count([types.SimpleNamespace(name='共鸣链 3/6')]), 3)
        self.assertEqual(parse_chain_count([types.SimpleNamespace(name='2链')]), 2)
        self.assertEqual(parse_chain_count(['已激活', '已激活', '未激活']), 2)
        self.assertIsNone(parse_chain_count(['属性', '武器']))

    def test_count_lit_chain_nodes_on_synthetic_frame(self):
        frame = np.zeros((1440, 2560, 3), dtype=np.uint8)
        self.assertEqual(count_lit_chain_nodes(frame), 0)
        # Light up 3 nodes in bright amber/cyan BGR
        for rx, ry in CHAIN_NODE_RATIOS[:3]:
            cx, cy = int(rx * 2560), int(ry * 1440)
            frame[cy - 15:cy + 15, cx - 15:cx + 15] = (60, 210, 250)
        self.assertEqual(count_lit_chain_nodes(frame), 3)

    def test_merge_scanned_roster_preserves_chain_when_none(self):
        existing = RosterBook(chains={'Jinhsi': 4, 'Hsin': 1}, members={'Jinhsi'})
        updated = merge_scanned_roster(existing, {'Jinhsi': None, 'ShoreKeeper': 2}, replace_owned=True)
        self.assertEqual(updated.members, {'Jinhsi', 'ShoreKeeper'})
        self.assertEqual(updated.chains['Jinhsi'], 4)
        self.assertEqual(updated.chains['ShoreKeeper'], 2)


class ScanRosterTaskRegistrationTest(unittest.TestCase):
    def test_registered_in_config_and_periodic_group(self):
        onetime = [tuple(item) for item in config.config['onetime_tasks']]
        self.assertIn(('src.task.ScanRosterTask', 'ScanRosterTask'), onetime)
        task = ScanRosterTask(executor=mock.Mock(), app=mock.Mock())
        self.assertEqual(task.group_name, '周期活动')
        self.assertTrue(getattr(task, 'visible', True))


if __name__ == '__main__':
    unittest.main()
