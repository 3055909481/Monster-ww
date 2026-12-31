"""任务执行历史：纯逻辑测试 + 监控页布局/配色源码守卫。

历史快照模块不依赖 Qt/Mon，可在本地完整测试；监控页改动用源码守卫锁定
之前出错的点：重建前 clearSpans、按内容测行高、kit 组件、theme 判断主题。
"""

import re
import tempfile
import unittest
from pathlib import Path

from src.gui.task_history import (
    HISTORY_NAME, RUN_FAILED, RUN_PARTIAL, RUN_STOPPED, RUN_SUCCESS,
    TaskHistory, capture_task, elapsed_text, summarize_steps,
)

ROOT = Path(__file__).resolve().parents[1]
TAB = (ROOT / 'src' / 'gui' / 'TaskMonitorTab.py').read_text(encoding='utf-8')


def _method_source(text, name):
    match = re.search(rf'\n    def {name}\(', text)
    if match is None:
        raise AssertionError(f'找不到方法 {name}')
    following = re.search(r'\n    def ', text[match.end():])
    end = match.end() + following.start() if following else len(text)
    return text[match.end():end]


class FakeTask:
    """简单假任务：只有 info/name/start_time/running，够 capture 使用。"""

    def __init__(self, name, info, start=100.0, running=False):
        self.name = name
        self.info = info
        self.start_time = start
        self.running = running
        self._app = None


class TestSummarizeSteps(unittest.TestCase):
    def test_all_success(self):
        steps = [{'status': 'success'}, {'status': 'success'}]
        self.assertEqual(summarize_steps(steps), (2, 0, 0, RUN_SUCCESS))

    def test_partial_with_failure(self):
        steps = [{'status': 'success'}, {'status': 'failed'}, {'status': 'pending'}]
        self.assertEqual(summarize_steps(steps), (1, 1, 1, RUN_PARTIAL))

    def test_all_failed(self):
        steps = [{'status': 'failed'}, {'status': 'failed'}]
        self.assertEqual(summarize_steps(steps), (0, 2, 0, RUN_FAILED))

    def test_stopped_when_pending(self):
        steps = [{'status': 'success'}, {'status': 'pending'}]
        self.assertEqual(summarize_steps(steps), (1, 0, 1, RUN_STOPPED))

    def test_empty_steps_is_success(self):
        self.assertEqual(summarize_steps([]), (0, 0, 0, RUN_SUCCESS))


class TestElapsedText(unittest.TestCase):
    def test_seconds(self):
        self.assertEqual(elapsed_text(100, 145), '45秒')

    def test_minutes(self):
        self.assertEqual(elapsed_text(100, 100 + 232), '3分52秒')

    def test_negative_clamped(self):
        self.assertEqual(elapsed_text(100, 50), '0秒')


class TestCaptureTask(unittest.TestCase):
    def test_captures_steps_deep_copy(self):
        steps = [{'index': 1, 'label': '登录', 'status': 'success', 'error': ''}]
        info = {'任务流': '日常一条龙', '当前账号': '137****6201', '步骤状态': steps}
        snap = capture_task(FakeTask('自定义工作流', info), now=200)
        self.assertIsNotNone(snap)
        self.assertEqual(snap['name'], '自定义工作流')
        self.assertEqual(snap['sub'], '日常一条龙')
        self.assertEqual(snap['account'], '137****6201')
        self.assertEqual(snap['status'], RUN_SUCCESS)
        self.assertEqual(snap['elapsed'], '1分40秒')
        steps[0]['status'] = 'failed'  # 深拷贝，快照不受后续原地修改影响
        self.assertEqual(snap['steps'][0]['status'], 'success')

    def test_failed_step_recorded(self):
        info = {'步骤状态': [{'label': '领奖', 'status': 'failed', 'error': '超时'}]}
        snap = capture_task(FakeTask('任务', info), now=110)
        self.assertEqual(snap['status'], RUN_FAILED)
        self.assertEqual(snap['fail'], 1)
        self.assertEqual(snap['steps'][0]['error'], '超时')

    def test_none_task(self):
        self.assertIsNone(capture_task(None))

    def test_key_stable(self):
        info = {'步骤状态': [{'label': 'A', 'status': 'success'}]}
        a = capture_task(FakeTask('T', info, start=100), now=110)
        b = capture_task(FakeTask('T', info, start=100), now=120)
        self.assertEqual(a['key'], b['key'])


