"""Browser capture settings, per-account profile isolation, and per-task limits for cloud input."""

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from time import monotonic

from Mon import og

logger = logging.getLogger(__name__)

CLOUD_GAME_URL = 'https://mc.kurogames.com/cloud/#/'
CLOUD_SESSION_META = 'cloud_session.json'
MAIN_LIMIT = 3
MAIN_WINDOW = 15.0
BACK_LIMIT = 5
BACK_WINDOW = 10.0
RESOLUTIONS = {'1920x1080': (1920, 1080), '1600x900': (1600, 900), '1280x720': (1280, 720)}
# 'Cloud Game' -> 'Mouse Lock Mode' mapped onto the framework's browser key.
MOUSE_LOCK_MODES = {
    'Real Pointer Lock': 'real',
    'Absolute Coordinates': 'off',
    'Fake Lock (legacy)': 'fake',
}
DEFAULT_CLOUD_PROFILE = os.path.join('cache', 'playwright')
_SAFE_PROFILE_RE = re.compile(r'[^A-Za-z0-9._-]+')


def _settings():
    if og.global_config is None:
        return {}
    return og.global_config.get_config('Cloud Game')


def compat_enabled():
    return _settings().get('Compat Mode') is True


def pointer_lock_mode(settings):
    """The browser 'pointer_lock_mode' for these settings, or None to keep the framework default.

    A real lock makes the browser hide the system cursor for as long as it is held, so it is
    refused while the user asked to keep the cursor visible: granting it anyway would make that
    switch look broken.
    """
    mode = MOUSE_LOCK_MODES.get(settings.get('Mouse Lock Mode'))
    if mode == 'real' and settings.get('Hide System Cursor') is False:
        return 'off'
    return mode


def apply_browser_settings(browser):
    settings = _settings()
    if settings.get('Enable Cloud Game') is False:
        # DeviceManager already holds this dictionary when Globals runs, before discovery.
        browser.clear()
        return
    resolution = RESOLUTIONS.get(settings.get('Screen Resolution'))
    if resolution:
        browser['resolution'] = resolution
    mode = pointer_lock_mode(settings)
    if mode:
        browser['pointer_lock_mode'] = mode
    else:
        browser.pop('pointer_lock_mode', None)


def safe_cloud_profile_name(account_key):
    """Turn an account key into a portable, collision-free folder name."""
    key = str(account_key or '').strip()
    base = _SAFE_PROFILE_RE.sub('_', key).strip('._')[:60] or 'account'
    digest = hashlib.sha256(key.encode('utf-8')).hexdigest()[:8]
    return f'{base}-{digest}'


def cloud_profile_dir_for_account(account_key, config_folder=None, create=True):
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
    if create:
        os.makedirs(target, exist_ok=True)
    return target


def _load_cloud_session_meta(meta_path):
    if not os.path.isfile(meta_path):
        return {}
    try:
        with open(meta_path, 'r', encoding='utf-8') as stream:
            data = json.load(stream)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _write_cloud_session_meta(meta_path, payload):
    tmp = meta_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
    os.replace(tmp, meta_path)
    return meta_path


_CLOUD_PLAYTIME_IGNORE_RE = re.compile(
    r'封禁|已封|网络错误|错误码|预计等待|排队|当前排队',
    re.IGNORECASE,
)
_CLOUD_PLAYTIME_LABEL_RE = re.compile(
    r'(?:剩余可用时长|剩余可用时间|可用时长|可用时间|剩余时长|免费时长|畅玩时长|云游戏时长|总时长)'
    r'[:：\s]*(?:(\d+)\s*小时)?\s*(?:(\d+)\s*分钟?)?\s*(?:(\d+)\s*秒)?',
    re.IGNORECASE,
)
_CLOUD_PLAYTIME_COLON_RE = re.compile(
    r'(?:剩余可用时长|剩余可用时间|可用时长|可用时间|剩余时长|免费时长|畅玩时长|云游戏时长)'
    r'[:：\s]*(\d+):(\d{2})(?::(\d{2}))?',
    re.IGNORECASE,
)
_CLOUD_PLAYTIME_HM_RE = re.compile(
    r'(?:剩余可用时长|剩余可用时间|可用时长|可用时间|剩余时长|免费时长|畅玩时长)'
    r'[:：\s]*(?:(\d+)\s*h(?:ours?|rs?)?)?\s*(?:(\d+)\s*m(?:in(?:utes?)?)?)',
    re.IGNORECASE,
)


