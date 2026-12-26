"""Per-account daily execution report (game-day based).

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
      },
      "archive": {
        "2026-11-28": {"accounts": { ... }},
        "2026-11-27": {"accounts": { ... }}
      }
    }

The top-level ``date``/``accounts`` is always the current game day so every
existing writer/reader keeps working. ``archive`` keeps the last HISTORY_DAYS
game days for the report tab's date switcher. ``load()`` deliberately returns
an empty report for a stale top-level date, so yesterday's rows never leak
into today's view; ``load_date()`` explicitly fetches an archived day.
"""

import json
import os
import tempfile
import threading
import time
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path

_STORE_LOCK = threading.RLock()

REPORT_NAME = 'DailyReport.json'
RESET_HOUR = 4
HISTORY_DAYS = 30

# entry_id -> (display name, default stamina per run, reward categories)
ENTRY_META = {
    'claim_daily': ('领取活跃度奖励 / 邮件', 0, ('星声', '贝币')),
    'redeem_code': ('使用兑换码', 0, ('星声', '贝币')),
    'battle_pass': ('领取先约电台经验与等级奖励', 0, ('电台经验',)),
    'weekly_garden': ('周度游历奖励（梦幻游园）', 0, ('活动币',)),
    'simulation': ('模拟领域', 40, ('共鸣者经验', '武器经验', '贝币')),
    'forgery': ('凝素领域', 40, ('武器素材', '技能素材')),
    'tacet': ('无音清剿', 60, ('声骸', '调谐器')),
    'nightmare_nest': ('梦魇巢穴', 0, ('声骸',)),
    'farm_4c_echo': ('刷4C声骸', 0, ('声骸',)),
    'boss_challenge': ('讨伐强敌', 60, ('贝币', '声骸')),
    'weekly_boss': ('战歌重奏', 60, ('星声', '技能材料')),
    'training_guide': ('培养目标自动补齐', 40, ('技能材料', '贝币')),
    'ak_start': ('启动 AK 加速器', 0, ()),
    'ak_stop': ('停止 AK 加速器', 0, ()),
}

# Standalone task class -> (display name, stamina per run, reward categories).
# Any task that spends Waveplates is reported here even when it runs outside
# the routine pipeline; routine context is excluded by set_routine_active().
TASK_LABELS = {
    'DomainTask': ('领域挑战', 40, ('武器素材', '技能素材')),
    'ForgeryTask': ('凝素领域', 40, ('武器素材', '技能素材')),
    'SimulationTask': ('模拟领域', 40, ('共鸣者经验', '武器经验', '贝币')),
    'TrainingGuideTask': ('培养目标自动补齐', 40, ('技能材料', '贝币')),
    'TacetTask': ('无音清剿', 60, ('声骸', '调谐器')),
    'CultivationTask': ('培养目标材料领取', 60, ('技能材料', '声骸')),
}

EXTRA_TASK_LABELS = {
    'FarmEchoTask': ('讨伐强敌', 60, ('贝币', '声骸')),
}

# display name -> real Waveplate cost per run. Used to reconcile the displayed
# run count with the recorded stamina; a step that spent nothing ran zero times.
STAMINA_COSTS = {
    meta[0]: meta[1]
    for meta in list(ENTRY_META.values()) + list(TASK_LABELS.values()) + list(EXTRA_TASK_LABELS.values())
    if meta[1] > 0
}


