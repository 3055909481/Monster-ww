import time
from copy import deepcopy
from datetime import datetime

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QCheckBox, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QSizePolicy,
    QStyleOptionViewItem, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from Mon import og, Icon
from Mon.ui.qt.kit.buttons import Button
from Mon.ui.qt.kit.cards import Card, SettingRow
from Mon.ui.qt.kit.dialogs import Dialog
from Mon.ui.qt.kit.feedback import show_toast
from Mon.ui.qt.kit.inputs import ComboBox
from Mon.ui.qt.kit.labels import Label
from Mon.ui.qt.kit.switch import Switch
from Mon.ui.qt.tasks.config_form import ConfigForm
from src.gui.TargetEditor import account_types
from Mon.ui.qt.shell.run_bar import format_elapsed
from Mon.ui.qt.widget.CustomTab import CustomTab
from Mon.ui.qt.widget.UpdateConfigWidgetItem import value_to_string
from src.task.MultiAccountConfigTask import MultiAccountConfigTask
from src.task.account.MultiAccountConfigStore import (
    MultiAccountConfigStore, account_key_matches, collect_available_tasks,
    discover_launcher_accounts, display_account, task_reference,
)
from src.task.account.RuntimeTaskConfig import effective_config


def _routine_task_class():
    from src.task.RoutineTask import RoutineTask
    return RoutineTask


def open_launcher_import_dialog(parent, existing_keys, available_tasks=None, roaming_dir=None):
    """Show a read-only picker for accounts cached by the local Kuro launcher."""
    discovered = discover_launcher_accounts(roaming_dir=roaming_dir)
    if not discovered:
        show_toast(
            parent,
            '未在本地检测到启动器缓存账号（KR_G152\\A1381 或 KR_G153\\A1730 的 KRSDKUserLauncherCache.json）。',
            tone='warning',
            duration=5000,
        )
        return None

    existing_list = [str(k).strip() for k in (existing_keys or []) if str(k).strip()]
    cn_count = sum(1 for d in discovered if d['server'] == '国服')
    gl_count = sum(1 for d in discovered if d['server'] == '国际服')
    from PySide6.QtWidgets import QApplication
    owner = parent or QApplication.activeWindow()
    dlg = Dialog(
        owner,
        '从本地启动器导入账号',
        message=f'检测到本地启动器缓存：国服 {cn_count} 个 · 国际服 {gl_count} 个。仅只读脱敏账号名与区服，绝不读取或保存登录凭证（oauthCode）。',
        ok_text='导入选中账号',
        cancel_text='取消',
        width=520,
    )

    quick = QHBoxLayout()
    quick.setSpacing(6)
    btn_all = Button('全选未导入', variant='subtle', size='small', parent=dlg.panel)
    btn_cn = Button('仅选国服', variant='subtle', size='small', parent=dlg.panel)
    btn_gl = Button('仅选国际服', variant='subtle', size='small', parent=dlg.panel)
    btn_none = Button('全不选', variant='subtle', size='small', parent=dlg.panel)
    for b in (btn_all, btn_cn, btn_gl, btn_none):
        quick.addWidget(b)
    quick.addStretch(1)
    dlg.body.addLayout(quick)

    scroll = QScrollArea(dlg.panel)
    scroll.setWidgetResizable(True)
    scroll.setMinimumHeight(220)
    scroll.setMaximumHeight(340)
    host = QWidget(scroll)
    list_lay = QVBoxLayout(host)
    list_lay.setContentsMargins(6, 4, 6, 4)
    list_lay.setSpacing(6)

    checks = []
    for item in discovered:
        probes = item.get('match_keys') or [item['account_key']]
        already = any(
            ek in probes or any(account_key_matches(ek, pk) or account_key_matches(pk, ek) for pk in probes)
            for ek in existing_list
        )
        suffix = '（已存在）' if already else ''
        cb = QCheckBox(f"[{item['server']}]  {item['display']}{suffix}", host)
        cb.setEnabled(not already)
        cb.setChecked(not already)
        checks.append((cb, item, already))
        list_lay.addWidget(cb)
    list_lay.addStretch(1)
    scroll.setWidget(host)
    dlg.body.addWidget(scroll)

    def _select_by(server_filter):
        for cb, item, already in checks:
            if already:
                continue
            cb.setChecked(server_filter is None or item['server'] == server_filter)

    btn_all.clicked.connect(lambda *_: _select_by(None))
    btn_cn.clicked.connect(lambda *_: _select_by('国服'))
    btn_gl.clicked.connect(lambda *_: _select_by('国际服'))
    btn_none.clicked.connect(lambda *_: _select_by('__NONE__'))

    task_combo = None
    if available_tasks:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(Label('默认执行任务：', 'strong', dlg.panel))
        task_combo = ComboBox(dlg.panel)
        task_combo.addItem('暂不指定任务', None)
        routine_cls = _routine_task_class()
        default_idx = 0
        for t in available_tasks:
            ref = task_reference(t)
            task_combo.addItem(getattr(t, 'name', ref['class']), ref)
            if isinstance(t, routine_cls) and default_idx == 0:
                default_idx = task_combo.count() - 1
        task_combo.setCurrentIndex(default_idx)
        row.addWidget(task_combo, 1)
        dlg.body.addLayout(row)

    accepted = dlg.exec()
    selected = [item for cb, item, already in checks if not already and cb.isChecked()]
    task_ref = task_combo.currentData() if task_combo is not None else None
    dlg.deleteLater()
    if not accepted:
        return None
    return selected, task_ref


