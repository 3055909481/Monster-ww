"""定时任务启动时携带的运行参数（计划配置 / 执行账号）。

Windows 计划任务以 ``main.py -t <task> --routine-plan <计划名> --schedule-account <账号>``
启动。框架的 parse_arguments 用 parse_known_args，会忽略这些自定义参数但把它们
留在 sys.argv 里，所以这里直接从 sys.argv 读取，避免改动框架。

这些参数只对当次进程生效；不写回任何用户配置。
"""

import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

# 命令行开关名（同时作为 Windows 计划任务参数写入）
PLAN_ARG = '--routine-plan'
ACCOUNT_ARG = '--schedule-account'
SERVER_ARG = '--schedule-server'
WAIT_STAMINA_ARG = '--schedule-wait-stamina'
BACKUP_CRYSTAL_ARG = '--schedule-backup-crystal'
DEVICE_ARG = '--schedule-device'
VIA_LAUNCHER_ARG = '--schedule-via-launcher'

# 通过启动器中转启动计划任务时写入的一次性交接文件
PENDING_LAUNCH_FILENAME = 'pending_schedule_launch.json'
PENDING_LAUNCH_TTL_SECONDS = 900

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
_launch_device_used = False
_launch_task_finished = False
_LAUNCH_PLAN_LOCK = threading.Lock()


def reset_launch_consumption():
    """测试辅助：重置一次性启动参数消费标记。"""
    global _launch_plan_used, _launch_account_used, _launch_server_used, _launch_stamina_used, _launch_device_used, _launch_task_finished
    with _LAUNCH_PLAN_LOCK:
        _launch_plan_used = False
        _launch_account_used = False
        _launch_server_used = False
        _launch_stamina_used = False
        _launch_device_used = False
        _launch_task_finished = False


def mark_launch_task_finished(task):
    """由启动任务结束时调用：标记本次 -t 计划参数全部失效，防止污染后续手动任务。"""
    if not _is_launch_task(task):
        return
    global _launch_plan_used, _launch_account_used, _launch_server_used, _launch_stamina_used, _launch_device_used, _launch_task_finished
    with _LAUNCH_PLAN_LOCK:
        _launch_plan_used = True
        _launch_account_used = True
        _launch_server_used = True
        _launch_stamina_used = True
        _launch_device_used = True
        _launch_task_finished = True


def is_launch_task_finished() -> bool:
    """本次由 -t 自动启动的任务是否已经结束。"""
    with _LAUNCH_PLAN_LOCK:
        return bool(_launch_task_finished)


def launch_task_signature() -> tuple[Optional[str], Optional[str]]:
    """返回本次进程的 ``(-t 目标, --routine-plan 计划名)``。"""
    return _read_task_arg(), scheduled_plan()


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


def _normalize_device(value: Optional[str]) -> Optional[str]:
    text = str(value or '').strip().lower()
    if text in ('pc', 'windows', 'pc 客户端', 'pc客户端', 'pc鸣潮', 'pc 鸣潮'):
        return 'pc'
    if text in ('browser', 'cloud', '云鸣潮', '云游戏'):
        return 'browser'
    return None


def scheduled_device() -> Optional[str]:
    """本次定时任务指定的运行设备（'pc' 或 'browser'）；未指定或已消费返回 None。"""
    if _launch_device_used:
        return None
    return _normalize_device(_read_arg(DEVICE_ARG))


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
        if token == VIA_LAUNCHER_ARG:
            result['via_launcher'] = True
            continue
        if token.startswith(VIA_LAUNCHER_ARG + '='):
            parsed_flag = _parse_bool_flag(_clean(token.split('=', 1)[1]))
            result['via_launcher'] = bool(parsed_flag) if parsed_flag is not None else False
            continue
        for arg, key in ((PLAN_ARG, 'plan'), (ACCOUNT_ARG, 'account'),
                         (SERVER_ARG, 'server'),
                         (DEVICE_ARG, 'device'),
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
                    use_backup_crystal: Optional[str] = None,
                    device: Optional[str] = None,
                    via_launcher: bool = False) -> str:
    """构造追加到 ``-t <task>`` 之后的命令行参数片段。

    账号/计划名可能含空格，统一用双引号包裹；内部双引号去除以防注入。
    """
    parts = []
    for name, value in ((PLAN_ARG, plan), (ACCOUNT_ARG, account), (SERVER_ARG, server),
                        (DEVICE_ARG, device),
                        (WAIT_STAMINA_ARG, wait_stamina),
                        (BACKUP_CRYSTAL_ARG, use_backup_crystal)):
        if value:
            safe = str(value).replace('"', '').strip()
            if safe:
                parts.append(f'{name} "{safe}"')
    if via_launcher:
        parts.append(VIA_LAUNCHER_ARG)
    return ' '.join(parts)


