"""Tests for cloud automation: scheduled device selection, per-account profiles, and cloud status checks."""

import os
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from Mon import og
from src import cloud_compat, device_selection_patch, schedule_runtime
from src.task.BaseWWTask import (
    BaseWWTask,
    CloudAuthRequiredException,
    CloudTimeExhaustedException,
)
from src.task.CustomFlowTask import CustomFlowTask


class TestScheduledDevice(unittest.TestCase):
    def tearDown(self):
        schedule_runtime.reset_launch_consumption()

    def test_build_and_parse_task_args_roundtrip_device(self):
        args = schedule_runtime.build_task_args(
            plan='国服清体力',
            account='1317250',
            server='国服',
            wait_stamina='on',
            use_backup_crystal='off',
            device='browser',
        )
        self.assertIn('--schedule-device "browser"', args)
        parsed = schedule_runtime.parse_task_args(args)
        self.assertEqual(parsed.get('device'), 'browser')
        self.assertEqual(parsed.get('server'), '国服')

    def test_scheduled_device_normalization_and_consumption(self):
        for raw, expected in (
            ('browser', 'browser'),
            ('cloud', 'browser'),
            ('云鸣潮', 'browser'),
            ('pc', 'pc'),
            ('windows', 'pc'),
            ('PC 客户端', 'pc'),
            ('unknown', None),
        ):
            schedule_runtime.reset_launch_consumption()
            with patch.object(sys, 'argv', ['main.py', '--schedule-device', raw]):
                self.assertEqual(schedule_runtime.scheduled_device(), expected)

    def test_device_selection_patch_honors_scheduled_device(self):
        dm = SimpleNamespace(
            config={'preferred': 'pc'},
            device_dict={
                'pc': {'imei': 'pc', 'device': 'windows'},
                'browser': {'imei': 'browser', 'device': 'browser'},
            },
        )
        orig = Mock(return_value='ok')
        with patch.object(device_selection_patch, '_original_set_preferred', orig), \
                patch('src.schedule_runtime.scheduled_device', return_value='browser'):
            result = device_selection_patch._set_preferred_device(dm)
        self.assertEqual(result, 'ok')
        orig.assert_called_once_with(dm, 'browser', -1)


class TestCloudProfiles(unittest.TestCase):
    def test_profile_dir_is_persistent_and_isolated_per_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, 'configs')
            os.makedirs(cfg_dir)
            d1 = cloud_compat.cloud_profile_dir_for_account('131*7250', config_folder=cfg_dir)
            d2 = cloud_compat.cloud_profile_dir_for_account('132*7523', config_folder=cfg_dir)
            self.assertNotEqual(d1, d2)
            self.assertTrue(os.path.isdir(d1))
            self.assertTrue(os.path.isdir(d2))
            self.assertIn('cloud_profiles', d1)
            self.assertNotIn(os.path.join('working', 'cache'), d1)
            self.assertEqual(
                cloud_compat.cloud_profile_dir_for_account('', config_folder=cfg_dir),
                cloud_compat.DEFAULT_CLOUD_PROFILE,
            )

    def test_switch_cloud_browser_profile_restarts_on_change_and_skips_same(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, 'configs')
            os.makedirs(cfg_dir)
            cm = SimpleNamespace(page=object(), connected=Mock(return_value=True), close=Mock())
            dm = SimpleNamespace(browser_config={}, capture_method=cm, do_start=Mock())

            with patch('src.cloud_compat.time.sleep'):
                restarted = cloud_compat.switch_cloud_browser_profile(dm, 'acctA', config_folder=cfg_dir)
            self.assertTrue(restarted)
            cm.close.assert_called_once()
            dm.do_start.assert_called_once()
            self.assertIn('acctA', dm.browser_config['user_data_dir'])

            # Simulate live browser already on acctA
            dm.capture_method = SimpleNamespace(page=object(), connected=Mock(return_value=True), close=Mock())
            restarted_again = cloud_compat.switch_cloud_browser_profile(dm, 'acctA', config_folder=cfg_dir)
            self.assertFalse(restarted_again)
            dm.do_start.assert_called_once()

    def test_close_cloud_browser_clears_capture_method(self):
        cm = SimpleNamespace(close=Mock())
        dm = SimpleNamespace(capture_method=cm)
        self.assertTrue(cloud_compat.close_cloud_browser(dm))
        cm.close.assert_called_once()
        self.assertIsNone(dm.capture_method)


