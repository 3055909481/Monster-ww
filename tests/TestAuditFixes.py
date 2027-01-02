"""Comprehensive regression tests covering all 3 audit fix batches.

Covers:
  - Batch 1: ADB opt-in, manual refresh decoupling, stale ADB pruning,
    non-Windows capture cleanup, synchronous do_start resolution,
    HwndWindow browser guard, MuMu12 IPC option highlight, wrong-server
    PC attachment guard, stale PC preferred retention, PC->browser pre-switch,
    CustomFlowTask server/browser/hwnd cleanup, MultiAccountConfigTask alive check.
  - Batch 2: BOSS profile fixes, config-leak isolation (nightmare_nest,
    echo_4c, farm_echo), MainQuestTask._abort_on_stuck, MergeEchoTask fusion
    decoupling, CultivationTask stamina forwarding, portrait name summaries,
    CustomFlowTask._with_stamina_overrides ignoring hidden step params.
  - Batch 3: CustomFlowDialog & RoutinePlanDialog global-settings info tab,
    Row 0 selection clear on plan/flow switch, Chinese value formatting,
    TrainingGuideDialog text cleanup, toast tone='danger' guards,
    TaskMonitorTab QColor.name() guard, boss_picker icon cache.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np


def _ensure_qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication(sys.argv[:1])


# ===================================================================== Batch 1
class TestConfigAdbAndBasicOptions(unittest.TestCase):
    def test_adb_support_opt_in_default_false(self):
        import config

        with tempfile.TemporaryDirectory() as folder:
            with patch.object(config, 'CONFIG_FOLDER', folder):
                self.assertFalse(config._adb_support_enabled())
                Path(folder, 'Basic Options.json').write_text(
                    json.dumps({'Enable ADB Emulator Support': True}), encoding='utf-8'
                )
                self.assertTrue(config._adb_support_enabled())

    def test_basic_options_sub_configs_and_jitter_max(self):
        import config

        ct = config.basic_config_option.config_type
        self.assertEqual(ct['Click Jitter Radius (px)']['max'], 8)
        for master in (
            'Enable Adaptive Interval',
            'Enable Click Jitter',
            'Enable Custom Key Press Duration',
            'Close Extra Wuthering Waves Clients',
            'Hourly Backoff Enabled',
            'Auto Accelerate Global Server with AK',
        ):
            self.assertIn('sub_configs', ct[master], master)
            self.assertIn(True, ct[master]['sub_configs'], master)
            self.assertEqual(ct[master]['sub_configs'][False], [], master)


class TestDeviceManagerFixes(unittest.TestCase):
    def _make_dm(self):
        from Mon.device.DeviceManager import DeviceManager

        dm = DeviceManager.__new__(DeviceManager)
        dm.config = {'preferred': '', 'capture': 'adb', 'windows_capture': None}
        dm.device_dict = {}
        dm.adb_capture_config = {'packages': ['pkg']}
        dm.windows_capture_config = {'capture_method': ['BitBlt_RenderFull']}
        dm.handler = MagicMock()
        dm.exit_event = MagicMock(is_set=lambda: False)
        dm.hwnd_window = None
        dm.capture_method = None
        dm.interaction = None
        dm.child_session_config = None
        dm._force_adb_scan = False
        dm._manual_refresh = False
        dm._in_do_start = False
        return dm

    def test_manual_refresh_bypasses_idle_without_forcing_adb(self):
        dm = self._make_dm()
        dm.config['preferred'] = 'pc'
        dm.device_dict = {'pc': {'imei': 'pc', 'device': 'windows'}}
        with patch('Mon.device.capture_methods.hwnd_window.idle_device_refresh_skipped', return_value=True):
            self.assertTrue(dm._idle_refresh_skipped())
            dm.refresh(manual=True)
            self.assertFalse(dm._idle_refresh_skipped())
            self.assertFalse(dm._force_adb_scan)
            self.assertFalse(dm._should_scan_adb(dm._force_adb_scan))

    def test_stale_capture_adb_does_not_scan_when_preferred_is_pc(self):
        dm = self._make_dm()
        dm.device_dict = {'pc': {'imei': 'pc', 'device': 'windows'}}
        dm.config['preferred'] = 'pc'
        dm.config['capture'] = 'adb'
        self.assertFalse(dm._should_scan_adb(force=False))

    def test_do_refresh_prunes_adb_devices_when_adb_disabled(self):
        dm = self._make_dm()
        dm.adb_capture_config = None
        dm.device_dict = {
            'pc': {'imei': 'pc', 'device': 'windows'},
            'emu-1': {'imei': 'emu-1', 'device': 'adb'},
        }
        dm.update_pc_device = MagicMock()
        dm.update_browser_device = MagicMock()
        dm.do_start = MagicMock()
        with patch('Mon.device.DeviceManager.communicate'), \
                patch.object(dm, '_idle_refresh_skipped', return_value=False):
            dm.do_refresh(current=False)
        self.assertIn('pc', dm.device_dict)
        self.assertNotIn('emu-1', dm.device_dict)

    def test_use_windows_capture_closes_non_windows_capture_even_on_none(self):
        dm = self._make_dm()
        old_cm = MagicMock()
        dm.capture_method = old_cm
        dm._active_capture = lambda: 'BitBlt_RenderFull'
        dm._leave_child_session = MagicMock()
        with patch('Mon.device.DeviceManager.update_capture_method', return_value=None):
            dm.use_windows_capture()
        old_cm.close.assert_called_once()
        self.assertIsNone(dm.capture_method)

    def test_do_start_resolves_preferred_synchronously_without_duplicate_async_start(self):
        dm = self._make_dm()
        dm.device_dict = {'pc': {'imei': 'pc', 'device': 'windows'}}
        dm.config['preferred'] = ''
        dm.start = MagicMock()
        dm._leave_child_session = MagicMock()
        dm.ensure_hwnd = MagicMock()
        dm.use_windows_capture = MagicMock()
        dm.win_interaction_class = MagicMock
        with patch('Mon.device.DeviceManager.communicate'):
            dm.do_start(notify=False)
        self.assertEqual(dm.config['preferred'], 'pc')
        dm.start.assert_not_called()
        dm.use_windows_capture.assert_called_once()


class TestHwndWindowAndConnectionPopover(unittest.TestCase):
    def test_hwnd_window_skips_polling_when_preferred_is_browser_even_with_none_capture(self):
        from Mon.device.capture_methods.hwnd_window import HwndWindow

        hw = HwndWindow.__new__(HwndWindow)
        browser_dev = {'imei': 'browser', 'device': 'browser', 'connected': True}
        hw.device_manager = SimpleNamespace(
            capture_method=None,
            get_preferred_device=lambda: browser_dev,
        )
        with patch('Mon.device.capture_methods.hwnd_window.find_hwnd') as find_hwnd:
            hw.do_update_window_size()
        find_hwnd.assert_not_called()

    def test_capture_options_mumu12_ipc_index(self):
        from Mon.alas.emulator_windows import Emulator
        from Mon.ui.qt.shell.connection import capture_options

        device = {
            'device': 'adb',
            'emulator': SimpleNamespace(type=Emulator.MuMuPlayer12, path=r'C:\MuMuPlayer12'),
        }
        dm_adb = SimpleNamespace(
            config={'capture': 'BitBlt_RenderFull'},
            get_preferred_capture=lambda: 'adb',
        )
        _, idx_adb, names_adb = capture_options(dm_adb, device)
        self.assertEqual(names_adb, ['adb', 'ipc'])
        self.assertEqual(idx_adb, 0)

        dm_ipc = SimpleNamespace(
            config={'capture': 'BitBlt_RenderFull'},
            get_preferred_capture=lambda: 'ipc',
        )
        _, idx_ipc, _ = capture_options(dm_ipc, device)
        self.assertEqual(idx_ipc, 1)


class TestDeviceSelectionPatchAuditFixes(unittest.TestCase):
    def test_update_pc_device_rejects_wrong_server_attachment(self):
        import src.device_selection_patch as dsp

        dm = SimpleNamespace(
            config={'selected_hwnd': 111, 'pc_full_path': r'D:\Prev\Wuthering Waves.exe'},
            device_dict={
                'pc_111': {
                    'imei': 'pc_111',
                    'device': 'windows',
                    'connected': True,
                    'real_hwnd': 111,
                    'full_path': r'D:\CN\Wuthering Waves Game\Client\Binaries\Win64\Client-Win64-Shipping.exe',
                }
            },
        )
        orig = dsp._original_update_pc_device
        try:
            def fake_orig(self, *args, **kwargs):
                self.config['pc_full_path'] = self.device_dict['pc_111']['full_path']
                return 'pc_111'

            dsp._original_update_pc_device = fake_orig
            with patch.object(dsp, '_desired_server', return_value='国际服'), \
                    patch.object(dsp, '_window_hwnd_for_server', return_value=None), \
                    patch('config.configured_client_path', return_value=r'D:\Global\Wuthering Waves.exe'):
                res = dsp._update_pc_device(dm)
            self.assertEqual(res, 'pc_111')
            self.assertFalse(dm.device_dict['pc_111']['connected'])
            self.assertEqual(dm.device_dict['pc_111']['real_hwnd'], 0)
            self.assertEqual(dm.device_dict['pc_111']['full_path'], '')
            self.assertEqual(dm.config['selected_hwnd'], 0)
            self.assertEqual(dm.config['pc_full_path'], r'D:\Prev\Wuthering Waves.exe')
        finally:
            dsp._original_update_pc_device = orig

    def test_stale_pc_preferred_stays_on_pc_even_when_default_is_browser(self):
        import src.device_selection_patch as dsp

        recorded = []
        orig = dsp._original_set_preferred
        try:
            dsp._original_set_preferred = lambda mgr, imei, index: recorded.append((imei, index))
            dm = SimpleNamespace(
                config={'preferred': 'pc_12345'},
                device_dict={
                    'browser': {'imei': 'browser', 'device': 'browser'},
                    'pc_67890': {'imei': 'pc_67890', 'device': 'windows'},
                },
            )
            with patch('config.get_default_device', return_value='browser'):
                dsp._set_preferred_device(dm)
            self.assertEqual(recorded, [('pc_67890', -1)])
        finally:
            dsp._original_set_preferred = orig

    def test_prepare_task_device_switches_pc_to_browser(self):
        import src.device_selection_patch as dsp

        dm = SimpleNamespace(
            config={'preferred': 'pc'},
            device_dict={'pc': {'imei': 'pc', 'device': 'windows'}},
            capture_method=None,
            get_preferred_device=lambda: dm.device_dict.get(dm.config['preferred']),
            update_browser_device=lambda: dm.device_dict.__setitem__(
                'browser', {'imei': 'browser', 'device': 'browser'}
            ),
        )
        fake_mon = MagicMock()
        fake_mon.og = SimpleNamespace(device_manager=dm)
        import config  # noqa: F401 - avoid patch.dict unloading numpy
        with patch.object(dsp, '_task_desired_device', return_value='browser'), \
                patch.dict('sys.modules', {'Mon': fake_mon}):
            dsp._prepare_task_device(object())
        self.assertEqual(dm.config['preferred'], 'browser')


class TestCustomFlowAndMultiAccountCleanup(unittest.TestCase):
    def test_apply_server_follow_clears_override(self):
        from src.task.CustomFlowTask import CustomFlowTask
        from src.task.routine.FlowSteps import SERVER_FOLLOW

        task = CustomFlowTask.__new__(CustomFlowTask)
        with patch('config.set_server_override') as set_override:
            task._apply_server(SERVER_FOLLOW)
        set_override.assert_called_once_with(None)

    def test_stop_client_cloud_clears_user_data_dir_and_server_override(self):
        from src.task.CustomFlowTask import CustomFlowTask

        task = CustomFlowTask.__new__(CustomFlowTask)
        task._is_cloud_flow = lambda: True
        task.log_info = MagicMock()
        task.set_flow_detail = MagicMock()
        task.tr = lambda s: s
        task._apply_return_device = MagicMock()
        dm = SimpleNamespace(browser_config={'user_data_dir': 'C:/temp/acct'}, config={})
        fake_mon = MagicMock(og=SimpleNamespace(device_manager=dm))
        import config  # noqa: F401
        from src.task import BaseWWTask as _bw
        with patch.dict('sys.modules', {'Mon': fake_mon}), \
                patch.object(_bw, 'og', SimpleNamespace(my_app=SimpleNamespace(logged_in=True))), \
                patch('src.cloud_compat.close_cloud_browser') as close_cb, \
                patch('config.set_server_override') as set_override, \
                patch('src.schedule_runtime.set_current_account') as set_acct:
            task._stop_client()
        close_cb.assert_called_once_with(dm)
        self.assertNotIn('user_data_dir', dm.browser_config)
        self.assertIsNone(task.current_server)
        set_override.assert_called_once_with(None)
        set_acct.assert_called_once_with(None)

    def test_multi_account_ignores_stale_exe_path_when_window_dead(self):
        from src.task.MultiAccountConfigTask import MultiAccountConfigTask

        task = MultiAccountConfigTask.__new__(MultiAccountConfigTask)
        task._graceful_stop_client = MagicMock()
        task.sleep_unattended = MagicMock()
        task.start_device = MagicMock(return_value=True)
        hw = SimpleNamespace(exists=False, hwnd=0, exe_full_path=r'D:\Global\Client-Win64-Shipping.exe')
        dm = SimpleNamespace(hwnd_window=hw, do_refresh=MagicMock())
        fake_mon = MagicMock(og=SimpleNamespace(device_manager=dm))
        import config  # noqa: F401
        with patch.dict('sys.modules', {'Mon': fake_mon}), \
                patch('config.configured_client_path', return_value=r'D:\Global\Wuthering Waves.exe'):
            task._ensure_server_client_if_needed('国际服')
        task._graceful_stop_client.assert_called_once()
        task.start_device.assert_called_once()


# ===================================================================== Batch 2
class TestOrchestrationLeakAndTaskFixes(unittest.TestCase):
    def test_echo_4c_runtime_config_resets_weekly_and_portrait_keys(self):
        from src.task.routine import RoutineCatalog as catalog

        cfg = catalog.echo_4c_runtime_config('战歌重奏 · 赫卡忒', 2)
        self.assertEqual(cfg['Weekly Boss Selection'], catalog.BY_SERIAL_OPTION)
        self.assertFalse(cfg['Auto Select Latest Weekly Boss'])
        self.assertFalse(cfg['Auto Select Latest Domain'])
        self.assertEqual(cfg['_weekly_portrait'], 0)
        self.assertEqual(cfg['_field_portrait'], 0)

    def test_nightmare_nest_runtime_config_always_emits_nest_targets(self):
        from src.task.routine.RoutinePlans import nightmare_nest_runtime_config

        cfg, _ = nightmare_nest_runtime_config({'刷取目标': ['Nightmare Purification']})
        self.assertIn('_nest_targets', cfg)
        self.assertEqual(cfg['_nest_targets'], {})

    def test_main_quest_abort_on_stuck(self):
        from Mon.task.exceptions import WaitFailedException
        from src.task.MainQuestTask import MainQuestTask

        task = MainQuestTask.__new__(MainQuestTask)
        task._abort_on_stuck = True
        with self.assertRaises(WaitFailedException):
            task._wait_for_player('stalled', 42)

    def test_merge_echo_decouples_standard_fusion_from_notify(self):
        from src.task.MergeEchoTask import MANUAL_STANDARD_FUSION, MergeEchoTask

        task = MergeEchoTask.__new__(MergeEchoTask)
        task.notify_if_not_enough = False
        task._allow_standard_fusion = True
        task.config = {MANUAL_STANDARD_FUSION: True}
        with patch.object(MergeEchoTask, 'game_lang', new='zh_CN', create=True), \
                patch('src.task.MergeEchoTask.StandardFusion.run', return_value='fused') as sf_run:
            res = task.run()
        self.assertEqual(res, 'fused')
        sf_run.assert_called_once_with(task)

    def test_describe_params_shows_portrait_boss_name(self):
        from src.task.routine import FlowSteps, RoutinePlans

        r_entry = RoutinePlans.ENTRIES_BY_ID['boss_challenge']
        r_pairs = RoutinePlans.describe_params(r_entry, {
            'BOSS': '按编号',
            RoutinePlans.BOSS_SERIAL_KEY: 1,
            RoutinePlans.BOSS_PORTRAIT_KEY: 9,
        })
        self.assertIn('强敌目标 海之女', r_pairs)
        self.assertFalse(any(p.startswith('强敌编号 ') for p in r_pairs))

        f_entry = FlowSteps.ENTRIES_BY_ID['run_task']
        f_pairs = FlowSteps.describe_params(f_entry, {
            '任务': FlowSteps.WEEKLY_BOSS_TASK_NAME,
            FlowSteps.WEEKLY_BOSS_NAME_KEY: '按编号',
            FlowSteps.WEEKLY_SERIAL_KEY: 1,
            FlowSteps.WEEKLY_PORTRAIT_KEY: 4,
        })
        self.assertTrue(any(p.startswith('周本目标 ') and '虚妄诞生之种' in p for p in f_pairs))
        self.assertFalse(any(p.startswith('周本编号 ') for p in f_pairs))

    def test_cultivation_forwards_and_restores_stamina_attrs_to_tacet(self):
        from src.task.CultivationTask import CultivationTask, EchoRow

        task = CultivationTask.__new__(CultivationTask)
        task._routine_wait_stamina = True
        task._routine_stamina_gap = 15
        task._routine_stamina_single_run = True
        task._routine_use_backup_crystal = True
        task._routine_backup_crystal_max = 10
        task.log_info = MagicMock()
        task.info_set = MagicMock()
        task.info_incr = MagicMock()
        task.report_stamina_used = MagicMock()
        task.ensure_main = MagicMock()
        task.tr = lambda s: s
        task.read_current_stamina = lambda: 60
        task.open_cultivation = MagicMock()
        task.enter_echo_row = MagicMock()
        task.find_echo_row = lambda kind: EchoRow('tacet', 'test', MagicMock(), 0, 1)

        seen = {}
        tacet = SimpleNamespace(_daily_report_suppressed=False, config={})

        def fake_farm_tacet(**_kwargs):
            seen['wait'] = tacet._routine_wait_stamina
            seen['gap'] = tacet._routine_stamina_gap
            seen['backup'] = tacet._routine_use_backup_crystal
            seen['max'] = tacet._routine_backup_crystal_max
            return 60

        tacet.farm_tacet = fake_farm_tacet
        task.get_task_by_class = lambda _cls: tacet
        spent = task.farm_tacet_row()
        self.assertEqual(spent, 60)
        self.assertEqual(seen, {'wait': True, 'gap': 15, 'backup': True, 'max': 10})
        self.assertFalse(hasattr(tacet, '_routine_wait_stamina'))


# ===================================================================== Batch 3
class TestGuiAuditFixes(unittest.TestCase):
    def test_static_toast_tone_and_qcolor_guards(self):
        user_data_src = Path('src/gui/UserDataTab.py').read_text(encoding='utf-8')
        daily_report_src = Path('src/gui/DailyReportTab.py').read_text(encoding='utf-8')
        monitor_src = Path('src/gui/TaskMonitorTab.py').read_text(encoding='utf-8')
        self.assertNotIn("tone='error'", user_data_src)
        self.assertNotIn("'error', self.tr(", user_data_src)
        self.assertNotIn("tone='error'", daily_report_src)
        self.assertIn('step_colors["success"].name()', monitor_src)
        self.assertIn('step_colors["failed"].name()', monitor_src)

    def test_training_guide_dialog_clean_text(self):
        from PySide6.QtWidgets import QLabel, QWidget
        from src.gui.TrainingGuideDialog import TrainingGuideDialog

        _ensure_qapp()
        parent = QWidget()
        dlg = TrainingGuideDialog(parent, SimpleNamespace(tr=lambda s: s))
        try:
            texts = [lbl.text() for lbl in dlg.findChildren(QLabel)]
            joined = '\n'.join(texts)
            self.assertIn('拥有 < 需要', joined)
            self.assertNotIn('&lt;', joined)
            self.assertNotIn('TrainingGuideTask.py', joined)
            self.assertNotIn('重新打包', joined)
        finally:
            dlg.deleteLater()
            parent.deleteLater()

    def test_custom_flow_dialog_global_info_and_selection_clear(self):
        from PySide6.QtWidgets import QWidget
        from src.gui.CustomFlowDialog import CustomFlowDialog
        from src.task.routine.FlowSteps import DEFAULT_FLOW_NAME, FlowStepStore, default_items, entry_config_type

        _ensure_qapp()
        parent = QWidget()
        with tempfile.TemporaryDirectory() as folder:
            store = FlowStepStore(folder)
            store.save({DEFAULT_FLOW_NAME: default_items(), '备用流程': default_items()})
            task = SimpleNamespace(
                tr=lambda s: s,
                executor=SimpleNamespace(config_folder=folder),
                default_config={'Exit After Task': False},
                config={'Custom Flow': DEFAULT_FLOW_NAME, 'Exit After Task': False},
                config_description={'Exit After Task': 'exit'},
                config_type_for=lambda step_id: entry_config_type(step_id),
            )
            dlg = CustomFlowDialog(parent, task)
            try:
                dlg._select_global_settings()
                dlg._show_tab('info')  # previously raised AttributeError
                self.assertEqual(dlg.step_list.currentRow(), -1)
                dlg.flow_combo.setCurrentText('备用流程')
                self.assertEqual(dlg.step_list.currentRow(), -1)
            finally:
                dlg.deleteLater()
                parent.deleteLater()

    def test_routine_plan_dialog_global_info_and_selection_clear(self):
        from PySide6.QtWidgets import QWidget
        from src.gui.RoutinePlanDialog import RoutinePlanDialog
        from src.task.routine.RoutinePlans import DEFAULT_PLAN_NAME, RoutinePlanStore, default_items

        _ensure_qapp()
        parent = QWidget()
        with tempfile.TemporaryDirectory() as folder:
            store = RoutinePlanStore(folder)
            store.save({DEFAULT_PLAN_NAME: default_items(), '备用计划': default_items()})
            task = SimpleNamespace(
                tr=lambda s: s,
                executor=SimpleNamespace(config_folder=folder),
                default_config={'Exit After Task': False},
                config={'Routine Plan': DEFAULT_PLAN_NAME, 'Exit After Task': False},
                config_description={'Exit After Task': 'exit'},
                config_type={},
            )
            dlg = RoutinePlanDialog(parent, task)
            try:
                dlg._select_global_settings()
                dlg._show_tab('info')
                self.assertEqual(dlg.step_list.currentRow(), -1)
                dlg.plan_combo.setCurrentText('备用计划')
                self.assertEqual(dlg.step_list.currentRow(), -1)
            finally:
                dlg.deleteLater()
                parent.deleteLater()

    def test_boss_picker_icon_cache(self):
        from src.task import boss_picker

        boss_picker._ICON_PNG_CACHE.clear()
        fake_img = np.zeros((112, 448, 3), dtype=np.uint8)
        with patch.object(boss_picker, 'portrait_icon', return_value=fake_img) as pi:
            a = boss_picker._cached_icon_png(boss_picker.FIELD, 1, '刻托', fake_img)
            b = boss_picker._cached_icon_png(boss_picker.FIELD, 1, '刻托', fake_img)
        self.assertEqual(a, b)
        self.assertEqual(pi.call_count, 1)


if __name__ == '__main__':
    unittest.main()