def _default_config_folder() -> str:
    """返回默认配置目录，避免在中转早期导入 config.py / Qt。"""
    try:
        base = os.environ.get('APPDATA')
        if not base:
            base = tempfile.gettempdir()
        path = os.path.join(base, 'AppRuntime', 'configs')
        os.makedirs(path, exist_ok=True)
        return path
    except (OSError, TypeError):
        return 'configs'


def _pending_launch_path(config_folder: Optional[str] = None) -> Path:
    return Path(config_folder or _default_config_folder()) / PENDING_LAUNCH_FILENAME


def _strip_via_launcher_args(argv: list[str]) -> tuple[list[str], bool]:
    """移除 ``--schedule-via-launcher`` 标记并返回 ``(cleaned, found)``。"""
    cleaned: list[str] = []
    found = False
    for token in argv:
        if token == VIA_LAUNCHER_ARG:
            found = True
            continue
        if token.startswith(VIA_LAUNCHER_ARG + '='):
            parsed = _parse_bool_flag(_clean(token.split('=', 1)[1]))
            if parsed is not False:
                found = True
            continue
        cleaned.append(token)
    return cleaned, found


def _has_task_arg(argv: list[str]) -> bool:
    for token in argv:
        if token in ('-t', '--task') or token.startswith('--task='):
            return True
    return False


def resolve_launcher_executable(cwd: Optional[str] = None) -> Optional[str]:
    """定位便携版 PyAppify 启动器可执行文件；离线包或开发环境返回 None。"""
    try:
        import pyappify
        exe = getattr(pyappify, 'pyappify_executable', None)
        if exe and Path(exe).is_file():
            return str(Path(exe).resolve())
    except Exception:
        pass
    if getattr(sys, 'frozen', False):
        return None
    try:
        working = Path(cwd or os.getcwd()).resolve()
        if len(working.parents) >= 4 and working.name.lower() == 'working':
            launcher_root = working.parents[3]
            app_dir_name = working.parents[0].name
            for candidate_name in (f'{app_dir_name}.exe', 'AppRuntime.exe'):
                candidate = launcher_root / candidate_name
                if candidate.is_file():
                    return str(candidate.resolve())
    except Exception:
        pass
    return None


def _has_other_portable_app_process(launcher_exe: str) -> bool:
    """检查启动器本身或其 data/apps 下是否已有其他进程在运行。

    用 ``CreateToolhelp32Snapshot``（内核侧快照，零句柄）按进程名预筛，只对
    可能属于便携包的进程（启动器本身 / Python 运行时）用
    ``PROCESS_QUERY_LIMITED_INFORMATION`` 查映像路径确认，避免对全机每个
    进程各开一次句柄。
    """
    try:
        from src.client_lifecycle import list_process_snapshot, query_image_path
    except Exception:
        return False
    try:
        norm_launcher = os.path.normcase(os.path.abspath(launcher_exe))
        data_prefix = os.path.normcase(
            os.path.abspath(str(Path(launcher_exe).parent / 'data'))
        ) + os.sep
        candidates = {os.path.basename(norm_launcher).lower(), 'python.exe', 'pythonw.exe'}
        my_pid = os.getpid()
        for pid, name in list_process_snapshot():
            if pid == my_pid:
                continue
            if (name or '').lower() not in candidates:
                continue
            exe = query_image_path(pid)
            if not exe:
                continue
            norm_exe = os.path.normcase(os.path.abspath(exe))
            if norm_exe == norm_launcher or norm_exe.startswith(data_prefix):
                return True
    except Exception:
        return False
    return False