class TestCloudStatusDetection(unittest.TestCase):
    def _make_task(self, is_browser=True):
        task = BaseWWTask.__new__(BaseWWTask)
        task.is_browser = Mock(return_value=is_browser)
        task.tr = lambda msg, **kw: msg
        task.log_error = Mock()
        task.log_warning = Mock()
        task.set_flow_detail = Mock()
        task.login_screen_visible = False
        task.find_boxes = BaseWWTask.find_boxes.__get__(task, BaseWWTask) if hasattr(BaseWWTask, 'find_boxes') else (
            lambda texts, boundary=None, match=None: [
                b for b in texts if match is not None and match.search(b.name)
            ]
        )
        return task

    def test_playtime_exhausted_raises(self):
        task = self._make_task(is_browser=True)
        with self.assertRaises(CloudTimeExhaustedException):
            task.check_cloud_status([SimpleNamespace(name='您的免费时长已用完，请购买时长')])
        task.log_error.assert_called_once()

    def test_web_auth_required_raises(self):
        task = self._make_task(is_browser=True)
        with self.assertRaises(CloudAuthRequiredException):
            task.check_cloud_status([SimpleNamespace(name='请输入短信验证码')])
        task.log_warning.assert_called_once()

    def test_queue_returns_queue_without_throwing(self):
        task = self._make_task(is_browser=True)
        self.assertEqual(task.check_cloud_status([SimpleNamespace(name='排队中，前方还有 120 人')]), 'queue')
        self.assertTrue(task.login_screen_visible)

    def test_pc_mode_ignores_cloud_status(self):
        task = self._make_task(is_browser=False)
        self.assertIsNone(task.check_cloud_status([SimpleNamespace(name='时长不足')]))
        task.log_error.assert_not_called()


class TestCustomFlowCloudMode(unittest.TestCase):
    def _make_flow(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.tr = lambda msg, **kw: msg
        flow.log_info = Mock()
        flow.log_warning = Mock()
        flow.set_flow_detail = Mock()
        flow.info_set = Mock()
        flow.sleep = Mock()
        flow._is_cloud_flow = Mock(return_value=True)
        flow._wait_for_cloud_ready = Mock(return_value=True)
        return flow

    def test_start_client_rejects_global_server_in_cloud_mode(self):
        flow = self._make_flow()
        dm = SimpleNamespace(capture_method=None, do_start=Mock(), stop_hwnd=Mock())
        with patch.object(og, 'device_manager', dm):
            with self.assertRaises(RuntimeError):
                flow._start_client('国际服')
        dm.do_start.assert_not_called()
        dm.stop_hwnd.assert_not_called()

    def test_start_client_starts_browser_session_for_cn_server(self):
        flow = self._make_flow()
        dm = SimpleNamespace(capture_method=None, do_start=Mock(), stop_hwnd=Mock())
        with patch.object(og, 'device_manager', dm):
            flow._start_client('国服')
        dm.do_start.assert_called_once()
        dm.stop_hwnd.assert_not_called()
        flow._wait_for_cloud_ready.assert_called_once()

    def test_stop_client_closes_browser_without_stop_hwnd(self):
        flow = self._make_flow()
        dm = SimpleNamespace(capture_method=SimpleNamespace(close=Mock()), stop_hwnd=Mock())
        with patch.object(og, 'device_manager', dm), \
                patch.object(og, 'my_app', SimpleNamespace(logged_in=True)), \
                patch('src.bootstrap.suppress_auto_exit') as sup:
            sup.return_value.__enter__ = Mock()
            sup.return_value.__exit__ = Mock(return_value=False)
            flow._stop_client()
        dm.stop_hwnd.assert_not_called()
        self.assertIsNone(dm.capture_method)

    def test_login_step_switches_cloud_profile(self):
        flow = self._make_flow()
        flow.current_account_by_feature = Mock(return_value=None)
        flow._executor = SimpleNamespace(config_folder=r'C:\cfg')
        dm = SimpleNamespace()
        with patch.object(og, 'device_manager', dm), \
                patch('src.cloud_compat.switch_cloud_browser_profile') as mock_switch:
            flow._login_step({'账号': '1317250', '服务器': '国服'})
        mock_switch.assert_called_once_with(dm, '1317250', config_folder=r'C:\cfg')
        flow._wait_for_cloud_ready.assert_called_once_with(account_key='1317250')
