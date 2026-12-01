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

    def test_clear_spans_before_rebuild(self):
        fill = _method_source(TAB, '_fill_history')
        self.assertIn('table.clearSpans()', fill)
        self.assertLess(fill.index('table.clearSpans()'), fill.index('table.setRowCount'))
        self.assertIn('table.setSpan(row, 0, 1, 7)', _method_source(TAB, '_fill_history_detail'))

    def test_resize_row_to_contents(self):
        fill = _method_source(TAB, '_fill_history')
        self.assertIn('table.resizeRowToContents(target)', fill)
        self.assertIn('table.setRowHeight(target, table.rowHeight(target) + 8)', fill)

    def test_uses_kit_theme(self):
        self.assertIn('from Mon.ui.qt.kit.labels import Label', TAB)
        self.assertIn('from Mon.ui.qt.kit.theme import theme', TAB)
        colors = TAB[TAB.index('def _status_colors('):TAB.index('HISTORY_STATUS_LABELS')]
        self.assertIn('theme.is_dark()', colors)

    def test_history_table_wired(self):
        self.assertIn('self.history_table.clicked.connect(self._on_history_clicked)', TAB)
        self.assertIn('self.clear_history_button.clicked.connect(self._clear_history)', TAB)
        self.assertIn('HISTORY_STATUS_LABELS', TAB)


if __name__ == '__main__':
    unittest.main()
