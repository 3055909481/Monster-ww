"""领取活跃度奖励前，用声骸箱补齐活跃度的守卫。

本地与离线发布环境未必装有 cv2/PySide6，无法 import 真实 DailyTask，
因此用源码守卫锁定关键调用链：开关关闭保持原领取行为；开关开启时先领取
已完成任务的任务活跃度、再读取数值、不足阈值用一个声骸箱、之后再领取
声骸任务活跃度并重新判断、异常降级仍执行领取；流水线按步骤参数传入开关。
CI 完整环境里这些方法由其他任务测试覆盖运行时行为。
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAILY = (ROOT / 'src' / 'task' / 'DailyTask.py').read_text(encoding='utf-8')
ROUTINE = (ROOT / 'src' / 'task' / 'RoutineTask.py').read_text(encoding='utf-8')
PLANS = (ROOT / 'src' / 'task' / 'routine' / 'RoutinePlans.py').read_text(encoding='utf-8')


def _method_source(text, name):
    match = re.search(rf'\n    def {name}\(', text)
    if match is None:
        raise AssertionError(f'找不到方法 {name}')
    start = match.start()
    following = re.search(r'\n    def ', text[match.end():])
    end = match.end() + following.start() if following else len(text)
    return text[start:end]


class TestDailyEchoBoxTopup(unittest.TestCase):
    def setUp(self):
        self.body = _method_source(DAILY, 'claim_daily_with_echo_box_topup')

    def test_switch_off_short_circuits_to_plain_claim(self):
        self.assertIn('if not use_echo_box:', self.body)
        close = self.body.index('if not use_echo_box:')
        claim = self.body.index('self.claim_daily()', close)
        box = self.body.find('use_one_echo_box', close)
        self.assertTrue(0 < claim < (box if box >= 0 else len(self.body)))

    def test_claims_activity_points_before_first_check(self):
        # 活跃度任务完成后需要在面板点「领取」才到账，判断必须在这之后。
        self.assertIn('self.claim_activity_points()', self.body)
        first_claim = self.body.index('self.claim_activity_points()')
        first_read = self.body.index('_wait_for_daily_points()')
        self.assertLess(first_claim, first_read)

    def test_claims_activity_points_again_after_box_then_rechecks(self):
        box = self.body.index('self.use_one_echo_box()')
        second_claim = self.body.index('self.claim_activity_points()', box)
        second_read = self.body.index('_wait_for_daily_points()', second_claim)
        self.assertLess(box, second_claim)
        self.assertLess(second_claim, second_read)
        self.assertIn('points >= 100', self.body[second_read:])

    def test_reads_activity_then_uses_one_box_below_threshold(self):
        self.assertIn('_wait_for_daily_points()', self.body)
        self.assertIn('points < 100', self.body)
        self.assertIn('self.use_one_echo_box()', self.body)

    def test_activity_point_helper_reuses_daily_claim_click(self):
        helper = _method_source(DAILY, 'claim_activity_points')
        row1 = _method_source(DAILY, '_row1_is_proceed')
        self.assertIn("self.openF2Book('gray_book_quest')", helper)
        self.assertIn('self._row1_is_proceed()', helper)
        self.assertIn("find_one('boss_proceed'", row1)
        self.assertIn('self.click(0.885, 0.250, after_sleep=2)', helper)

    def test_topup_requires_180_stamina_task_completed_behavior(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from src.task.DailyTask import DailyTask

        def make_task(points, progress_pages, proceed_ocr=()):
            task = DailyTask.__new__(DailyTask)
            task.tr = str
            task.log_info = Mock()
            task.log_error = Mock()
            task.screenshot = Mock()
            task._echo_box_step = Mock()
            task.openF2Book = Mock()
            task.click = Mock()
            task.ensure_main = Mock()
            task.find_one = Mock(return_value=None)
            task.use_one_echo_box = Mock(return_value=True)
            task.claim_daily = Mock()
            task._wait_for_daily_points = Mock(return_value=points)
            page_iter = iter(progress_pages)

            def fake_ocr(*args, **kwargs):
                # Row 1 button OCR
                if len(args) >= 4 and args[0] == 0.803:
                    return list(proceed_ocr)
                try:
                    return [SimpleNamespace(name=v) for v in next(page_iter)]
                except StopIteration:
                    return []

            task.ocr = fake_ocr
            return task

        # 1) 80/100 points but stamina quest at 120/180 -> must NOT use echo box
        unfinished = make_task(80, [['120/180']], proceed_ocr=[SimpleNamespace(name='前往')])
        self.assertFalse(unfinished.claim_daily_with_echo_box_topup(use_echo_box=True))
        unfinished.use_one_echo_box.assert_not_called()
        unfinished.claim_daily.assert_called_once()

        # 2) <60 points -> impossible for 180 task (+60) to be claimed -> skip without scrolling
        below_60 = make_task(40, [], proceed_ocr=[SimpleNamespace(name='前往')])
        self.assertFalse(below_60.claim_daily_with_echo_box_topup(use_echo_box=True))
        below_60.use_one_echo_box.assert_not_called()
        below_60.claim_daily.assert_called_once()

        # 3) 80/100 points and 180/180 found after scrolling -> use echo box
        completed = make_task(80, [[], ['180/180']], proceed_ocr=[SimpleNamespace(name='前往')])
        self.assertTrue(completed.claim_daily_with_echo_box_topup(use_echo_box=True))
        completed.use_one_echo_box.assert_called_once()
        completed.claim_daily.assert_called_once()

        # 4) Standalone DailyTask complete_daily_with_echo_box respects 180 gate too
        standalone_unfinished = make_task(80, [['120/180']])
        self.assertFalse(standalone_unfinished.complete_daily_with_echo_box())
        standalone_unfinished.use_one_echo_box.assert_not_called()

        standalone_done = make_task(80, [['180/180']])
        self.assertTrue(standalone_done.complete_daily_with_echo_box())
        standalone_done.use_one_echo_box.assert_called_once()
        standalone_done.claim_daily.assert_called_once()

    def test_claim_runs_even_when_topup_fails(self):
        # 异常降级分支之后必须仍调用一次领取，不能因开箱失败漏领奖励。
        self.assertIn('except TaskDisabledException:', self.body)
        self.assertIn('except Exception as error:', self.body)
        last_claim = self.body.rfind('self.claim_daily()')
        last_box = self.body.rfind('use_one_echo_box')
        self.assertGreater(last_claim, last_box)

    def test_task_disabled_rethrows_without_claim(self):
        disabled = self.body.index('except TaskDisabledException:')
        rethrow = self.body.index('raise', disabled)
        claim = self.body.rfind('self.claim_daily()')
        self.assertLess(rethrow, claim)

    def test_full_points_claims_directly_without_reopen(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from src.task.DailyTask import DailyTask

        task = DailyTask.__new__(DailyTask)
        task.tr = str
        task.log_info = Mock()
        task.log_error = Mock()
        task.screenshot = Mock()
        task._echo_box_step = Mock()
        task.openF2Book = Mock()
        task.click = Mock()
        task.ensure_main = Mock()
        task.find_one = Mock(return_value=None)
        task.ocr = Mock(return_value=[SimpleNamespace(name='前往')])
        task.use_one_echo_box = Mock()
        task.claim_daily = Mock()
        task._wait_for_daily_points = Mock(return_value=100)

        self.assertFalse(task.claim_daily_with_echo_box_topup(use_echo_box=True))
        task.use_one_echo_box.assert_not_called()
        task.claim_daily.assert_called_once_with(already_open=True)

    def test_direct_claim_failure_falls_back_to_full_claim_retry(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from src.task.DailyTask import DailyTask

        task = DailyTask.__new__(DailyTask)
        task.tr = str
        task.log_info = Mock()
        task.log_error = Mock()
        task.screenshot = Mock()
        task._echo_box_step = Mock()
        task.openF2Book = Mock()
        task.click = Mock()
        task.ensure_main = Mock()
        task.find_one = Mock(return_value=None)
        task.ocr = Mock(return_value=[SimpleNamespace(name='前往')])
        task._wait_for_daily_points = Mock(return_value=100)
        calls = []

        def fake_claim(already_open=False):
            calls.append(already_open)
            if already_open:
                raise RuntimeError('direct claim failed')

        task.claim_daily = Mock(side_effect=fake_claim)
        task.claim_daily_with_echo_box_topup(use_echo_box=True)
        self.assertEqual(calls, [True, False])

    def test_echo_box_reaches_100_claims_directly(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from src.task.DailyTask import DailyTask

        task = DailyTask.__new__(DailyTask)
        task.tr = str
        task.log_info = Mock()
        task.log_error = Mock()
        task.screenshot = Mock()
        task._echo_box_step = Mock()
        task.openF2Book = Mock()
        task.click = Mock()
        task.ensure_main = Mock()
        task.find_one = Mock(return_value=None)
        task.use_one_echo_box = Mock(return_value=True)
        task.claim_daily = Mock()
        task._wait_for_daily_points = Mock(side_effect=[80, 100])

        def fake_ocr(*args, **kwargs):
            if len(args) >= 4 and args[0] == 0.803:
                return [SimpleNamespace(name='前往')]
            return [SimpleNamespace(name='180/180')]

        task.ocr = fake_ocr
        self.assertTrue(task.claim_daily_with_echo_box_topup(use_echo_box=True))
        task.claim_daily.assert_called_once_with(already_open=True)


class TestRoutineWiring(unittest.TestCase):
    def test_claim_daily_step_passes_switch_to_new_method(self):
        self.assertIn('claim_daily_with_echo_box_topup(', ROUTINE)
        self.assertIn('USE_ECHO_BOX_KEY', ROUTINE)
        routine_body = _method_source(ROUTINE, '_run_entry_impl')
        block = routine_body[routine_body.index("if entry_id == 'claim_daily':"):]
        block = block[:block.index("elif entry_id == 'battle_pass':")]
        self.assertIn('claim_daily_with_echo_box_topup(', block)
        self.assertIn('params.get(USE_ECHO_BOX_KEY', block)
        self.assertIn('daily.claim_mail()', block)

    def test_switch_key_defined_and_exported(self):
        self.assertIn("USE_ECHO_BOX_KEY = '活跃度不足时使用声骸箱'", PLANS)
        self.assertIn('USE_ECHO_BOX_KEY,', ROUTINE)


if __name__ == '__main__':
    unittest.main()
