import logging
import time

from Mon import BrowserInteraction, PostMessageInteraction
from src.task.MouseResetTask import MouseResetTask

logger = logging.getLogger(__name__)
FRONT_WAIT = 2.0  # 切前台以后最多等几秒看切过去没有


class WWOneTimeTask:
    # 开跑时把鸣潮切到前台: 深塔、矩阵、海墟切; 刷4C/日常不切(后台输入, 很多人挂在后面刷)
    game_to_front = False

    def run(self):
        # Reset interrupted rotations on the executor before startup can sleep.
        if hasattr(self, 'reset_combat_state'):
            self.reset_combat_state('onetime task start')
        if hasattr(self, 'set_check_monthly_card') and not getattr(self, 'next_monthly_card_start', 0):
            try:
                self.set_check_monthly_card()
            except Exception:
                pass
        mouse_reset_task = self.executor.get_task_by_class(MouseResetTask)
        mouse_reset_task.run()
        interaction = getattr(self.executor, 'interaction', None)
        if isinstance(interaction, PostMessageInteraction):
            interaction.activate()
        if self.game_to_front:
            self.bring_game_to_front()
        # 若此时游戏窗口尚未附着（工作流自启动阶段或 Pynput/PyDirect 非前台），
        # 使用不受前台/截图阻塞的墙钟等待，避免死锁。
        should_cap = getattr(interaction, 'should_capture', None) if interaction is not None else None
        capture_unavailable = (
            (type(self).__name__ == 'CustomFlowTask' and interaction is None)
            or (interaction is not None and callable(should_cap) and should_cap() is False)
        )
        if capture_unavailable and hasattr(self, 'sleep_unattended'):
            self.sleep_unattended(0.2)
        else:
            self.sleep(0.5)
        self._apply_scheduled_account()

    def bring_game_to_front(self):
        """开跑时把鸣潮切到前台: 后台输入能编队、点按钮, 但按住左键跨切人的队在后台可能断轴。"""
        is_browser = getattr(self, 'is_browser', None)
        if callable(is_browser) and is_browser():
            return True
        window = getattr(self, 'hwnd', None)
        if window is None or not hasattr(window, 'is_foreground') or not hasattr(window, 'bring_to_front'):
            return True
        if window.is_foreground():
            return True
        window.bring_to_front()
        interaction = getattr(getattr(self, 'executor', None), 'interaction', None)
        should_cap = getattr(interaction, 'should_capture', None) if interaction is not None else None
        use_wall_sleep = callable(should_cap) and should_cap() is False
        deadline = time.time() + FRONT_WAIT
        while not window.is_foreground():
            if time.time() >= deadline:
                if hasattr(self, 'log_info'):
                    self.log_info('鸣潮没切到前台(Windows 没让切), 请点一下游戏窗口: 在后台打, 按住左键切人的队可能断轴')
                return False
            if use_wall_sleep:
                time.sleep(0.1)
            else:
                self.sleep(0.1)
        logger.info('game window brought to front')
        return True

    def _apply_scheduled_account(self):
        """Log into the account chosen in the scheduled task, for any task.

        RoutineTask already handles its own account switching and multi-account
        tasks switch accounts per entry; skip those to avoid logging in twice.
        Manual runs carry no --schedule-account and are left untouched.
        """
        from src.schedule_runtime import scheduled_account, current_account
        account_key = scheduled_account()
        if not account_key or type(self).__name__ in (
            'RoutineTask', 'MultiAccountConfigTask', 'CustomFlowTask', 'MultiAccountDailyTask'
        ):
            return
        # 若当前进程已经登录目标账号（如父任务或前序步骤已切号），避免在嵌套子任务中重复登出重登。
        if current_account() == account_key:
            return
        from src.task.CustomFlowTask import CustomFlowTask
        from src.task.RoutineTask import RoutineTask
        from src.task.account.MultiAccountConfigStore import display_account
        from Mon.task.exceptions import TaskDisabledException
        masked = display_account(account_key)
        # 优先使用已注册的真实 CustomFlowTask（支持状态感知：已在登录页/标题页/已在世界目标号），
        # 找不到时回退到 RoutineTask。
        raw_flow = self.executor.get_task_by_class(CustomFlowTask) if getattr(self, 'executor', None) else None
        flow_owner = raw_flow if isinstance(raw_flow, CustomFlowTask) else None
        routine_owner = self.executor.get_task_by_class(RoutineTask) if getattr(self, 'executor', None) else None
        login_owner = flow_owner or routine_owner
        if login_owner is None:
            raise RuntimeError(
                f'scheduled account login failed for {masked}; RoutineTask is not registered')
        last_error = None
        for attempt in range(2):
            try:
                if flow_owner is not None and hasattr(flow_owner, '_login_step'):
                    flow_owner._login_step(account_key, from_game=False)
                else:
                    # 回退路径：明确检测到已在登录页时不盲调 _switch_to_login()
                    combo = login_owner._login_combo() if hasattr(login_owner, '_login_combo') else None
                    at_screen = login_owner._at_login_screen() if hasattr(login_owner, '_at_login_screen') else None
                    at_login = (isinstance(combo, int) and combo > 0) or (
                        at_screen is not None and isinstance(getattr(at_screen, 'name', None), str)
                    )
                    if not at_login:
                        login_owner._switch_to_login()
                    login_owner._login_target_account(account_key)
                return
            except TaskDisabledException:
                raise  # 用户主动停止，不重试
            except Exception as error:
                last_error = error
                logger.warning('scheduled account login failed for %s (attempt %d/2): %s',
                               masked, attempt + 1, error)
        raise RuntimeError(
            f'scheduled account login failed for {masked}; aborting to avoid '
            f'running on the wrong account: {last_error}') from last_error
