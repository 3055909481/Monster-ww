import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.task.MouseResetTask import MouseResetTask


class FakeHandler:

    def __init__(self):
        self.posts = []

    def post(self, task, delay=0, remove_existing=False, skip_if_running=False):
        if remove_existing:
            self.posts = [post for post in self.posts if post[0] != task]
        self.posts.append((task, delay))
        return True

    def pop(self):
        return self.posts.pop(0)[0]


class TestMouseResetTask(unittest.TestCase):

    def make_task(self):
        task = MouseResetTask(MagicMock(), None)
        task._handler = FakeHandler()
        task._enabled = True
        task.config = {}
        return task

    def test_run_keeps_only_one_callback(self):
        task = self.make_task()

        task.run()
        task.run()

        self.assertEqual(len(task.handler.posts), 1)

    def test_disabled_callback_stops_and_run_restarts_after_enable(self):
        task = self.make_task()
        task.run()
        callback = task.handler.pop()

        task.disable()
        callback()
        self.assertEqual(len(task.handler.posts), 0)

        task.enable()
        self.assertEqual(len(task.handler.posts), 1)

    def test_callback_continues_while_enabled(self):
        task = self.make_task()
        task.run()
        callback = task.handler.pop()

        win32api = SimpleNamespace(GetCursorPos=MagicMock(return_value=(100, 100)))
        with patch.dict('sys.modules', {'win32api': win32api}):
            callback()

        self.assertEqual(len(task.handler.posts), 1)
        self.assertEqual(task.handler.posts[0][1], 0.002)

    def test_browser_mode_does_not_start_loop(self):
        task = self.make_task()
        task.executor.device_manager.get_preferred_device.return_value = {'device': 'browser'}

        task.run()

        self.assertEqual(len(task.handler.posts), 0)

    def test_non_background_interaction_auto_disables(self):
        class PynputInteraction:
            pass

        class PyDirectInteraction:
            pass

        class ForegroundPostMessageInteraction:
            pass

        for cls in (PynputInteraction, PyDirectInteraction, ForegroundPostMessageInteraction):
            with self.subTest(interaction=cls.__name__):
                task = self.make_task()
                task.executor.device_manager.get_preferred_device.return_value = {'device': 'windows'}
                task.executor.device_manager.config = {}
                task.executor.interaction = cls()
                task.run()
                self.assertEqual(len(task.handler.posts), 0)

    def test_preferred_device_non_postmessage_auto_disables(self):
        task = self.make_task()
        task.executor.device_manager.get_preferred_device.return_value = {
            'device': 'windows',
            'interaction': 'Pynput',
        }
        task.executor.device_manager.config = {}

        task.run()
        self.assertEqual(len(task.handler.posts), 0)

    def test_postmessage_background_mode_still_runs(self):
        class PostMessageInteraction:
            pass

        task = self.make_task()
        task.executor.device_manager.get_preferred_device.return_value = {
            'device': 'windows',
            'interaction': 'PostMessage',
        }
        task.executor.device_manager.config = {'pc_interaction': 'PostMessage'}
        task.executor.interaction = PostMessageInteraction()

        task.run()
        self.assertEqual(len(task.handler.posts), 1)

    def test_auto_disable_switch_off_allows_non_background_mode(self):
        class PynputInteraction:
            pass

        task = self.make_task()
        task.config = {'Auto Disable in Non-Background Mode': False}
        task.executor.device_manager.get_preferred_device.return_value = {
            'device': 'windows',
            'interaction': 'Pynput',
        }
        task.executor.interaction = PynputInteraction()

        task.run()
        self.assertEqual(len(task.handler.posts), 1)

    def test_real_framework_interaction_classes_contract(self):
        from Mon.device.interaction_methods.post_message import PostMessageInteraction
        from Mon.device.interaction_methods.pydirect import PyDirectInteraction
        from Mon.device.interaction_methods.pynput import PynputInteraction

        task = self.make_task()
        task.executor.device_manager.get_preferred_device.return_value = {'device': 'windows'}
        task.executor.device_manager.config = {}

        task.executor.interaction = PostMessageInteraction.__new__(PostMessageInteraction)
        self.assertTrue(task._is_background_mode())

        for cls in (PynputInteraction, PyDirectInteraction):
            with self.subTest(cls=cls.__name__):
                task.executor.interaction = cls.__new__(cls)
                self.assertFalse(task._is_background_mode())


if __name__ == '__main__':
    unittest.main()
