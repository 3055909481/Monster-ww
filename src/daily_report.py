"""Per-account daily execution report (game-day based, latest day only).

Pure-Python store: no Mon / Qt imports, so it can be unit tested directly and
stays importable in the frozen build. All write failures are swallowed by the
caller; a broken report must never break an automation run.

Storage: configs/DailyReport.json
    {
      "date": "2026-11-29",
      "accounts": {
        "138****6688": {
          "account": "138****6688", "server": "国服", "status": "success",
          "finished_at": "...", "plan": "默认",
          "groups": [
            {"name": "日常一条龙", "kind": "routine",
             "steps": [{"name": "凝素领域", "count": 3, "stamina": 120,
                        "sub": "...", "reward": [...], "time": "06:12"}]}
          ]
        }
      }
    }

Only the latest game day is kept: loading a file stamped with an older day
returns an empty report, so yesterday's rows never leak into today's view.
"""

import json
import os
import tempfile
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path

REPORT_NAME = 'DailyReport.json'
RESET_HOUR = 4

# entry_id -> (display name, default stamina per run, reward categories)
ENTRY_META = {
    'claim_daily': ('领取活跃度奖励 / 邮件', 0, ('星声', '贝币')),
    'battle_pass': ('领取先约电台经验与等级奖励', 0, ('电台经验',)),
    'weekly_garden': ('周度游历奖励（梦幻游园）', 0, ('活动币',)),
    'simulation': ('模拟领域', 40, ('共鸣者经验', '武器经验', '贝币')),
    'forgery': ('凝素领域', 40, ('武器素材', '技能素材')),
    'tacet': ('无音清剿', 60, ('声骸', '调谐器')),
    'nightmare_nest': ('梦魇巢穴', 0, ('声骸',)),
    'boss_challenge': ('讨伐强敌', 60, ('贝币', '声骸')),
    'weekly_boss': ('战歌重奏', 60, ('星声', '技能材料')),
    'training_guide': ('培养目标自动补齐', 0, ()),
}


def game_day(now=None):
    """Wuthering Waves day resets at 04:00 local; before that = previous day."""
    moment = now or datetime.now()
    if moment.hour < RESET_HOUR:
        moment = moment - timedelta(days=1)
    return moment.date().isoformat()


def empty_report(now=None):
    return {'date': game_day(now), 'accounts': {}}


def mask_account(key):
    """Reuse the project's account masking rule without importing Mon."""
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
    return key


def step_label(entry_id, params=None, name=None):
    """Build the display name for a routine step, with key params as subtitle."""
    meta = ENTRY_META.get(entry_id)
    base = name or (meta[0] if meta else entry_id)
    pairs = params if isinstance(params, dict) else {}
    detail = []
    for key in ('地区', '武器类型', '无音区', 'BOSS', '周本', '材料', '目标角色'):
        value = pairs.get(key)
        if value and str(value).strip():
            detail.append(str(value).strip())
    return base, ' / '.join(detail)


