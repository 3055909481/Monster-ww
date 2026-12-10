"""定时任务启动时携带的运行参数（计划配置 / 执行账号）。

Windows 计划任务以 ``main.py -t <task> --routine-plan <计划名> --schedule-account <账号>``
启动。框架的 parse_arguments 用 parse_known_args，会忽略这些自定义参数但把它们
留在 sys.argv 里，所以这里直接从 sys.argv 读取，避免改动框架。

这些参数只对当次进程生效；不写回任何用户配置。
"""

import sys
import threading
from typing import Optional

# 命令行开关名（同时作为 Windows 计划任务参数写入）
PLAN_ARG = '--routine-plan'
ACCOUNT_ARG = '--schedule-account'
SERVER_ARG = '--schedule-server'
WAIT_STAMINA_ARG = '--schedule-wait-stamina'
BACKUP_CRYSTAL_ARG = '--schedule-backup-crystal'

# 进程级"当前登录账号"。CLI 的 --schedule-account 只反映启动参数, 多账号
# 流程里切号后它不会变; 流程内嵌任务还会临时屏蔽它(_no_scheduled_account)。
# 登录成功后写入这里, 让体力账本等按账号隔离的逻辑拿到真实账号。
_current_account = None

# ``--routine-plan`` 属于进程启动时由 -t 自动拉起的那个任务，不能在同进程的
# 后续手动运行中继续生效。这里记录是否已被启动任务消费过；嵌套任务仍可通过
# scheduled_plan() 读到原参数，不受影响。
_launch_plan_used = False
_launch_account_used = False
_launch_server_used = False
_launch_stamina_used = False
_LAUNCH_PLAN_LOCK = threading.Lock()


def reset_launch_consumption():
    """测试辅助：重置一次性启动参数消费标记。"""
    global _launch_plan_used, _launch_account_used, _launch_server_used, _launch_stamina_used
    with _LAUNCH_PLAN_LOCK:
        _launch_plan_used = False
        _launch_account_used = False
        _launch_server_used = False
        _launch_stamina_used = False


def mark_launch_task_finished(task):
    """由启动任务结束时调用：标记本次 -t 计划参数全部失效，防止污染后续手动任务。"""
    if not _is_launch_task(task):
        return
    global _launch_plan_used, _launch_account_used, _launch_server_used, _launch_stamina_used
    with _LAUNCH_PLAN_LOCK:
        _launch_plan_used = True
        _launch_account_used = True
        _launch_server_used = True
        _launch_stamina_used = True


def set_current_account(account):
    """Record the account that is actually logged in (best effort)."""
    global _current_account
    _current_account = str(account or '').strip() or None


def current_account():
    """The account currently logged in, independent of CLI/scheduling args."""
    return _current_account


def _clean(value: Optional[str]) -> Optional[str]:
    """去掉 shell/模拟 split 后可能残留的包裹双引号。"""
    if value is None:
        return None
    value = value.strip()
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        value = value[1:-1]
    return value or None


def _read_arg(name: str) -> Optional[str]:
    """从 sys.argv 读取 ``--key value`` 或 ``--key=value``，返回首值。"""
    argv = list(getattr(sys, 'argv', []) or [])
    for index, token in enumerate(argv):
        if token == name:
            if index + 1 < len(argv) and not argv[index + 1].startswith('-'):
                return _clean(argv[index + 1])
            return None
        if token.startswith(name + '='):
            return _clean(token.split('=', 1)[1])
    return None


def scheduled_plan() -> Optional[str]:
    """本次定时任务指定的一条龙计划名；未指定返回 None。

    注意：这是进程级的原始启动参数，嵌套任务仍需读取它。判断某个具体任务
    是否应该采用该参数请用 :func:`scheduled_plan_for`。
    """
    return _read_arg(PLAN_ARG)


def _read_task_arg() -> Optional[str]:
    """读取启动时的 ``-t`` 目标（数字索引 / 任务名 / 类名）。"""
    argv = list(getattr(sys, 'argv', []) or [])
    for index, token in enumerate(argv):
        if token in ('-t', '--task'):
            return _clean(argv[index + 1]) if index + 1 < len(argv) else None
        if token.startswith('--task='):
            return _clean(token.split('=', 1)[1])
    return None


def _is_launch_task(task) -> bool:
    """判断 task 是否就是本次进程由 -t 自动启动的任务。"""
    target = _read_task_arg()
    if target is None or task is None:
        return False
    try:
        from Mon import og

        ok = getattr(og, 'ok', None)
        args = getattr(ok, 'args', None) or {}
        launch = args.get('task', target)
        if isinstance(launch, str) and launch.strip().isdigit():
            launch = int(launch.strip())
        if isinstance(launch, str):
            resolver = getattr(ok, 'get_onetime_task', None)
            if callable(resolver):
                try:
                    return resolver(launch) is task
                except Exception:
                    pass
            return launch in (type(task).__name__,
                              f'{type(task).__module__}.{type(task).__name__}')
        if isinstance(launch, int) and launch > 0:
            executor = getattr(og, 'executor', None) or getattr(task, 'executor', None)
            tasks = getattr(executor, 'onetime_tasks', None) or []
            return 1 <= launch <= len(tasks) and tasks[launch - 1] is task
    except Exception:
        pass
    return False


