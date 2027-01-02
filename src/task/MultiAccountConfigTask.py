import re

import win32api

from Mon import PostMessageInteraction
from Mon.task.exceptions import TaskDisabledException, WaitFailedException

from src.task.BaseWWTask import LOGIN_TEXTS, AccountBannedException
from src.task.DailyTask import DailyTask
from src.task.MouseResetTask import MouseResetTask
from src.task.MultiAccountDailyTask import (
    MultiAccountDailyTask, combo_items, combo_selected_item, select_combo_item,
)
from src.task.WWOneTimeTask import WWOneTimeTask
from src.task.account.MultiAccountConfigStore import (
    MultiAccountConfigStore, account_key_from_ocr, display_account,
    resolve_task, validate_accounts,
)
from src.task.account.RuntimeTaskConfig import account_task_config, isolated_task_configs
from src.task.task_icons import task_icon


class MultiAccountConfigTask(MultiAccountDailyTask):
    """Read account data from local configs/MultiAccountConfig.json only.

    Account identifiers and per-account task settings must not be embedded here.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = 'Multi Account Config Task'
        self.group_name = 'Multi-account'
        self.group_icon = task_icon('multi-account')
        self.description = 'Log in to accounts in card order and run tasks with independent configurations'
        self.default_config = {}
        self.config_description = {}
        self.config_type = {}
        self.visible = False

    def _check_stopped(self):
        """Abort immediately once the user stops the top-level multi-account task.

        This runner is a hidden child task (``visible=False``) launched via
        ``run_task_by_class()``. The framework only enables the top-level task,
        so this child's own ``enabled`` stays False for its whole life and must
        never be used as the stop signal. Check the task the user actually
        starts/stops (``executor.current_task``) instead, otherwise the first
        click of every run is mistaken for a user stop.
        """
        executor = getattr(self, 'executor', None)
        if executor is None:
            return
        current = getattr(executor, 'current_task', None)
        if current is not None and getattr(current, 'enabled', True) is False:
            raise TaskDisabledException('multi-account task stopped')

    def click(self, x=-1, y=-1, *args, **kwargs):
        # Stop before issuing any game input: account switching is all clicks.
        self._check_stopped()
        # Box and relative clicks are resolved by the framework and re-enter
        # this method with capture-pixel coordinates. Keep both coordinates
        # identical so the native login dialog receives a real hover before
        # its background button messages (WM_MOUSEMOVE alone is insufficient).
        if (getattr(self, '_login_cursor_active', False)
                and isinstance(x, (int, float)) and isinstance(y, (int, float))
                and x >= 1 and y >= 1
                and isinstance(self.executor.interaction, PostMessageInteraction)):
            position = self.executor.interaction.capture.get_abs_cords(x, y)
            win32api.SetCursorPos((int(position[0]), int(position[1])))
            self.sleep(0.2)
        return super().click(x, y, *args, **kwargs)

    def run(self):
        store = MultiAccountConfigStore(self.executor.config_folder)
        accounts = store.load()
        validate_accounts(accounts, self.executor)
        if not accounts:
            raise ValueError(self.tr('Add accounts and save the configuration first.'))
        # Resolve the entire plan before sending any game input.
        plan = [(account, resolve_task(self.executor, account['task'])) for account in accounts
                if account.get('enabled', True)]
        self.info_set('全部配置账号', [display_account(a['account_key']) for a in accounts])
        if not plan:
            self.info_set('状态', '没有启用的账号')
            return

        def record_result(account, status, message=''):
            try:
                store.record_result(account, status, message)
            except (OSError, ValueError) as error:
                self.log_warning(self.tr('Failed to save account run history: {error}').format(error=error))
        from config import set_server_override
        from src.schedule_runtime import set_current_account
        from src.task.CustomFlowTask import _no_scheduled_account

        completed = []
        failed = []
        initialized = False
        last_server = None
        self.info_set('状态', '执行中')
        self.info_set('已完成', completed.copy())
        self.info_set('失败账号', failed)
        try:
            # Reset for every account, including configs of indirectly called tasks.
            for index, (account, task) in enumerate(plan):
                try:
                    self._target_account_key = account['account_key']
                    # Per-account client server: make this account's exe path
                    # override the global Game Server while its task runs.
                    target_server = account.get('server')
                    set_server_override(target_server)
                    with _no_scheduled_account(), isolated_task_configs(self.executor.get_all_tasks()):
                        if not initialized:
                            WWOneTimeTask.run(self)
                            initialized = True
                            # 若当前客户端服务器与首个账号不一致，自动切服；随后回到登录页进入目标账号。
                            if target_server:
                                self._ensure_server_client_if_needed(target_server)
                                last_server = target_server
                            self.logged_in = False
                            self.ensure_main(time_out=100)
                            self._switch_to_login()
                        elif target_server and target_server != last_server:
                            self._ensure_server_client_if_needed(target_server)
                            last_server = target_server
                        self.info_set('当前账号', display_account(account['account_key']))
                        self.info_set('执行任务', self.tr(task.name) if task else '无')
                        self._login_target_account(account['account_key'])
                        set_current_account(account['account_key'])
                        if task is not None and not isinstance(task, DailyTask):
                            # The Daily Task does this itself; other tasks skip it, so do it once here.
                            self.redeem_codes_once(claim_mail=True)
                        if task is None:
                            self.log_info(self.tr('Login successful; task is set to None, skipping.'))
                        else:
                            with account_task_config(task, account['config']):
                                self.run_task_by_class(type(task))
                        self.ensure_main(time_out=100)
                        self._switch_to_login()
                except TaskDisabledException:
                    # 用户主动停止：记录后仍中断，尊重停止操作。
                    record_result(account, 'cancelled', '任务已停止')
                    raise
                except AccountBannedException as error:
                    # 账号封禁：记录封禁状态与预计解封时间，跳过当前账号并继续队列。
                    record_result(account, 'banned', str(error))
                    if hasattr(self, 'record_account_ban'):
                        self.record_account_ban(
                            {
                                'banned_at': error.banned_at,
                                'unban_at': error.unban_at,
                                'remaining_text': error.remaining_text,
                                'reason': '账号封禁',
                            },
                            account_key=account['account_key'],
                            server=target_server or '',
                        )
                    self.log_warning(f"账号 {display_account(account['account_key'])} 已被封禁，跳过继续下一个：{error}")
                    failed.append(display_account(account['account_key']))
                    self.info_set('失败账号', failed.copy())
                    try:
                        if self.hwnd and not self.hwnd.exists:
                            self.start_device()
                            self._wait_for_login_screen()
                        else:
                            combo = self._login_combo() if hasattr(self, '_login_combo') else None
                            if not (isinstance(combo, int) and combo > 0):
                                self._wait_for_login_screen()
                    except Exception as cleanup_error:
                        self.log_warning(self.tr('Failed to return to login screen after account failure: {error}').format(error=cleanup_error))
                    continue
                except Exception as error:
                    # 单个账号失败不应中断整个队列：记录失败结果，尽力回到
                    # 登录页后继续下一个账号。后续账号有独立的 config/server
                    # 隔离，不受失败账号影响。
                    record_result(account, 'failed', str(error))
                    self.log_error(self.tr('Account {account} failed: {error}; continuing with the next account.').format(
                        account=display_account(account['account_key']), error=error))
                    failed.append(display_account(account['account_key']))
                    self.info_set('失败账号', failed.copy())
                    try:
                        already_login = False
                        try:
                            combo = self._login_combo() if hasattr(self, '_login_combo') else None
                            already_login = isinstance(combo, int) and combo > 0
                        except Exception:
                            already_login = False
                        if not already_login:
                            self.logged_in = False
                            self.ensure_main(time_out=100)
                            self._switch_to_login()
                    except Exception as cleanup_error:
                        self.log_warning(self.tr('Failed to return to login screen after account failure: {error}').format(error=cleanup_error))
                    continue
                record_result(account, 'success')
                completed.append(display_account(account['account_key']))
                self.info_set('已完成', completed.copy())
            self.info_set('状态', '全部完成' if not failed else
                          self.tr('完成（{ok} 成功 / {bad} 失败）').format(ok=len(completed), bad=len(failed)))
        except TaskDisabledException:
            self.info_set('状态', '已停止')
            raise
        except Exception as error:
            self.info_set('状态', '执行失败')
            self.info_set('Error', str(error))
            raise
        finally:
            # Never leak a per-account override or account identity into later manual launches.
            set_current_account(None)
            set_server_override(None)

    def _ensure_server_client_if_needed(self, server):
        """当多账号队列跨国服/国际服切换时，关闭异服客户端、按需开启 AK 并拉起目标客户端。"""
        from config import configured_client_path
        from Mon import og
        from src.device_selection_patch import _client_dir_matches_target

        target_path = configured_client_path(server)
        device_manager = getattr(og, 'device_manager', None)
        if not target_path or device_manager is None:
            return
        hwnd_window = getattr(device_manager, 'hwnd_window', None)
        running_alive = bool(
            hwnd_window
            and getattr(hwnd_window, 'exists', False)
            and (getattr(hwnd_window, 'hwnd', 0) or 0) > 0
        )
        running_path = getattr(hwnd_window, 'exe_full_path', None) if running_alive else None
        if running_path and _client_dir_matches_target(running_path, target_path):
            return
        try:
            from src.ak_accel_patch import ensure_accelerated_for_server
            ensure_accelerated_for_server(server, task=self)
        except Exception:
            pass
        self._graceful_stop_client()
        getattr(self, 'sleep_unattended', self.sleep)(3)
        device_manager.do_refresh(True)
        started = self.start_device()
        if started is False:
            raise RuntimeError(self.tr('Failed to start the {server} client').format(server=server))

    def _find_target_account(self, account_key):
        matches = [box for box in self.ocr()
                   if account_key_from_ocr(box.name) == account_key]
        if matches:
            # The dropdown can repeat the currently displayed account above the
            # selectable row. Prefer the lowest matching OCR box, regardless of OCR order.
            self.click(max(matches, key=lambda box: box.y + box.height / 2), after_sleep=2)
            return True
        return False

    def do_find_account_drop_down(self, texts=None):
        if texts is None:
            texts = self.ocr()
        target = getattr(self, '_target_account_key', None)
        # Masking stars are inside account IDs. On the title screen the build string ends with a star.
        accounts = [box for box in texts if re.search(r'\w\*+\w', box.name) or '@' in box.name
                    or (target and account_key_from_ocr(box.name) == target)]
        if len(accounts) == 1 and self.find_boxes(texts, LOGIN_TEXTS):
            return accounts[0]
        return None

    def _wait_for_login_screen(self):
        opened_panel = False

        def login_screen_ready():
            nonlocal opened_panel
            if combo := self._login_combo():
                return combo
            texts = self.ocr()
            if account := self.do_find_account_drop_down(texts):
                return account
            if not opened_panel:
                # The title screen uses a side button to open the centered account panel.
                panel = self.box_of_screen(0.3, 0.25, 0.7, 0.8)
                if not self.find_boxes(texts, [*LOGIN_TEXTS, 'KURO GAMES'], boundary=panel):
                    sidebar = self.box_of_screen(0.88, 0.30, 1.0, 0.60)
                    if login := self.find_boxes(texts, LOGIN_TEXTS, boundary=sidebar):
                        opened_panel = True
                        self.click(login[0], after_sleep=1)
            return None

        self.wait_until(login_screen_ready, time_out=60, settle_time=2, raise_if_not_found=True)

    def _detect_current_account_from_login(self):
        if not getattr(self, '_ocr_account_selection', False):
            if combo := self._login_combo():
                return combo_selected_item(combo)
        box = self.do_find_account_drop_down()
        return box.name if box else None

    def _select_target_account(self, account_key):
        self._target_account_key = account_key
        self.sleep(1)
        try:
            if combo := self._login_combo():
                matches = [index for index, text in enumerate(combo_items(combo))
                           if account_key_from_ocr(text) == account_key]
                if not matches:
                    raise WaitFailedException(self.tr('Account {account} not found in the login list').format(account=display_account(account_key)))
                # Consistent with OCR: prefer the lower entry for duplicate labels.
                if not select_combo_item(combo, matches[-1]):
                    raise WaitFailedException(self.tr('ComboBox account selection had no effect.'))
                self.sleep(1)
                if account_key_from_ocr(combo_selected_item(combo)) != account_key:
                    raise WaitFailedException(self.tr('Current ComboBox account does not match the target.'))
                return
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_warning(self.tr('ComboBox account switch failed; falling back to OCR: {error_type}').format(error_type=type(error).__name__))
        previous_ocr_mode = getattr(self, '_ocr_account_selection', False)
        try:
            self._ocr_account_selection = True
            for attempt in range(5):
                self.sleep(1)
                self.click(self.find_account_drop_down(), after_sleep=2)
                if self.do_find_account_drop_down():
                    continue
                if not self.wait_until(lambda: self._find_target_account(account_key),
                                       time_out=10, raise_if_not_found=False):
                    raise WaitFailedException(self.tr('Account {account} not found in the login list').format(account=display_account(account_key)))
                self.sleep(1)
                current = self._detect_current_account_from_login()
                if account_key_from_ocr(current) == account_key:
                    break
                self.log_info(self.tr('Account confirmation mismatch; retrying {attempt}/5').format(attempt=attempt + 1))
            else:
                raise WaitFailedException(self.tr('Cannot confirm target account {account}; stopping login.').format(account=display_account(account_key)))
        finally:
            self._ocr_account_selection = previous_ocr_mode


    def _login_target_account(self, account_key):
        mouse_reset = self.executor.get_task_by_class(MouseResetTask)
        was_enabled = mouse_reset.enabled if mouse_reset else False
        try:
            if was_enabled:
                mouse_reset.disable()
            MultiAccountConfigTask._select_target_account(self, account_key)
            previous_cursor_mode = getattr(self, '_login_cursor_active', False)
            try:
                self._login_cursor_active = True
                self.sleep(4)
                login = self.find_boxes(self.ocr(), boundary=self.box_of_screen(0.3, 0.3, 0.7, 0.8),
                                        match=LOGIN_TEXTS)
                if login:
                    self.click(login, after_sleep=3)
                else:
                    self.click_relative(0.5, 0.568, hcenter=True, vcenter=True, after_sleep=3)
                self.logged_in = False
                # 登录后进入大世界偶发超时（动画/加载慢）：重试一次，仍失败
                # 才让该账号标记为 failed，由队列隔离继续下一个账号。
                try:
                    self.ensure_main(time_out=180)
                except (TaskDisabledException, AccountBannedException):
                    raise  # 用户主动停止或账号封禁，不重试
                except Exception as first_error:
                    self.log_warning(self.tr('Login did not reach the game world ({error}); retrying once.').format(error=first_error))
                    self.ensure_main(time_out=180)
                try:
                    from src.task.account.AccountProfileStore import AccountProfileStore
                    cfg_folder = getattr(getattr(self, 'executor', None), 'config_folder', '')
                    if cfg_folder:
                        AccountProfileStore(cfg_folder).clear_ban(account_key)
                except Exception:
                    pass
                self.log_info(self.tr('{account} logged in successfully').format(account=display_account(account_key)))
            finally:
                self._login_cursor_active = previous_cursor_mode
        finally:
            if was_enabled:
                mouse_reset.enable()
