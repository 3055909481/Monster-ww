"""Shared Qt dialogs for obtaining a KuroBBS token via web login or SMS OTP."""

import threading

from PySide6.QtCore import Signal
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
