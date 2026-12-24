"""Browser capture settings, per-account profile isolation, and per-task limits for cloud input."""

import hashlib
import logging
import os
import re
import time
from time import monotonic

from Mon import og

logger = logging.getLogger(__name__)

MAIN_LIMIT = 3
MAIN_WINDOW = 15.0
BACK_LIMIT = 5
BACK_WINDOW = 10.0
RESOLUTIONS = {'1920x1080': (1920, 1080), '1600x900': (1600, 900), '1280x720': (1280, 720)}
DEFAULT_CLOUD_PROFILE = os.path.join('cache', 'playwright')
_SAFE_PROFILE_RE = re.compile(r'[^A-Za-z0-9._-]+')


def _settings():
    if og.global_config is None:
        return {}
    return og.global_config.get_config('Cloud Game')


def compat_enabled():
    return _settings().get('Compat Mode') is True


def apply_browser_settings(browser):
    settings = _settings()
    if settings.get('Enable Cloud Game') is False:
        # DeviceManager already holds this dictionary when Globals runs, before discovery.
        browser.clear()
        return
    resolution = RESOLUTIONS.get(settings.get('Screen Resolution'))
    if resolution:
        browser['resolution'] = resolution


def safe_cloud_profile_name(account_key):
    """Turn an account key into a portable, collision-free folder name."""
    key = str(account_key or '').strip()
    base = _SAFE_PROFILE_RE.sub('_', key).strip('._')[:60] or 'account'
    digest = hashlib.sha256(key.encode('utf-8')).hexdigest()[:8]
    return f'{base}-{digest}'


def cloud_profile_dir_for_account(account_key, config_folder=None):
    """Return persistent per-account Chromium profile path outside working/cache/."""
    key = str(account_key or '').strip()
    if not key:
        return DEFAULT_CLOUD_PROFILE
    folder = config_folder
    if not folder:
        app_cfg = getattr(og, 'config', None)
        if isinstance(app_cfg, dict):
            folder = app_cfg.get('config_folder')
    if folder:
        parent = os.path.dirname(os.path.abspath(folder))
        root = os.path.join(parent, 'cloud_profiles')
    else:
        root = os.path.join('data', 'cloud_profiles')
    target = os.path.join(root, safe_cloud_profile_name(key))
    os.makedirs(target, exist_ok=True)
    return target


def close_cloud_browser(device_manager):
    """Safely close the current browser capture session without touching PC clients."""
    if device_manager is None:
        return False
    capture_method = getattr(device_manager, 'capture_method', None)
    if capture_method is None:
        return False
    close_fn = getattr(capture_method, 'close', None)
    if not callable(close_fn):
        return False
    try:
        close_fn()
    except Exception as error:
        logger.warning(f'close_cloud_browser failed: {error}')
        return False
    try:
        device_manager.capture_method = None
    except Exception:
        pass
    return True


def switch_cloud_browser_profile(device_manager, account_key, config_folder=None, force_restart=False):
    """Switch browser_config['user_data_dir'] to the account's isolated profile and restart if needed.

    Returns True when the browser was (re)started, False when reusing the already-active profile.
    """
    if device_manager is None:
        raise RuntimeError('Device manager is not ready; cannot switch cloud browser profile.')
    browser_cfg = getattr(device_manager, 'browser_config', None)
    if not isinstance(browser_cfg, dict):
        browser_cfg = {}
        device_manager.browser_config = browser_cfg

    target_dir = cloud_profile_dir_for_account(account_key, config_folder=config_folder)
    current_dir = browser_cfg.get('user_data_dir')
    capture_method = getattr(device_manager, 'capture_method', None)
    is_connected = False
    if capture_method is not None and getattr(capture_method, 'page', None) is not None:
        conn_fn = getattr(capture_method, 'connected', None)
        is_connected = bool(conn_fn()) if callable(conn_fn) else True

    if not force_restart and current_dir == target_dir and is_connected:
        return False

    if capture_method is not None:
        close_cloud_browser(device_manager)
        time.sleep(1.5)

    browser_cfg['user_data_dir'] = target_dir
    logger.info(f'switching cloud browser profile to {target_dir}')
    device_manager.do_start()
    return True


class BackBrake:
    def __init__(self):
        self._times = []
        self._main_times = []
        self.warned = False

    def start_return(self):
        self._main_times.clear()

    def allow(self, returning_to_main):
        # Expire old attempts even during a single long login. Loading screens
        # can absorb the first few presses before a real menu appears.
        now = monotonic()
        self._times = [t for t in self._times if now - t < BACK_WINDOW]
        self._main_times = [t for t in self._main_times if now - t < MAIN_WINDOW]
        if len(self._times) >= BACK_LIMIT or (returning_to_main and len(self._main_times) >= MAIN_LIMIT):
            return False
        if returning_to_main:
            self._main_times.append(now)
        self._times.append(now)
        self.warned = False
        return True
