"""User-defined task flow orchestrator.

Steps are edited in the GUI and stored in configs/CustomFlows.json. This task
walks the ordered list and drives the whole client lifecycle: start a server's
client, log into an account, run existing tasks, switch accounts and exit the
client. Each step is isolated so a failure does not abort the remaining steps,
except login/switch-account: running tasks under an unverified account is unsafe,
so those failures cancel all remaining steps. A user stop (TaskDisabledException)
always propagates immediately.
"""

import importlib
import logging
import os
import re
import time
from contextlib import contextmanager

from Mon import Config as _Config, Logger, PostMessageInteraction, TaskDisabledException
from Mon.task.exceptions import WaitFailedException

from src.task.BaseCombatTask import BaseCombatTask
from src.task.BaseWWTask import (
    LAUNCH_LOADING_PROGRESS_RE, LOGIN_TEXTS, LOGIN_UPDATE_RESTART_RETRIES,
    AccountBannedException, LoginRestartedException, delegate_sleep_check,
)
from src.task.DomainTask import DomainNotFoundException
from src.task.MouseResetTask import MouseResetTask
from src.task.RoutineTask import RoutineTask, plan_options_for as routine_plan_options
from src.task.WWOneTimeTask import WWOneTimeTask
from src.task.account.MultiAccountConfigStore import (
    MultiAccountConfigStore, account_key_from_ocr, account_key_matches, display_account,
)
from src.task.account.RuntimeTaskConfig import account_task_config, isolated_task_configs
from src.task.routine.AKStep import AK_START, AK_STOP, resolve_server, run_ak_step
from src.task.routine.FlowSteps import (
    BATTLE_PASS_TASK_NAME,
    BOSS_CHALLENGE_COUNT_KEY, BOSS_CHALLENGE_NAME_KEY, BOSS_CHALLENGE_TASK_NAME,
    BOSS_LEVEL_OVERRIDE_KEY, BOSS_PORTRAIT_KEY, BOSS_SERIAL_KEY,
    CLAIM_DAILY_TASK_NAME,
    CULTIVATION_ASCENSION_KEY, CULTIVATION_NIGHTMARE_KEY,
    CULTIVATION_SKILL_KEY, CULTIVATION_TACET_KEY, CULTIVATION_TASK_NAME,
    DEFAULT_FLOW_NAME, DEVICE_CLOUD, DEVICE_FOLLOW,
    DEVICE_KEEP, DEVICE_KEY, DEVICE_PC, DOMAIN_REGION_KEY,
    ECHO_4C_BOSS_KEY, ECHO_4C_COUNT_KEY, ECHO_4C_TASK_NAME, ECHO_STEP_PICKUP_KEY,
    EDIT_FLOWS, ENDGAME_REHEARSAL_KEY, ENDGAME_SHOTS_KEY, ENTRIES_BY_ID,
    FARM_ECHO_BOSS_PROFILE_KEY, FARM_ECHO_COMBAT_WAIT_KEY,
    FARM_ECHO_HEALER_KEY, FARM_ECHO_LEVEL_KEY, FARM_ECHO_LIBERATION_KEY,
    FARM_ECHO_PICKUP_KEY, FARM_ECHO_REPEAT_KEY, FARM_ECHO_SERIAL_KEY,
    FARM_ECHO_SKIP_ABSORB_KEY,
    FARM_ECHO_TASK_NAME, FARM_ECHO_TELEPORT_KEY, FARM_ECHO_TELEPORT_NONE,
    FLOW_EXIT_AFTER_KEY, FLOW_SELECTOR, FORGERY_SERIAL_KEY, FORGERY_TASK_NAME, FORGERY_WEAPON_KEY,
    GUIDE_BOSS_PARAM, GUIDE_BUDGET_PARAM, GUIDE_FORGERY_PARAM,
    GUIDE_ROLE_PARAM, GUIDE_WEEKLY_PARAM,
    MAIN_QUEST_AUTO_COMBAT_KEY, MAIN_QUEST_FAST_TRAVEL_KEY,
    MAIN_QUEST_NON_WORLD_TIMEOUT_KEY, MAIN_QUEST_SKIP_DIALOG_KEY,
    MAIN_QUEST_STUCK_TIMEOUT_KEY, MAIN_QUEST_TASK_NAME,
    MATRIX_BUFF_KEY, MATRIX_LEVEL_KEY, MATRIX_LOW_KEY, MATRIX_MAX_KEY,
    MATRIX_RESIST_KEY, MATRIX_SUB_KEY, MATRIX_TEMPLATES_KEY,
    MERGE_ECHO_TASK_NAME, MERGE_STANDARD_FUSION_KEY,
    NIGHTMARE_TASK_NAME,
    REDEEM_CLAIM_MAIL_KEY, REDEEM_CODES_KEY, REDEEM_SKIP_KEY, REDEEM_TASK_NAME,
    ROUTINE_PLAN_KEY, ROUTINE_TASK_NAME,
    SCAN_READ_CHAINS_KEY, SCAN_REPLACE_OWNED_KEY,
    SERVER_CN, SERVER_FOLLOW, SERVER_GLOBAL,
    SIMULATION_MATERIAL_KEY, SIMULATION_REGION_KEY, SIMULATION_TASK_NAME, STAMINA_COUNT_KEY,
    SWITCH_BACK_DEVICE_KEY,
    TACET_SERIAL_KEY, TACET_TASK_NAME, TACET_ZONE_KEY,
    TOWER_FULL_KEY, TOWER_ONLY_KEY, TOWER_RETRY_KEY,
    TRAINING_GUIDE_TASK_NAME,
    WASTES_SKIP_MAXED_KEY, WASTES_TOKENS_KEY,
    WEEKLY_BOSS_COUNT_KEY, WEEKLY_BOSS_NAME_KEY, WEEKLY_BOSS_TASK_NAME,
    WEEKLY_PORTRAIT_KEY, WEEKLY_SERIAL_KEY,
    FlowStepStore, describe_params, entry_config_type, normalize_items,
    resolve_flow_account, resolve_routine_stamina_overrides, task_reference,
)
from src.task.routine.RoutinePlans import (
    AUTO_LATEST_STEP_KEY, DEFAULT_PLAN_NAME, NIGHTMARE_MODE_ALL, PLAN_SELECTOR,
    RoutinePlanStore, USE_ECHO_BOX_KEY, nightmare_nest_runtime_config,
)
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)


def _flow_diag(event, level=logging.INFO, **fields):
    """统一的结构化流程诊断日志。

    用 key=value 输出关键判定依据，复盘时可直接 grep ``flow diagnostic [...]``
    定位是哪一步、哪个账号、什么状态下失败；模块级 logger 不依赖任务实例，
    异常路径里也能安全记录。
    """
    detail = ' '.join('{}={!r}'.format(key, value) for key, value in fields.items())
    message = 'flow diagnostic [%s] %s' % (event, detail)
    # Mon 的 Logger 是轻量封装，不保证实现 stdlib 的 log(level, ...)。
    if level >= logging.ERROR:
        logger.error(message)
    elif level >= logging.WARNING:
        logger.warning(message)
    else:
        logger.info(message)


def _normalize_flow_device(device):
    text = str(device or '').strip().lower()
    if text in ('pc', 'windows', 'pc 客户端', 'pc客户端', 'pc鸣潮', 'pc 鸣潮'):
        return 'pc'
    if text in ('browser', 'cloud', '云鸣潮', '云游戏'):
        return 'browser'
    return None


def _record_logged_in_account(task, account_key):
    try:
        from src.schedule_runtime import set_current_account
        set_current_account(account_key)
    except Exception:
        pass
    task.info_set('当前账号', display_account(account_key))


# 登录/切号失败后绝不能继续跑任务，否则会在错误账号上执行日常。
ACCOUNT_STEPS = {'login', 'switch_account'}


def flow_options_for(folder):
    """Flow names available in the selector, read from a given config folder."""
    return list(FlowStepStore(folder).load())


@contextmanager
def _no_scheduled_account():
    """Hide a scheduling CLI account from nested one-time tasks.

    A flow owns account/login steps itself. If a task inside the flow also ran
    WWOneTimeTask.run(), a lingering --schedule-account would make it switch
    accounts unexpectedly. Suppress that just for the nested call.
    """
    from src import schedule_runtime

    original = getattr(schedule_runtime, 'scheduled_account', None)
    try:
        schedule_runtime.scheduled_account = lambda: None
        yield
    finally:
        schedule_runtime.scheduled_account = original


def resolve_flow_device(step_device, scheduled=None, default_device=None):
    """Resolve effective device with priority: 计划任务 > 自定义任务流 > 全局默认.

    When an earlier layer is unset / '跟随默认', resolution falls through to the next layer.
    Returns ``(device_kind, source)`` where ``device_kind`` is ``'pc'`` or ``'browser'``
    and ``source`` is ``'schedule'``, ``'flow'``, or ``'default'``.
    """
    sched = _normalize_flow_device(scheduled)
    if sched in ('pc', 'browser'):
        return sched, 'schedule'
    step_dev = _normalize_flow_device(step_device)
    if step_dev in ('pc', 'browser'):
        return step_dev, 'flow'
    fallback = 'browser' if _normalize_flow_device(default_device) == 'browser' else 'pc'
    return fallback, 'default'


