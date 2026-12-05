"""日常一条龙里的显式 AK 加速器启停步骤（纯 Python，可独立测试）。

全局开关（``Auto Accelerate Global Server with AK``）由执行器在任务首尾
自动启停；这里的两个流水线步骤则让用户自己决定何时加速、何时停止，例如：

    启动 AK 加速器 -> 登录国际服账号 -> 清体力 -> 停止 AK 加速器

模块保持无 Mon / Qt / win32 顶层依赖：所有外部模块都在调用时才导入，
任何一步异常都只写日志，绝不中断流水线后续步骤。
"""

SERVER_CN = '国服'
SERVER_GLOBAL = '国际服'

AK_SERVER_ANY = '不限服务器'
AK_SERVER_GLOBAL = SERVER_GLOBAL
AK_SERVER_CN = SERVER_CN
AK_SERVER_OPTIONS = (AK_SERVER_ANY, AK_SERVER_GLOBAL, AK_SERVER_CN)

AK_SERVER_KEY = '适用服务器'
AK_START = 'ak_start'
AK_STOP = 'ak_stop'


def server_matches(params, server):
    """步骤的服务器条件是否匹配当前服务器；旧计划默认只在国际服执行。"""
    values = params if isinstance(params, dict) else {}
    wanted = values.get(AK_SERVER_KEY, AK_SERVER_GLOBAL)
    if wanted == AK_SERVER_ANY:
        return True
    return wanted == server


def resolve_server(config_folder=None, plan_name=None, preferred=None):
    """推断当前账号所属服务器：当前流程服务器 > 定时任务 > 账号绑定 > 全局配置。"""
    if preferred in (SERVER_CN, SERVER_GLOBAL):
        return preferred
    try:
        from src.schedule_runtime import scheduled_server
        value = scheduled_server()
        if value in (SERVER_CN, SERVER_GLOBAL):
            return value
    except Exception:
        pass

    account = ''
    try:
        from src.schedule_runtime import current_account, scheduled_account
        account = current_account() or scheduled_account() or ''
    except Exception:
        pass
    if not account and config_folder and plan_name:
        try:
            from src.task.routine.RoutinePlans import RoutinePlanAccountStore
            account = RoutinePlanAccountStore(config_folder).get(plan_name) or ''
        except Exception:
            pass
    if account and config_folder:
        try:
            from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore
            for row in MultiAccountConfigStore(config_folder).load():
                if row.get('account_key') == account and row.get('server') in (SERVER_CN, SERVER_GLOBAL):
                    return row['server']
        except Exception:
            pass

    try:
        from config import get_current_server
        value = get_current_server()
        if value in (SERVER_CN, SERVER_GLOBAL):
            return value
    except Exception:
        pass
    return ''


def run_ak_step(entry_id, params=None, server=None, log_info=None,
                log_warning=None, ak_exe=None):
    """执行显式 AK 步骤。

    返回 True=已执行，False=执行失败（只记日志），None=服务器不匹配跳过。
    ``server`` 由调用方解析后传入；未传时本模块自行推断。
    """
    if entry_id not in (AK_START, AK_STOP):
        return False

    info = log_info or (lambda message: None)
    warning = log_warning or (lambda message: None)
    values = params if isinstance(params, dict) else {}
    resolved = server if server is not None else resolve_server()
    if not server_matches(values, resolved):
        info('AK 步骤「{}」按服务器条件（{}）跳过，当前服务器：{}'.format(
            entry_id, values.get(AK_SERVER_KEY, AK_SERVER_GLOBAL), resolved or '未知'))
        return None

    try:
        from src.ak_accelerator import accelerator

        path = ak_exe
        if path is None:
            try:
                from config import ak_exe_path
                path = ak_exe_path() or None
            except Exception:
                path = None
        try:
            from src import ak_accel_patch
        except Exception:
            ak_accel_patch = None

        ctrl = accelerator()
        callbacks = {'log_info': info, 'log_warning': warning}
        if entry_id == AK_START:
            info('流水线步骤：启动 AK 加速器')
            ctrl._launch_triggered = False
            started = bool(ctrl.start(ak_exe=path, **callbacks))
            if (started or getattr(ctrl, '_launch_triggered', False)) and ak_accel_patch is not None:
                # 让执行器在任务结束时兜底停止，避免用户只加了启动步骤时
                # 加速器/计时一直留在后台。已停止的步骤会清掉这个标记。
                if hasattr(ak_accel_patch, 'set_owned'):
                    ak_accel_patch.set_owned(True)
                else:
                    ak_accel_patch._accel_owned = True
            return started
        info('流水线步骤：停止 AK 加速器')
        ctrl.stop(ak_exe=path, **callbacks)
        if ak_accel_patch is not None:
            if hasattr(ak_accel_patch, 'set_owned'):
                ak_accel_patch.set_owned(False)
            else:
                ak_accel_patch._accel_owned = False
        return True
    except Exception as error:
        warning('AK 步骤「{}」异常，任务继续：{}'.format(entry_id, error))
        return False
