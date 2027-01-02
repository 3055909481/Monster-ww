"""设备选择：默认 PC、顺序 PC → 云游戏 → 安卓、绝不自动切换；
可选地在任务启动前关闭非目标服务器的其他游戏客户端。

框架 DeviceManager 有两处行为与本项目要求冲突：
  1. ``get_devices()`` 排序为 adb(0) → windows(1) → browser(2)，导致安卓排最前、
     云游戏排最后；
  2. ``set_preferred_device()`` 无参数调用时（启动 / 设备列表刷新）会挑
     "第一个或已连接"的设备并 start()，导致首次启动或插拔模拟器时莫名跳到
     云游戏登录或安卓设备。

本项目在 ``main.py`` 早期 monkeypatch：
  * 排序固定为 windows(PC)=0 → browser(云游戏)=1 → adb(安卓)=2；
  * 无参数的自动回退固定选 PC，不再按"已连接"抢设备；
  * 显式调用（用户手动点选 / 脚本 start_adb / start_browser）完全不改。

框架是 pip 包，不改源码；任何一步失败都静默降级为框架原行为。

!! 编译版关键约束（曾导致 v1.0.77 全线崩溃）!!
Cython 把模块级/嵌套函数编译成 builtin_function_or_method：
  * 无法 setattr 自定义属性 -> 幂等标记必须用模块级变量；
  * 更严重：builtin 不实现描述符协议，直接赋值给类后 ``instance.method()``
    不会自动传 self，报 "takes exactly 1 positional argument (0 given)"。
所以这里用 ``_BoundMethod`` 描述符包装，在 ``__get__`` 时用闭包把实例绑定
进去，保证实例调用正确拿到 self。
"""

import logging
import os

logger = logging.getLogger(__name__)

_INSTALLED = False
_PATCHED = None
_PATCHED_UPDATE = None
_PATCHED_START = None
_PATCHED_INIT = None
_PATCHED_DM_DO_START = None
_original_init = None
_original_set_preferred = None
_original_update_pc_device = None
_original_do_start = None
_original_dm_do_start = None

# 与 config.py 的 Basic Options 开关同名；这里只读取，不写。
CLOSE_EXTRA_CLIENTS_KEY = 'Close Extra Wuthering Waves Clients'
FORCE_KILL_EXTRA_KEY = 'Force Kill Extra Clients If Graceful Fails'
GRACEFUL_CLOSE_TIMEOUT_KEY = 'Extra Client Graceful Close Timeout (s)'
_CLIENT_EXE = 'client-win64-shipping.exe'


class _BoundMethod:
    """描述符：把 (self, ...) 函数绑定成类实例方法，兼容 Cython 编译环境。

    普通 Python 函数天然是描述符，但 Cython 编译后变成 builtin 就失去该特性。
    这个类的 __get__ 在 ``instance.method`` 访问时返回一个闭包，闭包里已把
    instance 固定为第一个参数，因此 ``instance.method(x)`` 等价于
    ``func(instance, x)``。
    """

    def __init__(self, func):
        self.func = func

    def __get__(self, instance, owner=None):
        if instance is None:
            return self.func
        func = self.func

        def bound(*args, **kwargs):
            return func(instance, *args, **kwargs)

        return bound


def _init_device_manager(self, *args, **kwargs):
    """启动时清空磁盘残留的 preferred 设备，确保首次刷新走全局「默认运行设备」。"""
    _original_init(self, *args, **kwargs)
    cfg = getattr(self, 'config', None)
    if isinstance(cfg, dict) and cfg.get('preferred'):
        logger.info(
            'clearing saved preferred device %r on startup (will use global default)',
            cfg.get('preferred'),
        )
        cfg['preferred'] = ''


def _sorted_devices(self):
    devices = list(self.device_dict.values())
    order = {'windows': 0, 'browser': 1, 'adb': 2}

    def sort_key(device):
        return order.get(device.get('device'), 3)

    return sorted(devices, key=sort_key)


