"""Per-account persistent profile, live Waveplate estimation & card view-model.

Pure-Python storage (``configs/AccountProfiles.json``) with atomic writes and
zero Mon / Qt imports so unit tests and frozen builds can import it directly.

Collects non-sensitive in-game snapshots (feature code, nickname, Waveplates,
backup crystal, daily activity, weekly boss / garden progress) during normal
automation runs, estimates current Waveplates in real time at 1 point / 6 min
up to 240, and optionally refreshes online launcher-style telemetry when a
user binds a KuroBBS ``token`` for CN accounts.
"""

import json
import os
import tempfile
import threading
import time
import uuid
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

_PROFILE_LOCK = threading.RLock()

from src.daily_report import DailyReportStore, game_day, mask_account, step_run_count
from src.task.account.FeatureCodeStore import FeatureCodeStore
from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore
from src.task.routine.StaminaBudget import (
    DAILY_STAMINA_CAP, WEEKLY_LEDGER_NAME, WeeklyCompletionStore, reset_day, reset_week_key,
)

PROFILE_NAME = 'AccountProfiles.json'
DEFAULT_TEAM_ACCOUNT = '_default'


def _is_internal_or_corrupt_key(key):
    """Return True for internal storage keys (``_default``) or tuple-stringified keys."""
    text = str(key or '').strip()
    if not text or text == DEFAULT_TEAM_ACCOUNT:
        return True
    if text.startswith('(') and text.endswith(')') and ',' in text:
        return True
    return False
STAMINA_RECOVERY_SECONDS = 360  # 1 Waveplate every 6 minutes (240 / 24h)
BACKUP_STAMINA_CAP = 480
WEEKLY_BOSS_CAP = 3

KURO_ROLE_DEFAULT_URL = 'https://api.kurobbs.com/gamer/role/default'
KURO_WIDGET_REFRESH_URL = 'https://api.kurobbs.com/gamer/widget/game3/refresh'
WW_GAME_ID = '3'


def _parse_iso(value):
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt
    except ValueError:
        return None


def _now_naive(now=None):
    moment = now or datetime.now()
    if getattr(moment, 'tzinfo', None) is not None:
        moment = moment.astimezone().replace(tzinfo=None)
    return moment


def _now_iso(now=None):
    moment = now or datetime.now().astimezone()
    if getattr(moment, 'tzinfo', None) is None:
        moment = moment.astimezone()
    return moment.isoformat(timespec='seconds')


def _format_duration(seconds):
    seconds = max(0, int(seconds))
    if seconds <= 0:
        return '已回满'
    minutes = (seconds + 59) // 60
    hours, mins = divmod(minutes, 60)
    if hours and mins:
        return f'{hours}小时{mins}分钟'
    if hours:
        return f'{hours}小时'
    return f'{mins}分钟'


