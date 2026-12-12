"""Shared Qt dialogs for obtaining a KuroBBS token via web login or SMS OTP."""

import threading

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout

from Mon.ui.qt.kit.buttons import Button
from Mon.ui.qt.kit.inputs import ComboBox
from Mon.ui.qt.kit.labels import Label
from src.endgame.kurobbs import capture_kurobbs_web_token, login_kurobbs_sms


class KuroSmsLoginDialog(QDialog):
    """Exchange phone number + unconsumed SMS OTP for a KuroBBS token."""

    _done = Signal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('短信验证码获取库街区 Token')
        self.setMinimumWidth(440)
        self.login_result = None
        self._done.connect(self._on_finished)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.addWidget(Label(
            '1. 先在库街区网页版（推荐）或 App 点击「获取验证码」，但不要在库街区输入；\n'
            '2. 在下方填入手机号与验证码一键换取 Token（软件不会保存手机号和验证码）。',
            role='caption', word_wrap=True,
        ))

        layout.addWidget(QLabel('登录通道'))
        self.mode_combo = ComboBox()
        self.mode_combo.addItem('网页端 H5（推荐，不顶手机 App）', userData='h5')
        self.mode_combo.addItem('App 端（会顶掉手机库街区登录）', userData='android')
        layout.addWidget(self.mode_combo)

        layout.addWidget(QLabel('手机号'))
        self.mobile_edit = QLineEdit()
        self.mobile_edit.setPlaceholderText('输入库街区绑定的手机号')
        layout.addWidget(self.mobile_edit)

        layout.addWidget(QLabel('短信验证码'))
        self.code_edit = QLineEdit()
        self.code_edit.setPlaceholderText('输入收到的 6 位短信验证码')
        layout.addWidget(self.code_edit)

        self.status_label = Label('', role='caption', word_wrap=True)
        layout.addWidget(self.status_label)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_btn = Button('取消')
        self.cancel_btn.clicked.connect(lambda *_: self.reject())
        buttons.addWidget(self.cancel_btn)
        self.submit_btn = Button('获取 Token', icon='check', variant='primary')
        self.submit_btn.clicked.connect(lambda *_: self._start_login())
        buttons.addWidget(self.submit_btn)
        layout.addLayout(buttons)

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
                self._done.emit(res, None)
            except Exception as err:  # noqa: BLE001
                self._done.emit(None, str(err))

        threading.Thread(target=work, daemon=True).start()

    def _on_finished(self, result, error):
        self._set_busy(False)
        if error:
            self.status_label.setText(f'获取失败: {error}')
            return
        self.login_result = result
        self.accept()


class KuroWebCaptureDialog(QDialog):
    """Launch official www.kurobbs.com in a browser window and capture token on login."""

    _done = Signal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('网页登录获取库街区 Token')
        self.setMinimumWidth(420)
        self.login_result = None
        self._cancel_event = threading.Event()
        self._done.connect(self._on_finished)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        self.status_label = Label(
            '正在打开库街区官网，请在弹出的浏览器窗口中完成扫码或短信登录，登录成功后将自动捕获 Token 并关闭窗口。',
            role='caption', word_wrap=True,
        )
        layout.addWidget(self.status_label)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_btn = Button('取消', icon='x')
        self.cancel_btn.clicked.connect(lambda *_: self._cancel())
        buttons.addWidget(self.cancel_btn)
        layout.addLayout(buttons)

        def work():
            try:
                res = capture_kurobbs_web_token(cancel_event=self._cancel_event)
                self._done.emit(res, None)
            except Exception as err:  # noqa: BLE001
                self._done.emit(None, str(err))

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
