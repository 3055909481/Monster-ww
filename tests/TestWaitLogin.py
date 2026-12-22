import unittest

from src.task.BaseWWTask import BaseWWTask, LOGIN_CLICK_SETTLE_TIME, LOGIN_TEXTS


class TextBox:
    def __init__(self, name):
        self.name = name


class FakeLoginTask:
    """Drives BaseWWTask.wait_login with scripted OCR frames.

    Each entry in frames is the list of TextBox returned by one ocr() call,
    so a frame sequence like [[login], []] simulates a login button that
    disappears while the game's own auto login is running (#1356).
    """

    def __init__(self, frames):
        self.frames = list(frames)
        self.logged_in = False
        self.debug = False
        self.clicked = []
        self.slept = []

    def in_team_and_world(self):
        return False

    def handle_monthly_card(self):
        return False

    def find_one(self, *args, **kwargs):
        return None

    def handle_game_update_restart(self, texts=None):
        # Scripted frames never contain the update-restart dialog.
        return False

    def box_of_screen(self, *args, **kwargs):
        return args

    def ocr(self, log=False):
        return self.frames.pop(0) if self.frames else []

    def find_boxes(self, texts, boundary=None, match=None):
        if not texts:
            return None
        if match == LOGIN_TEXTS:
            return [b for b in texts
                    if 'log' in b.name.lower() or '登录' in b.name or '登入' in b.name] or None
        if match == "+86":
            return [b for b in texts if '+86' in b.name] or None
        return None

    def click(self, target, after_sleep=0):
        self.clicked.append([b.name for b in target])

    def sleep(self, timeout):
        self.slept.append(timeout)

    def log_info(self, *args, **kwargs):
        pass

    def tr(self, message):
        return message

    def log_debug(self, *args, **kwargs):
        pass


class TestWaitLogin(unittest.TestCase):

    def test_transient_login_button_is_not_clicked(self):
        # Global server auto login: the login button disappears by itself,
        # clicking it would pop up the account/password dialog (#1356).
        task = FakeLoginTask(frames=[[TextBox('Log In')], []])

        result = BaseWWTask.wait_login(task)

        self.assertFalse(result)
        self.assertEqual(task.clicked, [])
        self.assertEqual(task.slept, [LOGIN_CLICK_SETTLE_TIME])

    def test_persistent_login_button_is_clicked(self):
        # No saved credentials: the login button stays, so it must be clicked.
        task = FakeLoginTask(frames=[[TextBox('Log In')], [TextBox('Log In')]])

        result = BaseWWTask.wait_login(task)

        self.assertFalse(result)
        self.assertEqual(task.clicked, [['Log In']])

    def test_no_click_and_no_settle_when_phone_login_is_already_shown(self):
        # +86 phone login present on the first frame: the pre-existing guard
        # must skip both the click and the settle wait entirely.
        task = FakeLoginTask(frames=[[TextBox('登录'), TextBox('+86 手机号')]])

        result = BaseWWTask.wait_login(task)

        self.assertFalse(result)
        self.assertEqual(task.clicked, [])
        self.assertEqual(task.slept, [])

    def test_no_click_when_phone_login_appears_after_settle(self):
        # CN phone-number login screen (+86) must never be auto clicked,
        # even when it only shows up on the confirmation frame.
        task = FakeLoginTask(frames=[[TextBox('登录')],
                                     [TextBox('登录'), TextBox('+86 手机号')]])

        result = BaseWWTask.wait_login(task)

        self.assertFalse(result)
        self.assertEqual(task.clicked, [])

    def test_resource_download_complete_clicks_confirm_without_restart_flag(self):
        task = object.__new__(BaseWWTask)
        task._login_restart_detected = False
        task._update_restart_pending = False
        clicked = []
        confirm_box = TextBox('确认')

        def fake_find_boxes(texts, boundary=None, match=None):
            if match is BaseWWTask._RESOURCE_DOWNLOAD_COMPLETE_TEXT:
                return [TextBox('资源下载已完成，可进入游戏')]
            if match == ["确认", "確認", "Confirm"]:
                return [confirm_box]
            return None

        task.find_boxes = fake_find_boxes
        task.box_of_screen = lambda *a, **kw: a
        task.log_info = lambda *a, **kw: None
        task.tr = lambda msg: msg
        task.click = lambda target, after_sleep=0: clicked.append((target, after_sleep))

        self.assertTrue(task.handle_resource_download_complete(texts=[TextBox('资源下载已完成，可进入游戏'), confirm_box]))
        self.assertEqual(clicked, [(confirm_box, 1.5)])
        self.assertFalse(task._login_restart_detected)
        self.assertFalse(task._update_restart_pending)

    def test_resource_download_complete_falls_back_to_button_center(self):
        task = object.__new__(BaseWWTask)
        clicked = []

        def fake_find_boxes(texts, boundary=None, match=None):
            if match is BaseWWTask._RESOURCE_DOWNLOAD_COMPLETE_TEXT:
                return [TextBox('资源下载已完成，可进入游戏')]
            return None

        task.find_boxes = fake_find_boxes
        task.box_of_screen = lambda *a, **kw: a
        task.log_info = lambda *a, **kw: None
        task.tr = lambda msg: msg
        task.click = lambda x, y, after_sleep=0: clicked.append((x, y, after_sleep))

        self.assertTrue(task.handle_resource_download_complete(texts=[TextBox('资源下载已完成，可进入游戏')]))
        self.assertEqual(clicked, [(0.66, 0.65, 1.5)])

    def test_wait_login_handles_resource_download_complete(self):
        task = FakeLoginTask(frames=[[TextBox('资源下载已完成，可进入游戏'), TextBox('确认')]])
        handled = []
        task.handle_resource_download_complete = lambda texts=None: (handled.append(texts), True)[1]

        result = BaseWWTask.wait_login(task)

        self.assertFalse(result)
        self.assertTrue(task.login_screen_visible)
        self.assertEqual(len(handled), 1)

    def test_wait_login_ignores_download_complete_hint_as_start_game(self):
        task = FakeLoginTask(frames=[[TextBox('下载完成后即可进入游戏')]])
        orig_find_boxes = task.find_boxes

        def find_boxes(texts, boundary=None, match=None):
            if boundary == 'bottom_right' and isinstance(match, list) and '开始游戏' in match:
                return [TextBox('下载完成后即可进入游戏')]
            return orig_find_boxes(texts, boundary=boundary, match=match)

        task.find_boxes = find_boxes
        result = BaseWWTask.wait_login(task)
        self.assertFalse(result)
        self.assertEqual(task.clicked, [])


if __name__ == "__main__":
    unittest.main()
