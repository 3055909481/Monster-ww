"""Tests for multi-code redemption parsing, history tracking, UI automation and flow wiring."""

import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from Mon import Box  # noqa: E402
from src.daily_report import DailyReportStore, ENTRY_META, step_label  # noqa: E402
from src.task.DailyTask import DailyTask  # noqa: E402
from src.task.routine.RedeemCodes import (  # noqa: E402
    REDEEM_CLAIM_MAIL_KEY, REDEEM_CODES_KEY, REDEEM_SKIP_KEY, REDEEM_TASK_NAME,
    RedeemHistoryStore, mask_redeem_code, parse_redeem_codes,
)


def _box(name, x=0.5, y=0.5, w=0.1, h=0.04):
    return Box(int(x * 1920), int(y * 1080), int(w * 1920), int(h * 1080), name=name)


class TestParseAndHistory(unittest.TestCase):

    def test_parse_redeem_codes_supports_multiple_delimiters_and_dedups(self):
        raw = ' WUTHERINGGIFT\nCODE_TWO, code3；CODE_TWO，\u200bFINAL99  \t\n'
        self.assertEqual(
            parse_redeem_codes(raw),
            ['WUTHERINGGIFT', 'CODE_TWO', 'code3', 'FINAL99'],
        )
        self.assertEqual(parse_redeem_codes(['A1, A2', 'A2\nB3']), ['A1', 'A2', 'B3'])
        self.assertEqual(parse_redeem_codes(''), [])

    def test_mask_redeem_code_hides_middle_chars(self):
        self.assertEqual(mask_redeem_code(''), '')
        self.assertEqual(mask_redeem_code('AB'), '***')
        self.assertEqual(mask_redeem_code('ABC12'), 'A***2')
        self.assertEqual(mask_redeem_code('WUTHERINGGIFT'), 'WUT***IFT')

    def test_history_store_isolates_accounts_and_skips_terminal_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = RedeemHistoryStore(tmp)
            store.record('CODE1', 'success', account='1317250')
            store.record('CODE2', 'used_or_invalid', account='1317250')

            pending_a, skipped_a = store.filter_pending(['CODE1', 'CODE2', 'CODE3'], account='1317250')
            self.assertEqual(pending_a, ['CODE3'])
            self.assertEqual(skipped_a, ['CODE1', 'CODE2'])

            # Separate account can still redeem CODE1 and CODE2.
            pending_b, skipped_b = store.filter_pending(['CODE1', 'CODE2', 'CODE3'], account='abc@outlook.com')
            self.assertEqual(pending_b, ['CODE1', 'CODE2', 'CODE3'])
            self.assertEqual(skipped_b, [])


