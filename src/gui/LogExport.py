"""「导出日志」的弹窗: 选遇到的问题 → 导出到「下载」文件夹并选中。打包在 src/log_export.py。"""
import os
import threading

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QCheckBox, QGridLayout, QHBoxLayout, QPlainTextEdit

from Mon import Logger
from Mon.ui.qt.kit.dialogs import Dialog
from Mon.ui.qt.kit.feedback import show_toast
from Mon.ui.qt.kit.inputs import ComboBox
from Mon.ui.qt.kit.labels import Label
from Mon.ui.qt.kit.options import OptionCard
from src.log_export import DAYS, KINDS, ExportPlan, build_export, recent_runs, run_label, runs_folder

logger = Logger.get_logger(__name__)

COLUMNS = 2


class LogExportDialog(Dialog):
    def __init__(self, parent, runs=None, root=None):
        super().__init__(parent, '导出日志', ok_text='导出', cancel_text='取消', width=600)
        self.root = root
        if runs is None:
            folder = runs_folder() or os.path.join(root or os.getcwd(), 'logs', 'axis_runs')
            runs = recent_runs(folder)
        self.runs = runs
        self.kind = KINDS[0]

        self.body.addWidget(Label('遇到了什么问题?', 'strong'))
        grid = QGridLayout()
        grid.setSpacing(8)
        self.cards = {}
        for i, kind in enumerate(KINDS):
            card = OptionCard(kind.title, kind.hint)
            card.clicked.connect(lambda key=kind.key: self.select_kind(key))
            grid.addWidget(card, i // COLUMNS, i % COLUMNS)
            self.cards[kind.key] = card
        for column in range(COLUMNS):
            grid.setColumnStretch(column, 1)
        self.body.addLayout(grid)

        self.note_edit = QPlainTextEdit()
        self.note_edit.setPlaceholderText('怎么出的问题? 比如「第 2 圈绯雪没放大招, 站着不动」(可以不填)')
        self.note_edit.setFixedHeight(72)
        self.note_edit.setTabChangesFocus(True)
        self.body.addWidget(self.note_edit)

        self.run_label = Label('哪一局')
        self.run_combo = ComboBox([run_label(run) for run in self.runs])
        self.frames_check = QCheckBox('带上画面')
        self.frames_check.setChecked(True)
        self.no_run_label = Label('没有跑轴记录。在「任务设置」打开「跑轴记录」再打一局, 更容易查出原因。', 'secondary',
                                  word_wrap=True)
        run_row = QHBoxLayout()
        run_row.setSpacing(10)
        run_row.addWidget(self.run_label)
        run_row.addWidget(self.run_combo, 1)
        run_row.addWidget(self.frames_check)
        self.body.addLayout(run_row)
        self.body.addWidget(self.no_run_label)

        self.days_combo = ComboBox([text for _, text in DAYS])
        self.size_label = Label('', 'secondary')
        self.size_label.setToolTip('账号、特征码和通知设置里的密钥都会打码或去掉')
        days_row = QHBoxLayout()
        days_row.setSpacing(10)
        days_row.addWidget(Label('时间'))
        days_row.addWidget(self.days_combo)
        days_row.addStretch(1)
        days_row.addWidget(self.size_label)
        self.body.addLayout(days_row)

        self.run_combo.currentIndexChanged.connect(self._sync)
        self.days_combo.currentIndexChanged.connect(self._sync)
        self.frames_check.toggled.connect(self._sync)
        self.select_kind(self.kind.key)

    def select_kind(self, key):
        self.kind = next(kind for kind in KINDS if kind.key == key)
        for card_key, card in self.cards.items():
            card.set_selected(card_key == key)
        self._sync()

    def plan(self):
        index = self.run_combo.currentIndex()
        run = self.runs[index] if self.kind.run and 0 <= index < len(self.runs) else None
        return ExportPlan(self.kind, DAYS[max(0, self.days_combo.currentIndex())][0], run, root=self.root)

    def note(self):
        return self.note_edit.toPlainText().strip()

    def with_frames(self):
        return self.frames_check.isChecked()

    def _sync(self, *_args):
        plan = self.plan()
        has_runs = bool(self.runs)
        self.run_label.setVisible(self.kind.run and has_runs)
        self.run_combo.setVisible(self.kind.run and has_runs)
        self.frames_check.setVisible(self.kind.run and has_runs and plan.frames_bytes > 0)
        self.no_run_label.setVisible(self.kind.run and not has_runs)
        self.size_label.setText(f'约 {max(0.1, plan.total_bytes(self.with_frames()) / 1e6):.1f} MB')


class LogExportJob(QObject):
    """后台打包, 打完回界面线程弹提示、在文件夹里选中。"""

    done = Signal(object)

    def __init__(self, button, dest_dir=None):
        super().__init__(button)
        self.button = button
        self.dest_dir = dest_dir
        self.text = button.text()
        self.done.connect(self._on_done)

    def start(self, plan, note, with_frames):
        self.button.setEnabled(False)
        self.button.setText('导出中…')
        threading.Thread(target=self._run, args=(plan, note, with_frames), name='log_export', daemon=True).start()

    def _run(self, plan, note, with_frames):
        try:
            from Mon.util.file import get_downloads_folder
            result = build_export(plan, self.dest_dir or get_downloads_folder(), note, with_frames)
        except Exception as e:
            logger.error('log export failed', e)
            result = e
        try:
            self.done.emit(result)
        except RuntimeError:
            pass  # 窗口已经关了

    def _on_done(self, result):
        self.button.setText(self.text)
        self.button.setEnabled(True)
        if isinstance(result, Exception):
            show_toast(self.button, str(result) or type(result).__name__, title='日志没导出来', tone='danger',
                       duration=8000)
        else:
            size = os.path.getsize(result) / 1e6
            show_toast(self.button, f'{os.path.basename(result)}  {size:.1f} MB, 已在文件夹里选中, 把它发出去就行。',
                       title='日志导出好了', tone='success', duration=10000)
            from Mon.util.explorer import reveal_in_explorer
            reveal_in_explorer(result)
        self.deleteLater()


def open_dialog(button):
    """config 的 log_export 指这里; button 是点的那个「导出日志」按钮(日志页或连接弹窗里的)。"""
    dialog = LogExportDialog(button)
    try:
        if not dialog.exec():
            return None
        plan, note, with_frames = dialog.plan(), dialog.note(), dialog.with_frames()
    finally:
        dialog.deleteLater()
    job = LogExportJob(button)
    job.start(plan, note, with_frames)
    return job