class CustomFlowTask(WWOneTimeTask, BaseCombatTask):
    """Run a user-defined sequence of client/account/task steps."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '🔀 自定义任务流'
        self.icon = task_icon('multi-account')
        self.group_name = '日常活动'
        self.group_icon = task_icon('category-daily')
        self.description = '自定义完整执行流程：启动指定服务器、登录账号、执行任务、切换账号、退出客户端。'
        self.support_schedule_task = True
        self.default_config[FLOW_SELECTOR] = DEFAULT_FLOW_NAME
        self.config_description[FLOW_SELECTOR] = '任务流名称，保存在 configs/CustomFlows.json。'
        self.config_type[FLOW_SELECTOR] = {
            'type': 'drop_down',
            'options': flow_options_for(_Config.config_folder),
        }
        self.default_config[EDIT_FLOWS] = False
        self.config_type[EDIT_FLOWS] = {
            'type': 'button',
            'text': '配置任务流',
            'callback': self.configure_flows,
        }
        self.add_exit_after_config()
        self.flow_name = DEFAULT_FLOW_NAME
        self.results = []
        self._early_exit = False
        self.current_server = None
        self._flow_device_override = None

    # ------------------------------------------------------------------ GUI
    def configure_flows(self, on_saved=None):
        from PySide6.QtWidgets import QApplication
        from src.gui.CustomFlowDialog import CustomFlowDialog

        dialog = CustomFlowDialog(QApplication.activeWindow(), self)
        try:
            saved = dialog.exec()
        finally:
            dialog.deleteLater()
        if not saved:
            return
        if callable(on_saved):
            on_saved()
        else:
            self._refresh_flow_tabs()

    @staticmethod
    def _refresh_flow_tabs():
        from PySide6.QtWidgets import QApplication
        try:
            from src.gui.CustomFlowTab import CustomFlowTab
        except ImportError:
            return
        for widget in QApplication.allWidgets():
            if isinstance(widget, CustomFlowTab) and hasattr(widget, '_render'):
                widget._render()

    def flow_options(self):
        return flow_options_for(self.executor.config_folder)

    def configured_accounts(self):
        store = MultiAccountConfigStore(self.executor.config_folder)
        try:
            accounts = store.load()
        except (OSError, ValueError):
            return []
        return [account['account_key'] for account in accounts
                if isinstance(account, dict) and account.get('account_key')]

    def routine_plans(self):
        return routine_plan_options(self.executor.config_folder)

    def config_type_for(self, step_id):
        return entry_config_type(
            step_id,
            accounts=self.configured_accounts(),
            plans=self.routine_plans(),
        )

    # -------------------------------------------------------- login helpers
    def click(self, x=-1, y=-1, *args, **kwargs):
        # Native login ComboBox needs a real cursor hover before background clicks.
        if (getattr(self, '_login_cursor_active', False)
                and isinstance(x, (int, float)) and isinstance(y, (int, float))
                and x >= 1 and y >= 1
                and isinstance(self.executor.interaction, PostMessageInteraction)):
            position = self.executor.interaction.capture.get_abs_cords(x, y)
            import win32api
            win32api.SetCursorPos((int(position[0]), int(position[1])))
            self.sleep(0.2)
        return super().click(x, y, *args, **kwargs)

    def _login_combo(self):
        from src.task.MultiAccountDailyTask import find_login_combo
        hwnd = self.hwnd.hwnd if self.hwnd else 0
        return find_login_combo(hwnd) if isinstance(hwnd, int) and hwnd > 0 else None

    def _at_login_screen(self):
        texts = self.ocr()
        login_hits = [
            b for b in self.find_boxes(texts, LOGIN_TEXTS)
            if not re.search(r'登[录錄]状[态態]', getattr(b, 'name', '') or '')
        ]
        if not login_hits:
            return None
        height = getattr(self, 'height', 0) or 0
        boxes = [
            box for box in texts
            if (re.search(r'\w\*+\w', box.name) or '@' in box.name)
            and (not height or (box.y + box.height / 2) / height < 0.88)
        ]
        return max(boxes, key=lambda box: box.y + box.height / 2) if boxes else None

    def _switch_to_login(self):
        self.log_info(self.tr('Switching back to login screen'))
        esc_found = False
        for _ in range(3):
            self.send_key('esc', after_sleep=1.5)
            if self.wait_feature('esc_setting', time_out=5, raise_if_not_found=False):
                esc_found = True
                break
        if not esc_found:
            self.wait_feature('esc_setting')
        self.capture_esc_profile()
        self.click_relative(0.04, 0.96, after_sleep=1)
        self.click_confirm(timeout=10)

        def _back_at_login():
            if self.check_update_restart_during_login():
                return False
            if self._login_combo() or self._at_login_screen():
                return True
            try:
                texts = self.ocr()
                if self.find_boxes(texts, match=self._LAUNCHER_CONNECT_TEXT):
                    return True
                sidebar = self._sidebar_box()
                if sidebar is not None and self.find_boxes(texts, boundary=sidebar, match=self._LAUNCHER_LOGIN_TEXT):
                    return True
            except Exception:
                pass
            return False

        self.wait_until(_back_at_login, time_out=60, settle_time=2, raise_if_not_found=True)
        self.log_info(self.tr('Back at login screen'))

    def _select_target_account(self, account_key):
        # RoutineTask._login_target_account() calls self._select_target_account,
        # so delegate explicitly (this task does not inherit from RoutineTask).
        return RoutineTask._select_target_account(self, account_key)

    def _login_target_account_once(self, account_key):
        # RoutineTask._login_target_account() calls self._login_target_account_once.
        # Without this delegate, CustomFlowTask login/switch steps fail with
        # AttributeError before any account is selected.
        return RoutineTask._login_target_account_once(self, account_key)

    def _login_target_account(self, account_key):
        self._flow_account_key = account_key
        self.log_info(self.tr('Logging in: {account}').format(
            account=display_account(account_key)))
        for attempt in range(LOGIN_UPDATE_RESTART_RETRIES):
            _flow_diag('login-attempt', target=display_account(account_key),
                       attempt=attempt + 1, maximum=LOGIN_UPDATE_RESTART_RETRIES,
                       restart_pending=bool(getattr(self, '_login_restart_detected', False)))
            try:
                if getattr(self, '_login_restart_detected', False):
                    if self.recover_login_after_update(account_key):
                        _flow_diag('login-recovery-skip', target=display_account(account_key),
                                   attempt=attempt + 1, reason='restarted into target account')
                        _record_logged_in_account(self, account_key)
                        if hasattr(self, 'reset_login_restart_state'):
                            self.reset_login_restart_state()
                        return
                if not self._login_combo():
                    def _selector_ready():
                        at_screen = hasattr(self, '_at_login_screen') and bool(self._at_login_screen())
                        if self._login_combo() or at_screen:
                            return True
                        self._handle_launcher_login_gate()
                        at_screen = hasattr(self, '_at_login_screen') and bool(self._at_login_screen())
                        return bool(self._login_combo() or at_screen)
                    self.wait_until(_selector_ready, time_out=120, settle_time=2, raise_if_not_found=False)
                _flow_diag('login-combo', attempt=attempt + 1,
                           combo_available=bool(self._login_combo()))
                self._ensure_account_list_visible(account_key)
                _flow_diag('login-list-ready', attempt=attempt + 1,
                           target=display_account(account_key))
                prev_outer = getattr(self, '_outer_handles_login_restart', False)
                self._outer_handles_login_restart = True
                try:
                    RoutineTask._login_target_account(self, account_key)
                finally:
                    self._outer_handles_login_restart = prev_outer
                self._learn_feature_code(account_key)
                if hasattr(self, 'reset_login_restart_state'):
                    self.reset_login_restart_state()
                _flow_diag('login-success', target=display_account(account_key),
                           attempt=attempt + 1)
                return
            except LoginRestartedException as error:
                _flow_diag('login-restarted', level=logging.WARNING,
                           target=display_account(account_key), attempt=attempt + 1,
                           error='{}: {}'.format(type(error).__name__, error))
                if attempt + 1 >= LOGIN_UPDATE_RESTART_RETRIES:
                    _flow_diag('login-restart-exhausted', level=logging.ERROR,
                               target=display_account(account_key),
                               attempts=LOGIN_UPDATE_RESTART_RETRIES)
                    raise WaitFailedException(self.tr(
                        'Account selection was interrupted by a restart {count} times'
                    ).format(count=LOGIN_UPDATE_RESTART_RETRIES)) from error
                self.log_warning(self.tr('{error}; restarting the account selection flow').format(
                    error=error))
                if self.recover_login_after_update(account_key):
                    _flow_diag('login-recovery-skip', target=display_account(account_key),
                               attempt=attempt + 1, reason='restarted into target account')
                    _record_logged_in_account(self, account_key)
                    if hasattr(self, 'reset_login_restart_state'):
                        self.reset_login_restart_state()
                    return

    def _read_feature_code(self):
        """读取客户端右下角"特征码: NNN"；失败返回 None（静默降级）。"""
        from src.task.account.FeatureCodeStore import read_feature_code
        return read_feature_code(self)

    def _learn_feature_code(self, account_key):
        """把当前客户端特征码关联到刚登录的账号。"""
        from src.task.account.FeatureCodeStore import learn_account
        try:
            code = learn_account(self, account_key, self.executor.config_folder)
            if code:
                self.log_info(self.tr('Feature code {code} linked to {account}').format(
                    code=code, account=display_account(account_key)))
            return code
        except Exception as error:
            logger.debug(f'learn feature code failed: {error}')
            return None

    def _already_logged_in_as(self, account_key, server=None):
        """当前大世界账号是否已经是目标账号（且服务器一致）。

        特征码是账号唯一标识，游戏内右下角常驻显示，读它即可判断当前账号，
        无需切回登录界面。返回 True 才跳过登录，判定条件保守：
          * 必须能通过特征码反查到账号，且恰好等于目标账号；
          * 账号 key 本身绑定服务器（国服数字 / 国际服邮箱），特征码反查
            到目标账号即说明账号与服务器都对了，无需再比对 current_server
            （工作流刚启动时它为 None，比对会导致该优化永远不生效）。
        """
        try:
            current = self.current_account_by_feature()
            matched = bool(current) and current == account_key
            _flow_diag('already-logged-in', target=display_account(account_key),
                       current=display_account(current) if current else None,
                       skip_login=matched)
            return matched
        except Exception as error:
            _flow_diag('already-logged-in-failed', level=logging.WARNING,
                       target=display_account(account_key),
                       error='{}: {}'.format(type(error).__name__, error))
            return False

    def current_account_by_feature(self):
        """在游戏内通过特征码反查当前账号 key；未关联或读取失败返回 None。"""
        from src.task.account.FeatureCodeStore import resolve_account
        try:
            account, _ = resolve_account(self, self.executor.config_folder)
            return account
        except Exception as error:
            _flow_diag('feature-resolve-failed', level=logging.WARNING,
                       error='{}: {}'.format(type(error).__name__, error))
            return None

    def _ensure_account_list_visible(self, account_key):
        """确保登录页显示完整账号列表，而不是上次登录账号的直达界面。

        游戏重启后会记住上次登录的账号：此时登录页只显示"登录 <账号>"，
        没有账号选择下拉/列表。若此时直接选目标账号，会因为列表里只有
        当前账号而失败。检测到目标账号不在当前可见账号里时，先点画面上的
        「切换账号」按钮（Labels.switch_account 模板）回到账号选择界面。
        """
        from src.Labels import Labels
        from src.task.MultiAccountDailyTask import combo_items

        # 刚经历更新重启：当前看到的可能是上一个进程的残留界面，
        # 不在上面点切换账号，交给登录步骤重选流程处理。
        if self.check_update_restart_during_login():
            return

        # 1) 原生 ComboBox：目标账号已在列表中就无需切换
        combo = self._login_combo()
        if combo:
            items = combo_items(combo)
            visible_keys = [account_key_from_ocr(text) for text in items]
            _flow_diag('account-list-combo', target=display_account(account_key),
                       visible_accounts=[display_account(key) for key in visible_keys if key],
                       item_count=len(items))
            if any(account_key_from_ocr(text) == account_key for text in items):
                return
            if any(account_key_matches(account_key, text) for text in items):
                return
            # 列表里只有别的账号（多半是上次登录的）-> 需要切回账号选择页
            switch = self.find_one(Labels.switch_account, vertical_variance=0.1, threshold=0.7)
            _flow_diag('account-list-switch-button', target=display_account(account_key),
                       found=bool(switch))
            if switch:
                self.log_info(self.tr('Account list hidden; clicking switch-account'))
                self.click(switch, after_sleep=3)
                self.wait_until(
                    lambda: self._account_list_contains(account_key),
                    time_out=45, settle_time=2, raise_if_not_found=False,
                    post_action=self._handle_launcher_login_gate)
                _flow_diag('account-list-after-switch', target=display_account(account_key),
                           visible=bool(self._account_list_contains(account_key)))
            return

        # 2) 无 ComboBox：OCR 判断当前显示的账号是否就是目标账号
        texts = self.ocr()
        visible_keys = [account_key_from_ocr(b.name) for b in texts
                        if '*' in b.name or '@' in b.name]
        _flow_diag('account-list-ocr', target=display_account(account_key),
                   visible_accounts=[display_account(key) for key in visible_keys if key])
        if account_key in visible_keys or any(
                account_key_matches(account_key, b.name) for b in texts
                if '*' in b.name or '@' in b.name):
            return
        switch = self.find_one(Labels.switch_account, vertical_variance=0.1, threshold=0.7)
        _flow_diag('account-list-switch-button', target=display_account(account_key),
                   found=bool(switch), source='ocr')
        if switch:
            self.log_info(self.tr('Account list hidden; clicking switch-account'))
            self.click(switch, after_sleep=3)
            self.wait_until(
                lambda: self._account_list_contains(account_key),
                time_out=45, settle_time=2, raise_if_not_found=False,
                post_action=self._handle_launcher_login_gate)
            _flow_diag('account-list-after-switch', target=display_account(account_key),
                       visible=bool(self._account_list_contains(account_key)), source='ocr')

    def _account_list_contains(self, account_key):
        """当前界面是否已能看到目标账号（ComboBox 或 OCR 账号文字）。"""
        from src.task.MultiAccountDailyTask import combo_items
        if self.check_update_restart_during_login():
            return False
        combo = self._login_combo()
        if combo and any(account_key_matches(account_key, t) for t in combo_items(combo)):
            return True
        try:
            texts = self.ocr()
        except Exception as error:
            _flow_diag('account-list-check-failed', level=logging.WARNING,
                       target=display_account(account_key),
                       error='{}: {}'.format(type(error).__name__, error))
            return False
        return any(account_key_matches(account_key, b.name) for b in texts
                   if '*' in b.name or '@' in b.name)

    # -------------------------------------------------------- server / client
    def _apply_server(self, server):
        """Make ``configured_client_path`` resolve to the requested server."""
        from config import set_server_override
        if server == SERVER_FOLLOW:
            set_server_override(None)
            return
        set_server_override(server)
        self.current_server = server

    def _is_cloud_flow(self):
        """Whether this CustomFlowTask run targets Cloud game (browser).

        Priority: 计划任务 > 自定义任务流 > 当前/默认设备.
        """
        try:
            from src.schedule_runtime import scheduled_device
            sched_dev = scheduled_device()
            if sched_dev == 'browser':
                return True
            if sched_dev == 'pc':
                return False
        except Exception:
            pass
        override = getattr(self, '_flow_device_override', None)
        if override == 'browser':
            return True
        if override == 'pc':
            return False
        try:
            if hasattr(self, 'is_browser') and self.is_browser():
                return True
        except Exception:
            pass
        try:
            from Mon import og
            dm = getattr(og, 'device_manager', None)
            if dm is not None and hasattr(dm, 'get_preferred_device'):
                pref = dm.get_preferred_device() or {}
                if pref.get('device') == 'browser':
                    return True
        except Exception:
            pass
        return False

    def _switch_device(self, target_kind):
        """Switch DeviceManager preferred device synchronously between PC and cloud browser."""
        from Mon import og
        device_manager = getattr(og, 'device_manager', None)
        if device_manager is None:
            raise RuntimeError(self.tr('Device manager is not ready; cannot switch device.'))
        desired = 'browser' if target_kind == 'browser' else 'windows'
        devices = list((getattr(device_manager, 'device_dict', None) or {}).values())
        matched = next((d for d in devices if d.get('device') == desired), None)
        if matched is None and desired == 'windows' and callable(getattr(device_manager, 'update_pc_device', None)):
            device_manager.update_pc_device()
            devices = list((getattr(device_manager, 'device_dict', None) or {}).values())
            matched = next((d for d in devices if d.get('device') == desired), None)
        elif matched is None and desired == 'browser' and callable(getattr(device_manager, 'update_browser_device', None)):
            device_manager.update_browser_device()
            devices = list((getattr(device_manager, 'device_dict', None) or {}).values())
            matched = next((d for d in devices if d.get('device') == desired), None)
        if matched is None:
            if target_kind == 'browser':
                raise RuntimeError(self.tr('云鸣潮设备未启用或不可用，请在设置中确认已开启云游戏。'))
            raise RuntimeError(self.tr('PC 客户端设备不可用。'))

        current_kind = None
        if hasattr(device_manager, 'get_preferred_device'):
            pref = device_manager.get_preferred_device() or {}
            current_kind = pref.get('device')
        is_browser_cm = type(getattr(device_manager, 'capture_method', None)).__name__ == 'BrowserCaptureMethod'
        if (current_kind == 'browser' or is_browser_cm) and desired != 'browser':
            from src.cloud_compat import close_cloud_browser
            close_cloud_browser(device_manager)

        if isinstance(getattr(device_manager, 'config', None), dict):
            device_manager.config['preferred'] = matched['imei']
        if callable(getattr(device_manager, 'do_start', None)):
            device_manager.do_start()
        try:
            from Mon import communicate
            communicate.adb_devices.emit(True)
        except Exception:
            pass

    def _wait_for_cloud_ready(self, account_key=None, time_out=600):
        """Wait for cloud game page -> queue -> game world, extending timeout while queued."""
        from src.task.BaseWWTask import CloudAuthRequiredException, CloudTimeExhaustedException
        if account_key:
            self._flow_account_key = account_key
        self.sleep(3)
        self.logged_in = False
        launch_at = time.monotonic()
        last_diag_at = launch_at
        auth_fail_count = 0
        queue_marked_valid = False
        deadline = launch_at + time_out
        hard_deadline = launch_at + max(time_out, 1800)
        while time.monotonic() < deadline:
            self.sleep_check()
            if hasattr(self, 'handle_cloud_disconnect'):
                try:
                    self.handle_cloud_disconnect()
                except (CloudTimeExhaustedException, CloudAuthRequiredException, AccountBannedException):
                    raise
                except Exception:
                    pass
            try:
                status = self.check_cloud_status() if hasattr(self, 'check_cloud_status') else None
                if status == 'popup':
                    auth_fail_count = 0
                    self.sleep(1)
                    continue
                if status == 'queue':
                    auth_fail_count = 0
                    if account_key and not queue_marked_valid:
                        queue_marked_valid = True
                        try:
                            from src.cloud_compat import mark_cloud_session_valid
                            cfg_folder = getattr(getattr(self, 'executor', None), 'config_folder', None)
                            mark_cloud_session_valid(account_key, config_folder=cfg_folder)
                        except Exception:
                            pass
                    self.set_flow_detail('云鸣潮排队中，等待进入游戏...')
                    deadline = min(hard_deadline, max(deadline, time.monotonic() + 120))
                    self.sleep(5)
                    continue
                if not getattr(self, '_last_cloud_ocr_empty', False):
                    auth_fail_count = 0
                if self.wait_login() or self.logged_in:
                    if account_key:
                        self._flow_account_key = account_key
                        from src.schedule_runtime import set_current_account
                        set_current_account(account_key)
                        self.info_set('当前账号', display_account(account_key))
                        try:
                            from src.cloud_compat import mark_cloud_session_valid
                            cfg_folder = getattr(getattr(self, 'executor', None), 'config_folder', None)
                            mark_cloud_session_valid(account_key, config_folder=cfg_folder)
                        except Exception:
                            pass
                    return True
            except (CloudTimeExhaustedException, AccountBannedException):
                raise
            except CloudAuthRequiredException:
                auth_fail_count += 1
                if auth_fail_count < 3:
                    self.log_info(f'云鸣潮网页登录态暂未就绪，等待重试 ({auth_fail_count}/3)...')
                    self.sleep(2)
                    continue
                if account_key:
                    try:
                        from src.cloud_compat import mark_cloud_session_expired
                        cfg_folder = getattr(getattr(self, 'executor', None), 'config_folder', None)
                        mark_cloud_session_expired(
                            account_key, config_folder=cfg_folder, reason='运行时检测到网页登录态失效'
                        )
                    except Exception:
                        pass
                raise
            now = time.monotonic()
            if now - last_diag_at >= 15:
                last_diag_at = now
                if callable(getattr(self, 'ocr', None)):
                    try:
                        sample_boxes = self.ocr(log=False) or []
                        snippets = []
                        for box in sample_boxes[:8]:
                            raw = str(getattr(box, 'name', '') or '').strip().replace('\n', ' ')
                            if not raw:
                                continue
                            masked = re.sub(r'\d{7,}', lambda m: m.group(0)[:3] + '****' + m.group(0)[-2:], raw)
                            snippets.append(masked[:24])
                        if snippets:
                            self.log_info(f'云鸣潮等待就绪中，当前屏幕文字样本：{snippets}')
                    except Exception:
                        pass
            self.sleep(2)
        raise WaitFailedException(self.tr('Timed out waiting for cloud game to enter the world.'))

    def _next_cloud_account(self):
        """Look ahead for the account that will log in right after start_game."""
        for step in getattr(self, '_remaining_steps', []) or []:
            sid = step.get('id')
            if sid in ('start_game', 'exit_game', 'exit_app'):
                break
            if sid in ('login', 'switch_account'):
                acct = resolve_flow_account(step.get('params') or {})
                if acct:
                    return acct
        try:
            from src.schedule_runtime import scheduled_account
            return scheduled_account()
        except Exception:
            return None

    def _start_client(self, server, device=DEVICE_FOLLOW):
        """Start the requested server's client, replacing a running one if needed.

        The framework normally starts a game before the task runs. When the flow
        asks for a different server (or restarts after an exit), kill the old
        client, refresh the device list so it reads disconnected, then launch.
        """
        from config import configured_client_path, get_current_server, set_server_override
        from Mon import og
        from src.device_selection_patch import _client_dir_matches_target

        if server in (SERVER_FOLLOW, None, ''):
            server = get_current_server()
        try:
            from src.schedule_runtime import scheduled_device
            sched_device = scheduled_device()
        except Exception:
            sched_device = None
        step_device = _normalize_flow_device(device)
        explicit_device = sched_device if sched_device in ('pc', 'browser') else step_device
        if explicit_device == 'browser' and server == SERVER_GLOBAL:
            msg = self.tr('Cloud game currently supports CN server only; switch device to PC for Global server.')
            self.log_warning(msg)
            raise RuntimeError(msg)

        set_server_override(server)
        self.current_server = server
        self.set_flow_detail(f'正在检查 {server} 客户端状态...')

        device_manager = getattr(og, 'device_manager', None)
        if device_manager is None:
            raise RuntimeError(self.tr('Device manager is not ready; cannot start the client.'))

        upcoming_account = None
        if explicit_device == 'browser' or (explicit_device is None and self._is_cloud_flow()):
            upcoming_account = self._next_cloud_account()
            if upcoming_account:
                from src.cloud_compat import close_cloud_browser, cloud_profile_dir_for_account
                cfg_folder = getattr(getattr(self, 'executor', None), 'config_folder', None)
                profile_dir = cloud_profile_dir_for_account(upcoming_account, config_folder=cfg_folder)
                browser_cfg = getattr(device_manager, 'browser_config', None)
                if not isinstance(browser_cfg, dict):
                    browser_cfg = {}
                    device_manager.browser_config = browser_cfg
                prev_dir = browser_cfg.get('user_data_dir')
                cm = getattr(device_manager, 'capture_method', None)
                is_browser_cm = cm is not None and (
                    getattr(cm, 'page', None) is not None
                    or hasattr(cm, 'cdp')
                    or type(cm).__name__ == 'BrowserCaptureMethod'
                )
                if prev_dir != profile_dir and is_browser_cm:
                    close_cloud_browser(device_manager)
                browser_cfg['user_data_dir'] = profile_dir
                self.log_info(
                    self.tr('Pre-selected cloud profile for account {account}').format(
                        account=display_account(upcoming_account)
                    )
                )

        if explicit_device in ('pc', 'browser'):
            self._flow_device_override = explicit_device
            active_kind = None
            if hasattr(device_manager, 'get_preferred_device'):
                pref = device_manager.get_preferred_device() or {}
                active_kind = pref.get('device')
            desired_kind = 'browser' if explicit_device == 'browser' else 'windows'
            if not (sched_device == explicit_device and active_kind == desired_kind):
                self._switch_device(explicit_device)

        # 若开启国际服 AK 自动加速且即将启动国际服客户端，确保先加速再拉起客户端。
        try:
            from src.ak_accel_patch import ensure_accelerated_for_server
            ensure_accelerated_for_server(server, task=self)
        except Exception as error:
            logger.debug(f'auto AK acceleration before client start failed: {error}')

        if self._is_cloud_flow():
            if server == SERVER_GLOBAL:
                msg = self.tr('Cloud game currently supports CN server only; switch device to PC for Global server.')
                self.log_warning(msg)
                raise RuntimeError(msg)
            self.log_info(self.tr('Starting cloud game session (CN server)'))
            self.set_flow_detail('正在启动云鸣潮浏览器会话...')
            cm = getattr(device_manager, 'capture_method', None)
            if cm is None or not (callable(getattr(cm, 'connected', None)) and cm.connected()):
                device_manager.do_start()
            self._wait_for_cloud_ready(account_key=upcoming_account)
            return

        target_path = configured_client_path(server)
        hwnd_window = getattr(device_manager, 'hwnd_window', None)
        hwnd_id = getattr(hwnd_window, 'hwnd', 0) if hwnd_window else 0
        hwnd_valid = isinstance(hwnd_id, int) and hwnd_id > 0
        if hwnd_valid:
            try:
                import win32gui
                hwnd_valid = bool(win32gui.IsWindow(hwnd_id))
            except Exception:
                pass
        window_alive = bool(
            hwnd_window and getattr(hwnd_window, 'exists', False)
            and hwnd_valid and self._game_window_connected()
        )
        # HwndWindow keeps exe_full_path after the game crashes/closes (exists=False, hwnd=0).
        # Never mistake a stale path from a dead handle for a running client.
        running_path = getattr(hwnd_window, 'exe_full_path', None) if window_alive else None
        sleep_fn = getattr(self, 'sleep_unattended', self.sleep)

        same_client = False
        if target_path:
            same_client = bool(
                running_path and _client_dir_matches_target(running_path, target_path)
            )
            if not same_client:
                self.log_info(self.tr('Starting {server} client: {path}').format(
                    server=server, path=target_path))
                if window_alive:
                    self.set_flow_detail('正在关闭旧客户端...')
                    self._graceful_stop_client()
                    sleep_fn(3)
                elif hwnd_window:
                    device_manager.stop_hwnd()
                device_manager.do_refresh(True)
            else:
                # The requested client is already running. Reusing it avoids
                # a needless restart; the following login step detects whether
                # it is on the login screen or inside the game world.
                self.log_info(self.tr('{server} client is already running; reusing it.').format(
                    server=server))
        elif running_path:
            self.log_warning(self.tr(
                'No client path configured for {server}; the already-running client may be a different server. '
                'Set "{path_key}" in Basic Options to switch servers reliably.'
            ).format(server=server, path_key='Global Client Path' if server == SERVER_GLOBAL
                     else 'CN Client Path'))
        else:
            self.log_info(self.tr('No client path configured for {server}; using auto-detection.').format(
                server=server))
            if hwnd_window and not window_alive:
                device_manager.stop_hwnd()
                device_manager.do_refresh(True)

        if not same_client:
            self.set_flow_detail(f'正在拉起 {server} 客户端...')
            try:
                started = self.start_device()
            except Exception as error:
                raise RuntimeError(self.tr('Failed to start the {server} client: {error}').format(
                    server=server, error=error)) from error
            if started is False:
                raise RuntimeError(self.tr('Failed to start the {server} client: {error}').format(
                    server=server, error='start_device returned False'))
        self.set_flow_detail('等待进入登录界面或大世界...')
        self._wait_for_login_or_main()

    def _wait_for_login_or_main(self, time_out=180, max_update_restarts=2, max_progress_extensions=10):
        """After a client launch, wait until a login screen or game world appears.

        When a hot update restarts the client mid-wait, grant a fresh ``time_out``
        window (up to ``max_update_restarts`` times) so the newly restarted game
        is not prematurely timed out by the pre-restart deadline. Similarly, when
        the client is still patching/downloading/verifying/compiling shaders,
        extend the wait window up to ``max_progress_extensions`` times.
        """
        class _UpdateRestartSignal(Exception):
            pass

        restarts_used = 0
        progress_extensions = 0
        while True:
            saw_loading_progress = False
            last_progress_text = ''

            def ready():
                nonlocal saw_loading_progress, last_progress_text
                texts = self.ocr()
                # A hot update may pop "更新完成，游戏即将重启" during launch. Handle
                # it (confirm + wait/re-launch), then immediately abort wait_until to
                # grant a fresh timeout window (avoiding settle_time=2 interference).
                if self.check_update_restart_during_login(texts):
                    if restarts_used < max_update_restarts:
                        raise _UpdateRestartSignal()
                    return False
                login_hits = [
                    b for b in self.find_boxes(texts, LOGIN_TEXTS)
                    if not re.search(r'登[录錄]状[态態]', getattr(b, 'name', '') or '')
                ]
                if self._login_combo() or login_hits:
                    return True
                if self.in_team_and_world():
                    self.logged_in = True
                    self._update_restart_pending = False
                    return True
                for box in (texts or ()):
                    name = str(getattr(box, 'name', '') or '').strip()
                    if name and LAUNCH_LOADING_PROGRESS_RE.search(name):
                        saw_loading_progress = True
                        last_progress_text = name
                        break
                return False

            try:
                matched = self.wait_until(ready, time_out=time_out, settle_time=2, raise_if_not_found=False)
            except _UpdateRestartSignal:
                restarts_used += 1
                progress_extensions = 0
                self._login_restart_detected = False
                self.log_info(
                    self.tr('Game restarted for update; resetting login wait timeout ({used}/{max_restarts})').format(
                        used=restarts_used, max_restarts=max_update_restarts,
                    )
                )
                continue
            if not matched and getattr(self, '_login_restart_detected', False) and restarts_used < max_update_restarts:
                restarts_used += 1
                progress_extensions = 0
                self._login_restart_detected = False
                self.log_info(
                    self.tr('Game window changed during launch; resetting login wait timeout ({used}/{max_restarts})').format(
                        used=restarts_used, max_restarts=max_update_restarts,
                    )
                )
                continue
            if not matched and saw_loading_progress and progress_extensions < max_progress_extensions:
                progress_extensions += 1
                self.log_info(
                    self.tr(
                        'Game update/patching still in progress ({sample}); extending login wait timeout ({used}/{max_ext})'
                    ).format(
                        sample=last_progress_text or 'updating',
                        used=progress_extensions,
                        max_ext=max_progress_extensions,
                    )
                )
                if hasattr(self, 'set_flow_detail'):
                    self.set_flow_detail(f'检测到客户端更新/补丁合成中（{last_progress_text}），继续等待...')
                continue
            if not matched:
                raise WaitFailedException(self.tr('Timed out waiting for the client login screen or game world.'))
            break
        self.sleep(1)

    def _apply_return_device(self, device_manager, return_device):
        """After exiting a client, switch preferred device back according to config."""
        if return_device is None or return_device == DEVICE_KEEP or device_manager is None:
            return
        if return_device == DEVICE_FOLLOW:
            try:
                from config import get_default_device
                target = get_default_device()
            except Exception:
                target = 'pc'
        else:
            target = _normalize_flow_device(return_device)
        if target not in ('pc', 'browser'):
            return
        self._flow_device_override = None
        desired = 'browser' if target == 'browser' else 'windows'
        devices = list((getattr(device_manager, 'device_dict', None) or {}).values())
        matched = next((d for d in devices if d.get('device') == desired), None)
        if matched is None:
            return
        if isinstance(getattr(device_manager, 'config', None), dict):
            device_manager.config['preferred'] = matched['imei']
        if target == 'pc' and callable(getattr(device_manager, 'do_start', None)):
            device_manager.do_start()
        elif target == 'browser':
            cm = getattr(device_manager, 'capture_method', None)
            if cm is not None and type(cm).__name__ != 'BrowserCaptureMethod':
                try:
                    cm.close()
                except Exception:
                    pass
                device_manager.capture_method = None
                device_manager.interaction = None
        try:
            from Mon import communicate
            communicate.adb_devices.emit(True)
        except Exception:
            pass
        self.log_info(self.tr('Switched preferred device back to {device}').format(device=target))

    def _stop_client(self, return_device=None):
        from config import set_server_override
        from Mon import og
        from src.bootstrap import suppress_auto_exit
        from src.schedule_runtime import set_current_account
        device_manager = getattr(og, 'device_manager', None)
        if device_manager is None:
            return
        if self._is_cloud_flow():
            from src.cloud_compat import close_cloud_browser
            self.log_info(self.tr('Closing cloud game browser session'))
            self.set_flow_detail('正在关闭云鸣潮浏览器...')
            with suppress_auto_exit():
                close_cloud_browser(device_manager)
            browser_cfg = getattr(device_manager, 'browser_config', None)
            if isinstance(browser_cfg, dict) and 'user_data_dir' in browser_cfg:
                browser_cfg.pop('user_data_dir', None)
            self.logged_in = False
            self.current_server = None
            set_server_override(None)
            self._flow_account_key = None
            set_current_account(None)
            self._apply_return_device(device_manager, return_device)
            return
        hwnd_window = getattr(device_manager, 'hwnd_window', None)
        if not hwnd_window:
            self.log_info(self.tr('No running client to exit.'))
            self.current_server = None
            set_server_override(None)
            self._apply_return_device(device_manager, return_device)
            return
        self.log_info(self.tr('Exiting current client'))
        self.set_flow_detail('正在关闭客户端...')
        with suppress_auto_exit():
            device_manager.stop_hwnd()
            for attr, val in (('hwnd', 0), ('top_hwnd', 0), ('exists', False), ('exe_full_path', None)):
                if hasattr(hwnd_window, attr):
                    try:
                        setattr(hwnd_window, attr, val)
                    except Exception:
                        pass
            if isinstance(getattr(device_manager, 'config', None), dict):
                device_manager.config['selected_hwnd'] = 0
            interaction = getattr(device_manager, 'interaction', None)
            if interaction is not None:
                for attr, val in (('_dynamic_target_hwnd', 0), ('_activated_hwnds', ())):
                    if hasattr(interaction, attr):
                        try:
                            setattr(interaction, attr, val)
                        except Exception:
                            pass
            getattr(self, 'sleep_unattended', self.sleep)(3)
            device_manager.do_refresh(True)
        self.logged_in = False
        self.current_server = None
        set_server_override(None)
        self._flow_account_key = None
        set_current_account(None)
        self._apply_return_device(device_manager, return_device)

    # ------------------------------------------------------------------ run
    def run(self):
        WWOneTimeTask.run(self)
        from config import set_server_override
        from src.schedule_runtime import scheduled_plan_for

        # 每次任务流启动先清空上次残留的账号与设备上下文，避免无 login 步骤的流被旧账号拦截
        self._flow_account_key = None
        self._flow_device_override = None
        self.current_server = None
        _saved_browser_dir = None
        _has_saved_browser_dir = False
        try:
            from Mon import og
            _bcfg = getattr(getattr(og, 'device_manager', None), 'browser_config', None)
            if isinstance(_bcfg, dict):
                _has_saved_browser_dir = 'user_data_dir' in _bcfg
                _saved_browser_dir = _bcfg.get('user_data_dir')
        except Exception:
            pass
        store = FlowStepStore(self.executor.config_folder)
        flows = store.load()
        # 只认本次由 -t 自动启动的任务携带的 --routine-plan；同一进程后续
        # 手动运行时不再被旧启动参数覆盖页面当前选择的任务流。
        scheduled = scheduled_plan_for(self, consume=True)
        self.flow_name = scheduled if scheduled and scheduled in flows \
            else self.config.get(FLOW_SELECTOR, DEFAULT_FLOW_NAME)
        if self.flow_name not in flows:
            self.flow_name = DEFAULT_FLOW_NAME
        cli_exit = bool(getattr(self, 'exit_after_task', False))
        cfg = getattr(self, 'config', None) or {}
        self._active_flow_settings = store.settings_for(
            self.flow_name,
            fallback_exit_after=bool(cfg.get(FLOW_EXIT_AFTER_KEY, False)),
        )
        self.exit_after_task = cli_exit or bool(self._active_flow_settings.get(FLOW_EXIT_AFTER_KEY, False))
        if store.settings_path.exists() and cfg.get(FLOW_EXIT_AFTER_KEY):
            cfg[FLOW_EXIT_AFTER_KEY] = False
        self.log_info(self.tr('执行任务流：{name}').format(name=self.flow_name))

        steps = normalize_items(flows[self.flow_name])
        selected = [step for step in steps if step['enabled']]
        if not selected:
            self.log_info(self.tr('任务流没有启用的步骤，无需执行。'), notify=True)
            return

        self.info_set('任务流', self.flow_name)
        self.results = []
        self._early_exit = False
        total = len(selected)
        # 结构化步骤状态，供任务监控页实时展示每步 成功/失败/执行中/待执行。
        # 每个字典都放进同一个列表对象：UI 拿到的是引用，原地改 status 即可
        # 立刻反映，不必每步重新 info_set 整个列表。
        self.step_status = [
            {'index': i, 'label': self._step_label(step['id'], step['params']),
             'status': 'pending', 'error': '', 'detail': '', 'substep': ''}
            for i, step in enumerate(selected, 1)
        ]
        self.info_set('步骤状态', self.step_status)
        try:
            skip_until_next_boundary = False
            skip_reason = ''
            skip_boundaries = ()
            account_boundaries = ('start_game', 'login', 'switch_account', 'exit_game', 'ak_stop', 'exit_app')
            server_boundaries = ('start_game', 'ak_stop', 'exit_app')
            for index, step in enumerate(selected, 1):
                step_id = step['id']
                params = step['params']
                label = self._step_label(step_id, params)
                self._remaining_steps = selected[index:]
                entry = self.step_status[index - 1]
                if skip_until_next_boundary:
                    if step_id in skip_boundaries:
                        skip_until_next_boundary = False
                        skip_reason = ''
                        skip_boundaries = ()
                    else:
                        entry['status'] = 'skipped'
                        entry['error'] = skip_reason
                        self.results.append((label, 'skipped', skip_reason))
                        continue
                self.info_set('当前步骤', f'{index}/{total} · {label}')
                entry['status'] = 'running'  # 原地更新，UI 下一秒即可看到执行中
                entry['error'] = ''
                entry['detail'] = ''
                entry['substep'] = ''
                try:
                    self._run_step_with_restart_retry(step_id, params)
                except TaskDisabledException:
                    entry['status'] = 'pending'  # 用户主动停止，不算失败
                    entry['detail'] = ''
                    entry['substep'] = ''
                    raise
                except DomainNotFoundException as error:
                    # 副本在所有地区都不可用：按跳过继续后续步骤，不截图不报错。
                    entry['status'] = 'skipped'
                    entry['error'] = str(error)
                    entry['substep'] = ''
                    self.results.append((label, 'skipped', str(error)))
                    self.log_warning(self.tr('Step "{step}" domain unavailable, skipped').format(step=label))
                    continue
                except AccountBannedException as error:
                    entry['status'] = 'banned'
                    entry['error'] = str(error)
                    entry['detail'] = str(error)
                    entry['substep'] = ''
                    self.results.append((label, 'banned', str(error)))
                    if not getattr(error, 'recorded', False) and hasattr(self, 'record_account_ban'):
                        self.record_account_ban(
                            {
                                'banned_at': error.banned_at,
                                'unban_at': error.unban_at,
                                'remaining_text': error.remaining_text,
                                'reason': getattr(error, 'reason', '') or '账号封禁',
                            },
                            account_key=getattr(self, '_flow_account_key', '') or '',
                            server=getattr(self, 'current_server', '') or '',
                        )
                    self.log_warning(f'步骤「{label}」账号已被封禁，跳过该账号后续步骤：{error}')
                    if step_id == 'start_game':
                        skip_until_next_boundary = True
                        skip_reason = str(error)
                        skip_boundaries = ('start_game', 'switch_account', 'exit_game', 'exit_app', 'ak_stop')
                    else:
                        skip_until_next_boundary = True
                        skip_reason = str(error)
                        skip_boundaries = account_boundaries
                    continue
                except Exception as error:
                    entry['status'] = 'failed'
                    entry['error'] = str(error)
                    entry['substep'] = ''
                    self.results.append((label, 'failed', str(error)))
                    self.log_error(self.tr('任务流步骤失败：{step}').format(step=label), error)
                    shot = f'custom_flow_fail_{step_id}'
                    self.screenshot(shot)
                    try:
                        current = self.current_account_by_feature() if step_id in ACCOUNT_STEPS else None
                    except Exception:
                        current = None
                    _flow_diag('step-failed', level=logging.ERROR, index=index, total=total,
                               step=step_id, label=label,
                               target=display_account(getattr(self, '_flow_account_key', None))
                               if getattr(self, '_flow_account_key', None) else None,
                               current=display_account(current) if current else None,
                               exception='{}: {}'.format(type(error).__name__, error),
                               screenshot=shot)
                    if step_id in ACCOUNT_STEPS:
                        # 仅跳过当前失败账号的依赖步骤，不取消后续独立账号、切服或收尾步骤(ak_stop/exit_app)。
                        reason = self.tr('Login/switch account failed; remaining steps cancelled for this account')
                        skip_until_next_boundary = True
                        skip_reason = reason
                        skip_boundaries = account_boundaries
                        _flow_diag('account-step-cancelled', level=logging.WARNING,
                                   step=step_id, reason=str(reason))
                        self.log_warning(self.tr('Login/switch account failed; remaining steps cancelled for this account.'))
                        continue
                    elif step_id == 'start_game':
                        from src.task.BaseWWTask import CloudAuthRequiredException, CloudTimeExhaustedException
                        if isinstance(error, (CloudAuthRequiredException, CloudTimeExhaustedException)):
                            reason = self.tr('Current cloud account failed; continuing at next switch_account or server boundary')
                            skip_until_next_boundary = True
                            skip_reason = reason
                            skip_boundaries = ('start_game', 'switch_account', 'exit_game', 'exit_app', 'ak_stop')
                            self.log_warning(f'云鸣潮当前账号启动失败，跳过该账号并继续后续账号：{error}')
                        else:
                            reason = self.tr('Start game failed; skipping dependent steps for this server')
                            skip_until_next_boundary = True
                            skip_reason = reason
                            skip_boundaries = server_boundaries
                            self.log_warning(reason)
                        continue
                    # 非账号步骤失败后尽力回到大世界，避免残留在副本或弹窗内拖垮后续切号/任务。
                    if self._game_window_connected():
                        try:
                            self.ensure_main(time_out=60)
                        except TaskDisabledException:
                            raise
                        except Exception as recover_err:
                            logger.debug(f'post-step-failure ensure_main failed: {recover_err}')
                    self.log_warning(self.tr('Continuing with the next step after a failure.'))
                else:
                    entry['status'] = 'success'
                    entry['detail'] = ''
                    entry['substep'] = ''
                    self.results.append((label, 'success', ''))
                    if getattr(self, '_early_exit', False):
                        break

            self.info_set('任务流结果', self.results)
            succeeded = sum(status == 'success' for _, status, _ in self.results)
            self.log_info(self.tr('任务流完成：{success}/{total}').format(
                success=succeeded, total=total), notify=True)
        finally:
            self._remaining_steps = []
            self._flow_account_key = None
            self._flow_device_override = None
            self._active_flow_settings = None
            self.current_server = None
            try:
                from Mon import og
                _bcfg = getattr(getattr(og, 'device_manager', None), 'browser_config', None)
                if isinstance(_bcfg, dict):
                    if _has_saved_browser_dir:
                        _bcfg['user_data_dir'] = _saved_browser_dir
                    else:
                        _bcfg.pop('user_data_dir', None)
            except Exception:
                pass
            try:
                from src.schedule_runtime import set_current_account
                set_current_account(None)
            except Exception:
                pass
            set_server_override(None)

    def _run_step_with_restart_retry(self, step_id, params):
        """步骤中途游戏因资源校验失败重启并恢复后，重跑一次该步骤。

        恢复流程在 OCR 诊断里同步完成并设置 ``_resource_verify_recovered``；
        这里只负责让被打断的步骤续跑，最多重试一次，避免反复重启死循环。
        """
        for attempt in range(2):
            self._resource_verify_recovered = False
            try:
                self._run_step(step_id, params)
            except TaskDisabledException:
                raise
            except Exception:
                if self._resource_verify_recovered and attempt == 0:
                    self.log_warning(self.tr('Step was interrupted by a game repair restart; retrying once'))
                    continue
                raise
            if self._resource_verify_recovered and attempt == 0:
                self.log_warning(self.tr('Step was interrupted by a game repair restart; retrying once'))
                continue
            return

    def _step_label(self, step_id, params):
        entry = ENTRIES_BY_ID.get(step_id)
        entry_name = self.tr(entry.name) if entry else step_id
        pairs = describe_params(entry, params) if entry else []
        detail = ' · '.join(pairs)
        return f'{entry_name}（{detail}）' if detail else entry_name

    def _run_step(self, step_id, params):
        # 每步开始时用特征码反查当前账号（若已关联），写进 info 供监控页显示。
        # 不每次都 OCR：只有登录/切号类步骤后账号才会变，且 OCR 有开销。
        if step_id in ('login', 'switch_account', 'run_task', 'redeem_code'):
            account = self.current_account_by_feature()
            if account:
                self.info_set('当前账号', display_account(account))
        self.log_info(self.tr('执行步骤：{params}').format(params=params))
        if step_id == 'start_game':
            self._start_client(
                params.get('服务器', SERVER_CN),
                device=params.get(DEVICE_KEY, DEVICE_FOLLOW),
            )
        elif step_id in ('login', 'switch_account'):
            self._login_step(params, from_game=step_id == 'switch_account')
        elif step_id == 'run_task':
            self._run_task_step(params)
        elif step_id == 'redeem_code':
            self._redeem_code_step(params)
        elif step_id == 'wait_stamina':
            self._wait_stamina_step(params)
        elif step_id in (AK_START, AK_STOP):
            self._ak_flow_step(step_id, params)
        elif step_id == 'exit_game':
            self._stop_client(
                return_device=params.get(SWITCH_BACK_DEVICE_KEY, DEVICE_FOLLOW),
            )
        elif step_id == 'exit_app':
            self._exit_app_step()
        else:
            raise ValueError(self.tr('未知任务流步骤：{step}').format(step=step_id))

    def _ak_flow_step(self, step_id, params):
        """在任务流指定位置启停 AK；支持 ak_start 位于 start_game 之前的前瞻服务器推断。"""
        folder = getattr(self.executor, 'config_folder', None)
        preferred = getattr(self, 'current_server', None)
        if step_id == AK_START:
            for upcoming in getattr(self, '_remaining_steps', []) or []:
                uid = upcoming.get('id')
                if uid in ('start_game', 'login', 'switch_account'):
                    srv = (upcoming.get('params') or {}).get('服务器')
                    if srv in (SERVER_CN, SERVER_GLOBAL):
                        preferred = srv
                    break
        server = resolve_server(folder, preferred=preferred)
        run_ak_step(step_id, params, server=server,
                    log_info=self.log_info, log_warning=self.log_warning)

    def _wait_stamina_step(self, params):
        """Wait for natural stamina recovery, capped by today's 240 allowance.

        The ledger is keyed by account so multi-account flows do not share a
        budget. A step never waits past 04:00 reset because the ledger rolls
        over by game-day, and never waits more than 240 natural stamina in a
        single game-day.
        """
        from datetime import datetime
        from src.task.routine.StaminaBudget import (
            DAILY_STAMINA_CAP, StaminaWaitLedger, plan_stamina_wait, reset_day,
        )

        account = self._current_account_key()
        target = max(0, int(params.get('目标体力', 160) or 0))
        need = max(0, int(params.get('单次消耗', 60) or 0))
        ledger = StaminaWaitLedger(self.executor.config_folder)

        opened_f2 = False
        try:
            if hasattr(self, 'openF2Book'):
                self.openF2Book('gray_book_boss')
                opened_f2 = True
            self._wait_stamina_inner(ledger, account, target, need, datetime.now())
        finally:
            if opened_f2:
                try:
                    self.ensure_main(time_out=30)
                except Exception:
                    pass

    def _wait_stamina_inner(self, ledger, account, target, need, start_now):
        from src.task.routine.StaminaBudget import DAILY_STAMINA_CAP, plan_stamina_wait, reset_day
        start_day = reset_day(start_now)
        current, _, _ = self._read_stamina_reliable()
        if current < 0:
            self.log_warning(self.tr('Cannot read stamina; skip the wait step.'))
            return
        remaining = ledger.remaining(now=start_now, account=account)
        should_wait, effective_target = plan_stamina_wait(
            current, min(target, DAILY_STAMINA_CAP), remaining, need=need)
        if not should_wait:
            self.log_info(self.tr(
                'Stamina wait skipped: current {current}, target {target}, today left {left}.'
            ).format(current=current, target=target, left=remaining))
            return

        gained = max(0, int(effective_target - current))
        self.log_info(self.tr(
            'Waiting for stamina {current} -> {target} (today budget left {left}).'
        ).format(current=current, target=effective_target, left=remaining))
        max_cap = DAILY_STAMINA_CAP * self.STAMINA_RECOVER_SECONDS + 300
        time_out = min(max(gained * self.STAMINA_RECOVER_SECONDS + 300, 60), max_cap)
        crossed_reset = {'flag': False, 'aborted': False, 'consec_neg': 0, 'reopened': False}

        def reached():
            if reset_day() != start_day:
                crossed_reset['flag'] = True
                return True
            value, _, _ = self._read_stamina_reliable()
            if value < 0:
                crossed_reset['consec_neg'] += 1
                if crossed_reset['consec_neg'] >= 3 and not crossed_reset['reopened']:
                    crossed_reset['reopened'] = True
                    if hasattr(self, 'openF2Book'):
                        try:
                            self.openF2Book('gray_book_boss')
                        except Exception:
                            pass
                    return False
                if crossed_reset['consec_neg'] >= 6:
                    crossed_reset['aborted'] = True
                    return True
                return False
            crossed_reset['consec_neg'] = 0
            self.set_flow_detail(f'等待体力恢复：{value}/{effective_target}')
            return value >= effective_target

        def poll_recover():
            try:
                if hasattr(self, 'handle_monthly_card'):
                    self.handle_monthly_card()
                if hasattr(self, 'handle_cloud_disconnect'):
                    self.handle_cloud_disconnect()
                if hasattr(self, '_cloud_keepalive_nudge'):
                    self._cloud_keepalive_nudge()
                if hasattr(self, '_handle_disconnect_popup'):
                    self._handle_disconnect_popup()
            except Exception as err:
                if type(err).__name__ in (
                    'TaskDisabledException', 'FinishedException',
                    'AccountBannedException', 'CloudTimeExhaustedException',
                    'CloudAuthRequiredException',
                ):
                    raise
            self.sleep(30)

        recovered = self.wait_until(reached, time_out=time_out, settle_time=0,
                                    raise_if_not_found=False, post_action=poll_recover)
        if recovered and not crossed_reset['flag'] and not crossed_reset['aborted']:
            ledger.add(gained, now=start_now, account=account)
            self.log_info(self.tr('Stamina wait finished at {target}.').format(
                target=effective_target))
        else:
            after, _, _ = self._read_stamina_reliable()
            actual = max(0, int(after - current)) if after > 0 else 0
            if actual:
                ledger.add(actual, now=start_now, account=account)
            if crossed_reset['flag']:
                self.log_info(self.tr('Stamina wait stopped at 04:00 daily reset; continue.'))
            elif crossed_reset['aborted']:
                self.log_warning(self.tr('Stamina unreadable repeatedly during wait; aborting wait.'))
            else:
                self.log_warning(self.tr('Stamina wait timed out; continue with remaining steps.'))
        return

    def _current_account_key(self):
        """Best-effort account key for per-account stamina budgeting."""
        try:
            from src import schedule_runtime
            # 进程级当前账号优先于 CLI 参数(切号后会变, 且不被流程内屏蔽)。
            account = schedule_runtime.current_account() or schedule_runtime.scheduled_account()
            if account:
                return str(account).strip()
        except Exception:
            pass
        try:
            return str(self.config.get('Account') or self.info.get('account') or '').strip()
        except Exception:
            return ''

    def _exit_app_step(self):
        """Close the game and mark the flow to exit cleanly after recording summary/history."""
        self._stop_client()
        self.log_info(self.tr('Exiting application'))
        self.exit_after_task = True
        self._early_exit = True

    def _game_state(self):
        """Detect whether the client sits on the login screen or in the world.

        A flow may start on an already-running client that auto-logged into the
        previous account. Both login and switch-account steps must cope with
        that state instead of assuming a freshly launched client shows login.
        """
        try:
            texts = self.ocr()
            if self.check_update_restart_during_login(texts):
                # Hot-update restart dialog: confirm it, then wait for the
                # restarted client to reach login/world before deciding state.
                self._wait_for_login_or_main()
                texts = self.ocr()
            login_hits = [
                b for b in self.find_boxes(texts, LOGIN_TEXTS)
                if not re.search(r'登[录錄]状[态態]', getattr(b, 'name', '') or '')
            ]
            if self._login_combo() or login_hits:
                return 'login'
            if (self.find_boxes(texts, match=self._LAUNCHER_CONNECT_TEXT)
                    or self.find_boxes(texts, match=self._LOGOUT_CONFIRM_TEXT)):
                return 'login'
            from src.task.BaseWWTask import _DISCONNECT_RETURN_LOGIN_RE
            if self.find_boxes(texts, match=_DISCONNECT_RETURN_LOGIN_RE):
                return 'login'
            sidebar = self._sidebar_box()
            if sidebar is not None and self.find_boxes(
                texts, boundary=sidebar,
                match=[self._LAUNCHER_LOGIN_TEXT, self._LAUNCHER_LOGIN_EN_TEXT, self._LAUNCHER_ACCOUNT_TEXT],
            ):
                return 'login'
            from src.Labels import Labels
            if self.find_one(Labels.switch_account, vertical_variance=0.1, threshold=0.7):
                return 'login'
            if self.in_team_and_world():
                return 'world'
        except Exception as error:
            logger.warning(f'game state detection failed: {error}')
        return 'unknown'

    # 启动器「记住账号」直达页: 右侧菜单「退出/公告/工具/账号/设置」, 中间「点击连接」。
    # 此状态下原生登录框(#32770 ComboBox)还不存在, 必须点右侧「账号」-> 确认登出
    # -> 右侧变「登入」-> 点「登入」, 才会出现账号选择框, 否则选账号必然失败。
    #
    # 国服(CN_Windows_Product)与国际服(OS_Windows_Product)右侧菜单布局不同:
    # 国际服菜单整体偏上且有「Asia」服务器按钮, 国服菜单整体下移且没有 Asia。
    # 因此一律优先用 OCR 文本框定位按钮, 坐标仅作漏识时的最后兜底, 避免点偏。
    _LOGOUT_CONFIRM_TEXT = re.compile(r'确认登出账号|確認登出帳號|confirm.*log\s*out|log\s*out.*account', re.IGNORECASE)
    _LAUNCHER_CONNECT_TEXT = re.compile(r'点击连接|點擊連接|Click to Connect', re.IGNORECASE)
    # 用全匹配并限定右侧菜单区域，避免误中底部「登录状态: 0」或国服居中账号弹窗的「登录」提交按钮！
    _LAUNCHER_LOGIN_TEXT = re.compile(r'^\s*(登入|登录)\s*$')
    _LAUNCHER_LOGIN_EN_TEXT = re.compile(r'^\s*(Log\s*In|Login)\s*$', re.IGNORECASE)
    _LAUNCHER_ACCOUNT_TEXT = re.compile(r'^\s*(账号|帳號|Account)\s*$', re.IGNORECASE)
    # 「点击连接」是底部艺术字, OCR 常漏识; 右侧竖排菜单(公告/工具/账号/设置)
    # 是更可靠的启动器特征, 且两服共有。
    _LAUNCHER_MENU_TEXT = re.compile(r'公告|工具|账号|帳號|设置|設定|Account|Settings|Notice', re.IGNORECASE)

    def _sidebar_box(self):
        if hasattr(self, 'box_of_screen'):
            try:
                return self.box_of_screen(0.82, 0.12, 1.0, 0.88)
            except Exception:
                return None
        return None

    def _handle_launcher_login_gate(self):
        """推进启动器直达页 -> 账号选择框, 返回本次是否执行了动作。

        截图路径: 「点击连接」页(右侧有「账号」按钮) -> 点账号 -> 「确认登出账号?」
        弹窗 -> 点确认登出 -> 右侧变「登入」 -> 点登入 -> 出现账号框。每轮只做一步，
        靠外层 wait_until 反复调用直到原生登录框(_login_combo)或账号弹窗出现。

        国服/国际服菜单位置不同, 每一步都先用 OCR 文本框中心定位, 再用模板/坐标兜底。
        """
        texts = self.ocr()
        # 更新重启期间界面随时会被换掉：本轮不点任何按钮，直接让外层继续等。
        if self.check_update_restart_during_login(texts):
            return True
        if hasattr(self, 'handle_server_disconnect_popup') and self.handle_server_disconnect_popup(texts, raise_reselect=False):
            return True
        # 若原生账号选择框或居中账号弹窗已经打开，绝不误点居中「登录」按钮。
        if self._login_combo():
            return False
        # ① 登出确认弹窗: 点「确认登出」(弹窗右侧按钮)。
        if self.find_boxes(texts, match=self._LOGOUT_CONFIRM_TEXT):
            self.log_info(self.tr('Confirming logout of remembered account'))
            confirm = self.find_boxes(texts, match=["确认登出", "確認登出", re.compile(r'confirm|log\s*out', re.IGNORECASE)])
            if confirm:
                self.click(confirm)
            else:
                self.click(0.64, 0.63)  # 弹窗右侧确认按钮兜底
            self.sleep(3)
            return True

        # ② 登出后右侧变「登入」: 仅匹配右侧菜单栏，避免国服无 ComboBox 时误点居中「登录」按钮导致登错号！
        sidebar = self._sidebar_box()
        login_patterns = [self._LAUNCHER_LOGIN_TEXT, self._LAUNCHER_LOGIN_EN_TEXT]
        login_boxes = (self.find_boxes(texts, boundary=sidebar, match=login_patterns)
                       if sidebar is not None
                       else self.find_boxes(texts, match=login_patterns))
        if login_boxes:
            self.log_info(self.tr('Opening account selector via launcher 登入'))
            self.click(login_boxes, after_sleep=2)
            return True

        # ③ 确认找不到账号选择框 -> 选择「切换账号」。
        from src.Labels import Labels
        switch = self.find_one(Labels.switch_account, vertical_variance=0.1, threshold=0.7)
        if switch:
            self.log_info(self.tr('No account selector found; clicking switch-account'))
            self.click(switch, after_sleep=1)
            return True
        # 模板未中: 仅在启动器页面特征明确时按文字点右侧「账号」。
        if not (self.find_boxes(texts, match=self._LAUNCHER_CONNECT_TEXT)
                or self.find_boxes(texts, match=self._LAUNCHER_MENU_TEXT)):
            return False
        self.log_info(self.tr('Remembered-account launcher screen; clicking 账号 to log out'))
        account_boxes = (self.find_boxes(texts, boundary=sidebar, match=self._LAUNCHER_ACCOUNT_TEXT)
                         if sidebar is not None
                         else self.find_boxes(texts, match=self._LAUNCHER_ACCOUNT_TEXT))
        if account_boxes:
            self.click(account_boxes, after_sleep=1)
        else:
            self.click(0.92, 0.54, after_sleep=1)  # 两服菜单中间值兜底
        return True

    def _login_step(self, params, from_game=False):
        if isinstance(params, str):
            params = {'账号': params}
        server = params.get('服务器', SERVER_FOLLOW)
        account_key = resolve_flow_account(params)
        if not account_key:
            raise ValueError(self.tr('登录步骤未指定账号；请选择已有账号或手动填写账号 key。'))

        self.set_flow_detail('检测当前游戏状态...')
        if self._is_cloud_flow():
            from Mon import og
            from src.cloud_compat import switch_cloud_browser_profile
            from src.schedule_runtime import set_current_account
            current_acct = self.current_account_by_feature() if hasattr(self, 'current_account_by_feature') else None
            if current_acct and current_acct == account_key and self.in_team_and_world():
                self.log_info(self.tr('Already logged in as {account} in cloud game; skipping switch.').format(
                    account=display_account(account_key)))
                self._flow_account_key = account_key
                set_current_account(account_key)
                return
            device_manager = getattr(og, 'device_manager', None)
            cfg_folder = getattr(getattr(self, 'executor', None), 'config_folder', None)
            self.set_flow_detail(f'正在切换云鸣潮账号配置：{display_account(account_key)}...')
            switch_cloud_browser_profile(device_manager, account_key, config_folder=cfg_folder)
            self._wait_for_cloud_ready(account_key=account_key)
            return
        state = self._game_state()
        self.log_info(self.tr('Login step detected game state: {state}').format(state=state))
        _flow_diag('login-step-start', target=display_account(account_key),
                   server=server, state=state, from_game=from_game)

        # 优化：游戏已经在大世界、且特征码识别出的当前账号就是目标账号时，
        # 无需切回登录界面重登——直接跳过本步执行后续任务。
        if state == 'world' and self._already_logged_in_as(account_key, server):
            _flow_diag('login-step-skip', target=display_account(account_key),
                       reason='feature code matches target in world')
            self.log_info(self.tr('Already logged in as target account {account}; skipping login.').format(
                account=display_account(account_key)))
            self._flow_account_key = account_key
            try:
                from src.schedule_runtime import set_current_account
                set_current_account(account_key)
            except Exception:
                pass
            self.info_set('当前账号', display_account(account_key))
            if hasattr(self, 'reset_login_restart_state'):
                self.reset_login_restart_state()
            return

        # 确认需要登录：此时才应用目标服务器设置
        if server in (SERVER_CN, SERVER_GLOBAL):
            self._apply_server(server)

        if state == 'world':
            # Already inside the game with the previous account: go back to the
            # login screen, then pick the requested account explicitly.
            _flow_diag('login-step-back-to-login', target=display_account(account_key),
                       reason='world account does not match target')
            self.set_flow_detail('正在返回登录界面...')
            self.logged_in = False
            self.ensure_main(time_out=180)
            self._switch_to_login()
        elif state == 'unknown':
            # Not sure which screen we are on. From in-game, ensure main and logout;
            # on fresh startup (black screen / downloading / shader compile), wait for
            # the client to reach a real login screen or world before selecting.
            _flow_diag('login-step-unknown-state', target=display_account(account_key),
                       from_game=from_game, switch_to_login=from_game)
            if from_game:
                try:
                    self._wait_for_login_or_main(time_out=15)
                except WaitFailedException:
                    pass
                recheck_state = self._game_state()
                at_login = (
                    recheck_state == 'login'
                    or bool(self._login_combo())
                    or (hasattr(self, '_at_login_screen') and bool(self._at_login_screen()))
                )
                if at_login:
                    self.log_info(self.tr('Client is already on the login screen; skipping return-to-login'))
                    state = 'login'
                elif recheck_state == 'world' or self.in_team_and_world():
                    if self._already_logged_in_as(account_key, server):
                        self._flow_account_key = account_key
                        try:
                            from src.schedule_runtime import set_current_account
                            set_current_account(account_key)
                        except Exception:
                            pass
                        self.info_set('当前账号', display_account(account_key))
                        if hasattr(self, 'reset_login_restart_state'):
                            self.reset_login_restart_state()
                        return
                    self.set_flow_detail('正在返回登录界面...')
                    self.logged_in = False
                    self.ensure_main(time_out=180)
                    self._switch_to_login()
                else:
                    self.set_flow_detail('正在返回登录界面...')
                    self.logged_in = False
                    self.ensure_main(time_out=180)
                    self._switch_to_login()
            else:
                self.log_info(self.tr('Waiting for the client to actually reach the login screen'))
                self.set_flow_detail('等待进入登录界面...')
                try:
                    self._wait_for_login_or_main(time_out=600)
                except WaitFailedException:
                    _flow_diag('login-step-not-ready', target=display_account(account_key),
                               reason='client never reached a usable login screen')
                    raise
                if self.in_team_and_world():
                    if self._already_logged_in_as(account_key, server):
                        self._flow_account_key = account_key
                        try:
                            from src.schedule_runtime import set_current_account
                            set_current_account(account_key)
                        except Exception:
                            pass
                        self.info_set('当前账号', display_account(account_key))
                        return
                    self.set_flow_detail('正在返回登录界面...')
                    self.logged_in = False
                    self.ensure_main(time_out=180)
                    self._switch_to_login()

        # 登录步骤刚进入时客户端可能仍在下载更新/黑屏/启动器过渡页，OCR 偶发
        # 噪声会让 _game_state 误判为 login，但账号列表还没渲染，直接选号会
        # 5 次 OCR 全落空后超时。先等画面稳定到可操作的登录/启动器页（原生
        # 框、登录按钮或点击连接），再由下面的 gate 推进账号框。
        # 从游戏内切号（from_game）时画面已在游戏里，不做这个等待。
        if state == 'login' and not from_game:
            self.log_info(self.tr('Waiting for the client to actually reach the login screen'))
            self.set_flow_detail('等待进入登录界面...')
            try:
                self._wait_for_login_or_main(time_out=600)
            except WaitFailedException:
                _flow_diag('login-step-not-ready', target=display_account(account_key),
                           reason='client never reached a usable login screen')
                raise
            if self.in_team_and_world():
                if self._already_logged_in_as(account_key, server):
                    self._flow_account_key = account_key
                    try:
                        from src.schedule_runtime import set_current_account
                        set_current_account(account_key)
                    except Exception:
                        pass
                    self.info_set('当前账号', display_account(account_key))
                    return
                self.set_flow_detail('正在返回登录界面...')
                self.logged_in = False
                self.ensure_main(time_out=180)
                self._switch_to_login()

        # 账号框判定与更新重启重试统一在 _login_target_account 内完成，
        # 保证重启后能把「有框直接选 / 无框走切换账号」整套流程重走一遍。
        self.set_flow_detail(f'正在登录 {display_account(account_key)}...')
        self._login_target_account(account_key)

    def _redeem_code_step(self, params):
        target = getattr(self, '_flow_account_key', None)
        if target:
            current = self.current_account_by_feature()
            if current and current != target:
                raise WaitFailedException(self.tr(
                    'Refusing to run task: current account {current} does not match target {target}'
                ).format(current=display_account(current), target=display_account(target)))
        from src.task.DailyTask import DailyTask
        task = self.executor.get_task_by_class(DailyTask)
        if task is None:
            raise ValueError(self.tr('任务未启用或未注册：{task}').format(task=REDEEM_TASK_NAME))
        with _no_scheduled_account(), isolated_task_configs(self.executor.get_all_tasks()):
            task.redeem_codes(
                params.get(REDEEM_CODES_KEY, ''),
                skip_recorded=bool(params.get(REDEEM_SKIP_KEY, True)),
                claim_mail=bool(params.get(REDEEM_CLAIM_MAIL_KEY, True)),
            )
        self.ensure_main(time_out=180)

    def _run_with_shared_info(self, task, runner):
        old_info = getattr(task, 'info', None)
        task.info = self.info
        try:
            with delegate_sleep_check(self, task):
                return runner()
        finally:
            task.info = old_info

    @contextmanager
    def _with_stamina_overrides(self, target_task, step_params, max_runs):
        from src.schedule_runtime import scheduled_stamina_overrides
        # Only RoutineTask steps own step-level stamina policy fields; do not read stale hidden keys.
        overrides = resolve_routine_stamina_overrides(
            step_params=None,
            flow_settings=getattr(self, '_active_flow_settings', None),
            schedule_overrides=scheduled_stamina_overrides(),
        )
        routine_cfg = {}
        plan_cfg = {}
        ex = getattr(self, 'executor', None)
        if ex is not None and hasattr(ex, 'get_task_by_class'):
            rt = ex.get_task_by_class(RoutineTask)
            if rt is not None and isinstance(getattr(rt, 'config', None), dict):
                routine_cfg = rt.config
        if ex is not None and hasattr(ex, 'config_folder'):
            active_plan = routine_cfg.get(PLAN_SELECTOR, DEFAULT_PLAN_NAME)
            plan_cfg = RoutinePlanStore(ex.config_folder).settings_for(active_plan, fallback=routine_cfg)
        if not overrides and not routine_cfg and not plan_cfg:
            yield
            return
        merged = dict(routine_cfg)
        merged.update(plan_cfg)
        merged.update(overrides)
        prev = RoutineTask.apply_stamina_config(target_task, merged, max_runs)
        try:
            yield
        finally:
            RoutineTask._restore_stamina_wait(target_task, prev)

    def _run_task_step(self, params):
        target = getattr(self, '_flow_account_key', None)
        if target:
            current = self.current_account_by_feature()
            _flow_diag('run-task-account-check', target=display_account(target),
                       current=display_account(current) if current else None,
                       allowed=(not current or current == target))
            if current and current != target:
                raise WaitFailedException(self.tr(
                    'Refusing to run task: current account {current} does not match target {target}'
                ).format(current=display_account(current), target=display_account(target)))
        task_name = params.get('任务', ROUTINE_TASK_NAME)
        reference = task_reference(task_name)
        if not reference:
            raise ValueError(self.tr('未知任务：{task}').format(task=task_name))
        module_name, class_name = reference
        module = importlib.import_module(module_name)
        task_class = getattr(module, class_name)
        task = self.executor.get_task_by_class(task_class)
        if task is None:
            raise ValueError(self.tr('任务未启用或未注册：{task}').format(task=task_name))

        with _no_scheduled_account(), isolated_task_configs(self.executor.get_all_tasks()):
            if class_name != 'RoutineTask':
                self.set_flow_detail(f'正在执行 {task_name}...')
            if class_name == 'RoutineTask':
                from src.task.routine.RoutinePlans import PLAN_SELECTOR, DEFAULT_PLAN_NAME
                plan = params.get(ROUTINE_PLAN_KEY) or task.config.get(PLAN_SELECTOR, DEFAULT_PLAN_NAME)
                plans = routine_plan_options(self.executor.config_folder)
                if plan not in plans:
                    plan = DEFAULT_PLAN_NAME
                from src.schedule_runtime import scheduled_stamina_overrides
                stamina_overrides = resolve_routine_stamina_overrides(
                    step_params=params,
                    flow_settings=getattr(self, '_active_flow_settings', None),
                    schedule_overrides=scheduled_stamina_overrides(),
                )
                prev_stamina_overrides = getattr(task, '_stamina_overrides', None)
                task._stamina_overrides = stamina_overrides or None
                try:
                    if stamina_overrides:
                        with account_task_config(task, stamina_overrides):
                            task.run_selected_plan(plan)
                    else:
                        task.run_selected_plan(plan)
                finally:
                    task._stamina_overrides = prev_stamina_overrides
                routine_results = getattr(task, 'results', None) or []
                failed = [r for r in routine_results if len(r) >= 2 and r[1] == 'failed']
                succeeded = [r for r in routine_results if len(r) >= 2 and r[1] == 'success']
                if failed and not succeeded:
                    detail = failed[0][2] if len(failed[0]) >= 3 and failed[0][2] else failed[0][0]
                    raise RuntimeError(f'日常一条龙全部失败（0/{len(failed)}）：{detail}')
            elif task_name == CLAIM_DAILY_TASK_NAME and class_name == 'DailyTask':
                task.ensure_main(time_out=180)
                task.claim_daily_with_echo_box_topup(bool(params.get(USE_ECHO_BOX_KEY, False)))
                task.claim_mail()
            elif task_name == BATTLE_PASS_TASK_NAME and class_name == 'DailyTask':
                task.ensure_main(time_out=180)
                task.claim_battle_pass()
            elif task_name == NIGHTMARE_TASK_NAME and class_name == 'NightmareNestTask':
                task_config, mode = nightmare_nest_runtime_config(params)
                with account_task_config(task, task_config):
                    if mode == NIGHTMARE_MODE_ALL:
                        self.run_task_by_class(task_class)
                    else:
                        self._run_with_shared_info(task, task.run_capture_mode)
            elif task_name == TACET_TASK_NAME and class_name == 'TacetTask':
                from src.task.routine import RoutineCatalog as catalog
                max_runs = int(params.get(STAMINA_COUNT_KEY, 0) or 0)
                cfg = catalog.tacet_runtime_config(
                    params.get(TACET_ZONE_KEY),
                    auto_latest=bool(params.get(AUTO_LATEST_STEP_KEY, False)),
                    serial=params.get(TACET_SERIAL_KEY, 1),
                )
                with account_task_config(task, cfg), self._with_stamina_overrides(task, params, max_runs):
                    self._run_with_shared_info(task, lambda: (
                        task.ensure_main(time_out=180),
                        task.wait_in_team_and_world(esc=True),
                        task.farm_tacet(max_runs=max_runs),
                    ))
            elif task_name == FORGERY_TASK_NAME and class_name == 'ForgeryTask':
                from src.task.routine import RoutineCatalog as catalog
                max_runs = int(params.get(STAMINA_COUNT_KEY, 0) or 0)
                cfg = catalog.forgery_runtime_config(
                    params.get(DOMAIN_REGION_KEY),
                    params.get(FORGERY_WEAPON_KEY),
                    auto_latest=bool(params.get(AUTO_LATEST_STEP_KEY, False)),
                    serial=params.get(FORGERY_SERIAL_KEY, 1),
                )
                with account_task_config(task, cfg), self._with_stamina_overrides(task, params, max_runs):
                    self._run_with_shared_info(task, lambda: (
                        task.make_sure_in_world(),
                        task.farm_forgery(max_runs=max_runs),
                    ))
            elif task_name == SIMULATION_TASK_NAME and class_name == 'SimulationTask':
                from src.task.routine import RoutineCatalog as catalog
                max_runs = int(params.get(STAMINA_COUNT_KEY, 0) or 0)
                region = params.get(SIMULATION_REGION_KEY) or params.get(DOMAIN_REGION_KEY)
                cfg = catalog.simulation_runtime_config(
                    region,
                    params.get(SIMULATION_MATERIAL_KEY),
                    auto_latest=bool(params.get(AUTO_LATEST_STEP_KEY, False)),
                )
                with account_task_config(task, cfg), self._with_stamina_overrides(task, params, max_runs):
                    self._run_with_shared_info(task, lambda: (
                        task.make_sure_in_world(),
                        task.farm_simulation(max_runs=max_runs),
                    ))
            elif task_name == TRAINING_GUIDE_TASK_NAME and class_name == 'TrainingGuideTask':
                from src.task.TrainingGuideTask import (
                    BUDGET_KEY as GUIDE_BUDGET_KEY,
                    CATEGORY_KEYS as GUIDE_CATEGORY_KEYS,
                    ROLE_KEY as GUIDE_ROLE_KEY,
                )
                guide_config = {
                    GUIDE_ROLE_KEY: params.get(GUIDE_ROLE_PARAM, ''),
                    GUIDE_BUDGET_KEY: int(params.get(GUIDE_BUDGET_PARAM, 240) or 0),
                    GUIDE_CATEGORY_KEYS['forgery']: bool(params.get(GUIDE_FORGERY_PARAM, True)),
                    GUIDE_CATEGORY_KEYS['boss_challenge']: bool(params.get(GUIDE_BOSS_PARAM, True)),
                    GUIDE_CATEGORY_KEYS['weekly_boss']: bool(params.get(GUIDE_WEEKLY_PARAM, False)),
                }
                with account_task_config(task, guide_config):
                    self.run_task_by_class(task_class)
            elif task_name == ECHO_4C_TASK_NAME and class_name == 'FarmEchoTask':
                from src.task.routine import RoutineCatalog as catalog
                boss = params.get(ECHO_4C_BOSS_KEY) or catalog.echo_4c_bosses()[0]
                repeat = int(params.get(ECHO_4C_COUNT_KEY, 1) or 0)
                echo_config = catalog.echo_4c_runtime_config(
                    boss, repeat, boss_level=params.get(BOSS_LEVEL_OVERRIDE_KEY))
                adv = dict(params)
                adv['声骸拾取方式'] = params.get(ECHO_STEP_PICKUP_KEY, catalog.FARM_ECHO_FOLLOW_OPTION)
                catalog.apply_farm_echo_advanced_config(echo_config, adv)
                with account_task_config(task, echo_config):
                    self.run_task_by_class(task_class)
            elif task_name == BOSS_CHALLENGE_TASK_NAME and class_name == 'FarmEchoTask':
                from src.task.routine import RoutineCatalog as catalog
                boss = params.get(BOSS_CHALLENGE_NAME_KEY) or catalog.boss_challenges()[0]
                max_runs = int(params.get(BOSS_CHALLENGE_COUNT_KEY, 1) or 0)
                boss_cfg = catalog.boss_challenge_runtime_config(
                    boss,
                    boss_level=params.get(BOSS_LEVEL_OVERRIDE_KEY),
                    serial=params.get(BOSS_SERIAL_KEY, 1),
                    portrait_id=params.get(BOSS_PORTRAIT_KEY, 0),
                )
                adv = dict(params)
                adv['声骸拾取方式'] = params.get(ECHO_STEP_PICKUP_KEY, catalog.FARM_ECHO_FOLLOW_OPTION)
                catalog.apply_farm_echo_advanced_config(boss_cfg, adv)
                with account_task_config(task, boss_cfg), self._with_stamina_overrides(task, params, max_runs):
                    self._run_with_shared_info(task, lambda: task.farm_and_claim(max_runs=max_runs, weekly=False))
            elif task_name == WEEKLY_BOSS_TASK_NAME and class_name == 'FarmEchoTask':
                from src.task.routine import RoutineCatalog as catalog
                raw_runs = int(params.get(WEEKLY_BOSS_COUNT_KEY, 3) or 0)
                max_runs = min(3, raw_runs) if raw_runs > 0 else 0
                cfg = catalog.weekly_runtime_config(
                    params.get(WEEKLY_BOSS_NAME_KEY),
                    auto_latest=bool(params.get(AUTO_LATEST_STEP_KEY, False)),
                    boss_level=params.get(BOSS_LEVEL_OVERRIDE_KEY),
                    serial=params.get(WEEKLY_SERIAL_KEY, 1),
                    portrait_id=params.get(WEEKLY_PORTRAIT_KEY, 0),
                )
                adv = dict(params)
                adv['声骸拾取方式'] = params.get(ECHO_STEP_PICKUP_KEY, catalog.FARM_ECHO_FOLLOW_OPTION)
                catalog.apply_farm_echo_advanced_config(cfg, adv)
                with account_task_config(task, cfg), self._with_stamina_overrides(task, params, max_runs):
                    self._run_with_shared_info(task, lambda: task.farm_and_claim(max_runs=max_runs, weekly=True))
            elif task_name == FARM_ECHO_TASK_NAME and class_name == 'FarmEchoTask':
                teleport_map = {
                    FARM_ECHO_TELEPORT_NONE: 'No',
                    '讨伐强敌': 'Boss Challenge',
                    '战歌重奏': 'Weekly Challenge',
                    '特殊梦魇': 'Special Nightmare',
                }
                teleport_mode = teleport_map.get(
                    params.get(FARM_ECHO_TELEPORT_KEY, FARM_ECHO_TELEPORT_NONE), 'No')
                serial = max(1, int(params.get(FARM_ECHO_SERIAL_KEY, 1) or 1))
                echo_config = {
                    'Teleport to Boss': teleport_mode,
                    'Boss': str(params.get(FARM_ECHO_BOSS_PROFILE_KEY, 'Other') or 'Other'),
                    'Combat Wait Time': max(0, int(params.get(FARM_ECHO_COMBAT_WAIT_KEY, 0) or 0)),
                    'Echo Pickup Method': params.get(FARM_ECHO_PICKUP_KEY, 'Walk'),
                    'Repeat Farm Count': max(1, int(params.get(FARM_ECHO_REPEAT_KEY, 10000) or 1)),
                    'Use Liberation': bool(params.get(FARM_ECHO_LIBERATION_KEY, True)),
                    'Switch to Healer before and after Combat': bool(params.get(FARM_ECHO_HEALER_KEY, True)),
                    'Skip Echo Absorb': bool(params.get(FARM_ECHO_SKIP_ABSORB_KEY, False)),
                    'Weekly Boss Selection': '按编号',
                    'Auto Select Latest Weekly Boss': False,
                    'Auto Select Latest Domain': False,
                    '_weekly_portrait': 0,
                    '_field_portrait': 0,
                }
                if teleport_mode != 'No':
                    echo_config['Boss Level'] = str(params.get(FARM_ECHO_LEVEL_KEY, '80'))
                if teleport_mode == 'Boss Challenge':
                    echo_config['Which Boss Challenge to Teleport'] = serial
                elif teleport_mode == 'Weekly Challenge':
                    echo_config['Which Weekly Boss to Teleport'] = serial
                elif teleport_mode == 'Special Nightmare':
                    echo_config['Which Special Nightmare to Teleport'] = serial
                with account_task_config(task, echo_config):
                    self.run_task_by_class(task_class)
            elif task_name == '周度游历奖励' and class_name == 'DailyTask':
                task.ensure_main(time_out=180)
                task.check_weekly_garden(raise_on_error=True)
            elif task_name == REDEEM_TASK_NAME and class_name == 'DailyTask':
                task.redeem_codes(
                    params.get(REDEEM_CODES_KEY, ''),
                    skip_recorded=bool(params.get(REDEEM_SKIP_KEY, True)),
                    claim_mail=bool(params.get(REDEEM_CLAIM_MAIL_KEY, True)),
                )
            elif class_name in ('TowerTask', 'MatrixTask', 'WastesTask', 'ScanRosterTask'):
                from src.endgame.accounts import resolve_task_account, use_endgame_account
                account = target or resolve_task_account(self)
                cfg = {}
                if class_name == 'TowerTask':
                    cfg = {
                        TOWER_RETRY_KEY: max(0, int(params.get(TOWER_RETRY_KEY, 1) or 0)),
                        ENDGAME_REHEARSAL_KEY: bool(params.get(ENDGAME_REHEARSAL_KEY, False)),
                        TOWER_FULL_KEY: bool(params.get(TOWER_FULL_KEY, False)),
                        TOWER_ONLY_KEY: str(params.get(TOWER_ONLY_KEY, '') or ''),
                        ENDGAME_SHOTS_KEY: bool(params.get(ENDGAME_SHOTS_KEY, False)),
                    }
                elif class_name == 'MatrixTask':
                    cfg = {
                        MATRIX_SUB_KEY: str(params.get(MATRIX_SUB_KEY, '奇点扩张') or '奇点扩张'),
                        MATRIX_BUFF_KEY: max(1, min(4, int(params.get(MATRIX_BUFF_KEY, 1) or 1))),
                        MATRIX_MAX_KEY: max(0, int(params.get(MATRIX_MAX_KEY, 0) or 0)),
                        '总积分到多少就停': max(0, int(params.get('总积分到多少就停', 0) or 0)),
                        MATRIX_RESIST_KEY: bool(params.get(MATRIX_RESIST_KEY, True)),
                        ENDGAME_REHEARSAL_KEY: bool(params.get(ENDGAME_REHEARSAL_KEY, False)),
                        MATRIX_LEVEL_KEY: max(1, min(120, int(params.get(MATRIX_LEVEL_KEY, 90) or 90))),
                        MATRIX_LOW_KEY: str(params.get(MATRIX_LOW_KEY, '用模板角色') or '用模板角色'),
                        MATRIX_TEMPLATES_KEY: str(params.get(MATRIX_TEMPLATES_KEY, '') or ''),
                        ENDGAME_SHOTS_KEY: bool(params.get(ENDGAME_SHOTS_KEY, False)),
                    }
                elif class_name == 'WastesTask':
                    cfg = {
                        ENDGAME_REHEARSAL_KEY: bool(params.get(ENDGAME_REHEARSAL_KEY, False)),
                        WASTES_SKIP_MAXED_KEY: bool(params.get(WASTES_SKIP_MAXED_KEY, True)),
                        WASTES_TOKENS_KEY: bool(params.get(WASTES_TOKENS_KEY, True)),
                        ENDGAME_SHOTS_KEY: bool(params.get(ENDGAME_SHOTS_KEY, False)),
                    }
                elif class_name == 'ScanRosterTask':
                    cfg = {
                        SCAN_READ_CHAINS_KEY: bool(params.get(SCAN_READ_CHAINS_KEY, True)),
                        SCAN_REPLACE_OWNED_KEY: bool(params.get(SCAN_REPLACE_OWNED_KEY, True)),
                    }
                with use_endgame_account(task, account), account_task_config(task, cfg):
                    self.run_task_by_class(task_class)
            elif task_name == MERGE_ECHO_TASK_NAME and class_name == 'MergeEchoTask':
                from src.task.MergeEchoTask import MANUAL_STANDARD_FUSION
                old_notify = getattr(task, 'notify_if_not_enough', True)
                old_allow = getattr(task, '_allow_standard_fusion', True)
                cfg = {MANUAL_STANDARD_FUSION: bool(params.get(MERGE_STANDARD_FUSION_KEY, False))}
                try:
                    task.notify_if_not_enough = False
                    task._allow_standard_fusion = True
                    with account_task_config(task, cfg):
                        self.run_task_by_class(task_class)
                finally:
                    task.notify_if_not_enough = old_notify
                    task._allow_standard_fusion = old_allow
            elif task_name == CULTIVATION_TASK_NAME and class_name == 'CultivationTask':
                cfg = {
                    'Ascension Materials': bool(params.get(CULTIVATION_ASCENSION_KEY, True)),
                    'Skill Materials': bool(params.get(CULTIVATION_SKILL_KEY, True)),
                    task.TACET_OPTION: bool(params.get(CULTIVATION_TACET_KEY, True)),
                    task.NIGHTMARE_OPTION: bool(params.get(CULTIVATION_NIGHTMARE_KEY, True)),
                }
                with account_task_config(task, cfg), self._with_stamina_overrides(task, params, 0):
                    self.run_task_by_class(task_class)
            elif task_name == MAIN_QUEST_TASK_NAME and class_name == 'MainQuestTask':
                old_abort = getattr(task, '_abort_on_stuck', False)
                cfg = {
                    'Skip Dialog': bool(params.get(MAIN_QUEST_SKIP_DIALOG_KEY, True)),
                    'Auto Combat': bool(params.get(MAIN_QUEST_AUTO_COMBAT_KEY, True)),
                    'Auto Fast Travel': bool(params.get(MAIN_QUEST_FAST_TRAVEL_KEY, True)),
                    'Stuck Timeout (s)': max(5, int(params.get(MAIN_QUEST_STUCK_TIMEOUT_KEY, 20) or 20)),
                    'Non-World Stuck Timeout (s)': max(5, int(params.get(MAIN_QUEST_NON_WORLD_TIMEOUT_KEY, 30) or 30)),
                }
                try:
                    task._abort_on_stuck = True
                    with account_task_config(task, cfg):
                        self.run_task_by_class(task_class)
                finally:
                    task._abort_on_stuck = old_abort
            else:
                self.run_task_by_class(task_class)
        if not getattr(self, 'enabled', True):
            raise TaskDisabledException()
        if not self._is_game_window_alive():
            self.log_warning(self.tr('游戏窗口已关闭或失联，跳过返回大世界等待'))
            return
        self.ensure_main(time_out=180)

    def _is_game_window_alive(self):
        """检查游戏窗口是否仍存在且未失联；云游戏模式下改为检查浏览器会话，无上下文时保守返回 True。"""
        if self._is_cloud_flow():
            dm = getattr(getattr(self, 'executor', None), 'device_manager', None)
            if dm is None:
                try:
                    from Mon import og
                    dm = getattr(og, 'device_manager', None)
                except Exception:
                    dm = None
            cm = getattr(dm, 'capture_method', None) if dm is not None else None
            if cm is not None and callable(getattr(cm, 'connected', None)):
                try:
                    return bool(cm.connected())
                except Exception:
                    return False
            return True
        hwnd_obj = getattr(self, 'hwnd', None)
        if hwnd_obj is None:
            dm = getattr(getattr(self, 'executor', None), 'device_manager', None)
            hwnd_obj = getattr(dm, 'hwnd_window', None) if dm is not None else None
        if hwnd_obj is None:
            return True
        exists = getattr(hwnd_obj, 'exists', None)
        hwnd_val = getattr(hwnd_obj, 'hwnd', None)
        if exists is False or exists == 0 or (hwnd_val is not None and hwnd_val == 0):
            return False
        return True
