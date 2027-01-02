"""Pure-Python tests for the custom task flow registry and store.

These tests import only the dependency-free FlowSteps module so they run
without Mon, PySide6 or any compiled native extension.
"""

import ast
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.task.routine.FlowSteps import (
    ACCOUNT_SOURCE_MANUAL, ACCOUNT_SOURCE_SELECT, DEFAULT_FLOW_NAME, ENTRIES,
    ENTRIES_BY_ID, FLOW_BACKUP_CRYSTAL_KEY, FLOW_EXIT_AFTER_KEY, FLOW_SELECTOR,
    FLOW_WAIT_STAMINA_KEY, ROUTINE_PLAN_KEY, ROUTINE_TASK_NAME, SERVER_CN,
    SERVER_FOLLOW, SERVER_GLOBAL, STAMINA_POLICY_FOLLOW, STAMINA_POLICY_OFF,
    STAMINA_POLICY_ON, STAMINA_STEP_POLICY_FOLLOW, FlowStepStore,
    default_flow_settings, default_items, describe_params, entry_config_type,
    new_item, normalize_items, normalize_flows, resolve_flow_account,
    resolve_routine_stamina_overrides, task_reference,
)


class TestFlowCatalog(unittest.TestCase):
    def test_expected_steps_exist(self):
        self.assertEqual(
            [entry.task_id for entry in ENTRIES],
            ['start_game', 'login', 'switch_account', 'run_task', 'redeem_code',
             'wait_stamina', 'ak_start', 'ak_stop', 'exit_game', 'exit_app'],
        )
        self.assertEqual(set(ENTRIES_BY_ID), {entry.task_id for entry in ENTRIES})

    def test_every_entry_has_metadata(self):
        for entry in ENTRIES:
            with self.subTest(entry=entry.task_id):
                self.assertTrue(entry.name)
                self.assertTrue(entry.description)
                self.assertTrue(entry.description.endswith('。'))
                self.assertTrue(entry.icon)
                self.assertIsInstance(entry.default_config, dict)
                # Every config key must have a matching type and description.
                self.assertEqual(set(entry.config_description), set(entry.default_config))
                self.assertEqual(set(entry.config_type), set(entry.default_config))

    def test_step_icons_are_valid_kit_icons(self):
        """The editor paints entry.icon via kit_icon(); an unknown name crashes startup.

        Read the real white-list from the framework's icons module so any future
        invalid icon is caught in CI instead of in the packaged smoke test.
        """
        import re
        candidates = []
        try:
            from Mon.ui.qt.kit import icons as kit_icons
            candidates.append(Path(kit_icons.__file__))
        except ImportError:
            pass
        vendored = Path('.mon-tmp/Mon/ui/qt/kit/icons.py')
        if vendored.is_file():
            candidates.append(vendored)
        self.assertTrue(candidates, 'Cannot locate Mon kit icons module')
        source = candidates[0].read_text(encoding='utf-8')
        whitelist = set(re.findall(r'"([a-z0-9-]+)"\s*:', source))
        self.assertTrue(whitelist, 'Could not parse kit icon whitelist')
        for entry in ENTRIES:
            with self.subTest(entry=entry.task_id):
                self.assertIn(entry.icon, whitelist)

    def test_new_item_and_normalize_keep_duplicates(self):
        first = new_item('login')
        second = new_item('login')
        self.assertNotEqual(first['uid'], second['uid'])
        items = normalize_items([first, {'id': 'run_task'}, second, {'id': 'unknown'}])
        self.assertEqual([item['id'] for item in items],
                         ['login', 'run_task', 'login'])
        for item in items:
            self.assertEqual(set(item), {'id', 'uid', 'enabled', 'params'})
            self.assertTrue(item['uid'])

    def test_normalize_fills_defaults_and_drops_unknown_params(self):
        items = normalize_items([{'id': 'start_game', 'params': {
            '服务器': SERVER_GLOBAL, '不存在': 'x'}}])
        self.assertEqual(items[0]['params'], {'服务器': SERVER_GLOBAL, '运行设备': '跟随默认'})

    def test_normalize_enabled_defaults_true(self):
        self.assertTrue(normalize_items([{'id': 'exit_game'}])[0]['enabled'])
        self.assertFalse(normalize_items([{'id': 'exit_game', 'enabled': False}])[0]['enabled'])

    def test_default_flow_covers_two_servers(self):
        items = default_items()
        starts = [item['params']['服务器'] for item in items if item['id'] == 'start_game']
        self.assertEqual(starts, [SERVER_CN, SERVER_GLOBAL])


class TestAccountAndTaskResolution(unittest.TestCase):
    def test_manual_account_wins(self):
        params = {'账号来源': ACCOUNT_SOURCE_MANUAL,
                  '选择账号': '1317520', '手动账号': ' abc@outlook.com '}
        self.assertEqual(resolve_flow_account(params), 'abc@outlook.com')

    def test_selected_account(self):
        params = {'账号来源': ACCOUNT_SOURCE_SELECT,
                  '选择账号': ' 1317520 ', '手动账号': 'ignored'}
        self.assertEqual(resolve_flow_account(params), '1317520')

    def test_empty_account(self):
        self.assertEqual(resolve_flow_account({}), '')
        self.assertEqual(resolve_flow_account(None), '')

    def test_legacy_account_key(self):
        self.assertEqual(resolve_flow_account({'账号': '999'}), '999')

    def test_task_reference(self):
        self.assertEqual(task_reference(ROUTINE_TASK_NAME),
                         ('src.task.RoutineTask', 'RoutineTask'))
        self.assertEqual(task_reference('梦幻游园（周常乐园）')[1], 'GardenTask')
        self.assertEqual(task_reference('刷4C声骸'),
                         ('src.task.FarmEchoTask', 'FarmEchoTask'))
        self.assertIsNone(task_reference('不存在'))

    def test_run_task_supports_4c_echo_sub_configs_and_summary(self):
        from src.task.routine.FlowSteps import (
            BATTLE_PASS_TASK_NAME, BOSS_LEVEL_OVERRIDE_KEY, CULTIVATION_TASK_NAME,
            ECHO_4C_BOSS_KEY, ECHO_4C_COUNT_KEY, ECHO_4C_TASK_NAME, ECHO_STEP_PICKUP_KEY,
            ENDGAME_SHOTS_KEY, FARM_ECHO_COMBAT_WAIT_KEY,
            FARM_ECHO_HEALER_KEY, FARM_ECHO_LIBERATION_KEY, FARM_ECHO_SKIP_ABSORB_KEY,
            MAIN_QUEST_TASK_NAME, MATRIX_TASK_NAME, MERGE_ECHO_TASK_NAME,
            SIMULATION_REGION_KEY, SIMULATION_TASK_NAME,
            TOWER_TASK_NAME, WASTES_TASK_NAME,
        )
        entry = ENTRIES_BY_ID['run_task']
        sub = entry.config_type['任务']['sub_configs']
        self.assertEqual(sub[ROUTINE_TASK_NAME], [ROUTINE_PLAN_KEY, FLOW_WAIT_STAMINA_KEY, FLOW_BACKUP_CRYSTAL_KEY])
        self.assertEqual(sub[ECHO_4C_TASK_NAME], [
            ECHO_4C_BOSS_KEY, BOSS_LEVEL_OVERRIDE_KEY, ECHO_4C_COUNT_KEY,
            FARM_ECHO_COMBAT_WAIT_KEY, ECHO_STEP_PICKUP_KEY,
            FARM_ECHO_LIBERATION_KEY, FARM_ECHO_HEALER_KEY,
            FARM_ECHO_SKIP_ABSORB_KEY,
        ])
        self.assertIn(SIMULATION_REGION_KEY, sub[SIMULATION_TASK_NAME])
        self.assertNotIn('按编号', entry.config_type[SIMULATION_REGION_KEY]['options'])
        for name in (BATTLE_PASS_TASK_NAME, MERGE_ECHO_TASK_NAME, CULTIVATION_TASK_NAME,
                     MAIN_QUEST_TASK_NAME):
            self.assertIsNotNone(task_reference(name))
            self.assertIn(name, sub)
        self.assertIsNone(task_reference('无音区清理'))
        for name in (TOWER_TASK_NAME, MATRIX_TASK_NAME, WASTES_TASK_NAME):
            self.assertIn(ENDGAME_SHOTS_KEY, sub[name])

        boss_options = entry.config_type[ECHO_4C_BOSS_KEY]['options']
        self.assertTrue(any(opt.startswith('讨伐强敌 · ') for opt in boss_options))
        self.assertTrue(any(opt.startswith('战歌重奏 · ') for opt in boss_options))

        routine_pairs = describe_params(entry, {'任务': ROUTINE_TASK_NAME, ROUTINE_PLAN_KEY: ''})
        self.assertEqual(routine_pairs, ['任务 日常一条龙'])
        echo_pairs = describe_params(entry, {
            '任务': ECHO_4C_TASK_NAME,
            ECHO_4C_BOSS_KEY: '战歌重奏 · 赫卡忒',
            BOSS_LEVEL_OVERRIDE_KEY: '跟随任务',
            ECHO_4C_COUNT_KEY: 4,
        })
        self.assertIn('任务 刷4C声骸', echo_pairs)
        self.assertIn('BOSS 战歌重奏 · 赫卡忒', echo_pairs)
        self.assertIn('次数 4', echo_pairs)
        self.assertFalse(any(p.startswith('副本等级') for p in echo_pairs))
        self.assertFalse(any(p.startswith('声骸拾取') for p in echo_pairs))
        echo_lvl_pairs = describe_params(entry, {
            '任务': ECHO_4C_TASK_NAME,
            ECHO_4C_BOSS_KEY: '战歌重奏 · 赫卡忒',
            BOSS_LEVEL_OVERRIDE_KEY: '50',
            ECHO_4C_COUNT_KEY: 4,
        })
        self.assertIn('副本等级 50', echo_lvl_pairs)

    def test_redeem_code_step_and_run_task_sub_configs(self):
        from src.task.routine.RedeemCodes import (
            REDEEM_CLAIM_MAIL_KEY, REDEEM_CODES_KEY, REDEEM_SKIP_KEY, REDEEM_TASK_NAME,
        )
        self.assertEqual(task_reference(REDEEM_TASK_NAME),
                         ('src.task.DailyTask', 'DailyTask'))
        run_entry = ENTRIES_BY_ID['run_task']
        self.assertEqual(
            run_entry.config_type['任务']['sub_configs'][REDEEM_TASK_NAME],
            [REDEEM_CODES_KEY, REDEEM_SKIP_KEY, REDEEM_CLAIM_MAIL_KEY],
        )
        pairs = describe_params(run_entry, {
            '任务': REDEEM_TASK_NAME,
            REDEEM_CODES_KEY: 'CODE1\nCODE2',
            REDEEM_SKIP_KEY: True,
            REDEEM_CLAIM_MAIL_KEY: False,
        })
        self.assertEqual(pairs, ['任务 使用兑换码', '兑换码列表 2 个', '跳过已记录兑换码 已开启', '兑换后领取邮件 未开启'])

        step_entry = ENTRIES_BY_ID['redeem_code']
        self.assertEqual(step_entry.config_type[REDEEM_CODES_KEY]['type'], 'text_edit')
        self.assertEqual(
            describe_params(step_entry, {REDEEM_CODES_KEY: 'A, B, C'}),
            ['兑换码列表 3 个', '跳过已记录兑换码 已开启', '兑换后领取邮件 已开启'],
        )


