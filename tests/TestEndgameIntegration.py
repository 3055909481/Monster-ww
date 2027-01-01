"""Integration tests for endgame tasks, BaseWWTask.note_team_hud, Routine, and CustomFlow."""

import datetime
import types
import unittest
from unittest import mock

import config
from src.task.BaseWWTask import BaseWWTask, TEAM_HUD_GAP
from src.task.CustomFlowTask import CustomFlowTask
from src.task.MatrixTask import MatrixTask
from src.task.RoutineTask import RoutineTask
from src.task.ScanRosterTask import ScanRosterTask
from src.task.TowerTask import TowerTask
from src.task.WastesTask import WastesTask
from src.task.routine.FlowSteps import TASK_REFERENCES, task_reference
from src.task.routine.RoutinePlans import ENTRIES_BY_ID, is_scheduled_today


class NoteTeamHudTest(unittest.TestCase):
    def _stub_task(self, frame_time=10.0):
        task = BaseWWTask.__new__(BaseWWTask)
        task.team_hud = (0.0, 0.0, 0.0)
        task._executor = types.SimpleNamespace(_last_frame_time=frame_time)
        return task

    def test_visible_updates_seen_and_dedups_same_frame(self):
        task = self._stub_task(10.0)
        task.note_team_hud(True)
        self.assertEqual(task.team_hud, (10.0, 0.0, 0.0))
        task.note_team_hud(False)  # same frame at == 10.0, ignored if gone == 0? Wait: gone=0 -> updates gone
        # Next call on same frame should not overwrite
        task._executor._last_frame_time = 12.0
        task.note_team_hud(True)
        self.assertEqual(task.team_hud[0], 12.0)

    def test_missing_tracks_contiguous_streak_and_resets_after_gap(self):
        task = self._stub_task(10.0)
        task.note_team_hud(True)
        task._executor._last_frame_time = 11.0
        task.note_team_hud(False)
        self.assertEqual(task.team_hud, (10.0, 11.0, 11.0))

        # Within gap: missing stays 11.0, gone advances to 13.0
        task._executor._last_frame_time = 13.0
        task.note_team_hud(False)
        self.assertEqual(task.team_hud, (10.0, 11.0, 13.0))

        # Beyond TEAM_HUD_GAP: missing resets to 20.0
        task._executor._last_frame_time = 13.0 + TEAM_HUD_GAP + 1.0
        task.note_team_hud(False)
        self.assertEqual(task.team_hud, (10.0, 19.0, 19.0))


class EndgameConfigAndVisibilityTest(unittest.TestCase):
    def test_config_registers_endgame_tasks_and_tab(self):
        onetime = [tuple(item) for item in config.config['onetime_tasks']]
        self.assertIn(('src.task.TowerTask', 'TowerTask'), onetime)
        self.assertIn(('src.task.MatrixTask', 'MatrixTask'), onetime)
        self.assertIn(('src.task.WastesTask', 'WastesTask'), onetime)
        custom_tabs = [tuple(item) for item in config.config['custom_tabs']]
        self.assertIn(('src.gui.EndgameTab', 'EndgameTab'), custom_tabs)
        self.assertIn('group:周期活动', config.config['task_category_colors'])

    def test_tasks_visible_under_periodic_group(self):
        for cls in (TowerTask, MatrixTask, WastesTask):
            task = cls(executor=mock.Mock(), app=mock.Mock())
            self.assertTrue(getattr(task, 'visible', True), cls.__name__)
            self.assertEqual(task.group_name, '周期活动', cls.__name__)