def _set_preferred_device(self, imei=None, index=-1):
    """无参自动调用时使用全局默认设备（默认 PC），不沿用上次窗口；显式指定保持框架行为。"""
    auto = imei is None and index == -1
    if auto:
        # 若用户原本在 PC 上，只是因为重启客户端导致 pc_<old_hwnd> 失效，
        # 优先保留在 PC 上，不要在「默认设备=云鸣潮」时被强行拉起云游戏。
        saved_pref = str(self.config.get('preferred') or '') if isinstance(getattr(self, 'config', None), dict) else ''
        if saved_pref.startswith('pc'):
            pc_match = next((d for d in self.device_dict.values()
                             if d.get('device') == 'windows'), None)
            if pc_match is not None:
                imei = pc_match['imei']
                logger.info(f'keeping stale PC preferred device {saved_pref!r} on PC: {imei}')
                return _original_set_preferred(self, imei, index)
        try:
            from src.schedule_runtime import scheduled_device
            sched_dev = scheduled_device()
        except Exception:
            sched_dev = None
        if sched_dev in ('browser', 'pc'):
            target_kind = 'browser' if sched_dev == 'browser' else 'windows'
            matched = next((d for d in self.device_dict.values()
                            if d.get('device') == target_kind), None)
            if matched is not None:
                imei = matched['imei']
                logger.info(f'scheduled device override: {sched_dev} -> {imei}')
                return _original_set_preferred(self, imei, index)
        try:
            from config import get_default_device
            default_dev = get_default_device()
        except Exception:
            default_dev = 'pc'
        target_kind = 'browser' if default_dev == 'browser' else 'windows'
        matched = next((d for d in self.device_dict.values()
                        if d.get('device') == target_kind), None)
        if matched is None:
            logger.info(f'no {default_dev} device available; leaving preferred device unchanged')
            return
        imei = matched['imei']
        logger.info(f'auto device selection locked to global default ({default_dev}): {imei}')

    # 以下与框架原逻辑一致（用 _original 完成实际切换与 start）
    return _original_set_preferred(self, imei, index)


def _task_selected_server(task):
    """任务自身选择的客户端服务器；任务没有选择时返回 None。"""
    if task is None:
        return None
    try:
        from config import SERVER_OPTIONS
    except Exception:
        return None
    cls = type(task).__name__
    folder = getattr(getattr(task, 'executor', None), 'config_folder', None)

    # 自定义任务流：第一个启用的 start_game 步骤明确选了服务器。
    if cls == 'CustomFlowTask' and folder:
        try:
            from src.task.routine.FlowSteps import (
                DEFAULT_FLOW_NAME, FLOW_SELECTOR, FlowStepStore, normalize_items,
            )
            from src.schedule_runtime import scheduled_plan_for
            flows = FlowStepStore(folder).load()
            name = scheduled_plan_for(task) or task.config.get(FLOW_SELECTOR, DEFAULT_FLOW_NAME)
            if name not in flows:
                name = DEFAULT_FLOW_NAME
            for step in normalize_items(flows.get(name, [])):
                if not step.get('enabled') or step.get('id') != 'start_game':
                    continue
                server = (step.get('params') or {}).get('服务器')
                return server if server in SERVER_OPTIONS else None
        except Exception as error:
            logger.debug('custom flow server detection failed: %s', error)

    # 多账号任务：按卡片顺序取第一个启用账号的服务器。
    if cls in ('MultiAccountDailyTask', 'MultiAccountConfigTask') and folder:
        if cls == 'MultiAccountDailyTask':
            cfg = getattr(task, 'config', None)
            if isinstance(cfg, dict) and 'Per-account Configuration' in cfg and not cfg.get('Per-account Configuration'):
                return None
        try:
            from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore
            for account in MultiAccountConfigStore(folder).load():
                if account.get('enabled', True):
                    server = account.get('server')
                    return server if server in SERVER_OPTIONS else None
        except Exception as error:
            logger.debug('multi-account server detection failed: %s', error)
    return None


