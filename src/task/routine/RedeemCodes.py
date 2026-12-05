"""Redeem code parsing and per-account redemption history store.

Pure Python on purpose so RoutinePlans, FlowSteps, GUI editors and unit tests
can import it without Mon, PySide6 or compiled extensions.
"""

import json
import os
import re
import tempfile
from copy import deepcopy
from datetime import datetime
from pathlib import Path

REDEEM_TASK_NAME = '使用兑换码'
REDEEM_CODES_KEY = '兑换码列表'
REDEEM_SKIP_KEY = '跳过已记录兑换码'
REDEEM_CLAIM_MAIL_KEY = '兑换后领取邮件'

REDEEM_HISTORY_NAME = 'RedeemCodesHistory.json'
_SPLIT_RE = re.compile(r'[\s,;，；、]+')
_ZERO_WIDTH_RE = re.compile(r'[\u200b-\u200d\ufeff]')


def parse_redeem_codes(raw):
    """Split user input into unique non-empty redeem codes preserving order."""
    if raw is None:
        return []
    tokens = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if item is None:
                continue
            cleaned = _ZERO_WIDTH_RE.sub('', str(item))
            tokens.extend(_SPLIT_RE.split(cleaned))
    else:
        cleaned = _ZERO_WIDTH_RE.sub('', str(raw))
        tokens.extend(_SPLIT_RE.split(cleaned))

    seen = set()
    codes = []
    for tok in tokens:
        code = tok.strip()
        if not code or code in seen:
            continue
        seen.add(code)
        codes.append(code)
    return codes


def mask_redeem_code(code):
    """Mask middle characters of a redeem code before writing to logs."""
    text = str(code or '').strip()
    if len(text) <= 2:
        return '***' if text else ''
    if len(text) <= 5:
        return f'{text[0]}***{text[-1]}'
    return f'{text[:3]}***{text[-3:]}'


class RedeemHistoryStore:
    """Atomic JSON store tracking already-redeemed/expired codes per account."""

    def __init__(self, folder='configs'):
        self.path = Path(folder) / REDEEM_HISTORY_NAME

    def load(self):
        if not self.path.exists():
            return {'accounts': {}}
        try:
            with self.path.open(encoding='utf-8') as stream:
                data = json.load(stream)
        except (OSError, ValueError):
            return {'accounts': {}}
        accounts = data.get('accounts') if isinstance(data, dict) else None
        if not isinstance(accounts, dict):
            return {'accounts': {}}
        cleaned = {}
        for acct, mapping in accounts.items():
            if isinstance(acct, str) and isinstance(mapping, dict):
                cleaned[acct] = {
                    str(code): deepcopy(val)
                    for code, val in mapping.items()
                    if isinstance(code, str) and code.strip() and isinstance(val, dict)
                }
        return {'accounts': cleaned}

    def filter_pending(self, codes, account=''):
        """Return ``(pending_codes, skipped_codes)`` for ``account``."""
        acct_key = str(account or '').strip() or '_default_'
        records = self.load()['accounts'].get(acct_key, {})
        pending, skipped = [], []
        for code in codes:
            if code in records and records[code].get('status') in ('success', 'used_or_invalid'):
                skipped.append(code)
            else:
                pending.append(code)
        return pending, skipped

    def record(self, code, status, account='', now=None):
        """Persist a terminal outcome ('success' or 'used_or_invalid') for ``account``."""
        code = str(code or '').strip()
        if not code or status not in ('success', 'used_or_invalid'):
            return None
        acct_key = str(account or '').strip() or '_default_'
        doc = self.load()
        bucket = doc['accounts'].setdefault(acct_key, {})
        stamp = (now or datetime.now().astimezone()).isoformat(timespec='seconds')
        entry = {'status': status, 'updated_at': stamp}
        bucket[code] = entry
        self._save(doc)
        return entry

    def _save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode='w', encoding='utf-8', dir=self.path.parent,
                prefix='.RedeemCodesHistory-', suffix='.tmp', delete=False,
            ) as stream:
                temporary = Path(stream.name)
                stream.write(content + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