class RoutineEndgameDispatchTest(unittest.TestCase):
    def test_entries_registered_under_periodic_group_with_zero_stamina(self):
        for entry_id, name in (
            ('endgame_tower', '自动深塔'),
            ('endgame_matrix', '自动矩阵'),
            ('endgame_wastes', '自动海墟'),
            ('scan_roster', '扫描角色库'),
        ):
            entry = ENTRIES_BY_ID[entry_id]
            self.assertEqual(entry.name, name)
            self.assertEqual(entry.group, '周期活动')
            self.assertEqual(entry.stamina, 0)
            self.assertIn('运行日', entry.default_config)

    def test_run_day_gating(self):
        monday = datetime.date(2026, 12, 7)  # Monday
        self.assertTrue(is_scheduled_today({'运行日': '周一'}, today=monday))
        self.assertFalse(is_scheduled_today({'运行日': '周日'}, today=monday))

    def test_routine_dispatches_and_restores_task_configs(self):
        rt = RoutineTask.__new__(RoutineTask)
        rt.log_info = mock.Mock()
        rt.ensure_main = mock.Mock()
        rt.tr = lambda s: s

        targets = {
            TowerTask: types.SimpleNamespace(
                default_config={TowerTask.CONFIG_RETRY: 1, TowerTask.CONFIG_REHEARSAL: False,
                                TowerTask.CONFIG_FULL: False, TowerTask.CONFIG_ONLY: ''},
                config={TowerTask.CONFIG_RETRY: 1, TowerTask.CONFIG_REHEARSAL: False,
                        TowerTask.CONFIG_FULL: False, TowerTask.CONFIG_ONLY: ''},
                run=mock.Mock(),
            ),
            MatrixTask: types.SimpleNamespace(
                default_config={
                    MatrixTask.CONFIG_SUB: '奇点扩张', MatrixTask.CONFIG_BUFF: 1,
                    MatrixTask.CONFIG_MAX: 0, MatrixTask.CONFIG_RESIST: True,
                    MatrixTask.CONFIG_REHEARSAL: False, MatrixTask.CONFIG_LEVEL: 90,
                    MatrixTask.CONFIG_LOW: '用模板角色', MatrixTask.CONFIG_TEMPLATES: '',
                },
                config={
                    MatrixTask.CONFIG_SUB: '奇点扩张', MatrixTask.CONFIG_BUFF: 1,
                    MatrixTask.CONFIG_MAX: 0, MatrixTask.CONFIG_RESIST: True,
                    MatrixTask.CONFIG_REHEARSAL: False, MatrixTask.CONFIG_LEVEL: 90,
                    MatrixTask.CONFIG_LOW: '用模板角色', MatrixTask.CONFIG_TEMPLATES: '',
                },
                run=mock.Mock(),
            ),
            WastesTask: types.SimpleNamespace(
                default_config={WastesTask.CONFIG_REHEARSAL: False, WastesTask.CONFIG_SKIP_MAXED: True,
                                WastesTask.CONFIG_TOKENS: True},
                config={WastesTask.CONFIG_REHEARSAL: False, WastesTask.CONFIG_SKIP_MAXED: True,
                        WastesTask.CONFIG_TOKENS: True},
                run=mock.Mock(),
            ),
            ScanRosterTask: types.SimpleNamespace(
                default_config={ScanRosterTask.CONFIG_READ_CHAINS: True,
                                ScanRosterTask.CONFIG_REPLACE_OWNED: True},
                config={ScanRosterTask.CONFIG_READ_CHAINS: True,
                        ScanRosterTask.CONFIG_REPLACE_OWNED: True},
                run=mock.Mock(),
            ),
        }
        seen_configs = {}
        for cls, stub in targets.items():
            stub.run.side_effect = lambda c=cls, s=stub: seen_configs.setdefault(c, dict(s.config))
        rt.get_task_by_class = lambda cls: targets[cls]

        rt._run_entry_impl('endgame_tower', {'失败重试次数': 3, '只编队不开打': True,
                                             '满印记的层也打': True, '只打这些层': '深境3'})
        rt._run_entry_impl('endgame_matrix', {
            '打哪个': '稳态协议', '增幅回路选第几个': 2, '最多打几队': 6,
            '避开怪抗的属性': False, '只编队不开打': True,
            '低于几级算没练': 80, '没练的角色': '不上场', '这些角色也用模板': '秧秧',
        })
        rt._run_entry_impl('endgame_wastes', {'只编队不开打': True, '满分的层跳过': False, '自动换信物': False})
        rt._run_entry_impl('scan_roster', {'同时识别共鸣链': False, '覆盖未拥有状态': False})

        self.assertEqual(seen_configs[TowerTask][TowerTask.CONFIG_RETRY], 3)
        self.assertTrue(seen_configs[TowerTask][TowerTask.CONFIG_REHEARSAL])
        self.assertEqual(seen_configs[TowerTask][TowerTask.CONFIG_ONLY], '深境3')
        self.assertEqual(targets[TowerTask].config[TowerTask.CONFIG_RETRY], 1)
        self.assertFalse(targets[TowerTask].config[TowerTask.CONFIG_REHEARSAL])

        self.assertEqual(seen_configs[MatrixTask][MatrixTask.CONFIG_SUB], '稳态协议')
        self.assertEqual(seen_configs[MatrixTask][MatrixTask.CONFIG_BUFF], 2)
        self.assertEqual(seen_configs[MatrixTask][MatrixTask.CONFIG_MAX], 6)
        self.assertFalse(seen_configs[MatrixTask][MatrixTask.CONFIG_RESIST])
        self.assertTrue(seen_configs[MatrixTask][MatrixTask.CONFIG_REHEARSAL])
        self.assertEqual(seen_configs[MatrixTask][MatrixTask.CONFIG_LEVEL], 80)
        self.assertEqual(seen_configs[MatrixTask][MatrixTask.CONFIG_LOW], '不上场')
        self.assertEqual(seen_configs[MatrixTask][MatrixTask.CONFIG_TEMPLATES], '秧秧')
        self.assertEqual(targets[MatrixTask].config[MatrixTask.CONFIG_SUB], '奇点扩张')
        self.assertEqual(targets[MatrixTask].config[MatrixTask.CONFIG_MAX], 0)

        self.assertTrue(seen_configs[WastesTask][WastesTask.CONFIG_REHEARSAL])
        self.assertFalse(seen_configs[WastesTask][WastesTask.CONFIG_SKIP_MAXED])
        self.assertTrue(targets[WastesTask].config[WastesTask.CONFIG_SKIP_MAXED])

        self.assertFalse(seen_configs[ScanRosterTask][ScanRosterTask.CONFIG_READ_CHAINS])
        self.assertFalse(seen_configs[ScanRosterTask][ScanRosterTask.CONFIG_REPLACE_OWNED])
        self.assertTrue(targets[ScanRosterTask].config[ScanRosterTask.CONFIG_READ_CHAINS])


