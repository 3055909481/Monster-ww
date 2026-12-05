import json
import os
import re
import tempfile
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from Mon import og


def _tr(message):
    return og.app.tr(message) if og.app else message


MULTI_ACCOUNT_TASKS = {
    ('src.task.MultiAccountDailyTask', 'MultiAccountDailyTask'),
    ('src.task.MultiAccountConfigTask', 'MultiAccountConfigTask'),
}

LAUNCHER_CACHE_SOURCES = (
    ('国服', Path('KR_G152') / 'A1381' / 'KRSDKUserLauncherCache.json'),
    ('国际服', Path('KR_G153') / 'A1730' / 'KRSDKUserLauncherCache.json'),
)


def account_key_from_ocr(text):
    return text.replace('*', '').strip() if text else None


def account_key_matches(target_key, raw_login_text):
    """Match a configured account key against an OCR/ComboBox login label.

    Preserves exact ``account_key_from_ocr(raw) == target_key`` matching first,
    then safely matches masked login strings containing ``*`` (e.g.
    ``zh****23@gmail.com`` or ``zh****@gmail.com``) against full emails or
    different mask prefixes.
    """
    if not target_key or not raw_login_text:
        return False
    stripped = account_key_from_ocr(raw_login_text)
    if stripped == target_key:
        return True
    raw = str(raw_login_text).strip()
    if '*' not in raw:
        return False
    if '@' in raw and '@' in target_key:
        raw_local, _, raw_domain = raw.partition('@')
        tgt_local, _, tgt_domain = target_key.partition('@')
        if raw_domain.lower() != tgt_domain.lower() or '*' not in raw_local:
            return False
        pattern = '^' + '.*'.join(re.escape(part) for part in raw_local.split('*')) + '$'
        return bool(re.fullmatch(pattern, tgt_local, re.IGNORECASE))
    if target_key.isdigit() and stripped and stripped.isdigit():
        pattern = '^' + '.*'.join(re.escape(part) for part in raw.split('*')) + '$'
        return bool(re.fullmatch(pattern, target_key))
    return False


def _launcher_candidate_key(row):
    """Derive a safe non-secret account identifier from one KRSDK cache entry.

    Never returns ``oauthCode``, ``cuid``, ``id``, or raw phone numbers.
    Returns ``(primary_key, alternate_full_email_or_none)``.
    """
    if not isinstance(row, dict):
        return None, None
    phone = re.sub(r'\D+', '', str(row.get('phone') or ''))
    if len(phone) >= 7:
        key = phone[:3] + phone[-4:]
        return key, None
    email = str(row.get('email') or '').strip()
    if '@' in email and '*' not in email and not any(ord(c) < 32 for c in email):
        local, _, domain = email.partition('@')
        if local and domain:
            masked_key = f'{local[:2]}{local[-2:]}@{domain}' if len(local) > 4 else email
            return masked_key, email
    return None, None


def discover_launcher_accounts(roaming_dir=None):
    """Read-only local scan of KRSDKUserLauncherCache.json (CN & Global).

    Extracts ONLY masked account identifiers and server tags; ``oauthCode``,
    ``cuid``, ``id`` and full phone numbers are never stored or returned.
    """
    base = Path(roaming_dir) if roaming_dir is not None else Path(
        os.environ.get('APPDATA') or (Path.home() / 'AppData' / 'Roaming')
    )
    raw_entries = []
    for server, rel_path in LAUNCHER_CACHE_SOURCES:
        cache_path = base / rel_path
        if not cache_path.is_file():
            continue
        try:
            with cache_path.open(encoding='utf-8') as stream:
                rows = json.load(stream)
        except (OSError, ValueError):
            continue
        if not isinstance(rows, list):
            continue
        for row in rows:
            primary, full_email = _launcher_candidate_key(row)
            if primary:
                raw_entries.append((server, primary, full_email))

    # Disambiguate colliding masked emails (e.g. ab01@... from two addresses)
    counts = {}
    for server, primary, _ in raw_entries:
        counts[(server, primary)] = counts.get((server, primary), 0) + 1

    discovered = []
    seen = set()
    for server, primary, full_email in raw_entries:
        key = full_email if (full_email and counts.get((server, primary), 0) > 1) else primary
        if not key or '*' in key or (server, key) in seen:
            continue
        seen.add((server, key))
        discovered.append({
            'account_key': key,
            'server': server,
            'display': display_account(key),
            'match_keys': [k for k in (key, primary, full_email) if k],
        })
    return discovered


def import_launcher_accounts(folder='configs', selected=None, task_ref=None, roaming_dir=None):
    """Append discovered launcher accounts to MultiAccountConfigStore without duplicates.

    Returns ``(added_entries, skipped_count)``.
    """
    store = MultiAccountConfigStore(folder)
    existing = store.load()
    candidates = selected if selected is not None else discover_launcher_accounts(roaming_dir=roaming_dir)

    existing_keys = [row.get('account_key', '') for row in existing if row.get('account_key')]
    added = []
    skipped = 0
    for item in candidates:
        key = str(item.get('account_key') or '').strip()
        server = str(item.get('server') or '').strip() or None
        if not key or '*' in key:
            skipped += 1
            continue
        probe_keys = [k for k in (item.get('match_keys') or [key]) if k]
        duplicate = False
        for ek in existing_keys:
            if ek in probe_keys or any(account_key_matches(ek, pk) or account_key_matches(pk, ek) for pk in probe_keys):
                duplicate = True
                break
        if duplicate:
            skipped += 1
            continue
        entry = {
            'account_key': key,
            'enabled': True,
            'task': deepcopy(task_ref) if task_ref is not None else None,
            'config': {},
        }
        if server in ('国服', '国际服'):
            entry['server'] = server
        existing.append(entry)
        existing_keys.append(key)
        added.append(entry)

    if added:
        store.save(existing)
    return added, skipped