class TestDynamicConfigType(unittest.TestCase):
    def test_login_options_filled_from_accounts(self):
        config_type = entry_config_type('login', accounts=['1317520', 'abc@outlook.com'])
        self.assertEqual(config_type['选择账号']['type'], 'drop_down')
        self.assertEqual(config_type['选择账号']['options'],
                         ['1317520', 'abc@outlook.com'])

    def test_login_without_accounts_stays_editable(self):
        config_type = entry_config_type('login', accounts=[])
        self.assertEqual(config_type['选择账号']['type'], 'line_edit')

    def test_run_task_plan_options(self):
        config_type = entry_config_type('run_task', plans=['默认', '国际默认'])
        self.assertEqual(config_type[ROUTINE_PLAN_KEY]['type'], 'drop_down')
        self.assertEqual(config_type[ROUTINE_PLAN_KEY]['options'], ['默认', '国际默认'])

    def test_unknown_step_returns_empty(self):
        self.assertEqual(entry_config_type('nope'), {})

    def test_base_registry_has_no_dynamic_options(self):
        # The static registry must stay pure: no hardcoded account/task lists.
        self.assertEqual(ENTRIES_BY_ID['run_task'].config_type[ROUTINE_PLAN_KEY],
                         {'type': 'line_edit'})
        self.assertEqual(ENTRIES_BY_ID['login'].config_type['选择账号'],
                         {'type': 'line_edit'})


class TestDescribeParams(unittest.TestCase):
    def test_readable_pairs(self):
        entry = ENTRIES_BY_ID['start_game']
        self.assertEqual(describe_params(entry, {'服务器': SERVER_GLOBAL}),
                         ['服务器 国际服'])

    def test_hides_follow_and_empty(self):
        entry = ENTRIES_BY_ID['login']
        pairs = describe_params(entry, {'账号来源': ACCOUNT_SOURCE_SELECT,
                                        '选择账号': '1317520', '服务器': SERVER_FOLLOW})
        self.assertIn('选择账号 1317520', pairs)
        self.assertFalse(any('跟随全局' in pair for pair in pairs))


