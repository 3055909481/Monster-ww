"""Global monitor for running tasks.

Two separate groups are shown: trigger-style tasks (auto combat, auto pick,
auto login, ... which stay resident) and manually queued one-time tasks.
Every row has its own stop button, and names are shown translated (Chinese).
Finished one-time tasks are kept in a separate "执行记录" window so the live
monitor stays uncluttered and detail rows can never overlap table cells.
Registered as a custom tab so the framework itself is untouched.
"""

import time

from PySide6.QtCore import QCoreApplication, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPalette
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from Mon import og, TriggerTask
from Mon.ui.qt.Communicate import communicate
from Mon.ui.qt.kit.buttons import Button
from Mon.ui.qt.kit.cards import Card
from Mon.ui.qt.kit.labels import Label
from Mon.ui.qt.kit.theme import theme
from Mon.ui.qt.widget.CustomTab import CustomTab

from src.gui.task_history import TaskHistory, capture_task


def _value_text(value):
    if isinstance(value, (list, tuple)):
        return ', '.join(str(item) for item in value)
    if isinstance(value, dict):
        return ', '.join(f'{key}={item}' for key, item in value.items())
    return '' if value is None else str(value)


STATUS_LABELS = {
    'pending': '待执行',
    'running': '执行中',
    'success': '成功',
    'failed': '失败',
    'skipped': '跳过',
}

# 语义色：深色主题用亮色阶，浅色主题用深阶，保证对比度且不破坏主题风格。
# 与 kit 的 Fluent 调色板同色系（蓝/绿/红/中性灰）。
_STATUS_COLORS_DARK = {
    'running': '#85B7EB', 'success': '#97C459', 'failed': '#F09595',
    'pending': '#9A9A94', 'skipped': '#8C8C88', 'queued': '#B4B2A9',
    'stopped': '#8C8C88',
}
_STATUS_COLORS_LIGHT = {
    'running': '#0F6CBD', 'success': '#3B8A0B', 'failed': '#C42B1C',
    'pending': '#616161', 'skipped': '#7A7A7A', 'queued': '#616161',
    'stopped': '#7A7A7A',
}
# 当前运行行的高亮背景（低饱和，避免刺眼）
_ROW_HIGHLIGHT_DARK = QColor('#243447')
_ROW_HIGHLIGHT_LIGHT = QColor('#E8F1FB')


def _status_colors(widget):
    """按控件当前主题返回状态色表和运行行高亮色。"""
    try:
        dark = theme.is_dark()
    except Exception:
        try:
            window = widget.palette().color(QPalette.ColorRole.Window)
            dark = window.lightness() < 128
        except Exception:
            dark = True
    return (_STATUS_COLORS_DARK, _ROW_HIGHLIGHT_DARK) if dark else (
        _STATUS_COLORS_LIGHT, _ROW_HIGHLIGHT_LIGHT)


HISTORY_STATUS_LABELS = {
    'success': '全部成功', 'partial': '部分完成', 'failed': '失败', 'stopped': '已停止',
}
STEP_STATUS_LABELS = {
    'success': '成功', 'failed': '失败', 'skipped': '跳过',
    'pending': '未执行', 'running': '执行中',
}


def _history_colors():
    """历史窗口配色：直接取 kit 主题 token，和 Pill/Label 的语义色保持一致。

    不用自建十六进制色表——那样浅色/深色切换后历史窗口会与页面其它部分
    脱节（用户曾多次反馈配色不一致）。
    """
    status = {
        'success': theme.color('success'),
        'partial': theme.color('warning'),
        'failed': theme.color('danger'),
        'stopped': theme.color('text_tertiary'),
    }
    step = {
        'success': theme.color('success'),
        'failed': theme.color('danger'),
        'skipped': theme.color('text_tertiary'),
        'pending': theme.color('text_tertiary'),
        'running': theme.accent(),
    }
    return status, step


