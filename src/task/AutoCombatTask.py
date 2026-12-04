import time

from Mon import TriggerTask, Logger, TaskDisabledException
from src.char.CharFactory import char_names
from src.scene.WWScene import WWScene
from src.task.BaseCombatTask import BaseCombatTask, NotInCombatException, CharDeadException
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)


class AutoCombatTask(BaseCombatTask, TriggerTask):
    owns_switch_healer_config = True
    _reset_combat_on_run = False
    # 角色长时间留在场却没有任何切换/解放动画时，视为轮换卡住。
    # 阈值放保守些，避免打断主 C 的正常站场输出。
    ROTATION_STALL_SECONDS = 15.0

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

    def disable(self):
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

    def _recover_stalled_rotation(self, current):
        """轮换长时间没有进展时强制切人，并留下可复盘的截图/日志。"""
        try:
            con = current.get_current_con()
        except Exception:
            con = None
        logger.warning(
            'auto combat rotation stalled: char=%s con=%s in_team=%s; forcing switch' % (
                current, con, self.in_team()))
        try:
            shot = self._diag_screenshot('auto_combat_stalled_rotation')
            if shot:
                logger.info('auto combat stall screenshot: %s' % shot)
        except Exception:
            pass
        try:
            self.switch_next_char(current)
            logger.info('auto combat stall recovered by switching away from %s' % current)
        except NotInCombatException:
            raise
        except Exception as error:
            # 兜底恢复本身失败也不能把用户开关关掉，下一轮继续正常尝试。
            logger.warning('auto combat stall recovery failed: %s: %r' % (
                type(error).__name__, error))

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
        rotation_stall_start = combat_start
        switched_to_healer = False
        while self.in_combat():
            ret = True
            try:
                if not switched_to_healer:
                    self.switch_healer()
                    switched_to_healer = True
                current = self.get_current_char()
                current.perform()
                now = time.time()
                # 成功换人、或仍在解放动画里，都算轮换有进展；否则超过阈值强制切人。
                # 测试/异常路径里 CombatCheck 的 _in_liberation 可能尚未初始化；
                # 直接读属性而不是 property，避免诊断逻辑自己抛 AttributeError。
                in_liberation = bool(getattr(self, '_in_liberation', False))
                still_current = bool(getattr(current, 'is_current_char', True))
                if in_liberation or not still_current:
                    rotation_stall_start = now
                elif now - rotation_stall_start > self.ROTATION_STALL_SECONDS:
                    self._recover_stalled_rotation(current)
                    rotation_stall_start = time.time()
            except CharDeadException:
                self.log_error(self.tr('Characters dead'), notify=True)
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