def _visible_client_server():
    """从当前可见客户端窗口识别服务器；识别不出或存在多个不同服则返回 None。

    任务没有指定客户端时，跟随用户已经打开的那个窗口，避免全局默认与当前
    窗口不一致导致抓错画面。只认能明确判定的窗口：优先配置的安装目录，
    其次安装路径里的 GJ/global 标记（国际服）；两个服同时开着时无法唯一
    确定，返回 None 交给全局默认，绝不瞎猜。
    """
    try:
        from config import SERVER_OPTIONS, configured_client_path
        from src.client_lifecycle import find_client_windows
        paths = {server: configured_client_path(server) for server in SERVER_OPTIONS}
        windows = find_client_windows()
    except Exception as error:
        logger.debug('visible client server detection failed: %s', error)
        return None

    found = set()
    global_markers = ('gj', 'global', 'international', '国际')
    for _hwnd, _title, _pid, full_path in windows:
        if not full_path or _CLIENT_EXE not in os.path.basename(full_path).lower():
            continue
        server = None
        for candidate, target in paths.items():
            if target and _client_dir_matches_target(full_path, target):
                server = candidate
                break
        if server is None:
            is_global = any(marker in os.path.normcase(full_path)
                            for marker in global_markers)
            server = '国际服' if is_global else '国服'
        found.add(server)
    return next(iter(found)) if len(found) == 1 else None


def _desired_server(task=None):
    """本次启动应使用的服务器。

    优先级：任务运行时覆盖（多账号切号 / 工作流步骤）> 计划任务参数 >
    任务自身保存的选择（多账号首个账号 / 工作流 start_game 步骤）>
    当前可识别的客户端窗口 > 全局默认。

    任务没有指定客户端时，先看当前开着哪个服的窗口并跟随它；只有识别不到
    窗口（或双服窗口并存）才回退全局默认配置。

    显式传入 task 时优先用它（启动钩子里 _active_task 尚未赋值）；不传才从
    框架的当前任务回退，供设备刷新等场景使用。
    """
    try:
        from config import server_override, get_current_server
        server = server_override()
        if server:
            return server
    except Exception:
        get_current_server = None
    try:
        from src.schedule_runtime import scheduled_server
        server = scheduled_server()
        if server:
            return server
    except Exception:
        pass
    if task is None:
        try:
            from Mon import og
            controller = getattr(getattr(og, 'app', None), 'start_controller', None)
            task = controller.__dict__.get('_active_task') if controller else None
            if task is None:
                task = getattr(getattr(og, 'executor', None), 'current_task', None)
        except Exception:
            pass
    server = _task_selected_server(task)
    if server:
        return server
    # 任务没有指定客户端：跟随当前已打开且能识别的窗口。
    server = _visible_client_server()
    if server:
        return server
    if get_current_server is not None:
        try:
            return get_current_server()
        except Exception:
            pass
    return None


def _client_dir_matches_target(full_path, target):
    """运行中客户端是否属于目标安装目录（窗口选择与多余客户端清理共用）。

    支持用户把客户端路径配置为：
    1. ``<root>/<game>.exe``（标准，Client-Win64-Shipping.exe 向上 4 层）；
    2. ``<root>/Client/Binaries/Win64/Client-Win64-Shipping.exe``（直指游戏本体）；
    3. ``<launcher_dir>/launcher.exe``（启动器目录，游戏本体位于子目录）。
    """
    if not target or not full_path:
        return False
    norm_full = os.path.normcase(os.path.normpath(full_path))
    norm_target = os.path.normcase(os.path.normpath(target))
    if norm_full == norm_target:
        return True
    target_dir = os.path.normcase(os.path.dirname(norm_target))
    parts = os.path.normpath(full_path).split(os.sep)
    if len(parts) < 4:
        return False
    game_root = os.path.normcase(os.sep.join(parts[:-4]))
    if game_root == target_dir:
        return True
    if os.path.basename(norm_target) == 'launcher.exe':
        if game_root == os.path.normcase(os.path.join(target_dir, 'Wuthering Waves Game')):
            return True
    return False