def format_cloud_remaining_time(minutes):
    """Format remaining cloud playtime minutes as concise Chinese text."""
    if minutes is None:
        return ''
    try:
        total = max(0, int(minutes))
    except (TypeError, ValueError):
        return ''
    if total == 0:
        return '0分钟'
    hours, mins = divmod(total, 60)
    if hours and mins:
        return f'{hours}小时{mins}分钟'
    if hours:
        return f'{hours}小时'
    return f'{mins}分钟'


def parse_cloud_remaining_time(text):
    """Parse Cloud game remaining available playtime from DOM or OCR text.

    Skips queue-wait lines and ban-duration notices to avoid false positives.
    Handles both single-line and adjacent label+value lines.
    Returns ``{'remaining_minutes': int, 'remaining_text': str}`` or ``None``.
    """
    raw = str(text or '').strip()
    if not raw:
        return None
    segments = [line.strip() for line in raw.splitlines() if line.strip()]
    candidates = []
    for i, seg in enumerate(segments):
        if _CLOUD_PLAYTIME_IGNORE_RE.search(seg):
            continue
        candidates.append(seg)
        if i + 1 < len(segments) and not _CLOUD_PLAYTIME_IGNORE_RE.search(segments[i + 1]):
            candidates.append(f'{seg} {segments[i + 1]}')
    for seg in candidates:
        m_colon = _CLOUD_PLAYTIME_COLON_RE.search(seg)
        if m_colon:
            hours = int(m_colon.group(1) or 0)
            mins = int(m_colon.group(2) or 0)
            secs = int(m_colon.group(3) or 0)
            total = hours * 60 + mins + (1 if hours == 0 and mins == 0 and secs > 0 else 0)
            if 0 <= total <= 100000:
                return {
                    'remaining_minutes': total,
                    'remaining_text': format_cloud_remaining_time(total),
                }
        m_zh = _CLOUD_PLAYTIME_LABEL_RE.search(seg)
        if m_zh and any(m_zh.group(i) for i in (1, 2, 3)):
            hours = int(m_zh.group(1) or 0)
            mins = int(m_zh.group(2) or 0)
            secs = int(m_zh.group(3) or 0)
            total = hours * 60 + mins + (1 if hours == 0 and mins == 0 and secs > 0 else 0)
            if 0 <= total <= 100000:
                return {
                    'remaining_minutes': total,
                    'remaining_text': format_cloud_remaining_time(total),
                }
        m_hm = _CLOUD_PLAYTIME_HM_RE.search(seg)
        if m_hm and any(m_hm.group(i) for i in (1, 2)):
            hours = int(m_hm.group(1) or 0)
            mins = int(m_hm.group(2) or 0)
            total = hours * 60 + mins
            if 0 <= total <= 100000:
                return {
                    'remaining_minutes': total,
                    'remaining_text': format_cloud_remaining_time(total),
                }
    return None


def _normalize_remaining_minutes(value):
    if value is None or value == '':
        return None
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return None
    return max(0, minutes)


def update_cloud_remaining_time(account_key, config_folder=None, *, remaining_minutes,
                                remaining_text='', source=''):
    """Persist the latest remaining cloud playtime without altering cookie state."""
    key = str(account_key or '').strip()
    if not key:
        return ''
    minutes = _normalize_remaining_minutes(remaining_minutes)
    if minutes is None:
        return ''
    profile_dir = cloud_profile_dir_for_account(key, config_folder=config_folder, create=True)
    meta_path = os.path.join(profile_dir, CLOUD_SESSION_META)
    existing = _load_cloud_session_meta(meta_path)
    now = datetime.now().isoformat(timespec='seconds')
    payload = dict(existing)
    payload['remaining_minutes'] = minutes
    payload['remaining_text'] = str(remaining_text or format_cloud_remaining_time(minutes))
    payload['playtime_updated_at'] = now
    payload['playtime_source'] = str(source or '')
    return _write_cloud_session_meta(meta_path, payload)


