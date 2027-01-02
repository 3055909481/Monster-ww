"""One-click user data export/import tab (configs + opt-in cloud login profiles)."""

import threading
from pathlib import Path

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QCheckBox, QFileDialog, QHBoxLayout, QLabel, QVBoxLayout

from Mon import Logger
from Mon.ui.qt.kit.buttons import Button
from Mon.ui.qt.kit.cards import Card
from Mon.ui.qt.kit.feedback import show_toast
from Mon.ui.qt.widget.CustomTab import CustomTab
from src import user_data_transfer as udt

logger = Logger.get_logger(__name__)


def resolve_working_dir(tab_file: Path) -> Path:
    """Resolve application working root from ``<working>/src/gui/UserDataTab.{py,pyd}``."""
    path = Path(tab_file).resolve()
    stem = path.stem.split('.')[0]
    if stem == 'UserDataTab' and path.parent.name == 'gui' and path.parent.parent.name == 'src':
        return path.parents[2]
    for parent in path.parents:
        if (parent / 'main.py').is_file() or (parent / 'configs').is_dir() or (parent / 'cache').is_dir():
            return parent
    return path.parent


def resolve_data_dirs(working: Path) -> tuple[dict[str, Path], Path]:
    """Map logical archive roots to real runtime storage directories."""
    import config as app_config

    config_dir = Path(app_config.CONFIG_FOLDER)
    if not config_dir.is_absolute():
        config_dir = (working / config_dir).resolve()
    appdata_root = config_dir.parent
    dir_map: dict[str, Path] = {
        'configs': config_dir,
        'cloud_profiles': appdata_root / 'cloud_profiles',
        'cache/playwright': working / 'cache' / 'playwright',
    }
    legacy_profiles = working / 'data' / 'cloud_profiles'
    if legacy_profiles.is_dir():
        try:
            same = legacy_profiles.resolve() == dir_map['cloud_profiles'].resolve()
        except OSError:
            same = False
        if not same:
            dir_map['data/cloud_profiles'] = legacy_profiles
    else:
        # Map legacy archive entries directly into the active runtime profile directory on fresh installs.
        dir_map['data/cloud_profiles'] = dir_map['cloud_profiles']
    return dir_map, appdata_root / 'backups'