class AccountStatusTable(QTableWidget):
    """Show complete wrapped rows; let the page own vertical scrolling."""

    def __init__(self):
        super().__init__()
        self.verticalHeader().hide()
        self.setWordWrap(True)
        self.setTextElideMode(Qt.ElideNone)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.size_timer = QTimer(self)
        self.size_timer.setSingleShot(True)
        self.size_timer.timeout.connect(self.fit_contents)

    def schedule_fit(self):
        self.size_timer.start(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.schedule_fit()

    def fit_contents(self):
        width = self.viewport().width()
        self.setColumnWidth(0, int(width * 0.3))
        self.setColumnWidth(1, width - self.columnWidth(0))
        for row in range(self.rowCount()):
            row_height = self.verticalHeader().defaultSectionSize()
            for column in range(self.columnCount()):
                item = self.item(row, column)
                if item is None:
                    continue
                option = QStyleOptionViewItem()
                self.itemDelegate().initStyleOption(option, self.indexFromItem(item))
                bounds = QFontMetrics(option.font).boundingRect(
                    0, 0, max(1, self.columnWidth(column) - 24), 100000,
                    Qt.TextWordWrap, item.text())
                row_height = max(row_height, bounds.height() + 20)
            self.setRowHeight(row, row_height)
        height = self.horizontalHeader().height() + self.verticalHeader().length() + 2 * self.frameWidth()
        self.setFixedHeight(height)
        self.updateGeometry()


class AccountConfigContent(ConfigForm):
    """Use the task page's editors and sub-config visibility rules."""

    def __init__(self, task, config, owner):
        self.owner = owner
        super().__init__(task, config, task.default_config,
                         task.config_description, account_types(task.config_type, config), owner)

    def _adjust_config_content_size(self):
        super()._adjust_config_content_size()
        self.updateGeometry()
        self.owner.schedule_resize()


class AccountTaskCard(Card):
    def __init__(self, account, tasks, remove, parent=None):
        super().__init__(parent)
        self.expanded = False
        self.header = QWidget(self)
        # The header must never absorb the card's extra vertical space: doing
        # so spreads the title, status and expand button across a tall card
        # when the details are shown/hidden. Let the content decide its height.
        self.header.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.header_layout = QHBoxLayout(self.header)
        self.title_label = QLabel('新账号')
        self.title_label.setProperty('role', 'strong')
        self.description_label = QLabel('无')
        self.description_label.setProperty('role', 'secondary')
        labels = QVBoxLayout()
        labels.addWidget(self.title_label)
        labels.addWidget(self.description_label)
        self.header_layout.addLayout(labels, 1)
        self.expand_button = Button(icon="chevron-down", variant="subtle")
        self.expand_button.clicked.connect(lambda *_: self.set_expanded(not self.expanded))
        self.details = QWidget(self)
        self.viewLayout = QVBoxLayout(self.details)
        self.details.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.addWidget(self.header)
        layout.addWidget(self.details)
        self.header_layout.addWidget(self.expand_button)
        self.tasks = tasks
        self.reference = deepcopy(account.get('task'))
        self.values = deepcopy(account.get('config', {}))
        self.content = None
        self.drafts = {}
        self.resize_timer = QTimer(self)
        self.resize_timer.setSingleShot(True)
        self.resize_timer.timeout.connect(self.resize_content)
        self.result_label = QLabel('未运行')
        self.header_layout.insertWidget(1, self.result_label)
        self.enabled_switch = Switch(parent=self)
        self.enabled_switch.setToolTip('启用 / 停用')
        self.enabled_switch.setChecked(account.get('enabled', True))
        self.header_layout.insertWidget(2, self.enabled_switch)

        self.account_edit = QLineEdit()
        self.account_edit.setPlaceholderText('去掉所有 *，例如 1231234 或 Ab12@outlook.com')
        self.account_edit.setMinimumWidth(280)
        self.account_edit.setText(account.get('account_key', ''))
        row = SettingRow('账号标识', control_width=320)
        row.set_control(self.account_edit)
        self.viewLayout.addWidget(row)

        self.task_combo = ComboBox()
        self.task_combo.setMinimumWidth(280)
        self.task_combo.addItem('无', userData=None)
        selected_index = 0
        for task in tasks:
            reference = task_reference(task)
            self.task_combo.addItem(og.app.tr(task.name), userData=reference)
            if reference == self.reference:
                selected_index = self.task_combo.count() - 1
        if self.reference is not None and selected_index == 0:
            self.task_combo.setPlaceholderText(f"任务不可用：{self.reference['class']}，请重新选择")
            selected_index = -1
        self.task_combo.setCurrentIndex(selected_index)
        row = SettingRow('执行任务', '选择一次性任务；“无”仅测试切号。', control_width=320)
        row.set_control(self.task_combo)
        self.viewLayout.addWidget(row)

        # Per-account client server. Empty means "follow the global Game Server
        # option"; selecting one overrides it just for this account's run.
        self.server_combo = ComboBox()
        self.server_combo.setMinimumWidth(280)
        self.server_combo.addItem('跟随全局', userData=None)
        for server in ('国服', '国际服'):
            self.server_combo.addItem(server, userData=server)
        server_index = max(0, self.server_combo.findData(account.get('server')))
        self.server_combo.setCurrentIndex(server_index)
        row = SettingRow('客户端服务器', '该账号执行时使用国服/国际服路径；默认跟随主界面配置。', control_width=320)
        row.set_control(self.server_combo)
        self.viewLayout.addWidget(row)

        self.config_container = QWidget()
        # Never let a previously rendered ConfigForm keep the container tall
        # after switching back to "无" (no per-account task).
        self.config_container.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self.config_layout = QVBoxLayout(self.config_container)
        self.config_layout.setContentsMargins(0, 0, 0, 0)
        self.viewLayout.addWidget(self.config_container)
        self.delete_button = Button('删除账号', icon="trash")
        self.delete_button.clicked.connect(lambda *_: remove(self))
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(self.delete_button)
        self.viewLayout.addLayout(footer)
        self.account_edit.textChanged.connect(self.update_header)
        self.task_combo.currentIndexChanged.connect(self.task_changed)
        self.render_config()
        self.update_header()

    def selected_task(self):
        return next((task for task in self.tasks if task_reference(task) == self.reference), None)

    def render_config(self):
        if self.content is not None:
            self.config_layout.removeWidget(self.content)
            self.content.hide()
            self.content.deleteLater()
            self.content = None
        task = self.selected_task()
        if task is not None:
            self.values = effective_config(task, self.values)
            self.content = AccountConfigContent(task, self.values, self)
            self.config_layout.addWidget(self.content)
        self.config_layout.invalidate()
        self.config_layout.activate()
        self.config_container.updateGeometry()
        self.schedule_resize()

    def schedule_resize(self):
        self.resize_timer.start(0)

    def set_expanded(self, expanded):
        self.expanded = expanded
        self.details.setVisible(expanded)
        self.expand_button.set_icon("chevron-up" if expanded else "chevron-down")
        self.resize_content()
        # A second pass after the layout event loop settles catches ConfigForm
        # rows whose height-for-width is computed lazily on first show.
        self.schedule_resize()

    def resize_content(self):
        # Do not freeze the card at a sizeHint sampled mid-layout. During
        # expand/collapse (and ConfigForm's deferred resize callback) that
        # hint can still describe the previous visibility state, leaving a
        # huge empty card with a stretched header. Let Qt lay the card out
        # naturally from its visible children instead.
        self.setMinimumHeight(0)
        self.setMaximumHeight(16777215)
        self.details.setSizePolicy(
            QSizePolicy.Preferred,
            QSizePolicy.Maximum if self.details.isHidden() else QSizePolicy.Preferred,
        )
        self.viewLayout.invalidate()
        self.viewLayout.activate()
        self.layout().invalidate()
        self.layout().activate()
        self.updateGeometry()
        # Freeze only after the layouts above have been recalculated. The old
        # code sampled sizeHint before that step and could lock a collapsed
        # card at its previously expanded height.
        height = self.sizeHint().height()
        if height > 0:
            self.setFixedHeight(height)

    def update_result(self, result):
        if not result:
            self.result_label.setText('未运行')
            self.result_label.setToolTip('该账号尚无运行记录')
            return
        status = result.get('status')
        stamp = result.get('finished_at', '')
        try:
            stamp = datetime.fromisoformat(stamp).astimezone().strftime('%Y-%m-%d %H:%M:%S')
        except (TypeError, ValueError):
            stamp = '时间未知'
        symbol = '✓' if status == 'success' else '✗'
        label = {'success': '成功', 'failed': '失败', 'cancelled': '已停止'}.get(status, '未知')
        self.result_label.setText(f'{symbol} {stamp}')
        self.result_label.setToolTip(f'上次运行：{label}\n结束时间：{stamp}\n{result.get("message", "")}')

    def task_changed(self, index):
        # Retain unsaved edits when switching away and back within this card.
        # Qt's QVariant conversion can change dictionary insertion order.
        self.drafts[self.reference_key()] = deepcopy(dict(self.values))
        self.reference = self.task_combo.itemData(index)
        self.values = self.drafts.get(self.reference_key(), {})
        self.render_config()
        self.update_header()

    def reference_key(self):
        return (self.reference['module'], self.reference['class']) if self.reference else None

    def update_header(self, *_):
        self.title_label.setText(display_account(self.account_edit.text()) or '新账号')
        self.description_label.setText(self.task_combo.currentText() or '任务不可用，请重新选择')

    def snapshot(self):
        return {'account_key': self.account_edit.text(), 'task': deepcopy(self.reference),
                'enabled': self.enabled_switch.isChecked(),
                'server': self.server_combo.currentData(),
                'config': deepcopy(dict(self.values)) if self.reference else {}}


class MultiAccountConfigTab(CustomTab):
    def __init__(self, execution_owner=None):
        super().__init__()
        self.cards = []
        self.loaded = False
        self.store = None
        self.runner = execution_owner
        self.dismissed_run = None
        self.info_run = None
        self.elapsed_text = ''
        self.results_signature = None
        self.run_results = {}
        self._routine_options = None
        header = QHBoxLayout()
        title = QLabel('多账号配置')
        title.setProperty('role', 'subtitle')
        header.addWidget(title)
        header.addStretch(1)
        self.start_button = Button('开始执行', icon="play", variant="primary")
        self.stop_button = Button('停止执行', icon="x")
        self.start_button.clicked.connect(self.start_clicked)
        self.stop_button.clicked.connect(self.stop_clicked)
        header.addWidget(self.start_button)
        header.addWidget(self.stop_button)
        self.addLayout(header)
        self.add_widget(QLabel('按卡片顺序执行。配置独立保存，任务失败时停止后续账号。'))
        self.account_hint = QLabel(
            '账号统一删除所有 * 后完整匹配，保留大小写。'
            '例如 Ab****12@outlook.com 填 Ab12@outlook.com；159****1234 填 1591234。'
        )
        self.account_hint.setWordWrap(True)
        self.add_widget(self.account_hint)
        self.status_table = AccountStatusTable()
        self.status_table.setColumnCount(2)
        self.status_table.setHorizontalHeaderLabels([self.tr('Info'), self.tr('Value')])
        self.status_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.status_card = self.add_card('运行状态 / 日志', self.status_table)
        self.close_info_button = Button(icon="x", variant="subtle", parent=self.status_card)
        self.close_info_button.setFixedSize(28, 28)
        self.close_info_button.setToolTip(self.tr('Close'))
        self.close_info_button.clicked.connect(self.close_task_info)
        self.status_card.add_top_widget(self.close_info_button)
        self.status_card.hide()

        self.accounts_widget = QWidget()
        self.accounts_widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        self.accounts_layout = QVBoxLayout(self.accounts_widget)
        self.accounts_layout.setContentsMargins(0, 0, 0, 0)
        self.accounts_layout.setAlignment(Qt.AlignTop)
        self.accounts_layout.setSpacing(6)
        self.add_widget(self.accounts_widget)
        footer = QHBoxLayout()
        self.add_button = Button('新增账号', icon="plus")
        self.import_button = Button('从启动器导入', icon="plus")
        self.save_button = Button('保存配置', icon="check", variant="primary")
        self.add_button.clicked.connect(lambda *_: self.add_account())
        self.import_button.clicked.connect(lambda *_: self.import_from_launcher())
        self.save_button.clicked.connect(lambda *_: self.save_accounts())
        footer.addWidget(self.add_button)
        footer.addWidget(self.import_button)
        footer.addStretch(1)
        footer.addWidget(self.save_button)
        self.addLayout(footer)
        self.vBoxLayout.addStretch(1)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.refresh_status)
        self.refresh_status()

    @property
    def name(self):
        return '多账号配置'

    @property
    def icon(self):
        return Icon.PEOPLE

    def showEvent(self, event):
        super().showEvent(event)
        # MainWindow injects executor only after CustomTab construction.
        if not self.loaded and self.executor is not None:
            self.store = MultiAccountConfigStore(self.executor.config_folder)
            if self.runner is None:
                self.runner = self.executor.get_task_by_class(MultiAccountConfigTask)
            try:
                accounts = self.store.load()
            except (OSError, ValueError) as error:
                self.show_error(error)
            else:
                for account in accounts:
                    self.add_account(account)
                self.loaded = True
                # Snapshot the plan names so edits made in the routine editor
                # (which has its own modal dialog) can be detected on refresh.
                self._routine_options = self._plan_options()
        self.refresh_status()
        self.timer.start()

    def _plan_options(self):
        """Read plan names straight from disk, independent of task config init."""
        if self.executor is None:
            return None
        from src.task.routine.RoutinePlans import PLAN_SELECTOR, RoutinePlanStore
        options = list(RoutinePlanStore(self.executor.config_folder).load())
        try:
            task = self.executor.get_task_by_class(_routine_task_class())
        except (KeyError, LookupError, TypeError):
            task = None
        if task is not None:
            config_type = task.config_type.get(PLAN_SELECTOR)
            if isinstance(config_type, dict):
                config_type['options'] = options
        return options

    def _sync_plan_options(self):
        """Rebuild RoutineTask cards when plans were added/renamed elsewhere."""
        options = self._plan_options()
        if options is None or options == self._routine_options:
            return
        self._routine_options = options
        task_class = _routine_task_class()
        for card in self.cards:
            selected = card.selected_task()
            if selected is not None and isinstance(selected, task_class):
                card.render_config()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def add_account(self, account=None):
        account = account or {'account_key': '', 'task': None, 'config': {}}
        card = AccountTaskCard(account, collect_available_tasks(self.executor), self.remove_account)
        card.account_edit.textChanged.connect(lambda *_: self.update_card_result(card))
        self.cards.append(card)
        self.update_card_result(card)
        self.accounts_layout.addWidget(card)
        if not account['account_key']:
            card.set_expanded(True)

    def remove_account(self, card):
        self.cards.remove(card)
        self.accounts_layout.removeWidget(card)
        card.hide()
        card.deleteLater()

    def import_from_launcher(self):
        if self.executor is None or (self.runner and self.runner.enabled):
            return
        existing_keys = [card.account_edit.text().strip() for card in self.cards if card.account_edit.text().strip()]
        available = collect_available_tasks(self.executor)
        result = open_launcher_import_dialog(self, existing_keys, available_tasks=available)
        if not result:
            return
        selected, task_ref = result
        if not selected:
            show_toast(self, '未选中需要导入的新账号', tone='warning', duration=2500)
            return
        for item in selected:
            self.add_account({
                'account_key': item['account_key'],
                'enabled': True,
                'server': item['server'],
                'task': deepcopy(task_ref) if task_ref is not None else None,
                'config': {},
            })
        show_toast(
            self,
            f'已添加 {len(selected)} 个启动器账号到列表，请核对后点击「保存配置」。',
            title=self.tr('Multi-account configuration'),
            tone='success',
            duration=4000,
        )

    def show_error(self, error):
        show_toast(self, str(error), title=self.tr('Multi-account configuration'), tone='danger', duration=6000)

    def save_accounts(self, notify=True):
        if not self.loaded or (self.runner and self.runner.enabled):
            return False
        try:
            self.store.save([card.snapshot() for card in self.cards], self.executor)
        except (OSError, ValueError, TypeError) as error:
            self.show_error(error)
            return False
        if notify:
            show_toast(self, self.tr('Configuration saved'), title=self.tr('Multi-account configuration'), tone='success', duration=2000)
        return True

    def start_clicked(self):
        if not self.runner or self.runner.enabled:
            return
        if not any(card.enabled_switch.isChecked() for card in self.cards):
            self.show_error('请先新增并启用至少一个账号。')
            return
        if self.save_accounts(notify=False):
            og.app.start_controller.start(self.runner)
            self.refresh_status()

    def stop_clicked(self):
        if self.runner and self.runner.enabled:
            self.runner.disable()
            self.runner.unpause()

    def refresh_status(self):
        self.refresh_results()
        self._sync_plan_options()
        busy = bool(self.runner and self.runner.enabled)
        ready = self.loaded and self.runner is not None
        self.start_button.setEnabled(ready and not busy)
        self.stop_button.setEnabled(busy)
        for widget in (self.accounts_widget, self.add_button, self.import_button, self.save_button):
            widget.setEnabled(ready and not busy)
        start_time = self.runner.start_time if self.runner else 0
        if not start_time or self.dismissed_run == start_time:
            self.status_card.hide()
            return
        if self.info_run != start_time:
            self.info_run = start_time
            self.elapsed_text = format_elapsed(time.time() - start_time)
        if busy:
            self.elapsed_text = format_elapsed(time.time() - start_time)
        status = self.tr('Running') if busy else self.tr('Completed')
        self.status_card.titleLabel.setText(
            f'{status}: {self.tr(self.runner.name)} {self.tr("Time Elapsed")}: {self.elapsed_text}')
        self.status_card.show()
        info = dict(self.runner.info) if self.runner else {}
        self.status_table.setRowCount(len(info))
        for row, (key, value) in enumerate(info.items()):
            text = value_to_string(value)
            if self.status_table.item(row, 0) is None:
                self.status_table.setItem(row, 0, QTableWidgetItem())
                self.status_table.setItem(row, 1, QTableWidgetItem())
            self.status_table.item(row, 0).setText(og.app.tr(key))
            # gettext uses the empty msgid for catalog metadata, not an empty label.
            self.status_table.item(row, 1).setText(og.app.tr(text) if text else '')
        self.status_table.schedule_fit()

    def close_task_info(self):
        self.dismissed_run = self.info_run
        self.status_card.hide()

    def update_card_result(self, card):
        card.update_result(self.run_results.get(card.account_edit.text()))

    def refresh_results(self):
        if self.store is None:
            return
        signature = None
        try:
            signature = self.store.results_path.stat().st_mtime_ns if self.store.results_path.exists() else 0
            if signature == self.results_signature:
                return
            self.run_results = self.store.load_results()
        except (OSError, ValueError) as error:
            self.show_error(error)
            # Retry when the file changes rather than showing an error every tick.
            self.results_signature = signature
            return
        self.results_signature = signature
        for card in self.cards:
            self.update_card_result(card)