class _FakeRedeemDailyTask:
    """Drives DailyTask.redeem_codes against a stateful fake screen."""

    def __init__(self, folder, outcomes, paste_works=True):
        self.folder = folder
        self.outcomes = outcomes
        self.paste_works = paste_works
        self.width = 1920
        self.height = 1080
        self.executor = SimpleNamespace(
            config_folder=folder,
            interaction=SimpleNamespace(),
        )
        self.screen = 'world'
        self.scrolled = 0
        self.dialog_open = False
        self.input_val = ''
        self.feedback_text = None
        self.clicked = []
        self.sent_keys = []
        self.mailed = 0
        self.reported = []
        self.logs = []
        self.clip_text = 'user_prev_clip'

    def _daily_report_context(self):
        return '1317250', '国服', self.folder

    def ensure_main(self, time_out=180):
        self.screen = 'world'
        self.dialog_open = False
        self.feedback_text = None

    def sleep(self, seconds):
        return None

    def scroll_relative(self, x, y, count):
        self.scrolled += 1

    def send_key(self, key, **kwargs):
        self.sent_keys.append(key)
        if key == 'esc' and self.screen == 'world':
            self.screen = 'terminal'
        elif self.dialog_open and len(str(key)) == 1 and str(key) != 'a':
            self.input_val += str(key)

    def send_key_down(self, key):
        pass

    def send_key_up(self, key):
        pass

    def input_text(self, text):
        self.input_val = text

    def wait_feature(self, name, **kwargs):
        return name == 'esc_setting' and self.screen == 'terminal'

    def find_one(self, name, **kwargs):
        if name == 'esc_setting' and self.screen == 'terminal':
            return _box('esc_setting', 0.918, 0.953)
        return None

    def find_boxes(self, boxes, match=None, **kwargs):
        matched = []
        for b in boxes or []:
            txt = str(getattr(b, 'name', '') or '')
            if isinstance(match, re.Pattern):
                if match.search(txt):
                    matched.append(b)
            elif isinstance(match, (list, tuple)):
                if any(m in txt for m in match):
                    matched.append(b)
        return matched

    def ocr(self, x1=0, y1=0, x2=1, y2=1, **kwargs):
        if self.screen == 'settings_sound':
            return [_box('声音', 0.1, 0.05)]
        if self.screen == 'settings_other':
            boxes = [_box('其他设置', 0.1, 0.05)]
            if self.feedback_text:
                boxes.append(_box(self.feedback_text, 0.5, 0.4))
                boxes.append(_box('确定', 0.5, 0.65))
                return boxes
            if self.dialog_open:
                boxes.extend([
                    _box('兑换码', 0.3, 0.32),
                    _box(self.input_val or '请输入兑换码', 0.45, 0.47),
                    _box('取消', 0.335, 0.627),
                    _box('确认', 0.656, 0.627),
                ])
                return boxes
            if self.scrolled >= 2:
                boxes.extend([
                    _box('兑换码', 0.15, 0.80),
                    _box('兑换', 0.735, 0.80),
                ])
            return boxes
        return []

    def click(self, target, y=None, **kwargs):
        if isinstance(target, Box):
            nx, ny = (target.x + target.width / 2) / self.width, (target.y + target.height / 2) / self.height
            label = target.name
        else:
            nx, ny, label = float(target), float(y), ''
        self.clicked.append((round(nx, 2), round(ny, 2), label))

        if label == 'esc_setting' and self.screen == 'terminal':
            self.screen = 'settings_sound'
        elif self.screen in ('settings_sound', 'settings_other') and abs(nx - 0.041) < 0.03 and abs(ny - 0.796) < 0.05:
            self.screen = 'settings_other'
        elif label == '确定' and self.feedback_text:
            self.feedback_text = None
            if self.outcomes.get(self.input_val) == 'success':
                self.dialog_open = False
        elif self.dialog_open and label == '取消':
            self.dialog_open = False
            self.input_val = ''
        elif self.dialog_open and abs(nx - 0.734) < 0.03 and abs(ny - 0.471) < 0.03:
            if self.paste_works:
                self.input_val = self.clip_text
        elif self.dialog_open and (label == '确认' or (abs(nx - 0.656) < 0.04 and abs(ny - 0.627) < 0.04)):
            res = self.outcomes.get(self.input_val, 'unknown')
            if res == 'success':
                self.feedback_text = '兑换成功，请前往邮箱查收'
            elif res == 'used_or_invalid':
                self.feedback_text = '该兑换码已使用或已过期'
            else:
                self.feedback_text = '网络繁忙'
        elif not self.dialog_open and self.screen == 'settings_other' and self.scrolled >= 2 and abs(nx - 0.735) < 0.05:
            self.dialog_open = True
            self.input_val = ''

    def _set_clipboard_text(self, text):
        prev = self.clip_text
        self.clip_text = text
        return prev, True

    def _restore_clipboard_text(self, prev):
        self.clip_text = prev

    def claim_mail(self):
        self.mailed += 1

    def report_reward(self, key):
        self.reported.append(key)

    def tr(self, s):
        return s

    def log_info(self, msg, *a, **kw):
        self.logs.append(str(msg))

    def log_warning(self, msg, *a, **kw):
        self.logs.append(str(msg))

    def info_set(self, *a, **kw):
        pass

    # Bind real DailyTask methods onto fake instance
    redeem_codes = DailyTask.redeem_codes
    _open_other_settings_for_redeem = DailyTask._open_other_settings_for_redeem
    _find_redeem_button_y = DailyTask._find_redeem_button_y
    _is_redeem_dialog_open = DailyTask._is_redeem_dialog_open
    _ensure_fresh_redeem_dialog = DailyTask._ensure_fresh_redeem_dialog
    _enter_redeem_code = DailyTask._enter_redeem_code
    _input_box_populated = DailyTask._input_box_populated
    _clear_input_field = DailyTask._clear_input_field
    _click_redeem_confirm = DailyTask._click_redeem_confirm
    _consume_redeem_feedback = DailyTask._consume_redeem_feedback


