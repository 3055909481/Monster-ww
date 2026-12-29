"""Shared Qt dialogs for obtaining a KuroBBS token via web login or SMS OTP."""

import threading

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QLineEdit

from Mon.ui.qt.kit.dialogs import Dialog
from Mon.ui.qt.kit.inputs import ComboBox
from Mon.ui.qt.kit.labels import Label
from src.endgame.kurobbs import capture_kurobbs_web_token, login_kurobbs_sms


class KuroSmsLoginDialog(Dialog):
    """Exchange phone number + unconsumed SMS OTP for a KuroBBS token."""

    _done = Signal(object, object)

    def __init__(self, parent=None):
        super().__init__(
            parent,
            '短信验证码获取库街区 Token',
            message=(
                '1. 先在库街区网页版（推荐）或 App 点击「获取验证码」，但不要在库街区输入；\n'
                '2. 在下方填入手机号与验证码一键换取 Token（软件不会保存手机号和验证码）。'
            ),
            ok_text='获取 Token',
            cancel_text='取消',
            width=460,
        )
        self.login_result = None
        self._closed = False
        self._done.connect(self._on_finished)

        self.body.addWidget(Label('登录通道', role='secondary', parent=self.panel))
        self.mode_combo = ComboBox(parent=self.panel)
        self.mode_combo.addItem('网页端 H5（推荐，不顶手机 App）', userData='h5')
        self.mode_combo.addItem('App 端（会顶掉手机库街区登录）', userData='android')
        self.body.addWidget(self.mode_combo)

        self.body.addWidget(Label('手机号', role='secondary', parent=self.panel))
        self.mobile_edit = QLineEdit(self.panel)
        self.mobile_edit.setPlaceholderText('输入库街区绑定的手机号')
        self.body.addWidget(self.mobile_edit)

        self.body.addWidget(Label('短信验证码', role='secondary', parent=self.panel))
        self.code_edit = QLineEdit(self.panel)
        self.code_edit.setPlaceholderText('输入收到的 6 位短信验证码')
        self.body.addWidget(self.code_edit)

        self.status_label = Label('', role='caption', parent=self.panel, word_wrap=True)
        self.body.addWidget(self.status_label)

        self.submit_btn = self.ok_button
        self.cancel_btn = self.cancel_button

    def accept(self):
        self._start_login()

    def _set_busy(self, busy):
        for btn in (self.submit_btn, self.cancel_btn):
            btn.setEnabled(not busy)

    def _start_login(self):
        mobile = self.mobile_edit.text().strip()
        code = self.code_edit.text().strip()
        source = self.mode_combo.currentData() or 'h5'
        self._set_busy(True)
        self.status_label.setText('正在验证并获取库街区 Token...')

        def work():
            try:
                res = login_kurobbs_sms(mobile, code, source=source)
                if not self._closed:
                    try:
                        self._done.emit(res, None)
                    except RuntimeError:
                        pass
            except Exception as err:  # noqa: BLE001
                if not self._closed:
                    try:
                        self._done.emit(None, str(err))
                    except RuntimeError:
                        pass

        threading.Thread(target=work, daemon=True).start()

    def reject(self):
        self._closed = True
        super().reject()

    def _on_finished(self, result, error):
        if self._closed:
            return
        self._set_busy(False)
        if error:
            self.status_label.setText(f'获取失败: {error}')
            return
        self.login_result = result
        self._closed = True
        super().accept()


class KuroWebCaptureDialog(Dialog):
    """Launch official www.kurobbs.com in a browser window and capture token on login."""

    _done = Signal(object, object)

    def __init__(self, parent=None):
        super().__init__(
            parent,
            '网页登录获取库街区 Token',
            message='正在打开库街区官网，请在弹出的浏览器窗口中完成扫码或短信登录，登录成功后将自动捕获 Token 并关闭窗口。',
            ok_text='确定',
            cancel_text='取消',
            width=440,
        )
        self.login_result = None
        self._cancel_event = threading.Event()
        self._done.connect(self._on_finished)

        self.ok_button.setVisible(False)
        self.cancel_btn = self.cancel_button
        self.status_label = Label('', role='caption', parent=self.panel, word_wrap=True)
        self.body.addWidget(self.status_label)

        def work():
            try:
                res = capture_kurobbs_web_token(cancel_event=self._cancel_event)
                if self._cancel_event.is_set():
                    return
                try:
                    self._done.emit(res, None)
                except RuntimeError:
                    pass
            except Exception as err:  # noqa: BLE001
                if self._cancel_event.is_set():
                    return
                try:
                    self._done.emit(None, str(err))
                except RuntimeError:
                    pass

        threading.Thread(target=work, daemon=True).start()

    def _cancel(self):
        self._cancel_event.set()
        self.reject()

    def reject(self):
        self._cancel_event.set()
        super().reject()

    def _on_finished(self, result, error):
        if self._cancel_event.is_set():
            return
        if error:
            self.status_label.setText(f'获取失败: {error}')
            return
        self.login_result = result
        self.accept()


