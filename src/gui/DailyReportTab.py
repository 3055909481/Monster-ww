"""Daily execution report tab.

Shows the latest game day's per-account results: account, server, status,
routine steps with run counts, stamina spent, rewards and finish time. Click a
row to expand a sub-step timeline. Read-only: never starts or stops tasks.
Registered as a custom tab so the framework itself is untouched.
"""

import csv

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QPalette
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from Mon.ui.qt.widget.CustomTab import CustomTab
from Mon.ui.qt.kit.buttons import Button
from Mon.ui.qt.kit.theme import theme

from src.daily_report import DailyReportStore, empty_report, summarize

STATUS_LABELS = {
    'success': '成功', 'failed': '失败',
    'partial': '部分完成', 'skipped': '跳过',
}

STATUS_COLORS_DARK = {'success': '#97C459', 'failed': '#F09595', 'partial': '#E3B341'}
STATUS_COLORS_LIGHT = {'success': '#3B8A0B', 'failed': '#C42B1C', 'partial': '#9A6A00'}
ROW_HIGHLIGHT_DARK = QColor('#243447')
ROW_HIGHLIGHT_LIGHT = QColor('#E8F1FB')

TYPE_COLORS = {
    '凝素领域': '#E8C477', '模拟领域': '#8DBCFF', '无音清剿': '#79D3DF',
    '讨伐强敌': '#F0969A', '战歌重奏': '#C8A8F5', '梦魇巢穴': '#8DD6A1',
    '领取活跃度奖励 / 邮件': '#E2C07F', '培养目标自动补齐': '#8DD6A1',
    '拉海洛方块': '#C8A8F5', '梦幻游园': '#C8A8F5',
}

REWARD_COLORS = {
    '贝币': '#E2C07F', '星声': '#E2C07F', '活动币': '#E2C07F',
    '声骸': '#8DD6A1', '调谐器': '#8DD6A1', '武器素材': '#8DD6A1',
    '技能素材': '#8DD6A1', '技能材料': '#8DD6A1', '电台经验': '#79D3DF',
}


def _dark(widget=None):
    # Theme tokens are authoritative: offline builds can carry a light QPalette
    # while the kit stylesheet paints a dark surface, which used to make
    # palette(text)-based labels almost invisible there.
    try:
        return theme.is_dark()
    except Exception:
        try:
            return widget.palette().color(QPalette.ColorRole.Window).lightness() < 128
        except Exception:
            return True


def _text(color='text'):
    return theme.color(color).name()


def _status_color(status, dark):
    table = STATUS_COLORS_DARK if dark else STATUS_COLORS_LIGHT
    return table.get(status, '#9A9A94')


def _pill(text, color, dark):
    """Return a small colored QLabel (pill), used for step/reward tags."""
    label = QLabel(text)
    label.setContentsMargins(5, 1, 5, 1)
    alpha = '22' if dark else '30'
    label.setStyleSheet(
        f'QLabel {{ background-color: {color}{alpha}; color: {color}; '
        f'border-radius: 4px; padding: 2px 5px; font-size: 11px; }}')
    return label