def write_pending_schedule_launch(
    argv: list[str],
    config_folder: Optional[str] = None,
    ttl_seconds: int = PENDING_LAUNCH_TTL_SECONDS,
) -> Path:
    """原子写入一次性待消费的计划任务启动参数。"""
    target = _pending_launch_path(config_folder)
    target.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    cleaned, _ = _strip_via_launcher_args(list(argv))
    payload = {
        'argv': cleaned,
        'created_at': now,
        'expires_at': now + max(1, int(ttl_seconds)),
    }
    tmp = target.with_name(f'{target.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp')
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, target)
    return target


def consume_pending_schedule_launch(
    config_folder: Optional[str] = None,
    now: Optional[float] = None,
) -> list[str]:
    """启动器拉起应用时消费一次性待执行参数；已带 -t 时不消费。"""
    if _has_task_arg(list(getattr(sys, 'argv', []) or [])):
        return []
    path = _pending_launch_path(config_folder)
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding='utf-8')
    except OSError:
        return []
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning('pending schedule launch file is malformed; ignored')
        return []
    if not isinstance(data, dict):
        return []
    current_time = time.time() if now is None else float(now)
    expires_at = data.get('expires_at')
    if not isinstance(expires_at, (int, float)) or current_time > float(expires_at):
        logger.info('pending schedule launch file expired; ignored')
        return []
    args = data.get('argv')
    if not isinstance(args, list) or not args:
        return []
    valid_args = [str(item) for item in args if isinstance(item, str) and item.strip()]
    valid_args, _ = _strip_via_launcher_args(valid_args)
    if not valid_args:
        return []
    sys.argv.extend(valid_args)
    logger.info('consumed pending schedule launch args: count=%d', len(valid_args))
    return valid_args


def _spawn_launcher_detached(launcher_exe: str) -> None:
    """延迟片刻后脱离启动器进程，确保本中转 pythonw.exe 先退出再由启动器检测更新。"""
    launcher_dir = str(Path(launcher_exe).parent)
    if os.name == 'nt':
        comspec = os.environ.get('COMSPEC') or 'cmd.exe'
        env = os.environ.copy()
        env['_APPRUNTIME_LAUNCHER_EXE'] = launcher_exe
        cmd_line = 'ping -n 2 127.0.0.1 >nul & start "" "%_APPRUNTIME_LAUNCHER_EXE%"'
        flags = (
            getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        )
        # Pass the executable path via an environment variable so paths with
        # special cmd metacharacters (&, ^, %) cannot break cmd.exe parsing.
        subprocess.Popen(
            f'"{comspec}" /d /v:off /c "{cmd_line}"',
            cwd=launcher_dir,
            env=env,
            creationflags=flags,
            close_fds=True,
        )
    else:
        subprocess.Popen([launcher_exe], cwd=launcher_dir, close_fds=True)


def handle_schedule_launcher_relay(config_folder: Optional[str] = None) -> bool:
    """处理 ``--schedule-via-launcher`` 中转或消费启动器交接参数。

    返回 ``True`` 表示已完成中转、调用方应立即退出进程（``sys.exit(0)``）；
    返回 ``False`` 表示继续正常启动流程。
    """
    argv = list(getattr(sys, 'argv', []) or [])
    cleaned, via_launcher = _strip_via_launcher_args(argv)
    if not via_launcher:
        consume_pending_schedule_launch(config_folder=config_folder)
        return False

    sys.argv[:] = cleaned
    launcher_exe = resolve_launcher_executable()
    if not launcher_exe:
        logger.warning('via-launcher requested but launcher executable not found; falling back to direct start')
        return False
    if _has_other_portable_app_process(launcher_exe):
        logger.warning('another instance or launcher is already running; falling back to direct start')
        return False

    pending_path = write_pending_schedule_launch(cleaned[1:], config_folder=config_folder)
    try:
        _spawn_launcher_detached(launcher_exe)
    except Exception:
        try:
            pending_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    logger.info('relayed scheduled launch to launcher: %s', launcher_exe)
    return True