class TestRedeemCodesExecution(unittest.TestCase):

    def test_redeem_multiple_codes_records_outcomes_restores_clipboard_and_claims_mail(self):
        with tempfile.TemporaryDirectory() as folder:
            outcomes = {
                'NEWGIFT1': 'success',
                'OLDGIFT2': 'used_or_invalid',
                'TEMP3': 'unknown',
            }
            fake = _FakeRedeemDailyTask(folder, outcomes, paste_works=True)
            res = fake.redeem_codes('NEWGIFT1\nOLDGIFT2, TEMP3', skip_recorded=True, claim_mail=True)

            self.assertEqual(res['redeemed'], ['NEWGIFT1'])
            self.assertEqual(res['already_done'], ['OLDGIFT2'])
            self.assertEqual(res['failed'], ['TEMP3'])
            self.assertEqual(fake.mailed, 1)
            self.assertEqual(fake.reported, ['redeem_code'])
            self.assertEqual(fake.clip_text, 'user_prev_clip')
            joined_logs = '\n'.join(fake.logs)
            for raw_code in ('NEWGIFT1', 'OLDGIFT2', 'TEMP3'):
                self.assertNotIn(raw_code, joined_logs)
                self.assertIn(mask_redeem_code(raw_code), joined_logs)

            # Second run must skip NEWGIFT1 & OLDGIFT2 automatically, retrying only TEMP3.
            fake2 = _FakeRedeemDailyTask(folder, {'TEMP3': 'success'}, paste_works=False)
            res2 = fake2.redeem_codes('NEWGIFT1\nOLDGIFT2\nTEMP3', skip_recorded=True, claim_mail=False)
            self.assertEqual(res2['skipped'], ['NEWGIFT1', 'OLDGIFT2'])
            self.assertEqual(res2['redeemed'], ['TEMP3'])
            self.assertEqual(fake2.mailed, 0)
            self.assertEqual(fake2.sent_keys.count('T'), 1)

            # Third run sees all 3 codes recorded and does not open settings at all.
            fake3 = _FakeRedeemDailyTask(folder, {})
            res3 = fake3.redeem_codes('NEWGIFT1\nOLDGIFT2\nTEMP3', skip_recorded=True, claim_mail=True)
            self.assertEqual(res3['skipped'], ['NEWGIFT1', 'OLDGIFT2', 'TEMP3'])
            self.assertEqual(fake3.clicked, [])

    def test_routine_and_custom_flow_wire_redeem_code_step(self):
        from src.task.CustomFlowTask import CustomFlowTask
        from src.task.RoutineTask import RoutineTask

        with tempfile.TemporaryDirectory() as folder:
            daily_mock = Mock()
            r_task = object.__new__(RoutineTask)
            r_task._executor = SimpleNamespace(config_folder=folder, get_task_by_class=lambda cls: daily_mock)
            r_task.ensure_main = Mock()
            r_task.log_info = Mock()
            r_task.tr = lambda s: s
            r_task.get_task_by_class = lambda cls: daily_mock
            RoutineTask._run_entry_impl(r_task, 'redeem_code', {
                REDEEM_CODES_KEY: 'GIFT1, GIFT2',
                REDEEM_SKIP_KEY: False,
                REDEEM_CLAIM_MAIL_KEY: True,
            })
            daily_mock.redeem_codes.assert_called_once_with(
                'GIFT1, GIFT2', skip_recorded=False, claim_mail=True,
            )

            flow_daily = Mock()
            f_task = object.__new__(CustomFlowTask)
            f_task._executor = SimpleNamespace(
                config_folder=folder,
                get_task_by_class=lambda cls: flow_daily,
                get_all_tasks=lambda: [],
            )
            f_task._flow_account_key = None
            f_task.ensure_main = Mock()
            f_task.tr = lambda s: s
            CustomFlowTask._redeem_code_step(f_task, {
                REDEEM_CODES_KEY: 'F1\nF2',
                REDEEM_SKIP_KEY: True,
                REDEEM_CLAIM_MAIL_KEY: False,
            })
            flow_daily.redeem_codes.assert_called_once_with(
                'F1\nF2', skip_recorded=True, claim_mail=False,
            )

    def test_daily_report_metadata_for_redeem_code(self):
        self.assertIn('redeem_code', ENTRY_META)
        name, sub = step_label('redeem_code', {REDEEM_CODES_KEY: 'C1, C2'})
        self.assertEqual(name, REDEEM_TASK_NAME)
        self.assertEqual(sub, '2 个兑换码')
        with tempfile.TemporaryDirectory() as folder:
            store = DailyReportStore(folder)
            store.record_step('redeem_code', {REDEEM_CODES_KEY: 'C1, C2'}, 0, account='1317250', server='国服')
            loaded = store.load()
            step = loaded['accounts']['1317250']['groups'][0]['steps'][0]
            self.assertEqual(step['name'], REDEEM_TASK_NAME)
            self.assertEqual(step['count'], 1)
            self.assertEqual(step['stamina'], 0)


if __name__ == '__main__':
    unittest.main()