def _window_hwnd_for_server(self, server):
    """在安装目录里找出属于目标服务器的游戏窗口 hwnd。

    只枚举游戏标题窗口（``src.client_lifecycle.find_client_windows``），不对全机
    每个可见窗口做 ``psutil.Process(pid).exe()`` 探测。
    """
    if not server:
        return None
    try:
        from config import configured_client_path
        from src.client_lifecycle import find_client_windows

        configured = getattr(self, 'windows_capture_config', None) or {}
        exe_names = configured.get('exe') or []
        if isinstance(exe_names, str):
            exe_names = [exe_names]
        exe_bases = {os.path.basename(str(name)).lower() for name in exe_names}

        candidates = []
        for hwnd, title, pid, full_path in find_client_windows():
            if not full_path:
                continue
            if exe_bases and os.path.basename(full_path).lower() not in exe_bases:
                continue
            candidates.append((hwnd, full_path))
        if not candidates:
            return None

        # 首选：配置的安装目录（游戏启动器 exe 所在目录）与窗口客户端目录一致。
        target = configured_client_path(server)
        if target:
            for hwnd, full_path in candidates:
                if _client_dir_matches_target(full_path, target):
                    return hwnd

        # 兜底：国际服安装目录通常带 GJ/global 标记；国服则没有。
        global_markers = ('gj', 'global', 'international', '国际')
        want_global = server == '国际服'
        for hwnd, full_path in candidates:
            lowered = os.path.normcase(full_path)
            is_global = any(marker in lowered for marker in global_markers)
            if is_global == want_global:
                return hwnd
    except Exception as error:
        logger.debug('server window detection failed: %s', error)
    return None


def _update_pc_device(self, *args, **kwargs):
    """刷新 PC 设备前，把窗口锁定到本次任务选择的服务器客户端。

    若本次任务明确指定了目标服务器且配置了独立路径，但当前仅运行着另一区服的
    客户端，则拒绝框架默认 ``find_hwnd()`` 误绑到异服窗口，把 PC 设备标记为未连接，
    以便 ``start_device()`` 拉起正确区服客户端。
    """
    server = None
    hwnd = None
    try:
        server = _desired_server()
        hwnd = _window_hwnd_for_server(self, server)
        if hwnd and hwnd != self.config.get('selected_hwnd'):
            self.config['selected_hwnd'] = hwnd
            logger.info('task client window selected: %s hwnd=%s', server, hwnd)
    except Exception as error:
        logger.debug('task client window preselect failed: %s', error)
    prev_pc_full_path = self.config.get('pc_full_path', '') if isinstance(getattr(self, 'config', None), dict) else ''
    result = _original_update_pc_device(self, *args, **kwargs)
    try:
        if server and not hwnd:
            from config import configured_client_path
            target = configured_client_path(server)
            device_dict = getattr(self, 'device_dict', None)
            pc_dev = device_dict.get(result) if isinstance(device_dict, dict) and result else None
            if target and isinstance(pc_dev, dict) and pc_dev.get('connected'):
                attached_path = pc_dev.get('full_path') or ''
                if attached_path and not _client_dir_matches_target(attached_path, target):
                    logger.info(
                        'rejecting wrong-server client attachment (%s): %s != %s',
                        server, attached_path, target,
                    )
                    pc_dev['connected'] = False
                    pc_dev['real_hwnd'] = 0
                    pc_dev['full_path'] = ''
                    if isinstance(getattr(self, 'config', None), dict):
                        self.config['selected_hwnd'] = 0
                        self.config['pc_full_path'] = prev_pc_full_path
    except Exception as error:
        logger.debug('wrong-server attachment guard failed: %s', error)
    return result


def _wants_extra_client_cleanup():
    """Basic Options 开关；默认关闭，读不到也当关闭。"""
    try:
        from Mon import og
        cfg = og.global_config.get_config('Basic Options')
        return bool(cfg.get(CLOSE_EXTRA_CLIENTS_KEY, False))
    except Exception as error:
        logger.debug('extra client cleanup switch read failed: %s', error)
        return False


def _basic_option(key, default):
    try:
        from Mon import og
        cfg = og.global_config.get_config('Basic Options')
        value = cfg.get(key, default)
        return default if value is None else value
    except Exception as error:
        logger.debug('basic option %s read failed: %s', key, error)
        return default


def _graceful_close_timeout():
    """优雅关闭等待秒数；读不到用 20s。"""
    try:
        return max(3.0, float(_basic_option(GRACEFUL_CLOSE_TIMEOUT_KEY, 20)))
    except (TypeError, ValueError):
        return 20.0


def _allows_force_kill():
    """是否允许在优雅关闭超时后强杀；默认 False。"""
    return bool(_basic_option(FORCE_KILL_EXTRA_KEY, False))