def save_cloud_session_meta(account_key, config_folder=None, *, cookie_count=0,
                            browser='', domains=()):
    """Persist metadata marking an account's cloud browser profile as saved (unverified)."""
    profile_dir = cloud_profile_dir_for_account(account_key, config_folder=config_folder, create=True)
    meta_path = os.path.join(profile_dir, CLOUD_SESSION_META)
    existing = _load_cloud_session_meta(meta_path)
    now = datetime.now().isoformat(timespec='seconds')
    rem_min = _normalize_remaining_minutes(existing.get('remaining_minutes'))
    payload = {
        'logged_in': True,
        'state': 'saved',
        'updated_at': now,
        'last_checked_at': '',
        'expired_at': '',
        'expired_reason': '',
        'cookie_count': max(0, int(cookie_count or 0)),
        'browser': str(browser or ''),
        'domains': list(dict.fromkeys(str(d) for d in (domains or ()) if d)),
        'remaining_minutes': rem_min,
        'remaining_text': str(existing.get('remaining_text') or (format_cloud_remaining_time(rem_min) if rem_min is not None else '')),
        'playtime_updated_at': str(existing.get('playtime_updated_at') or ''),
        'playtime_source': str(existing.get('playtime_source') or ''),
    }
    return _write_cloud_session_meta(meta_path, payload)


def mark_cloud_session_expired(account_key, config_folder=None, reason=''):
    """Mark an account's cloud browser session as expired without deleting its profile."""
    key = str(account_key or '').strip()
    if not key:
        return ''
    profile_dir = cloud_profile_dir_for_account(key, config_folder=config_folder, create=True)
    meta_path = os.path.join(profile_dir, CLOUD_SESSION_META)
    existing = _load_cloud_session_meta(meta_path)
    now = datetime.now().isoformat(timespec='seconds')
    rem_min = _normalize_remaining_minutes(existing.get('remaining_minutes'))
    payload = {
        'logged_in': False,
        'state': 'expired',
        'updated_at': str(existing.get('updated_at') or ''),
        'last_checked_at': now,
        'expired_at': now,
        'expired_reason': str(reason or ''),
        'cookie_count': max(0, int(existing.get('cookie_count') or 0)),
        'browser': str(existing.get('browser') or ''),
        'domains': list(dict.fromkeys(str(d) for d in (existing.get('domains') or ()) if d)),
        'remaining_minutes': rem_min,
        'remaining_text': str(existing.get('remaining_text') or (format_cloud_remaining_time(rem_min) if rem_min is not None else '')),
        'playtime_updated_at': str(existing.get('playtime_updated_at') or ''),
        'playtime_source': str(existing.get('playtime_source') or ''),
    }
    return _write_cloud_session_meta(meta_path, payload)


def mark_cloud_session_valid(account_key, config_folder=None, *, cookie_count=None,
                             browser=None, domains=None, remaining_minutes=None,
                             remaining_text=None, playtime_source=None):
    """Mark an account's cloud browser session as valid and refresh its check timestamp."""
    key = str(account_key or '').strip()
    if not key:
        return ''
    profile_dir = cloud_profile_dir_for_account(key, config_folder=config_folder, create=True)
    meta_path = os.path.join(profile_dir, CLOUD_SESSION_META)
    existing = _load_cloud_session_meta(meta_path)
    now = datetime.now().isoformat(timespec='seconds')
    eff_count = existing.get('cookie_count') if cookie_count is None else cookie_count
    eff_browser = existing.get('browser') if browser is None else browser
    eff_domains = existing.get('domains') if domains is None else domains
    if remaining_minutes is not None:
        eff_rem = _normalize_remaining_minutes(remaining_minutes)
        eff_rem_text = str(remaining_text or format_cloud_remaining_time(eff_rem))
        eff_pt_at = now
        eff_pt_src = str(playtime_source or '')
    else:
        eff_rem = _normalize_remaining_minutes(existing.get('remaining_minutes'))
        eff_rem_text = str(existing.get('remaining_text') or (format_cloud_remaining_time(eff_rem) if eff_rem is not None else ''))
        eff_pt_at = str(existing.get('playtime_updated_at') or '')
        eff_pt_src = str(existing.get('playtime_source') or '')
    payload = {
        'logged_in': True,
        'state': 'valid',
        'updated_at': str(existing.get('updated_at') or now),
        'last_checked_at': now,
        'expired_at': '',
        'expired_reason': '',
        'cookie_count': max(0, int(eff_count or 0)),
        'browser': str(eff_browser or ''),
        'domains': list(dict.fromkeys(str(d) for d in (eff_domains or ()) if d)),
        'remaining_minutes': eff_rem,
        'remaining_text': eff_rem_text,
        'playtime_updated_at': eff_pt_at,
        'playtime_source': eff_pt_src,
    }
    return _write_cloud_session_meta(meta_path, payload)


