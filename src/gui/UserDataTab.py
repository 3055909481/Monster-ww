"""One-click user data export/import tab (configs + opt-in cloud login profiles)."""

from pathlib import Path

from PySide6.QtWidgets import QCheckBox, QFileDialog, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from Mon import Logger
from Mon.ui.qt.kit.buttons import Button
from Mon.ui.qt.kit.cards import Card
from Mon.ui.qt.kit.feedback import show_toast
from Mon.ui.qt.widget.CustomTab import CustomTab
from src import user_data_transfer as udt

logger = Logger.get_logger(__name__)


def resolve_working_dir(tab_file: Path) -> Path:
    """Resolve application working root from ``<working>/src/gui/UserDataTab.py``."""
    path = Path(tab_file).resolve()
    if path.name == 'UserDataTab.py' and path.parent.name == 'gui' and path.parent.parent.name == 'src':
        return path.parents[2]
    for parent in path.parents:
        if (parent / 'configs').is_dir() or (parent / 'cache').is_dir():
            return parent
    return path.parent


class UserDataTab(CustomTab):
    icon = 'download'
    nav_section = 'game'
    add_after_default_tabs = True

    def __init__(self):
        super().__init__()
        self.tr_name = '数据备份'
        root = QVBoxLayout()
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        card = Card(self)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        title = QLabel('导出 / 导入用户数据')
        title.setStyleSheet('font-size: 16px; font-weight: 600;')
        lay.addWidget(title)

        self.include_login_cb = QCheckBox('包含云鸣潮登录态（Cookie / 独立账号配置，默认不导出）')
        self.include_login_cb.setChecked(False)
        lay.addWidget(self.include_login_cb)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.export_button = Button('导出配置', icon='download', variant='primary', parent=card)
        self.import_button = Button('导入配置', icon='share', parent=card)
        self.export_button.clicked.connect(self._export)
        self.import_button.clicked.connect(self._import)
        btn_row.addWidget(self.export_button)
        btn_row.addWidget(self.import_button)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)

        root.addWidget(card)
        root.addStretch(1)
        self.vBoxLayout.addLayout(root)
        self._refresh_status()

    @property
    def name(self):
        return self.tr_name

    def _working_dir(self) -> Path:
        return resolve_working_dir(Path(__file__))

    def _refresh_status(self):
        working = self._working_dir()
        counts = []
        for rel in (*udt.CONFIG_DIRS, *udt.LOGIN_DIRS):
            base = working / rel
            if base.is_dir():
                n = sum(1 for p in base.rglob('*') if p.is_file())
                counts.append(f'{rel}: {n} 个文件')
        self.status_label.setText(
            '当前可导出的数据目录：\n  ' + ('\n  '.join(counts) if counts else '（暂无用户数据）')
            + '\n\n导入前会自动备份当前数据；跨盘导入已支持安全替换，完成后建议重启应用。'
        )

    def _export(self):
        dest, _ = QFileDialog.getSaveFileName(
            self, '导出用户数据', 'appruntime-userdata.zip', 'Zip (*.zip)',
        )
        if not dest:
            return
        try:
            stats = udt.export_config(
                self._working_dir(), Path(dest),
                include_login=self.include_login_cb.isChecked(),
            )
            show_toast(self, f"已导出 {stats.get('files', 0)} 个文件到 {Path(dest).name}", tone='success')
        except Exception as error:
            logger.error('user data export failed', error)
            show_toast(self, f'导出失败：{error}', tone='error')

    def _import(self):
        src, _ = QFileDialog.getOpenFileName(
            self, '导入用户数据', '', 'Zip (*.zip)',
        )
        if not src:
            return
        try:
            stats = udt.import_config(
                self._working_dir(), Path(src),
                include_login=self.include_login_cb.isChecked(),
            )
            self._refresh_status()
            show_toast(self, f"已导入 {stats.get('files', 0)} 个文件，建议重启应用", tone='success')
        except Exception as error:
            logger.error('user data import failed', error)
            show_toast(self, f'导入失败：{error}', tone='error')