def _close_extra_clients(task=None):
    """开关开启时**优雅关闭**非本任务所选服务器的其他游戏客户端。

    只处理能明确识别的 Client-Win64-Shipping.exe 窗口；目标客户端安装目录
    必须能由配置解析出来，否则一个都不关，避免误关用户唯一在跑的客户端。

    关闭方式是 ``PostMessage(WM_CLOSE)``（等价用户点窗口 X），游戏走自己的正常
    退出流程。**不做进程枚举，不做 TerminateProcess**——见
    ``src/client_lifecycle.py`` 顶部说明。超时只记日志并放弃，除非用户显式打开
    ``Force Kill Extra Clients If Graceful Fails``。
    """
    if not _wants_extra_client_cleanup():
        return
    server = _desired_server(task)
    try:
        from config import configured_client_path
        target = configured_client_path(server) if server else None
    except Exception as error:
        logger.debug('extra client target path failed: %s', error)
        return
    if not target:
        logger.info('extra client cleanup skipped: no configured path for %s', server)
        return
    try:
        from src.client_lifecycle import find_client_windows
        windows = find_client_windows()
    except Exception as error:
        logger.debug('extra client enumeration failed: %s', error)
        return

    timeout = _graceful_close_timeout()
    allow_force = _allows_force_kill()
    for hwnd, title, pid, full_path in windows:
        if not full_path or _CLIENT_EXE not in os.path.basename(full_path).lower():
            continue
        if _client_dir_matches_target(full_path, target):
            continue
        logger.info('closing extra WuWa client gracefully (%s): %s', server, full_path)
        _close_one_client(hwnd, pid, full_path, timeout, allow_force)


def _close_one_client(hwnd, pid, full_path, timeout, allow_force):
    """关掉一个客户端：先优雅退出，超时且显式允许时才强杀。"""
    try:
        from src.client_lifecycle import graceful_close_client, force_kill_client
    except Exception as error:
        logger.debug('client lifecycle import failed: %s', error)
        return
    result = graceful_close_client(hwnd, pid, timeout=timeout)
    if result == 'closed':
        logger.info('extra client exited normally: %s', full_path)
        return
    if result == 'failed':
        logger.warning('could not deliver WM_CLOSE to %s; leaving it running', full_path)
        return
    if result == 'no_window':
        if not allow_force:
            logger.warning(
                'extra client has no visible window: %s (force kill disabled, leaving it running)',
                full_path,
            )
            return
        logger.warning('extra client has no visible window; force killing as configured: %s', full_path)
        if force_kill_client(pid):
            logger.info('extra client force killed: %s', full_path)
        else:
            logger.warning('force kill failed for %s', full_path)
        return
    # timeout
    if not allow_force:
        logger.warning(
            'extra client did not exit within %.0fs: %s (force kill disabled, leaving it running)',
            timeout, full_path,
        )
        return
    logger.warning('extra client ignored WM_CLOSE; force killing as configured: %s', full_path)
    if force_kill_client(pid):
        logger.info('extra client force killed: %s', full_path)
    else:
        logger.warning('force kill failed for %s', full_path)


def _running_client_exes(target):
    """列出正在运行、且属于目标服务器安装目录的游戏客户端 (pid, exe)（去重）。

    用 Toolhelp32 快照扫描，不对任何进程开句柄；只有 basename 已命中的条目才做
    一次 limited-info 映像路径查询。
    """
    try:
        from src.client_lifecycle import list_client_processes
        processes = list_client_processes()
    except Exception as error:
        logger.debug('client process scan failed: %s', error)
        return []

    found = []
    seen = set()
    for pid, _name, exe in processes:
        if not exe:
            continue
        if _CLIENT_EXE not in os.path.basename(exe).lower():
            continue
        if not _client_dir_matches_target(exe, target):
            continue
        key = os.path.normcase(os.path.abspath(exe))
        if key in seen:
            continue
        seen.add(key)
        found.append((pid, exe))
    return found


