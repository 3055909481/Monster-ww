"""AST 校验 Mon.Logger 调用签名，并回归验证 CustomFlowTask 异常恢复与 esc_world_confirm 退本恢复。"""
import ast
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.Labels import Labels
from src.task.BaseWWTask import BaseWWTask
from src.task.CustomFlowTask import CustomFlowTask
from src.task.routine.FlowSteps import DEFAULT_FLOW_NAME, FLOW_SELECTOR, FlowStepStore


SRC_ROOT = pathlib.Path(__file__).resolve().parents[1] / 'src'


class TestMonLoggerUsage(unittest.TestCase):

    def test_no_printf_multi_arg_calls_on_mon_logger(self):
        """Mon.Logger.debug/info/warning/critical 仅接受 1 个消息参数，禁止 printf 多参调用。"""
        violations = []
        for py_path in sorted(SRC_ROOT.rglob('*.py')):
            text = py_path.read_text(encoding='utf-8', errors='replace')
            if not (('Logger' in text and 'get_logger' in text) or 'self.logger' in text):
                continue
            tree = ast.parse(text, filename=str(py_path))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                    continue
                meth = node.func.attr
                if meth not in ('debug', 'info', 'warning', 'warn', 'error', 'critical'):
                    continue
                target = ast.unparse(node.func.value)
                if target not in ('logger', 'self.logger', '_logger', 'log'):
                    continue
                if meth == 'error':
                    bad_kw = [k.arg for k in node.keywords if k.arg != 'exception']
                    if (
                        len(node.args) > 2
                        or (len(node.args) == 2 and any(k.arg == 'exception' for k in node.keywords))
                        or bad_kw
                        or (
                            len(node.args) == 2
                            and isinstance(node.args[0], ast.Constant)
                            and isinstance(node.args[0].value, str)
                            and '%s' in node.args[0].value
                        )
                    ):
                        violations.append(f'{py_path}:{node.lineno}: {ast.unparse(node)}')
                else:
                    if len(node.args) > 1 or node.keywords:
                        violations.append(f'{py_path}:{node.lineno}: {ast.unparse(node)}')

        self.assertEqual(violations, [], f'Found invalid Mon.Logger calls:\n' + '\n'.join(violations))

    def test_custom_flow_post_step_failure_ensure_main_error_continues(self):
        """run_task 步骤失败且随后的 ensure_main 也抛错时，不能因 Logger.debug 参数错误而崩溃。"""
        with tempfile.TemporaryDirectory() as folder:
            steps = [
                {'id': 'run_task', 'enabled': True, 'params': {'任务': '梦幻游园（周常乐园）'}},
                {'id': 'exit_app', 'enabled': True, 'params': {}},
            ]
            FlowStepStore(folder).save({DEFAULT_FLOW_NAME: steps})
            runner = CustomFlowTask.__new__(CustomFlowTask)
            runner.config = {FLOW_SELECTOR: DEFAULT_FLOW_NAME}
            runner._executor = SimpleNamespace(config_folder=folder, get_all_tasks=lambda: [])
            runner.tr = lambda s: s
            runner.log_info = Mock()
            runner.log_warning = Mock()
            runner.log_error = Mock()
            runner.info_set = Mock()
            runner.screenshot = Mock()
            runner._game_window_connected = Mock(return_value=True)
            runner.ensure_main = Mock(side_effect=RuntimeError('Please start in game world and in team!'))

            executed = []

            def run_step(step_id, params):
                executed.append(step_id)
                if step_id == 'run_task':
                    raise RuntimeError('Garden task timed out after 30 minutes')

            runner._run_step_with_restart_retry = Mock(side_effect=run_step)
            with patch('src.task.CustomFlowTask.WWOneTimeTask.run', Mock()), \
                 patch('src.schedule_runtime.scheduled_plan_for', return_value=None):
                CustomFlowTask.run(runner)

            self.assertEqual(executed, ['run_task', 'exit_app'])
            self.assertEqual(runner.results[0][1], 'failed')
            self.assertEqual(runner.results[1][1], 'success')


class TestEscWorldConfirmRecovery(unittest.TestCase):

    def _make_task(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task.send_key = Mock()
        task.click = Mock()
        task.click_dialog_right_button = Mock()
        task.find_one = Mock(return_value=None)
        task.in_realm = Mock(return_value=True)
        task.exit_challenge_failed_screen = Mock(return_value=False)
        task.close_revive_popup = Mock(return_value=True)
        return task

    def test_succeeds_on_first_wait_without_retry(self):
        task = self._make_task()
        confirm = SimpleNamespace(name=Labels.confirm_btn_hcenter_vcenter)
        task.wait_feature = Mock(return_value=confirm)
        task.wait_in_team_and_world = Mock(return_value=True)

        task.esc_world_confirm()

        task.click.assert_called_once_with(confirm, after_sleep=2)
        task.wait_in_team_and_world.assert_called_once_with(time_out=25, raise_if_not_found=False)
        task.exit_challenge_failed_screen.assert_not_called()

    def test_recovers_via_challenge_failed_screen_after_first_wait(self):
        task = self._make_task()
        confirm = SimpleNamespace(name=Labels.confirm_btn_hcenter_vcenter)
        task.wait_feature = Mock(return_value=confirm)
        task.wait_in_team_and_world = Mock(side_effect=[False, True])
        task.exit_challenge_failed_screen = Mock(return_value=True)

        task.esc_world_confirm()

        task.exit_challenge_failed_screen.assert_called_once()
        self.assertEqual(task.wait_in_team_and_world.call_count, 2)
        self.assertEqual(task.wait_in_team_and_world.call_args_list[1].kwargs, {'time_out': 60})

    def test_reclicks_gray_confirm_exit_button_with_relative_x(self):
        task = self._make_task()
        first_confirm = SimpleNamespace(name=Labels.confirm_btn_hcenter_vcenter)
        gray_confirm = SimpleNamespace(name='gray_confirm_exit_button')
        task.wait_feature = Mock(return_value=first_confirm)
        task.find_one = Mock(return_value=gray_confirm)
        task.wait_in_team_and_world = Mock(side_effect=[False, True])

        task.esc_world_confirm()

        self.assertEqual(task.click.call_count, 2)
        self.assertEqual(task.click.call_args_list[1].kwargs, {'relative_x': -1, 'after_sleep': 2})
        self.assertEqual(task.wait_in_team_and_world.call_args_list[1].kwargs, {'time_out': 60})


if __name__ == '__main__':
    unittest.main()
