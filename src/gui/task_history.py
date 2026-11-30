"""Finished-task history for the monitor tab (pure logic, no Qt/Mon imports).

任务结束后任务对象会从监控列表消失，本模块在结束时抓取 info 快照留存，
供界面展开查看每一步的成功/失败/跳过状态。只依赖标准库，方便本地测试。
"""

import copy
import time

STEP_SUCCESS = 'success'
STEP_FAILED = 'failed'
STEP_SKIPPED = 'skipped'
STEP_PENDING = 'pending'
STEP_RUNNING = 'running'

# 整体状态：全部成功 / 部分完成 / 失败 / 已停止
RUN_SUCCESS = 'success'
RUN_PARTIAL = 'partial'
RUN_FAILED = 'failed'
RUN_STOPPED = 'stopped'

DEFAULT_LIMIT = 50


def summarize_steps(steps):
    """汇总步骤列表，返回 (ok, fail, skip, run_status)。

    状态判定：
      - 有失败：成功数 > 0 记为部分完成，否则记为失败
      - 无失败但有跳过/待执行/执行中：用户停止或中断，记为已停止
      - 全部成功：成功
    零步骤任务按成功处理（没有步骤状态可判定，不误报失败）。
    """
    ok = fail = skip = 0
    for step in steps or ():
        status = str(step.get('status', ''))
        if status == STEP_SUCCESS:
            ok += 1
        elif status == STEP_FAILED:
            fail += 1
        elif status in (STEP_SKIPPED, STEP_PENDING, STEP_RUNNING):
            skip += 1
    if fail:
        return ok, fail, skip, RUN_PARTIAL if ok else RUN_FAILED
    if not ok:
        return ok, fail, skip, RUN_SUCCESS
    return ok, fail, skip, RUN_STOPPED if skip else RUN_SUCCESS


def elapsed_text(start, end):
    """把秒数差格式化为 12分34秒 / 45秒。"""
    seconds = max(0, int((end or 0) - (start or 0)))
    minutes, rest = divmod(seconds, 60)
    return f'{minutes}分{rest:02d}秒' if minutes else f'{rest}秒'


def _display_name(task):
    name = getattr(task, 'name', None) or type(task).__name__
    app_name = getattr(task, '_app', None)
    if app_name is not None:
        try:
            translated = app_name.tr(name)
            if translated:
                return translated
        except Exception:
            pass
    return name


def capture_task(task, now=None):
    """从任务对象抓取历史快照；失败返回 None。步骤深拷贝避免被下次运行改写。"""
    if task is None:
        return None
    try:
        info = dict(getattr(task, 'info', None) or {})
        raw_steps = info.get('步骤状态') or []
        steps = [copy.deepcopy(dict(step)) for step in raw_steps
                 if isinstance(step, dict)]
        ok, fail, skip, status = summarize_steps(steps)
        start = float(getattr(task, 'start_time', 0) or 0)
        end = float(now if now is not None else time.time())
        return {
            'key': f'{_display_name(task)}|{start}',
            'name': _display_name(task),
            'sub': str(info.get('任务流') or ''),
            'account': str(info.get('当前账号') or info.get('执行账号') or ''),
            'status': status,
            'steps': steps,
            'ok': ok,
            'fail': fail,
            'skip': skip,
            'start': start,
            'end': end,
            'elapsed': elapsed_text(start, end),
        }
    except Exception:
        return None


class TaskHistory:
    """内存中的执行历史：最新在前，超过上限丢弃最旧记录。"""

    def __init__(self, limit=DEFAULT_LIMIT):
        self.limit = max(1, int(limit))
        self._records = []

    def add(self, record):
        if not record:
            return False
        self._records.insert(0, record)
        del self._records[self.limit:]
        return True

    def all(self):
        return list(self._records)

    def clear(self):
        self._records.clear()

    def __len__(self):
        return len(self._records)
