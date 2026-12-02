"""副本按次数刷取时，恢复重进不能把已刷次数清零。

日志里出现「次数 3」实际跑出 6 次：领奖后重新挑战失败（找不到 F）或领奖
识别失败会退出重进，而 runs 当时是 farm_in_domain 的局部变量，重进后归零，
每段都从头按双倍领奖。这里用受控 mock 固定该回归。
"""

import unittest
from unittest.mock import Mock

from Mon.task.exceptions import CannotFindException
from src.task.DomainTask import DomainTask


def make_task():
    task = DomainTask.__new__(DomainTask)
    task.tr = lambda message, **kwargs: message
    task.stamina_once = 40
    task.teleport_timeout = 5
    task.info_incr = Mock()
    task.report_stamina_used = Mock()
    task.log_info = Mock()
    task.log_warning = Mock()
    task.log_error = Mock()
    task.sleep = Mock()
    task.make_sure_in_world = Mock()
    task.pick_f = Mock()
    task.combat_once = Mock()
    task.walk_to_treasure = Mock()
    task.rechallenge = Mock()
    task.wait_feature = Mock(return_value=None)
    task.click = Mock()
    task.wait_click_feature = Mock()
    task.wait_in_team_and_world = Mock()
    task._domain_runs_done = 0
    return task


class TestDomainRunCount(unittest.TestCase):

    def test_runs_survive_recovery_reentry(self):
        """3 次配置：首轮双倍记 2 次，重进后强制单倍补齐第 3 次。"""
        task = make_task()
        stamina_calls = []

        def fake_use_stamina(once, must_use, force_single):
            stamina_calls.append(force_single)
            return True, once if force_single else once * 2

        task.use_stamina = fake_use_stamina
        # 第一次循环正常，重新挑战后找不到 F → 退出重进；第二段正常领奖。
        task.walk_until_f = Mock(side_effect=[None, CannotFindException('no f'), None])

        finished, _ = task.farm_in_domain(must_use=0, max_runs=3)
        self.assertFalse(finished, '找不到 F 应触发可恢复退出')
        self.assertEqual(2, task._domain_runs_done, '恢复前已领次数必须保留')

        finished, _ = task.farm_in_domain(must_use=0, max_runs=3)
        self.assertTrue(finished, '补齐 3 次后应正常结束')
        self.assertEqual([False, True], stamina_calls,
                         '重进后只剩 1 次，必须用单倍领取收尾')
        self.assertEqual(3, task._domain_runs_done)

    def test_new_session_resets_run_count(self):
        """外层恢复循环每轮开始时清零，避免上一轮次数泄漏到下一次任务。"""
        task = make_task()
        task._domain_runs_done = 99
        task.open_F2_book_and_get_stamina = lambda: (240, 0, 240)
        task.farm_in_domain = Mock(return_value=(True, 0))
        task.teleport_into_domain = Mock()

        task.farm_domain_with_recovery_loop(0, lambda: None, max_runs=3)

        self.assertEqual(0, task._domain_runs_done)
        task.farm_in_domain.assert_called_once_with(must_use=0, max_runs=3)


if __name__ == '__main__':
    unittest.main()
