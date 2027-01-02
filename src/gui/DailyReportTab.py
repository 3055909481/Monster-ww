"""Multi-account daily execution report & launcher-style status dashboard.

Displays one responsive card per account: account ID / server, in-game
nickname & feature code (UID), real-time Waveplates & full-recovery
countdown (estimated locally at 1/6 min from automation snapshots or synced
via an optional KuroBBS token), daily activity claim state, weekly boss
remaining claims (x/3), weekly garden reward status, today's dungeon farming
records, and an independent expandable detail / 30-day history drawer.

Read-only with respect to game automation: never starts or stops tasks.
"""

import csv
import re
import threading
from datetime import datetime

from PySide6.QtCore import QCoreApplication, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSpacerItem,
    QVBoxLayout, QWidget,
)

from Mon.ui.qt.kit.buttons import Button
from Mon.ui.qt.kit.cards import Card
from Mon.ui.qt.kit.dialogs import Dialog
from Mon.ui.qt.kit.feedback import show_toast
from Mon.ui.qt.kit.labels import Label
from Mon.ui.qt.kit.layout import FlowLayout
from Mon.ui.qt.kit.theme import theme
from Mon.ui.qt.widget.CustomTab import CustomTab

from src.daily_report import DailyReportStore, mask_account, step_run_count
from src.task.account.AccountProfileStore import (
    AccountProfileStore, build_account_cards_data, delete_account_card, fetch_kuro_widget,
)
from src.task.account.FeatureCodeStore import FeatureCodeStore
from src.task.account.MultiAccountConfigStore import import_launcher_accounts

STATUS_LABELS = {
    'success': '完整成功',
    'failed': '失败',
    'banned': '已封禁',
    'partial': '部分完成',
    'idle': '今日未执行',
}

STATUS_COLORS_DARK = {
    'success': '#97C459',
    'failed': '#F09595',
    'banned': '#FF6B6B',
    'partial': '#E3B341',
    'idle': '#9CA3AF',
}
STATUS_COLORS_LIGHT = {
    'success': '#3B8A0B',
    'failed': '#C42B1C',
    'banned': '#B42318',
    'partial': '#9A6A00',
    'idle': '#6B7280',
}

TYPE_COLORS = {
    '凝素领域': '#E8C477', '模拟领域': '#8DBCFF', '无音清剿': '#79D3DF',
    '讨伐强敌': '#F0969A', '战歌重奏': '#C8A8F5', '梦魇巢穴': '#8DD6A1',
    '刷4C声骸': '#8DD6A1',
    '领取活跃度奖励 / 邮件': '#E2C07F', '使用兑换码': '#E2C07F', '培养目标自动补齐': '#8DD6A1',
    '拉海洛方块': '#C8A8F5', '梦幻游园': '#C8A8F5',
}

REWARD_COLORS = {
    '贝币': '#E2C07F', '星声': '#E2C07F', '活动币': '#E2C07F',
    '声骸': '#8DD6A1', '调谐器': '#8DD6A1', '武器素材': '#8DD6A1',
    '技能素材': '#8DD6A1', '技能材料': '#8DD6A1', '电台经验': '#79D3DF',
}

REWARD_QTY_RE = re.compile(r'^(.*?)\s*[×x]\s*(\d+)$')
STAMINA_DAY_CAP = 240
DETAIL_MIN_HEIGHT = 190
DETAIL_MAX_HEIGHT = 430


def _dark(widget=None):
    try:
        return theme.is_dark()
    except Exception:
        try:
            return widget.palette().color(QPalette.ColorRole.Window).lightness() < 128
        except Exception:
            return True


def _tone(name='text'):
    fallback = {
        'text': '#EDEDF2', 'text_secondary': '#A6A6B3', 'accent': '#7C5CFF',
        'success': '#4ADE80', 'warning': '#F5B83D', 'danger': '#F09595',
    }
    try:
        return theme.color(name).name()
    except Exception:
        return fallback.get(name, '#EDEDF2')


def _status_color(status, dark):
    table = STATUS_COLORS_DARK if dark else STATUS_COLORS_LIGHT
    return table.get(status, '#9A9A94')


def _finish_time(value):
    text = str(value or '')
    if not text:
        return '—'
    try:
        return datetime.fromisoformat(text).strftime('%H:%M')
    except Exception:
        tail = text.split('T')[-1][:5]
        return tail or '—'


def _pill_text_color(color, dark):
    if dark:
        return color
    c = QColor(color)
    return QColor(max(0, int(c.red() * 0.62)),
                  max(0, int(c.green() * 0.62)),
                  max(0, int(c.blue() * 0.62))).name()


def _dispose_widget(widget):
    if widget is None:
        return
    widget.hide()
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    QCoreApplication.removePostedEvents(widget, 0)
    widget.setParent(None)
    widget.deleteLater()


def _pill(text, color, dark, parent=None):
    c = QColor(color)
    label = Label(str(text), 'body', parent)
    label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    label.setStyleSheet(
        'QLabel { background-color: rgba(%d, %d, %d, %d); color: %s; '
        'border-radius: 4px; padding: 2px 7px; font-size: 11px; }'
        % (c.red(), c.green(), c.blue(), 46 if dark else 60,
           _pill_text_color(color, dark)))
    return label


def _tag_grid(parent, tags, dark, columns=3, limit=9):
    tags = list(tags)
    holder = QWidget(parent)
    holder.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    flow = FlowLayout(holder, spacing=5)
    flow.setContentsMargins(0, 2, 0, 2)
    shown = tags[:limit]
    for text, color in shown:
        flow.addWidget(_pill(text, color, dark, parent=holder))
    extra = len(tags) - len(shown)
    if extra > 0:
        flow.addWidget(Label('+%d' % extra, 'caption', holder))
    return holder


def _aggregate_rewards(groups):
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


class _WidgetSyncSignals(QObject):
    finished = Signal(str, object, str)


