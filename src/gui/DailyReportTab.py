"""Daily execution report tab.

Shows the latest game day's per-account results: account, server, status,
routine steps with run counts, stamina spent, rewards and finish time. Click a
row to expand a sub-step timeline. Read-only: never starts or stops tasks.
Registered as a custom tab so the framework itself is untouched.
"""

import csv
import re
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QPalette
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QProgressBar, QPushButton, QScrollArea, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from Mon.ui.qt.widget.CustomTab import CustomTab
from Mon.ui.qt.kit.buttons import Button
from Mon.ui.qt.kit.cards import Card
from Mon.ui.qt.kit.labels import Label
from Mon.ui.qt.kit.theme import theme

from src.daily_report import (
    DailyReportStore, empty_report, step_run_count, summarize,
)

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
    try:
        return theme.is_dark()
    except Exception:
        try:
            return widget.palette().color(QPalette.ColorRole.Window).lightness() < 128
        except Exception:
            return True


def _tone(name='text'):
    """Color token for the KPI accents; falls back to the dark palette."""
    fallback = {
        'text': '#EDEDF2', 'text_secondary': '#A6A6B3', 'accent': '#7C5CFF',
        'success': '#4ADE80', 'warning': '#F5B83D',
    }
    try:
        return theme.color(name).name()
    except Exception:
        return fallback.get(name, '#EDEDF2')


def _status_color(status, dark):
    table = STATUS_COLORS_DARK if dark else STATUS_COLORS_LIGHT
    return table.get(status, '#9A9A94')


def _finish_time(value):
    """ISO timestamp -> HH:MM; the old [-8:] slicing showed '+08:00' tails."""
    text = str(value or '')
    try:
        return datetime.fromisoformat(text).strftime('%H:%M')
    except Exception:
        tail = text.split('T')[-1][:5]
        return tail or '—'


def _pill_text_color(color, dark):
    """Keep tag text readable on both themes: darken accents on light surfaces."""
    if dark:
        return color
    c = QColor(color)
    return QColor(max(0, int(c.red() * 0.62)),
                  max(0, int(c.green() * 0.62)),
                  max(0, int(c.blue() * 0.62))).name()


def _pill(text, color, dark):
    """Return a small colored QLabel (pill) with readable text on its tint."""
    c = QColor(color)
    label = Label(str(text), 'body')
    # Qt reads #RRGGBBAA as AARRGGBB, so appending alpha used to change the
    # hue of the fill and made the label text nearly invisible. Use rgba().
    label.setStyleSheet(
        'QLabel { background-color: rgba(%d, %d, %d, %d); color: %s; '
        'border-radius: 4px; padding: 2px 6px; font-size: 11px; }'
        % (c.red(), c.green(), c.blue(), 48 if dark else 62,
           _pill_text_color(color, dark)))
    return label