class CloudLoginDialog(Dialog):
    """Open Cloud game with an account's isolated profile and save cookies/session."""

    _poll_done = Signal(int, object)

    def __init__(self, account_key, config_folder, display_name='', parent=None):
        super().__init__(
            parent,
            f'云鸣潮登录 · {display_name or account_key}',
            message=(
                '已使用该账号独立浏览器配置打开云鸣潮官网（mc.kurogames.com/cloud）。\n'
                '请在弹出的浏览器窗口中完成登录，确认进入云鸣潮界面后点击「已完成登录并保存」'
                '（或直接关闭浏览器窗口），Cookie 与登录态将自动持久化保存。'
            ),
            ok_text='已完成登录并保存',
            cancel_text='取消',
            width=480,
        )
        self.account_key = account_key
        self.config_folder = config_folder
        self.saved = False
        self._proc = None
        self._profile_dir = ''
        self._channel = ''
        self._cookie_count = 0
        self._domains = []
        self._polling = False
        self._closed = False

        self.status_label = Label('正在启动浏览器…', role='caption', parent=self.panel, word_wrap=True)
        self.body.addWidget(self.status_label)
        self._poll_done.connect(self._on_poll_done)

        self._timer = QTimer(self)
        self._timer.setInterval(1500)
        self._timer.timeout.connect(self._tick)

        from src.cloud_compat import open_cloud_login_browser
        try:
            self._proc, self._profile_dir, self._channel = open_cloud_login_browser(
                account_key, config_folder=config_folder
            )
            self.status_label.setText('浏览器已打开，等待登录云鸣潮…')
            self._timer.start()
        except Exception as err:  # noqa: BLE001
            self.status_label.setText(f'启动浏览器失败：{err}')
            self.ok_button.setEnabled(False)

    def _tick(self):
        if self._closed or self._proc is None:
            return
        if self._proc.poll() is not None:
            self._timer.stop()
            self._finish_save()
            return
        if self._polling:
            return
        self._polling = True
        profile_dir = self._profile_dir
        proc = self._proc

        def work():
            count, domains = 0, []
            try:
                from src.cloud_compat import poll_cloud_cookies_via_cdp
                count, domains = poll_cloud_cookies_via_cdp(profile_dir, proc)
            except Exception:
                count, domains = 0, []
            if self._closed:
                return
            try:
                self._poll_done.emit(count, domains)
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _on_poll_done(self, count, domains):
        self._polling = False
        if self._closed:
            return
        if count > 0:
            self._cookie_count = count
            self._domains = list(domains or ())
            self.status_label.setText(
                f'已检测到云鸣潮相关 Cookie（{count} 条），确认登录后可点击「已完成登录并保存」。'
            )

    def _finish_save(self):
        if self._closed:
            return
        self._closed = True
        self._timer.stop()
        from src.cloud_compat import (
            close_cloud_login_browser, poll_cloud_cookies_via_cdp, save_cloud_session_meta,
        )
        if self._proc is not None and self._proc.poll() is None:
            count, domains = poll_cloud_cookies_via_cdp(self._profile_dir, self._proc)
            if count > self._cookie_count:
                self._cookie_count = count
                self._domains = list(domains or ())
            close_cloud_login_browser(self._proc, profile_dir=self._profile_dir)
        save_cloud_session_meta(
            self.account_key,
            config_folder=self.config_folder,
            cookie_count=self._cookie_count,
            browser=self._channel,
            domains=self._domains,
        )
        self.saved = True
        super().accept()

    def accept(self):
        self._finish_save()

    def reject(self):
        if not self._closed:
            self._closed = True
            self._timer.stop()
            from src.cloud_compat import close_cloud_login_browser
            close_cloud_login_browser(self._proc, profile_dir=self._profile_dir)
        super().reject()