def step_run_count(step):
    """Actual run count derived from stamina, not from a successful no-op.

    A routine step that was already finished today spends 0 Waveplates but is
    still reported as successful. Recording it as one run made ``次数`` and
    ``体力`` disagree (e.g. 模拟领域×6 + 无音清剿×1 showing only 240 点).
    Free reward claims (cost 0) still count as one completed action.
    """
    if not isinstance(step, dict):
        return 0
    name = str(step.get('name', ''))
    per_run = STAMINA_COSTS.get(name, 0)
    if per_run > 0:
        try:
            return max(0, int(step.get('stamina') or 0) // per_run)
        except (TypeError, ValueError):
            return 0
    if step.get('status') == 'failed':
        return 0
    try:
        return max(1, int(step.get('count') or 1))
    except (TypeError, ValueError):
        return 1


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
    if entry_id == 'redeem_code':
        from src.task.routine.RedeemCodes import REDEEM_CODES_KEY, parse_redeem_codes
        codes = parse_redeem_codes(pairs.get(REDEEM_CODES_KEY))
        return base, (f'{len(codes)} 个兑换码' if codes else '')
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

    def _read_raw(self):
        """Return the whole on-disk document, including the date archive."""
        try:
            with self.path.open(encoding='utf-8') as stream:
                data = json.load(stream)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def load(self, now=None):
        """Current game day only. A stale top-level date yields an empty report."""
        data = self._read_raw()
        if not data or data.get('date') != game_day(now):
            return empty_report(now)
        accounts = data.get('accounts')
        if not isinstance(accounts, dict):
            return empty_report(now)
        return {'date': data['date'], 'accounts': accounts}

    def load_date(self, day, now=None):
        """Explicitly load one archived game day; missing days return empty."""
        if not day:
            return empty_report(now)
        data = self._read_raw()
        if data.get('date') == day and isinstance(data.get('accounts'), dict):
            return {'date': day, 'accounts': data['accounts']}
        archive = data.get('archive')
        if isinstance(archive, dict):
            entry = archive.get(day)
            if isinstance(entry, dict) and isinstance(entry.get('accounts'), dict):
                return {'date': day, 'accounts': entry['accounts']}
        return {'date': day, 'accounts': {}}

    def available_dates(self, now=None):
        """All selectable game days, newest first; today is always present."""
        data = self._read_raw()
        dates = {game_day(now)}
        current = data.get('date')
        if isinstance(current, str) and isinstance(data.get('accounts'), dict) \
                and data['accounts']:
            dates.add(current)
        archive = data.get('archive')
        if isinstance(archive, dict):
            for day, entry in archive.items():
                if isinstance(day, str) and isinstance(entry, dict) \
                        and isinstance(entry.get('accounts'), dict):
                    dates.add(day)
        return sorted(dates, reverse=True)

    def record_step(self, entry_id, params, used_stamina, account='', server='',
                    status='success', plan='', name=None, reward=None,
                    finished_at=None, now=None):
        """Record one routine step. Upserts the account/group/step in the store.

        ``used_stamina`` is the real amount spent (double-claim counts twice),
        converted to ``count = used / per_run``. A stamina-consuming step that
        spent 0 (already done today) records 0 runs; only free reward claims
        record one completed action.
        """
        with _STORE_LOCK:
            return self._record_step_unlocked(
                entry_id, params, used_stamina, account=account, server=server,
                status=status, plan=plan, name=name, reward=reward,
                finished_at=finished_at, now=now,
            )

    def _record_step_unlocked(self, entry_id, params, used_stamina, account='', server='',
                              status='success', plan='', name=None, reward=None,
                              finished_at=None, now=None):
        data = self.load(now)
        display = mask_account(account)
        key = account or display or '本地账号'
        display_name, sub = step_label(entry_id, params, name=name)
        meta = ENTRY_META.get(entry_id)
        per_run = meta[1] if meta else 0
        if per_run > 0:
            count = int(used_stamina // per_run) if used_stamina > 0 else 0
        elif entry_id == 'farm_4c_echo' and status == 'success':
            try:
                raw_count = int((params or {}).get('次数') or 1)
            except (TypeError, ValueError):
                raw_count = 1
            count = raw_count if raw_count > 0 else 1
        else:
            count = 1 if status == 'success' else 0
        rewards = list(reward) if reward else (
            list(meta[2])
            if meta and (status == 'success' or int(used_stamina or 0) > 0)
            else []
        )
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
            if status in ('failed', 'banned') or account_row.get('status') not in ('failed', 'banned'):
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
        with _STORE_LOCK:
            return self._record_task_unlocked(
                group_name, account=account, server=server, status=status,
                count=count, stamina=stamina, sub=sub, reward=reward,
                plan=plan, finished_at=finished_at, now=now,
            )

    def _record_task_unlocked(self, group_name, account='', server='', status='success',
                              count=1, stamina=0, sub='', reward=None, plan='',
                              finished_at=None, now=None):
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
            if status in ('failed', 'banned') or account_row.get('status') not in ('success', 'failed', 'banned'):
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

    def record_spend(self, label, used, account='', server='', reward=None,
                     count=None, now=None, allow_free=False):
        """Aggregate a standalone Waveplate spend into one step per task.

        Replaces the old "one step per spend" behaviour: farming 8 runs of
        Forgery produces a single ``凝素领域×8`` row instead of eight rows.
        ``allow_free`` lets zero-cost reward claims (daily activity / weekly
        pass) share the same aggregation path. Never downgrades an existing
        account status (a routine failure stays visible when a later task
        succeeds).
        """
        used = int(used or 0)
        if used <= 0 and not allow_free:
            return None
        with _STORE_LOCK:
            return self._record_spend_unlocked(
                label, used, account=account, server=server, reward=reward,
                count=count, now=now, allow_free=allow_free,
            )

    def _record_spend_unlocked(self, label, used, account='', server='', reward=None,
                               count=None, now=None, allow_free=False):
        data = self.load(now)
        display = mask_account(account)
        key = account or display or '本地账号'
        account_row = data['accounts'].get(key)
        if not isinstance(account_row, dict) or account_row.get('date') != data['date']:
            account_row = {
                'account': display, 'server': server or '', 'status': 'success',
                'finished_at': datetime.now().astimezone().isoformat(timespec='seconds'),
                'plan': '', 'groups': [], 'date': data['date'],
            }
        else:
            if server:
                account_row['server'] = server
            account_row['finished_at'] = datetime.now().astimezone().isoformat(timespec='seconds')
        groups = account_row.setdefault('groups', [])
        if not isinstance(groups, list):
            groups = account_row['groups'] = []
        group = next((g for g in groups if isinstance(g, dict)
                      and g.get('name') == label and g.get('kind') == 'solo'), None)
        if group is None:
            group = {'name': label, 'kind': 'solo', 'steps': []}
            groups.append(group)
        steps = group.setdefault('steps', [])
        if not isinstance(steps, list):
            steps = group['steps'] = []
        per_run = STAMINA_COSTS.get(label, 0)
        runs = int(count) if count is not None else \
            (int(used // per_run) if per_run > 0 else 1)
        step = next((s for s in steps if isinstance(s, dict) and s.get('name') == label), None)
        if step is None:
            step = {
                'name': label, 'count': max(1, runs), 'stamina': used,
                'sub': '', 'reward': list(reward or []), 'status': 'success',
                'time': datetime.now().astimezone().strftime('%H:%M'),
            }
            steps.append(step)
        else:
            step['count'] = int(step.get('count') or 0) + max(1, runs)
            step['stamina'] = int(step.get('stamina') or 0) + used
            step['time'] = datetime.now().astimezone().strftime('%H:%M')
            for name in (reward or []):
                if name not in step.setdefault('reward', []):
                    step['reward'].append(name)
        data['accounts'][key] = account_row
        self._save(data)
        return step

    def delete_account(self, account_key):
        """Remove ``account_key`` (and its masked display key) from today and all archived days.

        Returns the number of day buckets modified.
        """
        raw_key = str(account_key or '').strip()
        if not raw_key:
            return 0
        targets = {raw_key}
        masked = mask_account(raw_key)
        if masked:
            targets.add(masked)
        with _STORE_LOCK:
            data = self._read_raw()
            if not data:
                return 0
            modified_days = set()
            top_day = data.get('date')
            top_accounts = data.get('accounts')
            if isinstance(top_accounts, dict):
                removed = False
                for key in list(top_accounts):
                    if key in targets:
                        top_accounts.pop(key, None)
                        removed = True
                if removed:
                    modified_days.add(str(top_day or '__top__'))
            archive = data.get('archive')
            if isinstance(archive, dict):
                for day, entry in archive.items():
                    if not isinstance(entry, dict):
                        continue
                    accs = entry.get('accounts')
                    if not isinstance(accs, dict):
                        continue
                    removed = False
                    for key in list(accs):
                        if key in targets:
                            accs.pop(key, None)
                            removed = True
                    if removed:
                        modified_days.add(str(day))
            if not modified_days:
                return 0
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
            return len(modified_days)

    def _save(self, data):
        # Keep the top-level document shaped for existing readers while
        # archiving this game day for the tab's date switcher.
        archive = self._read_raw().get('archive')
        if not isinstance(archive, dict):
            archive = {}
        day = data.get('date')
        if day and isinstance(data.get('accounts'), dict):
            archive[day] = {'accounts': deepcopy(data['accounts'])}
        for stale in sorted(archive)[:-HISTORY_DAYS]:
            archive.pop(stale, None)
        stored = dict(data)
        stored['archive'] = archive
        self.path.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(stored, ensure_ascii=False, indent=2, allow_nan=False)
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


# Standalone-task accounting ------------------------------------------------
# Routine sub-steps are recorded by RoutineTask._record_daily_step from the
# stamina probe; standalone tasks must not create a duplicate solo group for
# the very same spend. The pipeline marks itself active while running a step.

_routine_active = False


def set_routine_active(flag=True):
    global _routine_active
    _routine_active = bool(flag)


def is_routine_active():
    return _routine_active


def task_label(task_name):
    """Display label / reward categories for a standalone task class name."""
    meta = TASK_LABELS.get(task_name) or EXTRA_TASK_LABELS.get(task_name)
    return (meta[0], list(meta[2])) if meta else (task_name, [])


def record_stamina_spend(used, task_name, account='', server='',
                         config_folder='configs', label=None, reward=None):
    """Best-effort record of a real Waveplate spend by a standalone task."""
    if _routine_active:
        return None
    default_label, default_reward = task_label(task_name)
    resolved_label = label or default_label
    resolved_reward = list(reward) if reward is not None else default_reward
    try:
        return DailyReportStore(config_folder).record_spend(
            resolved_label, used, account=account, server=server, reward=resolved_reward)
    except Exception:
        return None


REWARD_KEYS = ('claim_daily', 'battle_pass', 'weekly_garden', 'redeem_code')


def record_reward(key, account='', server='', config_folder='configs'):
    """Record a claimed daily-activity or weekly reward outside the pipeline."""
    if _routine_active or key not in REWARD_KEYS:
        return None
    meta = ENTRY_META[key]
    try:
        return DailyReportStore(config_folder).record_spend(
            meta[0], 0, account=account, server=server,
            reward=list(meta[2]), allow_free=True)
    except Exception:
        return None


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
                step_runs += step_run_count(step)
    return {
        'total': total, 'success': success,
        'partial': sum(row.get('status') not in ('success', 'failed', 'banned') for row in rows),
        'failed': sum(row.get('status') in ('failed', 'banned') for row in rows),
        'banned': sum(row.get('status') == 'banned' for row in rows),
        'stamina': stamina, 'step_runs': step_runs,
    }
