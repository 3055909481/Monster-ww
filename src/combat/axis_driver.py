"""排轴引擎在真实任务上的 driver：只负责"发输入"，不做战斗判定。

判定（在不在战斗、切没切过去）一律回落到任务自己的现有实现，这样云游戏的弱判据、
重锁、头像确认这些已经调过的逻辑都还能用，排轴只换"什么时候按什么"，不换"怎么按"。
"""

from __future__ import annotations

import time

from Mon import Logger, TaskDisabledException

logger = Logger.get_logger(__name__)

# 普攻点击间隔：云游戏一次按键往返 ~120ms，200ms 一拍既能连段又不会把输入队列堆满
AXIS_ATTACK_CLICK_INTERVAL = 0.2
# 重击长按时长，和 BaseCombatTask 里重击的手感保持一致
AXIS_HEAVY_HOLD_MS = 650
# 战斗判定节流：截帧很贵，一秒一次足够；输入节奏不受它影响
AXIS_COMBAT_CHECK_INTERVAL = 1.0
# 单次点按的按下时长（秒）。send_key 的 down_time 是秒，不是毫秒——
# 按毫秒传会把 65 当成 65 秒长按，角色会一直卡着不动。
AXIS_TAP_SECONDS = 0.065


def _phone_mirror(task):
    try:
        from src.task.BaseCombatTask import _is_phone_mirror as checker
        return checker(task)
    except Exception:
        return False


class AxisDriver:
    """把 ``AxisRunner`` 的动作落到 app-runtime 任务上。"""

    def __init__(self, task):
        self.task = task
        self.held = False

    # ---- 时间与判定 ----
    def now(self):
        return time.monotonic()

    def in_combat(self):
        # 真正的判定放在 _combat_loop_axis 里按秒节流调用；这里给 Runner 的只是"还没停"
        return True

    def current_slot(self):
        try:
            _, index, _ = self.task.in_team()
            return index + 1
        except Exception:
            return None

    def select_slot(self, slot):
        return self.task._axis_select_slot(slot)

    # ---- 输入 ----
    def left_click(self):
        self.task.click()

    def hold_left(self, ms):
        self.task.mouse_down()
        self.held = True
        try:
            self.task.sleep(max(0.02, ms / 1000.0))
        finally:
            self.release()

    def release(self):
        if self.held:
            try:
                self.task.mouse_up()
            except Exception as error:
                logger.debug(f'axis release mouse failed: {error}')
                interaction = getattr(getattr(self.task, 'executor', None), 'interaction', None)
                if interaction is not None and callable(getattr(interaction, 'mouse_up', None)):
                    try:
                        interaction.mouse_up()
                    except Exception as inner:
                        logger.debug(f'axis interaction mouse_up fallback failed: {inner}')
            self.held = False

    def skill(self):
        try:
            key = self.task.get_resonance_key()
        except Exception:
            key = 'e'
        self.task.send_key(key, AXIS_TAP_SECONDS)

    def ultimate(self):
        try:
            key = self.task.get_liberation_key()
        except Exception:
            key = 'r'
        if _phone_mirror(self.task) and hasattr(self.task, 'phone_mirror_press_liberation'):
            self.task.phone_mirror_press_liberation(key=key)
            return
        self.task.send_key(key, AXIS_TAP_SECONDS)

    def echo(self):
        try:
            key = self.task.get_echo_key()
        except Exception:
            key = 'q'
        self.task.send_key(key, AXIS_TAP_SECONDS)

    def jump(self):
        key = self._hotkey('Jump Key', 'space')
        self.task.send_key(key, AXIS_TAP_SECONDS)

    def dodge(self):
        # 闪避是「按一下就翻滚」，不是按住；按住会变成持续冲刺，把角色带离 boss
        key = self._hotkey('Dodge Key', 'shift')
        self.task.send_key(key, AXIS_TAP_SECONDS)

    def approach(self, seconds):
        seconds = max(0.05, min(3.0, float(seconds)))
        try:
            self.task.send_key('w', down_time=seconds)
        except TaskDisabledException:
            raise
        except Exception as error:
            logger.debug(f'axis approach failed: {error}')

    def execute(self):
        key = self._hotkey('Execute Key', 'f')
        self.task.send_key(key, AXIS_TAP_SECONDS)

    def _hotkey(self, name, fallback):
        try:
            return self.task.key_config.get(name, fallback) or fallback
        except Exception:
            return fallback

    def sleep(self, seconds):
        self.task.sleep(max(0.0, float(seconds)))
