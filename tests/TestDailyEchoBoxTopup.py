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
        self.assertIn("self.openF2Book('gray_book_quest')", helper)
        self.assertIn("find_one('boss_proceed'", helper)
        self.assertIn('self.click(0.885, 0.250, after_sleep=2)', helper)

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