def estimate_stamina(snapshot, now=None):
    """Estimate current Waveplates & full-recovery countdown from a snapshot.

    The game recovers 1 Waveplate every 360 seconds (6 minutes), capped
    at 240. Returns a view-friendly dict even when ``snapshot`` is missing.
    """
    if not isinstance(snapshot, dict) or snapshot.get('current') is None:
        return {
            'has_data': False,
            'current': None,
            'max': DAILY_STAMINA_CAP,
            'backup': None,
            'backup_max': BACKUP_STAMINA_CAP,
            'seconds_to_full': 0,
            'countdown_text': '待采集',
            'updated_text': '',
            'source': '',
            'is_estimated': False,
        }
    try:
        base_current = max(0, int(snapshot.get('current')))
    except (TypeError, ValueError):
        base_current = 0
    try:
        max_cap = max(1, int(snapshot.get('max') or DAILY_STAMINA_CAP))
    except (TypeError, ValueError):
        max_cap = DAILY_STAMINA_CAP
    raw_backup = snapshot.get('backup')
    try:
        backup = max(0, int(raw_backup)) if raw_backup is not None else None
    except (TypeError, ValueError):
        backup = None
    try:
        backup_max = max(1, int(snapshot.get('backup_max') or BACKUP_STAMINA_CAP))
    except (TypeError, ValueError):
        backup_max = BACKUP_STAMINA_CAP

    updated_dt = _parse_iso(snapshot.get('updated_at'))
    ref_now = _now_naive(now)
    elapsed = max(0.0, (ref_now - updated_dt).total_seconds()) if updated_dt else 0.0
    recovered = int(elapsed // STAMINA_RECOVERY_SECONDS)
    if base_current >= max_cap:
        estimated = base_current
        seconds_to_full = 0
    else:
        estimated = min(max_cap, base_current + recovered)
        seconds_to_full = max(0, int((max_cap - base_current) * STAMINA_RECOVERY_SECONDS - elapsed))

    countdown = '已回满' if estimated >= max_cap else f'{_format_duration(seconds_to_full)} 后回满'
    updated_text = updated_dt.strftime('%m-%d %H:%M') if updated_dt else ''
    return {
        'has_data': True,
        'current': estimated,
        'max': max_cap,
        'backup': backup,
        'backup_max': backup_max,
        'seconds_to_full': seconds_to_full,
        'countdown_text': countdown,
        'updated_text': updated_text,
        'source': str(snapshot.get('source') or 'game'),
        'is_estimated': recovered > 0,
    }


def _week_tag(now=None):
    iso_year, iso_week, _ = reset_day(now).isocalendar()
    return f'{iso_year}-W{iso_week:02d}'


def _day_to_moment(day_str, now=None):
    """Anchor a YYYY-MM-DD game day at 12:00 local time for week calculations."""
    if not day_str:
        return _now_naive(now)
    try:
        return datetime.fromisoformat(f'{day_str}T12:00:00')
    except ValueError:
        return _now_naive(now)


class AccountProfileStore:
    """Atomic JSON store of per-account metadata, snapshots & weekly counters."""

    def __init__(self, folder='configs'):
        self.path = Path(folder) / PROFILE_NAME

    def load(self):
        if not self.path.exists():
            return {'profiles': {}}
        try:
            with self.path.open(encoding='utf-8') as stream:
                data = json.load(stream)
        except (OSError, ValueError):
            return {'profiles': {}}
        if not isinstance(data, dict) or not isinstance(data.get('profiles'), dict):
            return {'profiles': {}}
        return {'profiles': {
            str(k): deepcopy(v) for k, v in data['profiles'].items()
            if isinstance(k, str) and k.strip() and isinstance(v, dict)
        }}

    def get(self, account_key):
        key = str(account_key or '').strip()
        if not key:
            return {}
        return self.load()['profiles'].get(key, {})

    def _load_for_write(self):
        """Read existing profiles strictly for mutations; never overwrite with empty on error."""
        if not self.path.exists():
            return {'profiles': {}}
        import time
        last_err = None
        for attempt in range(3):
            try:
                with self.path.open(encoding='utf-8') as stream:
                    data = json.load(stream)
                break
            except PermissionError as err:
                last_err = err
                if attempt < 2:
                    time.sleep(0.05)
                else:
                    raise
            except (OSError, ValueError) as err:
                raise RuntimeError(f'无法读取账号档案文件（拒绝覆盖以免丢失数据）：{err}') from err
        else:
            raise RuntimeError(f'无法读取账号档案文件：{last_err}')
        if not isinstance(data, dict) or not isinstance(data.get('profiles'), dict):
            raise RuntimeError('账号档案文件格式异常，拒绝覆盖以免丢失数据')
        return {'profiles': {
            str(k): deepcopy(v) for k, v in data['profiles'].items()
            if isinstance(k, str) and k.strip() and isinstance(v, dict)
        }}

    def _mutate(self, account_key, updater):
        key = str(account_key or '').strip()
        if not key:
            return None
        with _PROFILE_LOCK:
            doc = self._load_for_write()
            entry = doc['profiles'].setdefault(key, {})
            updater(entry)
            doc['profiles'][key] = entry
            self._save(doc)
            return entry

    def update_identity(self, account_key, *, nickname=None, union_level=None,
                        feature_code=None, server=None, kuro_token=None,
                        kuro_app_token=None, kuro_user_id=None,
                        kuro_role_id=None, dev_code=None):
        def apply(entry):
            if nickname is not None:
                text = str(nickname).strip()
                if text:
                    entry['nickname'] = text
                else:
                    entry.pop('nickname', None)
            if union_level is not None:
                try:
                    lvl = int(union_level)
                    if lvl > 0:
                        entry['union_level'] = lvl
                except (TypeError, ValueError):
                    pass
            if feature_code is not None:
                code = str(feature_code).strip()
                if code:
                    entry['feature_code'] = code
                else:
                    entry.pop('feature_code', None)
            if server is not None and str(server).strip():
                entry['server'] = str(server).strip()
            if kuro_token is not None:
                tok = str(kuro_token).strip()
                if tok:
                    entry['kuro_token'] = tok
                else:
                    entry.pop('kuro_token', None)
            if kuro_app_token is not None:
                app_tok = str(kuro_app_token).strip()
                if app_tok:
                    entry['kuro_app_token'] = app_tok
                else:
                    entry.pop('kuro_app_token', None)
            if kuro_user_id is not None:
                uid = str(kuro_user_id).strip()
                if uid:
                    entry['kuro_user_id'] = uid
                else:
                    entry.pop('kuro_user_id', None)
            if kuro_role_id is not None:
                rid = str(kuro_role_id).strip()
                if rid:
                    entry['kuro_role_id'] = rid
                else:
                    entry.pop('kuro_role_id', None)
            if dev_code is not None and str(dev_code).strip():
                entry['dev_code'] = str(dev_code).strip()

        return self._mutate(account_key, apply)

    def record_ban(self, account_key, *, banned_at=None, unban_at='',
                   remaining_text='', reason='', server=None, now=None):
        """Record an account ban timestamp and expected unban timestamp."""
        def apply(entry):
            if server is not None and str(server).strip():
                entry['server'] = str(server).strip()
            entry['ban'] = {
                'active': True,
                'banned_at': str(banned_at or _now_iso(now)),
                'unban_at': str(unban_at or ''),
                'remaining_text': str(remaining_text or ''),
                'reason': str(reason or '账号封禁'),
            }

        return self._mutate(account_key, apply)

    def clear_ban(self, account_key):
        """Clear an active ban marker once the account logs in normally."""
        def apply(entry):
            entry.pop('ban', None)

        return self._mutate(account_key, apply)

    def update_stamina(self, account_key, current, back_up=None, server='',
                       source='game', max_stamina=DAILY_STAMINA_CAP, now=None):
        try:
            cur_val = max(0, int(current))
        except (TypeError, ValueError):
            return None
        backup_val = None
        if back_up is not None:
            try:
                parsed = int(back_up)
                if parsed >= 0:
                    backup_val = parsed
            except (TypeError, ValueError):
                pass

        def apply(entry):
            if server:
                entry['server'] = server
            prev = entry.get('stamina') if isinstance(entry.get('stamina'), dict) else {}
            entry['stamina'] = {
                'current': cur_val,
                'max': max(1, int(max_stamina or DAILY_STAMINA_CAP)),
                'backup': backup_val if backup_val is not None else prev.get('backup'),
                'backup_max': int(prev.get('backup_max') or BACKUP_STAMINA_CAP),
                'updated_at': _now_iso(now),
                'source': str(source or 'game'),
            }

        return self._mutate(account_key, apply)

    def record_activity(self, account_key, points=None, max_points=100,
                        claimed=None, now=None):
        today = game_day(_now_naive(now))

        def apply(entry):
            prev = entry.get('activity') if isinstance(entry.get('activity'), dict) else {}
            same_day = prev.get('date') == today
            act = {
                'date': today,
                'points': prev.get('points') if same_day else None,
                'max': max(1, int(max_points or 100)),
                'claimed': bool(prev.get('claimed', False)) if same_day else False,
                'updated_at': _now_iso(now),
            }
            if points is not None:
                try:
                    act['points'] = max(0, int(points))
                except (TypeError, ValueError):
                    pass
            if claimed is not None:
                act['claimed'] = bool(claimed)
            entry['activity'] = act

        return self._mutate(account_key, apply)

    def record_weekly_boss(self, account_key, used_delta=0, remaining=None,
                           cap=WEEKLY_BOSS_CAP, source=None, now=None):
        week = _week_tag(now)
        cap_val = max(1, int(cap or WEEKLY_BOSS_CAP))

        def apply(entry):
            prev = entry.get('weekly') if isinstance(entry.get('weekly'), dict) else {}
            same_week = prev.get('week') == week
            weekly = {
                'week': week,
                'boss_cap': cap_val,
                'boss_used': int(prev.get('boss_used') or 0) if same_week else 0,
                'garden_done': bool(prev.get('garden_done', False)) if same_week else False,
            }
            if source:
                weekly['source'] = str(source)
            elif same_week and prev.get('source'):
                weekly['source'] = prev['source']
            if remaining is not None:
                rem = max(0, min(cap_val, int(remaining)))
                weekly['boss_used'] = max(0, cap_val - rem)
            elif used_delta:
                weekly['boss_used'] = max(0, min(cap_val, weekly['boss_used'] + int(used_delta)))
            weekly['boss_remaining'] = max(0, cap_val - weekly['boss_used'])
            weekly['updated_at'] = _now_iso(now)
            entry['weekly'] = weekly

        return self._mutate(account_key, apply)

    def record_weekly_garden(self, account_key, done=True, now=None):
        week = _week_tag(now)

        def apply(entry):
            prev = entry.get('weekly') if isinstance(entry.get('weekly'), dict) else {}
            same_week = prev.get('week') == week
            cap_val = int(prev.get('boss_cap') or WEEKLY_BOSS_CAP) if same_week else WEEKLY_BOSS_CAP
            used = int(prev.get('boss_used') or 0) if same_week else 0
            weekly = {
                'week': week,
                'boss_cap': cap_val,
                'boss_used': used,
                'boss_remaining': max(0, cap_val - used),
                'garden_done': bool(done),
                'updated_at': _now_iso(now),
                'source': prev.get('source') or 'game',
            }
            entry['weekly'] = weekly

        return self._mutate(account_key, apply)

    def apply_widget_payload(self, account_key, payload, role_info=None, now=None):
        """Persist KuroBBS widget response into ``account_key``'s profile."""
        if not isinstance(payload, dict):
            return None
        today = game_day(_now_naive(now))

        def apply(entry):
            role = role_info if isinstance(role_info, dict) else {}
            name = payload.get('roleName') or role.get('roleName')
            if isinstance(name, str) and name.strip():
                entry['nickname'] = name.strip()
            rid = payload.get('roleId') or role.get('roleId')
            if rid:
                entry['feature_code'] = str(rid).strip()
                entry['kuro_role_id'] = str(rid).strip()
            lvl = role.get('gameLevel') or payload.get('gameLevel')
            if lvl:
                try:
                    entry['union_level'] = int(lvl)
                except (TypeError, ValueError):
                    pass

            energy = payload.get('energyData')
            store_energy = payload.get('storeEnergyData')
            if isinstance(energy, dict) and energy.get('cur') is not None:
                cur = max(0, int(energy.get('cur') or 0))
                total = max(1, int(energy.get('total') or DAILY_STAMINA_CAP))
                backup_cur = None
                backup_max = BACKUP_STAMINA_CAP
                if isinstance(store_energy, dict) and store_energy.get('cur') is not None:
                    backup_cur = max(0, int(store_energy.get('cur') or 0))
                    backup_max = max(1, int(store_energy.get('total') or BACKUP_STAMINA_CAP))
                prev_stamina = entry.get('stamina') if isinstance(entry.get('stamina'), dict) else {}
                skip_overwrite = False
                if prev_stamina.get('source') == 'game' and prev_stamina.get('updated_at'):
                    try:
                        prev_naive = _parse_iso(str(prev_stamina['updated_at']))
                        if prev_naive is None:
                            raise ValueError('invalid updated_at')
                        cur_naive = _now_naive(now)
                        refresh_ts = payload.get('refreshTimeStamp')
                        if refresh_ts:
                            try:
                                kuro_dt = datetime.fromtimestamp(float(refresh_ts) / (1000.0 if float(refresh_ts) > 1e12 else 1.0))
                                if kuro_dt < prev_naive:
                                    skip_overwrite = True
                            except (TypeError, ValueError, OSError):
                                pass
                        elif (cur_naive - prev_naive).total_seconds() < 900:
                            skip_overwrite = True
                    except (TypeError, ValueError):
                        pass
                if not skip_overwrite:
                    entry['stamina'] = {
                        'current': cur,
                        'max': total,
                        'backup': backup_cur if backup_cur is not None else prev_stamina.get('backup'),
                        'backup_max': backup_max,
                        'updated_at': _now_iso(now),
                        'source': 'kuro',
                    }

            liveness = payload.get('livenessData')
            if isinstance(liveness, dict) and liveness.get('cur') is not None:
                prev_act = entry.get('activity') if isinstance(entry.get('activity'), dict) else {}
                claimed = bool(prev_act.get('claimed', False)) if prev_act.get('date') == today else False
                entry['activity'] = {
                    'date': today,
                    'points': max(0, int(liveness.get('cur') or 0)),
                    'max': max(1, int(liveness.get('total') or 100)),
                    'claimed': claimed,
                    'updated_at': _now_iso(now),
                }

            bp = payload.get('battlePassData')
            bp_item = bp[0] if isinstance(bp, list) and bp else (bp if isinstance(bp, dict) else None)
            if isinstance(bp_item, dict):
                entry['battle_pass'] = {
                    'level': int(bp_item.get('level') or 0),
                    'exp': int(bp_item.get('cur') or 0),
                    'max_exp': max(1, int(bp_item.get('total') or 12000)),
                }

            rouge = payload.get('weeklyRougeData')
            if isinstance(rouge, dict) and rouge.get('total'):
                try:
                    r_cur = int(rouge.get('cur') or 0)
                    r_total = int(rouge.get('total') or 0)
                    if r_total > 0 and r_cur >= r_total:
                        week = _week_tag(now)
                        prev_w = entry.get('weekly') if isinstance(entry.get('weekly'), dict) else {}
                        same_week = prev_w.get('week') == week
                        cap_val = int(prev_w.get('boss_cap') or WEEKLY_BOSS_CAP) if same_week else WEEKLY_BOSS_CAP
                        used = int(prev_w.get('boss_used') or 0) if same_week else 0
                        entry['weekly'] = {
                            'week': week,
                            'boss_cap': cap_val,
                            'boss_used': used,
                            'boss_remaining': max(0, cap_val - used),
                            'garden_done': True,
                            'updated_at': prev_w.get('updated_at') or _now_iso(now),
                            'source': prev_w.get('source') or 'kuro',
                        }
                except (TypeError, ValueError):
                    pass

        return self._mutate(account_key, apply)

    def record_current_team(self, account_key, members, now=None):
        """Persist the active 3-character team for ``account_key`` (or default slot).

        Only stores when ``members`` has exactly 3 distinct non-empty names and
        none of them is ``'BaseChar'`` (unrecognized placeholder).
        """
        cleaned = []
        seen = set()
        for member in members or ():
            name = str(member or '').strip()
            if not name or name == 'BaseChar':
                return None
            lower = name.casefold()
            if lower in seen:
                return None
            seen.add(lower)
            cleaned.append(name)
        if len(cleaned) != 3:
            return None
        if isinstance(account_key, (tuple, list)):
            account_key = account_key[0] if account_key else ''
        key = str(account_key or '').strip()
        if not key or _is_internal_or_corrupt_key(key):
            key = DEFAULT_TEAM_ACCOUNT

        def apply(entry):
            entry['current_team'] = {
                'members': list(cleaned),
                'updated_at': _now_iso(now),
            }

        return self._mutate(key, apply)

    def get_current_team(self, account_key=''):
        """Return the last recorded 3-character team list for ``account_key``, or ``[]``."""
        key = str(account_key or '').strip() or DEFAULT_TEAM_ACCOUNT
        data = self.load()
        profiles = data.get('profiles') if isinstance(data, dict) else None
        if not isinstance(profiles, dict):
            return []
        entry = profiles.get(key)
        if not isinstance(entry, dict):
            return []
        team = entry.get('current_team')
        if not isinstance(team, dict):
            return []
        members = team.get('members')
        if not isinstance(members, list) or len(members) != 3:
            return []
        cleaned = [str(m or '').strip() for m in members]
        if any(not m or m == 'BaseChar' for m in cleaned):
            return []
        return cleaned

    def delete_profile(self, account_key):
        """Delete ``account_key`` from ``AccountProfiles.json``. Returns True if removed."""
        key = str(account_key or '').strip()
        if not key:
            return False
        with _PROFILE_LOCK:
            data = self.load()
            profiles = data.get('profiles')
            if not isinstance(profiles, dict) or key not in profiles:
                return False
            profiles.pop(key, None)
            self._save(data)
            return True

    def _save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                                             prefix='.AccountProfiles-', suffix='.tmp',
                                             delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(content + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            for attempt in range(5):
                try:
                    os.replace(temporary, self.path)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.02)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()


def _kuro_post(url, token, form_data, dev_code='', timeout=8):
    headers = {
        'token': token,
        'source': 'h5',
        'devCode': dev_code or uuid.uuid4().hex.upper(),
        'Content-Type': 'application/x-www-form-urlencoded; charset=utf-8',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    }
    body = urlparse.urlencode(form_data).encode('utf-8')
    req = urlrequest.Request(url, data=body, headers=headers, method='POST')
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', errors='replace')
    except urlerror.URLError as exc:
        raise RuntimeError(f'网络请求失败：{exc.reason}') from exc
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError('库街区返回数据格式异常') from exc
    code = parsed.get('code')
    if code != 200:
        msg = parsed.get('msg') or f'错误码 {code}'
        raise RuntimeError(f'库街区接口返回失败：{msg}')
    return parsed.get('data')


def fetch_kuro_widget(token, role_id='', user_id='', dev_code='', timeout=8):
    """Fetch online launcher-like Waveplate/activity widget via user KuroBBS token."""
    token = str(token or '').strip()
    if not token:
        raise RuntimeError('未配置库街区 Token')
    code = str(dev_code or '').strip() or uuid.uuid4().hex.upper()
    role_info = {}
    rid = str(role_id or '').strip()
    uid = str(user_id or '').strip()
    if not rid:
        role_data = _kuro_post(
            KURO_ROLE_DEFAULT_URL, token, {'gameId': WW_GAME_ID}, dev_code=code, timeout=timeout,
        )
        candidates = []
        if isinstance(role_data, dict):
            candidates = role_data.get('defaultRoleList') or role_data.get('roleList') or []
            if not candidates and role_data.get('roleId'):
                candidates = [role_data]
        elif isinstance(role_data, list):
            candidates = role_data
        if candidates and isinstance(candidates[0], dict):
            role_info = candidates[0]
            rid = str(role_info.get('roleId') or '').strip()
            uid = uid or str(role_info.get('userId') or '').strip()
    payload = _kuro_post(
        KURO_WIDGET_REFRESH_URL,
        token,
        {
            'type': '1',
            'sizeType': '2',
            'gameId': WW_GAME_ID,
            'roleId': rid,
            'userId': uid,
        },
        dev_code=code,
        timeout=timeout,
    )
    return {
        'payload': payload if isinstance(payload, dict) else {},
        'role_info': role_info,
        'dev_code': code,
    }


def _match_account_key(report_key, report_row, known_keys):
    """Resolve the canonical account_key corresponding to a DailyReport entry."""
    if report_key in known_keys:
        return report_key
    masked_counts = {}
    masked_map = {}
    for k in known_keys:
        mk = mask_account(k)
        masked_counts[mk] = masked_counts.get(mk, 0) + 1
        masked_map[mk] = k
    if report_key in masked_map and masked_counts.get(report_key, 0) == 1:
        return masked_map[report_key]
    display = str(report_row.get('account') or '')
    if display in masked_map and masked_counts.get(display, 0) == 1:
        return masked_map[display]
    return report_key


def _merge_report_rows(existing, incoming):
    """Merge two DailyReport account entries mapped onto the same canonical key."""
    if not isinstance(existing, dict):
        return incoming
    if not isinstance(incoming, dict):
        return existing
    merged = deepcopy(existing)
    merged['groups'] = list(existing.get('groups') or []) + list(incoming.get('groups') or [])
    if incoming.get('status') == 'failed' or existing.get('status') not in ('failed', 'success'):
        merged['status'] = incoming.get('status') or merged.get('status')
    if (incoming.get('finished_at') or '') > (existing.get('finished_at') or ''):
        merged['finished_at'] = incoming.get('finished_at')
    if not merged.get('server') and incoming.get('server'):
        merged['server'] = incoming.get('server')
    return merged


def _step_succeeded(step, keyword):
    if not isinstance(step, dict) or step.get('status') == 'failed':
        return False
    return keyword in str(step.get('name', '')) and step.get('status') == 'success'


def _weekly_boss_runs_in_report(report_row):
    used = 0
    for group in (report_row.get('groups') or []):
        if not isinstance(group, dict):
            continue
        for step in (group.get('steps') or []):
            if not isinstance(step, dict):
                continue
            if '战歌重奏' in str(step.get('name', '')):
                used += step_run_count(step)
    return used


def _has_garden_in_report(report_row):
    for group in (report_row.get('groups') or []):
        if not isinstance(group, dict):
            continue
        if '梦幻游园' in str(group.get('name', '')):
            for step in (group.get('steps') or []):
                if isinstance(step, dict) and step.get('status') == 'success':
                    return True
        for step in (group.get('steps') or []):
            if _step_succeeded(step, '梦幻游园') or _step_succeeded(step, '周度游历奖励'):
                return True
    return False


def _ban_view(profile, now=None):
    ban = profile.get('ban') if isinstance(profile, dict) else None
    if not isinstance(ban, dict) or not ban.get('active', True):
        return None
    banned_raw = str(ban.get('banned_at') or '').strip()
    if not banned_raw:
        return None
    unban_raw = str(ban.get('unban_at') or '').strip()
    unban_dt = _parse_iso(unban_raw)
    cur_dt = _now_naive(now)
    remaining_text = str(ban.get('remaining_text') or '')
    if unban_dt is not None:
        left_seconds = int((_now_naive(unban_dt) - cur_dt).total_seconds())
        if left_seconds <= 0:
            return None
        days, rem = divmod(left_seconds, 86400)
        hours, rem = divmod(rem, 3600)
        minutes = rem // 60
        remaining_text = f'{days}天{hours}小时{minutes}分钟' if days else f'{hours}小时{minutes}分钟'

    def _fmt(iso_str):
        dt = _parse_iso(iso_str)
        return dt.strftime('%Y-%m-%d %H:%M') if dt is not None else (iso_str[:16].replace('T', ' ') if iso_str else '—')

    return {
        'active': True,
        'banned_at': banned_raw,
        'banned_at_text': _fmt(banned_raw),
        'unban_at': unban_raw,
        'unban_text': _fmt(unban_raw) if unban_raw else '未知',
        'remaining_text': remaining_text or '未知时长',
        'reason': str(ban.get('reason') or '账号封禁'),
    }


def build_account_cards_data(folder='configs', day=None, now=None):
    """Build rich per-account card view models for DailyReportTab (pure Python).

    Combines configured multi-account entries, feature codes, saved profiles,
    weekly completion budgets and 30-day execution history.
    """
    report_store = DailyReportStore(folder)
    dates = report_store.available_dates(now=now)
    selected_day = day or (dates[0] if dates else game_day(now))
    is_today = (selected_day == game_day(now))
    selected_moment = _day_to_moment(selected_day, now=now)
    selected_week = _week_tag(selected_moment)

    day_reports = {d: report_store.load_date(d, now=now) for d in dates}
    if selected_day not in day_reports:
        day_reports[selected_day] = report_store.load_date(selected_day, now=now)
    current_report = day_reports[selected_day]

    try:
        configured = MultiAccountConfigStore(folder).load()
    except Exception:
        configured = []
    profiles_doc = AccountProfileStore(folder).load()['profiles']
    feature_codes_map = FeatureCodeStore(folder).load()
    account_to_code = {}
    for code, acct in feature_codes_map.items():
        account_to_code.setdefault(acct, code)

    weekly_store = WeeklyCompletionStore(folder)
    weekly_data = weekly_store.load(now=selected_moment)

    ordered_keys = []
    seen = set()

    def register(key):
        if key and key not in seen and not _is_internal_or_corrupt_key(key):
            seen.add(key)
            ordered_keys.append(key)

    config_by_key = {}
    for row in configured:
        k = row.get('account_key')
        if k:
            config_by_key[k] = row
            register(k)
    for k in profiles_doc:
        register(k)
    for k in account_to_code:
        register(k)

    # Resolve DailyReport entries onto canonical account keys across all dates.
    per_day_account = {}
    for d, rep in day_reports.items():
        mapped = {}
        for r_key, r_val in (rep.get('accounts') or {}).items():
            if not isinstance(r_val, dict):
                continue
            canonical = _match_account_key(r_key, r_val, seen)
            register(canonical)
            if canonical in mapped:
                mapped[canonical] = _merge_report_rows(mapped[canonical], r_val)
            else:
                mapped[canonical] = r_val
        per_day_account[d] = mapped

    today_mapped = per_day_account.get(selected_day, {})

    # Pre-collect same-week reports to compute accurate weekly boss / garden status.
    week_days = [d for d in day_reports if _week_tag(_day_to_moment(d, now=now)) == selected_week]

    # Load KuroBBS daily check-in state (best-effort)
    checkin_state = {}
    checkin_day = selected_day
    try:
        from src.endgame.kurobbs import beijing_today, load_checkin_state
        if is_today:
            checkin_day = beijing_today(now)[0]
        local_checkin = Path(folder) / 'endgame' / 'kurobbs_checkin.json'
        if local_checkin.is_file():
            checkin_state = load_checkin_state(path=local_checkin)
        else:
            from src.endgame.accounts import kurobbs_checkin_state_path
            default_checkin = kurobbs_checkin_state_path()
            if default_checkin.is_file():
                checkin_state = load_checkin_state(path=default_checkin)
    except Exception:
        checkin_state = {}

    cards = []
    for key in ordered_keys:
        cfg = config_by_key.get(key, {})
        profile = profiles_doc.get(key, {})
        row = today_mapped.get(key)
        has_execution = isinstance(row, dict)
        row_data = row if has_execution else {}

        server = str(
            row_data.get('server')
            or cfg.get('server')
            or profile.get('server')
            or ''
        )
        display_name = str(row_data.get('account') or mask_account(key) or key)
        feature_code = str(profile.get('feature_code') or account_to_code.get(key) or '')
        nickname = str(profile.get('nickname') or '')
        union_level = profile.get('union_level')
        stamina_info = estimate_stamina(profile.get('stamina'), now=now)

        groups = row_data.get('groups') or []
        today_stamina = 0
        today_runs = 0
        dungeon_records = []
        daily_claimed_in_report = False
        for group in groups:
            if not isinstance(group, dict):
                continue
            for step in (group.get('steps') or []):
                if not isinstance(step, dict):
                    continue
                runs = step_run_count(step)
                st = int(step.get('stamina') or 0)
                today_stamina += st
                today_runs += runs
                if _step_succeeded(step, '领取活跃度奖励'):
                    daily_claimed_in_report = True
                dungeon_records.append({
                    'group': str(group.get('name') or ''),
                    'name': str(step.get('name') or ''),
                    'sub': str(step.get('sub') or ''),
                    'count': runs,
                    'stamina': st,
                    'status': str(step.get('status') or 'success'),
                    'time': str(step.get('time') or ''),
                    'reward': list(step.get('reward') or []),
                })

        act = profile.get('activity') if isinstance(profile.get('activity'), dict) else {}
        act_matches_day = act.get('date') == selected_day
        daily_claimed = daily_claimed_in_report or (act_matches_day and bool(act.get('claimed')))
        daily_points = act.get('points') if act_matches_day else None
        daily_max = int(act.get('max') or 100) if act_matches_day else 100

        # Weekly status for selected_day's ISO week
        weekly_prof = profile.get('weekly') if isinstance(profile.get('weekly'), dict) else {}
        weekly_prof_same = weekly_prof.get('week') == selected_week
        week_key = reset_week_key(selected_moment, key)
        done_ids = set(weekly_data.get(week_key, []))

        boss_cap = (
            max(1, int(weekly_prof.get('boss_cap') or WEEKLY_BOSS_CAP))
            if weekly_prof_same else WEEKLY_BOSS_CAP
        )
        boss_used_reports = sum(
            _weekly_boss_runs_in_report(per_day_account[d][key])
            for d in week_days
            if key in per_day_account.get(d, {})
        )
        boss_used_prof = int(weekly_prof.get('boss_used') or 0) if weekly_prof_same else 0
        has_explicit = weekly_prof_same or boss_used_reports > 0
        if weekly_prof_same and weekly_prof.get('source') == 'game':
            boss_used = min(boss_cap, max(0, boss_used_prof))
        else:
            boss_used = min(boss_cap, max(
                boss_used_reports,
                boss_used_prof,
                boss_cap if ('weekly_boss' in done_ids and not has_explicit) else 0,
            ))
        boss_remaining = max(0, boss_cap - boss_used)

        garden_from_reports = any(
            _has_garden_in_report(per_day_account[d][key])
            for d in week_days
            if key in per_day_account.get(d, {})
        )
        garden_done = (
            ('weekly_garden' in done_ids)
            or (weekly_prof_same and bool(weekly_prof.get('garden_done')))
            or garden_from_reports
        )

        # Build multi-day history for this account (newest first)
        history = []
        for d in sorted(dates, reverse=True):
            h_row = per_day_account.get(d, {}).get(key)
            if not isinstance(h_row, dict):
                continue
            h_stamina = 0
            h_runs = 0
            h_steps = []
            for grp in (h_row.get('groups') or []):
                if not isinstance(grp, dict):
                    continue
                for stp in (grp.get('steps') or []):
                    if not isinstance(stp, dict):
                        continue
                    r = step_run_count(stp)
                    s_val = int(stp.get('stamina') or 0)
                    h_stamina += s_val
                    h_runs += r
                    if r > 0:
                        h_steps.append(f"{stp.get('name', '')}×{r}")
            history.append({
                'date': d,
                'status': str(h_row.get('status') or ''),
                'finished_at': str(h_row.get('finished_at') or ''),
                'plan': str(h_row.get('plan') or ''),
                'stamina': h_stamina,
                'runs': h_runs,
                'summary': '、'.join(h_steps[:5]) + ('…' if len(h_steps) > 5 else ''),
            })

        status = str(row_data.get('status') or ('idle' if not has_execution else 'partial'))
        ban_info = _ban_view(profile, now=now)
        if ban_info and is_today and status != 'success':
            status = 'banned'
        cloud_info = {'has_session': False, 'updated_at': '', 'cookie_count': 0}
        try:
            from src.cloud_compat import cloud_session_status
            cloud_info = cloud_session_status(key, config_folder=folder) or cloud_info
        except Exception:
            pass
        checkin_entry = checkin_state.get(key) if isinstance(checkin_state, dict) else None
        kuro_checkin_date = str(checkin_entry.get('last_date') or '') if isinstance(checkin_entry, dict) else ''
        kuro_checkin_done = isinstance(checkin_entry, dict) and kuro_checkin_date == checkin_day
        kuro_checkin_summary = str(checkin_entry.get('summary') or '') if kuro_checkin_done else ''
        cards.append({
            'account_key': key,
            'account': display_name,
            'server': server,
            'enabled': bool(cfg.get('enabled', True)),
            'has_execution': has_execution,
            'status': status,
            'ban': ban_info,
            'finished_at': str(row_data.get('finished_at') or ''),
            'plan': str(row_data.get('plan') or ''),
            'groups': groups,
            'nickname': nickname,
            'union_level': union_level,
            'feature_code': feature_code,
            'stamina': stamina_info,
            'today_stamina': today_stamina,
            'today_runs': today_runs,
            'daily_claimed': daily_claimed,
            'daily_points': daily_points,
            'daily_max': daily_max,
            'weekly_boss_remaining': boss_remaining,
            'weekly_boss_cap': boss_cap,
            'weekly_boss_used': boss_used,
            'weekly_garden_done': garden_done,
            'battle_pass': profile.get('battle_pass') if isinstance(profile.get('battle_pass'), dict) else None,
            'dungeon_records': dungeon_records,
            'history': history,
            'has_kuro_token': bool(profile.get('kuro_token') or profile.get('kuro_app_token')),
            'kuro_token': str(profile.get('kuro_token') or ''),
            'kuro_app_token': str(profile.get('kuro_app_token') or ''),
            'kuro_user_id': str(profile.get('kuro_user_id') or ''),
            'kuro_role_id': str(profile.get('kuro_role_id') or ''),
            'dev_code': str(profile.get('dev_code') or ''),
            'has_cloud_session': bool(cloud_info.get('has_session')),
            'cloud_session_state': str(cloud_info.get('state') or 'none'),
            'cloud_session_expired': bool(cloud_info.get('expired')),
            'cloud_session_updated_at': str(cloud_info.get('updated_at') or ''),
            'cloud_session_checked_at': str(cloud_info.get('last_checked_at') or ''),
            'cloud_session_expired_reason': str(cloud_info.get('expired_reason') or ''),
            'cloud_cookie_count': int(cloud_info.get('cookie_count') or 0),
            'cloud_remaining_minutes': cloud_info.get('remaining_minutes'),
            'cloud_remaining_text': str(cloud_info.get('remaining_text') or ''),
            'cloud_playtime_updated_at': str(cloud_info.get('playtime_updated_at') or ''),
            'cloud_playtime_source': str(cloud_info.get('playtime_source') or ''),
            'kuro_checkin_done': kuro_checkin_done,
            'kuro_checkin_date': kuro_checkin_date,
            'kuro_checkin_summary': kuro_checkin_summary,
        })

    return {
        'date': selected_day,
        'dates': dates,
        'cards': cards,
    }


def delete_account_card(folder, account_key):
    """Delete an account card's profile and daily report history.

    For non-configured accounts (e.g. fallback ``本地账号``), also removes any
    feature-code mappings so the card does not immediately reappear on refresh.
    Never removes multi-account login credentials from ``MultiAccountConfigStore``.
    """
    key = str(account_key or '').strip()
    if not key:
        return {
            'profile_deleted': False,
            'report_days_removed': 0,
            'feature_codes_removed': 0,
            'is_configured': False,
        }
    configured_keys = set()
    try:
        for row in MultiAccountConfigStore(folder).load():
            if isinstance(row, dict) and row.get('account_key'):
                configured_keys.add(str(row['account_key']).strip())
    except Exception:
        configured_keys = set()
    is_configured = key in configured_keys
    profile_deleted = AccountProfileStore(folder).delete_profile(key)
    report_days_removed = DailyReportStore(folder).delete_account(key)
    feature_codes_removed = 0
    if not is_configured:
        try:
            feature_codes_removed = FeatureCodeStore(folder).remove_account(key)
        except Exception:
            feature_codes_removed = 0
    return {
        'profile_deleted': profile_deleted,
        'report_days_removed': report_days_removed,
        'feature_codes_removed': feature_codes_removed,
        'is_configured': is_configured,
    }