def cloud_session_status(account_key, config_folder=None):
    """Read whether ``account_key`` has a saved Cloud game browser session."""
    key = str(account_key or '').strip()
    if not key:
        return {
            'has_session': False,
            'state': 'none',
            'verified': False,
            'expired': False,
            'profile_dir': '',
            'updated_at': '',
            'last_checked_at': '',
            'expired_at': '',
            'expired_reason': '',
            'cookie_count': 0,
            'browser': '',
            'remaining_minutes': None,
            'remaining_text': '',
            'playtime_updated_at': '',
            'playtime_source': '',
        }
    profile_dir = cloud_profile_dir_for_account(key, config_folder=config_folder, create=False)
    meta_path = os.path.join(profile_dir, CLOUD_SESSION_META)
    updated_at = ''
    last_checked_at = ''
    expired_at = ''
    expired_reason = ''
    cookie_count = 0
    browser = ''
    remaining_minutes = None
    remaining_text = ''
    playtime_updated_at = ''
    playtime_source = ''
    meta_logged_in = False
    meta_state = ''
    data = _load_cloud_session_meta(meta_path)
    if data:
        meta_logged_in = bool(data.get('logged_in'))
        meta_state = str(data.get('state') or '').strip().lower()
        updated_at = str(data.get('updated_at') or '')
        last_checked_at = str(data.get('last_checked_at') or '')
        expired_at = str(data.get('expired_at') or '')
        expired_reason = str(data.get('expired_reason') or '')
        cookie_count = max(0, int(data.get('cookie_count') or 0))
        browser = str(data.get('browser') or '')
        remaining_minutes = _normalize_remaining_minutes(data.get('remaining_minutes'))
        remaining_text = str(
            data.get('remaining_text')
            or (format_cloud_remaining_time(remaining_minutes) if remaining_minutes is not None else '')
        )
        playtime_updated_at = str(data.get('playtime_updated_at') or '')
        playtime_source = str(data.get('playtime_source') or '')

    cookie_files = (
        os.path.join(profile_dir, 'Default', 'Network', 'Cookies'),
        os.path.join(profile_dir, 'Default', 'Cookies'),
    )
    has_cookie_db = False
    for path in cookie_files:
        try:
            if os.path.isfile(path) and os.path.getsize(path) > 0:
                has_cookie_db = True
                if not updated_at:
                    updated_at = datetime.fromtimestamp(
                        os.path.getmtime(path)
                    ).isoformat(timespec='seconds')
                break
        except OSError:
            continue

    if meta_state == 'expired':
        state = 'expired'
    elif meta_state == 'valid':
        state = 'valid'
    elif meta_state == 'saved' or meta_logged_in or has_cookie_db:
        state = 'saved'
    else:
        state = 'none'

    return {
        'has_session': state in ('valid', 'saved', 'expired'),
        'state': state,
        'verified': state == 'valid',
        'expired': state == 'expired',
        'profile_dir': profile_dir,
        'updated_at': updated_at,
        'last_checked_at': last_checked_at,
        'expired_at': expired_at,
        'expired_reason': expired_reason,
        'cookie_count': cookie_count,
        'browser': browser,
        'remaining_minutes': remaining_minutes,
        'remaining_text': remaining_text,
        'playtime_updated_at': playtime_updated_at,
        'playtime_source': playtime_source,
    }


def clear_cloud_session(account_key, config_folder=None):
    """Remove an account's saved Cloud game profile and session metadata."""
    key = str(account_key or '').strip()
    if not key:
        return False
    profile_dir = cloud_profile_dir_for_account(key, config_folder=config_folder, create=False)
    if not os.path.exists(profile_dir):
        return False
    if _is_cloud_profile_busy(profile_dir):
        return False
    shutil.rmtree(profile_dir, ignore_errors=True)
    meta_path = os.path.join(profile_dir, CLOUD_SESSION_META)
    if os.path.isfile(meta_path):
        try:
            os.unlink(meta_path)
        except OSError:
            pass
    return not os.path.exists(profile_dir)