def _capture_healthy(target):
    """目标窗口已被截图方法绑定时探测一帧；判断不了就当作健康，避免误杀。"""
    try:
        from Mon import og
        method = getattr(getattr(og, 'device_manager', None), 'capture_method', None)
        if method is None:
            return True
        hwnd_window = getattr(method, 'hwnd_window', None)
        exe = getattr(hwnd_window, 'exe_full_path', None)
        if not exe or not _client_dir_matches_target(exe, target):
            # 截图方法还绑在别的窗口/未就绪，交给框架 refresh 判断。
            return True
        probe = getattr(method, 'get_frame_for_probe', None)
        if not callable(probe):
            return True
        return probe(2.0) is not None
    except Exception as error:
        # 探测本身失败（含 CaptureBusy：执行器正在取帧）不代表客户端坏。
        logger.debug('capture probe inconclusive: %s', error)
        return True


def _ensure_target_client(task):
    """目标客户端已存在则复用；存在但窗口/截图异常则**优雅重启**；不存在交给框架启动。"""
    server = _desired_server(task)
    try:
        from config import configured_client_path
        target = configured_client_path(server) if server else None
    except Exception as error:
        logger.debug('target client path failed: %s', error)
        return
    if not target:
        # 没配路径就无法区分服务器，回退框架自动探测，绝不误关。
        return

    try:
        from src.client_lifecycle import find_client_windows

        running = _running_client_exes(target)
        if not running:
            logger.info('task client not running; framework will start %s', server)
            return

        visible = [path for _hwnd, _title, _pid, path in find_client_windows()
                   if path and _client_dir_matches_target(path, target)]
        if not visible:
            logger.info('task client running but window not found; restarting %s', server)
        elif not _capture_healthy(target):
            logger.info('task client window found but capture failed; restarting %s', server)
        else:
            logger.info('task client already running and usable; reusing %s', server)
            return

        # 优雅重启：给窗口发 WM_CLOSE 并等它自己退出，不强杀。
        timeout = _graceful_close_timeout()
        allow_force = _allows_force_kill()
        pid_to_hwnd = {pid: hwnd for hwnd, _title, pid, _path in find_client_windows()}
        for pid, exe in running:
            _close_one_client(pid_to_hwnd.get(pid, 0), pid, exe, timeout, allow_force)
    except Exception as error:
        logger.debug('target client health check failed: %s', error)


def _normalize_device_kind(value):
    text = str(value or '').strip().lower()
    if text in ('pc', 'windows', 'pc 客户端', 'pc客户端', 'pc鸣潮', 'pc 鸣潮'):
        return 'pc'
    if text in ('browser', 'cloud', '云鸣潮', '云游戏'):
        return 'browser'
    return None


def _task_desired_device(task):
    """Return 'pc', 'browser', or None for the device explicitly required by ``task``."""
    try:
        from src.schedule_runtime import scheduled_device
        sched_dev = _normalize_device_kind(scheduled_device())
        if sched_dev in ('pc', 'browser'):
            return sched_dev
    except Exception:
        pass
    if task is None:
        return None
    if type(task).__name__ == 'CustomFlowTask':
        folder = getattr(getattr(task, 'executor', None), 'config_folder', None)
        if folder:
            try:
                from src.task.routine.FlowSteps import (
                    DEFAULT_FLOW_NAME, DEVICE_KEY, FLOW_SELECTOR, FlowStepStore, normalize_items,
                )
                from src.schedule_runtime import scheduled_plan_for
                flows = FlowStepStore(folder).load()
                name = scheduled_plan_for(task) or task.config.get(FLOW_SELECTOR, DEFAULT_FLOW_NAME)
                if name not in flows:
                    name = DEFAULT_FLOW_NAME
                for step in normalize_items(flows.get(name, [])):
                    if not step.get('enabled') or step.get('id') != 'start_game':
                        continue
                    return _normalize_device_kind((step.get('params') or {}).get(DEVICE_KEY))
            except Exception as error:
                logger.debug('custom flow device detection failed: %s', error)
    return None


