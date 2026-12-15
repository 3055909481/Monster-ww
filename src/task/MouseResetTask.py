import math

from Mon import TriggerTask, Logger
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)


class MouseResetTask(TriggerTask):

    _NON_BG_INTERACTIONS = frozenset({
        'PynputInteraction',
        'PyDirectInteraction',
        'ForegroundPostMessageInteraction',
        'BrowserInteraction',
        'ADBInteraction',
        'DoNothingInteraction',
    })

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.default_config = {
            '_enabled': True,
            'Auto Disable in Non-Background Mode': True,
        }
        self.config_description = {
            'Auto Disable in Non-Background Mode': '非后台（非 PostMessage）模式下自动停用鼠标防回中轮询',
        }
        self.trigger_interval = 10
        self.name = "🖱️ Prevent Wuthering Waves from moving the mouse"
        self.icon = task_icon('settings')
        self.description = "Turn on if you mouse jumps around"
        self.mouse_pos = None

    def _is_background_mode(self):
        if self.is_browser():
            return False
        executor = getattr(self, 'executor', None)
        dm = getattr(executor, 'device_manager', None) if executor is not None else None
        if dm is not None:
            try:
                preferred = dm.get_preferred_device()
            except Exception:
                preferred = None
            if isinstance(preferred, dict):
                device = preferred.get('device')
                if device and device != 'windows':
                    return False
                pref_inter = preferred.get('interaction')
                if isinstance(pref_inter, str) and pref_inter and pref_inter != 'PostMessage':
                    return False
            dm_cfg = getattr(dm, 'config', None)
            if isinstance(dm_cfg, dict):
                cfg_inter = dm_cfg.get('pc_interaction') or dm_cfg.get('interaction')
                if isinstance(cfg_inter, str) and cfg_inter and cfg_inter != 'PostMessage':
                    return False
        interaction = getattr(executor, 'interaction', None) if executor is not None else None
        if interaction is not None:
            if type(interaction).__name__ in self._NON_BG_INTERACTIONS:
                return False
            try:
                from Mon.device.interaction_methods.base import BaseInteraction
                from Mon.device.interaction_methods.post_message import PostMessageInteraction
                if isinstance(interaction, BaseInteraction) and not isinstance(interaction, PostMessageInteraction):
                    return False
            except Exception:
                pass
        return True

    def _should_run(self):
        if not self.enabled or self.is_browser():
            return False
        cfg = getattr(self, 'config', None) or {}
        if cfg.get('Auto Disable in Non-Background Mode', True) and not self._is_background_mode():
            return False
        return True

    def enable(self):
        super().enable()
        self.run()

    def run(self):
        if not self._should_run():
            return
        logger.debug('schedule mouse reset')
        self.post_mouse_reset(0.01)

    def post_mouse_reset(self, delay):
        if self._should_run():
            self.handler.post(self.mouse_reset, delay, remove_existing=True)

    def mouse_reset(self):
        if not self._should_run():
            return
        try:
            import win32api

            current_position = win32api.GetCursorPos()
            if self.mouse_pos and self.hwnd and self.hwnd.exists and not self.hwnd.visible and self.executor.interaction and self.executor.interaction.capture:
                center_pos = self.executor.interaction.capture.get_abs_cords(self.width_of_screen(0.5),
                                                                             self.height_of_screen(0.5))
                close_to_center = math.sqrt(
                    (current_position[0] - center_pos[0]) ** 2
                    + (current_position[1] - center_pos[1]) ** 2
                ) < 50
                distance = math.sqrt(
                    (current_position[0] - self.mouse_pos[0]) ** 2
                    + (current_position[1] - self.mouse_pos[1]) ** 2
                )
                if distance > 200 and close_to_center:
                    logger.info(f'move mouse back {self.mouse_pos}')
                    win32api.SetCursorPos(self.mouse_pos)
                    self.mouse_pos = self.mouse_pos
                    self.post_mouse_reset(1)
                    return
            self.mouse_pos = current_position
            self.post_mouse_reset(0.002)
        except Exception as e:
            logger.error('mouse_reset exception', e)