def _flow_progress(task):
    """提取工作流任务的步骤进度，返回 (flow_name, current, steps)。

    无步骤状态时返回 (None, '', '', [])；UI 据此隐藏进度面板。纯函数，便于测试。
    """
    if task is None:
        return None, '', '', []
    info = getattr(task, 'info', None) or {}
    steps = info.get('步骤状态')
    if not isinstance(steps, (list, tuple)) or not steps:
        return None, '', '', []
    flow_name = info.get('任务流') or ''
    current = info.get('当前步骤') or ''
    # 自定义工作流写「当前账号」，日常一条龙写「执行账号」，两者都要显示
    account = info.get('当前账号') or info.get('执行账号') or ''
    rows = []
    for step in steps:
        if isinstance(step, dict):
            status = step.get('status', 'pending')
            error = str(step.get('error', '') or '').strip()
            detail = str(step.get('detail', '') or '').strip()
            substep = str(step.get('substep', '') or '').strip()
            if status in ('failed', 'skipped'):
                display_detail = error or detail
            elif status == 'running':
                if substep and detail and detail != substep and not detail.startswith(substep):
                    display_detail = f'{substep} · {detail}'
                else:
                    display_detail = detail or substep
            elif status == 'success':
                display_detail = detail
            else:
                display_detail = ''
            rows.append((
                step.get('index', ''),
                step.get('label', ''),
                status,
                display_detail,
            ))
    return flow_name, current, account, rows


def _display_name(task):
    """Task name in the user's language (falls back to the raw name)."""
    name = getattr(task, 'name', None) or type(task).__name__
    app = getattr(og, 'app', None)
    if app is not None:
        try:
            translated = app.tr(name)
            if translated:
                return translated
        except Exception:
            pass
    return name


def _dispose_widget(widget):
    if widget is None:
        return
    widget.hide()
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    QCoreApplication.removePostedEvents(widget, 0)
    widget.setParent(None)
    widget.deleteLater()


def _clear_layout(layout):
    """递归清空布局里的所有控件，包括嵌套布局。

    普通 ``takeAt().widget()`` 只能删掉直接子控件；详情区里 head、
    name_box 都是嵌套 QLayout，若只删 widget，嵌套布局内的 Label 会全部
    残留，每次切换详情就叠加一层，最终文字重叠成一团。这里递归处理。
    """
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            _dispose_widget(widget)
            continue
        child = item.layout()
        if child is not None:
            _clear_layout(child)


