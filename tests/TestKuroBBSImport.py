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
    CALC_LIST_ROLE_URL,
    CALC_OWNED_ROLE_URL,
    CALC_REFRESH_URL,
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
        self.assertEqual(req_tok_call.kwargs['headers']['source'], 'ios')
        self.assertTrue(req_tok_call.kwargs['headers']['did'])
        self.assertEqual(req_tok_call.kwargs['headers']['b-at'], '')
        role_data_call = session.post.call_args_list[3]
        self.assertEqual(role_data_call.args[0], ROLE_DATA_URL)
        self.assertEqual(role_data_call.kwargs['headers']['b-at'], 'bat_xyz')
        self.assertNotIn('token', role_data_call.kwargs['headers'])
        self.assertTrue(role_data_call.kwargs['headers']['did'])
        self.assertEqual(role_data_call.kwargs['headers']['source'], 'ios')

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

    def test_capture_kurobbs_web_token_over_cdp_and_missing_browser(self):
        class _FakeCdpSession:
            def __init__(self, url):
                self.url = url
                self.sent = []
                self._events = iter([
                    {
                        'method': 'Network.requestWillBeSent',
                        'params': {
                            'request': {
                                'url': 'https://api.kurobbs.com/gamer/role/default',
                                'headers': {'token': 'web_captured_token_123456', 'devCode': 'WEB_DEV_01'},
                            },
                        },
                    },
                ])

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def send(self, method, params=None):
                self.sent.append((method, params))

            def recv(self, timeout=0.3):
                return next(self._events, None)

        with mock.patch('src.endgame.kurobbs.fetch_default_roles', return_value=([{'gameId': 3, 'roleId': '107525324', 'userId': '555'}], 'h5')):
            res = capture_kurobbs_web_token(timeout_seconds=10, cdp_session_factory=_FakeCdpSession)
        self.assertEqual(res.token, 'web_captured_token_123456')
        self.assertEqual(res.dev_code, 'WEB_DEV_01')
        self.assertEqual(res.role_id, '107525324')
        self.assertEqual(res.user_id, '555')

        with mock.patch('src.endgame.kurobbs._find_kuro_browser_executable', return_value=None):
            with self.assertRaises(ValueError):
                capture_kurobbs_web_token()

    def test_fetch_role_box_falls_back_to_android_and_parses_json_string_data(self):
        from src.endgame.kurobbs import fetch_role_box

        session = mock.Mock()
        session.post.side_effect = [
            _FakeResp({'code': 200, 'data': '{"accessToken": "bat_ios"}'}),  # requestToken ios
            _FakeResp({'code': 200, 'data': {}}),  # refreshData
            _FakeResp({'code': 403, 'msg': '禁止访问'}),  # roleData ios blocked
            _FakeResp({'code': 200, 'data': '{"accessToken": "bat_android"}'}),  # requestToken android
            _FakeResp({'code': 200, 'data': '{"roleList": [{"roleName": "今汐", "chainUnlockNum": 2}]}'}),
        ]
        data = fetch_role_box('tok', '107525324', user_id='999', dev_code='DEV1', source='android', session=session)
        self.assertEqual(data['roleList'][0]['roleName'], '今汐')
        self.assertEqual(session.post.call_args_list[3].kwargs['headers']['source'], 'android')
        self.assertEqual(session.post.call_args_list[3].kwargs['headers']['did'], 'DEV1')
        self.assertEqual(session.post.call_args_list[4].kwargs['headers']['source'], 'android')
        self.assertEqual(session.post.call_args_list[4].kwargs['headers']['b-at'], 'bat_android')
        self.assertNotIn('token', session.post.call_args_list[4].kwargs['headers'])

    def test_h5_role_box_falls_back_to_calculator_and_preserves_existing_chains(self):
        session = mock.Mock()
        session.post.side_effect = [
            _FakeResp({'code': 200, 'data': {'defaultRoleList': [
                {'gameId': 3, 'roleId': '107525324', 'roleName': '漂泊者', 'serverId': 's1', 'userId': '17201439'},
            ]}}),
            _FakeResp({'code': 10901, 'msg': '禁止访问'}),  # requestToken h5
            _FakeResp({'code': 200, 'data': {}}),  # refreshData
            _FakeResp({'code': 10901, 'msg': '禁止访问'}),  # roleData h5 blocked
            _FakeResp({'code': 200, 'data': True}),  # calculator/refreshData
            _FakeResp({'code': 200, 'data': {'roleInfoList': [
                {'roleId': 1102, 'level': 90},
                {'roleId': 1501, 'level': 80},
            ]}}),  # calculator/ownedRole/roleInfo
            _FakeResp({'code': 200, 'data': [
                {'roleId': 1102, 'roleName': '散华', 'attributeId': 1},
                {'roleId': 1501, 'roleName': '漂泊者·衍射', 'attributeId': 5},
            ]}),  # calculator/listRole
        ]
        existing = RosterBook(
            chains={'Sanhua': 6, 'Jinhsi': 3},
            rover_chains={Elements.SPECTRO: 5},
            members={'Jinhsi'},
        )
        new_book, result = import_kurobbs_roster(
            'eyJhbGciOiJIUzI1NiJ9.eyJzb3VyY2UiOiJoNSIsInVzZXJJZCI6MTcyMDE0Mzl9.sig',
            replace_owned=True,
            existing_book=existing,
            session=session,
        )
        self.assertFalse(result.chains_included)
        self.assertEqual(new_book.members, {'Sanhua'})
        self.assertEqual(new_book.chains['Sanhua'], 6)  # preserved existing chain instead of 0
        self.assertEqual(new_book.rover_chains[Elements.SPECTRO], 5)
        self.assertEqual(session.post.call_args_list[4].args[0], CALC_REFRESH_URL)
        self.assertEqual(session.post.call_args_list[5].args[0], CALC_OWNED_ROLE_URL)
        self.assertEqual(session.post.call_args_list[6].args[0], CALC_LIST_ROLE_URL)

    def test_dual_tokens_stored_and_synced_independently(self):
        from src.task.account.AccountProfileStore import AccountProfileStore

        save_kurobbs_config(
            {'token': 'web_tok_1', 'app_token': 'app_tok_1', 'role_id': '107525324', 'auto_checkin': True},
            account='acc_dual',
        )
        cfg = load_kurobbs_config(account='acc_dual')
        self.assertEqual(cfg['token'], 'web_tok_1')
        self.assertEqual(cfg['app_token'], 'app_tok_1')

        profile = AccountProfileStore(self.cfg_dir).get('acc_dual')
        self.assertEqual(profile.get('kuro_token'), 'web_tok_1')
        self.assertEqual(profile.get('kuro_app_token'), 'app_tok_1')

        # Legacy save without 'app_token' key preserves existing app_token
        save_kurobbs_config({'token': 'web_tok_2', 'role_id': '107525324'}, account='acc_dual')
        cfg2 = load_kurobbs_config(account='acc_dual')
        self.assertEqual(cfg2['token'], 'web_tok_2')
        self.assertEqual(cfg2['app_token'], 'app_tok_1')

    def test_import_kurobbs_roster_app_token_falls_back_to_web_token(self):
        session = mock.Mock()
        session.post.side_effect = [
            # app_token attempts: defaultRole -> expired, boundRoles -> expired
            _FakeResp({'code': 220, 'msg': '登录已过期'}),
            _FakeResp({'code': 220, 'msg': '登录已过期'}),
            _FakeResp({'code': 220, 'msg': '登录已过期'}),
            _FakeResp({'code': 220, 'msg': '登录已过期'}),
            # web_token fallback succeeds via H5 calculator
            _FakeResp({'code': 200, 'data': {'defaultRoleList': [
                {'gameId': 3, 'roleId': '107525324', 'roleName': '漂泊者', 'serverId': 's1', 'userId': '17201439'},
            ]}}),
            _FakeResp({'code': 10901, 'msg': '禁止访问'}),
            _FakeResp({'code': 200, 'data': {}}),
            _FakeResp({'code': 10901, 'msg': '禁止访问'}),
            _FakeResp({'code': 200, 'data': True}),
            _FakeResp({'code': 200, 'data': {'roleInfoList': [{'roleId': 1102, 'level': 90}]}}),
            _FakeResp({'code': 200, 'data': [{'roleId': 1102, 'roleName': '散华', 'attributeId': 1}]}),
        ]
        existing = RosterBook(chains={'Sanhua': 6}, members=set())
        new_book, result = import_kurobbs_roster(
            token='eyJhbGciOiJIUzI1NiJ9.eyJzb3VyY2UiOiJoNSIsInVzZXJJZCI6MTcyMDE0Mzl9.sig',
            app_token='expired_app_tok',
            replace_owned=True,
            existing_book=existing,
            session=session,
        )
        self.assertTrue(result.fallback_used)
        self.assertFalse(result.chains_included)
        self.assertEqual(new_book.members, {'Sanhua'})
        self.assertEqual(new_book.chains['Sanhua'], 6)

    def test_maybe_daily_checkin_falls_back_to_secondary_token(self):
        save_kurobbs_config(
            {'token': 'expired_web', 'app_token': 'good_app', 'role_id': '107525324', 'auto_checkin': True},
            account='acc_fb',
        )
        session = mock.Mock()
        session.post.side_effect = [
            # web token fails (defaultRole h5/android + mineV2 h5/android + community h5/android = 6 calls)
            _FakeResp({'code': 220, 'msg': '登录已过期'}),
            _FakeResp({'code': 220, 'msg': '登录已过期'}),
            _FakeResp({'code': 220, 'msg': '登录已过期'}),
            _FakeResp({'code': 220, 'msg': '登录已过期'}),
            _FakeResp({'code': 220, 'msg': '登录已过期'}),
            _FakeResp({'code': 220, 'msg': '登录已过期'}),
            # app token succeeds
            _FakeResp({'code': 200, 'data': {'defaultRoleList': [
                {'gameId': 3, 'serverId': 's1', 'roleId': '107525324', 'userId': '999'},
            ]}}),
            _FakeResp({'code': 200, 'success': True, 'msg': '请求成功'}),
            _FakeResp({'code': 200, 'success': True, 'msg': '签到成功'}),
        ]
        day1 = datetime.datetime(2026, 12, 12, 12, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
        res = maybe_daily_kurobbs_checkin(account='acc_fb', session=session, now=day1)
        self.assertIsNotNone(res)
        self.assertTrue(res.game_ok)
        self.assertTrue(res.community_ok)

    def test_kuro_dialogs_use_themed_kit_dialog(self):
        from PySide6.QtWidgets import QApplication, QWidget
        from Mon.ui.qt.kit.dialogs import Dialog, DialogPanel
        from src.endgame.roster import RosterBook
        from src.gui.EndgameTab import _KuroImportDialog
        from src.gui.KuroTokenDialog import KuroSmsLoginDialog, KuroWebCaptureDialog

        app = QApplication.instance() or QApplication([])
        parent = QWidget()
        parent.resize(800, 600)

        sms_dlg = KuroSmsLoginDialog(parent=parent)
        self.assertIsInstance(sms_dlg, Dialog)
        self.assertIsInstance(sms_dlg.panel, DialogPanel)
        self.assertTrue(bool(sms_dlg.styleSheet()))

        with mock.patch('src.gui.KuroTokenDialog.capture_kurobbs_web_token', side_effect=ValueError('cancelled')):
            web_dlg = KuroWebCaptureDialog(parent=parent)
            self.assertIsInstance(web_dlg, Dialog)
            self.assertIsInstance(web_dlg.panel, DialogPanel)
            self.assertTrue(bool(web_dlg.styleSheet()))
            web_dlg._cancel()

        import_dlg = _KuroImportDialog(RosterBook(), parent=parent)
        self.assertIsInstance(import_dlg, Dialog)
        self.assertIsInstance(import_dlg.panel, DialogPanel)
        self.assertTrue(bool(import_dlg.styleSheet()))
        parent.deleteLater()
        app.processEvents()


if __name__ == '__main__':
    unittest.main()