class TestTaskHistoryStore(unittest.TestCase):
    def test_newest_first_and_limit(self):
        store = TaskHistory(limit=2)
        for i in range(3):
            store.add({'key': str(i), 'name': f'任务{i}'})
        self.assertEqual([r['name'] for r in store.all()], ['任务2', '任务1'])
        self.assertEqual(len(store), 2)

    def test_clear(self):
        store = TaskHistory()
        store.add({'key': 'a'})
        store.clear()
        self.assertEqual(len(store), 0)

    def test_rejects_empty(self):
        store = TaskHistory()
        self.assertFalse(store.add(None))
        self.assertFalse(store.add({}))

    def test_persists_under_config_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            store = TaskHistory(folder=folder)
            store.add({'key': 'a', 'name': '登录', 'status': 'success'})
            self.assertTrue((Path(folder) / HISTORY_NAME).exists())
            restarted = TaskHistory(folder=folder)
            self.assertEqual([r['name'] for r in restarted.all()], ['登录'])

    def test_clear_is_persisted(self):
        with tempfile.TemporaryDirectory() as folder:
            store = TaskHistory(folder=folder)
            store.add({'key': 'a', 'name': '登录'})
            store.clear()
            self.assertEqual(TaskHistory(folder=folder).all(), [])

    def test_limit_and_duplicate_keys_on_load(self):
        with tempfile.TemporaryDirectory() as folder:
            store = TaskHistory(limit=2, folder=folder)
            store.add({'key': 'a', 'name': 'A'})
            store.add({'key': 'b', 'name': 'B'})
            store.add({'key': 'c', 'name': 'C'})
            (Path(folder) / HISTORY_NAME).write_text(
                '[{"key":"a"},{"key":"a"},{"key":"b"},{"key":"c"}]',
                encoding='utf-8')
            self.assertEqual(
                [r['key'] for r in TaskHistory(limit=2, folder=folder).all()],
                ['a', 'b'])