class _Meter(QWidget):
    """小型步骤完成度进度条，自绘圆角，避免裸 QFrame 与写死主题色。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._value = 0.0
        self._color = QColor('#97C459')
        self.setFixedSize(78, 4)

    def set_value(self, value, color):
        self._value = max(0.0, min(1.0, float(value or 0)))
        self._color = QColor(color)
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QColor(self._color)
        track.setAlpha(40)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(self.rect(), 2, 2)
        if self._value > 0:
            filled = self.rect()
            filled.setWidth(int(filled.width() * self._value))
            painter.setBrush(self._color)
            painter.drawRoundedRect(filled, 2, 2)


class _StatusPill(QLabel):
    """带状态圆点的徽标，颜色跟随主题语义色。"""

    def __init__(self, text, color, parent=None):
        super().__init__(parent)
        self.setText(text)
        self._plain = text
        self._color = QColor(color)
        # 让点击穿透到表格行，点击状态徽标也能展开详情。
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._apply()

    def set_status(self, text, color):
        self._plain = text
        self._color = QColor(color)
        self._apply()

    def _apply(self):
        self.setText(f'● {self._plain}')
        self.setStyleSheet(f'color:{self._color.name()};font-weight:600;')


class HistoryDialog(QDialog):
    """独立执行记录窗口：统计卡片 + 搜索筛选 + 明细表 + 表格外详情面板。

    详情展示放在表格下方的独立滚动面板里，不使用 setSpan/cellWidget，
    因此不会出现跨列控件压住相邻行的问题。
    """

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self._store = store
        self._selected = None
        self._set_window()
        self._build()

    def _set_window(self):
        self.setWindowTitle(self.tr('执行记录'))
        self.setObjectName('HistoryDialog')
        self.resize(1080, 680)
        theme.install(self)

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        title_row = QHBoxLayout()
        title = Label(self.tr('执行记录'), 'subtitle', self)
        title_row.addWidget(title)
        self.count_label = Label('', 'secondary', self)
        title_row.addWidget(self.count_label)
        title_row.addStretch(1)
        self.clear_button = Button(self.tr('清空历史'), parent=self, size='small')
        self.clear_button.clicked.connect(self._clear)
        title_row.addWidget(self.clear_button)
        close = Button(self.tr('关闭'), parent=self, size='small')
        close.clicked.connect(self.close)
        title_row.addWidget(close)
        layout.addLayout(title_row)

        self.kpi_values = []
        kpis = QHBoxLayout()
        for key, text in (('total', self.tr('今日执行任务')),
                          ('success', self.tr('全部成功')),
                          ('partial', self.tr('部分完成')),
                          ('failed', self.tr('失败步骤'))):
            card = Card(self, look='inset')
            inner = QVBoxLayout(card)
            inner.setContentsMargins(14, 12, 14, 12)
            inner.addWidget(Label(text, 'secondary', card))
            value = Label('0', 'title', card)
            font = QFont(value.font())
            font.setPointSize(22)
            font.setBold(True)
            value.setFont(font)
            inner.addWidget(value)
            self.kpi_values.append(value)
            kpis.addWidget(card, 1)
        layout.addLayout(kpis)

        toolbar = QHBoxLayout()
        self.search = QLineEdit(self)
        self.search.setPlaceholderText(self.tr('搜索任务 / 账号…'))
        self.search.textChanged.connect(self._fill)
        toolbar.addWidget(self.search, 1)
        self.filter = QComboBox(self)
        self.filter.addItems([
            self.tr('全部状态'), self.tr('全部成功'), self.tr('部分完成'),
            self.tr('失败'), self.tr('已停止'),
        ])
        self.filter.currentIndexChanged.connect(self._fill)
        toolbar.addWidget(self.filter)
        layout.addLayout(toolbar)

        self.table = QTableWidget(self)
        self.table.setColumnCount(7)
        self.table.setHorizontalHeaderLabels([
            self.tr('任务'), self.tr('状态'), self.tr('步骤'), self.tr('账号'),
            self.tr('耗时'), self.tr('结束时间'), self.tr('操作'),
        ])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.clicked.connect(self._on_row_clicked)
        header = self.table.horizontalHeader()
        for column, width in ((0, 260), (1, 104), (2, 150), (3, 140),
                              (4, 88), (5, 110), (6, 88)):
            self.table.setColumnWidth(column, width)
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 2)

        # 详情面板独立于表格：切换记录时整体替换内容，不会与单元格重叠。
        # 必须显式设透明背景并让内容 widget 跟随主题，否则裸 QWidget 在深色
        # dialog 里会露出默认白底，浅色文字配白底几乎看不清（与主题不一致）。
        self.detail_scroll = QScrollArea(self)
        self.detail_scroll.setObjectName('HistoryDetailScroll')
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setStyleSheet(
            'QScrollArea { border: 0; background: transparent; }')
        self.detail_host = QWidget(self.detail_scroll)
        self.detail_host.setObjectName('HistoryDetailContent')
        self.detail_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.detail_host.setStyleSheet('background: transparent;')
        self.detail_scroll.setWidget(self.detail_host)
        self.detail_layout = QVBoxLayout(self.detail_host)
        self.detail_layout.setContentsMargins(4, 4, 4, 4)
        self.detail_layout.setSpacing(4)
        self.detail_scroll.setVisible(False)
        layout.addWidget(self.detail_scroll, 1)

        self._fill()

    def showEvent(self, event):
        super().showEvent(event)
        self._fill()

    def refresh(self):
        if self.isVisible():
            self._fill()

    def _visible_records(self):
        records = self._store.all()
        keyword = self.search.text().strip().lower() if self.search else ''
        status = ('', 'success', 'partial', 'failed', 'stopped')[
            max(0, min(4, self.filter.currentIndex() if self.filter else 0))]
        result = []
        for record in records:
            if status and str(record.get('status', '')) != status:
                continue
            if keyword:
                haystack = ' '.join(str(record.get(key, '') or '') for key in
                                    ('name', 'sub', 'account')).lower()
                if keyword not in haystack:
                    continue
            result.append(record)
        return result

    def _fill(self, *_args):
        if not hasattr(self, 'table') or self.table is None:
            return
        records = self._store.all()
        today = time.strftime('%Y-%m-%d')
        self.kpi_values[0].setText(str(sum(
            1 for r in records if time.strftime('%Y-%m-%d', time.localtime(
                float(r.get('end') or 0))) == today)))
        self.kpi_values[1].setText(str(sum(
            1 for r in records if r.get('status') == 'success')))
        self.kpi_values[2].setText(str(sum(
            1 for r in records if r.get('status') == 'partial')))
        self.kpi_values[3].setText(str(sum(int(r.get('fail') or 0) for r in records)))

        visible = self._visible_records()
        self.count_label.setText(self.tr('共 {n} 条').format(n=len(visible)))
        self.table.setRowCount(len(visible))
        self._rows = visible
        history_colors, step_colors = _history_colors()
        for row, record in enumerate(visible):
            self.table.setRowHeight(row, 46)
            status = str(record.get('status', ''))
            # 任务名 + 副标题（两行），用独立 cellWidget 承载，不跨列不重叠。
            task_cell = QWidget(self.table)
            task_cell.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            task_box = QVBoxLayout(task_cell)
            task_box.setContentsMargins(4, 2, 4, 2)
            task_box.setSpacing(1)
            name_label = Label(str(record.get('name', '')), 'strong', task_cell)
            sub = str(record.get('sub', '') or self.tr('单步任务'))
            task_box.addWidget(name_label)
            task_box.addWidget(Label(sub, 'caption', task_cell))
            self.table.setCellWidget(row, 0, task_cell)
            pill = _StatusPill(HISTORY_STATUS_LABELS.get(status, status),
                               history_colors.get(status, history_colors['stopped']),
                               self.table)
            self.table.setCellWidget(row, 1, pill)
            # 步骤成功/失败 + 进度条
            ok = int(record.get('ok') or 0)
            fail = int(record.get('fail') or 0)
            total = max(1, len(record.get('steps') or []))
            meter_widget = QWidget(self.table)
            meter_widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            meter_layout = QHBoxLayout(meter_widget)
            meter_layout.setContentsMargins(4, 0, 4, 0)
            meter_layout.setSpacing(5)
            ok_label = Label(f'{ok}✓', 'caption', meter_widget)
            ok_label.setStyleSheet(f'color:{step_colors["success"].name()};')
            fail_label = Label(f'{fail}✕', 'caption', meter_widget)
            fail_label.setStyleSheet(f'color:{step_colors["failed"].name()};')
            meter = _Meter(meter_widget)
            meter.set_value(ok / total, history_colors.get(status, step_colors['success']))
            meter_layout.addWidget(ok_label)
            meter_layout.addWidget(fail_label)
            meter_layout.addWidget(meter)
            meter_layout.addStretch(1)
            self.table.setCellWidget(row, 2, meter_widget)
            self.table.setItem(row, 3, QTableWidgetItem(str(record.get('account', '') or '—')))
            self.table.setItem(row, 4, QTableWidgetItem(str(record.get('elapsed', ''))))
            end = float(record.get('end') or 0)
            when_cell = QWidget(self.table)
            when_cell.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            when_box = QVBoxLayout(when_cell)
            when_box.setContentsMargins(4, 2, 4, 2)
            when_box.setSpacing(1)
            stamp = time.localtime(end) if end else None
            when_box.addWidget(Label(
                time.strftime('%H:%M', stamp) if stamp else '—', 'body', when_cell))
            when_box.addWidget(Label(
                time.strftime('%Y-%m-%d', stamp) if stamp else '', 'caption', when_cell))
            self.table.setCellWidget(row, 5, when_cell)
            action = QTableWidgetItem(self.tr('详情'))
            self.table.setItem(row, 6, action)
        self._restore_selection()

    def _restore_selection(self):
        key = str((self._selected or {}).get('key', ''))
        for row, record in enumerate(getattr(self, '_rows', [])):
            if str(record.get('key')) == key:
                self.table.selectRow(row)
                self._render_detail(record)
                return
        self.detail_scroll.setVisible(False)

    def _on_row_clicked(self, index):
        records = getattr(self, '_rows', [])
        if index.row() < 0 or index.row() >= len(records):
            return
        record = records[index.row()]
        if self._selected and str(self._selected.get('key')) == str(record.get('key')):
            self._selected = None
            self.detail_scroll.setVisible(False)
            self.table.clearSelection()
            return
        self._selected = record
        self.table.selectRow(index.row())
        self._render_detail(record)

    def _render_detail(self, record):
        """在表格外渲染步骤执行详情，使用主题感知的 kit Label / Card。"""
        # 递归清空：head/name_box 是嵌套布局，只删直接 widget 会让里面的
        # Label 残留，多次切换后文字层层叠加（用户截图反馈的重叠根因）。
        _clear_layout(self.detail_layout)
        steps = record.get('steps') or []
        ok = int(record.get('ok') or 0)
        fail = int(record.get('fail') or 0)
        skip = int(record.get('skip') or 0)
        colors, step_colors = _history_colors()

        # 头部统计：每个数字用语义色区开，一眼能看出成功/失败/跳过分布。
        head = QHBoxLayout()
        head.addWidget(Label(self.tr('步骤执行详情'), 'strong', self.detail_host))
        head.addWidget(Label(
            self.tr('共 {total} 步').format(total=len(steps)),
            'secondary', self.detail_host))
        for part, color in (
            (self.tr('成功 {n}').format(n=ok), step_colors['success']),
            (self.tr('失败 {n}').format(n=fail), step_colors['failed']),
            (self.tr('跳过 {n}').format(n=skip), step_colors['skipped']),
        ):
            stat = Label(part, 'secondary', self.detail_host)
            stat.setStyleSheet(f'color:{color.name()};font-weight:600;')
            head.addWidget(stat)
        head.addStretch(1)
        head.addWidget(Label(self.tr('任务结束后保留，可随时回看'),
                             'caption', self.detail_host))
        self.detail_layout.addLayout(head)

        for index, step in enumerate(steps, 1):
            status = str(step.get('status', ''))
            color = step_colors.get(status, step_colors['pending'])
            line = QWidget(self.detail_host)
            row = QHBoxLayout(line)
            row.setContentsMargins(6, 3, 6, 3)
            row.setSpacing(8)
            # 序号用主色加粗，作为视觉锚点；步骤名保持正文色。
            seq = Label(f'{index:02d}', 'caption', line)
            seq.setStyleSheet(f'color:{theme.accent().name()};font-weight:700;')
            row.addWidget(seq, 0)
            name_box = QVBoxLayout()
            name_box.setSpacing(2)
            name_box.addWidget(Label(str(step.get('label', '')), 'body', line))
            error = str(step.get('error', '') or '')
            if status == 'failed' and error:
                err = Label(error, 'caption', line, word_wrap=True)
                err.setStyleSheet(f'color:{step_colors["failed"].name()};'
                                  'font-weight:600;')
                name_box.addWidget(err)
            row.addLayout(name_box, 1)
            # 状态前加实心圆点并加粗，颜色直接取主题语义色，醒目且不脱节。
            state = Label(f'● {STEP_STATUS_LABELS.get(status, status)}',
                          'caption', line)
            state.setStyleSheet(f'color:{color.name()};font-weight:700;')
            row.addWidget(state)
            row.addWidget(Label('—', 'caption', line), 0)
            self.detail_layout.addWidget(line)

        note = self.tr('所有步骤均按预期完成。') if not fail else self.tr(
            '失败步骤未中断后续流程；可单独重跑失败步骤。')
        foot = Label(note, 'caption', self.detail_host)
        self.detail_layout.addWidget(foot)
        self.detail_scroll.setVisible(True)

    def _clear(self):
        self._store.clear()
        self._selected = None
        self.detail_scroll.setVisible(False)
        self._fill()


class TaskMonitorTab(CustomTab):
    # Distinct sidebar icon (the default APPLICATION/grid collides with other
    # pages). 'monitor' is a bundled kit icon registered in nav_icons.
    icon = 'monitor'
    nav_section = 'run'

    def __init__(self):
        self._executor = None
        self._button_tasks = {}  # id(button) -> task, avoids Qt QVariant proxy issues
        self.manual_table = None
        self.trigger_table = None
        self.flow_table = None
        self.flow_header = None
        self.manual_stop_all = None
        self.trigger_stop_all = None
        self.stop_button = None
        self.history_button = None
        self.history_dialog = None
        # 手动任务结束快照：用 record['key']（名称+开始时间）去重，跨重启一致。
        self._history = TaskHistory()
        self._history_folder = None
        self._recorded = set()
        # 任务结束事件在 executor 线程发出，但框架已装 UI dispatcher；这里
        # 直接连接即可收到快照。不依赖监控页可见——否则没打开页面时跑完的
        # 任务永远抓不到（历史一直为空的根因）。
        communicate.task_done.connect(self._on_task_done)
        super().__init__()
        self.setObjectName('TaskMonitorTab')
        self.tr_name = self.tr('任务监控')
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._refresh)

    @property
    def name(self):
        return self.tr_name

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def _make_table(self, parent):
        table = QTableWidget(parent)
        table.setColumnCount(5)
        table.setHorizontalHeaderLabels([
            self.tr('任务'), self.tr('状态'), self.tr('耗时'), self.tr('详情'), self.tr('操作'),
        ])
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)

        # Explicit, sensible widths. The old setStretchLastSection(True) blew
        # the last ("操作") column up to hundreds of px and left 详情 mostly
        # empty while squeezing the task name; pin fixed columns and let only
        # the details column absorb spare space.
        header = table.horizontalHeader()
        for column, width in ((0, 180), (1, 72), (2, 64), (4, 72)):
            table.setColumnWidth(column, width)
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        return table

    def _build(self):
        body = QWidget(self.view)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)

        header = QHBoxLayout()
        self.stop_button = Button(self.tr('停止所有任务'), icon='stop', variant='primary',
                                  parent=body)
        self.stop_button.clicked.connect(self._stop_all)
        header.addWidget(self.stop_button)
        header.addStretch(1)
        layout.addLayout(header)

        # Trigger tasks (auto combat / pick / login ...) stay resident.
        trigger_header = QHBoxLayout()
        trigger_header.addWidget(QLabel(self.tr('触发类任务'), body))
        trigger_header.addStretch(1)
        self.trigger_stop_all = Button(self.tr('停止全部'), parent=body, size='small')
        self.trigger_stop_all.clicked.connect(lambda *_: self._stop_group('trigger'))
        trigger_header.addWidget(self.trigger_stop_all)
        layout.addLayout(trigger_header)
        self.trigger_table = self._make_table(body)
        layout.addWidget(self.trigger_table, 1)

        # Manually queued one-time tasks + a button opening the finished-run
        # history in its own window (keeps the live monitor uncluttered).
        manual_header = QHBoxLayout()
        manual_header.addWidget(QLabel(self.tr('手动任务'), body))
        manual_header.addStretch(1)
        self.history_button = Button(self.tr('执行记录'), parent=body, size='small')
        self.history_button.clicked.connect(self._open_history)
        manual_header.addWidget(self.history_button)
        self.manual_stop_all = Button(self.tr('停止全部'), parent=body, size='small')
        self.manual_stop_all.clicked.connect(lambda *_: self._stop_group('manual'))
        manual_header.addWidget(self.manual_stop_all)
        layout.addLayout(manual_header)
        self.manual_table = self._make_table(body)
        layout.addWidget(self.manual_table, 1)

        # 工作流步骤进度面板：只在工作流任务运行时显示。
        self.flow_header = QLabel('', body)
        layout.addWidget(self.flow_header)
        self.flow_table = QTableWidget(body)
        self.flow_table.setColumnCount(4)
        self.flow_table.setHorizontalHeaderLabels([
            self.tr('步骤'), self.tr('名称'), self.tr('状态'), self.tr('详情'),
        ])
        self.flow_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.flow_table.verticalHeader().setVisible(False)
        flow_h = self.flow_table.horizontalHeader()
        for column, width in ((0, 56), (1, 300), (2, 72)):
            self.flow_table.setColumnWidth(column, width)
            flow_h.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
        flow_h.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.flow_table, 2)

        self.add_widget(body)
        self._refresh()

    def _open_history(self):
        """打开独立执行记录窗口，按需创建并复用。"""
        if self.history_dialog is None:
            self.history_dialog = HistoryDialog(self._history, self.window())
        self.history_dialog.refresh()
        self.history_dialog.show()
        self.history_dialog.raise_()
        self.history_dialog.activateWindow()

    @property
    def executor(self):
        return self._executor

    @executor.setter
    def executor(self, value):
        # MainWindow assigns this right after constructing the tab; build the
        # controls on first assignment (showEvent alone is too late for _refresh).
        self._executor = value
        # 执行历史与每日统计共用 %APPDATA%/AppRuntime/configs。executor 在
        # 构造之后才注入，拿到 config_folder 时再切换到持久化存储。
        folder = getattr(value, 'config_folder', None) if value is not None else None
        if folder and folder != self._history_folder:
            previous = set(str(record.get('key', ''))
                           for record in self._history.all())
            self._history = TaskHistory(folder=folder)
            self._history_folder = folder
            # 切换持久化存储时保留内存期已抓到的 key，避免重复写同一条。
            self._recorded |= previous
            self._recorded |= {str(record.get('key', ''))
                               for record in self._history.all()}
            if self.history_dialog is not None:
                self.history_dialog._store = self._history
        if self.manual_table is None and value is not None:
            self._build()
        elif self.manual_table is not None:
            self._refresh()

    def _visible_tasks(self):
        if self.executor is None:
            return []
        try:
            tasks = list(self.executor.get_all_tasks())
        except Exception:
            tasks = list(getattr(self.executor, 'onetime_tasks', []) or []) + \
                    list(getattr(self.executor, 'trigger_tasks', []) or [])
        # Only visible, still-active tasks. Hidden shells (FStartCombatTask,
        # MultiAccountConfigTask) are config proxies: stopping them does nothing
        # (their `enabled` is a read-only property), so don't show them at all.
        # A stopped task keeps running=True until the executor finishes its
        # control check; dropping it here avoids a stale "已停止" row that
        # lingers until the next task transition.
        current = getattr(self.executor, 'current_task', None)
        return [task for task in tasks
                if getattr(task, 'visible', True)
                and (getattr(task, 'enabled', False) or task is current)]

    @staticmethod
    def _is_trigger(task):
        return isinstance(task, TriggerTask)

    def _fill(self, table, tasks, current, now):
        # Reuse cells/buttons across refreshes: rebuilding every second destroyed
        # the button mid-click (press/release split by the 1s timer) and lost the
        # click. Only add/remove rows when the count actually changes.
        old_count = table.rowCount()
        new_count = len(tasks)
        if old_count > new_count:
            table.setRowCount(new_count)
        elif old_count < new_count:
            table.setRowCount(new_count)

        colors, row_highlight = _status_colors(table)
        for row, task in enumerate(tasks):
            running = bool(getattr(task, 'running', False)) and task is current
            enabled = bool(getattr(task, 'enabled', False))
            state_key = 'running' if running else ('queued' if enabled else 'stopped')
            state = self.tr({'running': '运行中', 'queued': '排队中', 'stopped': '已停止'}[state_key])
            started = float(getattr(task, 'start_time', 0) or 0)
            elapsed = '' if not started or not running else f'{int(now - started)}s'
            details = _value_text(getattr(task, 'info', {}) or {})
            values = [_display_name(task), state, elapsed, details]
            for column, value in enumerate(values):
                item = table.item(row, column)
                if item is None:
                    item = QTableWidgetItem()
                    table.setItem(row, column, item)
                if item.text() != value:
                    item.setText(value)
                # 当前运行任务整行高亮，状态列按语义着色；其余行清除旧背景
                if running:
                    item.setBackground(QBrush(row_highlight))
                elif item.background().style() != Qt.BrushStyle.NoBrush:
                    item.setBackground(QBrush())
                if column == 1:
                    item.setForeground(QBrush(QColor(colors[state_key])))
                    font = item.font()
                    font.setBold(running)
                    item.setFont(font)
            button = table.cellWidget(row, 4)
            if button is None:
                button = Button(self.tr('停止'), parent=table, variant='subtle', size='small')
                button.clicked.connect(self._on_row_stop)
                table.setCellWidget(row, 4, button)
            # Keep the mapping in a plain Python dict (setProperty would store
            # the task as a QVariant and may hand back a proxy on Cython builds).
            self._button_tasks[id(button)] = task

    def _refresh(self):
        if self.manual_table is None:
            return
        tasks = self._visible_tasks()
        current = getattr(self.executor, 'current_task', None) if self.executor else None
        trigger = [task for task in tasks if self._is_trigger(task)]
        manual = [task for task in tasks if not self._is_trigger(task)]
        now = time.time()
        self._capture_finished(now)
        self._fill(self.trigger_table, trigger, current, now)
        self._fill(self.manual_table, manual, current, now)
        self._fill_flow(manual, current)
        has_tasks = bool(tasks)
        self.stop_button.setEnabled(has_tasks)
        self.trigger_stop_all.setEnabled(bool(trigger))
        self.manual_stop_all.setEnabled(bool(manual))
        if self.history_dialog is not None and self.history_dialog.isVisible():
            self.history_dialog.refresh()

    def _on_task_done(self, task):
        """任务一结束就抓快照：不依赖监控页是否打开，历史不再漏记。

        communicate.task_done 在 executor 的任务线程发出，框架已装 UI
        dispatcher，因此回调运行在主线程，可直接访问 TaskHistory。
        """
        if not task or self._is_trigger(task):
            return
        record = capture_task(task)
        if not record:
            return
        key = str(record.get('key', ''))
        if key in self._recorded:
            return
        if self._history.add(record):
            self._recorded.add(key)
            if self.history_dialog is not None and self.history_dialog.isVisible():
                self.history_dialog.refresh()

    def _capture_finished(self, now):
        """兜底扫描：补抓信号连接前就已结束、或异常退出未发信号的任务。

        主路径是 _on_task_done；这里只扫描仍留在 executor 且已停止的
        一次性任务，用 record['key'] 去重（与事件回调、磁盘加载一致）。
        """
        if self.executor is None:
            return
        try:
            tasks = list(getattr(self.executor, 'onetime_tasks', []) or [])
        except Exception:
            return
        for task in tasks:
            if self._is_trigger(task):
                continue
            started = float(getattr(task, 'start_time', 0) or 0)
            if not started or getattr(task, 'running', False):
                continue
            record = capture_task(task, now)
            if not record:
                continue
            key = str(record.get('key', ''))
            if key in self._recorded:
                continue
            if self._history.add(record):
                self._recorded.add(key)

    def _fill_flow(self, manual_tasks, current):
        """填充工作流步骤进度；没有工作流任务时隐藏面板。"""
        if self.flow_table is None:
            return
        # 优先显示当前正在执行的工作流，否则显示最近一个带步骤状态的任务。
        flow_task = None
        for task in manual_tasks:
            if task is current and getattr(task, 'info', None) and task.info.get('步骤状态'):
                flow_task = task
                break
        if flow_task is None:
            for task in manual_tasks:
                if getattr(task, 'info', None) and task.info.get('步骤状态'):
                    flow_task = task
                    break

        flow_name, current_label, account, rows = _flow_progress(flow_task)
        visible = bool(rows)
        self.flow_header.setVisible(visible)
        self.flow_table.setVisible(visible)
        if not visible:
            return

        title = self.tr('工作流进度：{name} · {cur}').format(
            name=flow_name, cur=current_label)
        if account:
            title += self.tr(' · 账号 {account}').format(account=account)
        self.flow_header.setText(title)
        self.flow_table.setRowCount(len(rows))
        colors, row_highlight = _status_colors(self.flow_table)
        for row, (index, label, status, detail) in enumerate(rows):
            status_text = STATUS_LABELS.get(status, status)
            for column, value in enumerate((index, label, status_text, detail)):
                item = self.flow_table.item(row, column)
                if item is None:
                    item = QTableWidgetItem()
                    self.flow_table.setItem(row, column, item)
                text = str(value)
                if item.text() != text:
                    item.setText(text)
                if column in (1, 3):
                    item.setToolTip(text if text else '')
                # 正在执行的步骤整行高亮，其余步骤清除旧背景
                if status == 'running':
                    item.setBackground(QBrush(row_highlight))
                elif item.background().style() != Qt.BrushStyle.NoBrush:
                    item.setBackground(QBrush())
                font = item.font()
                font.setBold(status == 'running')
                item.setFont(font)
            # 状态列按语义着色，成功/失败/执行中/跳过对比明显
            status_item = self.flow_table.item(row, 2)
            if status_item is not None:
                color = colors.get(status)
                if color:
                    status_item.setForeground(QBrush(QColor(color)))

    def _on_row_stop(self):
        """Row button slot: read the task bound to the clicked button."""
        button = self.sender()
        if button is None:
            return
        self._stop_one(self._button_tasks.get(id(button)))

    def _stop_one(self, task):
        """Stop a single task, and always the executor's current task.

        A one-time task can be running *inside* another task (run_task_by_class
        calls task.run() in place without changing executor.current_task). In
        that case disabling the child alone is a no-op because framework
        check_enabled only reads current_task._enabled. Stopping the current
        task too guarantees the click actually takes effect.
        """
        if task is None:
            return
        try:
            task.disable()
        except Exception:
            pass
        try:
            if getattr(task, 'running', False):
                task.unpause()
        except Exception:
            pass
        # 仅当被点任务不是当前任务时才联动: 嵌套任务(run_task_by_class)的
        # _enabled 无人检查, 必须停当前任务才生效; 点当前任务自己已被 disable,
        # 点排队任务则不该误停正在跑的任务。
        current = getattr(self.executor, 'current_task', None) if self.executor else None
        if self.executor is not None and current is not None and task is not current:
            try:
                self.executor.stop_current_task()
            except Exception:
                pass
        try:
            from src import hourly_backoff
            hourly_backoff.clear_suspended_tasks()
        except Exception:
            pass
        # Defer refresh to the event loop: refreshing synchronously here would
        # destroy the very button whose click handler we are inside of.
        QTimer.singleShot(0, self._refresh)

    def _stop_group(self, kind):
        """Stop one group: 'trigger' or 'manual'."""
        if self.executor is None:
            return
        for task in self._visible_tasks():
            if self._is_trigger(task) != (kind == 'trigger'):
                continue
            try:
                task.disable()
            except Exception:
                pass
            try:
                if getattr(task, 'running', False):
                    task.unpause()
            except Exception:
                pass
        if kind == 'manual':
            try:
                from src import hourly_backoff
                hourly_backoff.clear_suspended_tasks()
            except Exception:
                pass
        self._refresh()

    def _stop_all(self):
        if self.executor is None:
            return
        # Disable every task first: TaskExecutor skips disabled tasks in
        # next_task() and stops the current one on its next control check.
        for task in self._visible_tasks():
            try:
                task.disable()
            except Exception:
                pass
        try:
            self.executor.stop_current_task()
        except Exception:
            pass
        try:
            from src import hourly_backoff
            hourly_backoff.clear_suspended_tasks()
        except Exception:
            pass
        self._refresh()