class UserDataTab(CustomTab):
    icon = 'download'
    nav_section = 'game'
    add_after_default_tabs = True

    _status_ready = Signal(str)
    _export_done = Signal(bool, str, str)
    _import_done = Signal(bool, str, str)

    def __init__(self):
        super().__init__()
        self.tr_name = self.tr('数据备份')
        self._busy = False
        root = QVBoxLayout()
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        card = Card(self)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        title = QLabel(self.tr('Export / Import User Data'))
        title.setStyleSheet('font-size: 16px; font-weight: 600;')
        lay.addWidget(title)

        self.include_login_cb = QCheckBox(
            self.tr('Include cloud login state (cookies / per-account profiles, off by default)')
        )
        self.include_login_cb.setChecked(False)
        lay.addWidget(self.include_login_cb)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.export_button = Button(self.tr('Export Config'), icon='download', variant='primary', parent=card)
        self.import_button = Button(self.tr('Import Config'), icon='share', parent=card)
        self.export_button.clicked.connect(self._export)
        self.import_button.clicked.connect(self._import)
        btn_row.addWidget(self.export_button)
        btn_row.addWidget(self.import_button)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        self.status_label = QLabel(self.tr('Scanning data directories...'))
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)

        root.addWidget(card)
        root.addStretch(1)
        self.vBoxLayout.addLayout(root)

        self._status_ready.connect(self.status_label.setText)
        self._export_done.connect(self._on_export_done)
        self._import_done.connect(self._on_import_done)
        QTimer.singleShot(0, self._refresh_status)

    @property
    def name(self):
        return self.tr_name

    def _working_dir(self) -> Path:
        return resolve_working_dir(Path(__file__))

    def _data_dirs(self) -> tuple[dict[str, Path], Path]:
        return resolve_data_dirs(self._working_dir())

    def _set_busy(self, busy: bool):
        self._busy = busy
        self.export_button.setEnabled(not busy)
        self.import_button.setEnabled(not busy)

    def _refresh_status(self):
        dir_map, _ = self._data_dirs()

        def _scan():
            counts = []
            for rel, base in dir_map.items():
                if base.is_dir():
                    is_login = rel in udt.LOGIN_DIRS
                    n = 0
                    try:
                        for p in base.rglob('*'):
                            if not p.is_file():
                                continue
                            if is_login and udt._is_transient_login_path(p.relative_to(base)):
                                continue
                            n += 1
                    except OSError:
                        pass
                    counts.append(self.tr('{name}: {count} files').format(name=rel, count=n))
            body = '\n  '.join(counts) if counts else self.tr('(No user data found)')
            text = (
                self.tr('Exportable data directories:')
                + '\n  ' + body
                + '\n\n'
                + self.tr('Current data is backed up automatically before import; restart the app after importing.')
            )
            try:
                self._status_ready.emit(text)
            except RuntimeError:
                pass

        threading.Thread(target=_scan, name='UserDataScan', daemon=True).start()

    def _export(self):
        if self._busy:
            return
        dest, _ = QFileDialog.getSaveFileName(
            self, self.tr('Export User Data'), 'appruntime-userdata.zip', 'Zip (*.zip)',
        )
        if not dest:
            return
        working = self._working_dir()
        dir_map, _ = self._data_dirs()
        include_login = self.include_login_cb.isChecked()
        self._set_busy(True)

        def _run():
            try:
                stats = udt.export_config(
                    working, Path(dest), include_login=include_login, dir_map=dir_map,
                )
                skipped = stats.get('skipped') or []
                if skipped:
                    msg = self.tr('Exported {count} files ({skipped} skipped) to {name}').format(
                        count=stats.get('files', 0), skipped=len(skipped), name=Path(dest).name,
                    )
                    try:
                        self._export_done.emit(True, 'warning', msg)
                    except RuntimeError:
                        pass
                else:
                    msg = self.tr('Exported {count} files to {name}').format(
                        count=stats.get('files', 0), name=Path(dest).name,
                    )
                    try:
                        self._export_done.emit(True, 'success', msg)
                    except RuntimeError:
                        pass
            except Exception as error:
                logger.error('user data export failed', error)
                try:
                    self._export_done.emit(False, 'danger', self.tr('Export failed: {error}').format(error=error))
                except RuntimeError:
                    pass

        threading.Thread(target=_run, name='UserDataExport', daemon=True).start()

    def _on_export_done(self, _ok: bool, tone: str, message: str):
        self._set_busy(False)
        show_toast(self, message, tone=tone)

    def _import(self):
        if self._busy:
            return
        src, _ = QFileDialog.getOpenFileName(
            self, self.tr('Import User Data'), '', 'Zip (*.zip)',
        )
        if not src:
            return
        working = self._working_dir()
        dir_map, backup_parent = self._data_dirs()
        include_login = self.include_login_cb.isChecked()
        self._set_busy(True)

        def _run():
            try:
                stats = udt.import_config(
                    working, Path(src), include_login=include_login,
                    dir_map=dir_map, backup_parent=backup_parent,
                )
                skipped = stats.get('skipped') or []
                if skipped:
                    msg = self.tr('Imported {count} files ({skipped} skipped; backup: {backup})').format(
                        count=stats.get('files', 0), skipped=len(skipped), backup=stats.get('backup', ''),
                    )
                    try:
                        self._import_done.emit(True, 'warning', msg)
                    except RuntimeError:
                        pass
                else:
                    msg = self.tr('Imported {count} files. Please restart the app.').format(
                        count=stats.get('files', 0),
                    )
                    try:
                        self._import_done.emit(True, 'success', msg)
                    except RuntimeError:
                        pass
            except Exception as error:
                logger.error('user data import failed', error)
                try:
                    self._import_done.emit(False, 'danger', self.tr('Import failed: {error}').format(error=error))
                except RuntimeError:
                    pass

        threading.Thread(target=_run, name='UserDataImport', daemon=True).start()

    def _on_import_done(self, ok: bool, tone: str, message: str):
        self._set_busy(False)
        if ok:
            self._refresh_status()
        show_toast(self, message, tone=tone)
