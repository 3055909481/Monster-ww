"""Tests for per-account current 3-char team recording & rotation recommendation."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget

from src.endgame.team_recommendation import (
    RECOMMENDED_SUFFIX,
    format_recommended_label,
    pick_recommended_axis_choice,
    pick_recommended_team_key,
    pick_recommended_workshop_entry,
    teams_match_exact,
)
from src.gui.CharacterCodeTab import WorkshopDialog
from src.gui.EndgameTab import RECOMMENDED_ROLE, VALUE_ROLE, AxisPicker, PickChoice
from src.task.account.AccountProfileStore import AccountProfileStore


def _ensure_app():
    return QApplication.instance() or QApplication([])


class AccountCurrentTeamStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = AccountProfileStore(Path(self.tmp.name))

    def test_record_and_get_default_and_named_accounts(self):
        self.assertEqual(self.store.get_current_team(''), [])
        self.store.record_current_team('', ['Aemeath', 'Linnai', 'Mornye'])
        self.store.record_current_team('1510531', ['Hiyuki', 'Lucilla', 'Suisui'])
        self.assertEqual(self.store.get_current_team(''), ['Aemeath', 'Linnai', 'Mornye'])
        self.assertEqual(self.store.get_current_team('1510531'), ['Hiyuki', 'Lucilla', 'Suisui'])
        self.assertEqual(self.store.get_current_team('9999999'), [])

    def test_rejects_incomplete_duplicate_or_placeholder(self):
        self.assertIsNone(self.store.record_current_team('acc', ['Aemeath', 'Linnai']))
        self.assertIsNone(self.store.record_current_team('acc', ['Aemeath', 'Aemeath', 'Mornye']))
        self.assertIsNone(self.store.record_current_team('acc', ['Aemeath', 'BaseChar', 'Mornye']))
        self.assertEqual(self.store.get_current_team('acc'), [])


class BaseCombatTaskRecordTeamTest(unittest.TestCase):
    def test_records_current_team_once_per_change(self):
        from src.task.BaseCombatTask import BaseCombatTask

        class _Aemeath:
            pass

        class _Linnai:
            pass

        class _Mornye:
            pass

        with tempfile.TemporaryDirectory() as tmp:
            task = object.__new__(BaseCombatTask)
            task.chars = [_Aemeath(), _Linnai(), _Mornye()]
            with mock.patch('src.endgame.paths.config_dir', return_value=Path(tmp)), \
                    mock.patch('src.endgame.accounts.resolve_task_account', return_value='1510531'):
                task._record_current_team_for_account()
                store = AccountProfileStore(Path(tmp))
                self.assertEqual(store.get_current_team('1510531'), ['_Aemeath', '_Linnai', '_Mornye'])
                # Calling again with same team does not fail
                task._record_current_team_for_account()

    def test_resolve_task_account_unpacks_feature_code_tuple(self):
        from src.endgame.accounts import resolve_task_account

        task = SimpleNamespace(_executor=object(), frame=None)
        with mock.patch('src.schedule_runtime.current_account', return_value=''), \
                mock.patch('src.task.account.FeatureCodeStore.resolve_account',
                           return_value=('1327523', '109506193')):
            self.assertEqual(resolve_task_account(task), '1327523')


class TeamRecommendationMatcherTest(unittest.TestCase):
    def test_format_recommended_label_no_duplicate(self):
        self.assertEqual(format_recommended_label('爱琳莫'), f'爱琳莫{RECOMMENDED_SUFFIX}')
        self.assertEqual(format_recommended_label(f'爱琳莫{RECOMMENDED_SUFFIX}'), f'爱琳莫{RECOMMENDED_SUFFIX}')

    def test_teams_match_exact_order_insensitive(self):
        self.assertTrue(teams_match_exact(['Mornye', 'Aemeath', 'Linnai'], ['Aemeath', 'Linnai', 'Mornye']))
        self.assertFalse(teams_match_exact(['Aemeath', 'Linnai'], ['Aemeath', 'Linnai', 'Mornye']))
        self.assertFalse(teams_match_exact(['Aemeath', 'Linnai', 'Verina'], ['Aemeath', 'Linnai', 'Mornye']))

    def test_pick_recommended_team_key_no_match_returns_none(self):
        teams = [('Aemeath', 'Linnai', 'Mornye'), ('Hiyuki', 'Lucilla', 'Suisui')]
        self.assertEqual(
            pick_recommended_team_key(['Mornye', 'Linnai', 'Aemeath'], teams),
            ('Aemeath', 'Linnai', 'Mornye'),
        )
        self.assertIsNone(pick_recommended_team_key(['Jinhsi', 'Zhezhi', 'Verina'], teams))

    def test_pick_recommended_workshop_entry_priority_and_no_match(self):
        entries = [
            {'filename': 'farm.zip', 'name': '4C 速刷', 'members': ['Aemeath', 'Linnai', 'Mornye'], 'version': '9.0'},
            {'filename': 'adv.zip', 'name': '椰果进阶轴', 'members': ['Aemeath', 'Linnai', 'Mornye'], 'version': '2.0'},
            {'filename': 'norm.zip', 'name': '常规轴', 'members': ['Aemeath', 'Linnai', 'Mornye'], 'version': '1.0'},
            {'filename': 'wheel.zip', 'name': '轮椅高容错', 'members': ['Aemeath', 'Linnai', 'Mornye'], 'version': '1.0'},
            {'filename': 'other.zip', 'name': '轮椅', 'members': ['Hiyuki', 'Lucilla', 'Suisui'], 'version': '3.0'},
        ]
        self.assertEqual(
            pick_recommended_workshop_entry(['Linnai', 'Mornye', 'Aemeath'], entries),
            'wheel.zip',
        )
        self.assertIsNone(pick_recommended_workshop_entry(['Jinhsi', 'Zhezhi', 'Verina'], entries))

    def test_pick_recommended_axis_choice_priority_and_no_match(self):
        team_a = ('Aemeath', 'Linnai', 'Mornye')
        choices = [
            SimpleNamespace(value='adv', team=team_a, kind='advanced', local=True),
            SimpleNamespace(value='norm', team=team_a, kind='normal', local=True),
            SimpleNamespace(value='wheel', team=team_a, kind='wheelchair', local=False),
            SimpleNamespace(value='other', team=('Hiyuki', 'Lucilla', 'Suisui'), kind='wheelchair', local=True),
        ]
        self.assertEqual(pick_recommended_axis_choice(['Mornye', 'Aemeath', 'Linnai'], choices), 'wheel')
        self.assertIsNone(pick_recommended_axis_choice(['Jinhsi', 'Zhezhi', 'Verina'], choices))


class RecommendationUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_app()

    def test_workshop_dialog_highlights_recommended_and_skips_when_unmatched(self):
        parent = QWidget()
        codes = [
            {
                'filename': 'adv.zip',
                'name': '椰果进阶',
                'author': 'A',
                'version': '1.0',
                'members': ['Aemeath', 'Linnai', 'Mornye'],
                'team': 'Aemeath, Linnai, Mornye',
                'description': '进阶',
            },
            {
                'filename': 'wheel.zip',
                'name': '轮椅轴',
                'author': 'B',
                'version': '1.0',
                'members': ['Aemeath', 'Linnai', 'Mornye'],
                'team': 'Aemeath, Linnai, Mornye',
                'description': '轮椅',
            },
        ]
        dlg = WorkshopDialog(codes, parent=parent, current_team=['Aemeath', 'Linnai', 'Mornye'])
        self.assertEqual(dlg.filtered_codes[0]['filename'], 'wheel.zip')
        self.assertTrue(dlg.table.item(0, 0).text().endswith(RECOMMENDED_SUFFIX))
        self.assertFalse(dlg.table.item(1, 0).text().endswith(RECOMMENDED_SUFFIX))
        dlg.deleteLater()

        dlg_none = WorkshopDialog(codes, parent=parent, current_team=['Jinhsi', 'Zhezhi', 'Verina'])
        self.assertIsNone(dlg_none.recommended_id)
        for row in range(dlg_none.table.rowCount()):
            self.assertFalse(dlg_none.table.item(row, 0).text().endswith(RECOMMENDED_SUFFIX))
        dlg_none.deleteLater()
        parent.deleteLater()

    def test_axis_picker_marks_recommended_without_altering_value_role(self):
        parent = QWidget()
        picker = AxisPicker(parent)
        team_a = ('Aemeath', 'Linnai', 'Mornye')
        units_a = frozenset((n, None) for n in team_a)
        choices = [
            PickChoice(
                value='id_adv', team=team_a, order=team_a, rover_form=None, kind='advanced',
                local=True, title='进阶轴', detail='detail', tag='进阶', tip='tip', search='进阶',
                units=units_a,
            ),
            PickChoice(
                value='id_wheel', team=team_a, order=team_a, rover_form=None, kind='wheelchair',
                local=True, title='轮椅轴', detail='detail', tag='轮椅', tip='tip', search='轮椅',
                units=units_a,
            ),
        ]
        picker.choices = choices
        picker.specials = []
        picker.recommended_value = 'id_wheel'
        picker._refill()
        self.assertEqual(picker.list.item(0).data(VALUE_ROLE), 'id_adv')
        self.assertFalse(bool(picker.list.item(0).data(RECOMMENDED_ROLE)))
        self.assertEqual(picker.list.item(1).data(VALUE_ROLE), 'id_wheel')
        self.assertTrue(bool(picker.list.item(1).data(RECOMMENDED_ROLE)))
        self.assertTrue(picker.list.item(1).text().endswith(RECOMMENDED_SUFFIX))

        picker.recommended_value = None
        picker._refill()
        for row in range(picker.list.count()):
            self.assertFalse(bool(picker.list.item(row).data(RECOMMENDED_ROLE)))
            self.assertFalse(picker.list.item(row).text().endswith(RECOMMENDED_SUFFIX))
        picker.deleteLater()
        parent.deleteLater()


if __name__ == '__main__':
    unittest.main()