def find_cloud_browser_executable():
    """Find installed Edge/Chrome executable matching BrowserCaptureMethod channel order."""
    candidates = [
        ('msedge', (
            os.path.join(os.environ.get('ProgramFiles(x86)', ''), 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
            os.path.join(os.environ.get('ProgramFiles', ''), 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
            os.path.join(os.environ.get('LocalAppData', ''), 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
        )),
        ('chrome', (
            os.path.join(os.environ.get('ProgramFiles', ''), 'Google', 'Chrome', 'Application', 'chrome.exe'),
            os.path.join(os.environ.get('ProgramFiles(x86)', ''), 'Google', 'Chrome', 'Application', 'chrome.exe'),
            os.path.join(os.environ.get('LocalAppData', ''), 'Google', 'Chrome', 'Application', 'chrome.exe'),
        )),
    ]
    for channel, paths in candidates:
        for path in paths:
            if path and os.path.isfile(path):
                return path, channel
    for channel, cmd in (('msedge', 'msedge'), ('chrome', 'chrome')):
        found = shutil.which(cmd)
        if found:
            return found, channel
    return None, ''


def open_cloud_login_browser(account_key, config_folder=None, url=CLOUD_GAME_URL):
    """Open a visible Edge/Chrome window bound to the account's isolated cloud profile."""
    exe, channel = find_cloud_browser_executable()
    if not exe:
        raise RuntimeError('未检测到可用的 Edge/Chrome 浏览器，请先安装 Microsoft Edge 或 Google Chrome。')
    profile_dir = cloud_profile_dir_for_account(account_key, config_folder=config_folder, create=True)
    port_file = os.path.join(profile_dir, 'DevToolsActivePort')
    try:
        os.remove(port_file)
    except FileNotFoundError:
        pass
    try:
        from Mon.device.browser_cdp import build_args
        switches = build_args([], headless=False)
    except ImportError:
        switches = [
            '--no-first-run',
            '--no-default-browser-check',
            '--edge-skip-compat-layer-relaunch',
            '--password-store=basic',
            '--use-mock-keychain',
            '--disable-features=ThirdPartyStoragePartitioning,DestroyProfileOnBrowserClose',
        ]
    args = [
        exe,
        *switches,
        '--remote-debugging-port=0',
        f'--user-data-dir={profile_dir}',
        url,
    ]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return proc, profile_dir, channel


def poll_cloud_cookies_via_cdp(profile_dir, proc):
    """Best-effort query of Kuro cloud cookies over CDP. Returns ``(count, domains)``."""
    if not profile_dir or proc is None or proc.poll() is not None:
        return 0, []
    port_file = os.path.join(profile_dir, 'DevToolsActivePort')
    if not os.path.isfile(port_file):
        return 0, []
    try:
        import urllib.request
        from websockets.sync.client import connect as ws_connect
    except Exception:
        return 0, []
    try:
        with open(port_file, 'r', encoding='utf-8') as stream:
            lines = [line.strip() for line in stream.read().splitlines() if line.strip()]
        if not lines:
            return 0, []
        port = int(lines[0])
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/json/list', timeout=2) as resp:
            targets = json.loads(resp.read().decode('utf-8', errors='replace'))
        page_ws = next(
            (t.get('webSocketDebuggerUrl') for t in (targets or [])
             if isinstance(t, dict) and t.get('type') == 'page' and t.get('webSocketDebuggerUrl')),
            None,
        )
        if not page_ws:
            return 0, []
        with ws_connect(page_ws, open_timeout=2, close_timeout=1) as ws:
            ws.send(json.dumps({'id': 1, 'method': 'Network.getAllCookies'}))
            deadline = monotonic() + 2.0
            while monotonic() < deadline:
                raw = ws.recv(timeout=1.0)
                msg = json.loads(raw)
                if isinstance(msg, dict) and msg.get('id') == 1:
                    cookies = (msg.get('result') or {}).get('cookies') or []
                    matched = [
                        c for c in cookies
                        if isinstance(c, dict)
                        and ('kurogames.com' in str(c.get('domain') or '').lower()
                             or 'kurogame.com' in str(c.get('domain') or '').lower())
                    ]
                    domains = sorted({
                        str(c.get('domain') or '').lstrip('.')
                        for c in matched if c.get('domain')
                    })
                    return len(matched), domains
    except Exception:
        return 0, []
    return 0, []


def _graceful_close_via_cdp(profile_dir, proc):
    """Send CDP Browser.close so Chromium flushes Cookies and Local Storage cleanly."""
    if not profile_dir:
        return False
    port_file = os.path.join(profile_dir, 'DevToolsActivePort')
    if not os.path.isfile(port_file):
        return False
    try:
        import urllib.request
        from websockets.sync.client import connect as ws_connect
    except Exception:
        return False
    try:
        with open(port_file, 'r', encoding='utf-8') as stream:
            lines = [line.strip() for line in stream.read().splitlines() if line.strip()]
        if not lines:
            return False
        port = int(lines[0])
        ws_url = f'ws://127.0.0.1:{port}{lines[1]}' if len(lines) >= 2 and lines[1].startswith('/') else ''
        if not ws_url:
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/json/version', timeout=2) as resp:
                    ver = json.loads(resp.read().decode('utf-8', errors='replace'))
                if isinstance(ver, dict):
                    ws_url = str(ver.get('webSocketDebuggerUrl') or '')
            except Exception:
                ws_url = ''
        if not ws_url:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/json/list', timeout=2) as resp:
                targets = json.loads(resp.read().decode('utf-8', errors='replace'))
            ws_url = next(
                (t.get('webSocketDebuggerUrl') for t in (targets or [])
                 if isinstance(t, dict) and t.get('type') == 'page' and t.get('webSocketDebuggerUrl')),
                '',
            )
        if not ws_url:
            return False
        with ws_connect(ws_url, open_timeout=2, close_timeout=1) as ws:
            ws.send(json.dumps({'id': 1, 'method': 'Browser.close'}))
        proc.wait(timeout=8)
        return proc.poll() is not None
    except Exception:
        return proc.poll() is not None


def _graceful_close_via_wm_close(proc):
    """Post WM_CLOSE to top-level windows owned by proc.pid on Windows."""
    if os.name != 'nt':
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        target_pid = int(getattr(proc, 'pid', 0) or 0)
        if target_pid <= 0:
            return False
        wm_close = 0x0010
        found = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def enum_cb(hwnd, _lparam):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == target_pid and user32.IsWindowVisible(hwnd):
                found.append(hwnd)
            return True

        user32.EnumWindows(enum_cb, 0)
        if not found:
            return False
        for hwnd in found:
            user32.PostMessageW(hwnd, wm_close, 0, 0)
        proc.wait(timeout=5)
        return proc.poll() is not None
    except Exception:
        return proc.poll() is not None


def close_cloud_login_browser(proc, profile_dir=None):
    """Gracefully stop the login browser so Chromium flushes cookies/storage to disk."""
    if proc is None or proc.poll() is not None:
        return
    if _graceful_close_via_cdp(profile_dir, proc):
        return
    if proc.poll() is not None:
        return
    if _graceful_close_via_wm_close(proc):
        return
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


_CLOUD_EXPIRED_PAGE_RE = re.compile(
    r'获取验证码|短信验证码|请输入手机号|请输入验证码|密码登录|扫码登录|请先登录',
    re.IGNORECASE,
)
_CLOUD_AUTH_KEY_RE = re.compile(
    r'(?:token|auth|user|uid|session|login|account|ticket|sid|passport|sso|access|jwt)',
    re.IGNORECASE,
)
_CLOUD_PROBE_JS = (
    '(() => {'
    '  const keys = [];'
    '  const empty = new Set(["", "null", "undefined", "{}", "[]"]);'
    '  for (const store of [window.localStorage, window.sessionStorage]) {'
    '    try {'
    '      for (let i = 0; i < store.length; i++) {'
    '        const k = store.key(i);'
    '        const v = String(store.getItem(k) ?? "").trim();'
    '        if (k && !empty.has(v)) keys.push(k);'
    '      }'
    '    } catch (e) {}'
    '  }'
    '  return JSON.stringify({text: document.body ? document.body.innerText : "", storage_keys: keys});'
    '})()'
)


def _is_cloud_profile_busy(profile_dir):
    dm = getattr(og, 'device_manager', None)
    if dm is None:
        return False
    cm = getattr(dm, 'capture_method', None)
    if cm is None:
        return False
    is_browser_cm = (
        type(cm).__name__ == 'BrowserCaptureMethod'
        or hasattr(cm, 'page')
        or hasattr(cm, 'cdp')
    )
    if not is_browser_cm:
        return False
    if callable(getattr(cm, 'connected', None)):
        try:
            if not cm.connected():
                return False
        except Exception:
            return False
    bcfg = getattr(dm, 'browser_config', None)
    if not isinstance(bcfg, dict):
        return False
    active = str(bcfg.get('user_data_dir') or '').strip()
    if not active or not profile_dir:
        return False
    try:
        return os.path.abspath(active).lower() == os.path.abspath(profile_dir).lower()
    except OSError:
        return active == profile_dir


def verify_and_renew_cloud_session(account_key, config_folder=None, timeout=20):
    """Launch a headless browser for the account profile to verify and refresh cloud cookies."""
    st = cloud_session_status(account_key, config_folder=config_folder)
    profile_dir = st.get('profile_dir') or ''
    if st.get('state') == 'none' and (not profile_dir or not os.path.isdir(profile_dir)):
        return {
            'ok': False,
            'state': 'none',
            'cookie_count': 0,
            'message': '尚未保存云鸣潮登录态，请先登录',
        }
    if _is_cloud_profile_busy(profile_dir):
        return {
            'ok': False,
            'state': 'busy',
            'cookie_count': int(st.get('cookie_count') or 0),
            'message': '云鸣潮浏览器正在运行中，请稍后再检测',
        }
    exe, channel = find_cloud_browser_executable()
    if not exe:
        return {
            'ok': False,
            'state': 'error',
            'cookie_count': 0,
            'message': '未检测到可用的 Edge/Chrome 浏览器',
        }

    port_file = os.path.join(profile_dir, 'DevToolsActivePort')
    try:
        os.remove(port_file)
    except FileNotFoundError:
        pass
    try:
        from Mon.device.browser_cdp import build_args
        switches = build_args([], headless=True)
    except ImportError:
        switches = [
            '--headless',
            '--no-first-run',
            '--no-default-browser-check',
            '--edge-skip-compat-layer-relaunch',
            '--password-store=basic',
            '--use-mock-keychain',
            '--disable-features=ThirdPartyStoragePartitioning,DestroyProfileOnBrowserClose',
        ]
    args = [
        exe,
        *switches,
        '--remote-debugging-port=0',
        f'--user-data-dir={profile_dir}',
        CLOUD_GAME_URL,
    ]
    proc = None
    try:
        import urllib.request
        from websockets.sync.client import connect as ws_connect

        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = monotonic() + max(5, float(timeout or 20))
        page_ws = ''
        while monotonic() < deadline:
            if proc.poll() is not None:
                return {
                    'ok': False,
                    'state': 'error',
                    'cookie_count': 0,
                    'message': '检测浏览器提前退出，请确认该账号未在其他窗口打开',
                }
            if os.path.isfile(port_file):
                try:
                    with open(port_file, 'r', encoding='utf-8') as stream:
                        lines = [line.strip() for line in stream.read().splitlines() if line.strip()]
                    if lines:
                        port = int(lines[0])
                        with urllib.request.urlopen(f'http://127.0.0.1:{port}/json/list', timeout=2) as resp:
                            targets = json.loads(resp.read().decode('utf-8', errors='replace'))
                        page_ws = next(
                            (t.get('webSocketDebuggerUrl') for t in (targets or [])
                             if isinstance(t, dict) and t.get('type') == 'page' and t.get('webSocketDebuggerUrl')),
                            '',
                        )
                        if page_ws:
                            break
                except Exception:
                    pass
            time.sleep(0.5)
        if not page_ws:
            return {
                'ok': False,
                'state': 'error',
                'cookie_count': 0,
                'message': '连接检测浏览器超时，请稍后重试',
            }

        page_text = ''
        storage_keys = []
        cookies = []
        with ws_connect(page_ws, open_timeout=3, close_timeout=1) as ws:
            # Give the cloud SPA a few seconds to hydrate and refresh sliding cookies/tokens.
            eval_deadline = monotonic() + 6.0
            msg_id = 0
            while monotonic() < eval_deadline:
                msg_id += 1
                ws.send(json.dumps({
                    'id': msg_id,
                    'method': 'Runtime.evaluate',
                    'params': {'expression': _CLOUD_PROBE_JS, 'returnByValue': True},
                }))
                eval_resp = None
                while monotonic() < eval_deadline:
                    data = json.loads(ws.recv(timeout=2.0))
                    if isinstance(data, dict) and data.get('id') == msg_id:
                        eval_resp = data
                        break
                if eval_resp:
                    raw_val = ((eval_resp.get('result') or {}).get('result') or {}).get('value')
                    if isinstance(raw_val, str) and raw_val.startswith('{'):
                        try:
                            parsed = json.loads(raw_val)
                            if isinstance(parsed, dict):
                                page_text = str(parsed.get('text') or '')
                                storage_keys = [str(k) for k in (parsed.get('storage_keys') or ()) if k]
                        except (ValueError, TypeError):
                            page_text = raw_val
                    else:
                        page_text = str(raw_val or '')
                if page_text and _CLOUD_EXPIRED_PAGE_RE.search(page_text):
                    break
                time.sleep(1.5)

            msg_id += 1
            ws.send(json.dumps({'id': msg_id, 'method': 'Network.getAllCookies'}))
            cookie_deadline = monotonic() + 3.0
            while monotonic() < cookie_deadline:
                data = json.loads(ws.recv(timeout=2.0))
                if isinstance(data, dict) and data.get('id') == msg_id:
                    cookies = (data.get('result') or {}).get('cookies') or []
                    break

        matched = [
            c for c in cookies
            if isinstance(c, dict)
            and ('kurogames.com' in str(c.get('domain') or '').lower()
                 or 'kurogame.com' in str(c.get('domain') or '').lower())
        ]
        domains = sorted({str(c.get('domain') or '').lstrip('.') for c in matched if c.get('domain')})
        count = len(matched)
        modal_expired = bool(page_text and _CLOUD_EXPIRED_PAGE_RE.search(page_text))
        has_auth_cookie = any(_CLOUD_AUTH_KEY_RE.search(str(c.get('name') or '')) for c in matched)
        has_auth_storage = any(_CLOUD_AUTH_KEY_RE.search(str(k or '')) for k in storage_keys)
        if modal_expired or (not has_auth_cookie and not has_auth_storage):
            reason = '网页登录态已过期' if modal_expired else '未检测到有效登录凭据'
            mark_cloud_session_expired(account_key, config_folder=config_folder, reason=reason)
            return {
                'ok': False,
                'state': 'expired',
                'cookie_count': count,
                'message': '云鸣潮登录态已过期或未登录，请点击「云鸣潮登录并保存」重新登录',
            }
        playtime = parse_cloud_remaining_time(page_text)
        rem_min = playtime['remaining_minutes'] if playtime else None
        rem_text = playtime['remaining_text'] if playtime else ''
        mark_cloud_session_valid(
            account_key, config_folder=config_folder,
            cookie_count=count, browser=channel, domains=domains,
            remaining_minutes=rem_min, remaining_text=rem_text,
            playtime_source='web' if rem_min is not None else None,
        )
        msg = f'云鸣潮 Cookie 有效并已刷新保活（{count} 条）'
        if rem_text:
            msg += f'，剩余可用时长：{rem_text}'
        return {
            'ok': True,
            'state': 'valid',
            'cookie_count': count,
            'remaining_minutes': rem_min,
            'remaining_text': rem_text,
            'message': msg,
        }
    except Exception as err:
        return {
            'ok': False,
            'state': 'error',
            'cookie_count': 0,
            'message': f'检测失败：{err}',
        }
    finally:
        if proc is not None:
            close_cloud_login_browser(proc, profile_dir=profile_dir)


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
    interaction = getattr(device_manager, 'interaction', None)
    if interaction is not None and (
        getattr(interaction, 'capture', None) is capture_method
        or type(interaction).__name__ == 'BrowserInteraction'
    ):
        try:
            device_manager.interaction = None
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
    new_capture = getattr(device_manager, 'capture_method', None)
    interaction = getattr(device_manager, 'interaction', None)
    if (
        new_capture is not None
        and type(new_capture).__name__ == 'BrowserCaptureMethod'
        and getattr(interaction, 'capture', None) is not new_capture
    ):
        try:
            from Mon.device.interaction import BrowserInteraction
            device_manager.interaction = BrowserInteraction(new_capture)
        except Exception as error:
            logger.warning(f'rebind BrowserInteraction failed: {error}')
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
