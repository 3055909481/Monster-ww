"""Per-account storage and resolution for Endgame (Tower / Matrix / Wastes)."""

import hashlib
import re
from contextlib import contextmanager
from pathlib import Path

from Mon import Logger

from src.endgame.paths import cache_dir, config_dir

logger = Logger.get_logger(__name__)

DEFAULT_ACCOUNT = ''
DEFAULT_LABEL = '默认（全局）'


def account_slug(account_key):
    """Filesystem-safe, deterministic folder name for a non-empty account_key."""
    key = str(account_key or '').strip()
    if not key:
        return ''
    prefix = re.sub(r'[^A-Za-z0-9._-]+', '_', key).strip('._-') or 'acc'
    digest = hashlib.md5(key.encode('utf-8')).hexdigest()[:8]
    return f'{prefix[:24]}_{digest}'


def roster_path(account=None):
    slug = account_slug(account)
    if not slug:
        return config_dir() / 'endgame_roster.json'
    return config_dir() / 'endgame_accounts' / slug / 'endgame_roster.json'


def settings_path(account=None):
    slug = account_slug(account)
    if not slug:
        return config_dir() / 'EndgameTab.json'
    return config_dir() / 'endgame_accounts' / slug / 'EndgameTab.json'


def last_runs_path(account=None):
    slug = account_slug(account)
    if not slug:
        return cache_dir() / 'last_runs.json'
    return cache_dir() / 'accounts' / slug / 'last_runs.json'


def kurobbs_config_path(account=None):
    slug = account_slug(account)
    if not slug:
        return config_dir() / 'kurobbs_config.json'
    return config_dir() / 'endgame_accounts' / slug / 'kurobbs_config.json'


def kurobbs_checkin_state_path():
    return cache_dir() / 'kurobbs_checkin.json'


def has_account_profile(account):
    """Whether the given account has its own saved roster or endgame settings."""
    if not account_slug(account):
        return False
    return roster_path(account).is_file() or settings_path(account).is_file()


def list_endgame_accounts():
    """Return ``[(account_key, display_label), ...]`` with global default first."""
    items = [(DEFAULT_ACCOUNT, DEFAULT_LABEL)]
    seen = {DEFAULT_ACCOUNT}
    try:
        from src.task.account.MultiAccountConfigStore import (
            MultiAccountConfigStore,
            display_account,
        )
        accounts = MultiAccountConfigStore(config_dir()).load()
    except Exception as e:
        logger.warning(f'endgame: list multi-accounts failed: {e}')
        accounts = []
    for entry in accounts:
        key = str(entry.get('account_key') or '').strip()
        if not key or key in seen:
            continue
        seen.add(key)
        server = str(entry.get('server') or '').strip()
        label = display_account(key)
        if server:
            label = f'{label} ({server})'
        items.append((key, label))

    try:
        from src.task.account.AccountProfileStore import AccountProfileStore, _is_internal_or_corrupt_key
        from src.task.account.MultiAccountConfigStore import display_account
        profiles = AccountProfileStore(config_dir()).load().get('profiles', {})
        for raw_key, entry in profiles.items():
            key = str(raw_key or '').strip()
            if not key or key in seen or not isinstance(entry, dict):
                continue
            if _is_internal_or_corrupt_key(key):
                continue
            seen.add(key)
            server = str(entry.get('server') or '').strip()
            label = display_account(key)
            if server:
                label = f'{label} ({server})'
            items.append((key, label))
    except Exception as e:
        logger.debug(f'endgame: list profile accounts failed: {e}')
    return items


def resolve_task_account(task):
    """Determine the target account key for an endgame task or flow."""
    for attr in ('endgame_account_key', '_flow_account_key'):
        explicit = str(getattr(task, attr, None) or '').strip()
        if explicit and not (explicit.startswith('(') and explicit.endswith(')')):
            return explicit
    try:
        from src.schedule_runtime import current_account
        current = str(current_account() or '').strip()
        if current and not (current.startswith('(') and current.endswith(')')):
            return current
    except Exception:
        pass
    try:
        if getattr(task, '_executor', None) is not None or getattr(task, 'frame', None) is not None:
            from src.task.account.FeatureCodeStore import resolve_account
            raw = resolve_account(task, folder=str(config_dir()))
            if isinstance(raw, (tuple, list)):
                raw = raw[0] if raw else None
            resolved = str(raw or '').strip()
            if resolved and not (resolved.startswith('(') and resolved.endswith(')')):
                return resolved
    except Exception as e:
        logger.debug(f'endgame: resolve account by feature failed: {e}')
    return DEFAULT_ACCOUNT


def effective_task_account(task):
    """Resolve account for execution, falling back to global if unconfigured."""
    account = resolve_task_account(task)
    if account and has_account_profile(account):
        return account
    return DEFAULT_ACCOUNT


@contextmanager
def use_endgame_account(task, account_key):
    """Temporarily bind ``task.endgame_account_key`` for an automated run."""
    previous = getattr(task, 'endgame_account_key', None)
    task.endgame_account_key = str(account_key or '').strip()
    try:
        yield task.endgame_account_key
    finally:
        task.endgame_account_key = previous
