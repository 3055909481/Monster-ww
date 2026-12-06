"""任务监控页的工作流步骤进度解析（纯函数，不需要 Qt 运行时）。"""

import ast
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace


def _load_flow_progress():
    """从 TaskMonitorTab.py 提取 _flow_progress 与 STATUS_LABELS，避免 import Qt。"""
    source = Path('src/gui/TaskMonitorTab.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    wanted = {'STATUS_LABELS': None, '_flow_progress': None,
              '_STATUS_COLORS_DARK': None, '_STATUS_COLORS_LIGHT': None}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in wanted:
                    wanted[target.id] = node
        elif isinstance(node, ast.FunctionDef) and node.name in wanted:
            wanted[node.name] = node
    module = ast.Module(body=[wanted[k] for k in (
        'STATUS_LABELS', '_flow_progress', '_STATUS_COLORS_DARK', '_STATUS_COLORS_LIGHT')
        if wanted[k] is not None], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {}
    exec(compile(module, '<flow-progress>', 'exec'), namespace)
    return (namespace['STATUS_LABELS'], namespace['_flow_progress'],
            namespace['_STATUS_COLORS_DARK'], namespace['_STATUS_COLORS_LIGHT'])


class TestFlowProgress(unittest.TestCase):

    def setUp(self):
        (self.labels, self.progress,
         self.colors_dark, self.colors_light) = _load_flow_progress()

    def test_no_task_returns_empty(self):
        self.assertEqual((None, '', '', []), self.progress(None))

    def test_task_without_step_status_returns_empty(self):
        task = SimpleNamespace(info={'任务流': '默认流程'})
        self.assertEqual((None, '', '', []), self.progress(task))

    def test_parses_step_status_rows(self):
        steps = [
            {'index': 1, 'label': '启动游戏（国服）', 'status': 'success', 'error': ''},
            {'index': 2, 'label': '登录账号', 'status': 'running', 'error': ''},
            {'index': 3, 'label': '日常一条龙', 'status': 'pending', 'error': ''},
        ]
        task = SimpleNamespace(info={
            '任务流': '默认流程', '当前步骤': '2/3 · 登录账号', '步骤状态': steps,
        })
        name, current, account, rows = self.progress(task)
        self.assertEqual('默认流程', name)
        self.assertEqual('2/3 · 登录账号', current)
        self.assertEqual('', account)
        self.assertEqual(3, len(rows))
        self.assertEqual((1, '启动游戏（国服）', 'success', ''), rows[0])
        self.assertEqual(('pending', 'running', 'success'),
                         (rows[2][2], rows[1][2], rows[0][2]))

    def test_failed_step_keeps_error(self):
        steps = [{
            'index': 5, 'label': '切号', 'status': 'failed', 'error': '账号未找到',
        }]
        task = SimpleNamespace(info={'步骤状态': steps})
        _, _, _, rows = self.progress(task)
        self.assertEqual('账号未找到', rows[0][3])

    def test_all_status_labels_present(self):
        for status in ('pending', 'running', 'success', 'failed', 'skipped'):
            self.assertIn(status, self.labels)
            self.assertTrue(self.labels[status])

    def test_routine_account_field_compatible(self):
        task = SimpleNamespace(info={
            '步骤状态': [{'index': 1, 'label': '领取奖励', 'status': 'success', 'error': ''}],
            '执行账号': '账号A',
        })
        _, _, account, _ = self.progress(task)
        self.assertEqual('账号A', account)

    def test_routine_publishes_step_status(self):
        source = Path('src/task/RoutineTask.py').read_text(encoding='utf-8')
        self.assertIn("self.info_set('步骤状态', status_list)", source)
        self.assertIn("entry['status'] = 'skipped'", source)
        self.assertIn('run_selected_plan(self.plan_name, status_list=status_list)', source)
        # 自定义工作流复用入口时不能传 status_list，避免覆盖外层步骤状态
        custom = Path('src/task/CustomFlowTask.py').read_text(encoding='utf-8')
        self.assertIn('task.run_selected_plan(plan)', custom)
        self.assertNotIn('task.run_selected_plan(plan, status_list', custom)

    def test_status_colors_cover_all_states(self):
        for palette in (self.colors_dark, self.colors_light):
            for status in ('pending', 'running', 'success', 'failed', 'skipped',
                           'queued', 'stopped'):
                self.assertIn(status, palette)
                self.assertTrue(palette[status].startswith('#'))
        # 运行/成功/失败三色必须互不相同，避免一眼看不出差别
        self.assertEqual(3, len({self.colors_dark[s] for s in
                                 ('running', 'success', 'failed')}))
        self.assertEqual(3, len({self.colors_light[s] for s in
                                 ('running', 'success', 'failed')}))

    def test_running_row_highlighted(self):
        source = Path('src/gui/TaskMonitorTab.py').read_text(encoding='utf-8')
        self.assertIn("if status == 'running':", source)
        self.assertIn('item.setBackground(QBrush(row_highlight))', source)
        self.assertIn('font.setBold(status == \'running\')', source)

    def test_monitor_has_flow_panel(self):
        source = Path('src/gui/TaskMonitorTab.py').read_text(encoding='utf-8')
        self.assertIn('self.flow_table = QTableWidget(body)', source)
        self.assertIn("self.info_set('步骤状态'", Path('src/task/CustomFlowTask.py').read_text(encoding='utf-8'))
        # 面板在工作流运行时填充
        self.assertIn('self._fill_flow(manual, current)', source)

    def test_running_step_shows_detail_and_substep(self):
        steps = [
            {'index': 1, 'label': '启动游戏', 'status': 'running',
             'detail': '等待进入登录界面或大世界...', 'substep': ''},
            {'index': 2, 'label': '执行任务', 'status': 'running',
             'detail': '等待体力恢复：54/60', 'substep': '[2/5] 无音清剿'},
            {'index': 3, 'label': '执行任务', 'status': 'running',
             'detail': '[1/3] 梦魇巢穴 · 准备传送', 'substep': '[1/3] 梦魇巢穴'},
            {'index': 4, 'label': '切换账号', 'status': 'running',
             'detail': '', 'substep': '[3/5] 领取活跃度与邮件'},
        ]
        _, _, _, rows = self.progress(SimpleNamespace(info={'步骤状态': steps}))
        self.assertEqual('等待进入登录界面或大世界...', rows[0][3])
        self.assertEqual('[2/5] 无音清剿 · 等待体力恢复：54/60', rows[1][3])
        # detail 已以 substep 开头时不重复拼接
        self.assertEqual('[1/3] 梦魇巢穴 · 准备传送', rows[2][3])
        self.assertEqual('[3/5] 领取活跃度与邮件', rows[3][3])

    def test_skipped_failed_and_pending_details(self):
        steps = [
            {'index': 1, 'label': '周常', 'status': 'skipped', 'error': '', 'detail': '本周已完成'},
            {'index': 2, 'label': '日常', 'status': 'skipped', 'error': '副本不可用', 'detail': '忽略'},
            {'index': 3, 'label': '登录', 'status': 'failed', 'error': '超时', 'detail': '正在登录'},
            {'index': 4, 'label': '退出', 'status': 'pending', 'error': 'x', 'detail': '残留', 'substep': '残留'},
        ]
        _, _, _, rows = self.progress(SimpleNamespace(info={'步骤状态': steps}))
        self.assertEqual('本周已完成', rows[0][3])
        self.assertEqual('副本不可用', rows[1][3])
        self.assertEqual('超时', rows[2][3])
        self.assertEqual('', rows[3][3])

    def test_fill_flow_does_not_hide_non_failed_details(self):
        source = Path('src/gui/TaskMonitorTab.py').read_text(encoding='utf-8')
        self.assertNotIn("detail = error if status == 'failed' else ''", source)

    def test_base_task_set_flow_detail_and_trigger_guard(self):
        source = Path('src/task/BaseWWTask.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        cls_node = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == 'BaseWWTask'
        )
        methods = [
            node for node in cls_node.body
            if isinstance(node, ast.FunctionDef) and node.name in ('_active_flow_step', 'set_flow_detail')
        ]
        self.assertEqual(2, len(methods))

        class FakeTrigger:
            pass

        dummy_cls = ast.ClassDef(
            name='DummyTask', bases=[], keywords=[], body=methods, decorator_list=[]
        )
        module = ast.Module(body=[dummy_cls], type_ignores=[])
        ast.fix_missing_locations(module)
        ns = {'TriggerTask': FakeTrigger}
        exec(compile(module, '<base-flow-detail>', 'exec'), ns)
        DummyTask = ns['DummyTask']

        # 1) 直接在自身步骤上更新、折叠空白并截断
        running_step = {'index': 1, 'label': '启动游戏', 'status': 'running', 'detail': '', 'substep': ''}
        task = DummyTask()
        task.info = {'步骤状态': [running_step]}
        task.executor = None
        task.set_flow_detail('  第一行\n  第二行   ' + 'x' * 150, substep='  子步骤\t1  ')
        self.assertEqual('子步骤 1', running_step['substep'])
        self.assertEqual(120, len(running_step['detail']))
        self.assertTrue(running_step['detail'].startswith('第一行 第二行 '))

        # 2) 子任务通过 executor.current_task 更新外层工作流步骤
        child = DummyTask()
        child.info = {}
        child.executor = SimpleNamespace(current_task=task)
        child.set_flow_detail('子任务状态更新')
        self.assertEqual('子任务状态更新', running_step['detail'])

        # 3) TriggerTask 不污染工作流步骤详情
        class DummyTrigger(DummyTask, FakeTrigger):
            pass

        trig = DummyTrigger()
        trig.info = {}
        trig.executor = SimpleNamespace(current_task=task)
        trig.set_flow_detail('后台触发器日志')
        self.assertEqual('子任务状态更新', running_step['detail'])


if __name__ == '__main__':
    unittest.main()
