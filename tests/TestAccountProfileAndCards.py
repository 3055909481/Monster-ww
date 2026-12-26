"""Tests for AccountProfileStore, live stamina estimation, Kuro widget parsing & card view-model."""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.daily_report import DailyReportStore  # noqa: E402
from src.task.account.AccountProfileStore import (  # noqa: E402
    AccountProfileStore, build_account_cards_data, estimate_stamina, fetch_kuro_widget,
)
from src.task.account.FeatureCodeStore import FeatureCodeStore  # noqa: E402
from src.task.account.MultiAccountConfigStore import (  # noqa: E402
    MultiAccountConfigStore, account_key_matches, discover_launcher_accounts, import_launcher_accounts,
)
from src.task.routine.StaminaBudget import WeeklyCompletionStore  # noqa: E402


class TestStaminaEstimation(unittest.TestCase):

    def test_missing_snapshot_returns_empty_placeholder(self):
        info = estimate_stamina(None)
        self.assertFalse(info['has_data'])
        self.assertIsNone(info['current'])
        self.assertEqual(info['countdown_text'], '待采集')

    def test_estimates_recovery_at_6_minutes_per_point_and_caps_at_240(self):
        recorded = datetime(2026, 12, 5, 10, 0, 0)
        snap = {'current': 100, 'max': 240, 'backup': 120,
                'updated_at': recorded.isoformat(timespec='seconds'), 'source': 'game'}
        after_1h = estimate_stamina(snap, now=recorded + timedelta(minutes=60))
        self.assertTrue(after_1h['has_data'])
        self.assertEqual(after_1h['current'], 110)
        self.assertEqual(after_1h['backup'], 120)
        self.assertIn('小时', after_1h['countdown_text'])

        after_20h = estimate_stamina(snap, now=recorded + timedelta(hours=20))
        self.assertEqual(after_20h['current'], 240)
        self.assertEqual(after_20h['countdown_text'], '已回满')


