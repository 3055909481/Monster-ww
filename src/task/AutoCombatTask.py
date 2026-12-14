import threading
import time

from Mon import TriggerTask, Logger, TaskDisabledException
from src.Labels import Labels
from src.char.CharFactory import char_names
from src.combat.AxisWatch import stop_watches
from src.combat.FKeyStart import F_EXTRA_LIFETIME, f_key_watcher, float_config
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
    _f_prompt_box = None
    _f_prompt_read_at = 0.0
    _f_prompt_is_absorb = False
    _absorb_prompt_at = -1.0
    ABSORB_PROMPT_WINDOW = 1.0
    F_PROMPT_REREAD_INTERVAL = 0.5
    F_START_KEY = '按 F 开始战斗'
    F_DELAY_KEY = 'F 之后等待(秒)'
    F_GRACE_KEY = '没锁到目标最多撑(秒)'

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
            self.F_START_KEY: False,
            self.F_DELAY_KEY: 0.0,
            self.F_GRACE_KEY: 10.0,
        })
        self.config_description = {
            'Auto Target': 'Turn off to enable auto combat only when manually target enemy using middle click',
            'Use Liberation': 'Do not use Liberation in Open World to Save Time',
            'Check Levitator': 'Toggle the levitator and verify if the character is floating',
            'Switch to Healer before and after Combat': 'Better Chance to Keep Character Alive',
            self.F_START_KEY: ('仅在自动打本（深塔/矩阵/海墟）进场开战前按需开启；开战后立即停止。'
                               '日常与大世界期间默认关闭且不驻留轮询线程'),
            self.F_DELAY_KEY: '按下 F 到开始战斗之间等待的秒数, 用来对齐刷怪。0 = 按下就开始',
            self.F_GRACE_KEY: ('开打后怪还没出来时, 这段时间里不判脱战、不停下找怪, 宏照常出招; '
                               '超过就回到原规则(找 3 秒怪, 找不到算脱战)。0 = 一直撑到锁到目标'),
        }
        self.op_index = 0
        self.char_features_warmed_up = False
        self._no_progress_stalls = 0
        self._f_consumed = -1.0

    # ---- 按 F 开始战斗 (见 src/combat/FKeyStart.py) ----

    @property
    def f_start_enabled(self):
        return bool(self.config.get(self.F_START_KEY, True))

    @property
    def f_start_delay(self):
        return float_config(self.config, self.F_DELAY_KEY, 10.0)

    @property
    def f_grace_limit(self):
        return float_config(self.config, self.F_GRACE_KEY, 600.0)

    def f_grace_limit_seconds(self):
        return self.f_grace_limit

    def on_create(self):
        super().on_create()

    def is_game_foreground(self):
        hwnd = self.hwnd
        return hwnd is not None and hwnd.is_foreground()

    def last_f_press(self):
        """最近一次物理 F 的时刻。部分队伍代码自己也读 F, 写在实例的 _f_pressed_at 上, 取较新的。"""
        best = f_key_watcher.last_press
        try:
            best = max(best, float(self.__dict__.get('_f_pressed_at', -1.0)))
        except (TypeError, ValueError):
            pass
        return best

    def drop_pending_f_press(self):
        self._f_consumed = time.time()

    def find_f_prompt(self):
        if getattr(self, '_executor', None) is None:
            return None
        try:
            box = self.f_search_box
        except Exception:
            return None
        return self.find_one(Labels.pick_up_f_hcenter_vcenter, box=box, threshold=0.8)

    def f_prompt_is_absorb(self, f):
        absorb = self.absorb_echo_text()
        if absorb is None:
            return False
        text_box = f.copy(x_offset=f.width * 5.2, width_offset=f.width * 6, height_offset=4.5 * f.height,
                          y_offset=-0.8 * f.height, name='f_prompt_text')
        return bool(self.ocr(box=text_box, match=absorb))

    def note_f_prompt(self):
        """没在战斗时每帧看一眼 F 交互提示, 记下最近一次看到「吸收」的时刻。"""
        f = self.find_f_prompt()
        if not f:
            self._f_prompt_box = None
            return
        now = time.time()
        last = self._f_prompt_box
        moved = last is None or abs(f.y - last.y) > f.height / 2 or abs(f.x - last.x) > f.width / 2
        if moved or now - self._f_prompt_read_at >= self.F_PROMPT_REREAD_INTERVAL:
            self._f_prompt_is_absorb = not self.is_open_world_auto_combat() and self.f_prompt_is_absorb(f)
            self._f_prompt_read_at = now
        self._f_prompt_box = f
        if self._f_prompt_is_absorb:
            self._absorb_prompt_at = now

    def pressed_to_absorb(self, pressed):
        return abs(pressed - self._absorb_prompt_at) <= self.ABSORB_PROMPT_WINDOW

    def should_start_combat_by_key(self):
        if not f_key_watcher.is_running():
            return False
        if self.f_start_enabled:
            self.note_f_prompt()
        pressed = self.last_f_press()
        if pressed <= getattr(self, '_f_consumed', -1.0):
            return False
        if not self.f_start_enabled:
            self._f_consumed = pressed
            return False
        waited = time.time() - pressed
        delay = self.f_start_delay
        if waited < delay:
            return False
        if waited > delay + F_EXTRA_LIFETIME:
            self._f_consumed = pressed
            return False
        if not self.load_chars():
            return False
        self._f_consumed = pressed
        if self.is_open_world_auto_combat():
            self.log_info('F 开始战斗: 大世界里按的 F, 忽略')
            return False
        if self.pressed_to_absorb(pressed):
            self.log_info('F 开始战斗: 按的是吸收声骸, 忽略')
            return False
        return True

    def start_combat_by_key(self):
        self.has_lavitator = self.find_one('edge_levitator', threshold=0.65)
        self._in_combat = True
        now = time.time()
        self._f_grace_since = now
        self._f_grace_log = now
        if self.config.get('Auto Target', True):
            self.middle_click()
        self.scene.set_in_combat()
        f_key_watcher.stop()
        self.log_info(f'enter combat by physical F {self.has_lavitator}')
        return True

    def enable(self):
        self.drop_pending_f_press()
        super().enable()

    def combat_end(self):
        self.drop_pending_f_press()
        f_key_watcher.stop()
        stop_watches(self)
        self._f_grace_since = -1.0
        super().combat_end()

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
