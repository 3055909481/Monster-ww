"""副本地区回退：模拟/凝素领域在所选地区找不到副本时换地区继续。

开关默认关闭，原有行为不变；开启后仅对「找不到副本」类异常回退，
全部找不到抛 DomainNotFoundException，由流水线标记为 skipped。
"""

import unittest
from unittest.mock import Mock

from config import basic_config_option
from src.task.DomainTask import (
    DOMAIN_FALLBACK_KEY, DomainNotFoundException, DomainTask,
)
from src.task.ForgeryTask import ForgeryTask
from src.task.SimulationTask import SimulationTask


def make_task(config=None):
    task = DomainTask.__new__(DomainTask)
    task.config = config if config is not None else {}
    task.log_info = Mock()
    task.log_warning = Mock()
    task.make_sure_in_world = Mock()
    task.tr = lambda message, **kwargs: message
    return task


class TestDomainRegionFallback(unittest.TestCase):

    def test_switch_defaults_off(self):
        self.assertFalse(basic_config_option.default_config[DOMAIN_FALLBACK_KEY])
        self.assertEqual('Tasks', basic_config_option.config_type[DOMAIN_FALLBACK_KEY]['group'])

    def test_switch_off_uses_only_primary_and_keeps_original_error(self):
        task = make_task({DOMAIN_FALLBACK_KEY: False})
        second = Mock()
        error = Exception("can't find boss_proceed")
        with self.assertRaises(Exception) as context:
            task.teleport_into_domain_with_fallback([
                ('main', Mock(side_effect=error)), ('other', second),
            ], 'Simulation')
        self.assertIs(error, context.exception)
        second.assert_not_called()
        task.make_sure_in_world.assert_not_called()

    def test_switch_on_tries_other_regions_for_not_found(self):
        task = make_task({DOMAIN_FALLBACK_KEY: True})
        not_found = Mock(side_effect=Exception('找不到前往挑战按钮'))
        success = Mock()
        name = task.teleport_into_domain_with_fallback([
            ('main', not_found), ('other', success),
        ], 'Simulation')
        self.assertEqual('other', name)
        success.assert_called_once_with()
        task.make_sure_in_world.assert_called_once_with()

    def test_switch_on_does_not_swallow_unrelated_errors(self):
        task = make_task({DOMAIN_FALLBACK_KEY: True})
        error = RuntimeError('combat failed')
        second = Mock()
        with self.assertRaises(RuntimeError) as context:
            task.teleport_into_domain_with_fallback([
                ('main', Mock(side_effect=error)), ('other', second),
            ], 'Simulation')
        self.assertIs(error, context.exception)
        second.assert_not_called()

    def test_all_regions_missing_raises_domain_not_found(self):
        task = make_task({DOMAIN_FALLBACK_KEY: True})
        with self.assertRaises(DomainNotFoundException) as context:
            task.teleport_into_domain_with_fallback([
                ('a', Mock(side_effect=Exception('can\'t find boss_proceed'))),
                ('b', Mock(side_effect=Exception('challenge: not in world after 120s'))),
            ], 'Forgery')
        self.assertIn('a:', str(context.exception))
        self.assertIn('b:', str(context.exception))

    def test_simulation_candidates_keep_material_and_primary_first(self):
        task = SimulationTask.__new__(SimulationTask)
        task.config = {DOMAIN_FALLBACK_KEY: True}
        task.log_info = Mock()
        task.log_warning = Mock()
        task.make_sure_in_world = Mock()
        task.tr = lambda message, **kwargs: message
        task.teleport_into_domain = Mock(side_effect=[
            Exception("can't find boss_proceed"), None,
        ])
        task.farm_domain_with_recovery_loop = Mock(
            side_effect=lambda must_use, teleport_once, **kwargs: teleport_once())
        task.farm_simulation(config={
            'Region Selection': '黎那汐塔', 'Material Selection': 'Resonator EXP',
        })
        calls = task.teleport_into_domain.call_args_list
        self.assertEqual(2, len(calls))
        self.assertEqual(('Resonator EXP', '黎那汐塔'), calls[0].args)
        self.assertNotEqual('黎那汐塔', calls[1].args[1])
        self.assertEqual('Resonator EXP', calls[1].args[0])

    def test_forgery_candidates_keep_weapon_and_primary_serial(self):
        task = ForgeryTask.__new__(ForgeryTask)
        task.config = {DOMAIN_FALLBACK_KEY: True}
        task.stamina_once = 40
        task.structure = [5, 5, 5, 5]
        task.total_number = 20
        task.log_info = Mock()
        task.log_warning = Mock()
        task.make_sure_in_world = Mock()
        task.tr = lambda message, **kwargs: message
        task.teleport_into_domain = Mock(side_effect=[
            Exception("can't find boss_proceed"), None,
        ])
        task.farm_domain_with_recovery_loop = Mock(
            side_effect=lambda must_use, teleport_once, **kwargs: teleport_once())
        task.farm_forgery(config={'Which Forgery Challenge to Farm': 7})
        calls = task.teleport_into_domain.call_args_list
        self.assertEqual(2, len(calls))
        self.assertEqual(7, calls[0].args[0])
        self.assertNotEqual(7, calls[1].args[0])


if __name__ == '__main__':
    unittest.main()