class TestProfileStoreAndCards(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_builds_cards_for_configured_idle_and_executed_accounts(self):
        now = datetime(2026, 12, 5, 11, 0, 0)
        MultiAccountConfigStore(self.folder).save([
            {'account_key': '13100007250', 'enabled': True, 'task': None, 'config': {}, 'server': '国服'},
            {'account_key': 'abc@example.com', 'enabled': True, 'task': None, 'config': {}, 'server': '国际服'},
        ])
        FeatureCodeStore(self.folder).learn('13100007250', '111233573')
        profiles = AccountProfileStore(self.folder)
        profiles.update_identity('13100007250', nickname='去年秋江水丶', union_level=80, server='国服')
        profiles.update_stamina('13100007250', 142, back_up=291, server='国服',
                                now=now - timedelta(minutes=12))
        profiles.record_activity('13100007250', points=100, claimed=True, now=now)
        profiles.record_weekly_boss('13100007250', used_delta=2, now=now)
        WeeklyCompletionStore(self.folder).mark_done('weekly_garden', now=now, account='13100007250')

        rep = DailyReportStore(self.folder)
        rep.record_step('forgery', {'地区': '瑾珑·梦州'}, 120,
                        account='13100007250', server='国服', status='success', now=now)
        rep.record_step('weekly_boss', {'周本': '赫卡忒'}, 120,
                        account='13100007250', server='国服', status='success', now=now)
        rep.record_step('claim_daily', {}, 0,
                        account='13100007250', server='国服', status='success', now=now)

        data = build_account_cards_data(self.folder, now=now)
        self.assertEqual(len(data['cards']), 2)
        c1 = next(c for c in data['cards'] if c['account_key'] == '13100007250')
        c2 = next(c for c in data['cards'] if c['account_key'] == 'abc@example.com')

        self.assertTrue(c1['has_execution'])
        self.assertEqual(c1['nickname'], '去年秋江水丶')
        self.assertEqual(c1['union_level'], 80)
        self.assertEqual(c1['feature_code'], '111233573')
        self.assertEqual(c1['stamina']['current'], 144)  # 142 + 12min // 6min
        self.assertEqual(c1['stamina']['backup'], 291)
        self.assertTrue(c1['daily_claimed'])
        self.assertEqual(c1['daily_points'], 100)
        self.assertEqual(c1['weekly_boss_remaining'], 1)  # 3 - 2 = 1
        self.assertTrue(c1['weekly_garden_done'])
        self.assertEqual(c1['today_stamina'], 240)
        self.assertEqual(len(c1['history']), 1)

        self.assertFalse(c2['has_execution'])
        self.assertEqual(c2['status'], 'idle')
        self.assertEqual(c2['weekly_boss_remaining'], 3)
        self.assertFalse(c2['weekly_garden_done'])
        self.assertFalse(c2['daily_claimed'])

    def test_apply_kuro_widget_payload_updates_profile(self):
        now = datetime(2026, 12, 5, 11, 5, 0)
        store = AccountProfileStore(self.folder)
        payload = {
            'roleName': '去年秋江水丶',
            'roleId': '111233573',
            'energyData': {'cur': 142, 'total': 240},
            'storeEnergyData': {'cur': 291, 'total': 480},
            'livenessData': {'cur': 80, 'total': 100},
            'battlePassData': [{'cur': 6800, 'total': 12000, 'level': 39}],
            'weeklyRougeData': {'cur': 6000, 'total': 6000},
        }
        store.apply_widget_payload('13100007250', payload, role_info={'gameLevel': 80}, now=now)
        prof = store.get('13100007250')
        self.assertEqual(prof['nickname'], '去年秋江水丶')
        self.assertEqual(prof['union_level'], 80)
        self.assertEqual(prof['feature_code'], '111233573')
        self.assertEqual(prof['stamina']['current'], 142)
        self.assertEqual(prof['stamina']['source'], 'kuro')
        self.assertEqual(prof['battle_pass']['level'], 39)
        self.assertEqual(prof['activity']['points'], 80)
        self.assertTrue(prof['weekly']['garden_done'])

    def test_weekly_boss_explicit_remaining_not_overwritten_by_completion_flag(self):
        now = datetime(2026, 12, 5, 11, 0, 0)
        MultiAccountConfigStore(self.folder).save([
            {'account_key': '13100007250', 'enabled': True, 'task': None, 'config': {}, 'server': '国服'},
        ])
        profiles = AccountProfileStore(self.folder)
        profiles.record_weekly_boss('13100007250', remaining=2, cap=3, source='game', now=now)
        # Even if a legacy WeeklyCompletionStore entry marked weekly_boss done after 次数=1,
        # explicit game-synced count (2/3 left) must be preserved on the card.
        WeeklyCompletionStore(self.folder).mark_done('weekly_boss', now=now, account='13100007250')
        cards = build_account_cards_data(self.folder, now=now)['cards']
        self.assertEqual(cards[0]['weekly_boss_remaining'], 2)
        self.assertEqual(cards[0]['weekly_boss_used'], 1)

    def test_capture_profile_if_incomplete_skips_when_already_known(self):
        from src.task.BaseWWTask import BaseWWTask
        profiles = AccountProfileStore(self.folder)
        calls = {'esc': 0}

        class _FakeTask:
            def __init__(self, folder):
                self.executor = SimpleNamespace(config_folder=folder)
                self.config = {'Account': 'abc@example.com', 'Server': '国际服'}
                self.info = {}
            def _daily_report_context(self):
                return 'abc@example.com', '国际服', str(self.executor.config_folder)
            def send_key(self, *a, **kw):
                calls['esc'] += 1
            def wait_feature(self, *a, **kw):
                return True
            def ocr(self, *a, **kw):
                return [
                    SimpleNamespace(name='彰梦琪颖', y=20),
                    SimpleNamespace(name='聯覺等級 64', y=50),
                    SimpleNamespace(name='特徵碼：802059643', y=80),
                ]
            def back(self, *a, **kw):
                pass
            capture_esc_profile = BaseWWTask.capture_esc_profile
            capture_profile_if_incomplete = BaseWWTask.capture_profile_if_incomplete

        fake = _FakeTask(str(self.folder))
        self.assertTrue(fake.capture_profile_if_incomplete('abc@example.com'))
        self.assertEqual(calls['esc'], 1)
        prof = profiles.get('abc@example.com')
        self.assertEqual(prof['nickname'], '彰梦琪颖')
        self.assertEqual(prof['union_level'], 64)
        self.assertEqual(prof['feature_code'], '802059643')
        # Second call sees complete profile and does not press ESC again.
        self.assertFalse(fake.capture_profile_if_incomplete('abc@example.com'))
        self.assertEqual(calls['esc'], 1)


class TestLauncherAccountImport(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.roaming = self.root / 'roaming'
        self.cfg = self.root / 'configs'

    def tearDown(self):
        self.tmp.cleanup()

    def _write_cache(self, rel_path, payload):
        target = self.roaming / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload), encoding='utf-8')

    def test_discover_and_import_masks_secrets_and_deduplicates(self):
        self._write_cache('KR_G152/A1381/KRSDKUserLauncherCache.json', [
            {'cuid': '123456789', 'phone': '13199997250', 'oauthCode': 'SECRET-CODE-1', 'username': 'u1'},
            {'cuid': '123456790', 'phone': '19288887024', 'oauthCode': 'SECRET-CODE-2', 'username': 'u2'},
        ])
        self._write_cache('KR_G153/A1730/KRSDKUserLauncherCache.json', [
            {'cuid': '800000001', 'email': 'Alice1234@outlook.com', 'oauthCode': 'SECRET-CODE-3', 'username': 'u3'},
        ])

        items = discover_launcher_accounts(roaming_dir=self.roaming)
        self.assertEqual(len(items), 3)
        keys = [(i['server'], i['account_key']) for i in items]
        self.assertEqual(keys, [
            ('国服', '1317250'),
            ('国服', '1927024'),
            ('国际服', 'Al34@outlook.com'),
        ])
        for item in items:
            self.assertNotIn('oauthCode', item)
            self.assertNotIn('SECRET', json.dumps(item))

        # Pre-populate one existing account with full email; importer must deduplicate via account_key_matches
        MultiAccountConfigStore(self.cfg).save([
            {'account_key': 'Alice1234@outlook.com', 'enabled': True, 'task': None, 'config': {}, 'server': '国际服'},
        ])
        added, skipped = import_launcher_accounts(self.cfg, roaming_dir=self.roaming)
        self.assertEqual(len(added), 2)
        self.assertEqual(skipped, 1)

        stored = MultiAccountConfigStore(self.cfg).load()
        self.assertEqual([s['account_key'] for s in stored], ['Alice1234@outlook.com', '1317250', '1927024'])

    def test_account_key_matches_handles_masked_variants(self):
        self.assertTrue(account_key_matches('1317250', '131****7250'))
        self.assertTrue(account_key_matches('Al34@outlook.com', 'Al****34@outlook.com'))
        self.assertTrue(account_key_matches('Alice1234@outlook.com', 'Al****34@outlook.com'))
        self.assertTrue(account_key_matches('Alice1234@outlook.com', 'Al****@outlook.com'))
        self.assertFalse(account_key_matches('Alice1234@outlook.com', 'Al****99@outlook.com'))
        self.assertFalse(account_key_matches('1317250', '192****7250'))

    def test_daily_report_tab_import_button_present(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from src.gui.DailyReportTab import DailyReportTab
        tab = DailyReportTab()
        tab.executor = SimpleNamespace(config_folder=str(self.cfg))
        self.assertIsNotNone(tab.import_btn)
        with patch('src.gui.MultiAccountConfigTab.open_launcher_import_dialog',
                   return_value=([{'account_key': '1317250', 'server': '国服', 'match_keys': ['1317250']}], None)):
            tab._import_launcher_accounts()
        self.assertEqual([c['account_key'] for c in tab._filtered_cards()], ['1317250'])
        tab.deleteLater()
        app.processEvents()

    def test_open_launcher_import_dialog_renders_and_returns_selected(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication, QWidget
        from Mon.ui.qt.kit.dialogs import Dialog
        app = QApplication.instance() or QApplication([])
        self._write_cache('KR_G152/A1381/KRSDKUserLauncherCache.json', [
            {'phone': '13199997250', 'oauthCode': 'SECRET-1'},
        ])
        self._write_cache('KR_G153/A1730/KRSDKUserLauncherCache.json', [
            {'email': 'Alice1234@outlook.com', 'oauthCode': 'SECRET-2'},
        ])
        from src.gui.MultiAccountConfigTab import open_launcher_import_dialog
        host = QWidget()
        with patch.object(Dialog, 'exec', return_value=True):
            res = open_launcher_import_dialog(host, ['1317250'], roaming_dir=self.roaming)
        self.assertIsNotNone(res)
        selected, task_ref = res
        self.assertIsNone(task_ref)
        self.assertEqual([s['account_key'] for s in selected], ['Al34@outlook.com'])
        host.deleteLater()
        app.processEvents()

    def test_fetch_kuro_widget_parses_mocked_http(self):
        responses = [
            json.dumps({'code': 200, 'data': {'defaultRoleList': [{'roleId': '111233573', 'userId': '99', 'gameLevel': 80}]}}),
            json.dumps({'code': 200, 'data': {'energyData': {'cur': 200, 'total': 240}}}),
        ]
        idx = {'i': 0}

        class _FakeResp:
            def __init__(self, body):
                self._body = body.encode('utf-8')
            def read(self):
                return self._body
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=8):
            body = responses[idx['i']]
            idx['i'] += 1
            return _FakeResp(body)

        with patch('src.task.account.AccountProfileStore.urlrequest.urlopen', side_effect=fake_urlopen):
            res = fetch_kuro_widget('tok123')
        self.assertEqual(res['role_info']['roleId'], '111233573')
        self.assertEqual(res['payload']['energyData']['cur'], 200)


class TestDailyReportTabQtCards(unittest.TestCase):

    def test_daily_report_tab_builds_cards_and_toggles_drawer(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            DailyReportStore(folder).record_step(
                'forgery', {'地区': '瑾珑·梦州'}, 80, account='13100007250', server='国服')
            AccountProfileStore(folder).update_identity(
                '13100007250', nickname='去年秋江水丶', feature_code='111233573', union_level=80)
            from src.gui.DailyReportTab import DailyReportTab
            tab = DailyReportTab()
            tab.executor = SimpleNamespace(config_folder=folder)
            self.assertEqual(len(tab._filtered_cards()), 1)
            self.assertEqual(tab._filtered_cards()[0]['nickname'], '去年秋江水丶')
            tab._toggle_drawer('13100007250', 'detail')
            self.assertFalse(tab.detail_scroll.isHidden())
            tab._toggle_drawer('13100007250', 'history')
            self.assertEqual(tab._detail_mode, 'history')
            self.assertFalse(tab.detail_scroll.isHidden())
            tab._toggle_drawer('13100007250', 'history')
            self.assertTrue(tab.detail_scroll.isHidden())
            tab.deleteLater()
            app.processEvents()

    def test_delete_account_card_button_removes_local_account_and_refreshes(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            DailyReportStore(folder).record_step(
                'forgery', {'地区': '瑾珑·梦州'}, 80, account='', server='')
            from src.gui.DailyReportTab import DailyReportTab
            tab = DailyReportTab()
            tab.executor = SimpleNamespace(config_folder=folder)
            tab._refresh()
            cards = tab._filtered_cards()
            self.assertEqual([c['account_key'] for c in cards], ['本地账号'])
            with patch('src.gui.DailyReportTab.Dialog') as mock_dialog, \
                    patch('src.gui.DailyReportTab.show_toast'):
                mock_dialog.return_value.exec.return_value = True
                tab._delete_account_card(cards[0])
            self.assertEqual(tab._filtered_cards(), [])
            tab.deleteLater()
            app.processEvents()

    def test_kuro_sync_error_toast_masks_account_key(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from src.gui.DailyReportTab import DailyReportTab
        tab = DailyReportTab()
        toasts = []
        with patch('src.gui.DailyReportTab.show_toast', side_effect=lambda parent, msg, **kw: toasts.append(msg)):
            tab._on_kuro_sync_finished('13100007250', None, 'Token 已失效')
        tab.deleteLater()
        app.processEvents()
        self.assertEqual(len(toasts), 1)
        self.assertNotIn('13100007250', toasts[0])
        self.assertIn('131****7250', toasts[0])

    def test_no_zero_arg_lambda_connected_to_qt_signals(self):
        """Cython binding=False compiles `lambda: ...` as METH_NOARGS, raising TypeError on Qt signal emissions."""
        import ast
        offenders = []
        for py_path in sorted((ROOT / 'src').rglob('*.py')):
            tree = ast.parse(py_path.read_text(encoding='utf-8'), filename=str(py_path))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr == 'connect'
                        and node.args
                        and isinstance(node.args[0], ast.Lambda)):
                    fn = node.args[0]
                    args = fn.args
                    if not (args.posonlyargs or args.args or args.vararg or args.kwonlyargs or args.kwarg):
                        offenders.append(f'{py_path.relative_to(ROOT)}:{node.lineno}')
        self.assertEqual(offenders, [])


    def test_tag_grid_flows_single_row_and_wraps_when_narrow(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import QRect
        from PySide6.QtWidgets import QApplication, QWidget
        app = QApplication.instance() or QApplication([])
        from src.gui.DailyReportTab import _tag_grid

        tags = [
            ('活跃奖励：○ 未领取', '#F5B83D'),
            ('战歌重奏：剩余 0/3', '#4ADE80'),
            ('周度游园：○ 待获取', '#E2C07F'),
            ('库街区签到：✓ 已签到', '#4ADE80'),
        ]
        parent = QWidget()
        holder = _tag_grid(parent, tags, dark=True, columns=3, limit=6)
        layout = holder.layout()
        self.assertEqual(layout.count(), 4)

        item_widths = [layout.itemAt(i).sizeHint().width() for i in range(4)]
        wide_w = sum(item_widths) + layout.spacing() * 3 + 4
        layout.setGeometry(QRect(0, 0, wide_w, layout.heightForWidth(wide_w)))
        wide_ys = {layout.itemAt(i).widget().y() for i in range(4)}
        self.assertEqual(len(wide_ys), 1, f'Expected single row at width {wide_w}, got ys={wide_ys}')

        narrow_w = max(item_widths) + 20
        layout.setGeometry(QRect(0, 0, narrow_w, layout.heightForWidth(narrow_w)))
        narrow_ys = {layout.itemAt(i).widget().y() for i in range(4)}
        self.assertGreater(len(narrow_ys), 1, f'Expected wrap at width {narrow_w}, got ys={narrow_ys}')

        parent.deleteLater()
        app.processEvents()


class TestDeleteAccountCard(unittest.TestCase):
    def test_delete_local_account_removes_card_completely(self):
        from src.task.account.AccountProfileStore import delete_account_card
        with tempfile.TemporaryDirectory() as folder:
            DailyReportStore(folder).record_step(
                'forgery', {'地区': '瑾珑·梦州'}, 80, account='', server='')
            cards_before = build_account_cards_data(folder)['cards']
            self.assertEqual([c['account_key'] for c in cards_before], ['本地账号'])

            res = delete_account_card(folder, '本地账号')
            self.assertFalse(res['is_configured'])
            self.assertEqual(res['report_days_removed'], 1)
            self.assertEqual(build_account_cards_data(folder)['cards'], [])

    def test_delete_unconfigured_account_cleans_profile_reports_and_feature_codes(self):
        from datetime import timedelta
        from src.task.account.AccountProfileStore import delete_account_card
        from src.task.account.FeatureCodeStore import FeatureCodeStore
        with tempfile.TemporaryDirectory() as folder:
            key = '13100009999'
            today = datetime.now()
            yesterday = today - timedelta(days=1)
            DailyReportStore(folder).record_step(
                'forgery', {'地区': '瑾珑·梦州'}, 40, account=key, server='国服', now=yesterday)
            DailyReportStore(folder).record_step(
                'forgery', {'地区': '瑾珑·梦州'}, 80, account=key, server='国服', now=today)
            AccountProfileStore(folder).update_identity(
                key, nickname='临时号', feature_code='111222333', union_level=60)
            FeatureCodeStore(folder).learn(key, '111222333')

            res = delete_account_card(folder, key)
            self.assertFalse(res['is_configured'])
            self.assertTrue(res['profile_deleted'])
            self.assertEqual(res['report_days_removed'], 2)
            self.assertEqual(res['feature_codes_removed'], 1)
            self.assertIsNone(FeatureCodeStore(folder).account_for('111222333'))
            self.assertEqual(build_account_cards_data(folder)['cards'], [])

    def test_delete_configured_account_preserves_multi_account_login(self):
        from src.task.account.AccountProfileStore import delete_account_card
        from src.task.account.FeatureCodeStore import FeatureCodeStore
        with tempfile.TemporaryDirectory() as folder:
            key = '13100008888'
            MultiAccountConfigStore(folder).save([
                {'account_key': key, 'server': '国服', 'task': None, 'config': {}, 'enabled': True},
            ])
            DailyReportStore(folder).record_step(
                'forgery', {'地区': '瑾珑·梦州'}, 80, account=key, server='国服')
            AccountProfileStore(folder).update_identity(
                key, nickname='主号', feature_code='222333444', union_level=80)
            FeatureCodeStore(folder).learn(key, '222333444')

            res = delete_account_card(folder, key)
            self.assertTrue(res['is_configured'])
            self.assertTrue(res['profile_deleted'])
            self.assertEqual(res['report_days_removed'], 1)
            self.assertEqual(res['feature_codes_removed'], 0)
            self.assertEqual(FeatureCodeStore(folder).account_for('222333444'), key)
            self.assertEqual(len(MultiAccountConfigStore(folder).load()), 1)
            cards_after = build_account_cards_data(folder)['cards']
            self.assertEqual(len(cards_after), 1)
            self.assertEqual(cards_after[0]['history'], [])
            self.assertEqual(cards_after[0]['nickname'], '')

    def test_cards_filter_internal_and_corrupt_tuple_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            store = AccountProfileStore(folder)
            store.record_current_team('', ['Aemeath', 'Linnai', 'Mornye'])
            store.update_identity("('1327523', '109506193')", nickname='bad')
            store.update_identity('13100007250', nickname='好号')
            cards = build_account_cards_data(folder)['cards']
            self.assertEqual([c['account_key'] for c in cards], ['13100007250'])


if __name__ == '__main__':
    unittest.main()
