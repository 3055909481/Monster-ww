"""Ensure UI defaults to Simplified Chinese and load valid Qt .qm catalogs.

Two issues caused the Monster-ww Qt UI to display English by default:
1. ``Mon.ui.qt.common.config.UiConfig`` defaults an unconfigured ``language``
   to ``Language.AUTO``, which falls back to English on non-Chinese systems.
2. ``Mon/ui/qt/resources.py`` in the upstream framework package has corrupted
   resource offsets for ``:/i18n/zh_CN.qm``, ``ja_JP.qm``, and ``ko_KR.qm``,
   causing ``QTranslator.load("zh_CN", ":/i18n")`` to fail silently and fall
   back to English even on Simplified Chinese Windows.

This extension defaults unconfigured UI language to ``zh_CN`` and loads clean
``.qm`` catalogs bundled under ``i18n/qt/`` (falling back to framework disk
``.qm`` files and ``:/i18n``).
"""

from pathlib import Path

from Mon import Logger
from Mon.util.file import get_path_relative_to_exe
from Mon.util.i18n import get_language_fallbacks

logger = Logger.get_logger(__name__)

_INSTALLED = False
_ORIG_INSTALL_TRANSLATOR = None

_LOCALE_QM_CANDIDATES = {
    'zh_HK': ('zh_TW', 'zh_CN'),
    'zh_MO': ('zh_TW', 'zh_CN'),
    'zh_TW': ('zh_TW',),
    'zh_CN': ('zh_CN',),
    'zh_SG': ('zh_CN',),
    'zh': ('zh_CN',),
}


def _qt_i18n_dirs():
    import sys

    dirs = []
    try:
        exe_i18n = Path(get_path_relative_to_exe('i18n')) / 'qt'
        dirs.append(exe_i18n)
    except Exception:
        pass
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        mei_i18n = Path(meipass) / 'i18n' / 'qt'
        if mei_i18n not in dirs:
            dirs.append(mei_i18n)
    local_i18n = Path(__file__).resolve().parents[1] / 'i18n' / 'qt'
    if local_i18n not in dirs:
        dirs.append(local_i18n)
    try:
        import Mon.ui.qt as mon_qt
        pkg_i18n = Path(mon_qt.__file__).resolve().parent / 'i18n'
        if pkg_i18n not in dirs:
            dirs.append(pkg_i18n)
    except Exception:
        pass
    return dirs


def resolve_qt_qm_path(locale_name: str):
    """Return the first valid on-disk ``.qm`` Path matching *locale_name*."""
    canonical = (locale_name or '').replace('-', '_')
    if not canonical or canonical.startswith('en'):
        return None
    candidates = list(_LOCALE_QM_CANDIDATES.get(canonical, ()))
    for fb in get_language_fallbacks(canonical):
        if fb not in candidates:
            candidates.append(fb)
    if canonical.startswith('zh') and 'zh_CN' not in candidates and not any(
        canonical.startswith(p) for p in ('zh_TW', 'zh_HK', 'zh_MO')
    ):
        candidates.append('zh_CN')

    for directory in _qt_i18n_dirs():
        if not directory.is_dir():
            continue
        for code in candidates:
            qm = directory / f'{code}.qm'
            if qm.is_file():
                return qm
    return None


def ensure_default_chinese_ui(ui_config=None) -> bool:
    """Default unconfigured UI language to Simplified Chinese (``zh_CN``)."""
    from Mon.ui.qt.common.config import Language, cfg as default_cfg

    target = default_cfg if ui_config is None else ui_config
    data = target._read() if hasattr(target, '_read') else {}
    if not isinstance(data, dict):
        data = {}
    legacy_language = (data.get('MainWindow') or {}).get('Language')
    configured = data.get('language') or legacy_language
    if configured:
        return False
    target.language = Language.CHINESE_SIMPLIFIED
    return True


def _load_translator_for_locale(translator, locale) -> bool:
    locale_name = locale.name() if hasattr(locale, 'name') else str(locale)
    qm_path = resolve_qt_qm_path(locale_name)
    if qm_path is not None and translator.load(str(qm_path)):
        return True
    # Avoid known-broken zh_CN/ja_JP/ko_KR entries inside resources.py if disk lookup didn't run
    if locale_name.startswith('en'):
        return False
    return bool(translator.load(locale_name, ':/i18n'))


def _patched_install_translator(app):
    from PySide6.QtCore import QCoreApplication, QTranslator
    from Mon.ui.qt.common.config import cfg
    from Mon.ui.qt.util import app as qt_app_mod

    if qt_app_mod._translator is not None:
        app.removeTranslator(qt_app_mod._translator)
        qt_app_mod._translator.deleteLater()
        qt_app_mod._translator = None

    locale = cfg.language.value
    translator = QTranslator(app)
    if _load_translator_for_locale(translator, locale):
        app.installTranslator(translator)
        qt_app_mod._translator = translator
        logger.info(f"translator install success {locale}, {QCoreApplication.translate('MainWindow', 'Debug')}")
    else:
        translator.deleteLater()
        logger.info(f"No translation available for {locale}, falling back to English/default.")
    return locale


def install() -> bool:
    """Apply Chinese UI default and install resilient Qt ``.qm`` translator loader."""
    global _INSTALLED, _ORIG_INSTALL_TRANSLATOR
    if _INSTALLED:
        return True
    try:
        from Mon.ui.qt.util import app as qt_app_mod
    except Exception as exc:
        logger.warning('ui_i18n_patch skipped (Qt unavailable): %s', exc)
        return False

    ensure_default_chinese_ui()
    _ORIG_INSTALL_TRANSLATOR = qt_app_mod.install_translator
    qt_app_mod.install_translator = _patched_install_translator
    _INSTALLED = True
    return True
