"""Pure-Python tests for the daily execution report store (no Mon/Qt needed)."""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.daily_report import (  # noqa: E402
    TASK_LABELS, DailyReportStore, empty_report, game_day, mask_account,
    probe_stamina, record_reward, record_stamina_spend, reset_probe,
    set_routine_active, step_label, step_run_count, summarize,
    take_step_stamina, task_label,
)


class TestDailyReportStore(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_game_day_resets_at_4am(self):
        self.assertEqual(game_day(datetime(2026, 11, 29, 3, 59)), '2026-11-28')
        self.assertEqual(game_day(datetime(2026, 11, 29, 4, 0)), '2026-11-29')

    def test_mask_account(self):
        self.assertEqual(mask_account('13866886688'), '138****6688')
        self.assertEqual(mask_account('abcd@example.com'), 'ab**@example.com')
        self.assertEqual(mask_account('Some Name'), 'Some Name')

    def test_step_label_with_params(self):
        name, sub = step_label('forgery', {'地区': '瑾珑·梦州', '武器类型': '长刃'})
        self.assertEqual(name, '凝素领域')
        self.assertEqual(sub, '瑾珑·梦州 / 长刃')

    def test_load_empty_when_missing(self):
        self.assertEqual(DailyReportStore(self.folder).load(), empty_report())

    def test_record_step_counts_double_claim(self):
        store = DailyReportStore(self.folder)
        store.record_step('forgery', {'地区': '瑾珑·梦州'}, 120,
                          account='13866886688', server='国服', plan='默认')
        report = store.load()
        row = report['accounts']['13866886688']
        self.assertEqual(row['account'], '138****6688')
        self.assertEqual(row['server'], '国服')
        step = row['groups'][0]['steps'][0]
        self.assertEqual(step['name'], '凝素领域')
        self.assertEqual(step['count'], 3)  # 120 / 40
        self.assertEqual(step['stamina'], 120)
        self.assertEqual(step['status'], 'success')

    def test_free_step_count_is_one(self):
        store = DailyReportStore(self.folder)
        store.record_step('claim_daily', {}, 0, account='A', status='success')
        step = store.load()['accounts']['A']['groups'][0]['steps'][0]
        self.assertEqual(step['count'], 1)
        self.assertEqual(step['stamina'], 0)
        self.assertEqual(step['reward'], ['星声', '贝币'])

    def test_paid_step_without_spend_has_zero_runs(self):
        """今日已打过、体力为 0 的副本不能再显示成 ×1。"""
        store = DailyReportStore(self.folder)
        store.record_step('tacet', {}, 0, account='A', status='success')
        step = store.load()['accounts']['A']['groups'][0]['steps'][0]
        self.assertEqual(step['count'], 0)
        self.assertEqual(step_run_count(step), 0)
        summary = summarize(store.load())
        self.assertEqual(summary['stamina'], 0)
        self.assertEqual(summary['step_runs'], 0)

    def test_run_count_uses_stamina_not_stored_count(self):
        """旧数据里伪造的 count=1 也要按体力重新折算。"""
        step = {'name': '模拟领域', 'count': 1, 'stamina': 240, 'status': 'success'}
        self.assertEqual(step_run_count(step), 6)
        step = {'name': '无音清剿', 'count': 1, 'stamina': 0, 'status': 'success'}
        self.assertEqual(step_run_count(step), 0)
        step = {'name': '领取活跃度奖励 / 邮件', 'count': 1,
                'stamina': 0, 'status': 'success'}
        self.assertEqual(step_run_count(step), 1)

    def test_failed_step_has_no_reward(self):
        store = DailyReportStore(self.folder)
        store.record_step('tacet', {}, 0, account='B', status='failed')
        step = store.load()['accounts']['B']['groups'][0]['steps'][0]
        self.assertEqual(step['reward'], [])
        self.assertEqual(step['status'], 'failed')

    def test_old_day_is_dropped(self):
        store = DailyReportStore(self.folder)
        store.record_step('forgery', {}, 40, account='X')
        old = store.load()
        # game_day() resets at 04:00, so calendar "yesterday" can still be
        # the active report day between midnight and 04:00.
        old['date'] = (datetime.fromisoformat(game_day())
                       - timedelta(days=1)).date().isoformat()
        store._save(old)
        self.assertEqual(store.load(), empty_report())

    def test_history_dates_are_archived_and_queryable(self):
        store = DailyReportStore(self.folder)
        store.record_step('forgery', {}, 40, account='A')
        today = game_day()
        yesterday = (datetime.fromisoformat(today)
                     - timedelta(days=1)).date().isoformat()
        store._save({'date': yesterday, 'accounts': {
            'B': {'account': 'B', 'server': '国服', 'status': 'success',
                  'date': yesterday, 'groups': []},
        }})
        dates = store.available_dates()
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertIn(today, dates)
        self.assertIn(yesterday, dates)
        self.assertEqual(store.load_date(yesterday)['accounts']['B']['server'], '国服')
        self.assertEqual(store.load_date(today)['accounts']['A']['account'], 'A')
        self.assertEqual(store.load(), empty_report())
        self.assertEqual(store.load_date('2020-01-01'),
                         {'date': '2020-01-01', 'accounts': {}})

    def test_history_trims_old_days(self):
        store = DailyReportStore(self.folder)
        for offset in range(35):
            day = (datetime.now() - timedelta(days=offset)).date().isoformat()
            store._save({'date': day, 'accounts': {
                'X': {'account': 'X', 'date': day, 'groups': []}}})
        self.assertLessEqual(len(store.available_dates()), 31)

    def test_multiple_steps_accumulate(self):
        store = DailyReportStore(self.folder)
        store.record_step('forgery', {}, 120, account='X')
        store.record_step('weekly_boss', {}, 60, account='X')
        store.record_step('claim_daily', {}, 0, account='X')
        steps = store.load()['accounts']['X']['groups'][0]['steps']
        self.assertEqual(len(steps), 3)
        summary = summarize(store.load())
        self.assertEqual(summary['stamina'], 180)
        self.assertEqual(summary['step_runs'], 3 + 1 + 1)

    def test_record_task_standalone_group(self):
        store = DailyReportStore(self.folder)
        store.record_task('拉海洛方块', account='Y', count=1, reward=['星声'])
        report = store.load()
        groups = report['accounts']['Y']['groups']
        self.assertEqual([g['name'] for g in groups], ['拉海洛方块'])
        self.assertEqual(groups[0]['steps'][0]['reward'], ['星声'])

    def test_atomic_write_is_valid_json(self):
        store = DailyReportStore(self.folder)
        store.record_step('simulation', {}, 40, account='Z')
        with store.path.open(encoding='utf-8') as stream:
            data = json.load(stream)
        self.assertIn('accounts', data)


class TestRegistration(unittest.TestCase):

    def test_config_registers_daily_report_tab(self):
        config_source = (ROOT / 'config.py').read_text(encoding='utf-8')
        self.assertIn('["src.gui.DailyReportTab", "DailyReportTab"]', config_source)

    def test_tab_file_uses_framework_custom_tab_and_reads_store(self):
        tab_source = (ROOT / 'src' / 'gui' / 'DailyReportTab.py').read_text(encoding='utf-8')
        self.assertIn('CustomTab', tab_source)
        self.assertIn('DailyReportStore', tab_source)
        self.assertIn('build_account_cards_data', tab_source)
        self.assertIn('导出 CSV', tab_source)
        # 卡片网格与独立详情/历史面板各自拥有独立的 QScrollArea，彻底避免行高或面板互相遮挡。
        self.assertIn('QScrollArea', tab_source)
        self.assertIn('self.cards_scroll', tab_source)
        self.assertIn('self.detail_scroll', tab_source)
        self.assertIn('def _build_account_card(', tab_source)
        self.assertIn('def _build_detail_panel(', tab_source)
        self.assertIn('def _render_detail(', tab_source)
        detail_panel = tab_source[tab_source.index('def _build_detail_panel('):]
        self.assertNotIn('setSpan(', detail_panel)
        self.assertNotIn('setCellWidget(', detail_panel)
        self.assertIn('DETAIL_MIN_HEIGHT', tab_source)
        self.assertIn('DETAIL_MAX_HEIGHT', tab_source)
        self.assertIn('setHorizontalScrollBarPolicy', tab_source)
        # Never starts/stops tasks: read-only tab.
        self.assertNotIn('stop_current_task', tab_source)


class TestStaminaProbe(unittest.TestCase):

    def test_probe_accumulates_and_resets(self):
        reset_probe()
        probe_stamina(40)
        probe_stamina(80)
        self.assertEqual(take_step_stamina(), 120)
        self.assertEqual(take_step_stamina(), 0)

    def test_probe_ignores_bad_input(self):
        reset_probe()
        probe_stamina(None)
        probe_stamina('bad')
        self.assertEqual(take_step_stamina(), 0)


class TestStandaloneReporting(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        set_routine_active(False)

    def tearDown(self):
        set_routine_active(False)
        self.tmp.cleanup()

    def test_stamina_spends_aggregate_into_one_step(self):
        record_stamina_spend(40, 'ForgeryTask', account='A', config_folder=self.folder)
        record_stamina_spend(80, 'ForgeryTask', account='A', config_folder=self.folder)
        step = DailyReportStore(self.folder).load()['accounts']['A']['groups'][0]['steps'][0]
        self.assertEqual(step['name'], '凝素领域')
        self.assertEqual(step['count'], 3)
        self.assertEqual(step['stamina'], 120)
        self.assertIn('武器素材', step['reward'])

    def test_routine_context_suppresses_standalone_rows(self):
        set_routine_active(True)
        record_stamina_spend(40, 'ForgeryTask', account='A', config_folder=self.folder)
        record_reward('claim_daily', account='A', config_folder=self.folder)
        self.assertEqual(DailyReportStore(self.folder).load()['accounts'], {})

    def test_daily_and_weekly_rewards_are_recorded(self):
        record_reward('claim_daily', account='B', server='国服', config_folder=self.folder)
        record_reward('battle_pass', account='B', server='国服', config_folder=self.folder)
        record_reward('weekly_garden', account='B', server='国服', config_folder=self.folder)
        report = DailyReportStore(self.folder).load()
        groups = report['accounts']['B']['groups']
        self.assertEqual([g['name'] for g in groups], [
            '领取活跃度奖励 / 邮件',
            '领取先约电台经验与等级奖励',
            '周度游历奖励（梦幻游园）',
        ])
        self.assertTrue(all(g['steps'][0]['stamina'] == 0 for g in groups))

    def test_all_waveplate_tasks_have_labels(self):
        for name in ('DomainTask', 'ForgeryTask', 'SimulationTask',
                     'TrainingGuideTask', 'TacetTask', 'CultivationTask'):
            label, reward = task_label(name)
            self.assertNotEqual(label, name)
            self.assertTrue(reward)
        self.assertEqual(len(TASK_LABELS), 6)

    def test_unknown_task_falls_back_to_class_name(self):
        step = record_stamina_spend(60, 'UnknownTask', config_folder=self.folder)
        self.assertIsInstance(step, dict)
        self.assertEqual(step['name'], 'UnknownTask')
        self.assertEqual(step['stamina'], 60)

    def test_farm_4c_echo_step_is_free_with_configured_count(self):
        store = DailyReportStore(self.folder)
        store.record_step('farm_4c_echo', {'BOSS': '战歌重奏 · 赫卡忒', '次数': 5}, 0, account='A')
        step = store.load()['accounts']['A']['groups'][0]['steps'][0]
        self.assertEqual(step['name'], '刷4C声骸')
        self.assertEqual(step['sub'], '战歌重奏 · 赫卡忒')
        self.assertEqual(step['stamina'], 0)
        self.assertEqual(step['count'], 5)
        self.assertEqual(step_run_count(step), 5)

    def test_boss_and_weekly_claim_stamina_standalone(self):
        record_stamina_spend(60, 'FarmEchoTask', label='讨伐强敌', reward=['贝币', '声骸'],
                             account='B', config_folder=self.folder)
        record_stamina_spend(120, 'FarmEchoTask', label='战歌重奏', reward=['星声', '技能材料'],
                             account='B', config_folder=self.folder)
        groups = DailyReportStore(self.folder).load()['accounts']['B']['groups']
        by_name = {g['name']: g['steps'][0] for g in groups}
        self.assertEqual(by_name['讨伐强敌']['stamina'], 60)
        self.assertEqual(by_name['讨伐强敌']['count'], 1)
        self.assertEqual(by_name['战歌重奏']['stamina'], 120)
        self.assertEqual(by_name['战歌重奏']['count'], 2)

    def test_partial_step_with_stamina_records_runs_and_rewards(self):
        store = DailyReportStore(self.folder)
        store.record_step('tacet', {}, 180, account='A', status='partial')
        report = store.load()
        row = report['accounts']['A']
        self.assertEqual(row['status'], 'partial')
        step = row['groups'][0]['steps'][0]
        self.assertEqual(step['stamina'], 180)
        self.assertEqual(step['count'], 3)
        self.assertEqual(step['status'], 'partial')
        self.assertEqual(step['reward'], ['声骸', '调谐器'])

    def test_partial_step_without_stamina_has_no_reward(self):
        store = DailyReportStore(self.folder)
        store.record_step('tacet', {}, 0, account='A', status='partial')
        step = store.load()['accounts']['A']['groups'][0]['steps'][0]
        self.assertEqual(step['count'], 0)
        self.assertEqual(step['reward'], [])


class TestRoutineInterruptionFlush(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        reset_probe()

    def tearDown(self):
        reset_probe()
        self.tmp.cleanup()

    def _make_routine(self):
        from types import SimpleNamespace
        from src.task.RoutineTask import RoutineTask

        task = RoutineTask.__new__(RoutineTask)
        task._executor = SimpleNamespace(config_folder=str(self.folder))
        task.plan_name = '默认'
        task.results = []
        task.info_set = lambda *args, **kwargs: None
        task.log_info = lambda *args, **kwargs: None
        task.set_flow_detail = lambda *args, **kwargs: None
        task.ensure_main = lambda *args, **kwargs: None
        task.capture_profile_if_incomplete = lambda *args, **kwargs: None
        task.tr = lambda text: text
        task._report_identity = lambda plan_name: ('13100007250', '国服')
        return task

    def test_routine_task_disabled_flushes_spent_stamina(self):
        from unittest.mock import patch
        from Mon import TaskDisabledException

        task = self._make_routine()

        def interrupt_with_spend(entry_id, params):
            probe_stamina(180)
            raise TaskDisabledException('stopped')

        task._run_entry_with_restart_retry = interrupt_with_spend
        fake_plans = {'默认': [{'id': 'tacet', 'enabled': True, 'params': {}}]}
        with patch('src.task.RoutineTask.RoutinePlanStore') as mock_store:
            mock_store.return_value.load.return_value = fake_plans
            with self.assertRaises(TaskDisabledException):
                task.run_selected_plan('默认')

        report = DailyReportStore(self.folder).load()
        row = report['accounts']['13100007250']
        self.assertEqual(row['status'], 'partial')
        step = row['groups'][0]['steps'][0]
        self.assertEqual(step['name'], '无音清剿')
        self.assertEqual(step['stamina'], 180)
        self.assertEqual(step['count'], 3)
        self.assertEqual(step['status'], 'partial')
        self.assertEqual(step['reward'], ['声骸', '调谐器'])
        self.assertEqual(take_step_stamina(), 0)

    def test_routine_task_disabled_without_spend_skips_report_row(self):
        from unittest.mock import patch
        from Mon import TaskDisabledException

        task = self._make_routine()

        def interrupt_no_spend(entry_id, params):
            raise TaskDisabledException('stopped')

        task._run_entry_with_restart_retry = interrupt_no_spend
        fake_plans = {'默认': [{'id': 'tacet', 'enabled': True, 'params': {}}]}
        with patch('src.task.RoutineTask.RoutinePlanStore') as mock_store:
            mock_store.return_value.load.return_value = fake_plans
            with self.assertRaises(TaskDisabledException):
                task.run_selected_plan('默认')

        report = DailyReportStore(self.folder).load()
        self.assertEqual(report['accounts'], {})


class TestAccountBanHandling(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_ban_popup_text_extracts_duration_and_timestamps(self):
        from datetime import datetime, timezone, timedelta
        from src.task.BaseWWTask import parse_ban_popup_text

        tz = timezone(timedelta(hours=8))
        now = datetime(2026, 12, 14, 20, 0, 0, tzinfo=tz)
        info = parse_ban_popup_text(
            '封禁 该账号由于使用第三方软件，已经被封禁，剩余时间0天23小时34分钟，如有疑问请联系客服处理 退出游戏',
            now=now,
        )
        self.assertIsNotNone(info)
        self.assertEqual(info['remaining_seconds'], 23 * 3600 + 34 * 60)
        self.assertEqual(info['remaining_text'], '0天23小时34分钟')
        self.assertEqual(info['banned_at'], '2026-12-14T20:00:00+08:00')
        self.assertEqual(info['unban_at'], '2026-12-15T19:34:00+08:00')
        self.assertIsNone(parse_ban_popup_text('登录 登录状态: 0'))

    def test_profile_store_and_dashboard_cards_record_ban_and_expire(self):
        from datetime import datetime, timezone, timedelta
        from src.task.account.AccountProfileStore import AccountProfileStore, build_account_cards_data
        from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore

        MultiAccountConfigStore(self.folder).save([
            {'account_key': '13100007250', 'server': '国服', 'task': None, 'enabled': True, 'config': {}},
        ])
        tz = datetime.now().astimezone().tzinfo or timezone(timedelta(hours=8))
        now = datetime(2026, 12, 14, 20, 0, 0, tzinfo=tz)
        banned_at_iso = now.isoformat(timespec='seconds')
        unban_at_iso = datetime(2026, 12, 15, 19, 34, 0, tzinfo=tz).isoformat(timespec='seconds')
        store = AccountProfileStore(self.folder)
        store.record_ban(
            '13100007250',
            banned_at=banned_at_iso,
            unban_at=unban_at_iso,
            remaining_text='0天23小时34分钟',
            reason='使用第三方软件',
            server='国服',
            now=now,
        )
        data = build_account_cards_data(self.folder, now=now)
        card = data['cards'][0]
        self.assertEqual(card['status'], 'banned')
        self.assertIsNotNone(card['ban'])
        self.assertEqual(card['ban']['banned_at_text'], '2026-12-14 20:00')
        self.assertEqual(card['ban']['unban_text'], '2026-12-15 19:34')

        # After unban time, active ban expires automatically
        later = datetime(2026, 12, 15, 20, 0, 0, tzinfo=tz)
        data_after = build_account_cards_data(self.folder, now=later)
        self.assertIsNone(data_after['cards'][0]['ban'])
        self.assertNotEqual(data_after['cards'][0]['status'], 'banned')

        # Manual clear_ban removes immediately
        store.clear_ban('13100007250')
        data_cleared = build_account_cards_data(self.folder, now=now)
        self.assertIsNone(data_cleared['cards'][0]['ban'])

    def test_multi_account_config_skips_banned_account_and_continues(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from src.task.BaseWWTask import AccountBannedException
        from src.task.MultiAccountConfigTask import MultiAccountConfigTask
        from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore

        MultiAccountConfigStore(self.folder).save([
            {'account_key': '13100001111', 'server': '国服', 'task': None, 'enabled': True, 'config': {}},
            {'account_key': '13100002222', 'server': '国服', 'task': None, 'enabled': True, 'config': {}},
        ])
        scene = SimpleNamespace(logged_in=False)
        task = MultiAccountConfigTask.__new__(MultiAccountConfigTask)
        task._executor = SimpleNamespace(
            config_folder=self.folder,
            get_all_tasks=lambda: [],
            device_manager=None,
            scene=scene,
        )
        task._scene = scene
        task.config = {}
        task.info = {}
        task.info_set = lambda k, v: task.info.__setitem__(k, v)
        task.log_info = lambda m: None
        task.log_warning = lambda m: None
        errors = []
        task.log_error = lambda m, *a: errors.append(m)
        task.tr = lambda s: s
        task.ensure_main = lambda **kw: True
        task._ensure_server_client_if_needed = lambda server: None
        task._switch_to_login = lambda: None
        task._login_combo = lambda: 1
        task.redeem_codes_once = lambda **kw: None
        recorded_bans = []
        task.record_account_ban = lambda info, account_key='', server='': recorded_bans.append((account_key, server))

        logged_in = []

        def fake_login(acct):
            if acct == '13100001111':
                raise AccountBannedException(
                    'banned', remaining_seconds=3600, remaining_text='1小时0分钟',
                    banned_at='2026-12-14T20:00:00+08:00', unban_at='2026-12-14T21:00:00+08:00',
                )
            logged_in.append(acct)

        task._login_target_account = fake_login
        with patch('src.task.MultiAccountConfigTask.WWOneTimeTask.run', return_value=None), \
                patch.object(MultiAccountConfigTask, 'logged_in', new=False):
            task.run()

        self.assertEqual(logged_in, ['13100002222'], f'errors={errors}')
        self.assertEqual(recorded_bans, [('13100001111', '国服')], f'errors={errors} info={task.info}')
        self.assertEqual(len(task.info.get('已完成', [])), 1)
        self.assertEqual(len(task.info.get('失败账号', [])), 1)

    def test_custom_flow_cancels_banned_account_steps_and_continues_next_account(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from src.task.BaseWWTask import AccountBannedException
        from src.task.CustomFlowTask import CustomFlowTask

        task = CustomFlowTask.__new__(CustomFlowTask)
        task._executor = SimpleNamespace(config_folder=self.folder, get_all_tasks=lambda: [])
        task.config = {'选择任务流': '默认'}
        task.info = {}
        task.results = []
        task._flow_account_key = None
        task._active_flow_settings = None
        task._remaining_steps = []
        task.info_set = lambda k, v: task.info.__setitem__(k, v)
        task.log_info = lambda *a, **kw: None
        task.log_warning = lambda *a, **kw: None
        task.log_error = lambda *a, **kw: None
        task.tr = lambda s: s
        task._game_window_connected = lambda: False
        recorded_bans = []
        task.record_account_ban = lambda info, account_key='', server='': recorded_bans.append(account_key)

        executed = []

        def fake_run_step(step_id, params):
            executed.append(step_id)
            if step_id == 'login':
                task._flow_account_key = '13100001111'
                raise AccountBannedException(
                    '账号已被封禁', remaining_seconds=3600, remaining_text='1小时0分钟',
                    banned_at='2026-12-14T20:00:00+08:00', unban_at='2026-12-14T21:00:00+08:00',
                )
            if step_id == 'switch_account':
                task._flow_account_key = '13100002222'

        task._run_step_with_restart_retry = fake_run_step
        steps = [
            {'id': 'login', 'enabled': True, 'params': {'账号': '13100001111'}},
            {'id': 'redeem_code', 'enabled': True, 'params': {}},
            {'id': 'switch_account', 'enabled': True, 'params': {'账号': '13100002222'}},
            {'id': 'redeem_code', 'enabled': True, 'params': {}},
        ]
        from src.task.routine.FlowSteps import DEFAULT_FLOW_NAME, FLOW_SELECTOR, FlowStepStore

        task.config = {FLOW_SELECTOR: DEFAULT_FLOW_NAME}
        FlowStepStore(self.folder).save({DEFAULT_FLOW_NAME: steps})
        with patch('src.task.CustomFlowTask.WWOneTimeTask.run', return_value=None):
            task.run()

        # 13100001111's redeem_code step is skipped; 13100002222 runs switch_account + redeem_code
        self.assertEqual(executed, ['login', 'switch_account', 'redeem_code'], f'results={task.results}')
        self.assertEqual(recorded_bans, ['13100001111'])
        self.assertEqual([r[1] for r in task.results], ['banned', 'skipped', 'success', 'success'])


if __name__ == '__main__':
    unittest.main()