class TestMonitorTabGuards(unittest.TestCase):
    def test_history_snapshot_on_finish(self):
        self.assertIn('TaskHistory(folder=folder)', TAB)
        self.assertIn("getattr(value, 'config_folder', None)", TAB)
        capture = _method_source(TAB, '_capture_finished')
        self.assertIn("getattr(self.executor, 'onetime_tasks'", capture)
        self.assertIn("capture_task(task, now)", capture)
        self.assertIn('self._recorded.add(key)', capture)
        self.assertIn('getattr(task, \'running\', False)', capture)

    def test_history_captured_on_task_done_signal(self):
        # 快照必须在任务结束事件里抓，而非只靠监控页可见时的定时器——
        # 否则用户没打开监控页时跑完的任务永远不会被记录（历史一直为空）。
        self.assertIn('from Mon.ui.qt.Communicate import communicate', TAB)
        self.assertIn('communicate.task_done.connect(self._on_task_done)', TAB)
        done = _method_source(TAB, '_on_task_done')
        self.assertIn('capture_task(task)', done)
        self.assertIn('self._history.add(record)', done)
        self.assertIn('self._recorded.add(key)', done)
        # 去重键跨重启一致：内存、事件回调、磁盘加载都用 record['key']。
        self.assertIn("str(record.get('key', ''))", TAB)

    def test_history_uses_separate_window(self):
        # 执行历史在独立窗口展示，详情是表格外独立滚动面板；
        # 绝不再用 setSpan/cellWidget 的可变高详情行（之前重叠的根因）。
        self.assertIn('class HistoryDialog(QDialog):', TAB)
        self.assertNotIn('setSpan(', TAB)
        self.assertNotIn('clearSpans()', TAB)
        self.assertIn('self.detail_scroll = QScrollArea(self)', TAB)
        detail = _method_source(TAB, '_render_detail')
        self.assertIn('self.detail_layout.addWidget(line)', detail)
        self.assertIn('self.detail_scroll.setVisible(True)', detail)

    def test_history_detail_panel_theme_background(self):
        # 详情滚动区必须显式透明背景：裸 QWidget/QScrollArea 在深色 dialog
        # 里会露出默认白底，浅色文字配白底几乎看不清（用户截图反馈）。
        build = _method_source(TAB, '_build')
        self.assertIn("self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)", build)
        self.assertIn("'QScrollArea { border: 0; background: transparent; }'", build)
        self.assertIn("self.detail_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)", build)
        self.assertIn("self.detail_host.setStyleSheet('background: transparent;')", build)

    def test_history_detail_clears_nested_layouts(self):
        # 切换详情时必须递归删除嵌套布局(head/name_box)里的控件；
        # 只删 takeAt().widget() 会让旧 Label 残留，多次点击后文字重叠。
        clear = TAB[TAB.index('def _clear_layout('):TAB.index('class _Meter(')]
        self.assertIn('item = layout.takeAt(0)', clear)
        self.assertIn('child = item.layout()', clear)
        self.assertIn('_clear_layout(child)', clear)
        self.assertIn('_dispose_widget(widget)', clear)
        dispose = TAB[TAB.index('def _dispose_widget('):TAB.index('def _clear_layout(')]
        self.assertIn('widget.deleteLater()', dispose)
        self.assertIn('removePostedEvents(widget, 0)', dispose)
        detail = _method_source(TAB, '_render_detail')
        self.assertIn('_clear_layout(self.detail_layout)', detail)

    def test_history_detail_status_colors_visible(self):
        # 详情里的序号/状态要有醒目配色：序号用主色，状态带语义色圆点。
        detail = _method_source(TAB, '_render_detail')
        self.assertIn('theme.accent().name()', detail)
        self.assertIn("f'● {STEP_STATUS_LABELS.get(status, status)}'", detail)
        self.assertIn('color.name()', detail)

    def test_history_fixed_row_height(self):
        fill = _method_source(TAB, '_fill')
        self.assertIn('self.table.setRowHeight(row, 46)', fill)

    def test_history_colors_use_theme_tokens(self):
        # 历史窗口配色必须来自 kit 主题 token，避免浅/深色切换后与页面脱节。
        colors = TAB[TAB.index('def _history_colors():'):TAB.index('def _flow_progress(')]
        for token in ('success', 'warning', 'danger', 'text_tertiary'):
            self.assertIn(f"theme.color('{token}')", colors)
        self.assertNotIn('HISTORY_STATUS_COLORS_DARK', TAB)
        self.assertNotIn('HISTORY_STATUS_COLORS_LIGHT', TAB)

    def test_history_cells_let_clicks_through(self):
        # 任务名/进度条/结束时间用 cellWidget 显示，必须鼠标穿透，
        # 否则点击这些区域无法展开详情；状态徽标在自身构造函数里穿透。
        fill = _method_source(TAB, '_fill')
        self.assertEqual(3, fill.count('WA_TransparentForMouseEvents'))
        pill = TAB[TAB.index('class _StatusPill(QLabel):'):TAB.index('class HistoryDialog(QDialog):')]
        self.assertIn('WA_TransparentForMouseEvents', pill)

    def test_uses_kit_theme(self):
        self.assertIn('from Mon.ui.qt.kit.labels import Label', TAB)
        self.assertIn('from Mon.ui.qt.kit.theme import theme', TAB)
        colors = TAB[TAB.index('def _status_colors('):TAB.index('HISTORY_STATUS_LABELS')]
        self.assertIn('theme.is_dark()', colors)

    def test_history_button_opens_window(self):
        self.assertIn('self.history_button.clicked.connect(self._open_history)', TAB)
        self.assertIn('def _open_history(self):', TAB)
        self.assertIn('HistoryDialog(self._history, self.window())', TAB)
        self.assertIn('HISTORY_STATUS_LABELS', TAB)

    def test_history_matches_prototype(self):
        # 原型要素：KPI 卡片、搜索/状态筛选、状态圆点、步骤进度条、操作列。
        self.assertIn('self.search = QLineEdit(self)', TAB)
        self.assertIn('self.filter = QComboBox(self)', TAB)
        self.assertIn('self.kpi_values = []', TAB)
        self.assertIn('class _StatusPill(QLabel):', TAB)
        self.assertIn('class _Meter(QWidget):', TAB)
        self.assertIn('self.tr(\'详情\')', TAB)


if __name__ == '__main__':
    unittest.main()
