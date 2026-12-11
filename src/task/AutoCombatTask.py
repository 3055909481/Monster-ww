import threading
import time

from Mon import TriggerTask, Logger, TaskDisabledException
from src.char.CharFactory import char_names
from src.scene.WWScene import WWScene
from src.task.BaseCombatTask import (
    BaseCombatTask, NotInCombatException, CharDeadException, StuckCharTurnException,
    TeamChangedException,
)
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)


class AutoCombatTask(BaseCombatTask, TriggerTask):
    owns_switch_healer_config = True
    auto_refresh_team = True
    _reset_combat_on_run = False
    # 长时间没有任何切人/解放进展时，只做任务级软复位，不注入战斗操作。
    # 阈值放保守些，避免打断主 C 的正常站场输出。
    NO_PROGRESS_SECONDS = 20.0
    MAX_NO_PROGRESS_STALLS = 3

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.default_config = {'_enabled': True}
        self.trigger_interval = 0.1
        self.name = "⚔️ Auto Combat"
        self.icon = task_icon('combat')
        self.description = "Enable auto combat in Abyss, Game World etc"
        self.last_is_click = False
        self.default_config.update({
            'Auto Target': True,
            'Use Liberation': True,
            'Check Levitator': True,
            'Switch to Healer before and after Combat': True,
        })
        self.config_description = {
            'Auto Target': 'Turn off to enable auto combat only when manually target enemy using middle click',
            'Use Liberation': 'Do not use Liberation in Open World to Save Time',
            'Check Levitator': 'Toggle the levitator and verify if the character is floating',
            'Switch to Healer before and after Combat': 'Better Chance to Keep Character Alive',
        }
        self.op_index = 0
        self.char_features_warmed_up = False
        self._no_progress_stalls = 0

    def disable(self):
        # 框架 TaskExecutor 在执行 task.run() 之前调用 _prepare_task_for_run / next_frame
        # 时若抛出 CaptureException 等异常，会在 TaskExecutor 线程直接调用 task.disable()，
        # 进而把 TriggerTask.config['_enabled'] 写盘为 False。AutoCombatTask 自身从不在
        # 执行线程里关闭自己；所有合法关闭（UI 开关、监控页停止、重载）都在主线程。
        is_exec_fn = getattr(getattr(self, 'executor', None), 'is_executor_thread', None)
        on_executor_thread = (
            (callable(is_exec_fn) and is_exec_fn() is True)
            or threading.current_thread().name == 'TaskExecutor'
        )
        if on_executor_thread:
            import traceback
            logger.warning(
                'AutoCombat disable ignored on TaskExecutor thread (preserving _enabled):\n'
                + ''.join(traceback.format_stack(limit=8))
            )
            self._reset_combat_on_run = True
            return
        # Diagnostic: log who turned this trigger off. The switch can go grey
        # without any UI click; a stack trace on the next occurrence pinpoints
        # the caller (UI switch / stop-all / config reload / internal reset).
        if getattr(self, '_enabled', False):
            import traceback
            logger.info('AutoCombat disabled from:\n' + ''.join(traceback.format_stack(limit=8)))
        # The UI thread only invalidates state; the executor performs the reset.
        self._reset_combat_on_run = True
        super().disable()

    def reset_auto_combat(self, reason):
        self._reset_combat_on_run = False
        self.reset_to_false(reason)
        self.chars = [None, None, None]
        self.freeze_durations = []

    def warm_up_char_features(self):
        if self.char_features_warmed_up:
            return
        try:
            for char_name in char_names:
                self.get_feature_by_name(char_name)
        except Exception as e:
            logger.warning(f'warm_up_char_features failed: {e}')
            return
        self.char_features_warmed_up = True
        logger.info(f'warm_up_char_features loaded {len(char_names)} character templates')

    def run(self):
        if self._reset_combat_on_run:
            self.reset_auto_combat('auto combat restarted')
        try:
            return self.run_auto_combat()
        except TaskDisabledException:
            self.reset_auto_combat('auto combat disabled')
            raise
        except Exception as error:
            # 执行器对触发任务的任何异常都会调用 disable()，而 TriggerTask.disable
            # 会把 config['_enabled'] 写盘为 False —— 用户没点开关，自动战斗却"自己关了"。
            # 截图/捕获中断、OCR 或点击偶发异常都不该永久改掉用户设置：
            # 记录日志、复位本轮战斗状态后返回，下一轮仍按原开关继续。
            import traceback
            logger.error('auto combat run failed: %s: %r' % (
                type(error).__name__, error))
            logger.debug('auto combat error traceback:\n' + traceback.format_exc(limit=8))
            self.reset_auto_combat('auto combat error')
            return False

    def _release_stuck_inputs(self):
        """释放可能残留的按键/鼠标：不发送任何新的战斗输入。"""
        release = getattr(self, 'release_held_inputs', None)
        if callable(release):
            try:
                release()
            except Exception as error:
                logger.warning('release_held_inputs failed: %s: %r' % (
                    type(error).__name__, error))
        try:
            from src import runtime_diagnostics_patch
            runtime_diagnostics_patch.release_all_inputs()
        except Exception:
            pass

    def _soft_reset_on_no_progress(self, current):
        """轮换长时间无进展时软复位任务，绝不替脚本改战斗轴。"""
        try:
            con = current.get_current_con()
        except Exception:
            con = None
        logger.warning(
            'auto combat no progress: char=%s con=%s in_team=%s; soft reset' % (
                current, con, self.in_team()))
        try:
            shot = self._diag_screenshot('auto_combat_no_progress')
            if shot:
                logger.info('auto combat no progress screenshot: %s' % shot)
        except Exception:
            pass
        self._release_stuck_inputs()
        self._no_progress_stalls = getattr(self, '_no_progress_stalls', 0) + 1
        if self._no_progress_stalls >= self.MAX_NO_PROGRESS_STALLS:
            logger.error('auto combat made no progress %d times in a row; '
                         'check capture/focus or game state' % self._no_progress_stalls)
            self._no_progress_stalls = 0
        self.reset_auto_combat('auto combat made no progress')

    def run_auto_combat(self):
        self.warm_up_char_features()
        ret = False
        if not self.scene.in_team(self.in_team_and_world):
            self.reset_auto_combat('not in team and world')
            return ret
        self.use_liberation = self.config.get('Use Liberation')
        if not self.use_liberation and not self.in_world():  # 仅大世界生效
            self.use_liberation = True
        combat_start = time.time()
        last_progress = combat_start
        switched_to_healer = False
        while self.in_combat():
            ret = True
            try:
                self.check_team_changed()
                if not switched_to_healer:
                    self.switch_healer()
                    switched_to_healer = True
                current = self.get_current_char()
                if current is None:
                    logger.warning('auto_combat_task current_char is None, resetting combat state')
                    BaseCombatTask.combat_end(self)
                    self.reset_auto_combat('current char none')
                    return ret
                before_skills = (
                    getattr(current, 'last_liberation', 0),
                    getattr(current, 'last_res', 0),
                    getattr(current, 'last_echo', 0),
                )
                current.perform()
                now = time.time()
                after_skills = (
                    getattr(current, 'last_liberation', 0),
                    getattr(current, 'last_res', 0),
                    getattr(current, 'last_echo', 0),
                )
                # 观测到「换人成功 / 仍在解放动画 / 释放了技能或声骸」均视为有效进展，
                # 避免长轴驻场主 C 正常输出 >20s 时被误判卡死触发软复位。
                in_liberation = bool(getattr(self, '_in_liberation', False))
                still_current = bool(getattr(current, 'is_current_char', True))
                skill_progressed = after_skills != before_skills
                if in_liberation or not still_current or skill_progressed:
                    last_progress = now
                    self._no_progress_stalls = 0
                elif now - last_progress > self.NO_PROGRESS_SECONDS:
                    self._soft_reset_on_no_progress(current)
                    # 软复位已清理战斗状态；不要再走 combat_end/切治疗，
                    # 那会变成一次额外的战斗操作。
                    ret = False
                    break
            except StuckCharTurnException as e:
                logger.warning(f'auto_combat aborting stuck char turn: {e}')
                current = self.get_current_char(raise_exception=False)
                if current is not None:
                    current.switch_next_char()
            except TeamChangedException as e:
                logger.info(f'auto_combat_task_team_changed {int(time.time() - combat_start)} {e}')
                BaseCombatTask.combat_end(self)
                self.reset_auto_combat('team changed')
                return ret
            except CharDeadException:
                self.log_error(self.tr('Characters dead'), notify=True)
                ret = False
                break
            except NotInCombatException as e:
                logger.info(f'auto_combat_task_out_of_combat {int(time.time() - combat_start)} {e}')
                break
        if ret:
            self.combat_end()
            self.switch_healer()
        return ret

    def realm_perform(self):
        if not self.last_is_click:
            if self.op_index % 10 == 0:
                self.send_key_and_wait_animation('4', self.in_illusive_realm, enter_animation_wait=0.2)
            else:
                self.click()
        else:
            if self.available('liberation'):
                self.send_key_and_wait_animation(self.get_liberation_key(), self.in_illusive_realm)
            elif self.available('echo'):
                self.send_key(self.get_echo_key())
            elif self.available('resonance'):
                self.send_key(self.get_resonance_key())
            elif self.is_con_full() and self.in_team()[0]:
                self.send_key_and_wait_animation('2', self.in_illusive_realm)
        self.last_is_click = not self.last_is_click
        self.op_index += 1
        self.sleep(0.02)


from Mon import run_task
from config import config

if __name__ == "__main__":
    run_task(config, task=AutoCombatTask, debug=True)