def display_account(key):
    """Mask an account identifier for UI labels and logs.

    The raw key is still used internally for lookup/login; only the displayed
    form is masked. Short display names are left untouched.
    """
    if not key:
        return key
    if '@' in key:
        local, _, domain = key.partition('@')
        if len(local) <= 2:
            masked = local[0] + '*' * (len(local) - 1) if local else ''
        else:
            masked = local[:2] + '*' * (len(local) - 2)
        return f'{masked}@{domain}'
    if key.isdigit() and len(key) >= 7:
        return key[:3] + '*' * max(1, len(key) - 7) + key[-4:]
    # Alphabetic display names (e.g. "Some Name") are not identifiers; keep them.
    return key


def task_reference(task):
    return {'module': type(task).__module__, 'class': type(task).__name__}


def collect_available_tasks(executor):
    return [task for task in executor.onetime_tasks
            if type(task).__module__.startswith('src.task.') and task.visible]


def resolve_task(executor, reference):
    if reference is None:
        return None
    for task in collect_available_tasks(executor):
        if task_reference(task) == reference:
            return task
    raise ValueError(_tr('Task is not registered or has been removed: {module}.{class_name}').format(module=reference['module'], class_name=reference['class']))


def validate_accounts(accounts, executor=None):
    if not isinstance(accounts, list):
        raise ValueError(_tr('accounts must be a list of accounts.'))
    seen = set()
    for account in accounts:
        if not isinstance(account, dict):
            raise ValueError(_tr('Account configuration must be an object.'))
        key = account.get('account_key')
        if (not isinstance(key, str) or not key.strip() or key != key.strip()
                or '*' in key or any(ord(char) < 32 for char in key)):
            raise ValueError(_tr('Use the login list text with all * removed as the account ID; it must not be empty or have leading or trailing spaces.'))
        if key in seen:
            raise ValueError(_tr('Duplicate account ID {account}; change it before saving.').format(account=key))
        seen.add(key)
        if not isinstance(account.get('enabled', True), bool):
            raise ValueError(_tr('Enabled state for account {account} must be a boolean.').format(account=key))
        if 'task' not in account:
            raise ValueError(_tr('Account {account} is missing its task field; select a task or None.').format(account=key))
        reference = account.get('task')
        if reference is not None:
            if (not isinstance(reference, dict)
                    or set(reference) != {'module', 'class'}
                    or not all(isinstance(value, str) for value in reference.values())):
                raise ValueError(_tr('Task reference must contain module and class.'))
            if (reference['module'], reference['class']) in MULTI_ACCOUNT_TASKS:
                raise ValueError(_tr('Multi-account configuration cannot select itself or the legacy multi-account task.'))
            if executor is not None and account.get('enabled', True):
                resolve_task(executor, reference)
        if not isinstance(account.get('config'), dict):
            raise ValueError(_tr('Task configuration for account {account} must be an object.').format(account=key))
        server = account.get('server')
        if server is not None and server not in ('国服', '国际服'):
            raise ValueError(_tr('Server for account {account} must be 国服 or 国际服.').format(account=key))


class MultiAccountConfigStore:
    def __init__(self, folder='configs'):
        self.path = Path(folder) / 'MultiAccountConfig.json'
        self.results_path = Path(folder) / 'MultiAccountResults.json'

    def load_results(self):
        if not self.results_path.exists():
            return {}
        with self.results_path.open(encoding='utf-8') as stream:
            results = json.load(stream)
        if not isinstance(results, dict):
            raise ValueError(_tr('Account run history must be an object.'))
        if any(not isinstance(result, dict)
               or result.get('status') not in {'success', 'failed', 'cancelled'}
               or not isinstance(result.get('finished_at'), str)
               for result in results.values()):
            raise ValueError(_tr('Invalid account run history format.'))
        return results

    def record_result(self, account, status, message=''):
        results = self.load_results()
        results[account['account_key']] = {
            'status': status,
            'finished_at': datetime.now().astimezone().isoformat(timespec='seconds'),
            'task': deepcopy(account['task']),
            'message': message,
        }
        # Keep execution history separate so saving UI drafts cannot overwrite it.
        self._write_json(self.results_path, results)

    def load(self):
        if not self.path.exists():
            return []
        with self.path.open(encoding='utf-8') as stream:
            document = json.load(stream)
        if not isinstance(document, dict) or 'accounts' not in document:
            raise ValueError(_tr('Multi-account configuration is missing the accounts list.'))
        accounts = document['accounts']
        validate_accounts(accounts)
        return deepcopy(accounts)

    def save(self, accounts, executor=None):
        validate_accounts(accounts, executor)
        self._write_json(self.path, {'accounts': accounts})

    @staticmethod
    def _write_json(path, document):
        content = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Replace only after a full write; failed saves keep the previous file.
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                             prefix='.MultiAccountConfig-', suffix='.tmp',
                                             delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(content + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