def _tag_grid(parent, tags, dark, columns=2, limit=9):
    """Lay coloured tags out in a fixed-column grid.

    One long QHBoxLayout squeezes Chinese labels into unreadable slivers (the
    earlier misalignment); a grid wraps them deterministically instead.
    """
    tags = list(tags)
    holder = QWidget(parent)
    grid = QGridLayout(holder)
    grid.setContentsMargins(2, 2, 2, 2)
    grid.setSpacing(4)
    grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
    shown = tags[:limit]
    for index, (text, color) in enumerate(shown):
        grid.addWidget(_pill(text, color, dark), index // columns, index % columns)
    extra = len(tags) - len(shown)
    if extra > 0:
        grid.addWidget(Label('+%d' % extra, 'caption'),
                       (len(shown) + columns - 1) // columns, 0)
    return holder


REWARD_QTY_RE = re.compile(r'^(.*?)\s*[×x]\s*(\d+)$')
STAMINA_DAY_CAP = 240
# Detail rows used to be sized by ``resizeRowToContents``. Qt mis-measured
# nested tag grids, compressed the panel and made its labels paint on top of
# each other and over the next account row. Keep every detail row inside a
# clamped scroll viewport instead: content can never escape into the next row.
DETAIL_MIN_HEIGHT = 190
DETAIL_MAX_HEIGHT = 430


def _aggregate_rewards(groups):
    """Aggregate rewards into ``name × total`` in first-seen order.

    Stored rewards are either a bare category (e.g. ``声骸``) or an explicit
    ``name×qty`` string. The latter already carries the step's total, while a
    bare category is counted once per successful run so multi-run steps show a
    meaningful quantity instead of a single tag.
    """
    totals, order = {}, []
    for group in (groups or []):
        if not isinstance(group, dict):
            continue
        for step in (group.get('steps') or []):
            if not isinstance(step, dict):
                continue
            runs = step_run_count(step)
            if runs <= 0:
                continue
            for reward in (step.get('reward') or []):
                text = str(reward)
                match = REWARD_QTY_RE.match(text)
                name = match.group(1) if match else text
                qty = int(match.group(2)) if match else runs
                if qty <= 0:
                    continue
                if name not in totals:
                    totals[name] = 0
                    order.append(name)
                totals[name] += qty
    return [(name, totals[name]) for name in order]


class DailyReportTab(CustomTab):
    # 'calendar' is a bundled kit icon verified against Mon-script v3.0.17.
    # Plotting a distinct nav icon avoids the default grid collision.
    icon = 'calendar'

    def __init__(self):
        self._executor = None
        self._report = empty_report()
        self._expanded = set()
        self._dates = []
        self._date_idx = 0
        self.table = None
        self.row_count_label = None
        self.date_label = None
        self.latest_badge = None
        self.prev_date_btn = None
        self.next_date_btn = None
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
    def _kpi_card(self, parent, label, value, foot, tone):
        # Use the kit Card so its surface comes from the same stylesheet as the
        # rest of the app. A plain QFrame has no QSS rule and falls back to the
        # light system palette, which produced white cards in the dark UI.
        card = Card(parent, look='inset')
        card.setObjectName('kpi_card')
        color = _tone(tone)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        head = Label(label, 'body', card)
        head.setStyleSheet('font-size: 12px;')
        dot = Label('●', 'body', card)
        dot.setStyleSheet(f'color: {color}; font-size: 9px;')
        head_row = QHBoxLayout()
        head_row.addWidget(dot)
        head_row.addWidget(head)
        head_row.addStretch(1)
        layout.addLayout(head_row)
        val = Label(str(value), 'display', card)
        val.setObjectName('kpi_value')
        val.setTextFormat(Qt.TextFormat.RichText)
        val.setStyleSheet(f'color: {color}; font-size: 24px; font-weight: 700;')
        layout.addWidget(val)
        foot_label = Label(foot, 'secondary', card)
        foot_label.setObjectName('kpi_foot')
        layout.addWidget(foot_label)
        return card

    def _build(self):
        body = QWidget(self.view)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        header = QHBoxLayout()
        heading = QVBoxLayout()
        heading.setSpacing(2)
        self.title_label = Label(self.tr('账号每日执行统计'), 'title', body)
        heading.addWidget(self.title_label)
        heading.addWidget(Label(
            self.tr('可切换游戏日 · 默认最新 · 执行任务按「任务组 → 子条目 ×次数」两级展开'),
            'caption', body))
        header.addLayout(heading, 1)

        datebar = QHBoxLayout()
        datebar.setSpacing(0)
        self.prev_date_btn = QPushButton('‹', body)
        self.prev_date_btn.setFixedWidth(30)
        self.prev_date_btn.setToolTip(self.tr('前一天'))
        self.prev_date_btn.clicked.connect(self._date_prev)
        datebar.addWidget(self.prev_date_btn)
        date_box = QHBoxLayout()
        date_box.setContentsMargins(8, 0, 8, 0)
        self.date_label = Label('', 'strong', body)
        date_box.addWidget(self.date_label)
        self.latest_badge = Label(self.tr('最新'), 'caption', body)
        # Keep the badge subtle: a saturated blue block clashes with the dark
        # kit surface and dominates the date row. Use the theme accent at low
        # alpha and a secondary text colour instead.
        accent = QColor(_tone('accent'))
        self.latest_badge.setStyleSheet(
            'background-color: rgba(%d, %d, %d, 34); color: %s; '
            'border-radius: 5px; padding: 0px 5px; '
            'font-size: 9px; font-weight: 600;'
            % (accent.red(), accent.green(), accent.blue(),
               _tone('text_secondary')))
        date_box.addWidget(self.latest_badge)
        datebar.addLayout(date_box)
        self.next_date_btn = QPushButton('›', body)
        self.next_date_btn.setFixedWidth(30)
        self.next_date_btn.setToolTip(self.tr('后一天'))
        self.next_date_btn.clicked.connect(self._date_next)
        datebar.addWidget(self.next_date_btn)
        header.addLayout(datebar)

        self.refresh_btn = Button(self.tr('刷新'), icon='refresh', parent=body)
        self.refresh_btn.clicked.connect(self._manual_refresh)
        header.addWidget(self.refresh_btn)
        self.export_btn = Button(self.tr('导出 CSV'), icon='export', parent=body)
        self.export_btn.clicked.connect(self._export_csv)
        header.addWidget(self.export_btn)
        layout.addLayout(header)

        self.kpi_row = QHBoxLayout()
        for key, label, tone in (
                ('total', self.tr('执行账号数'), 'accent'),
                ('success', self.tr('完整成功'), 'success'),
                ('stamina', self.tr('消耗体力合计'), 'warning'),
                ('step_runs', self.tr('子条目执行次数'), 'accent')):
            card = self._kpi_card(body, label, 0, '', tone)
            card.setProperty('kpi_key', key)
            self.kpi_row.addWidget(card)
        layout.addLayout(self.kpi_row)

        toolbar = QHBoxLayout()
        toolbar.addWidget(Label(self.tr('执行明细'), 'strong', body))
        self.row_count_label = Label('', 'secondary', body)
        toolbar.addWidget(self.row_count_label)
        toolbar.addStretch(1)
        self.search = QLineEdit(body)
        self.search.setPlaceholderText(self.tr('搜索账号…'))
        self.search.setMinimumWidth(220)
        self.search.textChanged.connect(lambda: self._refresh())
        toolbar.addWidget(self.search, 1)
        self.server_filter = QComboBox(body)
        self.server_filter.setMinimumWidth(110)
        self.server_filter.addItems([
            self.tr('全部区服'), self.tr('国服'), self.tr('国际服')])
        self.server_filter.currentIndexChanged.connect(lambda: self._refresh())
        toolbar.addWidget(self.server_filter)
        self.status_filter = QComboBox(body)
        self.status_filter.setMinimumWidth(110)
        self.status_filter.addItems([
            self.tr('全部状态'), self.tr('成功'), self.tr('失败'), self.tr('部分完成')])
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
        layout.addWidget(Label(
            self.tr('数据统计截止到所选游戏日 23:59 · 点击任意行展开子条目级明细（次数 / 体力 / 奖励）'),
            'caption', body))

        self.add_widget(body)
        self.timer.timeout.connect(self._refresh)
        self._refresh()

    # --------------------------------------------------------------- refresh
    def _rows(self):
        rows = []
        query = (self.search.text() if self.search else '').strip().lower()
        server_index = self.server_filter.currentIndex() if self.server_filter else 0
        server = (self.server_filter.itemText(server_index)
                  if self.server_filter and server_index else '')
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
            store = DailyReportStore(self.executor.config_folder)
            self._dates = store.available_dates()
            if self._date_idx >= len(self._dates):
                self._date_idx = 0
            day = self._dates[self._date_idx] if self._dates else None
            self._report = store.load_date(day) if day else empty_report()
        except Exception:
            self._dates = []
            self._report = empty_report()
        self._render_date_bar()
        rows = self._rows()
        if self.row_count_label is not None:
            self.row_count_label.setText(
                self.tr('共 {n} 个账号').format(n=len(rows)))
        self._render_kpis(rows)
        self._render_table(rows)

    def _manual_refresh(self):
        self._expanded.clear()
        self._refresh()

    def _render_date_bar(self):
        if self.date_label is None:
            return
        day = self._dates[self._date_idx] if self._dates else ''
        self.date_label.setText(day or self.tr('暂无数据'))
        if self.latest_badge is not None:
            self.latest_badge.setVisible(self._date_idx == 0 and bool(self._dates))
        if self.prev_date_btn is not None:
            self.prev_date_btn.setEnabled(self._date_idx < len(self._dates) - 1)
        if self.next_date_btn is not None:
            self.next_date_btn.setEnabled(self._date_idx > 0)

    def _date_prev(self):
        if self._date_idx < len(self._dates) - 1:
            self._date_idx += 1
            self._expanded.clear()
            self._refresh()

    def _date_next(self):
        if self._date_idx > 0:
            self._date_idx -= 1
            self._expanded.clear()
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
                        step_runs += step_run_count(step)
        values = {'total': total, 'success': success,
                  'stamina': stamina, 'step_runs': step_runs}
        units = {
            'total': self.tr('个'), 'success': f'/ {total}',
            'stamina': self.tr('点'), 'step_runs': self.tr('次'),
        }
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
                value_label.setText(
                    f'{values.get(key, 0)}<span style="font-size:12px;'
                    f'font-weight:500;"> {units.get(key, "")}</span>')
            if foot_label is not None:
                foot_label.setText(foots.get(key, ''))

    def _render_table(self, rows):
        dark = _dark(self.table)
        # Collapse expanded keys that are no longer visible.
        visible_keys = {str(r.get('account', '')) for r in rows}
        self._expanded &= visible_keys
        # Spans from previously expanded rows survive a row-count change. If a
        # detail row is collapsed, its 8-column span can land on the next
        # normal row and make that row's widgets paint across the table, which
        # is what caused the expanded/collapsed rows to overlap.
        self.table.clearSpans()
        total_rows = sum(1 + (1 if str(r.get('account', '')) in self._expanded else 0)
                         for r in rows)
        self.table.setRowCount(total_rows)
        target = 0
        for ordinal, row in enumerate(rows, 1):
            key = str(row.get('account', ''))
            # resizeRowToContents() under-measures nested tag grids, so the
            # group title painted over the detail row. Use the same data that
            # builds the widgets to derive a deterministic row height.
            self.table.setRowHeight(target, self._fill_row(target, row, dark, ordinal))
            target += 1
            if key in self._expanded:
                detail = self._fill_detail(target, row, dark)
                self.table.setRowHeight(target, self._detail_height(detail))
                target += 1

    @staticmethod
    def _detail_height(scroll):
        """Bound the expanded row so its content can never overlap neighbours."""
        try:
            hint = scroll.sizeHint().height()
        except Exception:
            hint = DETAIL_MAX_HEIGHT
        return max(DETAIL_MIN_HEIGHT, min(DETAIL_MAX_HEIGHT, hint + 12))

    def _fill_row(self, index, row, dark, ordinal=1):
        status_key = str(row.get('status', ''))
        values = [
            f'{ordinal:02d}  {str(row.get("account", "") or "—")}',
            str(row.get('server', '') or '—'),
            f'● {STATUS_LABELS.get(status_key, status_key or "—")}',
            '', '', '',
            _finish_time(row.get('finished_at')),
            self.tr('详情') if str(row.get('account', '')) not in self._expanded else self.tr('收起'),
        ]
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            if column == 1:
                item.setForeground(QBrush(QColor(
                    '#8DBCFF' if value == '国服' else '#C8A8F5')))
            if column == 2:
                item.setForeground(QBrush(QColor(
                    _status_color(str(row.get('status', '')), dark))))
            if column == 0 and row.get('status') == 'failed':
                item.setForeground(QBrush(QColor(_status_color('failed', dark))))
            self.table.setItem(index, column, item)

        groups = row.get('groups') or []
        task_cell = QWidget(self.table)
        task_layout = QVBoxLayout(task_cell)
        task_layout.setContentsMargins(2, 2, 2, 2)
        task_layout.setSpacing(4)
        task_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        stamina_total = 0
        task_height = 8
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
            step_tags = []
            for step in (group.get('steps') or []):
                if not isinstance(step, dict):
                    continue
                stamina_total += int(step.get('stamina') or 0)
                runs = step_run_count(step)
                if runs <= 0:
                    continue
                text = f"{step.get('name', '')}×{runs}"
                step_tags.append((text, TYPE_COLORS.get(
                    str(step.get('name', '')), '#8DBCFF')))
            group_layout.addWidget(_tag_grid(
                group_widget, step_tags, dark, columns=3, limit=9))
            task_layout.addWidget(group_widget)
            shown = min(len(step_tags), 9) + (1 if len(step_tags) > 9 else 0)
            tag_rows = (shown + 2) // 3 if shown else 0
            task_height += 19 + tag_rows * 26 + 6
        if not groups:
            empty_label = Label(self.tr('未执行'), 'secondary')
            task_layout.addWidget(empty_label)
            task_height += 20
        task_height += max(0, len(groups) - 1) * 4
        task_layout.addStretch(1)
        task_cell.setMinimumHeight(int(task_height))
        self.table.setCellWidget(index, 3, task_cell)

        stamina_cell = QWidget(self.table)
        stamina_layout = QVBoxLayout(stamina_cell)
        stamina_layout.setContentsMargins(2, 3, 2, 3)
        stamina_layout.setSpacing(3)
        number_row = QHBoxLayout()
        number_row.setContentsMargins(0, 0, 0, 0)
        stamina_color = _pill_text_color('#4FC1CF', dark)
        number = Label(str(stamina_total), 'strong', stamina_cell)
        number.setStyleSheet(
            f'color: {stamina_color}; font-size: 15px; font-weight: 650;')
        number_row.addWidget(number)
        number_row.addWidget(Label(self.tr('点'), 'caption', stamina_cell))
        number_row.addStretch(1)
        stamina_layout.addLayout(number_row)
        progress = QProgressBar(stamina_cell)
        progress.setRange(0, STAMINA_DAY_CAP)
        progress.setValue(min(STAMINA_DAY_CAP, stamina_total))
        progress.setTextVisible(False)
        progress.setFixedHeight(4)
        # Keep the bar inside the narrow stamina column; without this Qt lets
        # the expanding QProgressBar stretch across neighbouring cells.
        progress.setFixedWidth(84)
        progress.setStyleSheet(
            'QProgressBar { border: 0; border-radius: 2px; '
            'background-color: rgba(127, 127, 127, 70); }'
            f'QProgressBar::chunk {{ background-color: {stamina_color}; '
            'border-radius: 2px; }')
        stamina_layout.addWidget(progress)
        self.table.setCellWidget(index, 4, stamina_cell)

        reward_widget = QWidget(self.table)
        reward_layout = QHBoxLayout(reward_widget)
        reward_layout.setContentsMargins(2, 2, 2, 2)
        aggregated = _aggregate_rewards(groups)
        reward_tags = [(f'{name}×{qty}', REWARD_COLORS.get(name, '#8DD6A1'))
                       for name, qty in aggregated]
        if reward_tags:
            reward_layout.addWidget(_tag_grid(
                reward_widget, reward_tags, dark, columns=2, limit=8), 1)
        else:
            reward_layout.addWidget(Label('—', 'secondary'))
        shown_rewards = min(len(reward_tags), 8) + (1 if len(reward_tags) > 8 else 0)
        reward_height = max(24, ((shown_rewards + 1) // 2) * 26 + 6)
        reward_widget.setMinimumHeight(reward_height)
        self.table.setCellWidget(index, 5, reward_widget)
        return int(max(64, task_height, reward_height, 40) + 10)

    def _fill_detail(self, index, row, dark):
        # The detail content is placed in a non-resizable scroll widget. With
        # the old bare panel Qt shrank it to the measured row height and the
        # nested layouts painted over each other (see screenshot 2026-11-30).
        panel = QWidget()
        panel.setObjectName('DailyReportDetailContent')
        panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        panel.setStyleSheet('background: transparent;')
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(14, 8, 14, 8)
        outer.setSpacing(6)
        grid = QHBoxLayout()
        grid.setSpacing(24)

        left = QVBoxLayout()
        left.setSpacing(4)
        groups = row.get('groups') or []
        left.addWidget(Label(self.tr('执行明细（子条目级）'), 'strong'))
        if not groups:
            left.addWidget(Label(self.tr('当日未执行任何任务'), 'secondary'))
        for group in groups:
            if not isinstance(group, dict):
                continue
            title = QLabel(str(group.get('name', ''))
                           + (f"（{self.tr('计划')}：{row.get('plan', '')}）"
                              if row.get('plan') and group.get('kind') == 'routine' else ''))
            title.setWordWrap(True)
            title.setStyleSheet('font-weight: 600; font-size: 12px;')
            left.addWidget(title)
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
                        + f"  ×{step_run_count(step)}    {cost}    {step.get('time', '')}")
                line = Label(text, 'body', word_wrap=True)
                line.setStyleSheet('font-size: 11px; padding-left: 10px;')
                left.addWidget(line)
                rewards = step.get('reward') or []
                if rewards:
                    tags = [(str(name), REWARD_COLORS.get(str(name), '#8DD6A1'))
                            for name in rewards]
                    holder = QWidget(panel)
                    indent = QHBoxLayout(holder)
                    indent.setContentsMargins(22, 0, 0, 0)
                    indent.addWidget(_tag_grid(
                        holder, tags, dark, columns=3, limit=9), 1)
                    left.addWidget(holder)

        right = QVBoxLayout()
        right.setSpacing(2)
        right.addWidget(Label(self.tr('当日汇总'), 'strong'))
        steps = [step for group in groups if isinstance(group, dict)
                 for step in (group.get('steps') or []) if isinstance(step, dict)]
        stamina_total = sum(int(step.get('stamina') or 0) for step in steps)
        run_count = sum(step_run_count(step) for step in steps)
        status = str(row.get('status', ''))
        summary = (
            (self.tr('状态'), STATUS_LABELS.get(status, status or '—')),
            (self.tr('任务组'), self.tr('{n} 个').format(n=len(groups))),
            (self.tr('子条目执行'), self.tr('{n} 次').format(n=run_count)),
            (self.tr('消耗体力'), self.tr('{n} 点').format(n=stamina_total)),
            (self.tr('完成时间'), _finish_time(row.get('finished_at'))),
        )
        for key, value in summary:
            line = QHBoxLayout()
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(Label(key, 'secondary'))
            line.addStretch(1)
            line.addWidget(Label(str(value), 'strong'))
            right.addLayout(line)
        right.addWidget(Label(self.tr('奖励汇总'), 'strong'))
        aggregated = _aggregate_rewards(groups)
        reward_tags = [(f'{name}×{qty}', REWARD_COLORS.get(name, '#8DD6A1'))
                       for name, qty in aggregated]
        if reward_tags:
            right.addWidget(_tag_grid(
                panel, reward_tags, dark, columns=2, limit=6))
        else:
            right.addWidget(Label(self.tr('无'), 'secondary'))
        right.addStretch(1)

        grid.addLayout(left, 3)
        grid.addLayout(right, 1)
        outer.addLayout(grid)
        # Give the content a real width before asking Qt for its height; an
        # unconstrained panel reports a single-line height and gets squashed.
        panel.setFixedWidth(max(640, self.table.viewport().width() - 12))
        panel.adjustSize()

        scroll = QScrollArea(self.table)
        scroll.setObjectName('DailyReportDetailScroll')
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(False)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setStyleSheet(
            'QScrollArea { border: 0; background: transparent; }')
        scroll.setWidget(panel)
        self.table.setSpan(index, 0, 1, 8)
        self.table.setCellWidget(index, 0, scroll)
        return scroll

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
                    '游戏日', '账号', '区服', '状态', '任务组', '子条目',
                    '次数', '体力', '奖励', '时间', '完成时间'])
                day = self._dates[self._date_idx] if self._dates else ''
                for row in self._rows():
                    for group in (row.get('groups') or []):
                        if not isinstance(group, dict):
                            continue
                        for step in (group.get('steps') or []):
                            if not isinstance(step, dict):
                                continue
                            writer.writerow([
                                day, row.get('account', ''), row.get('server', ''),
                                STATUS_LABELS.get(str(row.get('status', '')),
                                                  str(row.get('status', ''))),
                                group.get('name', ''), step.get('name', ''),
                                step_run_count(step), step.get('stamina', 0),
                                ' / '.join(str(x) for x in (step.get('reward') or [])),
                                step.get('time', ''), row.get('finished_at', '')])
        except Exception:
            pass
