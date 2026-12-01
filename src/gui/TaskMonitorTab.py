"""Global monitor for running tasks.

Two separate groups are shown: trigger-style tasks (auto combat, auto pick,
auto login, ... which stay resident) and manually queued one-time tasks.
Every row has its own stop button, and names are shown translated (Chinese).
Registered as a custom tab so the framework itself is untouched.
"""

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QPalette
from PySide6.QtWidgets import (
    QHBoxLayout, QHeaderView, QLabel, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from Mon import og, TriggerTask
from Mon.ui.qt.Communicate import communicate
from Mon.ui.qt.kit.buttons import Button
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
HISTORY_STATUS_COLORS_DARK = {
    'success': '#97C459', 'partial': '#E3B341', 'failed': '#F09595', 'stopped': '#9A9A94',
}
HISTORY_STATUS_COLORS_LIGHT = {
    'success': '#3B8A0B', 'partial': '#9A6A00', 'failed': '#C42B1C', 'stopped': '#7A7A7A',
}
STEP_STATUS_LABELS = {
    'success': '成功', 'failed': '失败', 'skipped': '跳过',
    'pending': '未执行', 'running': '执行中',
}
# 详情面板背景用主题色 token，避免写死深色导致浅色主题下文字不可见。
DETAIL_BG_DARK = '#1D2024'
DETAIL_BG_LIGHT = '#F5F6F8'


def _flow_progress(task):
    """提取工作流任务的步骤进度，返回 (flow_name, current, steps)。

    无步骤状态时返回 (None, '', [])；UI 据此隐藏进度面板。纯函数，便于测试。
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
            rows.append((
                step.get('index', ''),
                step.get('label', ''),
                step.get('status', 'pending'),
                step.get('error', '') or '',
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


class TaskMonitorTab(CustomTab):
    # Distinct sidebar icon (the default APPLICATION/grid collides with other
    # pages). 'monitor' is a bundled kit icon registered in nav_icons.
    icon = 'monitor'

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
        # 手动任务结束快照：用 record['key']（名称+开始时间）去重，跨重启一致。
        self._history = TaskHistory()
        self._history_folder = None
        self._recorded = set()
        self._expanded_history = set()
        self.history_table = None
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
        self.trigger_stop_all.clicked.connect(lambda: self._stop_group('trigger'))
        trigger_header.addWidget(self.trigger_stop_all)
        layout.addLayout(trigger_header)
        self.trigger_table = self._make_table(body)
        layout.addWidget(self.trigger_table, 1)

        # Manually queued one-time tasks.
        manual_header = QHBoxLayout()
        manual_header.addWidget(QLabel(self.tr('手动任务'), body))
        manual_header.addStretch(1)
        self.manual_stop_all = Button(self.tr('停止全部'), parent=body, size='small')
        self.manual_stop_all.clicked.connect(lambda: self._stop_group('manual'))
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

        # 结束后的手动任务执行记录：点击行展开每一步成功/失败详情。
        history_header = QHBoxLayout()
        history_header.addWidget(Label(self.tr('执行历史'), 'strong', body))
        history_header.addStretch(1)
        self.clear_history_button = Button(self.tr('清空历史'), parent=body, size='small')
        self.clear_history_button.clicked.connect(self._clear_history)
        history_header.addWidget(self.clear_history_button)
        layout.addLayout(history_header)
        self.history_table = QTableWidget(body)
        self.history_table.setColumnCount(7)
        self.history_table.setHorizontalHeaderLabels([
            self.tr('任务'), self.tr('状态'), self.tr('步骤'), self.tr('账号'),
            self.tr('耗时'), self.tr('结束时间'), self.tr('操作'),
        ])
        self.history_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.history_table.verticalHeader().setVisible(False)
        hist_h = self.history_table.horizontalHeader()
        for column, width in ((0, 230), (1, 92), (2, 120), (3, 130), (4, 88), (5, 110), (6, 76)):
            self.history_table.setColumnWidth(column, width)
            hist_h.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
        self.history_table.clicked.connect(self._on_history_clicked)
        layout.addWidget(self.history_table, 2)

        self.add_widget(body)
        self._refresh()

    @property
    def executor(self):
        return self._executor

    @executor.setter
    def executor(self, value):
        # MainWindow assigns this right after constructing the tab; build the
        # controls on first assignment (showEvent alone is too late for _refresh).
        self._executor = value
        # 执行历史与每日统计共用 %APPDATA%/Monster-ww/configs。executor 在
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
        self._fill_history()
        has_tasks = bool(tasks)
        self.stop_button.setEnabled(has_tasks)
        self.trigger_stop_all.setEnabled(bool(trigger))
        self.manual_stop_all.setEnabled(bool(manual))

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
            if self.history_table is not None:
                self._fill_history()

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

    def _clear_history(self):
        self._history.clear()
        self._recorded.clear()
        self._expanded_history.clear()
        self._fill_history()

    def _on_history_clicked(self, index):
        table = self.history_table
        if table is None:
            return
        rows = self._history.all()
        visual = index.row()
        # 详情行本身点击不处理；只切换其上方记录行的展开状态。
        ordinal = 0
        target = None
        for record in rows:
            if ordinal == visual:
                target = record
                break
            ordinal += 1 + (1 if str(record.get('key')) in self._expanded_history else 0)
        if target is None:
            return
        key = str(target.get('key'))
        if key in self._expanded_history:
            self._expanded_history.discard(key)
        else:
            self._expanded_history.add(key)
        self._fill_history()

    def _fill_history(self):
        """填充执行历史表：每条记录一行，展开时插入跨列详情行。

        与统计页同样在重建前 clearSpans()，并让 Qt 按内容测量行高，避免
        折叠后遗留 span 落到普通行导致控件横跨表格、相互重叠。
        """
        if self.history_table is None:
            return
        table = self.history_table
        colors, _ = _status_colors(table)
        table.clearSpans()
        rows = self._history.all()
        visible_keys = {str(record.get('key')) for record in rows}
        self._expanded_history &= visible_keys
        total = sum(1 + (1 if str(r.get('key')) in self._expanded_history else 0)
                    for r in rows)
        table.setRowCount(total)
        target = 0
        for record in rows:
            self._fill_history_row(target, record, colors)
            table.resizeRowToContents(target)
            table.setRowHeight(target, table.rowHeight(target) + 8)
            target += 1
            key = str(record.get('key'))
            if key in self._expanded_history:
                self._fill_history_detail(target, record)
                table.resizeRowToContents(target)
                table.setRowHeight(target, table.rowHeight(target) + 8)
                target += 1

    def _fill_history_row(self, row, record, colors):
        table = self.history_table
        status = str(record.get('status', ''))
        steps = f"{record.get('ok', 0)}✓ / {record.get('fail', 0)}✕"
        values = [
            str(record.get('name', '')),
            HISTORY_STATUS_LABELS.get(status, status),
            steps,
            str(record.get('account', '') or '—'),
            str(record.get('elapsed', '')),
            str(record.get('end', '') and time.strftime('%H:%M', time.localtime(record['end'])) or '—'),
            self.tr('详情' if str(record.get('key')) not in self._expanded_history else '收起'),
        ]
        for column, value in enumerate(values):
            item = table.item(row, column)
            if item is None:
                item = QTableWidgetItem()
                table.setItem(row, column, item)
            if item.text() != value:
                item.setText(value)
            if column == 1:
                color = (HISTORY_STATUS_COLORS_DARK if theme.is_dark()
                         else HISTORY_STATUS_COLORS_LIGHT).get(status)
                if color:
                    item.setForeground(QBrush(QColor(color)))

    def _fill_history_detail(self, row, record):
        """跨 7 列显示每一步的状态与错误信息。"""
        table = self.history_table
        panel = QWidget(table)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(4)
        steps = record.get('steps') or []
        summary = self.tr('共 {total} 步 · 成功 {ok} · 失败 {fail} · 未执行 {skip}').format(
            total=len(steps), ok=record.get('ok', 0), fail=record.get('fail', 0),
            skip=record.get('skip', 0))
        layout.addWidget(Label(summary, 'strong', panel))
        colors, _ = _status_colors(table)
        for index, step in enumerate(steps, 1):
            status = str(step.get('status', ''))
            label = f"{index:02d}  {step.get('label', '')}"
            line = QHBoxLayout()
            line.addWidget(Label(label, 'body', panel), 1)
            state = Label(STEP_STATUS_LABELS.get(status, status), 'caption', panel)
            color = colors.get(status)
            if color:
                state.setStyleSheet(f'color:{color};')
            line.addWidget(state)
            layout.addLayout(line)
            error = str(step.get('error', '') or '')
            if status == 'failed' and error:
                err = Label(error, 'caption', panel)
                err.setStyleSheet(f'color:{colors.get("failed", "#F09595")};')
                layout.addWidget(err)
        table.setSpan(row, 0, 1, 7)
        table.setCellWidget(row, 0, panel)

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
        for row, (index, label, status, error) in enumerate(rows):
            status_text = STATUS_LABELS.get(status, status)
            detail = error if status == 'failed' else ''
            for column, value in enumerate((index, label, status_text, detail)):
                item = self.flow_table.item(row, column)
                if item is None:
                    item = QTableWidgetItem()
                    self.flow_table.setItem(row, column, item)
                if item.text() != str(value):
                    item.setText(str(value))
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
        self._refresh()
