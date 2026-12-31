"""Regression tests ensuring DailyReportTab refresh never pops blank top-level windows."""

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QApplication, QSpacerItem, QVBoxLayout, QWidget

from Mon.ui.qt.kit.buttons import Button
from Mon.ui.qt.kit.theme import theme
from Mon.ui.qt.kit.window import KitWindow

import src.gui.DailyReportTab as drt
from src.gui.DailyReportTab import DailyReportTab
from src.task.account.AccountProfileStore import AccountProfileStore


class _TopLevelShowSpy(QObject):
    def __init__(self, allowed_window):
        super().__init__()
        self.allowed_window = allowed_window
        self.stray_shows = []

    def eventFilter(self, obj, event):
        if (
            event.type() == QEvent.Type.Show
            and isinstance(obj, QWidget)
            and obj.isWindow()
            and obj is not self.allowed_window
        ):
            self.stray_shows.append((
                obj.__class__.__name__,
                obj.objectName(),
                obj.size().width(),
                obj.size().height(),
            ))
        return False


class TestDailyReportTabRefresh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.install(cls.app)

    def _make_tab(self, config_folder):
        store = AccountProfileStore(config_folder)
        for key, nickname, token in (
            ('13100007250', '账号一', 'tok1'),
            ('13200007523', '账号二', 'tok2'),
            ('15100000531', '账号三', ''),
        ):
            store.update_identity(key, nickname=nickname, server='国服', kuro_token=token)
            store.update_stamina(key, 14, 0, server='国服')

        win = KitWindow()
        layout = QVBoxLayout(win.body)
        tab = DailyReportTab()
        layout.addWidget(tab)
        win.resize(1280, 800)
        tab.executor = SimpleNamespace(config_folder=config_folder)
        win.show()
        self.app.processEvents()
        return win, tab

    def _teardown(self, win, spy):
        self.app.removeEventFilter(spy)
        win.close()
        win.deleteLater()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_refresh_paths_never_show_stray_top_level_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            win, tab = self._make_tab(tmp)
            spy = _TopLevelShowSpy(win)
            self.app.installEventFilter(spy)
            try:
                # 1. Verify grid uses QSpacerItem rather than a blank dummy QWidget.
                has_spacer = False
                for i in range(tab.cards_grid.count()):
                    item = tab.cards_grid.itemAt(i)
                    if isinstance(item, QSpacerItem):
                        has_spacer = True
                    else:
                        w = item.widget()
                        self.assertIsNotNone(w)
                        self.assertNotEqual(type(w), QWidget)
                self.assertTrue(has_spacer, 'cards_grid should use QSpacerItem, not a blank QWidget')

                # 2. Header manual refresh button.
                spy.stray_shows.clear()
                tab.refresh_btn.click()
                self.app.processEvents()
                self.assertEqual(spy.stray_shows, [])

                # 3. Single-card refresh (without token, and with mocked token).
                with mock.patch.object(
                    drt, 'fetch_kuro_widget',
                    return_value={'payload': {}, 'role_info': {}, 'dev_code': ''},
                ):
                    btns = [b for b in tab.cards_host.findChildren(Button) if b.text() == '刷新']
                    self.assertEqual(len(btns), 3)
                    spy.stray_shows.clear()
                    btns[2].click()  # no token
                    self.app.processEvents()
                    self.assertEqual(spy.stray_shows, [])

                    btns = [b for b in tab.cards_host.findChildren(Button) if b.text() == '刷新']
                    spy.stray_shows.clear()
                    btns[0].click()  # with token
                    self.app.processEvents()
                    self.assertEqual(spy.stray_shows, [])

                    # 4. Sync all button: must render once synchronously and show zero stray windows.
                    render_calls = []
                    orig_render = tab._render_cards

                    def counting_render(cards):
                        render_calls.append(len(cards))
                        return orig_render(cards)

                    spy.stray_shows.clear()
                    tab._syncing.clear()
                    with mock.patch.object(tab, '_render_cards', side_effect=counting_render):
                        tab.sync_all_btn.click()
                    self.assertEqual(len(render_calls), 1, 'sync_all_btn should batch card rerender once')
                    self.app.processEvents()
                    self.assertEqual(spy.stray_shows, [])

                # 5. Back-to-back _refresh() calls before processEvents().
                spy.stray_shows.clear()
                tab._refresh()
                tab._refresh()
                self.app.processEvents()
                self.assertEqual(spy.stray_shows, [])
            finally:
                self._teardown(win, spy)


if __name__ == '__main__':
    unittest.main()
