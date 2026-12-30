"""Fixed timeline combat axis switch and JSON config store (default OFF).

Controlled by ``Cloud Game`` -> ``Enable Combat Axis`` (default ``False``).
Reads ``<config_dir>/combat_axis.json`` (overridable via ``APP_CONFIG_DIR``).
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping

from Mon import Logger

logger = Logger.get_logger(__name__)

CONFIG_GROUP = 'Cloud Game'
ENABLE_KEY = 'Enable Combat Axis'
FILE_NAME = 'combat_axis.json'


def _config_dir() -> str:
    base = os.environ.get('APP_CONFIG_DIR')
    if base:
        return base
    try:
        from Mon.util.config import Config
        from Mon.util.file import get_relative_path
        return get_relative_path(Config.config_folder)
    except Exception:
        return os.path.join(os.getcwd(), 'configs')


def axis_store_path() -> str:
    return os.path.join(_config_dir(), FILE_NAME)


def _axis_enabled_in(global_config) -> bool:
    if global_config is None:
        return False
    try:
        cloud = global_config.get_config(CONFIG_GROUP)
    except Exception as error:
        logger.debug(f'axis settings read failed: {error}')
        return False
    if not isinstance(cloud, Mapping):
        return False
    return bool(cloud.get(ENABLE_KEY, False))


def axis_enabled() -> bool:
    """Return True only when ``Cloud Game`` -> ``Enable Combat Axis`` is explicitly enabled."""
    try:
        from Mon import og
    except Exception as error:
        logger.debug(f'axis settings import failed: {error}')
        return False
    sources = (
        getattr(getattr(og, 'executor', None), 'global_config', None),
        getattr(og, 'global_config', None),
        getattr(getattr(og, 'device_manager', None), 'global_config', None),
    )
    for source in sources:
        if source is not None and _axis_enabled_in(source):
            return True
    return False


def mode_for_task(task) -> str:
    name = type(task).__name__ if task is not None else ''
    if name in ('FarmEchoTask',):
        return 'combat_4c'
    if name in ('TowerTask', 'MatrixTask', 'WastesTask'):
        return 'tower'
    return 'daily'


def load_axis_store(path: str | None = None) -> dict:
    from src.task import CombatAxis as axis

    target = path or axis_store_path()
    if os.path.isfile(target):
        try:
            with open(target, 'r', encoding='utf-8') as stream:
                data = json.load(stream)
            if isinstance(data, dict):
                return axis.normalize_store(data) if hasattr(axis, 'normalize_store') else data
        except Exception as error:
            logger.warning(f'combat_axis.json load failed, falling back to default preset: {error}')
    default_store = axis.default_store() if hasattr(axis, 'default_store') else {
        'version': 1, 'active': 'default',
        'modes': {'combat_4c': 'default', 'daily': 'default', 'tower': 'default'},
        'presets': [],
    }
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, 'w', encoding='utf-8') as stream:
            json.dump(default_store, stream, ensure_ascii=False, indent=2)
    except OSError as error:
        logger.debug(f'combat_axis.json default write skipped: {error}')
    return default_store
