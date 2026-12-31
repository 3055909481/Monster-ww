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
        stale_interaction = SimpleNamespace(capture=cm)
        dm = SimpleNamespace(capture_method=cm, interaction=stale_interaction)
        self.assertTrue(cloud_compat.close_cloud_browser(dm))
        cm.close.assert_called_once()
        self.assertIsNone(dm.capture_method)
        self.assertIsNone(dm.interaction)

    def test_switch_cloud_browser_profile_rebinds_stale_browser_interaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, 'configs')
            os.makedirs(cfg_dir)

            class BrowserCaptureMethod:
                def __init__(self):
                    self.page = object()

                def connected(self):
                    return True

                def close(self):
                    pass

            old_cm = BrowserCaptureMethod()
            new_cm = BrowserCaptureMethod()
            stale_inter = SimpleNamespace(capture=old_cm)
            dm = SimpleNamespace(
                browser_config={},
                capture_method=old_cm,
                interaction=stale_inter,
                do_start=lambda: setattr(dm, 'capture_method', new_cm),
            )
            fake_cls = Mock(side_effect=lambda cap: SimpleNamespace(capture=cap))
            with patch('src.cloud_compat.time.sleep'), \
                    patch('Mon.device.interaction.BrowserInteraction', fake_cls):
                self.assertTrue(cloud_compat.switch_cloud_browser_profile(dm, 'acctB', config_folder=cfg_dir))
            fake_cls.assert_called_once_with(new_cm)
            self.assertIs(dm.interaction.capture, new_cm)

    def test_open_cloud_login_browser_uses_consistent_cdp_flags_and_cleans_port_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, 'configs')
            os.makedirs(cfg_dir)
            profile_dir = cloud_compat.cloud_profile_dir_for_account('1317250', config_folder=cfg_dir, create=True)
            stale_port = os.path.join(profile_dir, 'DevToolsActivePort')
            with open(stale_port, 'w', encoding='utf-8') as f:
                f.write('9222\n/devtools/browser/stale\n')
            fake_proc = Mock()
            with patch.object(cloud_compat, 'find_cloud_browser_executable', return_value=('C:/Edge/msedge.exe', 'msedge')), \
                    patch.object(cloud_compat.subprocess, 'Popen', return_value=fake_proc) as popen_mock:
                proc, used_dir, channel = cloud_compat.open_cloud_login_browser('1317250', config_folder=cfg_dir)
            self.assertIs(proc, fake_proc)
            self.assertEqual(used_dir, profile_dir)
            self.assertEqual(channel, 'msedge')
            self.assertFalse(os.path.exists(stale_port))
            args = popen_mock.call_args[0][0]
            self.assertIn('--password-store=basic', args)
            self.assertIn(f'--user-data-dir={profile_dir}', args)
            disable_arg = next((a for a in args if a.startswith('--disable-features=')), '')
            self.assertIn('ThirdPartyStoragePartitioning', disable_arg)

    def test_close_cloud_login_browser_prefers_graceful_cdp_browser_close(self):
        import json as _json
        with tempfile.TemporaryDirectory() as tmp:
            port_file = os.path.join(tmp, 'DevToolsActivePort')
            with open(port_file, 'w', encoding='utf-8') as f:
                f.write('9333\n/devtools/browser/test-id\n')
            sent = []
            state = {'exited': False}

            class FakeProc:
                pid = 12345
                terminate = Mock()
                kill = Mock()

                def poll(self):
                    return 0 if state['exited'] else None

                def wait(self, timeout=None):
                    return 0 if state['exited'] else None

            class FakeWS:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def send(self, payload):
                    data = _json.loads(payload)
                    sent.append(data)
                    if data.get('method') == 'Browser.close':
                        state['exited'] = True

            proc = FakeProc()
            with patch('websockets.sync.client.connect', return_value=FakeWS()) as connect_mock:
                cloud_compat.close_cloud_login_browser(proc, profile_dir=tmp)
            connect_mock.assert_called_once()
            self.assertEqual(sent, [{'id': 1, 'method': 'Browser.close'}])
            proc.terminate.assert_not_called()
            proc.kill.assert_not_called()

    def test_cloud_session_meta_status_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, 'configs')
            os.makedirs(cfg_dir)

            # create=False must not create the directory
            target = cloud_compat.cloud_profile_dir_for_account('1317250', config_folder=cfg_dir, create=False)
            self.assertFalse(os.path.exists(target))
            self.assertFalse(cloud_compat.cloud_session_status('1317250', config_folder=cfg_dir)['has_session'])
            self.assertFalse(os.path.exists(target))

            # Fallback detection from Chromium Cookies SQLite file
            cookie_dir = os.path.join(target, 'Default', 'Network')
            os.makedirs(cookie_dir)
            with open(os.path.join(cookie_dir, 'Cookies'), 'wb') as f:
                f.write(b'sqlite-cookie-data')
            st_cookie = cloud_compat.cloud_session_status('1317250', config_folder=cfg_dir)
            self.assertTrue(st_cookie['has_session'])

            # Explicit metadata overrides cookie count & browser
            cloud_compat.save_cloud_session_meta(
                '1317250', config_folder=cfg_dir, cookie_count=7,
                browser='msedge', domains=['mc.kurogames.com'],
            )
            st_meta = cloud_compat.cloud_session_status('1317250', config_folder=cfg_dir)
            self.assertTrue(st_meta['has_session'])
            self.assertEqual(st_meta['cookie_count'], 7)
            self.assertEqual(st_meta['browser'], 'msedge')

            # Clearing removes profile directory and resets status
            self.assertTrue(cloud_compat.clear_cloud_session('1317250', config_folder=cfg_dir))
            self.assertFalse(cloud_compat.cloud_session_status('1317250', config_folder=cfg_dir)['has_session'])

    def test_mark_cloud_session_expired_and_valid_transitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, 'configs')
            os.makedirs(cfg_dir)
            cloud_compat.save_cloud_session_meta(
                '1317250', config_folder=cfg_dir, cookie_count=6,
                browser='msedge', domains=['mc.kurogames.com'],
            )
            st = cloud_compat.cloud_session_status('1317250', config_folder=cfg_dir)
            self.assertEqual(st['state'], 'saved')
            self.assertFalse(st['verified'])
            self.assertFalse(st['expired'])
            self.assertTrue(st['has_session'])

            cloud_compat.mark_cloud_session_expired('1317250', config_folder=cfg_dir, reason='会话失效')
            st_exp = cloud_compat.cloud_session_status('1317250', config_folder=cfg_dir)
            self.assertEqual(st_exp['state'], 'expired')
            self.assertTrue(st_exp['expired'])
            self.assertFalse(st_exp['verified'])
            self.assertTrue(st_exp['has_session'])
            self.assertEqual(st_exp['expired_reason'], '会话失效')
            self.assertEqual(st_exp['cookie_count'], 6)

            cloud_compat.mark_cloud_session_valid('1317250', config_folder=cfg_dir, cookie_count=8)
            st_ok = cloud_compat.cloud_session_status('1317250', config_folder=cfg_dir)
            self.assertEqual(st_ok['state'], 'valid')
            self.assertTrue(st_ok['verified'])
            self.assertFalse(st_ok['expired'])
            self.assertEqual(st_ok['expired_reason'], '')
            self.assertEqual(st_ok['cookie_count'], 8)

    def test_is_cloud_profile_busy_false_when_pc_capture_or_browser_disconnected(self):
        from src.cloud_compat import _is_cloud_profile_busy

        profile = r'C:\tmp\cloud_profiles\1317250-abcd'
        # PC capture method with stale browser_config['user_data_dir'] -> not busy
        pc_dm = SimpleNamespace(
            capture_method=SimpleNamespace(hwnd=123),
            browser_config={'user_data_dir': profile},
        )
        with patch.object(og, 'device_manager', pc_dm):
            self.assertFalse(_is_cloud_profile_busy(profile))

        # Browser capture method but disconnected (browser closed manually) -> not busy
        dead_browser_dm = SimpleNamespace(
            capture_method=SimpleNamespace(page=object(), connected=lambda: False),
            browser_config={'user_data_dir': profile},
        )
        with patch.object(og, 'device_manager', dead_browser_dm):
            self.assertFalse(_is_cloud_profile_busy(profile))

        # Browser capture method, connected, matching profile -> busy
        live_browser_dm = SimpleNamespace(
            capture_method=SimpleNamespace(page=object(), connected=lambda: True),
            browser_config={'user_data_dir': profile},
        )
        with patch.object(og, 'device_manager', live_browser_dm):
            self.assertTrue(_is_cloud_profile_busy(profile))

    def test_verify_and_renew_cloud_session_valid_and_expired(self):
        import json as _json
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, 'configs')
            os.makedirs(cfg_dir)
            profile_dir = cloud_compat.cloud_profile_dir_for_account('1317250', config_folder=cfg_dir, create=True)
            cloud_compat.save_cloud_session_meta('1317250', config_folder=cfg_dir, cookie_count=2, browser='msedge')

            cases = (
                ('开始游戏', ['kuro_token'], [{'domain': '.kurogames.com', 'name': 'token'}, {'domain': 'mc.kurogames.com', 'name': 'sid'}], True, 'valid'),
                ('KURO GAMES +86 请输入手机号 获取验证码', [], [{'domain': '.kurogames.com', 'name': 'acw_tc'}], False, 'expired'),
                ('开始游戏', [], [{'domain': '.kurogames.com', 'name': 'acw_tc'}, {'domain': 'mc.kurogames.com', 'name': 'sensorsdata'}], False, 'expired'),
            )
            for page_text, storage_keys, cookie_list, expected_ok, expected_state in cases:
                class FakeProc:
                    pid = 9999

                    def poll(self):
                        return None

                    def wait(self, timeout=None):
                        return 0

                class FakeResp:
                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        return False

                    def read(self):
                        return _json.dumps([{'type': 'page', 'webSocketDebuggerUrl': 'ws://127.0.0.1:9555/p'}]).encode('utf-8')

                class FakeWS:
                    def __init__(self):
                        self._pending = None

                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        return False

                    def send(self, payload):
                        req = _json.loads(payload)
                        if req.get('method') == 'Runtime.evaluate':
                            val = _json.dumps({'text': page_text, 'storage_keys': storage_keys})
                            self._pending = {'id': req['id'], 'result': {'result': {'value': val}}}
                        elif req.get('method') == 'Network.getAllCookies':
                            self._pending = {'id': req['id'], 'result': {'cookies': cookie_list}}

                    def recv(self, timeout=None):
                        return _json.dumps(self._pending)

                def fake_popen(*_args, **_kwargs):
                    with open(os.path.join(profile_dir, 'DevToolsActivePort'), 'w', encoding='utf-8') as f:
                        f.write('9555\n/devtools/browser/fake\n')
                    return FakeProc()

                with patch.object(cloud_compat, 'find_cloud_browser_executable', return_value=('C:/Edge/msedge.exe', 'msedge')), \
                        patch.object(cloud_compat, '_is_cloud_profile_busy', return_value=False), \
                        patch.object(cloud_compat.subprocess, 'Popen', side_effect=fake_popen), \
                        patch.object(cloud_compat, 'close_cloud_login_browser') as close_mock, \
                        patch('urllib.request.urlopen', return_value=FakeResp()), \
                        patch('websockets.sync.client.connect', return_value=FakeWS()), \
                        patch.object(cloud_compat.time, 'sleep'):
                    res = cloud_compat.verify_and_renew_cloud_session('1317250', config_folder=cfg_dir, timeout=5)
                self.assertEqual(res['ok'], expected_ok, msg=(page_text, storage_keys, cookie_list))
                self.assertEqual(res['state'], expected_state)
                self.assertEqual(res['cookie_count'], len(cookie_list))
                close_mock.assert_called_once()
                self.assertEqual(
                    cloud_compat.cloud_session_status('1317250', config_folder=cfg_dir)['state'],
                    expected_state,
                )

    def test_dashboard_card_shows_cloud_cookie_valid_and_expired_badges(self):
        from PySide6.QtWidgets import QApplication, QLabel
        from src.gui.DailyReportTab import DailyReportTab
        from src.task.account.AccountProfileStore import build_account_cards_data
        from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore

        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, 'configs')
            os.makedirs(cfg_dir)
            MultiAccountConfigStore(cfg_dir).save([
                {'account_key': '1317250', 'server': '国服', 'task': None, 'config': {}, 'enabled': True},
                {'account_key': '1327523', 'server': '国服', 'task': None, 'config': {}, 'enabled': True},
                {'account_key': '1510531', 'server': '国服', 'task': None, 'config': {}, 'enabled': True},
            ])
            cloud_compat.save_cloud_session_meta('1510531', config_folder=cfg_dir, cookie_count=3, browser='msedge')
            cloud_compat.save_cloud_session_meta('1317250', config_folder=cfg_dir, cookie_count=4, browser='msedge')
            cloud_compat.mark_cloud_session_valid('1317250', config_folder=cfg_dir, cookie_count=4)
            cloud_compat.mark_cloud_session_expired('1327523', config_folder=cfg_dir, reason='过期')

            data = build_account_cards_data(cfg_dir)
            by_key = {c['account_key']: c for c in data['cards']}
            self.assertEqual(by_key['1510531']['cloud_session_state'], 'saved')
            self.assertEqual(by_key['1317250']['cloud_session_state'], 'valid')
            self.assertFalse(by_key['1317250']['cloud_session_expired'])
            self.assertEqual(by_key['1327523']['cloud_session_state'], 'expired')
            self.assertTrue(by_key['1327523']['cloud_session_expired'])

            app = QApplication.instance() or QApplication([])
            self.assertIsNotNone(app)
            tab = DailyReportTab.__new__(DailyReportTab)
            tab._selected_account = None
            tab._detail_mode = 'detail'
            tab._syncing = set()
            tab.cards_host = None
            tab.tr = lambda s: s
            card_saved = tab._build_account_card(by_key['1510531'], True)
            card_valid = tab._build_account_card(by_key['1317250'], True)
            card_expired = tab._build_account_card(by_key['1327523'], True)
            texts_saved = [lbl.text() for lbl in card_saved.findChildren(QLabel)]
            texts_valid = [lbl.text() for lbl in card_valid.findChildren(QLabel)]
            texts_expired = [lbl.text() for lbl in card_expired.findChildren(QLabel)]
            self.assertIn('云鸣潮', texts_saved)
            self.assertIn('云鸣潮 Cookie：○ 已保存', texts_saved)
            self.assertIn('云鸣潮', texts_valid)
            self.assertIn('云鸣潮 Cookie：✓ 有效', texts_valid)
            self.assertIn('云鸣潮：已过期', texts_expired)
            self.assertIn('云鸣潮 Cookie：✕ 已过期', texts_expired)
            self.assertIn('云鸣潮时长：待检测', texts_valid)

    def test_parse_and_persist_cloud_remaining_time_on_dashboard(self):
        from PySide6.QtWidgets import QApplication, QLabel
        from src.gui.DailyReportTab import DailyReportTab
        from src.task.account.AccountProfileStore import build_account_cards_data
        from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore

        self.assertEqual(
            cloud_compat.parse_cloud_remaining_time('剩余可用时长：1小时30分钟'),
            {'remaining_minutes': 90, 'remaining_text': '1小时30分钟'},
        )
        self.assertEqual(
            cloud_compat.parse_cloud_remaining_time('免费时长 45 分钟'),
            {'remaining_minutes': 45, 'remaining_text': '45分钟'},
        )
        self.assertEqual(
            cloud_compat.parse_cloud_remaining_time('可用时长：02:15:00'),
            {'remaining_minutes': 135, 'remaining_text': '2小时15分钟'},
        )
        self.assertIsNone(cloud_compat.parse_cloud_remaining_time('预计等待时间 <10 分钟'))
        self.assertIsNone(cloud_compat.parse_cloud_remaining_time('该账号由于第三方软件，已被封禁，剩余时间 2小时33分钟'))

        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, 'configs')
            os.makedirs(cfg_dir)
            MultiAccountConfigStore(cfg_dir).save([
                {'account_key': '1317250', 'server': '国服', 'task': None, 'config': {}, 'enabled': True},
                {'account_key': '1327523', 'server': '国服', 'task': None, 'config': {}, 'enabled': True},
            ])
            cloud_compat.save_cloud_session_meta('1317250', config_folder=cfg_dir, cookie_count=4)
            cloud_compat.mark_cloud_session_valid(
                '1317250', config_folder=cfg_dir, remaining_minutes=90, playtime_source='web'
            )
            # Subsequent valid/expired transitions without playtime must preserve the stored value.
            cloud_compat.mark_cloud_session_valid('1317250', config_folder=cfg_dir)
            st = cloud_compat.cloud_session_status('1317250', config_folder=cfg_dir)
            self.assertEqual(st['remaining_minutes'], 90)
            self.assertEqual(st['remaining_text'], '1小时30分钟')
            self.assertEqual(st['playtime_source'], 'web')

            cloud_compat.save_cloud_session_meta('1327523', config_folder=cfg_dir, cookie_count=4)
            cloud_compat.update_cloud_remaining_time(
                '1327523', config_folder=cfg_dir, remaining_minutes=0, source='ocr'
            )

            data = build_account_cards_data(cfg_dir)
            by_key = {c['account_key']: c for c in data['cards']}
            self.assertEqual(by_key['1317250']['cloud_remaining_minutes'], 90)
            self.assertEqual(by_key['1327523']['cloud_remaining_minutes'], 0)

            app = QApplication.instance() or QApplication([])
            self.assertIsNotNone(app)
            tab = DailyReportTab.__new__(DailyReportTab)
            tab._selected_account = None
            tab._detail_mode = 'detail'
            tab._syncing = set()
            tab.cards_host = None
            tab.tr = lambda s: s
            card_ok = tab._build_account_card(by_key['1317250'], True)
            card_zero = tab._build_account_card(by_key['1327523'], True)
            texts_ok = [lbl.text() for lbl in card_ok.findChildren(QLabel)]
            texts_zero = [lbl.text() for lbl in card_zero.findChildren(QLabel)]
            self.assertIn('云鸣潮时长：1小时30分钟', texts_ok)
            self.assertIn('云鸣潮时长：0分钟', texts_zero)

    def test_wait_for_cloud_ready_updates_session_state_on_auth_error_and_success(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.tr = lambda msg, **kw: msg
        flow.log_info = Mock()
        flow.sleep = Mock()
        flow.sleep_check = Mock()
        flow.set_flow_detail = Mock()
        flow.info_set = Mock()
        flow._executor = SimpleNamespace(config_folder='configs')
        flow.wait_login = Mock(return_value=True)
        with patch.object(og, 'my_app', SimpleNamespace(logged_in=False)), \
                patch('src.cloud_compat.mark_cloud_session_expired') as exp_mock, \
                patch('src.cloud_compat.mark_cloud_session_valid') as val_mock:
            flow.check_cloud_status = Mock(side_effect=CloudAuthRequiredException('expired'))
            with self.assertRaises(CloudAuthRequiredException):
                flow._wait_for_cloud_ready(account_key='1317250')
            exp_mock.assert_called_once()
            val_mock.assert_not_called()

            exp_mock.reset_mock()
            flow.check_cloud_status = Mock(return_value=None)
            self.assertTrue(flow._wait_for_cloud_ready(account_key='1317250'))
            val_mock.assert_called_once()
            exp_mock.assert_not_called()

    def test_wait_for_cloud_ready_preserves_auth_fail_count_across_empty_frames(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.tr = lambda msg, **kw: msg
        flow.log_info = Mock()
        flow.sleep = Mock()
        flow.sleep_check = Mock()
        flow.set_flow_detail = Mock()
        flow.info_set = Mock()
        flow._executor = SimpleNamespace(config_folder='configs')
        flow.wait_login = Mock(return_value=False)

        calls = {'n': 0}

        def fake_status():
            calls['n'] += 1
            if calls['n'] in (1, 3, 5):
                flow._last_cloud_ocr_empty = False
                raise CloudAuthRequiredException('expired')
            # Empty/no-frame OCR polls must not reset auth_fail_count.
            flow._last_cloud_ocr_empty = True
            return None

        flow.check_cloud_status = Mock(side_effect=fake_status)
        with patch.object(og, 'my_app', SimpleNamespace(logged_in=False)), \
                patch('src.cloud_compat.mark_cloud_session_expired') as exp_mock:
            with self.assertRaises(CloudAuthRequiredException):
                flow._wait_for_cloud_ready(account_key='1317250')
            self.assertEqual(calls['n'], 5)
            exp_mock.assert_called_once()

    def test_start_client_closes_default_profile_browser_when_switching_to_account_profile(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.tr = lambda msg, **kw: msg
        flow.log_info = Mock()
        flow.log_warning = Mock()
        flow.set_flow_detail = Mock()
        flow._executor = SimpleNamespace(config_folder='configs')
        flow._remaining_steps = [{'id': 'login', 'params': {'账号来源': '从已配置账号选择', '选择账号': '1317250'}}]
        flow._switch_device = Mock()
        flow._wait_for_cloud_ready = Mock(return_value=True)
        flow._is_cloud_flow = Mock(return_value=True)

        class BrowserCaptureMethod:
            def __init__(self):
                self.page = object()

        dm = SimpleNamespace(
            browser_config={},
            capture_method=BrowserCaptureMethod(),
            get_preferred_device=lambda: {'device': 'browser'},
            do_start=Mock(),
        )
        with patch.object(og, 'device_manager', dm), \
                patch('config.set_server_override'), \
                patch('src.ak_accel_patch.ensure_accelerated_for_server'), \
                patch('src.schedule_runtime.scheduled_device', return_value='browser'), \
                patch('src.cloud_compat.cloud_profile_dir_for_account', return_value=r'C:\profiles\1317250'), \
                patch('src.cloud_compat.close_cloud_browser') as close_mock:
            flow._start_client('国服', device='云鸣潮')
            close_mock.assert_called_once_with(dm)
            self.assertEqual(dm.browser_config['user_data_dir'], r'C:\profiles\1317250')

    def test_start_client_does_not_close_non_browser_capture_method(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.tr = lambda msg, **kw: msg
        flow.log_info = Mock()
        flow.log_warning = Mock()
        flow.set_flow_detail = Mock()
        flow._executor = SimpleNamespace(config_folder='configs')
        flow._remaining_steps = [{'id': 'login', 'params': {'账号来源': '从已配置账号选择', '选择账号': '1317250'}}]
        flow._switch_device = Mock()
        flow._wait_for_cloud_ready = Mock(return_value=True)
        flow._is_cloud_flow = Mock(return_value=True)

        class BitBltCaptureMethod:
            pass

        dm = SimpleNamespace(
            browser_config={},
            capture_method=BitBltCaptureMethod(),
            get_preferred_device=lambda: {'device': 'windows'},
            do_start=Mock(),
        )
        with patch.object(og, 'device_manager', dm), \
                patch('config.set_server_override'), \
                patch('src.ak_accel_patch.ensure_accelerated_for_server'), \
                patch('src.schedule_runtime.scheduled_device', return_value='browser'), \
                patch('src.cloud_compat.cloud_profile_dir_for_account', return_value=r'C:\profiles\1317250'), \
                patch('src.cloud_compat.close_cloud_browser') as close_mock:
            flow._start_client('国服', device='云鸣潮')
            close_mock.assert_not_called()
            self.assertEqual(dm.browser_config['user_data_dir'], r'C:\profiles\1317250')

    def test_account_dashboard_exposes_cloud_badge_and_fixed_pill_size(self):
        from PySide6.QtWidgets import QApplication, QLabel, QSizePolicy
        from src.gui.DailyReportTab import DailyReportTab, _pill
        from src.task.account.AccountProfileStore import build_account_cards_data

        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, 'configs')
            os.makedirs(cfg_dir)
            from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore
            MultiAccountConfigStore(cfg_dir).save([
                {'account_key': '1317250', 'server': '国服', 'task': None, 'config': {}, 'enabled': True},
                {'account_key': '1327523', 'server': '国服', 'task': None, 'config': {}, 'enabled': True},
            ])
            cloud_compat.save_cloud_session_meta('1317250', config_folder=cfg_dir, cookie_count=5, browser='msedge')

            data = build_account_cards_data(cfg_dir)
            by_key = {c['account_key']: c for c in data['cards']}
            self.assertTrue(by_key['1317250']['has_cloud_session'])
            self.assertEqual(by_key['1317250']['cloud_cookie_count'], 5)
            self.assertFalse(by_key['1327523']['has_cloud_session'])

            app = QApplication.instance() or QApplication([])
            self.assertIsNotNone(app)
            pill = _pill('云鸣潮', '#A78BFA', True)
            self.assertEqual(pill.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Fixed)
            self.assertEqual(pill.sizePolicy().verticalPolicy(), QSizePolicy.Policy.Fixed)

            tab = DailyReportTab.__new__(DailyReportTab)
            tab._selected_account = None
            tab._detail_mode = 'detail'
            tab._syncing = set()
            tab.cards_host = None
            tab.tr = lambda s: s
            card_cloud = tab._build_account_card(by_key['1317250'], True)
            card_plain = tab._build_account_card(by_key['1327523'], True)
            cloud_texts = [lbl.text() for lbl in card_cloud.findChildren(QLabel)]
            plain_texts = [lbl.text() for lbl in card_plain.findChildren(QLabel)]
            self.assertIn('云鸣潮', cloud_texts)
            self.assertNotIn('云鸣潮', plain_texts)

    def test_account_dashboard_shows_kuro_checkin_status(self):
        import json
        from PySide6.QtWidgets import QApplication, QLabel
        from src.endgame.kurobbs import beijing_today
        from src.gui.DailyReportTab import DailyReportTab
        from src.task.account.AccountProfileStore import AccountProfileStore, build_account_cards_data
        from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore

        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, 'configs')
            os.makedirs(os.path.join(cfg_dir, 'endgame'))
            MultiAccountConfigStore(cfg_dir).save([
                {'account_key': '1317250', 'server': '国服', 'task': None, 'config': {}, 'enabled': True},
                {'account_key': '1327523', 'server': '国服', 'task': None, 'config': {}, 'enabled': True},
            ])
            prof = AccountProfileStore(cfg_dir)
            prof.update_identity('1317250', kuro_token='tok-a')
            prof.update_identity('1327523', kuro_token='tok-b')
            today, _ = beijing_today()
            with open(os.path.join(cfg_dir, 'endgame', 'kurobbs_checkin.json'), 'w', encoding='utf-8') as f:
                json.dump({'1317250': {'last_date': today, 'summary': '游戏签到成功'}}, f)

            data = build_account_cards_data(cfg_dir)
            by_key = {c['account_key']: c for c in data['cards']}
            self.assertTrue(by_key['1317250']['kuro_checkin_done'])
            self.assertFalse(by_key['1327523']['kuro_checkin_done'])

            app = QApplication.instance() or QApplication([])
            self.assertIsNotNone(app)
            tab = DailyReportTab.__new__(DailyReportTab)
            tab._selected_account = None
            tab._detail_mode = 'detail'
            tab._syncing = set()
            tab.cards_host = None
            tab.tr = lambda s: s
            card_done = tab._build_account_card(by_key['1317250'], True)
            card_todo = tab._build_account_card(by_key['1327523'], True)
            texts_done = [lbl.text() for lbl in card_done.findChildren(QLabel)]
            texts_todo = [lbl.text() for lbl in card_todo.findChildren(QLabel)]
            self.assertIn('库街区签到：✓ 已签到', texts_done)
            self.assertIn('库街区签到：○ 未签到', texts_todo)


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

    def test_queue_preference_popup_clicks_speed_priority_instead_of_queue(self):
        task = self._make_task(is_browser=True)
        task.log_info = Mock()
        task.click = Mock()
        boxes = [
            SimpleNamespace(name='排队模式偏好'),
            SimpleNamespace(name='游戏体验优先'),
            SimpleNamespace(name='排队速度优先'),
            SimpleNamespace(name='选择当前排队人数较少的大区进入游戏'),
        ]
        result = task.check_cloud_status(boxes)
        self.assertEqual(result, 'popup')
        task.click.assert_called_once()
        self.assertEqual(task.click.call_args[0][0].name, '排队速度优先')
        self.assertTrue(task.login_screen_visible)

    def test_free_time_popup_clicks_claim_button(self):
        task = self._make_task(is_browser=True)
        task.log_info = Mock()
        task.click = Mock()
        boxes = [
            SimpleNamespace(name='每日免费时长'),
            SimpleNamespace(name='立即领取'),
        ]
        result = task.check_cloud_status(boxes)
        self.assertEqual(result, 'popup')
        task.click.assert_called_once()
        self.assertEqual(task.click.call_args[0][0].name, '立即领取')
        self.assertTrue(task.login_screen_visible)

    def test_ban_popup_324_parsed_and_clicks_confirm_logout(self):
        from src.task.BaseWWTask import AccountBannedException, parse_ban_popup_text

        raw_text = '【网络错误】【错误码：324】该账号由于第三方软件，已被封禁，剩余时间\n2小时33分钟，如有疑问请联系客服处理。'
        info = parse_ban_popup_text(raw_text)
        self.assertIsNotNone(info)
        self.assertEqual(info['remaining_text'], '2小时33分钟')

        task = self._make_task(is_browser=True)
        task._flow_account_key = '1327523'
        task._target_account_key = lambda: '1327523'
        task.record_account_ban = Mock()
        task.screenshot = Mock()
        task.click = Mock()
        task.click_relative = Mock()
        boxes = [
            SimpleNamespace(name=raw_text),
            SimpleNamespace(name='确认登出'),
        ]
        with self.assertRaises(AccountBannedException):
            task.check_cloud_status(boxes)
        task.record_account_ban.assert_called_once()
        task.click.assert_called_once()
        self.assertEqual(task.click.call_args[0][0].name, '确认登出')
        task.click_relative.assert_not_called()

    def test_wait_for_cloud_ready_retries_transient_web_auth_before_failing(self):
        from src.task.BaseWWTask import CloudAuthRequiredException

        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.tr = lambda msg, **kw: msg
        flow.log_info = Mock()
        flow.sleep = Mock()
        flow.sleep_check = Mock()
        flow.set_flow_detail = Mock()
        flow.info_set = Mock()
        flow.wait_login = Mock(return_value=True)
        with patch.object(og, 'my_app', SimpleNamespace(logged_in=False)):
            flow.check_cloud_status = Mock(side_effect=[
                CloudAuthRequiredException('transient 1'),
                CloudAuthRequiredException('transient 2'),
                None,
            ])
            self.assertTrue(flow._wait_for_cloud_ready(account_key='1327523'))
            self.assertEqual(flow.check_cloud_status.call_count, 3)

            flow.check_cloud_status = Mock(side_effect=CloudAuthRequiredException('persistent'))
            with self.assertRaises(CloudAuthRequiredException):
                flow._wait_for_cloud_ready(account_key='1327523')
            self.assertEqual(flow.check_cloud_status.call_count, 3)

    def test_wait_for_cloud_ready_retries_auth_after_15s_and_marks_valid_on_queue(self):
        from src.task.BaseWWTask import CloudAuthRequiredException

        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.tr = lambda msg, **kw: msg
        flow.log_info = Mock()
        flow.sleep = Mock()
        flow.sleep_check = Mock()
        flow.set_flow_detail = Mock()
        flow.info_set = Mock()
        flow.wait_login = Mock(side_effect=[False, True])
        flow._executor = SimpleNamespace(config_folder='.')
        with patch.object(og, 'my_app', SimpleNamespace(logged_in=False)), \
                patch('src.cloud_compat.mark_cloud_session_valid') as mark_valid, \
                patch('src.task.CustomFlowTask.time.monotonic', side_effect=[
                    0.0,   # launch_at
                    20.0,  # loop 1 (>15s elapsed)
                    22.0,  # loop 2 (queue)
                    27.0,  # deadline extend
                    28.0,  # loop 3
                    30.0,  # diag check
                    35.0,  # loop 4 (login ready)
                ]):
            flow.wait_login = Mock(side_effect=[False, True])
            flow.check_cloud_status = Mock(side_effect=[
                CloudAuthRequiredException('late transient'),
                'queue',
                None,
                None,
            ])
            self.assertTrue(flow._wait_for_cloud_ready(account_key='1317250'))
            self.assertGreaterEqual(flow.check_cloud_status.call_count, 3)
            self.assertGreaterEqual(mark_valid.call_count, 1)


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

    def test_flow_step_start_game_exposes_device_option(self):
        from src.task.routine.FlowSteps import (
            DEVICE_CLOUD, DEVICE_FOLLOW, DEVICE_KEY, DEVICE_PC,
            ENTRIES_BY_ID, SERVER_CN, describe_params,
        )
        entry = ENTRIES_BY_ID['start_game']
        self.assertEqual(entry.default_config.get(DEVICE_KEY), DEVICE_FOLLOW)
        self.assertEqual(
            entry.config_type[DEVICE_KEY]['options'],
            [DEVICE_FOLLOW, DEVICE_PC, DEVICE_CLOUD],
        )
        self.assertEqual(
            describe_params(entry, {'服务器': SERVER_CN, DEVICE_KEY: DEVICE_FOLLOW}),
            ['服务器 国服'],
        )
        self.assertEqual(
            describe_params(entry, {'服务器': SERVER_CN, DEVICE_KEY: DEVICE_CLOUD}),
            ['服务器 国服', '运行设备 云鸣潮'],
        )

    def test_start_client_switches_to_cloud_device(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.tr = lambda msg, **kw: msg
        flow.log_info = Mock()
        flow.log_warning = Mock()
        flow.set_flow_detail = Mock()
        flow.info_set = Mock()
        flow.sleep = Mock()
        flow._wait_for_cloud_ready = Mock(return_value=True)
        flow._flow_device_override = None
        dm = SimpleNamespace(
            config={'preferred': 'pc'},
            device_dict={
                'pc': {'imei': 'pc', 'device': 'windows'},
                'browser': {'imei': 'browser', 'device': 'browser'},
            },
            capture_method=SimpleNamespace(page=object(), connected=lambda: True),
            get_preferred_device=lambda: {'device': 'windows'},
            do_start=Mock(),
            stop_hwnd=Mock(),
        )
        with patch.object(og, 'device_manager', dm):
            flow._start_client('国服', device='云鸣潮')
        self.assertEqual(flow._flow_device_override, 'browser')
        self.assertEqual(dm.config['preferred'], 'browser')
        dm.do_start.assert_called_once()
        flow._wait_for_cloud_ready.assert_called_once()

    def test_start_client_switches_back_from_cloud_to_pc(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.tr = lambda msg, **kw: msg
        flow.log_info = Mock()
        flow.log_warning = Mock()
        flow.set_flow_detail = Mock()
        flow.info_set = Mock()
        flow.sleep = Mock()
        flow._wait_for_login_or_main = Mock()
        flow._flow_device_override = 'browser'
        flow.start_device = Mock(return_value=True)
        cm = SimpleNamespace(close=Mock())
        dm = SimpleNamespace(
            config={'preferred': 'browser'},
            device_dict={
                'pc': {'imei': 'pc', 'device': 'windows'},
                'browser': {'imei': 'browser', 'device': 'browser'},
            },
            capture_method=cm,
            hwnd_window=None,
            get_preferred_device=lambda: {'device': 'browser'},
            do_start=Mock(),
            stop_hwnd=Mock(),
        )
        with patch.object(og, 'device_manager', dm), \
                patch('config.configured_client_path', return_value=''):
            flow._start_client('国际服', device='PC 客户端')
        self.assertEqual(flow._flow_device_override, 'pc')
        self.assertEqual(dm.config['preferred'], 'pc')
        cm.close.assert_called_once()
        dm.do_start.assert_called_once()
        flow.start_device.assert_called_once()
        flow._wait_for_login_or_main.assert_called_once()

    def test_start_client_rejects_global_with_explicit_cloud_before_switching(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.tr = lambda msg, **kw: msg
        flow.log_warning = Mock()
        flow._flow_device_override = None
        dm = SimpleNamespace(
            config={'preferred': 'pc'},
            device_dict={'browser': {'imei': 'browser', 'device': 'browser'}},
            do_start=Mock(),
        )
        with patch.object(og, 'device_manager', dm):
            with self.assertRaises(RuntimeError):
                flow._start_client('国际服', device='云鸣潮')
        self.assertEqual(dm.config['preferred'], 'pc')
        dm.do_start.assert_not_called()

    def test_start_client_preselects_upcoming_cloud_account_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, 'configs')
            os.makedirs(cfg_dir)
            flow = CustomFlowTask.__new__(CustomFlowTask)
            flow.tr = lambda msg, **kw: msg
            flow.log_info = Mock()
            flow.log_warning = Mock()
            flow.set_flow_detail = Mock()
            flow.info_set = Mock()
            flow.sleep = Mock()
            flow._wait_for_cloud_ready = Mock(return_value=True)
            flow._flow_device_override = None
            flow._executor = SimpleNamespace(config_folder=cfg_dir)
            flow._remaining_steps = [
                {'id': 'login', 'enabled': True, 'params': {'账号来源': '从已配置账号选择', '选择账号': '1510531'}},
            ]
            seen_profile = {}

            def fake_do_start():
                seen_profile['dir'] = dm.browser_config.get('user_data_dir')

            dm = SimpleNamespace(
                config={'preferred': 'pc'},
                browser_config={},
                device_dict={
                    'pc': {'imei': 'pc', 'device': 'windows'},
                    'browser': {'imei': 'browser', 'device': 'browser'},
                },
                capture_method=None,
                get_preferred_device=lambda: {'device': 'windows'},
                do_start=Mock(side_effect=fake_do_start),
                stop_hwnd=Mock(),
            )
            with patch.object(og, 'device_manager', dm):
                flow._start_client('国服', device='云鸣潮')

            self.assertIn('1510531', seen_profile.get('dir', ''))
            self.assertIn('cloud_profiles', seen_profile.get('dir', ''))
            flow._wait_for_cloud_ready.assert_called_once_with(account_key='1510531')

    def test_cloud_window_liveness_ignores_dead_pc_hwnd(self):
        from src.task.RoutineTask import RoutineTask

        dead_hwnd = SimpleNamespace(exists=False, hwnd=0)
        cm_alive = SimpleNamespace(page=object(), connected=Mock(return_value=True))
        cm_dead = SimpleNamespace(page=object(), connected=Mock(return_value=False))
        dm_alive = SimpleNamespace(
            hwnd_window=dead_hwnd,
            capture_method=cm_alive,
            get_preferred_device=lambda: {'device': 'browser'},
        )
        dm_dead = SimpleNamespace(
            hwnd_window=dead_hwnd,
            capture_method=cm_dead,
            get_preferred_device=lambda: {'device': 'browser'},
        )

        # RoutineTask._is_game_window_alive
        rt = RoutineTask.__new__(RoutineTask)
        rt._executor = SimpleNamespace(device_manager=dm_alive)
        rt.is_browser = lambda: True
        self.assertTrue(rt._is_game_window_alive())
        rt._executor = SimpleNamespace(device_manager=dm_dead)
        self.assertFalse(rt._is_game_window_alive())

        # CustomFlowTask._is_game_window_alive
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow._executor = SimpleNamespace(device_manager=dm_alive)
        flow._is_cloud_flow = lambda: True
        self.assertTrue(flow._is_game_window_alive())
        flow._executor = SimpleNamespace(device_manager=dm_dead)
        self.assertFalse(flow._is_game_window_alive())

        # BaseWWTask._game_window_connected
        task = BaseWWTask.__new__(BaseWWTask)
        with patch.object(og, 'device_manager', dm_alive):
            self.assertTrue(task._game_window_connected())
        with patch.object(og, 'device_manager', dm_dead):
            self.assertFalse(task._game_window_connected())

    def test_custom_flow_raises_when_nested_routine_all_failed(self):
        from src.task.RoutineTask import RoutineTask

        with tempfile.TemporaryDirectory() as tmp:
            routine_stub = SimpleNamespace(
                config={},
                results=[
                    ('无音清剿', 'failed', '游戏窗口已关闭'),
                    ('活跃度', 'failed', '游戏窗口已关闭'),
                ],
                _stamina_overrides=None,
                run_selected_plan=Mock(),
            )
            flow = CustomFlowTask.__new__(CustomFlowTask)
            flow.tr = lambda msg, **kw: msg
            flow.set_flow_detail = Mock()
            flow._flow_account_key = None
            flow._active_flow_settings = {}
            flow._executor = SimpleNamespace(
                config_folder=tmp,
                get_task_by_class=lambda cls: routine_stub if cls is RoutineTask else None,
                get_all_tasks=lambda: [],
            )
            with patch('src.task.CustomFlowTask.routine_plan_options', return_value=['临时']), \
                    patch('src.schedule_runtime.scheduled_stamina_overrides', return_value={}):
                with self.assertRaises(RuntimeError) as ctx:
                    flow._run_task_step({'任务': '日常一条龙', '计划': '临时'})
            self.assertIn('0/2', str(ctx.exception))

    def test_exit_game_step_exposes_return_device_and_switches_back(self):
        from src.task.routine.FlowSteps import (
            DEVICE_CLOUD, DEVICE_FOLLOW, DEVICE_KEEP, DEVICE_PC,
            ENTRIES_BY_ID, SWITCH_BACK_DEVICE_KEY, describe_params,
        )

        entry = ENTRIES_BY_ID['exit_game']
        self.assertEqual(entry.default_config.get(SWITCH_BACK_DEVICE_KEY), DEVICE_FOLLOW)
        self.assertEqual(
            entry.config_type[SWITCH_BACK_DEVICE_KEY]['options'],
            [DEVICE_FOLLOW, DEVICE_PC, DEVICE_CLOUD, DEVICE_KEEP],
        )
        self.assertEqual(describe_params(entry, {SWITCH_BACK_DEVICE_KEY: DEVICE_FOLLOW}), [])
        self.assertEqual(
            describe_params(entry, {SWITCH_BACK_DEVICE_KEY: DEVICE_PC}),
            ['切回运行设备 PC 客户端'],
        )

        # Follow default (pc) switches back from cloud to PC and calls do_start()
        flow = self._make_flow()
        flow._flow_device_override = 'browser'
        cm = SimpleNamespace(close=Mock())
        dm = SimpleNamespace(
            config={'preferred': 'browser'},
            device_dict={
                'pc': {'imei': 'pc', 'device': 'windows'},
                'browser': {'imei': 'browser', 'device': 'browser'},
            },
            capture_method=cm,
            do_start=Mock(),
            stop_hwnd=Mock(),
        )
        with patch.object(og, 'device_manager', dm), \
                patch.object(og, 'my_app', SimpleNamespace(logged_in=True)), \
                patch('config.get_default_device', return_value='pc'), \
                patch('src.bootstrap.suppress_auto_exit') as sup:
            sup.return_value.__enter__ = Mock()
            sup.return_value.__exit__ = Mock(return_value=False)
            flow._stop_client(return_device=DEVICE_FOLLOW)
        self.assertIsNone(flow._flow_device_override)
        self.assertEqual(dm.config['preferred'], 'pc')
        dm.do_start.assert_called_once()

        # DEVICE_KEEP leaves preferred device untouched
        flow2 = self._make_flow()
        flow2._flow_device_override = 'browser'
        dm2 = SimpleNamespace(
            config={'preferred': 'browser'},
            device_dict={
                'pc': {'imei': 'pc', 'device': 'windows'},
                'browser': {'imei': 'browser', 'device': 'browser'},
            },
            capture_method=SimpleNamespace(close=Mock()),
            do_start=Mock(),
            stop_hwnd=Mock(),
        )
        with patch.object(og, 'device_manager', dm2), \
                patch.object(og, 'my_app', SimpleNamespace(logged_in=True)), \
                patch('src.bootstrap.suppress_auto_exit') as sup:
            sup.return_value.__enter__ = Mock()
            sup.return_value.__exit__ = Mock(return_value=False)
            flow2._stop_client(return_device=DEVICE_KEEP)
        self.assertEqual(dm2.config['preferred'], 'browser')
        dm2.do_start.assert_not_called()

    def test_device_priority_schedule_over_flow_over_default(self):
        from src.task.CustomFlowTask import resolve_flow_device
        from src.task.routine.FlowSteps import DEVICE_CLOUD, DEVICE_FOLLOW, DEVICE_PC

        # 计划任务显式指定 > 自定义任务流显式指定
        self.assertEqual(resolve_flow_device(DEVICE_PC, scheduled='browser', default_device='pc'),
                         ('browser', 'schedule'))
        self.assertEqual(resolve_flow_device(DEVICE_CLOUD, scheduled='pc', default_device='browser'),
                         ('pc', 'schedule'))
        # 计划任务跟随默认 -> 顺延到自定义任务流
        self.assertEqual(resolve_flow_device(DEVICE_CLOUD, scheduled=None, default_device='pc'),
                         ('browser', 'flow'))
        self.assertEqual(resolve_flow_device(DEVICE_PC, scheduled=None, default_device='browser'),
                         ('pc', 'flow'))
        # 计划任务和自定义任务流都跟随默认 -> 顺延到全局默认
        self.assertEqual(resolve_flow_device(DEVICE_FOLLOW, scheduled=None, default_device='pc'),
                         ('pc', 'default'))
        self.assertEqual(resolve_flow_device(DEVICE_FOLLOW, scheduled=None, default_device='browser'),
                         ('browser', 'default'))

        # 验证 _start_client 与 _is_cloud_flow 运行时同样遵守 计划任务 > 自定义任务流
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.tr = lambda msg, **kw: msg
        flow.log_info = Mock()
        flow.log_warning = Mock()
        flow.set_flow_detail = Mock()
        flow._switch_device = Mock()
        flow._wait_for_cloud_ready = Mock(return_value=True)
        flow._next_cloud_account = Mock(return_value=None)
        dm = SimpleNamespace(
            capture_method=None,
            do_start=Mock(),
            stop_hwnd=Mock(),
            get_preferred_device=lambda: {'device': 'windows'},
        )
        with patch.object(og, 'device_manager', dm), \
                patch('src.schedule_runtime.scheduled_device', return_value='browser'):
            self.assertTrue(flow._is_cloud_flow())
            flow._start_client('国服', device=DEVICE_PC)
        self.assertEqual(flow._flow_device_override, 'browser')
        flow._switch_device.assert_called_once_with('browser')

    def test_web_auth_modal_over_start_game_button_raises(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task.is_browser = Mock(return_value=True)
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
        boxes = [
            SimpleNamespace(name='KURO GAMES'),
            SimpleNamespace(name='+86'),
            SimpleNamespace(name='请输入手机号'),
            SimpleNamespace(name='获取验证码'),
            SimpleNamespace(name='登录'),
            SimpleNamespace(name='开始游戏'),
        ]
        with self.assertRaises(CloudAuthRequiredException):
            task.check_cloud_status(boxes)
        task.log_warning.assert_called_once()

    def test_free_time_popup_clicks_variant_claim_buttons(self):
        for label in ('免费领取', '点击领取', '领取15分钟'):
            task = BaseWWTask.__new__(BaseWWTask)
            task.is_browser = Mock(return_value=True)
            task.tr = lambda msg, **kw: msg
            task.log_info = Mock()
            task.log_error = Mock()
            task.log_warning = Mock()
            task.click = Mock()
            task.set_flow_detail = Mock()
            task.login_screen_visible = False
            task.find_boxes = BaseWWTask.find_boxes.__get__(task, BaseWWTask) if hasattr(BaseWWTask, 'find_boxes') else (
                lambda texts, boundary=None, match=None: [
                    b for b in texts if match is not None and match.search(b.name)
                ]
            )
            boxes = [
                SimpleNamespace(name='每日免费时长'),
                SimpleNamespace(name=label),
            ]
            self.assertEqual(task.check_cloud_status(boxes), 'popup', msg=label)
            task.click.assert_called_once()
            self.assertEqual(task.click.call_args[0][0].name, label)

    def test_multi_account_cloud_start_game_failure_continues_at_switch_account(self):
        from src.task.BaseWWTask import AccountBannedException, CloudAuthRequiredException

        for exc in (
            CloudAuthRequiredException('web session expired'),
            AccountBannedException('account banned'),
        ):
            executed = []
            flow = CustomFlowTask.__new__(CustomFlowTask)
            flow.tr = lambda msg, **kw: msg
            flow.log_info = Mock()
            flow.log_warning = Mock()
            flow.log_error = Mock()
            flow.info_set = Mock()
            flow.screenshot = Mock()
            flow.record_account_ban = Mock()
            flow._game_window_connected = Mock(return_value=False)
            flow._step_label = lambda sid, params: f'{sid}:{params.get("账号", "")}'
            flow._resolve_flow_name = lambda cfg: 'test_cloud_multi'
            from src.task.CustomFlowTask import FLOW_SELECTOR
            flow.config = {FLOW_SELECTOR: 'test_cloud_multi'}

            steps = [
                {'id': 'start_game', 'enabled': True, 'params': {'服务器': '国服', '运行设备': '云鸣潮'}},
                {'id': 'login', 'enabled': True, 'params': {'账号': 'acct1'}},
                {'id': 'run_task', 'enabled': True, 'params': {'账号': 'acct1'}},
                {'id': 'switch_account', 'enabled': True, 'params': {'账号': 'acct2'}},
                {'id': 'run_task', 'enabled': True, 'params': {'账号': 'acct2'}},
                {'id': 'exit_game', 'enabled': True, 'params': {}},
            ]

            def fake_run_step(step_id, params):
                executed.append(step_id)
                if step_id == 'start_game':
                    raise exc

            flow._run_step_with_restart_retry = fake_run_step
            fake_store = SimpleNamespace(
                load=lambda: {'test_cloud_multi': steps},
                settings_for=lambda *a, **kw: {},
                settings_path=SimpleNamespace(exists=lambda: False),
            )
            flow._executor = SimpleNamespace(config_folder='.')
            with patch('src.task.CustomFlowTask.FlowStepStore', return_value=fake_store), \
                    patch('src.task.CustomFlowTask.WWOneTimeTask.run', return_value=None), \
                    patch('src.schedule_runtime.scheduled_plan_for', return_value='test_cloud_multi'):
                flow.run()

            self.assertEqual(
                executed,
                ['start_game', 'switch_account', 'run_task', 'exit_game'],
                msg=type(exc).__name__,
            )
            statuses = [entry['status'] for entry in flow.step_status]
            self.assertEqual(statuses[1:3], ['skipped', 'skipped'], msg=type(exc).__name__)
            self.assertEqual(statuses[3:], ['success', 'success', 'success'], msg=type(exc).__name__)

    def test_find_treasure_icon_uses_wider_box_and_cloud_threshold(self):
        for is_cloud, expected_threshold in ((True, 0.72), (False, 0.8)):
            task = BaseWWTask.__new__(BaseWWTask)
            task.is_browser = Mock(return_value=is_cloud)
            task.box_of_screen = Mock(return_value='box')
            task.find_one = Mock(return_value='icon')
            self.assertEqual(task.find_treasure_icon(), 'icon')
            task.box_of_screen.assert_called_once_with(0.01, 0.06, 0.99, 0.92, hcenter=True, vcenter=True)
            task.find_one.assert_called_once_with('treasure_icon', box='box', threshold=expected_threshold, target_height=720)

    def test_do_walk_to_box_recenters_when_treasure_drifts_laterally(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task.wait_until = lambda pred, **_kw: pred()
        task.next_frame = Mock()
        task.width_of_screen = lambda ratio: 1920 * ratio
        task.height_of_screen = lambda ratio: 1080 * ratio
        task.find_one = Mock(return_value=None)
        task.log_info = Mock()
        task.tr = lambda s, **_kw: s
        keys_down = []
        task.send_key_down = lambda k: keys_down.append(k)
        task.send_key_up = Mock()

        positions = iter([
            SimpleNamespace(center=lambda: (960, 760)),   # wait_until
            SimpleNamespace(center=lambda: (960, 760)),   # centered bottom -> 's'
            SimpleNamespace(center=lambda: (1350, 760)),  # drifted right -> 'd'
            SimpleNamespace(center=lambda: (960, 760)),   # back to center -> 's'
        ])
        end_states = iter([False, False, False, False, True])

        result = task.do_walk_to_box(
            lambda: next(positions),
            time_out=10,
            end_condition=lambda: next(end_states),
        )
        self.assertTrue(result)
        self.assertEqual(keys_down, ['s', 'd', 's'])

    def test_stop_client_clears_stale_pc_hwnd_and_interaction_state(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.tr = lambda msg, **kw: msg
        flow.log_info = Mock()
        flow.set_flow_detail = Mock()
        flow.sleep = Mock()
        flow._is_cloud_flow = Mock(return_value=False)
        flow._apply_return_device = Mock()
        hwnd_window = SimpleNamespace(hwnd=13632780, top_hwnd=13632780, exists=True)
        interaction = SimpleNamespace(_dynamic_target_hwnd=13632780, _activated_hwnds=(13632780,))
        dm = SimpleNamespace(
            hwnd_window=hwnd_window,
            interaction=interaction,
            stop_hwnd=Mock(),
            do_refresh=Mock(),
        )
        with patch.object(og, 'device_manager', dm), \
                patch.object(og, 'my_app', SimpleNamespace(logged_in=True)), \
                patch('src.bootstrap.suppress_auto_exit') as sup, \
                patch('src.schedule_runtime.set_current_account'):
            sup.return_value.__enter__ = Mock()
            sup.return_value.__exit__ = Mock(return_value=False)
            flow._stop_client()
        dm.stop_hwnd.assert_called_once()
        dm.do_refresh.assert_called_once_with(True)
        self.assertEqual(hwnd_window.hwnd, 0)
        self.assertEqual(hwnd_window.top_hwnd, 0)
        self.assertFalse(hwnd_window.exists)
        self.assertEqual(interaction._dynamic_target_hwnd, 0)
        self.assertEqual(interaction._activated_hwnds, ())
