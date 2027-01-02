"""Declarative daily routine orchestrator.

Users edit an ordered plan in ``configs/RoutinePlans.json``; this task walks the
list, injects each item's parameters into the existing task objects and reuses
their battle/navigation logic. A failing item is isolated so later items still
run. Multi-account users simply pick a different plan name per account.
"""

import logging
from copy import deepcopy
from datetime import date, datetime

import win32api

from Mon import Logger, PostMessageInteraction, TaskDisabledException
from Mon.task.exceptions import WaitFailedException

from src.task.BaseWWTask import (
    LOGIN_TEXTS, LOGIN_UPDATE_RESTART_RETRIES, AccountBannedException,
    CloudAuthRequiredException, CloudTimeExhaustedException, LoginRestartedException,
)
from src.task.BaseCombatTask import BaseCombatTask
from src.task.DailyTask import DailyTask
from src.task.DomainTask import DomainNotFoundException
from src.task.FarmEchoTask import FarmEchoTask
from src.task.ForgeryTask import ForgeryTask
from src.task.MainQuestTask import MainQuestTask
from src.task.MatrixTask import MatrixTask
from src.task.MergeEchoTask import MANUAL_STANDARD_FUSION, MergeEchoTask
from src.task.ScanRosterTask import ScanRosterTask
from src.task.SimulationTask import SimulationTask
from src.task.TacetTask import TacetTask
from src.task.TowerTask import TowerTask
from src.task.WastesTask import WastesTask
from src.task.CultivationTask import CultivationTask
from src.task.TrainingGuideTask import (
    BUDGET_KEY as GUIDE_BUDGET_KEY,
    ROLE_KEY as GUIDE_ROLE_KEY,
    CATEGORY_KEYS as GUIDE_CATEGORY_KEYS,
    TrainingGuideTask,
)
from src.task.MouseResetTask import MouseResetTask
from src.task.NightmareNestTask import NightmareNestTask
from src.task.MultiAccountDailyTask import (
    combo_items, combo_selected_item, find_login_combo, select_combo_item,
)
from src.task.WWOneTimeTask import WWOneTimeTask
from src.task.account.MultiAccountConfigStore import (
    account_key_from_ocr, account_key_matches, display_account,
)
from src.task.account.RuntimeTaskConfig import account_task_config
from src.task.routine import RoutineCatalog as catalog
from src.task.routine.AKStep import AK_START, AK_STOP, resolve_server, run_ak_step
from src.task.routine.RoutinePlans import (
    AUTO_LATEST_STEP_KEY, BOSS_LEVEL_KEY, BOSS_PORTRAIT_KEY, BOSS_SERIAL_KEY,
    CULTIVATION_ASCENSION_KEY, CULTIVATION_NIGHTMARE_KEY,
    CULTIVATION_SKILL_KEY, CULTIVATION_TACET_KEY,
    DEFAULT_PLAN_NAME, EDIT_PLANS, ENDGAME_SHOTS_KEY, ENTRIES_BY_ID,
    FORGERY_SERIAL_KEY,
    MAIN_QUEST_AUTO_COMBAT_KEY, MAIN_QUEST_FAST_TRAVEL_KEY,
    MAIN_QUEST_NON_WORLD_TIMEOUT_KEY, MAIN_QUEST_SKIP_DIALOG_KEY,
    MAIN_QUEST_STUCK_TIMEOUT_KEY, MERGE_STANDARD_FUSION_KEY,
    NIGHTMARE_MODE_ALL, PLAN_EXIT_AFTER_KEY, PLAN_SELECTOR,
    TACET_SERIAL_KEY, USE_ECHO_BOX_KEY,
    WEEKLY_PORTRAIT_KEY, WEEKLY_SERIAL_KEY,
    RoutinePlanAccountStore, RoutinePlanStore, describe_params,
    is_scheduled_today, nightmare_nest_runtime_config, normalize_items,
)
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)


def _routine_diag(event, level=logging.INFO, **fields):
    """统一登录诊断日志；key=value 便于按账号/阶段/异常类型检索。"""
    detail = ' '.join('{}={!r}'.format(key, value) for key, value in fields.items())
    message = 'routine diagnostic [%s] %s' % (event, detail)
    if level >= logging.ERROR:
        logger.error(message)
    elif level >= logging.WARNING:
        logger.warning(message)
    else:
        logger.info(message)


WAIT_STAMINA_KEY = '等待体力恢复'
STAMINA_GAP_KEY = '体力等待缺口上限'
USE_BACKUP_CRYSTAL_KEY = '自动使用备用结晶'
BACKUP_CRYSTAL_MAX_KEY = '备用结晶最大使用点数'


def plan_options_for(folder):
    """返回计划下拉的可选项，按给定配置目录读取（便携版用 %APPDATA% 目录）。"""
    return list(RoutinePlanStore(folder).load())


