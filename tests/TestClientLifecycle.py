"""客户端优雅关闭逻辑单测：覆盖无窗口存活进程、按 PID 回退查窗与 _close_one_client 分支。"""

import unittest
from unittest.mock import patch

from src import client_lifecycle as cl
from src import device_selection_patch as dsp


class TestGracefulCloseClient(unittest.TestCase):
    def test_no_hwnd_and_pid_alive_returns_no_window(self):
        with patch.object(cl, 'find_hwnd_for_pid', return_value=0), \
                patch.object(cl, '_is_pid_running', return_value=True), \
                patch.object(cl, 'request_close') as req:
            self.assertEqual('no_window', cl.graceful_close_client(0, 1234, timeout=1.0))
            req.assert_not_called()

    def test_no_hwnd_and_pid_gone_returns_closed(self):
        with patch.object(cl, 'find_hwnd_for_pid', return_value=0), \
                patch.object(cl, '_is_pid_running', return_value=False), \
                patch.object(cl, 'request_close') as req:
            self.assertEqual('closed', cl.graceful_close_client(0, 1234, timeout=1.0))
            req.assert_not_called()

    def test_no_hwnd_falls_back_to_find_hwnd_for_pid(self):
        with patch.object(cl, 'find_hwnd_for_pid', return_value=456), \
                patch.object(cl, 'request_close', return_value=True) as req, \
                patch.object(cl, 'wait_window_gone', return_value=True):
            self.assertEqual('closed', cl.graceful_close_client(0, 1234, timeout=1.0))
            req.assert_called_once_with(456)

    def test_request_close_failed_while_pid_alive_returns_failed(self):
        with patch.object(cl, 'request_close', return_value=False), \
                patch.object(cl, '_pid_has_visible_window', return_value=False), \
                patch.object(cl, '_is_pid_running', return_value=True):
            self.assertEqual('failed', cl.graceful_close_client(456, 1234, timeout=1.0))


class TestCloseOneClientNoWindow(unittest.TestCase):
    EXE = r'D:\Games\CN\Client\Binaries\Win64\Client-Win64-Shipping.exe'

    def test_no_window_does_not_force_kill_by_default(self):
        with patch.object(cl, 'graceful_close_client', return_value='no_window'), \
                patch.object(cl, 'force_kill_client') as kill:
            dsp._close_one_client(0, 1234, self.EXE, timeout=10.0, allow_force=False)
            kill.assert_not_called()

    def test_no_window_force_kills_when_allowed(self):
        with patch.object(cl, 'graceful_close_client', return_value='no_window'), \
                patch.object(cl, 'force_kill_client', return_value=True) as kill:
            dsp._close_one_client(0, 1234, self.EXE, timeout=10.0, allow_force=True)
            kill.assert_called_once_with(1234)


if __name__ == '__main__':
    unittest.main()