class DailyReportStore:
    """Atomic JSON store of the latest game day's per-account execution."""

    def __init__(self, folder='configs'):
        self.path = Path(folder) / REPORT_NAME

    def load(self, now=None):
        try:
            with self.path.open(encoding='utf-8') as stream:
                data = json.load(stream)
        except (OSError, ValueError):
            return empty_report(now)
        if not isinstance(data, dict) or data.get('date') != game_day(now):
            return empty_report(now)
        accounts = data.get('accounts')
        if not isinstance(accounts, dict):
            return empty_report(now)
        return {'date': data['date'], 'accounts': accounts}

    def record_step(self, entry_id, params, used_stamina, account='', server='',
                    status='success', plan='', name=None, reward=None,
                    finished_at=None, now=None):
        """Record one routine step. Upserts the account/group/step in the store.

        ``used_stamina`` is the real amount spent (double-claim counts twice),
        converted to ``count = used / per_run``. When stamina is free (0 per run)
        we record count=1 for a completed action.
        """
        data = self.load(now)
        display = mask_account(account)
        key = account or display or '本地账号'
        display_name, sub = step_label(entry_id, params, name=name)
        meta = ENTRY_META.get(entry_id)
        per_run = meta[1] if meta else 0
        count = int(used_stamina // per_run) if per_run > 0 and used_stamina > 0 else \
            (1 if status == 'success' else 0)
        rewards = list(reward) if reward else (list(meta[2]) if meta and status == 'success' else [])
        step = {
            'name': display_name,
            'count': count,
            'stamina': int(used_stamina or 0),
            'sub': sub,
            'reward': rewards,
            'status': status,
            'time': datetime.now().astimezone().strftime('%H:%M'),
        }
        account_row = data['accounts'].get(key)
        if not isinstance(account_row, dict) or account_row.get('date') != data['date']:
            account_row = {
                'account': display, 'server': server or '', 'status': status,
                'finished_at': finished_at or datetime.now().astimezone().isoformat(timespec='seconds'),
                'plan': plan or '', 'groups': [], 'date': data['date'],
            }
        else:
            account_row['server'] = server or account_row.get('server', '')
            account_row['status'] = status
            account_row['finished_at'] = finished_at or datetime.now().astimezone().isoformat(timespec='seconds')
            if plan:
                account_row['plan'] = plan
        groups = account_row.setdefault('groups', [])
        if not isinstance(groups, list):
            groups = account_row['groups'] = []
        group = next((g for g in groups if isinstance(g, dict)
                      and g.get('name') == '日常一条龙'), None)
        if group is None:
            group = {'name': '日常一条龙', 'kind': 'routine', 'steps': []}
            groups.append(group)
        steps = group.setdefault('steps', [])
        if not isinstance(steps, list):
            steps = group['steps'] = []
        steps.append(step)
        data['accounts'][key] = account_row
        self._save(data)
        return step

    def record_task(self, group_name, account='', server='', status='success',
                    count=1, stamina=0, sub='', reward=None, plan='',
                    finished_at=None, now=None):
        """Record a standalone task (e.g. Garden / Rahai) as its own group."""
        data = self.load(now)
        display = mask_account(account)
        key = account or display or '本地账号'
        account_row = data['accounts'].get(key)
        if not isinstance(account_row, dict) or account_row.get('date') != data['date']:
            account_row = {
                'account': display, 'server': server or '', 'status': status,
                'finished_at': finished_at or datetime.now().astimezone().isoformat(timespec='seconds'),
                'plan': plan or '', 'groups': [], 'date': data['date'],
            }
        else:
            account_row['server'] = server or account_row.get('server', '')
            # A later standalone task finishing successfully shouldn't hide an
            # earlier routine failure; keep the worst status seen today.
            if status == 'failed' or account_row.get('status') not in ('success', 'failed'):
                account_row['status'] = status
            account_row['finished_at'] = finished_at or datetime.now().astimezone().isoformat(timespec='seconds')
        groups = account_row.setdefault('groups', [])
        if not isinstance(groups, list):
            groups = account_row['groups'] = []
        group = next((g for g in groups if isinstance(g, dict) and g.get('name') == group_name), None)
        if group is None:
            group = {'name': group_name, 'kind': 'solo', 'steps': []}
            groups.append(group)
        steps = group.setdefault('steps', [])
        if not isinstance(steps, list):
            steps = group['steps'] = []
        step = {
            'name': group_name, 'count': max(1, int(count or 1)),
            'stamina': max(0, int(stamina or 0)), 'sub': sub or '',
            'reward': list(reward or []), 'status': status,
            'time': datetime.now().astimezone().strftime('%H:%M'),
        }
        steps.append(step)
        data['accounts'][key] = account_row
        self._save(data)
        return step

    def _save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                             dir=self.path.parent,
                                             prefix='.DailyReport-', suffix='.tmp',
                                             delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(content + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()


# --- stamina probe -----------------------------------------------------
# BaseWWTask.use_stamina() records every real stamina spend here. The routine
# task clears it before a step and reads it after, so each step's stamina and
# run count reflect what actually happened (including double claims).

_probe_stamina = 0


def probe_stamina(used):
    """Accumulate a real stamina spend into the current step's probe."""
    global _probe_stamina
    try:
        _probe_stamina += int(used or 0)
    except (TypeError, ValueError):
        pass


def take_step_stamina():
    """Return and reset the stamina accumulated for the current step."""
    global _probe_stamina
    value = _probe_stamina
    _probe_stamina = 0
    return value


def reset_probe():
    """Clear any stale probe value (called at routine start)."""
    global _probe_stamina
    _probe_stamina = 0


def summarize(report):
    """Aggregate KPI values for a loaded report (pure, no I/O)."""
    accounts = report.get('accounts', {}) if isinstance(report, dict) else {}
    rows = [row for row in accounts.values() if isinstance(row, dict)]
    total = len(rows)
    success = sum(row.get('status') == 'success' for row in rows)
    stamina = 0
    step_runs = 0
    for row in rows:
        for group in (row.get('groups') or []):
            if not isinstance(group, dict):
                continue
            for step in (group.get('steps') or []):
                if not isinstance(step, dict):
                    continue
                stamina += int(step.get('stamina') or 0)
                step_runs += int(step.get('count') or 0)
    return {
        'total': total, 'success': success,
        'partial': sum(row.get('status') not in ('success', 'failed') for row in rows),
        'failed': sum(row.get('status') == 'failed' for row in rows),
        'stamina': stamina, 'step_runs': step_runs,
    }
