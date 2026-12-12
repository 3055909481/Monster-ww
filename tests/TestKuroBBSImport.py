"""Unit tests for KuroBBS resonator roster importer."""

import datetime
import tempfile
import threading
import unittest
from unittest import mock

from Mon.util.config import Config
from src.char.BaseChar import Elements
import src.endgame.kurobbs as kurobbs_mod
from src.endgame.kurobbs import (
    COMMUNITY_SIGN_URL,
    DEFAULT_ROLE_URL,
    GAME_SIGN_URL,
    REQUEST_TOKEN_URL,
    ROLE_DATA_URL,
    SDK_LOGIN_APP_URL,
    SDK_LOGIN_H5_URL,
    beijing_today,
    capture_kurobbs_web_token,
    checkin_kurobbs,
    fetch_bound_roles,
    import_kurobbs_roster,
    load_kurobbs_config,
    login_kurobbs_sms,
    maybe_daily_kurobbs_checkin,
    parse_kurobbs_roles,
    run_all_due_kurobbs_checkins,
    save_kurobbs_config,
    start_background_checkin,
)
from src.endgame.roster import RosterBook


class _FakeResp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f'HTTP {self.status_code}')

    def json(self):
        return self._payload


class KuroBBSImportTest(unittest.TestCase):
    def test_parse_kurobbs_roles_maps_chars_and_rover_forms(self):
        payload = {
            'roleList': [
                {'roleName': '守岸人', 'chainUnlockNum': 2},
                {'roleName': '今汐', 'chainUnlockNum': 6},
                {'roleName': '漂泊者·衍射', 'chainUnlockNum': 6},
                {'roleName': '漂泊者·湮灭', 'chainUnlockNum': 4},
                {'roleName': '未知新角色', 'chainUnlockNum': 1},
            ]
        }
        res = parse_kurobbs_roles(payload, role_id='111233573', role_name='终端')
        self.assertEqual(res.roles, {'ShoreKeeper': 2, 'Jinhsi': 6})
        self.assertEqual(res.rover_forms[Elements.SPECTRO], 6)
        self.assertEqual(res.rover_forms[Elements.HAVOC], 4)
        self.assertEqual(res.unmatched, ('未知新角色',))

    def test_fetch_bound_roles_and_auth_failure(self):
        session = mock.Mock()
        session.post.return_value = _FakeResp({
            'code': 200,
            'data': [{'roleId': '111233573', 'roleName': '终端', 'serverId': 'srv1', 'serverName': '鸣潮'}],
        })
        roles = fetch_bound_roles('tok', session=session)
        self.assertEqual(len(roles), 1)
        self.assertEqual(roles[0]['roleId'], '111233573')

        session.post.return_value = _FakeResp({'code': 220, 'msg': '登录已过期'})
        with self.assertRaises(ValueError):
            fetch_bound_roles('tok', session=session)

    def test_import_kurobbs_roster_replace_and_merge_modes(self):
        session = mock.Mock()
        session.post.side_effect = [
            _FakeResp({'code': 200, 'data': {'defaultRoleList': [
                {'gameId': 3, 'roleId': '1001', 'roleName': 'A', 'serverId': 's1', 'userId': '9001'},
            ]}}),
            _FakeResp({'code': 200, 'data': {'accessToken': 'bat_xyz'}}),  # requestToken
            _FakeResp({'code': 200, 'data': {}}),  # refreshData
            _FakeResp({'code': 200, 'data': {'roleList': [
                {'roleName': '心', 'chainUnlockNum': 3},
                {'roleName': '守岸人', 'chainUnlockNum': 1},
            ]}}),
        ]
        existing = RosterBook(chains={'Jinhsi': 2}, members={'Jinhsi'})
        new_book, result = import_kurobbs_roster('tok', replace_owned=True, existing_book=existing, session=session)
        self.assertEqual(result.role_id, '1001')
        self.assertEqual(new_book.members, {'Hsin', 'ShoreKeeper'})
        self.assertEqual(new_book.chains['Hsin'], 3)
        self.assertEqual(new_book.chains['Jinhsi'], 2)  # chain preserved even when unchecked

        req_tok_call = session.post.call_args_list[1]
        self.assertEqual(req_tok_call.args[0], REQUEST_TOKEN_URL)
        self.assertEqual(req_tok_call.kwargs['headers']['source'], 'h5')
        role_data_call = session.post.call_args_list[3]
        self.assertEqual(role_data_call.args[0], ROLE_DATA_URL)
        self.assertEqual(role_data_call.kwargs['headers']['b-at'], 'bat_xyz')
        self.assertEqual(role_data_call.kwargs['headers']['source'], 'h5')

        session.post.side_effect = [
            _FakeResp({'code': 200, 'data': {'defaultRoleList': [
                {'gameId': 3, 'roleId': '1001', 'roleName': 'A', 'serverId': 's1', 'userId': '9001'},
            ]}}),
            _FakeResp({'code': 200, 'data': {'accessToken': 'bat_2'}}),  # requestToken
            _FakeResp({'code': 200, 'data': {}}),  # refreshData
            _FakeResp({'code': 200, 'data': {'roleList': [{'roleName': '心', 'chainUnlockNum': 4}]}}),
        ]
        merged, _ = import_kurobbs_roster('tok', role_id='1001', replace_owned=False, existing_book=existing, session=session)
        self.assertEqual(merged.members, {'Jinhsi', 'Hsin'})
        self.assertEqual(merged.chains['Hsin'], 4)


class KuroBBSCheckinTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.saved_folder = Config.config_folder
        self.cfg_dir = f'{self.temp.name}\\configs'
        Config.config_folder = self.cfg_dir

    def tearDown(self):
        Config.config_folder = self.saved_folder
        self.temp.cleanup()

    def test_config_isolated_per_account(self):
        save_kurobbs_config({'token': 'tok_a', 'role_id': '101', 'auto_checkin': True}, account='acc_a')
        save_kurobbs_config({'token': 'tok_b', 'role_id': '', 'auto_checkin': False}, account='acc_b')
        self.assertEqual(load_kurobbs_config(account='acc_a')['token'], 'tok_a')
        self.assertTrue(load_kurobbs_config(account='acc_a')['auto_checkin'])
        self.assertEqual(load_kurobbs_config(account='acc_b')['token'], 'tok_b')
        self.assertFalse(load_kurobbs_config(account='acc_b')['auto_checkin'])
        self.assertEqual(load_kurobbs_config(account='')['token'], '')

    def test_checkin_kurobbs_prefers_ww_role_and_signs_game_and_community(self):
        session = mock.Mock()
        session.post.side_effect = [
            _FakeResp({'code': 200, 'data': {'defaultRoleList': [
                {'gameId': 2, 'serverId': 'pgr', 'roleId': '111', 'userId': 999},
                {'gameId': 3, 'serverId': 'ww_srv', 'roleId': '222', 'userId': 999},
            ]}}),
            _FakeResp({'code': 200, 'success': True, 'msg': '请求成功'}),
            _FakeResp({'code': 200, 'success': True, 'msg': '签到成功'}),
        ]
        now = datetime.datetime(2026, 12, 5, 1, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
        res = checkin_kurobbs('tok_1', dev_code='DEV123', session=session, now=now)
        self.assertTrue(res.game_ok)
        self.assertTrue(res.community_ok)
        self.assertFalse(res.already_done)
        role_call = session.post.call_args_list[0]
        self.assertEqual(role_call.args[0], DEFAULT_ROLE_URL)
        self.assertEqual(role_call.kwargs['headers']['source'], 'h5')
        self.assertEqual(role_call.kwargs['headers']['devCode'], 'DEV123')
        game_call = session.post.call_args_list[1]
        self.assertEqual(game_call.args[0], GAME_SIGN_URL)
        self.assertEqual(game_call.kwargs['data']['roleId'], '222')
        self.assertEqual(game_call.kwargs['data']['reqMonth'], '12')
        comm_call = session.post.call_args_list[2]
        self.assertEqual(comm_call.args[0], COMMUNITY_SIGN_URL)

    def test_checkin_kurobbs_falls_back_to_android_when_h5_expired(self):
        session = mock.Mock()
        session.post.side_effect = [
            _FakeResp({'code': 220, 'msg': '登录已过期，请重新登录'}),  # defaultRole h5
            _FakeResp({'code': 200, 'data': {'defaultRoleList': [
                {'gameId': 3, 'serverId': 'ww_srv', 'roleId': '222', 'userId': 999},
            ]}}),  # defaultRole android
            _FakeResp({'code': 200, 'success': True, 'msg': '请求成功'}),
            _FakeResp({'code': 200, 'success': True, 'msg': '签到成功'}),
        ]
        res = checkin_kurobbs('tok_1', session=session)
        self.assertTrue(res.game_ok)
        self.assertTrue(res.community_ok)
        self.assertEqual(session.post.call_args_list[0].kwargs['headers']['source'], 'h5')
        self.assertEqual(session.post.call_args_list[1].kwargs['headers']['source'], 'android')
        self.assertEqual(session.post.call_args_list[2].kwargs['headers']['source'], 'android')

    def test_already_signed_treated_as_ok(self):
        session = mock.Mock()
        session.post.side_effect = [
            _FakeResp({'code': 200, 'data': {'defaultRoleList': [
                {'gameId': 3, 'serverId': 'ww_srv', 'roleId': '222', 'userId': 999},
            ]}}),
            _FakeResp({'code': 1511, 'success': False, 'msg': '请勿重复签到'}),
            _FakeResp({'code': 1511, 'success': False, 'msg': '今日已签到'}),
        ]
        res = checkin_kurobbs('tok_1', session=session)
        self.assertTrue(res.game_ok)
        self.assertTrue(res.community_ok)
        self.assertTrue(res.already_done)

    def test_maybe_daily_checkin_runs_once_per_beijing_day_and_dedups_tokens(self):
        save_kurobbs_config({'token': 'same_tok', 'role_id': '', 'auto_checkin': True}, account='acc_1')
        save_kurobbs_config({'token': 'same_tok', 'role_id': '', 'auto_checkin': True}, account='acc_2')
        save_kurobbs_config({'token': 'off_tok', 'role_id': '', 'auto_checkin': False}, account='acc_off')

        session = mock.Mock()
        session.post.return_value = _FakeResp({'code': 200, 'success': True, 'data': {
            'mine': {'userId': 1},
            'defaultRoleList': [{'gameId': 3, 'serverId': 's', 'roleId': 'r1', 'userId': 1}],
        }})
        day1 = datetime.datetime(2026, 12, 12, 9, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
        day2 = datetime.datetime(2026, 12, 13, 9, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))

        # acc_off disabled
        self.assertIsNone(maybe_daily_kurobbs_checkin(account='acc_off', session=session, now=day1))

        # run_all_due deduplicates acc_1 and acc_2 sharing same_tok
        res1 = run_all_due_kurobbs_checkins(['acc_1', 'acc_2', 'acc_off'], session=session, now=day1)
        self.assertEqual(list(res1.keys()), ['acc_1'])
        self.assertEqual(session.post.call_count, 3)

        # Calling again on same Beijing day is skipped
        self.assertIsNone(maybe_daily_kurobbs_checkin(account='acc_1', session=session, now=day1))
        self.assertEqual(session.post.call_count, 3)

        # force=True still runs
        forced = maybe_daily_kurobbs_checkin(account='acc_1', force=True, session=session, now=day1)
        self.assertIsNotNone(forced)
        self.assertEqual(session.post.call_count, 6)

        # Next Beijing day runs automatically again
        self.assertEqual(beijing_today(day2), ('2026-12-13', '12'))
        next_day = maybe_daily_kurobbs_checkin(account='acc_1', session=session, now=day2)
        self.assertIsNotNone(next_day)

    def test_start_background_checkin_runs_once_and_registered_in_bootstrap(self):
        from src import bootstrap as bs

        self.assertIn(('src.endgame.kurobbs', False), bs._POST_OK_EXTENSIONS)

        done = threading.Event()
        calls = []

        def fake_runner():
            calls.append(1)
            done.set()

        prev = kurobbs_mod._STARTUP_STARTED
        kurobbs_mod._STARTUP_STARTED = False
        try:
            thread = start_background_checkin(delay_seconds=0, runner=fake_runner)
            self.assertIsNotNone(thread)
            self.assertTrue(done.wait(timeout=2.0))
            thread.join(timeout=2.0)
            self.assertEqual(calls, [1])
            # Second call is a no-op while _STARTUP_STARTED is True
            self.assertIsNone(start_background_checkin(delay_seconds=0, runner=fake_runner))
            self.assertEqual(calls, [1])
        finally:
            kurobbs_mod._STARTUP_STARTED = prev

    def test_reuses_token_and_uid_from_account_profile_store(self):
        from src.task.account.AccountProfileStore import AccountProfileStore

        store = AccountProfileStore(self.cfg_dir)
        store.update_identity('acc_card', kuro_token='card_tok_1', feature_code='111233573')

        cfg = load_kurobbs_config(account='acc_card')
        self.assertEqual(cfg['token'], 'card_tok_1')
        self.assertEqual(cfg['role_id'], '111233573')
        self.assertTrue(cfg['auto_checkin'])

        # Updating kuro_token in AccountProfileStore overrides an older saved kurobbs_config token
        save_kurobbs_config({'token': 'old_tok', 'role_id': '', 'auto_checkin': True}, account='acc_card')
        store.update_identity('acc_card', kuro_token='card_tok_2', kuro_role_id='222333444')
        cfg2 = load_kurobbs_config(account='acc_card')
        self.assertEqual(cfg2['token'], 'card_tok_2')
        self.assertEqual(cfg2['role_id'], '222333444')

    def test_save_kurobbs_config_syncs_back_to_account_profile_store(self):
        from src.task.account.AccountProfileStore import AccountProfileStore

        save_kurobbs_config(
            {
                'token': 'sync_tok',
                'role_id': '123456',
                'auto_checkin': True,
                'user_id': '9988',
                'dev_code': 'DEV_SYNC',
            },
            account='acc_sync',
        )
        profile = AccountProfileStore(self.cfg_dir).get('acc_sync')
        self.assertEqual(profile.get('kuro_token'), 'sync_tok')
        self.assertEqual(profile.get('kuro_role_id'), '123456')
        self.assertEqual(profile.get('kuro_user_id'), '9988')
        self.assertEqual(profile.get('dev_code'), 'DEV_SYNC')

    def test_run_all_due_discovers_accounts_from_account_profile_store(self):
        from src.task.account.AccountProfileStore import AccountProfileStore

        AccountProfileStore(self.cfg_dir).update_identity('acc_only_card', kuro_token='tok_only_card')
        session = mock.Mock()
        session.post.return_value = _FakeResp({'code': 200, 'success': True, 'data': {
            'mine': {'userId': 1},
            'defaultRoleList': [{'gameId': 3, 'serverId': 's', 'roleId': 'r1', 'userId': 1}],
        }})
        day1 = datetime.datetime(2026, 12, 12, 10, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
        res = run_all_due_kurobbs_checkins(session=session, now=day1)
        self.assertIn('acc_only_card', res)
        self.assertTrue(res['acc_only_card'].game_ok)

    def test_login_kurobbs_sms_h5_and_android_and_validation(self):
        with self.assertRaises(ValueError):
            login_kurobbs_sms('123', '123456')
        with self.assertRaises(ValueError):
            login_kurobbs_sms('13800138000', '')

        session = mock.Mock()
        session.post.side_effect = [
            _FakeResp({'code': 200, 'data': {'token': 'h5_tok_1234567890', 'userId': '777'}}),
            _FakeResp({'code': 200, 'data': {'defaultRoleList': [
                {'gameId': 3, 'roleId': '107525324', 'userId': '777'},
            ]}}),
        ]
        res_h5 = login_kurobbs_sms('+86 13800138000', '654321', source='h5', dev_code='DEV_H5', session=session)
        self.assertEqual(res_h5.token, 'h5_tok_1234567890')
        self.assertEqual(res_h5.dev_code, 'DEV_H5')
        self.assertEqual(res_h5.user_id, '777')
        self.assertEqual(res_h5.role_id, '107525324')
        self.assertEqual(res_h5.source, 'h5')
        login_call = session.post.call_args_list[0]
        self.assertEqual(login_call.args[0], SDK_LOGIN_H5_URL)
        self.assertEqual(login_call.kwargs['data']['mobile'], '13800138000')
        self.assertNotIn('token', login_call.kwargs['headers'])

        session.post.side_effect = [
            _FakeResp({'code': 200, 'data': {'token': 'app_tok_1234567890', 'userId': '888'}}),
            _FakeResp({'code': 200, 'data': {'defaultRoleList': []}}),
        ]
        res_app = login_kurobbs_sms('13800138000', '111222', source='android', dev_code='DEV_APP', session=session)
        self.assertEqual(res_app.source, 'android')
        self.assertEqual(session.post.call_args_list[2].args[0], SDK_LOGIN_APP_URL)
        self.assertEqual(session.post.call_args_list[2].kwargs['headers']['source'], 'android')

    def test_capture_kurobbs_web_token_with_mock_playwright_and_import_error(self):
        class _FakePage:
            def __init__(self):
                self._handlers = {}

            def on(self, event, cb):
                self._handlers.setdefault(event, []).append(cb)

            def goto(self, url, wait_until=None):
                req = mock.Mock(
                    url='https://api.kurobbs.com/gamer/role/default',
                    headers={'token': 'web_captured_token_123456', 'devCode': 'WEB_DEV_01'},
                )
                for cb in self._handlers.get('request', []):
                    cb(req)

            def wait_for_timeout(self, ms):
                pass

        class _FakeContext:
            def new_page(self):
                return _FakePage()

            def cookies(self):
                return []

        class _FakeBrowser:
            def new_context(self):
                return _FakeContext()

            def close(self):
                pass

        class _FakePW:
            def __init__(self):
                self.chromium = mock.Mock()
                self.chromium.launch.return_value = _FakeBrowser()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

        with mock.patch('src.endgame.kurobbs.fetch_default_roles', return_value=([{'gameId': 3, 'roleId': '107525324', 'userId': '555'}], 'h5')):
            res = capture_kurobbs_web_token(timeout_seconds=10, playwright_factory=_FakePW)
        self.assertEqual(res.token, 'web_captured_token_123456')
        self.assertEqual(res.dev_code, 'WEB_DEV_01')
        self.assertEqual(res.role_id, '107525324')
        self.assertEqual(res.user_id, '555')

        with mock.patch.dict('sys.modules', {'playwright.sync_api': None}):
            with self.assertRaises(ValueError):
                capture_kurobbs_web_token()


if __name__ == '__main__':
    unittest.main()
