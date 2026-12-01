"""设备选择：默认 PC、顺序 PC → 云鸣潮 → 安卓、绝不自动切换。

框架 DeviceManager 有两处行为与本项目要求冲突：
  1. ``get_devices()`` 排序为 adb(0) → windows(1) → browser(2)，导致安卓排最前、
     云鸣潮排最后；
  2. ``set_preferred_device()`` 无参数调用时（启动 / 设备列表刷新）会挑
     "第一个或已连接"的设备并 start()，导致首次启动或插拔模拟器时莫名跳到
     云鸣潮登录或安卓设备。

本项目在 ``main.py`` 早期 monkeypatch：
  * 排序固定为 windows(PC)=0 → browser(云鸣潮)=1 → adb(安卓)=2；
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
_original_set_preferred = None
_original_update_pc_device = None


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


def _sorted_devices(self):
    devices = list(self.device_dict.values())
    order = {'windows': 0, 'browser': 1, 'adb': 2}

    def sort_key(device):
        return order.get(device.get('device'), 3)

    return sorted(devices, key=sort_key)


def _set_preferred_device(self, imei=None, index=-1):
    """无参自动调用时锁定 PC；显式指定（用户手动）保持框架行为。"""
    auto = imei is None and index == -1
    if auto:
        # 已保存的首选若仍有效，尊重它（用户上次手动选的）
        saved = self.config.get('preferred')
        if saved and saved in self.device_dict:
            imei = saved
        else:
            # 未指定或失效：固定选 PC，绝不自动挑 adb/browser
            pc = next((d for d in self.device_dict.values()
                       if d.get('device') == 'windows'), None)
            if pc is None:
                logger.info('no PC device available; leaving preferred device unchanged')
                return
            imei = pc['imei']
            logger.info(f'auto device selection locked to PC: {imei}')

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
            for step in normalize_items(flows.get(name, [])):
                if not step.get('enabled') or step.get('id') != 'start_game':
                    continue
                server = (step.get('params') or {}).get('服务器')
                return server if server in SERVER_OPTIONS else None
        except Exception as error:
            logger.debug('custom flow server detection failed: %s', error)

    # 多账号任务：按卡片顺序取第一个启用账号的服务器。
    if cls in ('MultiAccountDailyTask', 'MultiAccountConfigTask') and folder:
        try:
            from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore
            for account in MultiAccountConfigStore(folder).load():
                if account.get('enabled', True):
                    server = account.get('server')
                    return server if server in SERVER_OPTIONS else None
        except Exception as error:
            logger.debug('multi-account server detection failed: %s', error)
    return None


def _desired_server():
    """本次启动应使用的服务器。

    优先级：任务运行时覆盖（多账号切号 / 工作流步骤）> 计划任务参数 >
    任务自身保存的选择（多账号首个账号 / 工作流 start_game 步骤）> 全局默认。
    只有任务没有选择时才落到全局默认。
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
    task = None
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
    if get_current_server is not None:
        try:
            return get_current_server()
        except Exception:
            pass
    return None


def _window_hwnd_for_server(self, server):
    """在安装目录里找出属于目标服务器的游戏窗口 hwnd。"""
    if not server:
        return None
    try:
        from config import configured_client_path
        from Mon.util.window import find_all_visible_windows

        configured = getattr(self, 'windows_capture_config', None) or {}
        exe_names = configured.get('exe') or []
        if isinstance(exe_names, str):
            exe_names = [exe_names]
        exe_bases = {os.path.basename(str(name)).lower() for name in exe_names}

        candidates = []
        for hwnd, title, exe_name, full_path in find_all_visible_windows():
            if not full_path:
                continue
            if exe_bases and (str(exe_name).lower() not in exe_bases
                              and os.path.basename(full_path).lower() not in exe_bases):
                continue
            candidates.append((hwnd, full_path))
        if not candidates:
            return None

        # 首选：配置的安装目录（Wuthering Waves.exe 所在目录）与窗口客户端目录一致。
        target = configured_client_path(server)
        if target:
            target_dir = os.path.normcase(os.path.dirname(target))
            for hwnd, full_path in candidates:
                parts = os.path.normpath(full_path).split(os.sep)
                # .../Wuthering Waves Game/Client/Binaries/Win64/Client.exe
                if len(parts) >= 4 and os.path.normcase(os.sep.join(parts[:-4])) == target_dir:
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
    """刷新 PC 设备前，把窗口锁定到本次任务选择的服务器客户端。"""
    try:
        server = _desired_server()
        hwnd = _window_hwnd_for_server(self, server)
        if hwnd and hwnd != self.config.get('selected_hwnd'):
            self.config['selected_hwnd'] = hwnd
            logger.info('task client window selected: %s hwnd=%s', server, hwnd)
    except Exception as error:
        logger.debug('task client window preselect failed: %s', error)
    return _original_update_pc_device(self, *args, **kwargs)


def install():
    """包装 DeviceManager 的排序与默认选择。失败静默降级。"""
    global _INSTALLED, _PATCHED, _PATCHED_UPDATE, _original_set_preferred, _original_update_pc_device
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

        _original_set_preferred = DeviceManager.set_preferred_device
        _original_update_pc_device = DeviceManager.update_pc_device

        patched_get = _BoundMethod(_sorted_devices)
        patched_set = _BoundMethod(_set_preferred_device)
        patched_update = _BoundMethod(_update_pc_device)

        DeviceManager.get_devices = patched_get
        DeviceManager.set_preferred_device = patched_set
        DeviceManager.update_pc_device = patched_update
        _PATCHED = patched_get
        _PATCHED_UPDATE = patched_update
        _INSTALLED = True
        logger.info('device selection patch installed (PC first, task server window)')
    except Exception as error:
        logger.warning('failed to install device selection patch: %s', error)