def _prepare_task_device(task):
    """Switch preferred device before do_refresh when ``task`` explicitly targets PC or browser."""
    desired = _task_desired_device(task)
    if desired not in ('pc', 'browser'):
        return
    try:
        from Mon import og
        dm = getattr(og, 'device_manager', None)
    except Exception:
        return
    if dm is None:
        return
    pref = dm.get_preferred_device() if callable(getattr(dm, 'get_preferred_device', None)) else None
    pref_kind = pref.get('device') if isinstance(pref, dict) else None
    cm = getattr(dm, 'capture_method', None)
    is_browser_cm = cm is not None and (
        type(cm).__name__ == 'BrowserCaptureMethod'
        or hasattr(cm, 'cdp')
        or getattr(cm, 'page', None) is not None
    )
    if desired == 'browser':
        if pref_kind == 'browser':
            return
        devices = getattr(dm, 'device_dict', None) or {}
        browser_dev = next((d for d in devices.values() if isinstance(d, dict) and d.get('device') == 'browser'), None)
        if browser_dev is None and callable(getattr(dm, 'update_browser_device', None)):
            try:
                dm.update_browser_device()
            except Exception as error:
                logger.debug('pre-task update_browser_device failed: %s', error)
            devices = getattr(dm, 'device_dict', None) or {}
            browser_dev = next((d for d in devices.values() if isinstance(d, dict) and d.get('device') == 'browser'), None)
        if browser_dev is not None and isinstance(getattr(dm, 'config', None), dict):
            dm.config['preferred'] = browser_dev['imei']
            logger.info('pre-switched preferred device to browser (%s) for task %s',
                        browser_dev['imei'], type(task).__name__)
        return
    if pref_kind != 'browser' and not is_browser_cm:
        return
    try:
        from src.cloud_compat import close_cloud_browser
        close_cloud_browser(dm)
    except Exception as error:
        logger.debug('pre-task close_cloud_browser failed: %s', error)
    devices = getattr(dm, 'device_dict', None) or {}
    pc_dev = next((d for d in devices.values() if isinstance(d, dict) and d.get('device') == 'windows'), None)
    if pc_dev is None and callable(getattr(dm, 'update_pc_device', None)):
        try:
            dm.update_pc_device()
        except Exception as error:
            logger.debug('pre-task update_pc_device failed: %s', error)
        devices = getattr(dm, 'device_dict', None) or {}
        pc_dev = next((d for d in devices.values() if isinstance(d, dict) and d.get('device') == 'windows'), None)
    if pc_dev is not None and isinstance(getattr(dm, 'config', None), dict):
        dm.config['preferred'] = pc_dev['imei']
        logger.info('pre-switched preferred device from browser to PC (%s) for task %s',
                    pc_dev['imei'], type(task).__name__)


def _device_manager_do_start(self, notify=True):
    """Suppress eager ``start_browser()`` during pre-launch refresh when the task owns start_game."""
    preferred = self.get_preferred_device() if callable(getattr(self, 'get_preferred_device', None)) else None
    if isinstance(preferred, dict) and preferred.get('device') == 'browser':
        active_task = None
        try:
            from Mon import og
            controller = getattr(getattr(og, 'app', None), 'start_controller', None)
            if controller is not None:
                active_task = controller.__dict__.get('_active_task')
        except Exception:
            active_task = None
        skip_reason = None
        if active_task is not None:
            try:
                from src.flow_start_patch import _should_skip_start_device
                skip_reason = _should_skip_start_device(active_task)
            except Exception:
                skip_reason = None
        if skip_reason:
            logger.info('skipping eager cloud browser launch during pre-refresh (%s)', skip_reason)
            if callable(getattr(self, '_leave_child_session', None)):
                self._leave_child_session()
            try:
                from Mon import BrowserInteraction, communicate
                from Mon.device.capture_methods.browser import BrowserCaptureMethod
                if not isinstance(self.capture_method, BrowserCaptureMethod):
                    if self.capture_method is not None:
                        self.capture_method.close()
                    self.capture_method = BrowserCaptureMethod(
                        self.browser_config, self.exit_event, global_config=self.global_config)
                    if getattr(self, 'cloud_automation_active', False):
                        self.capture_method._automation_active = True
                    communicate.overlay_source_changed.emit()
                if (not isinstance(self.interaction, BrowserInteraction)
                        or getattr(self.interaction, 'capture', None) is not self.capture_method):
                    self.interaction = BrowserInteraction(self.capture_method)
                preferred['connected'] = bool(self.capture_method.connected())
                if notify:
                    communicate.adb_devices.emit(True)
            except Exception as error:
                logger.debug('deferred browser setup failed: %s', error)
            return
    return _original_dm_do_start(self, notify=notify)