class TestFlowStore(unittest.TestCase):
    def test_load_creates_default(self):
        with tempfile.TemporaryDirectory() as folder:
            flows = FlowStepStore(folder).load()
            self.assertIn(DEFAULT_FLOW_NAME, flows)

    def test_save_and_reload(self):
        with tempfile.TemporaryDirectory() as folder:
            store = FlowStepStore(folder)
            flows = store.load()
            flows['全流程'] = default_items()
            saved = store.save(flows)
            self.assertIn('全流程', saved)
            loaded = store.load()
            self.assertEqual([item['id'] for item in loaded['全流程']],
                             [item['id'] for item in flows['全流程']])
            self.assertTrue((Path(folder) / 'CustomFlows.json').exists())

    def test_corrupt_file_falls_back_to_default(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'CustomFlows.json'
            path.write_text('not json', encoding='utf-8')
            flows = FlowStepStore(folder).load()
            self.assertIn(DEFAULT_FLOW_NAME, flows)

    def test_save_writes_valid_utf8_json(self):
        with tempfile.TemporaryDirectory() as folder:
            store = FlowStepStore(folder)
            store.save({'中文流程': default_items()})
            data = json.loads((Path(folder) / 'CustomFlows.json').read_text(encoding='utf-8'))
            self.assertIn('中文流程', data)

    def test_no_temp_files_left(self):
        with tempfile.TemporaryDirectory() as folder:
            FlowStepStore(folder).save({'x': default_items()})
            leftovers = [p.name for p in Path(folder).glob('.CustomFlows-*')]
            self.assertEqual(leftovers, [])

    def test_normalize_flows_drops_empty_names(self):
        result = normalize_flows({'': default_items(), '   ': default_items(),
                                  '有效': default_items()})
        self.assertEqual(list(result), ['有效'])


class TestSourceGuards(unittest.TestCase):
    def test_flow_selection_ignores_stale_launch_args(self):
        task = Path('src/task/CustomFlowTask.py').read_text(encoding='utf-8')
        self.assertIn('scheduled_plan_for(self, consume=True)', task)
        self.assertNotIn('scheduled = scheduled_plan()', task)
        patch = Path('src/flow_start_patch.py').read_text(encoding='utf-8')
        self.assertIn('scheduled_plan_for(task)', patch)
        self.assertIn("if name not in flows:", patch)

    def test_task_uses_config_folder_not_hardcoded(self):
        source = Path('src/task/CustomFlowTask.py').read_text(encoding='utf-8')
        self.assertIn('FlowStepStore(self.executor.config_folder)', source)
        self.assertIn('flow_options_for(_Config.config_folder)', source)

    def test_routine_exposes_no_switch_entry(self):
        source = Path('src/task/RoutineTask.py').read_text(encoding='utf-8')
        # 签名允许附带可选 status_list（监控页步骤状态），但入口参数必须还是 plan_name
        self.assertIn('def run_selected_plan(self, plan_name', source)
        # The shared entry must not perform its own account switch.
        start = source.index('def run_selected_plan(self, plan_name')
        body = source[start:start + 400]
        self.assertNotIn('_login_target_account', body)

    def test_registration_wired(self):
        config_source = Path('config.py').read_text(encoding='utf-8')
        self.assertIn('["src.task.CustomFlowTask", "CustomFlowTask"]', config_source)
        self.assertIn('["src.gui.CustomFlowTab", "CustomFlowTab"]', config_source)

    def test_flow_reuses_routine_login_helpers(self):
        """The flow must delegate account selection to RoutineTask explicitly.

        CustomFlowTask does not inherit RoutineTask, so _login_target_account
        (copied from RoutineTask) needs its internal self._select_target_account
        call to resolve; verify the delegating method exists.
        """
        source = Path('src/task/CustomFlowTask.py').read_text(encoding='utf-8')
        self.assertIn('def _select_target_account(self, account_key):', source)
        self.assertIn('RoutineTask._select_target_account(self, account_key)', source)
        self.assertIn('def _login_target_account_once(self, account_key):', source)
        self.assertIn('RoutineTask._login_target_account_once(self, account_key)', source)
        self.assertIn('RoutineTask._login_target_account(self, account_key)', source)

    def test_login_failure_cancels_remaining_steps(self):
        """登录/切号失败后不能继续执行任务，否则会跑在错误账号上。"""
        source = Path('src/task/CustomFlowTask.py').read_text(encoding='utf-8')
        self.assertIn("ACCOUNT_STEPS = {'login', 'switch_account'}", source)
        self.assertIn('if step_id in ACCOUNT_STEPS:', source)
        self.assertIn('remaining steps cancelled', source)
        self.assertIn('Refusing to run task: current account', source)

    def test_flow_uses_config_folder_for_all_stores(self):
        source = Path('src/task/CustomFlowTask.py').read_text(encoding='utf-8')
        self.assertIn('FlowStepStore(self.executor.config_folder)', source)
        self.assertIn('MultiAccountConfigStore(self.executor.config_folder)', source)
        self.assertNotIn("FlowStepStore('configs')", source)

    def test_schedule_patch_supports_custom_flow(self):
        source = Path('src/schedule_patch.py').read_text(encoding='utf-8')
        self.assertIn("'CustomFlowTask'", source)
        self.assertIn('_flows()', source)

    def test_start_client_reports_missing_path(self):
        source = Path('src/task/CustomFlowTask.py').read_text(encoding='utf-8')
        self.assertIn('client may be a different server', source)
        self.assertIn('Global Client Path', source)

    def test_daily_report_uses_kit_surface_and_labels(self):
        """统计页配色必须跟随 kit QSS，不能依赖 QPalette 或裸 QFrame。"""
        source = Path('src/gui/DailyReportTab.py').read_text(encoding='utf-8')
        self.assertIn('from Mon.ui.qt.kit.cards import Card', source)
        self.assertIn('from Mon.ui.qt.kit.labels import Label', source)
        self.assertIn("card = Card(parent, look='inset')", source)
        self.assertNotIn('palette(alternate-base)', source)
        self.assertNotIn('palette(text)', source)
        self.assertNotIn('palette(mid-text)', source)
        self.assertNotIn('QFrame#', source)
        self.assertIn('self.search.setMinimumWidth(220)', source)

    def test_daily_report_time_and_pills_readable(self):
        """完成时间不得截到时区尾巴，标签背景必须用 rgba 保持文字对比度。"""
        source = Path('src/gui/DailyReportTab.py').read_text(encoding='utf-8')
        self.assertIn('from datetime import datetime', source)
        self.assertIn('def _finish_time(', source)
        self.assertIn("strftime('%H:%M')", source)
        self.assertNotIn("['finished_at', '')[-8:]", source)
        self.assertIn('background-color: rgba(', source)
        self.assertNotIn('{color}{alpha}', source)
        self.assertIn("self.tr('全部区服')", source)
        self.assertIn("self.tr('全部状态')", source)
        self.assertIn('self.row_count_label', source)
        self.assertIn('def _build_account_card(', source)
        self.assertNotIn('#5B9DFF', source)  # 最新徽标不再用高饱和蓝块

    def test_daily_report_layout_and_theme_guards(self):
        """日期切换、进度条、网格换行和双主题对比度必须保持。"""
        source = Path('src/gui/DailyReportTab.py').read_text(encoding='utf-8')
        # 日期切换与最新徽标
        self.assertIn('self._dates = store.available_dates()', source)
        self.assertIn("self._dashboard = build_account_cards_data(self.executor.config_folder, day=day)", source)
        self.assertIn('self.latest_badge', source)
        self.assertIn('def _date_prev(', source)
        self.assertIn('def _date_next(', source)
        # 体力进度条
        self.assertIn('QProgressBar', source)
        self.assertIn('STAMINA_DAY_CAP = 240', source)
        # 标签网格换行与独立卡片/详情滚动容器
        self.assertIn('def _tag_grid(', source)
        self.assertIn('_tag_grid(card, step_tags', source)
        self.assertIn('_tag_grid(panel, reward_tags', source)
        # 主题对比度：浅色主题下强调色必须调暗
        self.assertIn('def _pill_text_color(', source)
        self.assertIn('_pill_text_color(color, dark)', source)
        self.assertIn("_pill_text_color('#4FC1CF', dark)", source)
        # 详情右侧汇总与独立历史抽屉
        self.assertIn("self.tr('当日汇总')", source)
        self.assertIn("self.tr('奖励汇总')", source)
        self.assertIn('self.cards_scroll', source)
        self.assertIn('self.detail_scroll', source)

    def test_daily_report_runs_reconcile_with_stamina(self):
        """副本次数必须由真实体力换算，不能把零消耗步骤记成一次。"""
        source = Path('src/gui/DailyReportTab.py').read_text(encoding='utf-8')
        self.assertIn('step_run_count', source)
        self.assertIn('runs = step_run_count(step)', source)
        self.assertIn('build_account_cards_data', source)

    def test_account_resolved_by_feature_for_direct_runs(self):
        """直接运行（未指定账号）时从游戏内特征码定位账号并归属统计。"""
        routine = Path('src/task/RoutineTask.py').read_text(encoding='utf-8')
        self.assertIn('from src.task.account.FeatureCodeStore import resolve_account', routine)
        self.assertIn('from src.task.account.FeatureCodeStore import learn_account', routine)
        self.assertIn('set_current_account(account)', routine)
        self.assertIn("self.info_set('当前账号', display_account(account))", routine)
        base = Path('src/task/BaseWWTask.py').read_text(encoding='utf-8')
        self.assertIn('resolve_account(self, str(config_folder))', base)
        self.assertIn('_feature_account_resolved', base)
        self.assertIn('if account and not server:', base)


class TestFlowSteps(unittest.TestCase):
    """新步骤与状态判断的源码守卫。CustomFlowTask 依赖 Mon 无法本地 import。"""

    def setUp(self):
        self.source = Path('src/task/CustomFlowTask.py').read_text(encoding='utf-8')

    def test_wait_stamina_and_exit_app_steps_registered(self):
        steps = Path('src/task/routine/FlowSteps.py').read_text(encoding='utf-8')
        self.assertIn("'wait_stamina', '等待体力恢复'", steps)
        self.assertIn("'exit_app', '退出程序'", steps)

    def test_no_task_level_stamina_switch(self):
        # 用户要求：开关不动（日常一条龙那份），体力等待改为流程步骤。
        self.assertNotIn('WAIT_STAMINA_KEY', self.source)
        self.assertNotIn('STAMINA_GAP_KEY', self.source)

    def test_wait_step_honours_daily_budget(self):
        self.assertIn('def _wait_stamina_step(self, params):', self.source)
        self.assertIn('StaminaWaitLedger(self.executor.config_folder)', self.source)
        self.assertIn('plan_stamina_wait(', self.source)
        self.assertIn('ledger.add(', self.source)
        self.assertIn('self._current_account_key()', self.source)

    def test_exit_app_step_quits_framework(self):
        self.assertIn('def _exit_app_step(self):', self.source)
        self.assertIn('self.exit_after_task = True', self.source)
        self.assertIn('self._early_exit = True', self.source)

    def test_game_state_detection_for_login(self):
        self.assertIn('def _game_state(self):', self.source)
        self.assertIn("state = self._game_state()", self.source)
        self.assertIn("if state == 'world':", self.source)
        self.assertIn('self._switch_to_login()', self.source)

    def test_skip_login_when_already_target_account(self):
        """游戏已在大世界且特征码=目标账号时，跳过登录直接执行任务。"""
        self.assertIn('def _already_logged_in_as(self, account_key, server=None):', self.source)
        self.assertIn('if state == \'world\' and self._already_logged_in_as(account_key, server):',
                      self.source)
        self.assertIn('skipping login', self.source)
        # 跳过判断必须发生在 _switch_to_login 之前，否则还是会切回登录界面
        skip_pos = self.source.index('if state == \'world\' and self._already_logged_in_as')
        switch_pos = self.source.index('self._switch_to_login()', self.source.index('def _login_step('))
        self.assertLess(skip_pos, switch_pos)
        # 判定基于特征码反查
        self.assertIn('current = self.current_account_by_feature()', self.source)
        self.assertIn('current == account_key', self.source)

    def test_feature_code_learned_and_resolved(self):
        """登录成功后学习特征码；游戏内可反查当前账号。"""
        self.assertIn('from src.task.account.FeatureCodeStore import', self.source)
        self.assertIn('def _read_feature_code(self):', self.source)
        self.assertIn('def _learn_feature_code(self, account_key):', self.source)
        self.assertIn('def current_account_by_feature(self):', self.source)
        # 登录成功后学习
        login = self.source.index('def _login_target_account(self, account_key):')
        # 诊断日志让方法变长；窗口放宽到覆盖整段登录重试逻辑。
        self.assertIn('self._learn_feature_code(account_key)',
                      self.source[login:login + 2600])
        # 每步开始时反查并写入 info 供 UI 显示
        self.assertIn("self.info_set('当前账号', display_account(account))", self.source)

    def test_login_waits_for_real_screen_before_selecting(self):
        """下载/黑屏时 OCR 误判 login，选号前必须先等画面稳定到登录页。"""
        step = self.source[self.source.index('def _login_step('):]
        self.assertIn('if state == \'login\' and not from_game:', step)
        wait_pos = step.index('self._wait_for_login_or_main(time_out=600)')
        select_pos = step.index('self._login_target_account(account_key)')
        self.assertLess(wait_pos, select_pos)
        # 超时要留诊断现场，不静默吞掉
        self.assertIn("reason='client never reached a usable login screen'", step)

    def test_login_shows_account_list_before_selecting(self):
        """登录前必须先确保账号列表可见，否则会卡在"上次登录账号"直达页。"""
        self.assertIn('def _ensure_account_list_visible(self, account_key):', self.source)
        self.assertIn('Labels.switch_account', self.source)
        # 选号入口在调用 RoutineTask 登录前先判定账号框；更新重启重试时也
        # 会重走这一步，因此判定逻辑放在 _login_target_account 而不是 _login_step。
        login_pos = self.source.index('def _login_target_account(self, account_key):')
        ensure_pos = self.source.index('self._ensure_account_list_visible(account_key)', login_pos)
        target_pos = self.source.index('RoutineTask._login_target_account(self, account_key)', login_pos)
        self.assertLess(login_pos, ensure_pos)
        self.assertLess(ensure_pos, target_pos)
        # 目标账号已在列表里就直接返回，避免每次都点切换账号
        self.assertIn('if any(account_key_from_ocr(text) == account_key for text in items):\n                return', self.source)

    def test_step_status_tracked_for_ui(self):
        """每步状态必须实时写进 info，供任务监控页展示进度。"""
        self.assertIn("self.step_status = [", self.source)
        self.assertIn("'status': 'pending'", self.source)
        self.assertIn("self.info_set('步骤状态', self.step_status)", self.source)
        self.assertIn("entry['status'] = 'running'", self.source)  # 执行中
        self.assertIn("entry['status'] = 'failed'", self.source)
        self.assertIn("entry['status'] = 'success'", self.source)
        self.assertIn("entry['error'] = str(error)", self.source)  # 失败原因
        # running 必须在 _run_step 之前置位；失败/成功在之后
        run_pos = self.source.index('self._run_step_with_restart_retry(step_id, params)')
        self.assertLess(self.source.index("entry['status'] = 'running'"), run_pos)
        self.assertLess(run_pos, self.source.index("entry['status'] = 'success'"))
        self.assertIn('self._login_target_account(account_key)', self.source)

    def test_start_client_reuses_running_client(self):
        self.assertIn('client is already running; reusing it', self.source)
        self.assertIn('if not same_client:', self.source)
        self.assertIn('self.start_device()', self.source)

    def test_only_pc_client_windows_are_matched(self):
        """Cloud-game browser windows must never be auto-selected as the game."""
        src = Path('config.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        config = next(n.value for n in tree.body if isinstance(n, ast.Assign)
                      and any(getattr(t, 'id', None) == 'config' for t in n.targets))
        top_classes = []
        for node in ast.walk(config):
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if (isinstance(key, ast.Constant) and key.value == 'top_hwnd_class'
                            and isinstance(value, ast.List)):
                        top_classes.extend(ast.unparse(e) for e in value.elts)
        self.assertTrue(top_classes)
        self.assertFalse([v for v in top_classes if 'Cef' in v or 'Chrome' in v])

        # 云鸣潮(browser)作为可选设备保留（与上游一致），但默认设备与切换由
        # device_selection_patch 控制：默认 PC、不自动切换到云鸣潮/安卓。
        browser_keys = [key.value for node in ast.walk(config) if isinstance(node, ast.Dict)
                        for key in node.keys if isinstance(key, ast.Constant)
                        and isinstance(key.value, str) and key.value == 'browser']
        self.assertTrue(browser_keys, 'cloud game (browser) device must stay registered')
        patch_src = Path('src/device_selection_patch.py').read_text(encoding='utf-8')
        self.assertIn("'windows': 0", patch_src)
        self.assertIn("'browser': 1", patch_src)
        self.assertIn("'adb': 2", patch_src)


class TestRunTaskPerTaskConfig(unittest.TestCase):
    def test_every_task_reference_is_registered_in_sub_configs(self):
        from src.task.routine.FlowSteps import (
            NIGHTMARE_MODE_KEY, NIGHTMARE_TARGETS_KEY, NIGHTMARE_TASK_NAME,
            TASK_REFERENCES, visible_param_keys,
        )
        entry = ENTRIES_BY_ID['run_task']
        sub = entry.config_type['任务']['sub_configs']
        self.assertEqual(set(sub), set(TASK_REFERENCES))
        self.assertEqual(
            visible_param_keys(entry, {'任务': NIGHTMARE_TASK_NAME}),
            ['任务', NIGHTMARE_MODE_KEY, NIGHTMARE_TARGETS_KEY],
        )
        pairs = describe_params(entry, {
            '任务': NIGHTMARE_TASK_NAME,
            NIGHTMARE_MODE_KEY: '仅补日常声骸',
            NIGHTMARE_TARGETS_KEY: ['Nightmare Purification'],
        })
        self.assertEqual(
            pairs,
            ['任务 梦魇巢穴', '模式 仅补日常声骸', '刷取目标 梦魇聚落'],
        )
        nest_pairs = describe_params(entry, {
            '任务': NIGHTMARE_TASK_NAME,
            NIGHTMARE_MODE_KEY: '全部',
            NIGHTMARE_TARGETS_KEY: ['Nightmare Purification', 'Tacet Discord Nest'],
        })
        self.assertEqual(
            nest_pairs,
            ['任务 梦魇巢穴', '模式 全部', '刷取目标 梦魇聚落、残象聚落'],
        )
        sim_pairs = describe_params(entry, {
            '任务': '模拟领域',
            '材料': 'Shell Credit',
        })
        self.assertIn('材料 贝币', sim_pairs)
        echo_pickup_pairs = describe_params(entry, {
            '任务': '刷取声骸',
            '声骸拾取方式': 'Run in Circle',
        })
        self.assertIn('声骸拾取方式 转圈奔跑', echo_pickup_pairs)

    def test_flow_steps_role_dropdown_icons_and_labels(self):
        from src.task.routine.FlowSteps import (
            BOSS_CHALLENGE_NAME_KEY, ECHO_4C_BOSS_KEY, FARM_ECHO_PICKUP_KEY,
            FORGERY_WEAPON_KEY, GUIDE_ROLE_PARAM, SIMULATION_MATERIAL_KEY,
            TACET_ZONE_KEY, WEEKLY_BOSS_NAME_KEY,
        )
        ctype = ENTRIES_BY_ID['run_task'].config_type
        self.assertEqual(ctype[GUIDE_ROLE_PARAM]['type'], 'drop_down')
        self.assertIn('option_labels', ctype[GUIDE_ROLE_PARAM])
        self.assertIn('option_icons', ctype[GUIDE_ROLE_PARAM])
        for key in (
            SIMULATION_MATERIAL_KEY, ECHO_4C_BOSS_KEY,
            BOSS_CHALLENGE_NAME_KEY, WEEKLY_BOSS_NAME_KEY,
        ):
            self.assertIn('option_labels', ctype[key], key)
            self.assertIn('option_icons', ctype[key], key)
        for key in (TACET_ZONE_KEY, FORGERY_WEAPON_KEY):
            self.assertIn('option_icons', ctype[key], key)
        self.assertIn('option_labels', ctype[FARM_ECHO_PICKUP_KEY])

    def test_resolve_overrides_propagates_numeric_thresholds_only_when_enabled(self):
        from src.task.routine.FlowSteps import FLOW_BACKUP_CRYSTAL_MAX_KEY, FLOW_STAMINA_GAP_KEY
        # Enabled at flow level -> numeric values propagated
        self.assertEqual(
            resolve_routine_stamina_overrides(
                {FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_ON, FLOW_STAMINA_GAP_KEY: 99},
                {
                    FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_ON,
                    FLOW_STAMINA_GAP_KEY: 15,
                    FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_OFF,
                    FLOW_BACKUP_CRYSTAL_MAX_KEY: 20,
                },
            ),
            {
                FLOW_WAIT_STAMINA_KEY: True,
                FLOW_STAMINA_GAP_KEY: 15,
                FLOW_BACKUP_CRYSTAL_KEY: False,
            },
        )
        # Step level enabled with thresholds
        self.assertEqual(
            resolve_routine_stamina_overrides(
                {
                    FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_ON,
                    FLOW_STAMINA_GAP_KEY: 8,
                    FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_ON,
                    FLOW_BACKUP_CRYSTAL_MAX_KEY: 12,
                },
                default_flow_settings(),
            ),
            {
                FLOW_WAIT_STAMINA_KEY: True,
                FLOW_STAMINA_GAP_KEY: 8,
                FLOW_BACKUP_CRYSTAL_KEY: True,
                FLOW_BACKUP_CRYSTAL_MAX_KEY: 12,
            },
        )

    def test_custom_flow_forwards_farm_echo_extra_options_and_conditional_boss_level(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from src.task.CustomFlowTask import CustomFlowTask
        from src.task.FarmEchoTask import FarmEchoTask
        from src.task.routine.FlowSteps import (
            FARM_ECHO_BOSS_PROFILE_KEY, FARM_ECHO_COMBAT_WAIT_KEY,
            FARM_ECHO_LEVEL_KEY, FARM_ECHO_SKIP_ABSORB_KEY,
            FARM_ECHO_TASK_NAME, FARM_ECHO_TELEPORT_KEY, FARM_ECHO_TELEPORT_NONE,
        )
        observed = []
        echo_stub = SimpleNamespace(
            default_config={},
            config={'Boss Level': '80'},
        )
        runner = CustomFlowTask.__new__(CustomFlowTask)
        runner._executor = SimpleNamespace(
            config_folder='configs',
            get_task_by_class=lambda cls: echo_stub if cls is FarmEchoTask else None,
            get_all_tasks=lambda: [echo_stub],
        )
        runner._flow_account_key = None
        runner.set_flow_detail = Mock()
        runner.ensure_main = Mock()
        runner.tr = lambda msg, **kw: msg
        runner.run_task_by_class = Mock(side_effect=lambda _cls: observed.append(dict(echo_stub.config)))

        # Non-teleport mode omits Boss Level override
        runner._run_task_step({
            '任务': FARM_ECHO_TASK_NAME,
            FARM_ECHO_TELEPORT_KEY: FARM_ECHO_TELEPORT_NONE,
            FARM_ECHO_LEVEL_KEY: '50',
            FARM_ECHO_BOSS_PROFILE_KEY: 'Lorelei',
            FARM_ECHO_COMBAT_WAIT_KEY: 6,
            FARM_ECHO_SKIP_ABSORB_KEY: True,
        })
        self.assertEqual(observed[-1]['Boss'], 'Lorelei')
        self.assertEqual(observed[-1]['Combat Wait Time'], 6)
        self.assertTrue(observed[-1]['Skip Echo Absorb'])
        self.assertEqual(observed[-1]['Boss Level'], '80')

        # Teleport mode forwards Boss Level override and restores afterwards
        runner._run_task_step({
            '任务': FARM_ECHO_TASK_NAME,
            FARM_ECHO_TELEPORT_KEY: '讨伐强敌',
            FARM_ECHO_LEVEL_KEY: '50',
            FARM_ECHO_BOSS_PROFILE_KEY: 'Fenrico',
            FARM_ECHO_COMBAT_WAIT_KEY: 3,
            FARM_ECHO_SKIP_ABSORB_KEY: False,
        })
        self.assertEqual(observed[-1]['Boss Level'], '50')
        self.assertEqual(observed[-1]['Boss'], 'Fenrico')
        self.assertEqual(echo_stub.config['Boss Level'], '80')

    def test_nested_sub_configs_for_farm_echo_visibility(self):
        from src.task.routine.FlowSteps import (
            FARM_ECHO_LEVEL_KEY, FARM_ECHO_PICKUP_KEY, FARM_ECHO_REPEAT_KEY,
            FARM_ECHO_SERIAL_KEY, FARM_ECHO_TASK_NAME, FARM_ECHO_TELEPORT_KEY,
            FARM_ECHO_TELEPORT_NONE, visible_param_keys,
        )
        entry = ENTRIES_BY_ID['run_task']
        hidden = visible_param_keys(entry, {
            '任务': FARM_ECHO_TASK_NAME,
            FARM_ECHO_TELEPORT_KEY: FARM_ECHO_TELEPORT_NONE,
        })
        self.assertNotIn(FARM_ECHO_SERIAL_KEY, hidden)
        self.assertNotIn(FARM_ECHO_LEVEL_KEY, hidden)
        self.assertIn(FARM_ECHO_PICKUP_KEY, hidden)
        self.assertIn(FARM_ECHO_REPEAT_KEY, hidden)

        shown = visible_param_keys(entry, {
            '任务': FARM_ECHO_TASK_NAME,
            FARM_ECHO_TELEPORT_KEY: '特殊梦魇',
        })
        self.assertIn(FARM_ECHO_SERIAL_KEY, shown)
        self.assertIn(FARM_ECHO_LEVEL_KEY, shown)

    def test_qt_custom_flow_dialog_shows_nightmare_and_tacet_sub_configs(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication, QWidget
        app = QApplication.instance() or QApplication([])
        from types import SimpleNamespace
        from src.gui.CustomFlowDialog import CustomFlowDialog

        with tempfile.TemporaryDirectory() as folder:
            FlowStepStore(folder).save({
                DEFAULT_FLOW_NAME: [{'id': 'run_task', 'enabled': True, 'params': {'任务': '梦魇巢穴'}}],
            })
            fake_task = SimpleNamespace(
                executor=SimpleNamespace(config_folder=folder),
                config={FLOW_SELECTOR: DEFAULT_FLOW_NAME},
                config_type={FLOW_SELECTOR: {'type': 'drop_down', 'options': [DEFAULT_FLOW_NAME]}},
                config_type_for=lambda step_id: entry_config_type(step_id, accounts=[], plans=['默认']),
                tr=lambda s: s,
            )
            parent = QWidget()
            dlg = CustomFlowDialog(parent, fake_task)
            visible_rows = [
                k for k, w in dlg._form.config_widget_by_key.items() if not w.isHidden()
            ]
            self.assertEqual(visible_rows, ['任务', '模式', '刷取目标'])

            # Switching task dynamically updates visible options to Tacet Suppression.
            task_editor = dlg._form.config_widget_by_key['任务']
            task_editor.combo_box.setCurrentIndex(task_editor.options.index('无音清剿'))
            app.processEvents()
            tacet_rows = [
                k for k, w in dlg._form.config_widget_by_key.items() if not w.isHidden()
            ]
            self.assertEqual(tacet_rows, ['任务', '无音区', '自动选择最新副本', '刷取次数'])
            dlg.deleteLater()
            parent.deleteLater()
            app.processEvents()

    def test_start_client_does_not_reuse_dead_window_and_skips_server_steps_on_failure(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from src.task.CustomFlowTask import CustomFlowTask

        # 1) _start_client ignores stale exe_full_path when hwnd_window is dead (exists=False, hwnd=0)
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.tr = lambda s: s
        flow.log_info = Mock()
        flow.log_warning = Mock()
        flow.sleep_unattended = Mock()
        flow._graceful_stop_client = Mock()
        flow._game_window_connected = Mock(return_value=False)
        flow.start_device = Mock(return_value=True)
        flow._wait_for_login_or_main = Mock()

        dead_hwnd = SimpleNamespace(exists=False, hwnd=0, exe_full_path=r'D:\WW\Client\Wuthering Waves.exe')
        fake_dm = SimpleNamespace(hwnd_window=dead_hwnd, stop_hwnd=Mock(), do_refresh=Mock())
        with patch('Mon.og', SimpleNamespace(device_manager=fake_dm)), \
             patch('config.configured_client_path', return_value=r'D:\WW\Client\Wuthering Waves.exe'), \
             patch('config.get_current_server', return_value=SERVER_CN), \
             patch('config.set_server_override'), \
             patch('src.device_selection_patch._client_dir_matches_target', return_value=True), \
             patch('src.ak_accel_patch.ensure_accelerated_for_server'):
            CustomFlowTask._start_client(flow, SERVER_CN)

        fake_dm.stop_hwnd.assert_called_once()
        flow._graceful_stop_client.assert_not_called()
        flow.start_device.assert_called_once()

        # 2) start_game failure skips login / switch_account / run_task / exit_game on that server,
        #    and resumes only at the next start_game / ak_stop / exit_app boundary.
        with tempfile.TemporaryDirectory() as folder:
            steps = [
                {'id': 'start_game', 'enabled': True, 'params': {'服务器': SERVER_CN}},
                {'id': 'login', 'enabled': True, 'params': {'账号来源': ACCOUNT_SOURCE_SELECT, '选择账号': 'a', '服务器': SERVER_CN}},
                {'id': 'run_task', 'enabled': True, 'params': {'任务': ROUTINE_TASK_NAME}},
                {'id': 'switch_account', 'enabled': True, 'params': {'账号来源': ACCOUNT_SOURCE_SELECT, '选择账号': 'b', '服务器': SERVER_CN}},
                {'id': 'exit_game', 'enabled': True, 'params': {}},
                {'id': 'start_game', 'enabled': True, 'params': {'服务器': SERVER_GLOBAL}},
                {'id': 'login', 'enabled': True, 'params': {'账号来源': ACCOUNT_SOURCE_SELECT, '选择账号': 'c', '服务器': SERVER_GLOBAL}},
                {'id': 'exit_app', 'enabled': True, 'params': {}},
            ]
            FlowStepStore(folder).save({DEFAULT_FLOW_NAME: steps})
            runner = CustomFlowTask.__new__(CustomFlowTask)
            runner.config = {FLOW_SELECTOR: DEFAULT_FLOW_NAME}
            runner._executor = SimpleNamespace(config_folder=folder, get_all_tasks=lambda: [])
            runner.tr = lambda s: s
            runner.log_info = Mock()
            runner.log_warning = Mock()
            runner.log_error = Mock()
            runner.info_set = Mock()
            runner.screenshot = Mock()
            runner.ensure_main = Mock()
            runner._game_window_connected = Mock(return_value=False)

            executed = []

            def run_step(step_id, params):
                executed.append(step_id)
                if step_id == 'start_game' and params.get('服务器') == SERVER_CN:
                    raise RuntimeError('boom')

            runner._run_step_with_restart_retry = Mock(side_effect=run_step)
            with patch('src.task.CustomFlowTask.WWOneTimeTask.run', Mock()), \
                 patch('src.schedule_runtime.scheduled_plan_for', return_value=None), \
                 patch('config.set_server_override'):
                CustomFlowTask.run(runner)

            self.assertEqual(executed, ['start_game', 'start_game', 'login', 'exit_app'])
            self.assertEqual(
                [status for _, status, _ in runner.results],
                ['failed', 'skipped', 'skipped', 'skipped', 'skipped', 'success', 'success', 'success'],
            )


class TestFlowAndStepStaminaPolicy(unittest.TestCase):
    def test_resolve_overrides_precedence_matrix(self):
        # 1. 工作流与步骤都跟随 -> 空覆写（完全走全局配置）
        self.assertEqual(
            resolve_routine_stamina_overrides(
                {FLOW_WAIT_STAMINA_KEY: STAMINA_STEP_POLICY_FOLLOW, FLOW_BACKUP_CRYSTAL_KEY: STAMINA_STEP_POLICY_FOLLOW},
                {FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_FOLLOW, FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_FOLLOW},
            ),
            {},
        )
        # 2. 工作流开启/关闭覆盖全局
        self.assertEqual(
            resolve_routine_stamina_overrides(
                {FLOW_WAIT_STAMINA_KEY: STAMINA_STEP_POLICY_FOLLOW, FLOW_BACKUP_CRYSTAL_KEY: STAMINA_STEP_POLICY_FOLLOW},
                {FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_ON, FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_OFF},
            ),
            {FLOW_WAIT_STAMINA_KEY: True, FLOW_BACKUP_CRYSTAL_KEY: False},
        )
        # 3. 自定义任务流显式设置优先级高于工作流内具体步骤
        self.assertEqual(
            resolve_routine_stamina_overrides(
                {FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_OFF, FLOW_BACKUP_CRYSTAL_KEY: STAMINA_STEP_POLICY_FOLLOW},
                {FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_ON, FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_ON},
            ),
            {FLOW_WAIT_STAMINA_KEY: True, FLOW_BACKUP_CRYSTAL_KEY: True},
        )
        # 4. 混合：工作流跟随全局，单步单独覆写
        self.assertEqual(
            resolve_routine_stamina_overrides(
                {FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_ON},
                default_flow_settings(),
            ),
            {FLOW_WAIT_STAMINA_KEY: True},
        )

    def test_flow_settings_store_roundtrip_and_pruning(self):
        with tempfile.TemporaryDirectory() as folder:
            store = FlowStepStore(folder)
            # 缺失文件回退默认
            self.assertEqual(store.settings_for('流程A'), default_flow_settings())
            # 损坏 JSON 回退默认
            store.settings_path.write_text('{bad json', encoding='utf-8')
            self.assertEqual(store.load_settings(['流程A']), {'流程A': default_flow_settings()})

            # 保存并按有效流程列表裁剪已删流程
            saved = store.save_settings(
                {
                    '流程A': {FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_OFF, FLOW_BACKUP_CRYSTAL_KEY: '非法值'},
                    '已删除流程': {FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_ON},
                },
                flow_names=['流程A', '流程B'],
            )
            from src.task.routine.FlowSteps import FLOW_BACKUP_CRYSTAL_MAX_KEY, FLOW_STAMINA_GAP_KEY
            self.assertEqual(
                saved,
                {
                    '流程A': {
                        FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_OFF,
                        FLOW_STAMINA_GAP_KEY: 10,
                        FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_FOLLOW,
                        FLOW_BACKUP_CRYSTAL_MAX_KEY: 5,
                        FLOW_EXIT_AFTER_KEY: False,
                    },
                    '流程B': default_flow_settings(),
                },
            )
            self.assertEqual(store.settings_for('流程A')[FLOW_WAIT_STAMINA_KEY], STAMINA_POLICY_OFF)
            # CustomFlows.json 格式不受影响
            flows = store.load()
            self.assertIn(DEFAULT_FLOW_NAME, flows)

    def test_describe_params_hides_step_follow_and_shows_explicit(self):
        entry = ENTRIES_BY_ID['run_task']
        default_text = describe_params(entry, {
            '任务': ROUTINE_TASK_NAME,
            ROUTINE_PLAN_KEY: '默认',
            FLOW_WAIT_STAMINA_KEY: STAMINA_STEP_POLICY_FOLLOW,
            FLOW_BACKUP_CRYSTAL_KEY: STAMINA_STEP_POLICY_FOLLOW,
        })
        self.assertFalse(any(FLOW_WAIT_STAMINA_KEY in p for p in default_text))
        self.assertFalse(any(FLOW_BACKUP_CRYSTAL_KEY in p for p in default_text))

        explicit_text = describe_params(entry, {
            '任务': ROUTINE_TASK_NAME,
            ROUTINE_PLAN_KEY: '默认',
            FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_OFF,
            FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_ON,
        })
        self.assertIn(f'{FLOW_WAIT_STAMINA_KEY} {STAMINA_POLICY_OFF}', explicit_text)
        self.assertIn(f'{FLOW_BACKUP_CRYSTAL_KEY} {STAMINA_POLICY_ON}', explicit_text)

    def test_custom_flow_task_applies_and_restores_routine_stamina_overrides(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from src.task.CustomFlowTask import CustomFlowTask
        from src.task.RoutineTask import RoutineTask

        with tempfile.TemporaryDirectory() as folder:
            routine = RoutineTask.__new__(RoutineTask)
            routine.config = {
                'Routine Plan': '默认',
                FLOW_WAIT_STAMINA_KEY: False,
                FLOW_BACKUP_CRYSTAL_KEY: False,
            }
            routine.default_config = dict(routine.config)
            observed = {}

            def fake_run_plan(plan):
                observed['plan'] = plan
                observed['wait'] = routine.config[FLOW_WAIT_STAMINA_KEY]
                observed['backup'] = routine.config[FLOW_BACKUP_CRYSTAL_KEY]

            routine.run_selected_plan = Mock(side_effect=fake_run_plan)

            runner = CustomFlowTask.__new__(CustomFlowTask)
            runner._executor = SimpleNamespace(
                config_folder=folder,
                get_task_by_class=lambda cls: routine if cls is RoutineTask else None,
                get_all_tasks=lambda: [routine],
            )
            runner._flow_account_key = None
            runner._active_flow_settings = {
                FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_ON,
                FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_ON,
            }
            runner.set_flow_detail = Mock()
            runner.log_info = Mock()
            runner.info_set = Mock()
            runner.info = {}
            runner.ensure_main = Mock()
            runner.tr = lambda msg, **kw: msg

            with patch('src.task.CustomFlowTask.routine_plan_options', return_value=['默认']):
                CustomFlowTask._run_step(runner, 'run_task', {
                    '任务': ROUTINE_TASK_NAME,
                    ROUTINE_PLAN_KEY: '默认',
                    FLOW_WAIT_STAMINA_KEY: STAMINA_STEP_POLICY_FOLLOW,
                    FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_OFF,
                })

            self.assertEqual(observed, {'plan': '默认', 'wait': True, 'backup': True})
            # 执行完毕后必须恢复 RoutineTask 全局配置
            self.assertFalse(routine.config[FLOW_WAIT_STAMINA_KEY])
            self.assertFalse(routine.config[FLOW_BACKUP_CRYSTAL_KEY])

    def test_custom_flow_settings_in_protected_configs(self):
        from src.config_migration import PROTECTED_CONFIGS
        self.assertIn('CustomFlowSettings', PROTECTED_CONFIGS)

    def test_schedule_override_wins_over_step_and_flow(self):
        resolved = resolve_routine_stamina_overrides(
            step_params={
                FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_ON,
                FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_OFF,
            },
            flow_settings={
                FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_ON,
                FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_OFF,
            },
            schedule_overrides={
                FLOW_WAIT_STAMINA_KEY: False,
                FLOW_BACKUP_CRYSTAL_KEY: True,
            },
        )
        self.assertEqual(resolved, {
            FLOW_WAIT_STAMINA_KEY: False,
            FLOW_BACKUP_CRYSTAL_KEY: True,
        })
        # 未指定的计划任务项继续回退到步骤/工作流
        partial = resolve_routine_stamina_overrides(
            step_params={FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_ON},
            flow_settings={FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_OFF},
            schedule_overrides={FLOW_WAIT_STAMINA_KEY: False},
        )
        self.assertEqual(partial, {
            FLOW_WAIT_STAMINA_KEY: False,
            FLOW_BACKUP_CRYSTAL_KEY: False,
        })

    def test_custom_flow_task_applies_schedule_stamina_overrides(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from src.task.CustomFlowTask import CustomFlowTask
        from src.task.RoutineTask import RoutineTask

        with tempfile.TemporaryDirectory() as folder:
            routine = RoutineTask.__new__(RoutineTask)
            routine.config = {
                'Routine Plan': '默认',
                FLOW_WAIT_STAMINA_KEY: False,
                FLOW_BACKUP_CRYSTAL_KEY: False,
            }
            routine.default_config = dict(routine.config)
            observed = {}

            def fake_run_plan(plan):
                observed['wait'] = routine.config[FLOW_WAIT_STAMINA_KEY]
                observed['backup'] = routine.config[FLOW_BACKUP_CRYSTAL_KEY]

            routine.run_selected_plan = Mock(side_effect=fake_run_plan)

            runner = CustomFlowTask.__new__(CustomFlowTask)
            runner._executor = SimpleNamespace(
                config_folder=folder,
                get_task_by_class=lambda cls: routine if cls is RoutineTask else None,
                get_all_tasks=lambda: [routine],
            )
            runner._flow_account_key = None
            runner._active_flow_settings = {
                FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_OFF,
                FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_OFF,
            }
            runner.set_flow_detail = Mock()
            runner.log_info = Mock()
            runner.info_set = Mock()
            runner.info = {}
            runner.ensure_main = Mock()
            runner.tr = lambda msg, **kw: msg

            with patch('src.task.CustomFlowTask.routine_plan_options', return_value=['默认']), \
                 patch('src.schedule_runtime.scheduled_stamina_overrides',
                       return_value={FLOW_WAIT_STAMINA_KEY: True}):
                CustomFlowTask._run_step(runner, 'run_task', {
                    '任务': ROUTINE_TASK_NAME,
                    ROUTINE_PLAN_KEY: '默认',
                    FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_OFF,
                    FLOW_BACKUP_CRYSTAL_KEY: STAMINA_STEP_POLICY_FOLLOW,
                })

            self.assertEqual(observed, {'wait': True, 'backup': False})
            self.assertFalse(routine.config[FLOW_WAIT_STAMINA_KEY])
            self.assertFalse(routine.config[FLOW_BACKUP_CRYSTAL_KEY])

    def test_custom_flow_dialog_global_settings_panel_saves_and_resets(self):
        from types import SimpleNamespace
        from PySide6.QtWidgets import QApplication, QWidget
        from src.gui.CustomFlowDialog import CustomFlowDialog

        QApplication.instance() or QApplication([])
        parent = QWidget()
        with tempfile.TemporaryDirectory() as folder:
            task = SimpleNamespace(
                executor=SimpleNamespace(config_folder=folder),
                config={FLOW_SELECTOR: DEFAULT_FLOW_NAME, 'Exit After Task': False},
                default_config={FLOW_SELECTOR: DEFAULT_FLOW_NAME, 'Exit After Task': False},
                config_description={'Exit After Task': 'exit'},
                config_type={FLOW_SELECTOR: {'type': 'drop_down', 'options': [DEFAULT_FLOW_NAME]}},
                tr=lambda s: s,
                config_type_for=lambda step_id: {},
            )
            dlg = CustomFlowDialog(parent, task)
            dlg._select_global_settings()
            self.assertTrue(dlg._showing_global)
            self.assertEqual(dlg.step_title.text(), '整体设置')
            self.assertFalse(dlg.delete_step_button.isEnabled())

            dlg._form.config[FLOW_WAIT_STAMINA_KEY] = STAMINA_POLICY_ON
            dlg._form.config[FLOW_EXIT_AFTER_KEY] = True
            self.assertTrue(dlg.validate())
            saved = FlowStepStore(folder).settings_for(DEFAULT_FLOW_NAME)
            self.assertEqual(saved[FLOW_WAIT_STAMINA_KEY], STAMINA_POLICY_ON)
            self.assertTrue(saved[FLOW_EXIT_AFTER_KEY])
            # 整体设置按任务流隔离保存，不再写入共享 task.config
            self.assertFalse(task.config[FLOW_EXIT_AFTER_KEY])

            dlg._reset_step()
            self.assertEqual(
                dlg.flow_settings[DEFAULT_FLOW_NAME],
                default_flow_settings(),
            )
            self.assertFalse(dlg.flow_settings[DEFAULT_FLOW_NAME][FLOW_EXIT_AFTER_KEY])

    def test_custom_flow_dialog_isolates_exit_after_per_flow_and_runtime_honors_it(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from PySide6.QtWidgets import QApplication, QWidget
        from src.gui.CustomFlowDialog import CustomFlowDialog
        from src.task.CustomFlowTask import CustomFlowTask

        QApplication.instance() or QApplication([])
        parent = QWidget()
        with tempfile.TemporaryDirectory() as folder:
            store = FlowStepStore(folder)
            store.save({'流程A': default_items(), '流程B': default_items()})
            task = SimpleNamespace(
                executor=SimpleNamespace(config_folder=folder),
                config={FLOW_SELECTOR: '流程A', FLOW_EXIT_AFTER_KEY: False},
                default_config={FLOW_SELECTOR: DEFAULT_FLOW_NAME, FLOW_EXIT_AFTER_KEY: False},
                config_description={FLOW_EXIT_AFTER_KEY: 'exit'},
                config_type={FLOW_SELECTOR: {'type': 'drop_down', 'options': ['流程A', '流程B']}},
                tr=lambda s: s,
                config_type_for=lambda step_id: {},
            )
            dlg = CustomFlowDialog(parent, task)
            dlg._select_global_settings()
            dlg._form.config[FLOW_EXIT_AFTER_KEY] = True

            dlg.flow_combo.setCurrentText('流程B')
            dlg._flow_changed('流程B')
            self.assertFalse(dlg._form.config[FLOW_EXIT_AFTER_KEY])
            self.assertTrue(dlg.validate())

            reloaded = FlowStepStore(folder)
            self.assertTrue(reloaded.settings_for('流程A')[FLOW_EXIT_AFTER_KEY])
            self.assertFalse(reloaded.settings_for('流程B')[FLOW_EXIT_AFTER_KEY])

            # 运行流程B 不退出，运行流程A 才退出；且 CLI -e (exit_after_task=True) 仍优先
            runner = CustomFlowTask.__new__(CustomFlowTask)
            runner._executor = SimpleNamespace(config_folder=folder)
            runner.config = {FLOW_SELECTOR: '流程B', FLOW_EXIT_AFTER_KEY: False}
            runner.default_config = {FLOW_SELECTOR: DEFAULT_FLOW_NAME, FLOW_EXIT_AFTER_KEY: False}
            runner.exit_after_task = False
            runner.log_info = Mock()
            runner.info_set = Mock()
            runner.tr = lambda s: s
            with patch('src.task.CustomFlowTask.WWOneTimeTask.run'), \
                 patch('src.schedule_runtime.scheduled_plan_for', return_value=None), \
                 patch.object(CustomFlowTask, '_run_step_with_restart_retry'):
                runner.run()
                self.assertFalse(runner.exit_after_task)

                runner.config[FLOW_SELECTOR] = '流程A'
                runner.exit_after_task = False
                runner.run()
                self.assertTrue(runner.exit_after_task)

                runner.config[FLOW_SELECTOR] = '流程B'
                runner.exit_after_task = True
                runner.run()
                self.assertTrue(runner.exit_after_task)

    def test_four_level_stamina_priority_end_to_end(self):
        """验证优先级: 计划任务 > 自定义任务流 > 日常一条龙 > 对应具体任务流。"""
        from types import SimpleNamespace
        from unittest.mock import Mock
        from src.task.CustomFlowTask import CustomFlowTask
        from src.task.RoutineTask import RoutineTask
        from src.task.routine.RoutinePlans import RoutinePlanStore, default_items as default_plan_items

        with tempfile.TemporaryDirectory() as folder:
            RoutinePlanStore(folder).save({'默认': default_plan_items()})
            RoutinePlanStore(folder).save_settings({
                '默认': {
                    FLOW_WAIT_STAMINA_KEY: False,
                    FLOW_BACKUP_CRYSTAL_KEY: True,
                }
            }, plan_names=['默认'])

            routine = RoutineTask.__new__(RoutineTask)
            routine._executor = SimpleNamespace(config_folder=folder)
            routine.config = {
                'Routine Plan': '默认',
                FLOW_WAIT_STAMINA_KEY: False,
                FLOW_BACKUP_CRYSTAL_KEY: False,
            }
            routine.default_config = dict(routine.config)

            tacet = SimpleNamespace(
                _routine_wait_stamina=False,
                _routine_use_backup_crystal=False,
                _routine_stamina_gap=10,
                _routine_stamina_single_run=False,
                _routine_backup_crystal_max=5,
                config={},
                default_config={},
                ensure_main=Mock(),
                wait_in_team_and_world=Mock(),
            )
            observed_tacet = {}

            def fake_farm_tacet(max_runs=0):
                observed_tacet['wait'] = tacet._routine_wait_stamina
                observed_tacet['backup'] = tacet._routine_use_backup_crystal

            tacet.farm_tacet = Mock(side_effect=fake_farm_tacet)

            runner = CustomFlowTask.__new__(CustomFlowTask)
            runner._executor = SimpleNamespace(
                config_folder=folder,
                get_task_by_class=lambda cls: routine if cls is RoutineTask else tacet,
                get_all_tasks=lambda: [routine, tacet],
            )
            runner._flow_account_key = None
            runner._active_flow_settings = {
                FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_ON,
                FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_FOLLOW,
            }
            runner.set_flow_detail = Mock()
            runner.log_info = Mock()
            runner.info_set = Mock()
            runner.info = {}
            runner.ensure_main = Mock()
            runner.tr = lambda msg, **kw: msg

            # 无计划任务覆盖时：wait 取自定义任务流(ON -> True)，backup 跟随日常一条龙对应计划(True)
            with patch('src.schedule_runtime.scheduled_stamina_overrides', return_value={}):
                CustomFlowTask._run_step(runner, 'run_task', {'任务': '无音清剿', '刷取次数': 0})
            self.assertEqual(observed_tacet, {'wait': True, 'backup': True})

            # 有计划任务覆盖时：计划任务(False, False) 压倒自定义任务流和日常一条龙
            with patch('src.schedule_runtime.scheduled_stamina_overrides',
                       return_value={FLOW_WAIT_STAMINA_KEY: False, FLOW_BACKUP_CRYSTAL_KEY: False}):
                CustomFlowTask._run_step(runner, 'run_task', {'任务': '无音清剿', '刷取次数': 0})
            self.assertEqual(observed_tacet, {'wait': False, 'backup': False})


if __name__ == '__main__':
    unittest.main()
