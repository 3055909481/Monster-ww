"""Tests for immediate combat exit when the game window disconnects/crashes."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from src.char.BaseChar import BaseChar
from src.combat.CombatCheck import CombatCheck


class _GameDisconnectedError(RuntimeError):
    pass


class TestCombatDisconnect(unittest.TestCase):
    def _make_checker(self, exists=False, width=1280, height=720):
        checker = CombatCheck.__new__(CombatCheck)
        checker.is_browser_safe = Mock(return_value=False)
        checker._in_combat = True
        checker.in_liberation = False
        checker.should_start_combat_by_key = Mock(return_value=False)
        checker.reset_to_false = Mock(return_value=False)
        checker.get_box_by_name = Mock(side_effect=AssertionError('should not query feature box when disconnected'))
        hwnd = SimpleNamespace(exists=exists)
        checker._executor = SimpleNamespace(
            device_manager=SimpleNamespace(
                hwnd_window=hwnd,
                capture_method=SimpleNamespace(hwnd_window=hwnd),
            )
        )
        checker._test_width = width
        checker._test_height = height
        return checker

    def test_do_check_in_combat_exits_immediately_when_window_disconnected(self):
        checker = self._make_checker(exists=False)
        result = checker.do_check_in_combat(target=False)
        self.assertFalse(result)
        checker.reset_to_false.assert_called_once_with(reason='game window disconnected')
        checker.get_box_by_name.assert_not_called()

    def test_has_target_returns_false_when_window_disconnected_or_zero_size(self):
        checker = self._make_checker(exists=False)
        self.assertFalse(checker.has_target())
        checker.get_box_by_name.assert_not_called()

        checker_zero = self._make_checker(exists=True, width=0, height=0)
        with unittest.mock.patch.object(CombatCheck, 'width', new_callable=unittest.mock.PropertyMock, return_value=0):
            with unittest.mock.patch.object(CombatCheck, 'height', new_callable=unittest.mock.PropertyMock, return_value=0):
                self.assertFalse(checker_zero.has_target())
        checker_zero.get_box_by_name.assert_not_called()

    def test_click_liberation_raises_not_in_combat_immediately_when_disconnected(self):
        char = BaseChar.__new__(BaseChar)
        char.logger = Mock()
        char.task = SimpleNamespace(
            use_liberation=True,
            in_liberation=True,
            in_team=Mock(return_value=(False, 0, 0)),
            _is_game_window_disconnected=Mock(return_value=True),
            raise_not_in_combat=Mock(side_effect=_GameDisconnectedError('disconnected')),
            next_frame=Mock(),
        )
        char.click = Mock()
        char.available = Mock(return_value=True)
        char.can_use_liberation = Mock(return_value=True)
        char.should_click_liberation = Mock(return_value=True)
        char._record_liberation_failure = Mock()
        char.add_freeze_duration = Mock()
        char.record_liberation_use = Mock()
        char._reset_liberation_fail_streak = Mock()
        char.liberation_available = Mock(return_value=True)
        char.is_liberation_ready = Mock(return_value=True)
        char.get_switch_priority = Mock(return_value=0)
        char.task.wait_until = Mock(return_value=True)
        char.task.send_key = Mock()
        char.task.find_one = Mock(return_value=None)
        char.task.box_of_screen = Mock()
        char.task.sleep = Mock()
        char.task.log_debug = Mock()
        char.task.config = {}

        with self.assertRaises(_GameDisconnectedError):
            char.click_liberation(con_less_than=-1, send_click=False, wait_if_cd_ready=0)

        self.assertFalse(char.task.in_liberation)
        char.task.raise_not_in_combat.assert_called_once_with('game window disconnected during liberation')

    def test_image_capture_method_is_not_treated_as_disconnected(self):
        checker = self._make_checker(exists=False)
        checker._executor.device_manager.capture_method = SimpleNamespace()
        self.assertFalse(checker._is_game_window_disconnected())