def _before_start_hook(controller, task=None):
    """任务启动前钩子：按需切换设备并清理多余客户端；仅在框架需要自动启动游戏时校验目标客户端。"""
    try:
        _prepare_task_device(task)
    except Exception as error:
        logger.debug('pre-task device switch failed: %s', error)
    try:
        # 关闭其他客户端是可选行为，完全由 Basic Options 开关控制。
        if _wants_extra_client_cleanup():
            _close_extra_clients(task)
    except Exception as error:
        logger.debug('extra client cleanup failed: %s', error)
    try:
        # 当「运行任务自动启动游戏」关闭或工作流自行负责 start_game 时，
        # 不应提前杀掉正在启动/未就绪的客户端。
        try:
            from src.flow_start_patch import _should_skip_start_device
            if _should_skip_start_device(task):
                return
        except Exception:
            pass
        _ensure_target_client(task)
    except Exception as error:
        logger.debug('target client preflight failed: %s', error)


def _do_start(self, task=None, *args, **kwargs):
    """旧框架兜底补丁：任务启动前执行客户端清理与健康检查。"""
    _before_start_hook(self, task)
    return _original_do_start(self, task, *args, **kwargs)


def install():
    """包装 DeviceManager 的排序与默认选择。失败静默降级。"""
    global _INSTALLED, _PATCHED, _PATCHED_UPDATE, _PATCHED_START, _PATCHED_INIT, \
        _PATCHED_DM_DO_START, _original_init, _original_set_preferred, \
        _original_update_pc_device, _original_do_start, _original_dm_do_start
    if _INSTALLED:
        return
    try:
        from Mon.device.DeviceManager import DeviceManager
        # 幂等靠模块级 _PATCHED 比对，不用函数属性（Cython builtin 无法 setattr）。
        # 用 _BoundMethod 描述符而非裸函数：否则实例调用 get_devices() 时
        # self 丢失，v1.0.77 就是因此让设备下拉和任务全线崩溃。
        if _PATCHED is not None and getattr(DeviceManager, '__dict__', {}).get('get_devices') is _PATCHED:
            _INSTALLED = True
            return

        _original_init = DeviceManager.__init__
        _original_set_preferred = DeviceManager.set_preferred_device
        _original_update_pc_device = DeviceManager.update_pc_device
        _original_dm_do_start = getattr(DeviceManager, 'do_start', None)

        patched_init = _BoundMethod(_init_device_manager)
        patched_get = _BoundMethod(_sorted_devices)
        patched_set = _BoundMethod(_set_preferred_device)
        patched_update = _BoundMethod(_update_pc_device)

        DeviceManager.__init__ = patched_init
        DeviceManager.get_devices = patched_get
        DeviceManager.set_preferred_device = patched_set
        DeviceManager.update_pc_device = patched_update
        _PATCHED_INIT = patched_init
        _PATCHED = patched_get
        _PATCHED_UPDATE = patched_update
        if _original_dm_do_start is not None:
            patched_dm_do_start = _BoundMethod(_device_manager_do_start)
            DeviceManager.do_start = patched_dm_do_start
            _PATCHED_DM_DO_START = patched_dm_do_start

        # 任务启动钩子：优先通过 Mon.hooks 注册，旧框架回退补丁。
        registered_hook = False
        try:
            from Mon.hooks import hooks
            hooks.register_before_start(
                _before_start_hook, name='appruntime.device_selection.before_start', order=10
            )
            registered_hook = True
        except ImportError:
            pass
        except Exception as error:
            logger.debug('device selection Mon.hooks registration failed: %s', error)
        if not registered_hook:
            try:
                from Mon.core.start_controller import StartController
                _original_do_start = StartController.do_start
                patched_start = _BoundMethod(_do_start)
                StartController.do_start = patched_start
                _PATCHED_START = patched_start
            except Exception as error:
                logger.debug('task start hook skipped: %s', error)

        _INSTALLED = True
        logger.info('device selection patch installed (PC first, task server window)')
    except Exception as error:
        logger.warning('failed to install device selection patch: %s', error)
