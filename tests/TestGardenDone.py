"""P4 周常完成判定：分数>=6000 才算完成，缺失不误判。"""
import time
import unittest
from unittest.mock import MagicMock

import numpy as np

from src.task.BaseWWTask import BaseWWTask
from src.task.GardenTask import GardenTask, _is_frame_changed


class FakeTask:
    pass


class TestIsGardenDone(unittest.TestCase):

    def done(self, *names):
        return GardenTask.is_garden_done(FakeTask(), names)

    def test_score_reaches_cap(self):
        self.assertTrue(self.done('本周积分 6000/6000'))
        self.assertTrue(self.done('积分 6200／6000'))

    def test_score_below_cap(self):
        self.assertFalse(self.done('本周积分 3000/6000'))
        self.assertFalse(self.done('积分 100/6000'))

    def test_missing_score_is_not_done(self):
        # 只有一个 6000（分数缺失）不能判定完成
        self.assertFalse(self.done('6000'))
        self.assertFalse(self.done('未知/6000'))

    def test_split_boxes_done(self):
        # OCR 把当前与上限拆成两个框
        self.assertTrue(self.done('6000', '6000'))

    def test_no_numbers(self):
        self.assertFalse(self.done(''))
        self.assertFalse(self.done('积分'))

    def test_settlement_cap_reached_text(self):
        # 实机满上限后结算页不再显示 6000/6000，而是显示“本周游历值 已达到上限”
        self.assertTrue(self.done(
            '总天数', '21', '累计达到最高收益', '32676',
            '最大日收益', '翻316', '本周游历值', '已达到上限',
        ))
        self.assertTrue(self.done('本週遊歷值', '已達到上限'))
        self.assertTrue(self.done('Weekly Points', 'Limit Reached'))
        self.assertTrue(self.done('Reached weekly limit'))

    def test_settlement_highest_profit_not_false_positive(self):
        # “累计达到最高收益”在未满 6000 时也会出现，不能误判为已达上限
        self.assertFalse(self.done(
            '总天数', '26', '累计达到最高收益', '34884',
            '最大日收益', '477', '本周游历值', '1600/6000',
        ))
        self.assertFalse(self.done(
            '总天数', '31', '累计达到最高收益', '38037',
            '最大日收益', '702', '本周游历值', '4800/6000',
        ))

    def progress_done(self, *names):
        return GardenTask.is_weekly_garden_progress_done(GardenTask.__new__(GardenTask), names)

    def test_entry_page_progress(self):
        self.assertFalse(self.progress_done('0', '游历值'))
        self.assertFalse(self.progress_done('2800', '游历值'))
        self.assertTrue(self.progress_done('6000', '游历值'))
        self.assertTrue(self.progress_done('6000'))
        self.assertTrue(self.progress_done('已达到上限'))
        self.assertFalse(self.progress_done('未知/6000'))
        self.assertFalse(self.progress_done('3000/6000'))
        self.assertTrue(self.progress_done('6000/6000'))
        self.assertFalse(self.progress_done(''))
        self.assertFalse(self.progress_done('游历值'))


