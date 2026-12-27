"""Guard against treating unreadable stamina (-1) as stamina exhausted."""

import unittest
from unittest.mock import Mock

from src.task.DomainTask import DomainTask
from src.task.TacetTask import TacetTask


class TestTacetStaminaReadGuard(unittest.TestCase):
    def _make_tacet(self, stamina_seq):
        task = TacetTask.__new__(TacetTask)
        task.config = {}
        task.stamina_once = 60
        task.sleep = Mock()
        task.openF2Book = Mock()
        task.click_relative = Mock()
        task.ensure_main = Mock()
        task.get_stamina = Mock(side_effect=stamina_seq)
        task.info_incr = Mock()
        task.log_warning = Mock()
        task.not_enough_stamina = Mock(return_value=None)
        task._can_afford_with_backup = lambda cur, bak, cost: (cur + bak) >= cost
        return task

    def test_unreadable_stamina_raises_instead_of_not_enough(self):
        task = self._make_tacet([(-1, -1, -1), (-1, -1, -1), (-1, -1, -1)])
        with self.assertRaises(RuntimeError):
            task.farm_tacet(config={})
        task.not_enough_stamina.assert_not_called()
        task.log_warning.assert_called_once()
        self.assertEqual(task.get_stamina.call_count, 3)

    def test_transient_unreadable_stamina_recovers_and_enters(self):
        class _StopAfterEnter(Exception):
            pass

        task = self._make_tacet([(-1, -1, -1), (120, 0, 120)])
        task.open_boss_book = Mock()
        task.teleport_to_tacet = Mock(side_effect=_StopAfterEnter)
        with self.assertRaises(_StopAfterEnter):
            task.farm_tacet(config={})
        task.not_enough_stamina.assert_not_called()
        task.click_relative.assert_called_once()
        task.teleport_to_tacet.assert_called_once()

    def test_normal_low_stamina_still_calls_not_enough(self):
        task = self._make_tacet([(40, 0, 40)])
        task.farm_tacet(config={})
        task.not_enough_stamina.assert_called_once()
        task.log_warning.assert_not_called()


class TestDomainStaminaReadGuard(unittest.TestCase):
    def _make_domain(self, stamina_seq):
        task = DomainTask.__new__(DomainTask)
        task.stamina_once = 40
        task.sleep = Mock()
        task.click_relative = Mock()
        task.ensure_main = Mock()
        task.back = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.tr = lambda s: s
        seq = iter(stamina_seq)
        task.open_F2_book_and_get_stamina = Mock(side_effect=lambda: next(seq))
        task.get_stamina = Mock(side_effect=lambda: next(seq))
        task._can_afford_with_backup = lambda cur, bak, cost: (cur + bak) >= cost
        return task

    def test_domain_unreadable_stamina_raises(self):
        task = self._make_domain([(-1, -1, -1), (-1, -1, -1), (-1, -1, -1)])
        teleport = Mock()
        with self.assertRaises(RuntimeError):
            task.farm_domain_with_recovery_loop(0, teleport)
        teleport.assert_not_called()
        task.log_warning.assert_called_once()

    def test_domain_transient_unreadable_stamina_recovers(self):
        class _StopAfterTeleport(Exception):
            pass

        task = self._make_domain([(-1, -1, -1), (80, 0, 80)])
        teleport = Mock(side_effect=_StopAfterTeleport)
        with self.assertRaises(_StopAfterTeleport):
            task.farm_domain_with_recovery_loop(0, teleport)
        teleport.assert_called_once()

    def test_domain_normal_low_stamina_returns_cleanly(self):
        task = self._make_domain([(20, 0, 20)])
        teleport = Mock()
        task.farm_domain_with_recovery_loop(0, teleport)
        teleport.assert_not_called()
        task.back.assert_called_once()
        task.log_warning.assert_not_called()


if __name__ == '__main__':
    unittest.main()