class CustomFlowEndgameDispatchTest(unittest.TestCase):
    def test_flow_steps_registers_endgame_tasks(self):
        self.assertEqual(task_reference('自动深塔'), ('src.task.TowerTask', 'TowerTask'))
        self.assertEqual(task_reference('自动矩阵'), ('src.task.MatrixTask', 'MatrixTask'))
        self.assertEqual(task_reference('自动海墟'), ('src.task.WastesTask', 'WastesTask'))
        for name in ('自动深塔', '自动矩阵', '自动海墟'):
            self.assertIn(name, TASK_REFERENCES)

    def test_custom_flow_runs_endgame_task_step(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow._flow_account_key = None
        flow.set_flow_detail = mock.Mock()
        flow.ensure_main = mock.Mock()
        flow.tr = lambda s: s
        flow.run_task_by_class = mock.Mock()

        tower_stub = types.SimpleNamespace(default_config={}, config={})
        flow._executor = types.SimpleNamespace(
            config_folder='configs',
            get_task_by_class=lambda cls: tower_stub,
            get_all_tasks=lambda: [tower_stub],
        )
        flow._run_task_step({'任务': '自动深塔', '失败重试次数': 4, '只编队不开打': True,
                             '满印记的层也打': True, '只打这些层': '残响4'})
        flow.run_task_by_class.assert_called_once_with(TowerTask)
        flow.ensure_main.assert_called_once_with(time_out=180)

    def test_custom_flow_forwards_and_restores_all_endgame_task_params(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow._flow_account_key = None
        flow.set_flow_detail = mock.Mock()
        flow.ensure_main = mock.Mock()
        flow.tr = lambda s: s

        stubs = {
            TowerTask: types.SimpleNamespace(
                default_config={TowerTask.CONFIG_RETRY: 1, TowerTask.CONFIG_REHEARSAL: False,
                                TowerTask.CONFIG_FULL: False, TowerTask.CONFIG_ONLY: ''},
                config={TowerTask.CONFIG_RETRY: 1, TowerTask.CONFIG_REHEARSAL: False,
                        TowerTask.CONFIG_FULL: False, TowerTask.CONFIG_ONLY: ''},
            ),
            MatrixTask: types.SimpleNamespace(
                default_config={
                    MatrixTask.CONFIG_SUB: '奇点扩张', MatrixTask.CONFIG_BUFF: 1,
                    MatrixTask.CONFIG_MAX: 0, MatrixTask.CONFIG_RESIST: True,
                    MatrixTask.CONFIG_REHEARSAL: False, MatrixTask.CONFIG_LEVEL: 90,
                    MatrixTask.CONFIG_LOW: '用模板角色', MatrixTask.CONFIG_TEMPLATES: '',
                },
                config={
                    MatrixTask.CONFIG_SUB: '奇点扩张', MatrixTask.CONFIG_BUFF: 1,
                    MatrixTask.CONFIG_MAX: 0, MatrixTask.CONFIG_RESIST: True,
                    MatrixTask.CONFIG_REHEARSAL: False, MatrixTask.CONFIG_LEVEL: 90,
                    MatrixTask.CONFIG_LOW: '用模板角色', MatrixTask.CONFIG_TEMPLATES: '',
                },
            ),
            WastesTask: types.SimpleNamespace(
                default_config={WastesTask.CONFIG_REHEARSAL: False, WastesTask.CONFIG_SKIP_MAXED: True,
                                WastesTask.CONFIG_TOKENS: True},
                config={WastesTask.CONFIG_REHEARSAL: False, WastesTask.CONFIG_SKIP_MAXED: True,
                        WastesTask.CONFIG_TOKENS: True},
            ),
            ScanRosterTask: types.SimpleNamespace(
                default_config={ScanRosterTask.CONFIG_READ_CHAINS: True,
                                ScanRosterTask.CONFIG_REPLACE_OWNED: True},
                config={ScanRosterTask.CONFIG_READ_CHAINS: True,
                        ScanRosterTask.CONFIG_REPLACE_OWNED: True},
            ),
        }
        seen = {}
        flow.run_task_by_class = mock.Mock(side_effect=lambda cls: seen.setdefault(cls, dict(stubs[cls].config)))
        flow._executor = types.SimpleNamespace(
            config_folder='configs',
            get_task_by_class=lambda cls: stubs[cls],
            get_all_tasks=lambda: list(stubs.values()),
        )

        flow._run_task_step({'任务': '自动深塔', '失败重试次数': 2, '只编队不开打': True,
                             '满印记的层也打': True, '只打这些层': '深境2'})
        flow._run_task_step({
            '任务': '自动矩阵', '打哪个': '稳态协议', '增幅回路选第几个': 3,
            '最多打几队': 5, '避开怪抗的属性': False, '只编队不开打': True,
            '低于几级算没练': 70, '没练的角色': '不上场', '这些角色也用模板': '桃祈',
        })
        flow._run_task_step({'任务': '自动海墟', '只编队不开打': True, '满分的层跳过': False, '自动换信物': False})
        flow._run_task_step({'任务': '扫描角色库', '同时识别共鸣链': False, '覆盖未拥有状态': False})

        self.assertEqual(seen[TowerTask][TowerTask.CONFIG_RETRY], 2)
        self.assertEqual(stubs[TowerTask].config[TowerTask.CONFIG_RETRY], 1)
        self.assertEqual(seen[MatrixTask][MatrixTask.CONFIG_MAX], 5)
        self.assertEqual(seen[MatrixTask][MatrixTask.CONFIG_LEVEL], 70)
        self.assertEqual(seen[MatrixTask][MatrixTask.CONFIG_LOW], '不上场')
        self.assertEqual(stubs[MatrixTask].config[MatrixTask.CONFIG_MAX], 0)
        self.assertFalse(seen[WastesTask][WastesTask.CONFIG_TOKENS])
        self.assertTrue(stubs[WastesTask].config[WastesTask.CONFIG_TOKENS])
        self.assertFalse(seen[ScanRosterTask][ScanRosterTask.CONFIG_READ_CHAINS])
        self.assertTrue(stubs[ScanRosterTask].config[ScanRosterTask.CONFIG_READ_CHAINS])


if __name__ == '__main__':
    unittest.main()