class TestGardenExitAndTimeout(unittest.TestCase):

    def _make_base_stub(self, features=None):
        features = features or {}
        stub = BaseWWTask.__new__(BaseWWTask)
        stub.login_screen_visible = False
        stub.find_one = MagicMock(side_effect=lambda name, **kwargs: features.get(name))
        stub.click = MagicMock()
        stub.sleep = MagicMock()
        stub.back = MagicMock()
        stub.log_info = MagicMock()
        stub.log_debug = MagicMock()
        stub.tr = lambda s: s
        stub.in_team_and_world = MagicMock(return_value=False)
        stub.wait_login = MagicMock(return_value=False)
        stub.handle_monthly_card = MagicMock(return_value=False)
        stub.handle_cloud_disconnect = MagicMock(return_value=False)
        stub._handle_disconnect_popup = MagicMock(return_value=False)
        return stub

    def test_overall_timeout_allows_full_weekly_run(self):
        self.assertGreaterEqual(GardenTask.OVERALL_TIMEOUT_SECONDS, 4500)

    def test_exit_garden_pause_screen_clicks_settle_and_leave(self):
        confirm_box = object()
        stub = self._make_base_stub({
            'garden_unpause': object(),
            'confirm_btn_hcenter_vcenter': confirm_box,
        })
        self.assertTrue(stub._exit_garden_pause_screen())
        self.assertEqual(
            stub.click.call_args_list,
            [
                unittest.mock.call(*BaseWWTask._GARDEN_SETTLE_LEAVE_POS, after_sleep=1.5),
                unittest.mock.call(confirm_box, after_sleep=2),
            ],
        )

    def test_exit_garden_pause_screen_clicks_garden_back(self):
        back_box = object()
        stub = self._make_base_stub({'a_garden_back': back_box})
        self.assertTrue(stub._exit_garden_pause_screen())
        stub.click.assert_called_once_with(back_box, after_sleep=1.5)

    def test_exit_garden_pause_screen_returns_false_when_absent(self):
        stub = self._make_base_stub({})
        self.assertFalse(stub._exit_garden_pause_screen())
        stub.click.assert_not_called()

    def test_is_main_exits_garden_pause_instead_of_esc_loop(self):
        stub = self._make_base_stub({'garden_unpause': object()})
        self.assertFalse(stub.is_main(esc=True))
        stub.click.assert_called_once_with(*BaseWWTask._GARDEN_SETTLE_LEAVE_POS, after_sleep=1.5)
        stub.back.assert_not_called()

    def test_try_exit_garden_on_abort_settles_checks_and_claims(self):
        for completed in (True, False):
            with self.subTest(completed=completed):
                stub = GardenTask.__new__(GardenTask)
                events = []
                back_box = object()
                pause_calls = [False, True]
                stub._exit_garden_pause_screen = MagicMock(
                    side_effect=lambda: (events.append('pause'), pause_calls.pop(0))[1]
                )
                stub.find_one = MagicMock(return_value=None)
                stub.back = MagicMock(side_effect=lambda after_sleep=0: events.append(('back', after_sleep)))
                stub.wait_feature = MagicMock(
                    side_effect=lambda name, time_out=0: back_box if name == 'a_garden_back' else True
                )
                stub.click = MagicMock(side_effect=lambda *args, **kwargs: events.append(('click', args, kwargs)))
                stub.wait_book = MagicMock(return_value=True)
                stub.is_weekly_garden_completed = MagicMock(return_value=completed)
                stub._record_profile_weekly_garden = MagicMock()

                result = stub._try_exit_garden_on_abort()

                self.assertEqual(result, completed)
                self.assertEqual(
                    events,
                    [
                        'pause',
                        ('back', 1.5),
                        'pause',
                        ('click', (back_box,), {'after_sleep': 1.5}),
                        ('back', 1),
                        ('click', (0.927, 0.893), {'after_sleep': 2}),
                        ('click', (0.927, 0.893), {'after_sleep': 1}),
                    ],
                )
                stub.wait_book.assert_called_once_with('gray_book_quest', time_out=15)
                stub.is_weekly_garden_completed.assert_called_once_with()
                if completed:
                    stub._record_profile_weekly_garden.assert_called_once_with(True)
                else:
                    stub._record_profile_weekly_garden.assert_not_called()

    def test_is_frame_changed(self):
        self.assertEqual(GardenTask.SCREEN_STAGNANT_TIMEOUT_SECONDS, 90)
        base = np.zeros((36, 64, 3), dtype=np.uint8)
        same = np.zeros((36, 64, 3), dtype=np.uint8)
        minor_noise = np.full((36, 64, 3), 5, dtype=np.uint8)
        localized_update = np.zeros((36, 64, 3), dtype=np.uint8)
        localized_update[10:16, 20:28, 0] = 30  # ~2% pixels changed, mean diff < 1.0
        other_shape = np.zeros((18, 32, 3), dtype=np.uint8)

        self.assertFalse(_is_frame_changed(base, same))
        self.assertFalse(_is_frame_changed(base, minor_noise))
        self.assertTrue(_is_frame_changed(base, localized_update))
        self.assertTrue(_is_frame_changed(None, base))
        self.assertTrue(_is_frame_changed(base, None))
        self.assertTrue(_is_frame_changed(base, other_shape))

    def _make_recovery_stub(self, abort_done=False, recheck_done=False):
        stub = GardenTask.__new__(GardenTask)
        stub.log_warning = MagicMock()
        stub._try_exit_garden_on_abort = MagicMock(return_value=abort_done)
        stub.ensure_main = MagicMock()
        stub.open_garden_weekly_page = MagicMock()
        stub.is_weekly_garden_completed = MagicMock(return_value=recheck_done)
        stub._record_profile_weekly_garden = MagicMock()
        stub.click = MagicMock()
        return stub

    def test_recover_from_stall_completed_on_abort(self):
        stub = self._make_recovery_stub(abort_done=True)
        outcome = stub._recover_from_stall('stalled', 0, time.monotonic() + 600)
        self.assertEqual(outcome, 'completed')
        stub.ensure_main.assert_called_once_with(time_out=60)
        stub.open_garden_weekly_page.assert_not_called()
        stub.click.assert_not_called()

    def test_recover_from_stall_resumes_when_below_6000(self):
        stub = self._make_recovery_stub(abort_done=False, recheck_done=False)
        outcome = stub._recover_from_stall('stalled', 0, time.monotonic() + 600)
        self.assertEqual(outcome, 'resumed')
        stub.ensure_main.assert_called_once_with(time_out=60)
        stub.open_garden_weekly_page.assert_called_once_with()
        stub.is_weekly_garden_completed.assert_called_once_with()
        stub.click.assert_called_once_with(0.246, 0.486, after_sleep=1)

    def test_recover_from_stall_completed_on_recheck(self):
        stub = self._make_recovery_stub(abort_done=False, recheck_done=True)
        outcome = stub._recover_from_stall('stalled', 0, time.monotonic() + 600)
        self.assertEqual(outcome, 'completed')
        stub.ensure_main.assert_called_once_with(time_out=60)
        stub.open_garden_weekly_page.assert_called_once_with()
        stub._record_profile_weekly_garden.assert_called_once_with(True)
        stub.click.assert_not_called()

    def test_recover_from_stall_exhausted_still_returns_to_open_world(self):
        stub = self._make_recovery_stub(abort_done=False)
        outcome = stub._recover_from_stall(
            'stalled', GardenTask.MAX_STALL_RECOVERIES, time.monotonic() + 600
        )
        self.assertEqual(outcome, 'exhausted')
        stub.ensure_main.assert_called_once_with(time_out=60)
        stub.open_garden_weekly_page.assert_not_called()
        stub.click.assert_not_called()