class RoutineTask(WWOneTimeTask, BaseCombatTask):
    """Run a user-defined sequence of daily/stamina tasks."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '🧩 日常一条龙'
        self.icon = task_icon('daily')
        self.group_name = '日常活动'
        self.group_icon = task_icon('category-daily')
        self.description = '高度自定义的日常流水线，每个账号可选择自己的计划。'
        self.support_schedule_task = True
        self.default_config[PLAN_SELECTOR] = DEFAULT_PLAN_NAME
        self.config_description[PLAN_SELECTOR] = '计划名称，保存在 configs/RoutinePlans.json。'
        # 用框架解析后的 config_folder（便携版是 %APPDATA%/AppRuntime/configs），
        # 不能用相对 'configs'：那样会读到程序目录下的空/旧配置，导致计划
        # 下拉只显示「默认」，看不到用户实际添加的计划（如「国际默认」）。
        from Mon import Config as _Config
        self.config_type[PLAN_SELECTOR] = {
            'type': 'drop_down',
            'options': plan_options_for(_Config.config_folder),
        }
        self.default_config[EDIT_PLANS] = False
        self.config_type[EDIT_PLANS] = {
            'type': 'button',
            'text': '配置流水线',
            'callback': self.configure_plans,
        }
        # 体力不足时可等待自然恢复，尽量耗尽当天体力；次数为 0 的副本等待后补刷一轮即结束。
        self.default_config[WAIT_STAMINA_KEY] = False
        self.config_description[WAIT_STAMINA_KEY] = (
            '体力只差一点就等自然恢复，尽量耗尽当天体力；次数为 0 的副本等恢复后补刷一轮即结束。'
            '若已在「配置流水线 → 整体设置」中保存过计划级设置，则优先以计划级设置为准。')
        self.default_config[STAMINA_GAP_KEY] = 10
        self.config_description[STAMINA_GAP_KEY] = (
            '仅当体力差额不超过此值时才等待；差得太多则跳过，避免长时间挂机。')
        self.default_config[USE_BACKUP_CRYSTAL_KEY] = False
        self.config_description[USE_BACKUP_CRYSTAL_KEY] = (
            '体力不足时自动使用备用结晶（结晶单质）补齐；需同时开启「等待体力恢复」才会生效，差额超过最大点数时会先等体力恢复到差额以内再使用备用结晶。')
        self.default_config[BACKUP_CRYSTAL_MAX_KEY] = 5
        self.config_description[BACKUP_CRYSTAL_MAX_KEY] = (
            '单次最多消耗的备用结晶点数；超过此点数先等待自然体力恢复，差额降到此值以内后再用备用结晶补齐。')
        self.add_exit_after_config()
        self.plan_name = DEFAULT_PLAN_NAME
        self.results = []

    # ------------------------------------------------------------------ GUI
    def configure_plans(self, on_saved=None):
        from PySide6.QtWidgets import QApplication
        from src.gui.RoutinePlanDialog import RoutinePlanDialog

        dialog = RoutinePlanDialog(QApplication.activeWindow(), self)
        try:
            saved = dialog.exec()
        finally:
            dialog.deleteLater()
        if not saved:
            return
        if callable(on_saved):
            on_saved()
        else:
            # 任务设置页的「配置流水线」按钮会把 clicked 的 bool 传进来，
            # on_saved 因此不可调用。此时主动刷新自定义页的下拉框，避免
            # 删除/新建计划后外层仍显示旧列表。
            self._refresh_routine_tabs()

    @staticmethod
    def _refresh_routine_tabs():
        from PySide6.QtWidgets import QApplication
        try:
            from src.gui.RoutineTab import RoutineTab
        except ImportError:
            return
        for widget in QApplication.allWidgets():
            if isinstance(widget, RoutineTab) and hasattr(widget, '_render'):
                widget._render()

    def configure_training_guide(self, on_saved=None):
        """Open the training-guide planner (material shortage -> runs)."""
        from PySide6.QtWidgets import QApplication
        from src.gui.TrainingGuideDialog import TrainingGuideDialog

        dialog = TrainingGuideDialog(QApplication.activeWindow(), self)
        try:
            saved = dialog.exec()
        finally:
            dialog.deleteLater()
        if saved and callable(on_saved):
            on_saved()

    def plan_options(self):
        return list(RoutinePlanStore(self.executor.config_folder).load())

    # ------------------------------------------------- optional account login
    # These mirror MultiAccountConfigTask's login helpers but stay local so the
    # routine task never depends on the multi-account task's private state.

    def click(self, x=-1, y=-1, *args, **kwargs):
        # Native login ComboBox needs a real cursor hover before background clicks.
        if (getattr(self, '_login_cursor_active', False)
                and isinstance(x, (int, float)) and isinstance(y, (int, float))
                and x >= 1 and y >= 1
                and isinstance(self.executor.interaction, PostMessageInteraction)):
            position = self.executor.interaction.capture.get_abs_cords(x, y)
            win32api.SetCursorPos((int(position[0]), int(position[1])))
            self.sleep(0.2)
        return super().click(x, y, *args, **kwargs)

    def _login_combo(self):
        hwnd = self.hwnd.hwnd if self.hwnd else 0
        return find_login_combo(hwnd) if isinstance(hwnd, int) and hwnd > 0 else None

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
        self.wait_until(
            lambda: (not self.check_update_restart_during_login()) and (self._login_combo() or self._at_login_screen()),
            time_out=60, settle_time=2, raise_if_not_found=True)
        self.log_info(self.tr('Back at login screen'))

    def _at_login_screen(self):
        import re as _re
        texts = self.ocr()
        login_hits = [
            b for b in self.find_boxes(texts, LOGIN_TEXTS)
            if not _re.search(r'登[录錄]状[态態]', getattr(b, 'name', '') or '')
        ]
        if not login_hits:
            return None
        height = getattr(self, 'height', 0) or 0
        boxes = [
            box for box in texts
            if (_re.search(r'\w\*+\w', box.name) or '@' in box.name)
            and (not height or (box.y + box.height / 2) / height < 0.88)
        ]
        return max(boxes, key=lambda box: box.y + box.height / 2) if boxes else None

    def _select_target_account(self, account_key):
        def ensure_no_restart():
            if self.check_update_restart_during_login():
                _routine_diag('select-restart-detected', level=logging.WARNING,
                              target=display_account(account_key))
                raise LoginRestartedException(
                    self.tr('Game restarted during account selection'))

        def not_found():
            # 更新重启会让旧账号列表失效；这种情况交给重试流程重选，
            # 不能直接判登录失败（否则任务流会继续跑在错误账号上）。
            restart = bool(getattr(self, '_login_restart_detected', False))
            _routine_diag('select-not-found', level=logging.WARNING,
                          target=display_account(account_key), restart_pending=restart)
            if restart:
                return LoginRestartedException(
                    self.tr('Game restarted during account selection'))
            return WaitFailedException(
                self.tr('Account {account} not found in the login list').format(
                    account=display_account(account_key)))

        ensure_no_restart()
        combo = self._login_combo()
        if combo:
            items = combo_items(combo)
            keys = [account_key_from_ocr(text) for text in items]
            matches = [index for index, key in enumerate(keys) if key == account_key]
            if not matches:
                matches = [index for index, text in enumerate(items)
                           if account_key_matches(account_key, text)]
            _routine_diag('select-combo', target=display_account(account_key),
                          item_count=len(items),
                          accounts=[display_account(key) for key in keys if key],
                          match_index=matches[-1] if matches else None)
            if matches and select_combo_item(combo, matches[-1]):
                self.sleep(1)
                selected_raw = combo_selected_item(combo)
                selected = account_key_from_ocr(selected_raw)
                _routine_diag('select-combo-confirm', target=display_account(account_key),
                              selected=display_account(selected) if selected else None)
                if selected == account_key or account_key_matches(account_key, selected_raw):
                    ensure_no_restart()
                    return
            raise not_found()
        # OCR fallback for accounts that do not expose a native ComboBox.
        previous = getattr(self, '_ocr_account_selection', False)
        _routine_diag('select-ocr-start', target=display_account(account_key))
        try:
            self._ocr_account_selection = True
            for attempt in range(5):
                self.sleep(1)
                ensure_no_restart()
                box = self._at_login_screen()
                if box is None:
                    _routine_diag('select-ocr-no-account-box', target=display_account(account_key),
                                  attempt=attempt + 1)
                    continue
                self.click(box, after_sleep=2)
                self.sleep(1)
                ensure_no_restart()
                matches = [b for b in self.ocr()
                           if account_key_matches(account_key, b.name)]
                _routine_diag('select-ocr-candidates', target=display_account(account_key),
                              attempt=attempt + 1, count=len(matches))
                if matches:
                    self.click(max(matches, key=lambda b: b.y + b.height / 2), after_sleep=2)
                    self.sleep(1)
                    ensure_no_restart()
                    return
            raise not_found()
        finally:
            self._ocr_account_selection = previous

    def _login_target_account(self, account_key):
        """选号遇到更新重启时重新选号，不把界面失效误判为登录失败。"""
        for attempt in range(LOGIN_UPDATE_RESTART_RETRIES):
            _routine_diag('login-attempt', target=display_account(account_key),
                          attempt=attempt + 1, maximum=LOGIN_UPDATE_RESTART_RETRIES)
            try:
                self._login_target_account_once(account_key)
                _routine_diag('login-success', target=display_account(account_key),
                              attempt=attempt + 1)
                return
            except LoginRestartedException as error:
                # 若由 CustomFlowTask 外层统一编排更新重启重试（需重跑 gate + 账号列表判定），直接透传。
                if getattr(self, '_outer_handles_login_restart', False):
                    raise
                _routine_diag('login-restarted', level=logging.WARNING,
                              target=display_account(account_key), attempt=attempt + 1,
                              error='{}: {}'.format(type(error).__name__, error))
                if attempt + 1 >= LOGIN_UPDATE_RESTART_RETRIES:
                    _routine_diag('login-restart-exhausted', level=logging.ERROR,
                                  target=display_account(account_key),
                                  attempts=LOGIN_UPDATE_RESTART_RETRIES)
                    raise WaitFailedException(self.tr(
                        'Account selection was interrupted by a restart {count} times'
                    ).format(count=LOGIN_UPDATE_RESTART_RETRIES)) from error
                self.log_warning(self.tr('{error}; waiting for restart and selecting again').format(error=error))
                if self.recover_login_after_update(account_key):
                    # 特征码确认重启后已经是目标账号，跳过登录直接执行任务。
                    try:
                        from src.schedule_runtime import set_current_account
                        set_current_account(account_key)
                    except Exception:
                        pass
                    _routine_diag('login-recovery-skip', target=display_account(account_key),
                                  attempt=attempt + 1)
                    return

    def _login_target_account_once(self, account_key):
        was_enabled = False
        mouse_reset = self.executor.get_task_by_class(MouseResetTask)
        if mouse_reset:
            was_enabled = bool(getattr(mouse_reset, '_enabled', mouse_reset.enabled))
            if was_enabled:
                # 仅在内存中临时暂停 MouseResetTask，避免写入 MouseResetTask.json 导致崩溃后永久禁用。
                mouse_reset._enabled = False
        try:
            self._select_target_account(account_key)
            _routine_diag('select-done', target=display_account(account_key))
            previous = getattr(self, '_login_cursor_active', False)
            try:
                self._login_cursor_active = True
                self.sleep(4)
                login = self.find_boxes(self.ocr(), boundary=self.box_of_screen(0.3, 0.3, 0.7, 0.8),
                                        match=LOGIN_TEXTS)
                if login:
                    self.click(login, after_sleep=3)
                else:
                    _routine_diag('login-click-fallback', level=logging.WARNING,
                                  target=display_account(account_key),
                                  reason='login button not found by OCR')
                    self.click_relative(0.5, 0.568, hcenter=True, vcenter=True, after_sleep=3)
                _routine_diag('login-click', target=display_account(account_key),
                              source='ocr' if login else 'coordinate')
                self.logged_in = False
                self._update_restart_observed = False
                # 登录进入大世界偶发超时：重试一次再确认失败，避免偶发
                # 加载慢导致整条流水线/账号队列被误判为失败。
                from Mon.task.exceptions import TaskDisabledException as _TaskDisabled
                from Mon import CannotFindException as _CannotFind
                prev_reselect = getattr(self, '_reselect_on_disconnect', False)
                self._reselect_on_disconnect = True
                try:
                    try:
                        self.ensure_main(time_out=180)
                    except (_TaskDisabled, _CannotFind):
                        # 用户主动停止 / 卡在登录页(已触发退出), 都不再重试,
                        # 否则 retry 会把登录超时吞掉继续空转。
                        raise
                    except (AccountBannedException, LoginRestartedException):
                        raise
                    except Exception as first_error:
                        _routine_diag('login-world-timeout', level=logging.WARNING,
                                      target=display_account(account_key),
                                      error='{}: {}'.format(type(first_error).__name__, first_error))
                        self.log_warning(self.tr('Login did not reach the game world ({error}); retrying once.').format(error=first_error))
                        self.ensure_main(time_out=180)
                finally:
                    self._reselect_on_disconnect = prev_reselect
                # 若在点击登录后的进世界过程中触发了热更新重启，校验当前实际进入的账号，
                # 防止重启后自动登入旧缓存号并把错误特征码覆盖进 FeatureCodes.json。
                try:
                    from src.task.account.FeatureCodeStore import learn_account, resolve_account
                    existing, _ = resolve_account(self, self.executor.config_folder)
                    if existing and existing != account_key:
                        _routine_diag('login-world-account-mismatch', level=logging.WARNING,
                                      target=display_account(account_key),
                                      actual=display_account(existing))
                        raise LoginRestartedException(
                            self.tr('Logged into a different account after restart; reselecting'))
                    if getattr(self, '_update_restart_observed', False) and not existing:
                        # 重启后进入未知账号，同样要求重新选号确认（而非直接盲认目标号）。
                        self._update_restart_observed = False
                        raise LoginRestartedException(
                            self.tr('Game restarted after clicking login; confirming target account'))
                    code = learn_account(self, account_key, self.executor.config_folder)
                    if code:
                        self.log_info(self.tr('Feature code {code} linked to {account}').format(
                            code=code, account=display_account(account_key)))
                except LoginRestartedException:
                    raise
                except Exception:
                    pass
                # Record the actually logged-in account for per-account budgets
                # (stamina ledger). Must survive _no_scheduled_account() which
                # only hides the CLI arg for nested tasks.
                try:
                    from src.schedule_runtime import set_current_account
                    set_current_account(account_key)
                except Exception:
                    pass
                try:
                    from src.task.account.AccountProfileStore import AccountProfileStore
                    cfg_folder = getattr(getattr(self, 'executor', None), 'config_folder', '')
                    if cfg_folder:
                        AccountProfileStore(cfg_folder).clear_ban(account_key)
                except Exception:
                    pass
                if hasattr(self, 'reset_login_restart_state'):
                    self.reset_login_restart_state()
                _routine_diag('login-world-confirmed', target=display_account(account_key))
                self.log_info(self.tr('{account} logged in successfully').format(
                    account=display_account(account_key)))
            finally:
                self._login_cursor_active = previous
        finally:
            if was_enabled and mouse_reset:
                mouse_reset._enabled = True

    # ------------------------------------------------------------------ run
    def run(self):
        WWOneTimeTask.run(self)
        self.results = []
        from src.schedule_runtime import scheduled_account, scheduled_plan_for

        store = RoutinePlanStore(self.executor.config_folder)
        plans = store.load()
        # 定时任务可以在命令行指定计划配置和账号，优先于配置里的默认值（消费一次避免污染后续手动运行）。
        scheduled = scheduled_plan_for(self, consume=True)
        if scheduled and scheduled in plans:
            self.plan_name = scheduled
        else:
            self.plan_name = self.config.get(PLAN_SELECTOR, DEFAULT_PLAN_NAME)
        items = normalize_items(plans.get(self.plan_name, plans[DEFAULT_PLAN_NAME]))
        selected = [item for item in items if item['enabled']]
        if not selected:
            self.log_info(self.tr('流水线没有启用的步骤，无需执行。'), notify=True)
            return

        # 执行账号：定时任务命令行指定优先；未指定时不切号（沿用当前登录账号）。
        # 状态感知登录：支持游戏刚启动停在登录/标题页或已在目标号，避免盲目按 ESC 切号导致定时启动崩溃。
        account_key = scheduled_account() or RoutinePlanAccountStore(
            self.executor.config_folder).get(self.plan_name)
        if account_key:
            self.info_set('执行账号', display_account(account_key))
            from src.task.CustomFlowTask import CustomFlowTask
            raw_flow = self.executor.get_task_by_class(CustomFlowTask) if getattr(self, 'executor', None) else None
            flow_owner = raw_flow if isinstance(raw_flow, CustomFlowTask) else None
            if flow_owner is not None and hasattr(flow_owner, '_login_step'):
                flow_owner._login_step(account_key, from_game=False)
            else:
                combo = self._login_combo() if hasattr(self, '_login_combo') else None
                try:
                    at_screen = self._at_login_screen() if hasattr(self, '_at_login_screen') else None
                except Exception:
                    at_screen = None
                at_login = (isinstance(combo, int) and combo > 0) or (
                    at_screen is not None and isinstance(getattr(at_screen, 'name', None), str)
                )
                if not at_login:
                    self._switch_to_login()
                self._login_target_account(account_key)

        # 结构化步骤状态供任务监控页展示（与 CustomFlowTask 同格式）。只有
        # 日常一条龙自己运行时传 status_list；自定义工作流复用 run_selected_plan
        # 时它自己的外层步骤状态不能被内层流水线覆盖。
        status_list = [
            {'index': i, 'label': self._step_label(item['id'], item['params']),
             'status': 'pending', 'error': '', 'detail': '', 'substep': ''}
            for i, item in enumerate(selected, 1)
        ]
        self.info_set('任务流', self.plan_name)
        self.info_set('步骤状态', status_list)
        # 每日执行统计：重置体力探针，旁观记录各子条目；失败静默降级。
        try:
            from src.daily_report import reset_probe
            reset_probe()
        except Exception:
            pass
        from src.schedule_runtime import scheduled_stamina_overrides
        cfg = getattr(self, 'config', None) or {}
        plan_settings = store.settings_for(self.plan_name, fallback=cfg)
        cli_exit = bool(getattr(self, 'exit_after_task', False))
        self.exit_after_task = cli_exit or bool(plan_settings.get(PLAN_EXIT_AFTER_KEY, False))
        if store.settings_path.exists() and cfg.get('Exit After Task'):
            cfg['Exit After Task'] = False
        sched_stamina = scheduled_stamina_overrides()
        prev_overrides = getattr(self, '_stamina_overrides', None)
        self._stamina_overrides = sched_stamina or None
        try:
            if sched_stamina:
                with account_task_config(self, sched_stamina):
                    self.run_selected_plan(self.plan_name, status_list=status_list)
            else:
                self.run_selected_plan(self.plan_name, status_list=status_list)
        finally:
            self._stamina_overrides = prev_overrides

    def _report_identity(self, plan_name):
        """Best-effort (account key, server) for the daily report."""
        account = ''
        server = ''
        try:
            from src.schedule_runtime import scheduled_account, scheduled_server, current_account
            account = current_account() or scheduled_account() or ''
            server = scheduled_server() or ''
        except Exception:
            pass
        if not account:
            try:
                account = RoutinePlanAccountStore(
                    self.executor.config_folder).get(plan_name) or ''
            except Exception:
                pass
        if account and not server:
            try:
                from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore
                for row in MultiAccountConfigStore(self.executor.config_folder).load():
                    if row.get('account_key') == account:
                        server = row.get('server') or ''
                        break
            except Exception:
                pass
        return account, server

    def _record_daily_step(self, entry_id, params, status, only_if_spent=False):
        """Record one routine step with its real stamina spend, never raising."""
        try:
            from src.daily_report import DailyReportStore, take_step_stamina
            used = take_step_stamina()
            if only_if_spent and used <= 0:
                return
            account, server = self._report_identity(self.plan_name)
            DailyReportStore(self.executor.config_folder).record_step(
                entry_id, params, used, account=account, server=server,
                status=status, plan=self.plan_name)
        except Exception:
            pass

    def _step_label(self, entry_id, params):
        entry = ENTRIES_BY_ID.get(entry_id)
        name = self.tr(entry.name) if entry else entry_id
        pairs = describe_params(entry, params) if entry else []
        detail = ' · '.join(str(value) for value in pairs)
        return f'{name}（{detail}）' if detail else name

    def run_selected_plan(self, plan_name, status_list=None):
        """Run one plan on the currently logged-in account, without any account switch.

        Custom task flows log in themselves, then call this entry so the routine
        never re-logs-in or rebinds the plan's account. Keeping the loop here
        also lets the flow reuse the exact same battle/navigation logic.

        ``status_list`` is optional; when provided, each step's running/success/
        failed/skipped state is written back in place for the monitor page.
        """
        plans_store = RoutinePlanStore(self.executor.config_folder)
        plans = plans_store.load()
        items = normalize_items(plans.get(plan_name, plans[DEFAULT_PLAN_NAME]))
        selected = [item for item in items if item['enabled']]
        if not selected:
            self.log_info(self.tr('流水线没有启用的步骤，无需执行。'), notify=True)
            return
        # 同一实例可被自定义工作流多次调用；每次运行同步 plan_name 并重置体力探针与本轮统计，
        # 避免旧 plan_name / 旧 _probe_stamina 污染本次执行报告。
        self.plan_name = plan_name
        self.results = []
        try:
            from src.daily_report import reset_probe
            reset_probe()
        except Exception:
            pass
        if selected[0]['id'] != AK_START:
            self.ensure_main(time_out=180)
        # 直接运行日常一条龙（未指定账号）时，用游戏内特征码反查当前账号，
        # 注入进程级 current_account 供统计/体力账本使用。已由登录流程设置的
        # 账号优先，避免多账号工作流里重复 OCR 或覆盖刚切好的账号。
        try:
            from src.schedule_runtime import current_account, set_current_account
            if not current_account():
                from src.task.account.FeatureCodeStore import resolve_account
                account, code = resolve_account(self, self.executor.config_folder)
                if account:
                    set_current_account(account)
                    self.info_set('当前账号', display_account(account))
                    self.log_info(self.tr('Current account resolved by feature code {code}: {account}').format(
                        code=code, account=display_account(account)))
        except Exception:
            pass
        if hasattr(self, 'capture_profile_if_incomplete'):
            self.capture_profile_if_incomplete()
        # 游戏自然日 04:00 重置、周常（周本/游园）周一 04:00 重置；每步动态重算 game-day 避免跨 04:00 漂移。
        from src.task.routine.StaminaBudget import WeeklyCompletionStore, reset_day
        weekly_store = WeeklyCompletionStore(self.executor.config_folder)
        weekly_entries = {'weekly_boss', 'weekly_garden'}
        plan_settings = plans_store.settings_for(plan_name, fallback=getattr(self, 'config', None))
        effective_stamina = dict(plan_settings)
        overrides = getattr(self, '_stamina_overrides', None) or {}
        if overrides:
            effective_stamina.update(overrides)
        prev_active_stamina = getattr(self, '_active_plan_stamina_config', None)
        self._active_plan_stamina_config = effective_stamina
        game_window_lost = False
        try:
            for index, item in enumerate(selected, 1):
                entry_id = item['id']
                step_start = datetime.now()
                entry = status_list[index - 1] if status_list else None
                step_label = entry['label'] if entry is not None else self._step_label(entry_id, item['params'])
                today = reset_day()
                if not is_scheduled_today(item['params'], today, carry_over=(entry_id in weekly_entries)):
                    self.log_info(self.tr('步骤「{id}」今日非运行日，跳过。').format(id=entry_id))
                    self.results.append((entry_id, 'skipped', ''))
                    if entry is not None:
                        entry['status'] = 'skipped'
                        entry['detail'] = '今日非运行日'
                    continue
                acct_for_week, _ = self._report_identity(self.plan_name)
                if entry_id in weekly_entries and weekly_store.is_done(entry_id, account=acct_for_week):
                    self.log_info(self.tr('步骤「{id}」本周已完成，跳过。').format(id=entry_id))
                    self.results.append((entry_id, 'skipped', ''))
                    if entry is not None:
                        entry['status'] = 'skipped'
                        entry['detail'] = '本周已完成'
                    continue
                if entry_id not in ('ak_start', 'ak_stop') and (
                        game_window_lost or not self._is_game_window_alive()):
                    game_window_lost = True
                    reason = '游戏窗口已关闭或失联，跳过执行'
                    self.results.append((entry_id, 'failed', reason))
                    if entry is not None:
                        entry['status'] = 'failed'
                        entry['error'] = '游戏窗口已关闭或失联'
                        entry['substep'] = ''
                    self._record_daily_step(entry_id, item['params'], 'failed')
                    self.log_warning(self.tr('步骤「{id}」因游戏窗口已关闭或失联跳过。').format(id=entry_id))
                    continue
                self.info_set('当前流水线步骤', entry_id)
                if entry is not None:
                    entry['status'] = 'running'
                    entry['error'] = ''
                    entry['detail'] = ''
                    entry['substep'] = ''
                else:
                    self.set_flow_detail('', substep=f'[{index}/{len(selected)}] {step_label}')
                self.info_set('当前步骤', f'{index}/{len(selected)} · {step_label}')
                try:
                    from src.daily_report import reset_probe
                    reset_probe()
                except Exception:
                    pass
                try:
                    self._run_entry_with_restart_retry(entry_id, item['params'])
                except (TaskDisabledException, AccountBannedException,
                        CloudTimeExhaustedException, CloudAuthRequiredException):
                    self._record_daily_step(entry_id, item['params'], 'partial', only_if_spent=True)
                    if entry is not None:
                        entry['status'] = 'pending'
                        entry['detail'] = ''
                        entry['substep'] = ''
                    raise
                except DomainNotFoundException as error:
                    # 所有地区的同类副本都不可用（多为地图未解锁）：跳过本步，
                    # 继续流水线后续步骤，不计为失败也不中断任务。
                    self.results.append((entry_id, 'skipped', str(error)))
                    if entry is not None:
                        entry['status'] = 'skipped'
                        entry['error'] = str(error)
                        entry['substep'] = ''
                    self._record_daily_step(entry_id, item['params'], 'skipped')
                    self.log_warning(self.tr('步骤「{id}」副本不可用，已跳过：{error}').format(
                        id=entry_id, error=error))
                    continue
                except Exception as error:
                    self.results.append((entry_id, 'failed', str(error)))
                    if entry is not None:
                        entry['status'] = 'failed'
                        entry['error'] = str(error)
                        entry['substep'] = ''
                    self._record_daily_step(entry_id, item['params'], 'failed')
                    self.log_error(self.tr('流水线步骤失败：{id}').format(id=entry_id), error)
                    self.screenshot(f'routine_fail_{entry_id}')
                    if entry_id not in ('ak_start', 'ak_stop') and not self._is_game_window_alive():
                        game_window_lost = True
                        self.log_warning(self.tr('检测到游戏窗口已关闭或失联，跳过返回大世界恢复及后续游戏步骤。'))
                    else:
                        try:
                            self.ensure_main(time_out=180)
                        except TaskDisabledException:
                            raise
                        except Exception as recover_err:
                            self.log_warning(self.tr('Failed to return to main screen after step failure: {error}').format(
                                error=recover_err))
                else:
                    self.results.append((entry_id, 'success', ''))
                    if entry is not None:
                        entry['status'] = 'success'
                        entry['detail'] = ''
                        entry['substep'] = ''
                    if entry_id in weekly_entries:
                        completed = True
                        if entry_id == 'weekly_boss':
                            try:
                                completed = bool(getattr(
                                    self.get_task_by_class(FarmEchoTask),
                                    '_weekly_claims_exhausted', False,
                                ))
                            except Exception:
                                completed = False
                        if completed:
                            try:
                                weekly_store.mark_done(entry_id, account=acct_for_week, now=step_start)
                            except Exception:
                                pass
                    self._record_daily_step(entry_id, item['params'], 'success')
        finally:
            self._active_plan_stamina_config = prev_active_stamina
            if status_list is None:
                self.set_flow_detail(substep='')
        self.info_set('流水线结果', self.results)
        acted = [row for row in self.results if row[1] != 'skipped']
        self.log_info(self.tr('日常流水线完成：{success}/{total}，跳过 {skipped} 项。').format(
            success=sum(status == 'success' for _, status, _ in acted),
            total=len(acted),
            skipped=sum(status == 'skipped' for _, status, _ in self.results)), notify=True)

    def _is_game_window_alive(self):
        """检查游戏窗口是否仍存在且未失联；云游戏模式下改为检查浏览器会话，无上下文时保守返回 True。"""
        dm = getattr(getattr(self, 'executor', None), 'device_manager', None)
        if dm is None:
            try:
                from Mon import og
                dm = getattr(og, 'device_manager', None)
            except Exception:
                dm = None
        cm = getattr(dm, 'capture_method', None) if dm is not None else None
        is_cloud = False
        try:
            if hasattr(self, 'is_browser') and self.is_browser():
                is_cloud = True
        except Exception:
            pass
        if not is_cloud and dm is not None:
            try:
                pref = dm.get_preferred_device() if hasattr(dm, 'get_preferred_device') else None
                if isinstance(pref, dict) and pref.get('device') == 'browser':
                    is_cloud = True
            except Exception:
                pass
        if not is_cloud and cm is not None and getattr(cm, 'page', None) is not None:
            is_cloud = True
        if is_cloud:
            if cm is not None and callable(getattr(cm, 'connected', None)):
                try:
                    return bool(cm.connected())
                except Exception:
                    return False
            return True

        hwnd_obj = getattr(self, 'hwnd', None)
        if hwnd_obj is None:
            hwnd_obj = getattr(dm, 'hwnd_window', None) if dm is not None else None
        if hwnd_obj is None:
            return True
        exists = getattr(hwnd_obj, 'exists', None)
        hwnd_val = getattr(hwnd_obj, 'hwnd', None)
        if exists is False or exists == 0 or (hwnd_val is not None and hwnd_val == 0):
            return False
        return True

    def _run_entry_with_restart_retry(self, entry_id, params):
        """游戏资源校验失败重启并恢复后，重跑一次被打断的流水线步骤。"""
        for attempt in range(2):
            self._resource_verify_recovered = False
            try:
                self._run_entry(entry_id, params)
            except (TaskDisabledException, AccountBannedException,
                    CloudTimeExhaustedException, CloudAuthRequiredException):
                raise
            except Exception:
                if getattr(self, '_resource_verify_recovered', False) and attempt == 0:
                    self.log_warning(self.tr('Step was interrupted by a game repair restart; retrying once'))
                    continue
                raise
            if getattr(self, '_resource_verify_recovered', False) and attempt == 0:
                self.log_warning(self.tr('Step was interrupted by a game repair restart; retrying once'))
                continue
            return

    def _configure_stamina_wait(self, task, max_runs):
        """Tell a domain task whether to wait for stamina recovery when short.

        Returns a restore callback (or previous snapshot) so callers can revert
        temporary routine settings on shared singleton domain tasks in finally.
        """
        cfg = getattr(self, '_active_plan_stamina_config', None) or getattr(self, 'config', None) or {}
        return RoutineTask.apply_stamina_config(task, cfg, max_runs)

    @staticmethod
    def apply_stamina_config(task, cfg, max_runs):
        prev = (
            getattr(task, '_routine_wait_stamina', False),
            getattr(task, '_routine_stamina_gap', 0),
            getattr(task, '_routine_stamina_single_run', False),
            getattr(task, '_routine_use_backup_crystal', False),
            getattr(task, '_routine_backup_crystal_max', 0),
        )
        enabled = bool(cfg.get(WAIT_STAMINA_KEY, False))
        backup_enabled = enabled and bool(cfg.get(USE_BACKUP_CRYSTAL_KEY, False))
        backup_max = max(0, int(cfg.get(BACKUP_CRYSTAL_MAX_KEY, 5) or 0)) if backup_enabled else 0
        task._routine_wait_stamina = enabled
        task._routine_stamina_gap = int(cfg.get(STAMINA_GAP_KEY, 10) or 0)
        task._routine_stamina_single_run = enabled and max_runs <= 0
        task._routine_use_backup_crystal = backup_enabled
        task._routine_backup_crystal_max = backup_max
        return prev

    @staticmethod
    def _restore_stamina_wait(task, prev):
        if prev is None:
            return
        (
            task._routine_wait_stamina,
            task._routine_stamina_gap,
            task._routine_stamina_single_run,
            task._routine_use_backup_crystal,
            task._routine_backup_crystal_max,
        ) = prev

    def _run_entry(self, entry_id, params):
        """Run one pipeline step; suppress standalone-task double counting and nested scheduled relogin."""
        from src.task.CustomFlowTask import _no_scheduled_account
        try:
            from src.daily_report import set_routine_active
            set_routine_active(True)
        except Exception:
            pass
        try:
            with _no_scheduled_account():
                self._run_entry_impl(entry_id, params)
        finally:
            try:
                from src.daily_report import set_routine_active
                set_routine_active(False)
            except Exception:
                pass

    def _ak_control_step(self, entry_id, params):
        """在流水线指定位置显式启动/停止 AK；服务器不匹配或失败都不阻断。"""
        folder = getattr(self.executor, 'config_folder', None)
        server = resolve_server(folder, getattr(self, 'plan_name', ''))
        run_ak_step(entry_id, params, server=server,
                    log_info=self.log_info, log_warning=self.log_warning)

    def _run_entry_impl(self, entry_id, params):
        params = deepcopy(params)
        self.log_info(self.tr('执行流水线步骤：{id} {params}').format(id=entry_id, params=params))
        if entry_id == 'claim_daily':
            daily = self.get_task_by_class(DailyTask)
            daily.claim_daily_with_echo_box_topup(bool(params.get(USE_ECHO_BOX_KEY, False)))
            daily.claim_mail()
        elif entry_id == 'battle_pass':
            self.get_task_by_class(DailyTask).claim_battle_pass()
        elif entry_id == 'weekly_garden':
            self.get_task_by_class(DailyTask).check_weekly_garden(raise_on_error=True)
        elif entry_id == 'redeem_code':
            from src.task.routine.RedeemCodes import (
                REDEEM_CLAIM_MAIL_KEY, REDEEM_CODES_KEY, REDEEM_SKIP_KEY,
            )
            self.get_task_by_class(DailyTask).redeem_codes(
                params.get(REDEEM_CODES_KEY, ''),
                skip_recorded=bool(params.get(REDEEM_SKIP_KEY, True)),
                claim_mail=bool(params.get(REDEEM_CLAIM_MAIL_KEY, True)),
            )
        elif entry_id == 'simulation':
            task = self.get_task_by_class(SimulationTask)
            max_runs = int(params.get('次数', 0) or 0)
            prev_wait = self._configure_stamina_wait(task, max_runs)
            try:
                cfg = catalog.simulation_runtime_config(
                    params.get('地区'),
                    params.get('材料', 'Shell Credit'),
                    auto_latest=bool(params.get(AUTO_LATEST_STEP_KEY, False)),
                )
                with account_task_config(task, cfg):
                    task.farm_simulation(max_runs=max_runs)
            finally:
                self._restore_stamina_wait(task, prev_wait)
        elif entry_id == 'forgery':
            task = self.get_task_by_class(ForgeryTask)
            max_runs = int(params.get('次数', 0) or 0)
            prev_wait = self._configure_stamina_wait(task, max_runs)
            try:
                cfg = catalog.forgery_runtime_config(
                    params.get('地区'),
                    params.get('武器类型'),
                    auto_latest=bool(params.get(AUTO_LATEST_STEP_KEY, False)),
                    serial=params.get(FORGERY_SERIAL_KEY, 1),
                )
                with account_task_config(task, cfg):
                    task.farm_forgery(max_runs=max_runs)
            finally:
                self._restore_stamina_wait(task, prev_wait)
        elif entry_id == 'tacet':
            task = self.get_task_by_class(TacetTask)
            max_runs = int(params.get('次数', 0) or 0)
            prev_wait = self._configure_stamina_wait(task, max_runs)
            try:
                cfg = catalog.tacet_runtime_config(
                    params.get('无音区'),
                    auto_latest=bool(params.get(AUTO_LATEST_STEP_KEY, False)),
                    serial=params.get(TACET_SERIAL_KEY, 1),
                )
                with account_task_config(task, cfg):
                    task.farm_tacet(max_runs=max_runs)
            finally:
                self._restore_stamina_wait(task, prev_wait)
        elif entry_id == 'nightmare_nest':
            task = self.get_task_by_class(NightmareNestTask)
            task_config, mode = nightmare_nest_runtime_config(params)
            with account_task_config(task, task_config):
                if mode == NIGHTMARE_MODE_ALL:
                    task.run()
                else:
                    task.run_capture_mode()
        elif entry_id == 'farm_4c_echo':
            selection = params.get('BOSS', catalog.echo_4c_bosses()[0])
            repeat = int(params.get('次数', 1) or 0)
            cfg = catalog.echo_4c_runtime_config(
                selection, repeat, boss_level=params.get(BOSS_LEVEL_KEY))
            catalog.apply_farm_echo_advanced_config(cfg, params)
            self._farm_echo(cfg)
        elif entry_id == 'boss_challenge':
            boss = params.get('BOSS', catalog.boss_challenges()[0])
            max_runs = int(params.get('次数', 1) or 0)
            task = self.get_task_by_class(FarmEchoTask)
            prev_wait = self._configure_stamina_wait(task, max_runs)
            try:
                cfg = catalog.boss_challenge_runtime_config(
                    boss,
                    boss_level=params.get(BOSS_LEVEL_KEY),
                    serial=params.get(BOSS_SERIAL_KEY, 1),
                    portrait_id=params.get(BOSS_PORTRAIT_KEY, 0),
                )
                catalog.apply_farm_echo_advanced_config(cfg, params)
                with account_task_config(task, cfg):
                    task.farm_and_claim(max_runs=max_runs, weekly=False)
            finally:
                self._restore_stamina_wait(task, prev_wait)
        elif entry_id == 'weekly_boss':
            raw_runs = int(params.get('次数', 3) or 0)
            max_runs = min(3, raw_runs) if raw_runs > 0 else 0
            task = self.get_task_by_class(FarmEchoTask)
            prev_wait = self._configure_stamina_wait(task, max_runs)
            try:
                cfg = catalog.weekly_runtime_config(
                    params.get('周本'),
                    auto_latest=bool(params.get(AUTO_LATEST_STEP_KEY, False)),
                    boss_level=params.get(BOSS_LEVEL_KEY),
                    serial=params.get(WEEKLY_SERIAL_KEY, 1),
                    portrait_id=params.get(WEEKLY_PORTRAIT_KEY, 0),
                )
                catalog.apply_farm_echo_advanced_config(cfg, params)
                with account_task_config(task, cfg):
                    task.farm_and_claim(max_runs=max_runs, weekly=True)
            finally:
                self._restore_stamina_wait(task, prev_wait)
        elif entry_id == 'training_guide':
            guide = self.get_task_by_class(TrainingGuideTask)
            guide_config = {
                GUIDE_ROLE_KEY: params.get('目标角色', ''),
                GUIDE_BUDGET_KEY: int(params.get('体力预算', 240) or 0),
            }
            for domain, key in GUIDE_CATEGORY_KEYS.items():
                default = domain != 'weekly_boss'
                guide_config[key] = bool(params.get(key, default))
            with account_task_config(guide, guide_config):
                guide.run()
        elif entry_id in (AK_START, AK_STOP):
            self._ak_control_step(entry_id, params)
            if entry_id == AK_STOP:
                return
        elif entry_id == 'endgame_tower':
            from src.endgame.accounts import resolve_task_account, use_endgame_account
            task = self.get_task_by_class(TowerTask)
            cfg = {
                TowerTask.CONFIG_RETRY: max(0, int(params.get(TowerTask.CONFIG_RETRY, 1) or 0)),
                TowerTask.CONFIG_REHEARSAL: bool(params.get(TowerTask.CONFIG_REHEARSAL, False)),
                TowerTask.CONFIG_FULL: bool(params.get(TowerTask.CONFIG_FULL, False)),
                TowerTask.CONFIG_ONLY: str(params.get(TowerTask.CONFIG_ONLY, '') or ''),
                TowerTask.CONFIG_SHOTS: bool(params.get(ENDGAME_SHOTS_KEY, False)),
            }
            account = getattr(self, '_active_account_key', None) or resolve_task_account(self)
            with use_endgame_account(task, account), account_task_config(task, cfg):
                task.run()
        elif entry_id == 'endgame_matrix':
            from src.endgame.accounts import resolve_task_account, use_endgame_account
            task = self.get_task_by_class(MatrixTask)
            cfg = {
                MatrixTask.CONFIG_SUB: str(params.get(MatrixTask.CONFIG_SUB, '奇点扩张') or '奇点扩张'),
                MatrixTask.CONFIG_BUFF: max(1, min(4, int(params.get(MatrixTask.CONFIG_BUFF, 1) or 1))),
                MatrixTask.CONFIG_MAX: max(0, int(params.get(MatrixTask.CONFIG_MAX, 0) or 0)),
                MatrixTask.CONFIG_TARGET: max(0, int(params.get(MatrixTask.CONFIG_TARGET, 0) or 0)),
                MatrixTask.CONFIG_RESIST: bool(params.get(MatrixTask.CONFIG_RESIST, True)),
                MatrixTask.CONFIG_REHEARSAL: bool(params.get(MatrixTask.CONFIG_REHEARSAL, False)),
                MatrixTask.CONFIG_LEVEL: max(1, min(120, int(params.get(MatrixTask.CONFIG_LEVEL, 90) or 90))),
                MatrixTask.CONFIG_LOW: str(params.get(MatrixTask.CONFIG_LOW, '用模板角色') or '用模板角色'),
                MatrixTask.CONFIG_TEMPLATES: str(params.get(MatrixTask.CONFIG_TEMPLATES, '') or ''),
                MatrixTask.CONFIG_SHOTS: bool(params.get(ENDGAME_SHOTS_KEY, False)),
            }
            account = getattr(self, '_active_account_key', None) or resolve_task_account(self)
            with use_endgame_account(task, account), account_task_config(task, cfg):
                task.run()
        elif entry_id == 'endgame_wastes':
            from src.endgame.accounts import resolve_task_account, use_endgame_account
            task = self.get_task_by_class(WastesTask)
            cfg = {
                WastesTask.CONFIG_REHEARSAL: bool(params.get(WastesTask.CONFIG_REHEARSAL, False)),
                WastesTask.CONFIG_SKIP_MAXED: bool(params.get(WastesTask.CONFIG_SKIP_MAXED, True)),
                WastesTask.CONFIG_TOKENS: bool(params.get(WastesTask.CONFIG_TOKENS, True)),
                WastesTask.CONFIG_SHOTS: bool(params.get(ENDGAME_SHOTS_KEY, False)),
            }
            account = getattr(self, '_active_account_key', None) or resolve_task_account(self)
            with use_endgame_account(task, account), account_task_config(task, cfg):
                task.run()
        elif entry_id == 'scan_roster':
            from src.endgame.accounts import resolve_task_account, use_endgame_account
            task = self.get_task_by_class(ScanRosterTask)
            cfg = {
                ScanRosterTask.CONFIG_READ_CHAINS: bool(params.get(ScanRosterTask.CONFIG_READ_CHAINS, True)),
                ScanRosterTask.CONFIG_REPLACE_OWNED: bool(params.get(ScanRosterTask.CONFIG_REPLACE_OWNED, True)),
            }
            account = getattr(self, '_active_account_key', None) or resolve_task_account(self)
            with use_endgame_account(task, account), account_task_config(task, cfg):
                task.run()
        elif entry_id == 'merge_echo':
            task = self.get_task_by_class(MergeEchoTask)
            old_notify = getattr(task, 'notify_if_not_enough', True)
            old_allow = getattr(task, '_allow_standard_fusion', True)
            cfg = {MANUAL_STANDARD_FUSION: bool(params.get(MERGE_STANDARD_FUSION_KEY, False))}
            try:
                task.notify_if_not_enough = False
                task._allow_standard_fusion = True
                with account_task_config(task, cfg):
                    task.run()
            finally:
                task.notify_if_not_enough = old_notify
                task._allow_standard_fusion = old_allow
        elif entry_id == 'cultivation':
            task = self.get_task_by_class(CultivationTask)
            prev_wait = self._configure_stamina_wait(task, 0)
            try:
                cfg = {
                    'Ascension Materials': bool(params.get(CULTIVATION_ASCENSION_KEY, True)),
                    'Skill Materials': bool(params.get(CULTIVATION_SKILL_KEY, True)),
                    CultivationTask.TACET_OPTION: bool(params.get(CULTIVATION_TACET_KEY, True)),
                    CultivationTask.NIGHTMARE_OPTION: bool(params.get(CULTIVATION_NIGHTMARE_KEY, True)),
                }
                with account_task_config(task, cfg):
                    task.run()
            finally:
                self._restore_stamina_wait(task, prev_wait)
        elif entry_id == 'main_quest':
            task = self.get_task_by_class(MainQuestTask)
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
                    task.run()
            finally:
                task._abort_on_stuck = old_abort
        else:
            raise ValueError(self.tr('未知流水线步骤：{id}').format(id=entry_id))
        self.ensure_main()

    def _farm_echo(self, config):
        task = self.get_task_by_class(FarmEchoTask)
        self.log_info(self.tr('刷取声骸，配置：{config}').format(config=config))
        with account_task_config(task, config):
            task.run()