class DailyReportTab(CustomTab):
    # 'calendar' is a bundled kit icon verified against Mon-script v3.0.17.
    # Plotting a distinct nav icon avoids the default grid collision.
    icon = 'calendar'

    def __init__(self):
        self._executor = None
        self._report = empty_report()
        self._expanded = set()
        self.table = None
        super().__init__()
        self.setObjectName('DailyReportTab')
        self.tr_name = self.tr('每日执行统计')
        self.timer = QTimer(self)
        self.timer.setInterval(5000)

    @property
    def name(self):
        return self.tr_name

    @property
    def executor(self):
        return self._executor

    @executor.setter
    def executor(self, value):
        self._executor = value
        if self.table is None and value is not None:
            self._build()
        elif self.table is not None:
            self._refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.timer.stop()

    # ------------------------------------------------------------------ build
    def _kpi_card(self, parent, label, value, foot, color):
        card = QFrame(parent)
        # QLabel inherits QFrame. A bare QFrame selector leaks this border onto
        # every label inside the card, so scope it to the card's objectName.
        card.setObjectName('kpi_card')
        card.setStyleSheet(
            'QFrame#kpi_card { background-color: %s; '
            'border: 1px solid %s; border-radius: 10px; }'
            % (_text('surface_alt'), _text('border')))
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        head = QLabel(label, card)
        head.setStyleSheet(f'color: {_text()}; font-size: 12px;')
        dot = QLabel('●', card)
        dot.setStyleSheet(f'color: {color}; font-size: 9px;')
        head_row = QHBoxLayout()
        head_row.addWidget(dot)
        head_row.addWidget(head)
        head_row.addStretch(1)
        layout.addLayout(head_row)
        val = QLabel(str(value), card)
        val.setObjectName('kpi_value')
        val.setStyleSheet(f'color: {color}; font-size: 24px; font-weight: 700;')
        layout.addWidget(val)
        foot_label = QLabel(foot, card)
        foot_label.setObjectName('kpi_foot')
        foot_label.setStyleSheet(f'color: {_text("text_secondary")}; font-size: 11px;')
        layout.addWidget(foot_label)
        return card

    def _build(self):
        body = QWidget(self.view)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        header = QHBoxLayout()
        self.title_label = QLabel(self.tr('每日执行统计 · 最新游戏日'), body)
        self.title_label.setStyleSheet(
            f'color: {_text()}; font-size: 15px; font-weight: 600;')
        header.addWidget(self.title_label)
        header.addStretch(1)
        self.refresh_btn = Button(self.tr('刷新'), icon='refresh', parent=body)
        self.refresh_btn.clicked.connect(self._manual_refresh)
        header.addWidget(self.refresh_btn)
        self.export_btn = Button(self.tr('导出 CSV'), icon='export', parent=body)
        self.export_btn.clicked.connect(self._export_csv)
        header.addWidget(self.export_btn)
        layout.addLayout(header)

        self.kpi_row = QHBoxLayout()
        for key, label, color in (
                ('total', self.tr('执行账号数'), '#8DBCFF'),
                ('success', self.tr('完整成功'), '#97C459'),
                ('stamina', self.tr('消耗体力合计'), '#79D3DF'),
                ('step_runs', self.tr('子条目执行次数'), '#E8C477')):
            card = self._kpi_card(body, label, 0, '', color)
            card.setProperty('kpi_key', key)
            self.kpi_row.addWidget(card)
        layout.addLayout(self.kpi_row)

        toolbar = QHBoxLayout()
        self.search = QLineEdit(body)
        self.search.setPlaceholderText(self.tr('搜索账号…'))
        self.search.setMinimumWidth(220)
        self.search.textChanged.connect(lambda: self._refresh())
        toolbar.addWidget(self.search, 1)
        self.server_filter = QComboBox(body)
        self.server_filter.setMinimumWidth(110)
        self.server_filter.addItems(['', self.tr('国服'), self.tr('国际服')])
        self.server_filter.currentIndexChanged.connect(lambda: self._refresh())
        toolbar.addWidget(self.server_filter)
        self.status_filter = QComboBox(body)
        self.status_filter.setMinimumWidth(110)
        self.status_filter.addItems([
            '', self.tr('成功'), self.tr('失败'), self.tr('部分完成')])
        self.status_filter.currentIndexChanged.connect(lambda: self._refresh())
        toolbar.addWidget(self.status_filter)
        layout.addLayout(toolbar)

        self.table = QTableWidget(body)
        self.table.setColumnCount(8)
        self.table.setHorizontalHeaderLabels([
            self.tr('账号'), self.tr('区服'), self.tr('状态'),
            self.tr('执行任务 / 子条目次数'), self.tr('消耗体力'),
            self.tr('领取奖励'), self.tr('完成时间'), self.tr('操作'),
        ])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        header_view = self.table.horizontalHeader()
        for column, width in ((0, 150), (1, 78), (2, 96), (4, 100), (6, 92), (7, 60)):
            self.table.setColumnWidth(column, width)
            header_view.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(5, 210)
        self.table.cellClicked.connect(self._toggle_row)
        layout.addWidget(self.table, 1)

        self.add_widget(body)
        self.timer.timeout.connect(self._refresh)
        self._refresh()

    # --------------------------------------------------------------- refresh
    def _rows(self):
        rows = []
        query = (self.search.text() if self.search else '').strip().lower()
        server = self.server_filter.currentText() if self.server_filter else ''
        status = self.status_filter.currentIndex() if self.status_filter else 0
        status_key = {1: 'success', 2: 'failed', 3: 'partial'}.get(status)
        for row in (self._report.get('accounts') or {}).values():
            if not isinstance(row, dict):
                continue
            account = str(row.get('account', ''))
            if query and query not in account.lower():
                continue
            if server and server != str(row.get('server', '')):
                continue
            if status_key and str(row.get('status', '')) != status_key:
                continue
            rows.append(row)
        rows.sort(key=lambda r: str(r.get('finished_at', '')))
        return rows

    def _refresh(self):
        if self.table is None or self.executor is None:
            return
        try:
            folder = self.executor.config_folder
            self._report = DailyReportStore(folder).load()
        except Exception:
            self._report = empty_report()
        self._render_kpis(self._rows())
        self._render_table(self._rows())

    def _manual_refresh(self):
        self._refresh()

    def _render_kpis(self, rows):
        total = len(rows)
        stamina = 0
        step_runs = 0
        success = 0
        for row in rows:
            if row.get('status') == 'success':
                success += 1
            for group in (row.get('groups') or []):
                if not isinstance(group, dict):
                    continue
                for step in (group.get('steps') or []):
                    if isinstance(step, dict):
                        stamina += int(step.get('stamina') or 0)
                        step_runs += int(step.get('count') or 0)
        values = {'total': total, 'success': success,
                  'stamina': stamina, 'step_runs': step_runs}
        foots = {
            'total': self.tr('含全部区服'),
            'success': self.tr('失败 {n}').format(n=sum(
                r.get('status') == 'failed' for r in rows)),
            'stamina': self.tr('按子条目次数累计'),
            'step_runs': self.tr('含日常一条龙各条目'),
        }
        for index in range(self.kpi_row.count()):
            card = self.kpi_row.itemAt(index).widget()
            if card is None:
                continue
            key = card.property('kpi_key')
            value_label = card.findChild(QLabel, 'kpi_value')
            foot_label = card.findChild(QLabel, 'kpi_foot')
            if value_label is not None:
                value_label.setText(str(values.get(key, 0)))
            if foot_label is not None:
                foot_label.setText(foots.get(key, ''))

    def _render_table(self, rows):
        dark = _dark(self.table)
        # Collapse expanded keys that are no longer visible.
        visible_keys = {str(r.get('account', '')) for r in rows}
        self._expanded &= visible_keys
        total_rows = sum(1 + (1 if str(r.get('account', '')) in self._expanded else 0)
                         for r in rows)
        self.table.setRowCount(total_rows)
        target = 0
        for row in rows:
            key = str(row.get('account', ''))
            self._fill_row(target, row, dark)
            target += 1
            if key in self._expanded:
                self._fill_detail(target, row, dark)
                target += 1

    def _fill_row(self, index, row, dark):
        values = [
            str(row.get('account', '') or '—'),
            str(row.get('server', '') or '—'),
            str(STATUS_LABELS.get(str(row.get('status', '')),
                                  str(row.get('status', '')) or '—')),
            '', '', '',
            str(row.get('finished_at', '') or '')[-8:],
            self.tr('详情') if str(row.get('account', '')) not in self._expanded else self.tr('收起'),
        ]
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            if column == 2:
                item.setForeground(QBrush(QColor(
                    _status_color(str(row.get('status', '')), dark))))
            if column == 0 and row.get('status') == 'failed':
                item.setForeground(QBrush(QColor(_status_color('failed', dark))))
            self.table.setItem(index, column, item)

        groups = row.get('groups') or []
        task_cell = QWidget(self.table)
        task_layout = QHBoxLayout(task_cell)
        task_layout.setContentsMargins(2, 2, 2, 2)
        task_layout.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        stamina_total = 0
        reward_names = []
        for group in groups:
            if not isinstance(group, dict):
                continue
            name = str(group.get('name', ''))
            group_widget = QWidget(task_cell)
            group_layout = QVBoxLayout(group_widget)
            group_layout.setContentsMargins(0, 0, 0, 0)
            head = QLabel(name + (' · ' + str(row.get('plan', ''))
                                  if row.get('plan') and group.get('kind') == 'routine' else ''))
            head.setStyleSheet('font-weight: 600; font-size: 11px;')
            group_layout.addWidget(head)
            step_row = QHBoxLayout()
            step_row.setContentsMargins(0, 0, 0, 0)
            for step in (group.get('steps') or []):
                if not isinstance(step, dict):
                    continue
                text = f"{step.get('name', '')}×{step.get('count', 0)}"
                step_row.addWidget(_pill(text, TYPE_COLORS.get(
                    str(step.get('name', '')), '#8DBCFF'), dark))
                stamina_total += int(step.get('stamina') or 0)
                for reward in (step.get('reward') or []):
                    if reward not in reward_names:
                        reward_names.append(str(reward))
            step_row.addStretch(1)
            group_layout.addLayout(step_row)
            task_layout.addWidget(group_widget)
        if not groups:
            empty_label = QLabel(self.tr('未执行'))
            empty_label.setStyleSheet(f'color: {_text("text_secondary")};')
            task_layout.addWidget(empty_label)
        task_layout.addStretch(1)
        self.table.setCellWidget(index, 3, task_cell)

        self.table.setItem(index, 4, QTableWidgetItem(str(stamina_total)))
        reward_widget = QWidget(self.table)
        reward_layout = QHBoxLayout(reward_widget)
        reward_layout.setContentsMargins(2, 2, 2, 2)
        reward_layout.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for name in reward_names[:12]:
            reward_layout.addWidget(_pill(name, REWARD_COLORS.get(name, '#8DD6A1'), dark))
        reward_layout.addStretch(1)
        if not reward_names:
            none_label = QLabel('—')
            none_label.setStyleSheet(f'color: {_text("text_secondary")};')
            reward_layout.addWidget(none_label)
        self.table.setCellWidget(index, 5, reward_widget)

    def _fill_detail(self, index, row, dark):
        panel = QWidget(self.table)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 8, 14, 8)
        groups = row.get('groups') or []
        if not groups:
            label = QLabel(self.tr('当日未执行任何任务'))
            label.setStyleSheet(f'color: {_text("text_secondary")};')
            layout.addWidget(label)
        for group in groups:
            if not isinstance(group, dict):
                continue
            title = QLabel(str(group.get('name', ''))
                           + (f"（{self.tr('计划')}：{row.get('plan', '')}）"
                              if row.get('plan') and group.get('kind') == 'routine' else ''))
            title.setStyleSheet('font-weight: 600; font-size: 12px;')
            layout.addWidget(title)
            for step in (group.get('steps') or []):
                if not isinstance(step, dict):
                    continue
                stamina = int(step.get('stamina') or 0)
                per = 40 if '领域' in str(step.get('name', '')) else (
                    60 if step.get('name') in ('无音清剿', '讨伐强敌', '战歌重奏') else 0)
                cost = (f"{self.tr('体力')} {stamina}"
                        + (f"（{step.get('count', 0)}×{per}）" if per else '')) if stamina else self.tr('无体力消耗')
                text = (f"• {step.get('name', '')}"
                        + (f" · {step.get('sub', '')}" if step.get('sub') else '')
                        + f"  ×{step.get('count', 0)}    {cost}    {step.get('time', '')}")
                line = QLabel(text)
                line.setStyleSheet(
                    f'font-size: 11px; color: {_text()}; padding-left: 10px;')
                layout.addWidget(line)
                rewards = step.get('reward') or []
                if rewards:
                    rw = QHBoxLayout()
                    rw.setContentsMargins(22, 0, 0, 4)
                    for name in rewards:
                        rw.addWidget(_pill(str(name), REWARD_COLORS.get(str(name), '#8DD6A1'), dark))
                    rw.addStretch(1)
                    layout.addLayout(rw)
        self.table.setSpan(index, 0, 1, 8)
        self.table.setCellWidget(index, 0, panel)
        self.table.setRowHeight(index, max(60, 28 + 22 * sum(
            len(g.get('steps') or []) for g in groups if isinstance(g, dict))))

    def _toggle_row(self, row, column):
        if self.table is None:
            return
        rows = self._rows()
        # Map visual row to account, skipping detail rows.
        index = 0
        target = None
        for data in rows:
            if index == row:
                target = str(data.get('account', ''))
                break
            index += 2 if str(data.get('account', '')) in self._expanded else 1
        if target is None:
            return
        if target in self._expanded:
            self._expanded.discard(target)
        else:
            self._expanded.add(target)
        self._render_table(rows)

    def _export_csv(self):
        try:
            path, _ = QFileDialog.getSaveFileName(
                self, self.tr('导出每日执行统计'), 'daily-report.csv',
                self.tr('CSV 文件 (*.csv)'))
            if not path:
                return
            with open(path, 'w', encoding='utf-8-sig', newline='') as stream:
                writer = csv.writer(stream)
                writer.writerow([
                    '账号', '区服', '状态', '任务组', '子条目', '次数',
                    '体力', '奖励', '时间', '完成时间'])
                for row in self._rows():
                    for group in (row.get('groups') or []):
                        if not isinstance(group, dict):
                            continue
                        for step in (group.get('steps') or []):
                            if not isinstance(step, dict):
                                continue
                            writer.writerow([
                                row.get('account', ''), row.get('server', ''),
                                STATUS_LABELS.get(str(row.get('status', '')),
                                                  str(row.get('status', ''))),
                                group.get('name', ''), step.get('name', ''),
                                step.get('count', 0), step.get('stamina', 0),
                                ' / '.join(str(x) for x in (step.get('reward') or [])),
                                step.get('time', ''), row.get('finished_at', '')])
        except Exception:
            pass