class TestGardenMaxSpeed(unittest.TestCase):

    def _make_speed_stub(self, find_side_effect=None, box=object(), box_error=False):
        stub = GardenTask.__new__(GardenTask)
        stub._max_speed_failed = False
        stub.find_one = MagicMock(side_effect=find_side_effect)
        if box_error:
            stub.get_box_by_name = MagicMock(side_effect=RuntimeError('missing box'))
        else:
            stub.get_box_by_name = MagicMock(return_value=box)
        stub.click = MagicMock()
        stub.log_info = MagicMock()
        stub.tr = lambda s: s
        return stub

    def test_already_max_speed_does_not_click(self):
        stub = self._make_speed_stub(find_side_effect=[object()])
        self.assertTrue(stub._ensure_garden_max_speed())
        stub.click.assert_not_called()
        self.assertFalse(stub._max_speed_failed)

    def test_clicks_until_max_speed_reached(self):
        box = object()
        stub = self._make_speed_stub(find_side_effect=[None, None, object()], box=box)
        self.assertTrue(stub._ensure_garden_max_speed())
        self.assertEqual(
            stub.click.call_args_list,
            [
                unittest.mock.call(box, after_sleep=0.4),
                unittest.mock.call(box, after_sleep=0.4),
            ],
        )
        self.assertFalse(stub._max_speed_failed)

    def test_caps_clicks_and_sets_failed_flag_when_unmatched(self):
        box = object()
        stub = self._make_speed_stub(find_side_effect=lambda *args, **kwargs: None, box=box)
        self.assertFalse(stub._ensure_garden_max_speed())
        self.assertEqual(stub.click.call_count, GardenTask.MAX_SPEED_CLICK_ATTEMPTS)
        self.assertTrue(stub._max_speed_failed)
        self.assertFalse(stub._ensure_garden_max_speed())
        self.assertEqual(stub.click.call_count, GardenTask.MAX_SPEED_CLICK_ATTEMPTS)

    def test_fallback_coordinates_when_box_missing(self):
        stub = self._make_speed_stub(find_side_effect=[None, object()], box_error=True)
        self.assertTrue(stub._ensure_garden_max_speed())
        stub.click.assert_called_once_with(1280 / 1920, 62 / 1080, after_sleep=0.4)

    def test_choose_first_blessing_clicks_blessing_slot_and_confirm(self):
        stub = GardenTask.__new__(GardenTask)
        stub.click = MagicMock()
        stub._choose_first_blessing()
        self.assertEqual(
            stub.click.call_args_list,
            [
                unittest.mock.call(965 / 1920, 860 / 1080, after_sleep=2),
                unittest.mock.call(700 / 1920, 666 / 1080, after_sleep=2),
                unittest.mock.call(1600 / 1920, 900 / 1080, after_sleep=2),
            ],
        )


if __name__ == '__main__':
    unittest.main()