class DailyReportTab(CustomTab):
    icon = 'calendar'
    nav_section = 'automation'

    def __init__(self):
        self._executor = None
        self._dashboard = {'date': '', 'dates': [], 'cards': []}
        self._selected_account = None
        self._detail_mode = 'detail'  # 'detail' or 'history'
        self._dates = []
        self._date_idx = 0
        self._syncing = set()
        self.cards_scroll = None
        self.cards_host = None
        self.cards_grid = None
        self.detail_scroll = None
        self.row_count_label = None
        self.date_label = None
        self.latest_badge = None
        self.prev_date_btn = None
        self.next_date_btn = None
        self.import_btn = None
        self.sync_all_btn = None
        super().__init__()
        self.setObjectName('DailyReportTab')
        self.tr_name = self.tr('每日执行统计')
        self.timer = QTimer(self)
        self.timer.setInterval(5000)
        self._sync_signals = _WidgetSyncSignals(self)
        self._sync_signals.finished.connect(self._on_kuro_sync_finished)

    @property
    def name(self):
        return self.tr_name

    @property
    def executor(self):
        return self._executor

    @executor.setter
    def executor(self, value):
        self._executor = value
        if self.cards_scroll is None and value is not None:
            self._build()
        elif self.cards_scroll is not None:
            self._refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.timer.stop()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width() and self.cards_grid is not None:
            viewport_w = self.cards_scroll.viewport().width() if self.cards_scroll else 1000
            columns = 2 if viewport_w >= 860 else 1
            if columns != getattr(self, '_last_columns', None):
                self._render_cards(self._filtered_cards())

    # ------------------------------------------------------------------ build
    def _kpi_card(self, parent, label, value, foot, tone):
        card = Card(parent, look='inset')
        card.setObjectName('kpi_card')
        color = _tone(tone)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 10, 14, 10)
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
        val.setStyleSheet(f'color: {color}; font-size: 22px; font-weight: 700;')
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
            self.tr('卡片总览各账号实时体力（按 6 分钟/点推算，支持库街区 Token 在线刷新）、周常余量与副本刷取流水'),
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
        accent = QColor(_tone('accent'))
        self.latest_badge.setStyleSheet(
            'background-color: rgba(%d, %d, %d, 34); color: %s; '
            'border-radius: 5px; padding: 0px 5px; '
            'font-size: 9px; font-weight: 600;'
            % (accent.red(), accent.green(), accent.blue(), _tone('text_secondary')))
        date_box.addWidget(self.latest_badge)
        datebar.addLayout(date_box)
        self.next_date_btn = QPushButton('›', body)
        self.next_date_btn.setFixedWidth(30)
        self.next_date_btn.setToolTip(self.tr('后一天'))
        self.next_date_btn.clicked.connect(self._date_next)
        datebar.addWidget(self.next_date_btn)
        header.addLayout(datebar)

        self.import_btn = Button(self.tr('导入账号'), icon='plus', parent=body)
        self.import_btn.setToolTip(self.tr('从本地鸣潮启动器缓存导入已登录账号名与区服（只读脱敏）'))
        self.import_btn.clicked.connect(self._import_launcher_accounts)
        header.addWidget(self.import_btn)

        self.sync_all_btn = Button(self.tr('同步看板'), icon='bolt', parent=body)
        self.sync_all_btn.setToolTip(self.tr('为已绑定库街区 Token 的账号联网拉取启动器级实时体力与活跃度'))
        self.sync_all_btn.clicked.connect(self._sync_all_kuro)
        header.addWidget(self.sync_all_btn)

        self.refresh_btn = Button(self.tr('刷新'), icon='refresh', parent=body)
        self.refresh_btn.clicked.connect(self._manual_refresh)
        header.addWidget(self.refresh_btn)

        self.export_btn = Button(self.tr('导出 CSV'), icon='export', parent=body)
        self.export_btn.clicked.connect(self._export_csv)
        header.addWidget(self.export_btn)
        layout.addLayout(header)

        self.kpi_row = QHBoxLayout()
        for key, label, tone in (
                ('total', self.tr('账号总览'), 'accent'),
                ('success', self.tr('今日完整成功'), 'success'),
                ('stamina', self.tr('消耗体力合计'), 'warning'),
                ('pending', self.tr('待清日常 / 周常'), 'accent')):
            card = self._kpi_card(body, label, 0, '', tone)
            card.setProperty('kpi_key', key)
            self.kpi_row.addWidget(card)
        layout.addLayout(self.kpi_row)

        toolbar = QHBoxLayout()
        toolbar.addWidget(Label(self.tr('账号状态卡片'), 'strong', body))
        self.row_count_label = Label('', 'secondary', body)
        toolbar.addWidget(self.row_count_label)
        toolbar.addStretch(1)
        self.search = QLineEdit(body)
        self.search.setPlaceholderText(self.tr('搜索账号 / 昵称 / 特征码…'))
        self.search.setMinimumWidth(220)
        self.search.textChanged.connect(lambda *_: self._refresh())
        toolbar.addWidget(self.search, 1)
        self.server_filter = QComboBox(body)
        self.server_filter.setMinimumWidth(110)
        self.server_filter.addItems([
            self.tr('全部区服'), self.tr('国服'), self.tr('国际服')])
        self.server_filter.currentIndexChanged.connect(lambda *_: self._refresh())
        toolbar.addWidget(self.server_filter)
        self.status_filter = QComboBox(body)
        self.status_filter.setMinimumWidth(120)
        self.status_filter.addItems([
            self.tr('全部状态'), self.tr('成功'), self.tr('失败'),
            self.tr('部分完成'), self.tr('未执行')])
        self.status_filter.currentIndexChanged.connect(lambda *_: self._refresh())
        toolbar.addWidget(self.status_filter)
        layout.addLayout(toolbar)

        self.cards_scroll = QScrollArea(body)
        self.cards_scroll.setObjectName('DailyReportCardsScroll')
        self.cards_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.cards_scroll.setWidgetResizable(True)
        self.cards_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.cards_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.cards_scroll.setStyleSheet('QScrollArea { border: 0; background: transparent; }')
        self.cards_host = QWidget(self.cards_scroll)
        self.cards_host.setObjectName('scrollContents')
        self.cards_grid = QGridLayout(self.cards_host)
        self.cards_grid.setContentsMargins(0, 2, 4, 6)
        self.cards_grid.setSpacing(12)
        self.cards_scroll.setWidget(self.cards_host)
        layout.addWidget(self.cards_scroll, 2)

        # 独立详情与历史记录面板：位于卡片网格下方，按账号展开，不挤占任何卡片高度。
        self.detail_scroll = QScrollArea(body)
        self.detail_scroll.setObjectName('DailyReportDetailScroll')
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.detail_scroll.setStyleSheet('QScrollArea { border: 0; background: transparent; }')
        self.detail_scroll.setVisible(False)
        layout.addWidget(self.detail_scroll, 1)

        layout.addWidget(Label(
            self.tr('点击卡片「详情」查看当日执行流水 · 「历史」查看 30 天记录 · 「看板」配置库街区 Token 在线刷新（仅国服）'),
            'caption', body))

        self.add_widget(body)
        self.timer.timeout.connect(self._refresh)
        self._refresh()

    # --------------------------------------------------------------- filter & load
    def _filtered_cards(self):
        cards = []
        query = (self.search.text() if self.search else '').strip().lower()
        server_index = self.server_filter.currentIndex() if self.server_filter else 0
        server = (self.server_filter.itemText(server_index)
                  if self.server_filter and server_index else '')
        status_idx = self.status_filter.currentIndex() if self.status_filter else 0
        status_key = {1: 'success', 2: 'failed', 3: 'partial', 4: 'idle'}.get(status_idx)

        for card in self._dashboard.get('cards') or []:
            haystack = ' '.join([
                str(card.get('account', '')),
                str(card.get('account_key', '')),
                str(card.get('nickname', '')),
                str(card.get('feature_code', '')),
            ]).lower()
            if query and query not in haystack:
                continue
            if server and server != str(card.get('server', '')):
                continue
            if status_key and str(card.get('status', '')) != status_key:
                continue
            cards.append(card)
        return cards

    def _refresh(self):
        if self.cards_scroll is None or self.executor is None:
            return
        try:
            store = DailyReportStore(self.executor.config_folder)
            self._dates = store.available_dates()
            if self._date_idx >= len(self._dates):
                self._date_idx = 0
            day = self._dates[self._date_idx] if self._dates else None
            self._dashboard = build_account_cards_data(self.executor.config_folder, day=day)
        except Exception:
            self._dates = []
            self._dashboard = {'date': '', 'dates': [], 'cards': []}
        self._render_date_bar()
        cards = self._filtered_cards()
        if self.row_count_label is not None:
            executed = sum(1 for c in cards if c.get('has_execution'))
            self.row_count_label.setText(
                self.tr('共 {n} 个账号 · 本日已执行 {e}').format(n=len(cards), e=executed))
        self._render_kpis(cards)
        self._render_cards(cards)
        self._render_detail(cards)

    def _manual_refresh(self):
        self._refresh()
        show_toast(self, self.tr('已刷新账号卡片与实时体力推算'), tone='success')

    def _render_date_bar(self):
        if self.date_label is None:
            return
        day = self._dates[self._date_idx] if self._dates else self._dashboard.get('date', '')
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
            self._refresh()

    def _date_next(self):
        if self._date_idx > 0:
            self._date_idx -= 1
            self._refresh()

    def _jump_to_date(self, day):
        if day in self._dates:
            self._date_idx = self._dates.index(day)
            self._detail_mode = 'detail'
            self._refresh()

    def _render_kpis(self, cards):
        total = len(cards)
        executed = sum(1 for c in cards if c.get('has_execution'))
        success = sum(1 for c in cards if c.get('status') == 'success')
        failed = sum(1 for c in cards if c.get('status') == 'failed')
        idle = sum(1 for c in cards if not c.get('has_execution'))
        stamina = sum(int(c.get('today_stamina') or 0) for c in cards)
        runs = sum(int(c.get('today_runs') or 0) for c in cards)
        unclaimed_daily = sum(1 for c in cards if not c.get('daily_claimed'))
        unclaimed_weekly = sum(
            1 for c in cards
            if not c.get('weekly_garden_done') or int(c.get('weekly_boss_remaining') or 0) > 0
        )

        values = {
            'total': total,
            'success': success,
            'stamina': stamina,
            'pending': unclaimed_daily,
        }
        units = {
            'total': self.tr('个'),
            'success': f'/ {executed}',
            'stamina': self.tr('点'),
            'pending': self.tr('待领活跃'),
        }
        foots = {
            'total': self.tr('已执行 {e} · 未执行 {i}').format(e=executed, i=idle),
            'success': self.tr('失败 {f} · 子条目共 {r} 次').format(f=failed, r=runs),
            'stamina': self.tr('平均每活跃号 {avg} 点').format(
                avg=int(stamina // max(1, executed))) if executed else self.tr('当日暂无消耗'),
            'pending': self.tr('本周周常未清账号 {w} 个').format(w=unclaimed_weekly),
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

    # --------------------------------------------------------------- cards grid
    def _clear_grid(self):
        row_count = self.cards_grid.rowCount()
        while self.cards_grid.count():
            item = self.cards_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                _dispose_widget(widget)
        for row in range(row_count):
            self.cards_grid.setRowStretch(row, 0)
        for col in range(self.cards_grid.columnCount()):
            self.cards_grid.setColumnStretch(col, 0)

    def _render_cards(self, cards):
        if self.cards_host is not None:
            self.cards_host.setUpdatesEnabled(False)
        try:
            self._clear_grid()
            dark = _dark(self.cards_scroll)
            if not cards:
                empty = Card(self.cards_host, look='inset')
                lay = QVBoxLayout(empty)
                lay.setContentsMargins(20, 28, 20, 28)
                lay.addWidget(Label(self.tr('暂无符合条件的账号数据'), 'strong', empty))
                lay.addWidget(Label(
                    self.tr('可在「多账号配置」添加账号，或直接运行日常一条龙 / 自定义任务流后在此查看卡片。'),
                    'secondary', empty))
                self.cards_grid.addWidget(empty, 0, 0)
                return

            viewport_w = self.cards_scroll.viewport().width() if self.cards_scroll else 1000
            columns = 2 if viewport_w >= 860 else 1
            self._last_columns = columns
            for idx, card_data in enumerate(cards):
                widget = self._build_account_card(card_data, dark)
                self.cards_grid.addWidget(widget, idx // columns, idx % columns)
            for col in range(columns):
                self.cards_grid.setColumnStretch(col, 1)
            row_count = (len(cards) + columns - 1) // columns
            self.cards_grid.addItem(
                QSpacerItem(0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding),
                row_count, 0,
            )
            self.cards_grid.setRowStretch(row_count, 1)
        finally:
            if self.cards_host is not None:
                self.cards_host.setUpdatesEnabled(True)

    def _build_account_card(self, card_data, dark):
        key = card_data['account_key']
        is_selected = (self._selected_account == key)
        card = Card(self.cards_host, look='elevated' if not is_selected else 'inset')
        if is_selected:
            accent = _tone('accent')
            card.setStyleSheet(
                f'Card {{ border: 1px solid {accent}; border-radius: 10px; }}')

        outer = QVBoxLayout(card)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(10)

        # --- 1. Identity header ------------------------------------------------
        top = QHBoxLayout()
        top.setSpacing(8)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)

        name_line = QHBoxLayout()
        name_line.setSpacing(6)
        acct_label = Label(card_data['account'] or '—', 'strong', card)
        acct_label.setStyleSheet('font-size: 14px; font-weight: 700;')
        name_line.addWidget(acct_label)
        server = card_data.get('server') or '未设区服'
        name_line.addWidget(
            _pill(server, '#8DBCFF' if server == '国服' else '#C8A8F5', dark, parent=card),
            0, Qt.AlignmentFlag.AlignVCenter)
        status_key = card_data.get('status') or 'idle'
        status_pill = _pill(
            f'● {STATUS_LABELS.get(status_key, status_key)}',
            _status_color(status_key, dark), dark, parent=card)
        name_line.addWidget(status_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        if card_data.get('has_kuro_token'):
            name_line.addWidget(
                _pill(self.tr('库街区'), '#79D3DF', dark, parent=card),
                0, Qt.AlignmentFlag.AlignVCenter)
        if card_data.get('cloud_session_expired'):
            name_line.addWidget(
                _pill(self.tr('云鸣潮：已过期'), '#EF4444', dark, parent=card),
                0, Qt.AlignmentFlag.AlignVCenter)
        elif card_data.get('has_cloud_session'):
            name_line.addWidget(
                _pill(self.tr('云鸣潮'), '#A78BFA', dark, parent=card),
                0, Qt.AlignmentFlag.AlignVCenter)
        name_line.addStretch(1)
        title_box.addLayout(name_line)

        nick = card_data.get('nickname') or self.tr('昵称未采集')
        lvl = card_data.get('union_level')
        lvl_part = f' · Lv.{lvl}' if lvl else ''
        code = card_data.get('feature_code') or self.tr('未识别')
        sub_row = QHBoxLayout()
        sub_row.setSpacing(6)
        sub_row.addWidget(Label(
            f"{self.tr('昵称')}：{nick}{lvl_part}   ·   {self.tr('特征码')}：{code}",
            'secondary', card))
        if card_data.get('feature_code'):
            copy_btn = Button(self.tr('复制'), variant='subtle', size='small', parent=card)
            copy_btn.clicked.connect(lambda _=False, c=code: self._copy_feature_code(c))
            sub_row.addWidget(copy_btn)
        sub_row.addStretch(1)
        title_box.addLayout(sub_row)
        top.addLayout(title_box, 1)

        sync_btn = Button(
            self.tr('同步中…') if key in self._syncing else self.tr('刷新'),
            icon='refresh', variant='subtle', size='small', parent=card)
        sync_btn.setEnabled(key not in self._syncing)
        sync_btn.clicked.connect(lambda _=False, k=key: self._refresh_single_account(k))
        top.addWidget(sync_btn, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(top)

        if card_data.get('ban'):
            ban = card_data['ban']
            ban_card = Card(card, look='inset')
            ban_color = _status_color('banned', dark)
            ban_bg = 'rgba(220, 38, 38, 0.14)' if dark else 'rgba(220, 38, 38, 0.08)'
            ban_card.setStyleSheet(
                f'Card {{ background-color: {ban_bg}; border: 1px solid {ban_color}; border-radius: 6px; }}')
            ban_lay = QVBoxLayout(ban_card)
            ban_lay.setContentsMargins(10, 6, 10, 6)
            ban_lay.setSpacing(2)
            ban_title = Label(
                f"⚠ 账号封禁中（{ban.get('reason', '账号封禁')}） · 剩余 {ban.get('remaining_text', '未知')}",
                'strong', ban_card)
            ban_title.setStyleSheet(f'color: {ban_color}; font-size: 12px;')
            ban_lay.addWidget(ban_title)
            ban_lay.addWidget(Label(
                f"封禁时间：{ban.get('banned_at_text', '—')}   ·   预计解封：{ban.get('unban_text', '未知')}",
                'caption', ban_card))
            outer.addWidget(ban_card)

        # --- 2. Launcher-like stamina & backup block ---------------------------
        tele = Card(card, look='inset')
        tele_lay = QHBoxLayout(tele)
        tele_lay.setContentsMargins(12, 8, 12, 8)
        tele_lay.setSpacing(14)

        stam = card_data['stamina']
        stam_col = QVBoxLayout()
        stam_col.setSpacing(3)
        stamina_color = _pill_text_color('#4FC1CF', dark)
        stam_top = QHBoxLayout()
        stam_top.setSpacing(6)
        stam_top.addWidget(Label(self.tr('实时剩余体力'), 'caption', tele))
        cur_txt = f"{stam['current']}/{stam['max']}" if stam['has_data'] else f"—/{STAMINA_DAY_CAP}"
        val_lbl = Label(cur_txt, 'strong', tele)
        val_lbl.setStyleSheet(f'color: {stamina_color}; font-size: 16px; font-weight: 700;')
        stam_top.addWidget(val_lbl)
        stam_top.addStretch(1)
        stam_col.addLayout(stam_top)

        bar = QProgressBar(tele)
        bar.setRange(0, STAMINA_DAY_CAP)
        bar.setValue(min(STAMINA_DAY_CAP, stam['current']) if stam['has_data'] else 0)
        bar.setTextVisible(False)
        bar.setFixedHeight(5)
        bar.setStyleSheet(
            'QProgressBar { border: 0; border-radius: 2px; '
            'background-color: rgba(127, 127, 127, 70); }'
            f'QProgressBar::chunk {{ background-color: {stamina_color}; border-radius: 2px; }}')
        stam_col.addWidget(bar)

        src_tag = ''
        if stam['has_data']:
            src_name = '库街区' if stam['source'] == 'kuro' else '推算'
            src_tag = f" · {stam['updated_text']} ({src_name})"
        stam_col.addWidget(Label(f"{stam['countdown_text']}{src_tag}", 'caption', tele))
        tele_lay.addLayout(stam_col, 3)

        right_col = QVBoxLayout()
        right_col.setSpacing(3)
        backup_txt = f"{stam['backup']}/{stam['backup_max']}" if stam['backup'] is not None else f"—/{stam['backup_max']}"
        right_col.addWidget(Label(f"{self.tr('备用结晶')}：{backup_txt}", 'secondary', tele))
        right_col.addWidget(Label(
            f"{self.tr('本日已耗')}：{card_data['today_stamina']} 点  ·  {card_data['today_runs']} 项",
            'secondary', tele))
        if card_data.get('battle_pass'):
            bp = card_data['battle_pass']
            right_col.addWidget(Label(
                f"{self.tr('先约电台')}：Lv.{bp.get('level', 0)} ({bp.get('exp', 0)}/{bp.get('max_exp', 12000)})",
                'caption', tele))
        tele_lay.addLayout(right_col, 2)
        outer.addWidget(tele)

        # --- 3. Daily & Weekly status badges -----------------------------------
        status_tags = []
        if card_data['daily_claimed']:
            act_txt = self.tr('活跃奖励：✓ 已领取')
            act_color = STATUS_COLORS_DARK['success']
        else:
            act_txt = self.tr('活跃奖励：○ 未领取')
            act_color = STATUS_COLORS_DARK['partial']
        if card_data['daily_points'] is not None:
            act_txt += f" ({card_data['daily_points']}/{card_data['daily_max']})"
        status_tags.append((act_txt, act_color))

        boss_rem = card_data['weekly_boss_remaining']
        boss_cap = card_data['weekly_boss_cap']
        status_tags.append((
            self.tr('战歌重奏：剩余 {r}/{c}').format(r=boss_rem, c=boss_cap),
            STATUS_COLORS_DARK['success'] if boss_rem == 0 else '#C8A8F5',
        ))
        status_tags.append((
            self.tr('周度游园：✓ 已获取') if card_data['weekly_garden_done'] else self.tr('周度游园：○ 待获取'),
            STATUS_COLORS_DARK['success'] if card_data['weekly_garden_done'] else '#E2C07F',
        ))
        if card_data.get('has_kuro_token') or card_data.get('kuro_checkin_done'):
            status_tags.append((
                self.tr('库街区签到：✓ 已签到') if card_data.get('kuro_checkin_done') else self.tr('库街区签到：○ 未签到'),
                STATUS_COLORS_DARK['success'] if card_data.get('kuro_checkin_done') else STATUS_COLORS_DARK['partial'],
            ))
        if card_data.get('has_cloud_session'):
            cloud_state = card_data.get('cloud_session_state') or (
                'expired' if card_data.get('cloud_session_expired') else 'saved'
            )
            if cloud_state == 'expired':
                status_tags.append((self.tr('云鸣潮 Cookie：✕ 已过期'), '#EF4444'))
            elif cloud_state == 'valid':
                status_tags.append((self.tr('云鸣潮 Cookie：✓ 有效'), STATUS_COLORS_DARK['success']))
            else:
                status_tags.append((self.tr('云鸣潮 Cookie：○ 已保存'), STATUS_COLORS_DARK['partial']))

            rem_min = card_data.get('cloud_remaining_minutes')
            if rem_min is not None:
                rem_text = str(card_data.get('cloud_remaining_text') or '').strip()
                if not rem_text:
                    from src.cloud_compat import format_cloud_remaining_time
                    rem_text = format_cloud_remaining_time(rem_min)
                if rem_min <= 0:
                    rem_color = '#EF4444'
                elif rem_min <= 30:
                    rem_color = STATUS_COLORS_DARK['partial']
                else:
                    rem_color = STATUS_COLORS_DARK['success']
                status_tags.append((self.tr('云鸣潮时长：{t}').format(t=rem_text), rem_color))
            else:
                status_tags.append((self.tr('云鸣潮时长：待检测'), '#94A3B8'))
        outer.addWidget(_tag_grid(card, status_tags, dark, columns=3, limit=6))

        # --- 4. Today's dungeon & task farming records -------------------------
        rec_box = QVBoxLayout()
        rec_box.setSpacing(3)
        rec_box.addWidget(Label(self.tr('当日副本与任务记录'), 'caption', card))
        step_tags = []
        for rec in card_data['dungeon_records']:
            runs = rec['count']
            if runs <= 0:
                continue
            label = f"{rec['name']}×{runs}"
            if rec['stamina'] > 0:
                label += f" ({rec['stamina']})"
            step_tags.append((label, TYPE_COLORS.get(rec['name'], '#8DBCFF')))
        if step_tags:
            rec_box.addWidget(_tag_grid(card, step_tags, dark, columns=3, limit=9))
            aggregated = _aggregate_rewards(card_data['groups'])
            if aggregated:
                rew_txt = ' · '.join(f'{n}×{q}' for n, q in aggregated[:5])
                if len(aggregated) > 5:
                    rew_txt += ' …'
                rec_box.addWidget(Label(f"{self.tr('收益汇总')}：{rew_txt}", 'caption', card))
        else:
            rec_box.addWidget(Label(self.tr('当日暂未执行任何副本或任务'), 'secondary', card))
        outer.addLayout(rec_box)

        outer.addStretch(1)

        # --- 5. Footer actions -------------------------------------------------
        foot = QHBoxLayout()
        foot.setSpacing(6)
        meta_txt = f"{self.tr('完成')} {_finish_time(card_data['finished_at'])}"
        if card_data.get('plan'):
            meta_txt += f" · {self.tr('计划')} {card_data['plan']}"
        foot.addWidget(Label(meta_txt, 'caption', card))
        foot.addStretch(1)

        detail_active = (self._selected_account == key and self._detail_mode == 'detail')
        hist_active = (self._selected_account == key and self._detail_mode == 'history')

        detail_btn = Button(
            self.tr('收起') if detail_active else self.tr('详情'),
            variant='subtle', size='small', parent=card)
        detail_btn.clicked.connect(lambda _=False, k=key: self._toggle_drawer(k, 'detail'))
        foot.addWidget(detail_btn)

        hist_btn = Button(
            self.tr('收起历史') if hist_active else self.tr('历史 ({n})').format(n=len(card_data['history'])),
            variant='subtle', size='small', parent=card)
        hist_btn.clicked.connect(lambda _=False, k=key: self._toggle_drawer(k, 'history'))
        foot.addWidget(hist_btn)

        cfg_btn = Button(self.tr('看板配置'), variant='subtle', size='small', parent=card)
        cfg_btn.clicked.connect(lambda _=False, d=card_data: self._open_profile_dialog(d))
        foot.addWidget(cfg_btn)

        del_btn = Button(self.tr('删除'), variant='subtle', size='small', parent=card)
        del_btn.clicked.connect(lambda _=False, d=card_data: self._delete_account_card(d))
        foot.addWidget(del_btn)

        outer.addLayout(foot)
        return card

    def _delete_account_card(self, card_data):
        key = str(card_data.get('account_key') or '').strip()
        if not key:
            return
        folder = self.executor.config_folder if self.executor is not None else 'configs'
        display = str(card_data.get('account') or mask_account(key) or key)
        configured_keys = set()
        try:
            from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore
            for row in MultiAccountConfigStore(folder).load():
                if isinstance(row, dict) and row.get('account_key'):
                    configured_keys.add(str(row['account_key']).strip())
        except Exception:
            configured_keys = set()
        if key in configured_keys:
            msg = self.tr(
                '「{acct}」属于已配置多账号：确认后将清空该账号的看板档案与所有历史记录（不会删除多账号登录配置）。'
            ).format(acct=display)
        else:
            msg = self.tr(
                '确定删除「{acct}」卡片及其所有每日执行记录吗？删除后该卡片将从看板移除。'
            ).format(acct=display)
        dialog = Dialog(self.window(), self.tr('删除账号卡片'), message=msg)
        dialog.ok_button.setText(self.tr('删除'))
        dialog.cancel_button.setText(self.tr('取消'))
        try:
            if not dialog.exec():
                return
        finally:
            dialog.deleteLater()
        result = delete_account_card(folder, key)
        if self._selected_account == key:
            self._selected_account = None
        self._refresh()
        if result.get('is_configured'):
            show_toast(self, self.tr('已清空「{acct}」的看板档案与历史记录').format(acct=display), tone='success')
        else:
            show_toast(self, self.tr('已删除「{acct}」卡片及其历史记录').format(acct=display), tone='success')

    # --------------------------------------------------------------- drawer (detail & history)
    def _toggle_drawer(self, account_key, mode):
        if self._selected_account == account_key and self._detail_mode == mode:
            self._selected_account = None
        else:
            self._selected_account = account_key
            self._detail_mode = mode
        cards = self._filtered_cards()
        self._render_cards(cards)
        self._render_detail(cards)

    def _render_detail(self, cards):
        if self.detail_scroll is None:
            return
        selected = next((c for c in cards if c['account_key'] == self._selected_account), None)
        if selected is None:
            self.detail_scroll.setVisible(False)
            return
        prev_scroll = self.detail_scroll.verticalScrollBar().value()
        panel = self._build_detail_panel(selected, _dark(self.cards_scroll))
        self.detail_scroll.setWidget(panel)
        height = max(DETAIL_MIN_HEIGHT, min(DETAIL_MAX_HEIGHT, panel.sizeHint().height() + 14))
        self.detail_scroll.setMinimumHeight(height)
        self.detail_scroll.setMaximumHeight(height)
        self.detail_scroll.setVisible(True)
        if prev_scroll > 0:
            bar = self.detail_scroll.verticalScrollBar()
            QTimer.singleShot(0, lambda v=prev_scroll, b=bar: b.setValue(min(v, b.maximum())))

    def _build_detail_panel(self, card_data, dark):
        panel = QWidget()
        panel.setObjectName('DailyReportDetailContent')
        panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        panel.setStyleSheet('background: transparent;')
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(14, 10, 14, 10)
        outer.setSpacing(8)

        bar = QHBoxLayout()
        nick = f"（{card_data['nickname']}）" if card_data.get('nickname') else ''
        bar.addWidget(Label(f"{card_data['account']}{nick}", 'strong', panel))
        bar.addStretch(1)
        d_btn = Button(
            self.tr('当日执行明细'),
            variant='primary' if self._detail_mode == 'detail' else 'subtle',
            size='small', parent=panel)
        d_btn.clicked.connect(lambda *_: self._switch_drawer_mode('detail'))
        bar.addWidget(d_btn)
        h_btn = Button(
            self.tr('历史记录 ({n} 天)').format(n=len(card_data['history'])),
            variant='primary' if self._detail_mode == 'history' else 'subtle',
            size='small', parent=panel)
        h_btn.clicked.connect(lambda *_: self._switch_drawer_mode('history'))
        bar.addWidget(h_btn)
        close_btn = Button(self.tr('关闭'), variant='subtle', size='small', parent=panel)
        close_btn.clicked.connect(lambda *_: self._toggle_drawer(card_data['account_key'], self._detail_mode))
        bar.addWidget(close_btn)
        outer.addLayout(bar)

        if self._detail_mode == 'history':
            history = card_data.get('history') or []
            if not history:
                outer.addWidget(Label(self.tr('该账号近 30 天暂无历史执行归档。'), 'secondary', panel))
                outer.addStretch(1)
                return panel
            for h in history:
                row_card = Card(panel, look='inset')
                hl = QHBoxLayout(row_card)
                hl.setContentsMargins(12, 6, 12, 6)
                hl.setSpacing(10)
                hl.addWidget(Label(h['date'], 'strong', row_card))
                hl.addWidget(_pill(
                    STATUS_LABELS.get(h['status'], h['status'] or '—'),
                    _status_color(h['status'], dark), dark))
                hl.addWidget(Label(
                    f"{self.tr('体力')} {h['stamina']} · {h['runs']} {self.tr('次')}",
                    'secondary', row_card))
                hl.addWidget(Label(h['summary'] or self.tr('无有效副本步骤'), 'body', row_card), 1)
                hl.addWidget(Label(_finish_time(h['finished_at']), 'caption', row_card))
                jump = Button(self.tr('查看当日'), variant='subtle', size='small', parent=row_card)
                jump.clicked.connect(lambda _=False, d=h['date']: self._jump_to_date(d))
                hl.addWidget(jump)
                outer.addWidget(row_card)
            outer.addStretch(1)
            return panel

        grid = QHBoxLayout()
        grid.setSpacing(24)

        left = QVBoxLayout()
        left.setSpacing(4)
        groups = card_data.get('groups') or []
        left.addWidget(Label(self.tr('执行明细（子条目级）'), 'strong'))
        if not groups:
            left.addWidget(Label(self.tr('当日未执行任何任务'), 'secondary'))
        for group in groups:
            if not isinstance(group, dict):
                continue
            title = QLabel(str(group.get('name', ''))
                           + (f"（{self.tr('计划')}：{card_data.get('plan', '')}）"
                              if card_data.get('plan') and group.get('kind') == 'routine' else ''))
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
                    tags = [(str(name), REWARD_COLORS.get(str(name), '#8DD6A1')) for name in rewards]
                    holder = QWidget(panel)
                    indent = QHBoxLayout(holder)
                    indent.setContentsMargins(22, 0, 0, 0)
                    indent.addWidget(_tag_grid(holder, tags, dark, columns=3, limit=9), 1)
                    left.addWidget(holder)

        right = QVBoxLayout()
        right.setSpacing(3)
        right.addWidget(Label(self.tr('当日汇总'), 'strong'))
        status = str(card_data.get('status', ''))
        summary = [
            (self.tr('状态'), STATUS_LABELS.get(status, status or '—')),
            (self.tr('任务组'), self.tr('{n} 个').format(n=len(groups))),
            (self.tr('子条目执行'), self.tr('{n} 次').format(n=card_data['today_runs'])),
            (self.tr('消耗体力'), self.tr('{n} 点').format(n=card_data['today_stamina'])),
            (self.tr('完成时间'), _finish_time(card_data.get('finished_at'))),
        ]
        if card_data.get('ban'):
            ban = card_data['ban']
            summary.append((self.tr('封禁时间'), ban.get('banned_at_text', '—')))
            summary.append((self.tr('预计解封'), ban.get('unban_text', '未知')))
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
            right.addWidget(_tag_grid(panel, reward_tags, dark, columns=2, limit=6))
        else:
            right.addWidget(Label(self.tr('无'), 'secondary'))
        right.addStretch(1)

        grid.addLayout(left, 3)
        grid.addLayout(right, 2)
        outer.addLayout(grid)
        return panel

    def _switch_drawer_mode(self, mode):
        self._detail_mode = mode
        cards = self._filtered_cards()
        self._render_cards(cards)
        self._render_detail(cards)

    # --------------------------------------------------------------- profile & KuroBBS sync
    def _copy_feature_code(self, code):
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(str(code))
            show_toast(self, self.tr('已复制特征码：') + str(code), tone='success')

    def _open_profile_dialog(self, card_data):
        key = card_data['account_key']
        dlg = Dialog(
            self,
            self.tr('看板配置 · {acct}').format(acct=card_data['account']),
            message=self.tr(
                '本地已自动采集的特征码、昵称与联觉等级可在此补充；国服/国际服在每次脚本运行后都会自动同步体力并按 6 分钟/点推算恢复。国服账号可额外选填网页端库街区 Token 直连刷新。'
            ),
            ok_text=self.tr('保存并刷新'),
            cancel_text=self.tr('取消'),
            width=500,
        )
        nick_edit = QLineEdit(card_data.get('nickname', ''), dlg.panel)
        nick_edit.setPlaceholderText(self.tr('游戏内昵称（首次进入大世界/切号时自动采集）'))
        code_edit = QLineEdit(card_data.get('feature_code', ''), dlg.panel)
        code_edit.setPlaceholderText(self.tr('特征码 / UID（如 111233573 / 802059643）'))
        token_edit = QLineEdit(card_data.get('kuro_token', ''), dlg.panel)
        token_edit.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        token_edit.setPlaceholderText(self.tr('选填：网页端库街区 token（推荐，不顶手机 App）'))
        app_token_edit = QLineEdit(card_data.get('kuro_app_token', ''), dlg.panel)
        app_token_edit.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        app_token_edit.setPlaceholderText(self.tr('选填：App 端库街区 token（用于同步共鸣链，与网页端独立保存）'))
        kuro_meta = {
            'user_id': card_data.get('kuro_user_id', ''),
            'dev_code': card_data.get('dev_code', ''),
        }

        for lbl_txt, widget in (
                (self.tr('游戏内昵称'), nick_edit),
                (self.tr('特征码 (UID)'), code_edit),
                (self.tr('库街区网页端 Token（可选，仅国服）'), token_edit),
                (self.tr('库街区 App 端 Token（可选，同步共鸣链）'), app_token_edit)):
            dlg.body.addWidget(Label(lbl_txt, 'strong', dlg.panel))
            dlg.body.addWidget(widget)

        acquire_row = QWidget(dlg.panel)
        acquire_layout = QHBoxLayout(acquire_row)
        acquire_layout.setContentsMargins(0, 0, 0, 0)
        acquire_layout.setSpacing(8)
        web_btn = Button(self.tr('网页登录获取'), icon='bolt', parent=acquire_row)
        sms_btn = Button(self.tr('短信验证码获取'), parent=acquire_row)

        def _apply_kuro_login(mode):
            from src.gui.KuroTokenDialog import KuroSmsLoginDialog, KuroWebCaptureDialog
            sub = KuroWebCaptureDialog(parent=dlg) if mode == 'web' else KuroSmsLoginDialog(parent=dlg)
            ok = sub.exec()
            res = sub.login_result
            sub.deleteLater()
            if not ok or res is None:
                return
            if res.source == 'h5':
                token_edit.setText(res.token)
            else:
                app_token_edit.setText(res.token)
            if res.role_id and not code_edit.text().strip():
                code_edit.setText(res.role_id)
            if res.user_id:
                kuro_meta['user_id'] = res.user_id
            if res.dev_code:
                kuro_meta['dev_code'] = res.dev_code
            show_toast(dlg, self.tr('已获取库街区 Token，点击「保存并刷新」即可生效'), tone='success')

        web_btn.clicked.connect(lambda *_: _apply_kuro_login('web'))
        sms_btn.clicked.connect(lambda *_: _apply_kuro_login('sms'))
        acquire_layout.addWidget(web_btn)
        acquire_layout.addWidget(sms_btn)
        acquire_layout.addStretch(1)
        dlg.body.addWidget(acquire_row)

        # --- Cloud game login & persistent Cookie/Profile ---
        from src.cloud_compat import (
            clear_cloud_session, cloud_session_status, verify_and_renew_cloud_session,
        )
        folder = self.executor.config_folder if self.executor is not None else 'configs'
        cloud_changed = {'value': False}
        dlg.body.addWidget(Label(self.tr('云鸣潮登录态（仅国服，按账号独立保存 Cookie）'), 'strong', dlg.panel))
        cloud_status_label = Label('', 'caption', dlg.panel, word_wrap=True)
        dlg.body.addWidget(cloud_status_label)

        class _CloudCheckBridge(QObject):
            done = Signal(dict)

        cloud_bridge = _CloudCheckBridge(dlg)

        cloud_row = QWidget(dlg.panel)
        cloud_layout = QHBoxLayout(cloud_row)
        cloud_layout.setContentsMargins(0, 0, 0, 0)
        cloud_layout.setSpacing(8)
        cloud_login_btn = Button(self.tr('云鸣潮登录并保存'), icon='bolt', parent=cloud_row)
        cloud_check_btn = Button(self.tr('检测并续期 Cookie'), icon='refresh', parent=cloud_row)
        cloud_clear_btn = Button(self.tr('清除云鸣潮登录态'), parent=cloud_row)

        def _refresh_cloud_status():
            st = cloud_session_status(key, config_folder=folder)
            if st.get('has_session'):
                if st.get('expired'):
                    parts = [self.tr('云鸣潮登录态已过期（需重新登录）')]
                    if st.get('expired_reason'):
                        parts.append(str(st['expired_reason']))
                elif st.get('state') == 'valid':
                    parts = [self.tr('云鸣潮登录态已验证有效')]
                else:
                    parts = [self.tr('已保存云鸣潮登录态（尚未检测，可点击「检测并续期 Cookie」验证）')]
                if st.get('cookie_count'):
                    parts.append(f"Cookie {st['cookie_count']} 条")
                if st.get('remaining_minutes') is not None:
                    rem_txt = str(st.get('remaining_text') or '').strip()
                    if rem_txt:
                        parts.append(f"剩余时长：{rem_txt}")
                if st.get('updated_at'):
                    parts.append(f"保存：{str(st['updated_at']).replace('T', ' ')}")
                if st.get('last_checked_at'):
                    parts.append(f"检测：{str(st['last_checked_at']).replace('T', ' ')}")
                cloud_status_label.setText(' · '.join(parts))
                cloud_check_btn.setEnabled(True)
                cloud_clear_btn.setEnabled(True)
            else:
                cloud_status_label.setText(self.tr('未登录云鸣潮（点击下方按钮登录后自动持久化保存 Cookie，任务流/定时任务可直接复用）'))
                cloud_check_btn.setEnabled(False)
                cloud_clear_btn.setEnabled(False)

        def _on_cloud_check_done(res):
            cloud_check_btn.setEnabled(bool(cloud_session_status(key, config_folder=folder).get('has_session')))
            cloud_check_btn.setText(self.tr('检测并续期 Cookie'))
            if isinstance(res, dict) and (
                res.get('state') in ('valid', 'expired') or res.get('remaining_minutes') is not None
            ):
                cloud_changed['value'] = True
            _refresh_cloud_status()
            msg = str((res or {}).get('message') or '')
            if msg:
                show_toast(dlg, msg, tone='success' if (res or {}).get('ok') else 'warning')

        cloud_bridge.done.connect(_on_cloud_check_done)
        cloud_dialog_closed = threading.Event()

        def _check_cloud():
            cloud_check_btn.setEnabled(False)
            cloud_check_btn.setText(self.tr('检测中…'))

            def _worker():
                try:
                    res = verify_and_renew_cloud_session(key, config_folder=folder)
                except Exception as err:  # noqa: BLE001
                    res = {'ok': False, 'message': f'检测失败：{err}'}
                if cloud_dialog_closed.is_set():
                    return
                try:
                    cloud_bridge.done.emit(res if isinstance(res, dict) else {'ok': False, 'message': '检测异常'})
                except RuntimeError:
                    pass

            threading.Thread(target=_worker, daemon=True).start()

        def _open_cloud_login():
            from src.gui.KuroTokenDialog import CloudLoginDialog
            sub = CloudLoginDialog(key, folder, display_name=card_data['account'], parent=dlg)
            ok = sub.exec()
            saved = bool(getattr(sub, 'saved', False))
            sub.deleteLater()
            if ok and saved:
                cloud_changed['value'] = True
                _refresh_cloud_status()
                show_toast(dlg, self.tr('已保存云鸣潮登录态与 Cookie'), tone='success')

        def _clear_cloud():
            if clear_cloud_session(key, config_folder=folder):
                cloud_changed['value'] = True
                _refresh_cloud_status()
                show_toast(dlg, self.tr('已清除该账号的云鸣潮登录态'), tone='success')

        cloud_login_btn.clicked.connect(lambda *_: _open_cloud_login())
        cloud_check_btn.clicked.connect(lambda *_: _check_cloud())
        cloud_clear_btn.clicked.connect(lambda *_: _clear_cloud())
        cloud_layout.addWidget(cloud_login_btn)
        cloud_layout.addWidget(cloud_check_btn)
        cloud_layout.addWidget(cloud_clear_btn)
        cloud_layout.addStretch(1)
        dlg.body.addWidget(cloud_row)
        _refresh_cloud_status()

        dlg.body.addWidget(Label(
            self.tr('说明：国服 (G152) 与国际服 (G153) 官方启动器里的实时看板均通过内置 Edge WebView2 加密会话渲染，受系统 DPAPI / 应用绑定加密保护，无法直接读取多账号 Cookie；国际服暂未开放类似库街区的公开网页 Token 接口，但全区服都会在运行任务时自动采集并实时推算体力。'),
            'caption', dlg.panel, word_wrap=True))

        accepted = dlg.exec()
        cloud_dialog_closed.set()
        nick_val = nick_edit.text().strip()
        code_val = code_edit.text().strip()
        token_val = token_edit.text().strip()
        app_token_val = app_token_edit.text().strip()
        dlg.deleteLater()
        if not accepted or self.executor is None:
            if cloud_changed['value'] and self.executor is not None:
                self._refresh()
            return

        folder = self.executor.config_folder
        AccountProfileStore(folder).update_identity(
            key,
            nickname=nick_val,
            feature_code=code_val,
            server=card_data.get('server') or None,
            kuro_token=token_val,
            kuro_app_token=app_token_val,
            kuro_user_id=kuro_meta['user_id'] or None,
            dev_code=kuro_meta['dev_code'] or None,
        )
        if code_val.isdigit():
            FeatureCodeStore(folder).learn(key, code_val)
        sync_token = token_val or app_token_val
        if sync_token:
            self._start_kuro_sync(key, sync_token, code_val or card_data.get('kuro_role_id', ''),
                                  kuro_meta['user_id'], kuro_meta['dev_code'])
        else:
            self._refresh()
            show_toast(self, self.tr('已保存账号看板配置'), tone='success')

    def _refresh_single_account(self, account_key):
        if self.executor is None:
            return
        card_data = next(
            (c for c in (self._dashboard.get('cards') or []) if c['account_key'] == account_key),
            None,
        )
        sync_tok = (card_data.get('kuro_token') or card_data.get('kuro_app_token') or '') if card_data else ''
        if sync_tok:
            self._start_kuro_sync(
                account_key,
                sync_tok,
                card_data.get('kuro_role_id') or card_data.get('feature_code', ''),
                card_data.get('kuro_user_id', ''),
                card_data.get('dev_code', ''),
            )
            return
        self._refresh()
        show_toast(self, self.tr('已重算当前实时体力（未绑定库街区 Token）'), tone='success')

    def _import_launcher_accounts(self):
        if self.executor is None:
            return
        from PySide6.QtWidgets import QApplication
        from src.gui.MultiAccountConfigTab import MultiAccountConfigTab, open_launcher_import_dialog

        folder = self.executor.config_folder
        existing_keys = [
            c['account_key'] for c in (self._dashboard.get('cards') or [])
            if c.get('account_key')
        ]
        result = open_launcher_import_dialog(self, existing_keys)
        if not result:
            return
        selected, _ = result
        if not selected:
            show_toast(self, self.tr('未选中需要导入的新账号'), tone='warning')
            return
        added, _ = import_launcher_accounts(folder, selected=selected)
        if added:
            for widget in QApplication.allWidgets():
                if isinstance(widget, MultiAccountConfigTab) and getattr(widget, 'loaded', False):
                    have = {card.account_edit.text().strip() for card in widget.cards}
                    for entry in added:
                        if entry['account_key'] not in have:
                            widget.add_account(entry)
            self._refresh()
            show_toast(
                self,
                self.tr('已从本地启动器缓存导入 {n} 个账号卡片').format(n=len(added)),
                tone='success',
            )
        else:
            show_toast(self, self.tr('所选账号均已存在，未重复导入'), tone='warning')

    def _sync_all_kuro(self):
        if self.executor is None:
            return
        cards = [
            c for c in (self._dashboard.get('cards') or [])
            if (c.get('kuro_token') or c.get('kuro_app_token'))
        ]
        if not cards:
            self._refresh()
            show_toast(
                self,
                self.tr('当前尚无账号绑定库街区 Token；已刷新本地实时体力推算（可在卡片「看板配置」中绑定）。'),
                tone='warning',
            )
            return
        started = False
        for c in cards:
            if self._start_kuro_sync(
                c['account_key'],
                c.get('kuro_token') or c.get('kuro_app_token'),
                c.get('kuro_role_id') or c.get('feature_code', ''),
                c.get('kuro_user_id', ''),
                c.get('dev_code', ''),
                render=False,
            ):
                started = True
        if started:
            self._render_cards(self._filtered_cards())

    def _start_kuro_sync(self, account_key, token, role_id='', user_id='', dev_code='', render=True):
        if account_key in self._syncing:
            return False
        self._syncing.add(account_key)
        if render:
            self._render_cards(self._filtered_cards())

        def worker():
            try:
                res = fetch_kuro_widget(token, role_id=role_id, user_id=user_id, dev_code=dev_code)
                try:
                    self._sync_signals.finished.emit(account_key, res, '')
                except RuntimeError:
                    pass
            except Exception as exc:
                try:
                    self._sync_signals.finished.emit(account_key, None, str(exc))
                except RuntimeError:
                    pass

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _on_kuro_sync_finished(self, account_key, result, error):
        self._syncing.discard(account_key)
        if error or not isinstance(result, dict):
            self._refresh()
            masked = mask_account(account_key) or account_key
            show_toast(self, f'{masked}: {error or "同步失败"}', tone='warning')
            return
        if self.executor is not None:
            store = AccountProfileStore(self.executor.config_folder)
            if result.get('dev_code'):
                store.update_identity(account_key, dev_code=result['dev_code'])
            store.apply_widget_payload(
                account_key, result.get('payload') or {}, role_info=result.get('role_info'))
        self._refresh()
        show_toast(self, self.tr('已同步库街区实时看板数据'), tone='success')

    # --------------------------------------------------------------- export
    def _export_csv(self):
        cards = self._filtered_cards()
        if not cards:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, self.tr('导出每日统计'),
            f"daily_report_{self._dashboard.get('date', '')}.csv",
            'CSV Files (*.csv)')
        if not path:
            return
        try:
            with open(path, 'w', newline='', encoding='utf-8-sig') as stream:
                writer = csv.writer(stream)
                writer.writerow([
                    self.tr('日期'), self.tr('账号'), self.tr('昵称'), self.tr('特征码'),
                    self.tr('区服'), self.tr('状态'), self.tr('封禁时间'), self.tr('预计解封'),
                    self.tr('实时剩余体力'), self.tr('备用结晶'),
                    self.tr('每日活跃奖励'), self.tr('战歌重奏剩余'), self.tr('周度游园'),
                    self.tr('当日消耗体力'), self.tr('副本与任务记录'), self.tr('完成时间'),
                ])
                for card in cards:
                    stam = card['stamina']
                    cur_s = f"{stam['current']}/{stam['max']}" if stam['has_data'] else '—'
                    bak_s = f"{stam['backup']}/{stam['backup_max']}" if stam['backup'] is not None else '—'
                    ban = card.get('ban') or {}
                    summary = '；'.join(
                        f"{r['name']}×{r['count']}({r['stamina']}体力)"
                        for r in card['dungeon_records'] if r['count'] > 0
                    )
                    writer.writerow([
                        self._dashboard.get('date', ''),
                        card['account'],
                        card['nickname'] or '',
                        card['feature_code'] or '',
                        card['server'] or '',
                        STATUS_LABELS.get(card['status'], card['status']),
                        ban.get('banned_at_text', ''),
                        ban.get('unban_text', ''),
                        cur_s,
                        bak_s,
                        self.tr('已领取') if card['daily_claimed'] else self.tr('未领取'),
                        f"{card['weekly_boss_remaining']}/{card['weekly_boss_cap']}",
                        self.tr('已获取') if card['weekly_garden_done'] else self.tr('待获取'),
                        card['today_stamina'],
                        summary,
                        _finish_time(card['finished_at']),
                    ])
            show_toast(self, self.tr('导出每日统计成功'), tone='success')
        except OSError as exc:
            show_toast(self, f"{self.tr('导出失败')}: {exc}", tone='danger')