def scheduled_plan_for(task, consume: bool = False) -> Optional[str]:
    """返回该任务应采用的启动计划名；非本次启动任务一律返回 None。

    定时任务进程在完成自动启动后仍保留 ``--routine-plan``。如果后续在同一
    进程里手动运行自定义任务流，旧参数会覆盖页面当前选择——这正是“执行的
    不是当前选择的任务流”的根因。启动任务首次取用后打上已消费标记，之后
    手动运行只读取任务配置。嵌套任务仍走 :func:`scheduled_plan`，不受影响。
    """
    plan = scheduled_plan()
    if not plan or not _is_launch_task(task):
        return None
    global _launch_plan_used
    with _LAUNCH_PLAN_LOCK:
        if _launch_plan_used:
            return None
        if consume:
            _launch_plan_used = True
    return plan


def scheduled_account() -> Optional[str]:
    """本次定时任务指定的执行账号 key；未指定或启动任务已结束返回 None。"""
    if _launch_account_used:
        return None
    return _read_arg(ACCOUNT_ARG)


def scheduled_account_for(task, consume: bool = False) -> Optional[str]:
    """返回该任务应采用的定时账号；已消费或非启动任务返回 None（无 -t 时允许直接读取）。"""
    account = _read_arg(ACCOUNT_ARG)
    if not account:
        return None
    if _read_task_arg() is not None and not _is_launch_task(task):
        return None
    global _launch_account_used
    with _LAUNCH_PLAN_LOCK:
        if _launch_account_used:
            return None
        if consume:
            _launch_account_used = True
    return account


def _parse_bool_flag(raw: Optional[str]) -> Optional[bool]:
    if raw is None:
        return None
    norm = str(raw).strip().lower()
    if norm in ('on', 'true', '1', 'yes', '开启'):
        return True
    if norm in ('off', 'false', '0', 'no', '关闭'):
        return False
    return None


def scheduled_server() -> Optional[str]:
    """本次定时任务指定的客户端服务器（国服/国际服）；未指定或启动任务已结束返回 None。"""
    if _launch_server_used:
        return None
    return _read_arg(SERVER_ARG)


def scheduled_wait_stamina() -> Optional[bool]:
    """本次定时任务指定的等待体力恢复覆盖；未指定或已消费返回 None。"""
    if _launch_stamina_used:
        return None
    return _parse_bool_flag(_read_arg(WAIT_STAMINA_ARG))


def scheduled_use_backup_crystal() -> Optional[bool]:
    """本次定时任务指定的自动使用备用结晶覆盖；未指定或已消费返回 None。"""
    if _launch_stamina_used:
        return None
    return _parse_bool_flag(_read_arg(BACKUP_CRYSTAL_ARG))


def scheduled_stamina_overrides() -> dict:
    """返回本次定时任务在命令行指定的体力策略覆盖字典（不含未指定项）。"""
    overrides = {}
    wait_val = scheduled_wait_stamina()
    if wait_val is not None:
        overrides['等待体力恢复'] = wait_val
    backup_val = scheduled_use_backup_crystal()
    if backup_val is not None:
        overrides['自动使用备用结晶'] = backup_val
    return overrides


def parse_task_args(text: Optional[str]) -> dict:
    """从计划任务的 Actions 参数文本读回 plan/account/server/体力策略覆盖。

    修改已有计划任务时框架会删掉旧任务再重建；必须把旧参数回填到修改弹窗，
    否则任务流/账号/服务器/体力开关选择会在“修改”后静默丢失。
    """
    import shlex

    result = {}
    try:
        tokens = shlex.split(text or '')
    except ValueError:
        tokens = (text or '').split()
    for index, token in enumerate(tokens):
        for arg, key in ((PLAN_ARG, 'plan'), (ACCOUNT_ARG, 'account'),
                         (SERVER_ARG, 'server'),
                         (WAIT_STAMINA_ARG, 'wait_stamina'),
                         (BACKUP_CRYSTAL_ARG, 'use_backup_crystal')):
            if token == arg and index + 1 < len(tokens):
                result[key] = _clean(tokens[index + 1])
            elif token.startswith(arg + '='):
                result[key] = _clean(token.split('=', 1)[1])
    return result


def build_task_args(plan: Optional[str] = None, account: Optional[str] = None,
                    server: Optional[str] = None,
                    wait_stamina: Optional[str] = None,
                    use_backup_crystal: Optional[str] = None) -> str:
    """构造追加到 ``-t <task>`` 之后的命令行参数片段。

    账号/计划名可能含空格，统一用双引号包裹；内部双引号去除以防注入。
    """
    parts = []
    for name, value in ((PLAN_ARG, plan), (ACCOUNT_ARG, account), (SERVER_ARG, server),
                        (WAIT_STAMINA_ARG, wait_stamina),
                        (BACKUP_CRYSTAL_ARG, use_backup_crystal)):
        if value:
            safe = str(value).replace('"', '').strip()
            if safe:
                parts.append(f'{name} "{safe}"')
    return ' '.join(parts)
