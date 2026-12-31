import functools
import re
import time
import unicodedata

import cv2
import numpy as np

from Mon import FinishedException, Logger, TaskDisabledException
from Mon import safe_get
from src import text_white_color
from src.char import BaseChar
from src.char.BaseChar import StuckCharTurnException, SwitchPriority, dot_color  # noqa
from src.char.CharFactory import (
    DOUBT_SCORE,
    _find_registered_char,
    apply_team_char_classes,
    char_dict,
    char_names,
    get_char_by_pos,
)
from src.combat.CombatCheck import CombatCheck
from src.task.BaseWWTask import (
    isolate_white_text_to_black, isolate_dim_text_to_black, binarize_for_matching, delegate_sleep_check,
)

logger = Logger.get_logger(__name__)
cd_regex = re.compile(r'\d{1,2}\.\d')


class NotInCombatException(Exception):
    """未处于战斗状态异常。"""
    pass


class CharDeadException(NotInCombatException):
    """角色死亡异常。"""
    pass


class CharRevivedException(CharDeadException):
    """角色已复活，用于中断当前战斗上下文并让任务重新进入。"""
    pass


class ClaimRewardException(Exception):
    """领奖识别失败的兼容 shim。

    本地副本任务(未随上游覆盖)捕获它走「退本重进」恢复流程；上游战斗核心
    本身不抛这个异常，仅保留符号避免流程配置任务的 import 断裂。
    """
    pass


class TeamChangedException(BaseException):
    """战斗过程中检测到队伍成员已更换(如海墟上下半过图换队)时抛出。

    继承 BaseException 而不是 Exception, 避免被自定义队伍代码中的 except Exception 吞掉。
    """
    pass


mismatched_names = {
    "Douling": "Buling",
    "Xigelika": "Sigrika",
    "Linnai": "Lynae",
    "Luhesi": "Luuk Herssen",
    "Xiangliyao": "Xiangli Yao",
    "ShoreKeeper": "Shorekeeper",
    "Rover": "Rover",
    "YangYangSp": "Yangyang: Xuanling",
}


@functools.lru_cache(maxsize=16)
def _cached_con_polar_grid(h, w):
    center_y, center_x = (h - 1) / 2, (w - 1) / 2
    yy, xx = np.mgrid[0:h, 0:w]
    distance = np.hypot(yy - center_y, xx - center_x)
    band = (distance >= h * CON_RING_INNER_RATIO) & (distance <= h * CON_RING_OUTER_RATIO + 1)
    angles = (np.degrees(np.arctan2(xx - center_x, center_y - yy)) + 360) % 360
    bin_size = 360 / CON_ANGLE_BINS
    angle_bins = (angles / bin_size).astype(np.int32) % CON_ANGLE_BINS
    return band, angle_bins


class BaseCombatTask(CombatCheck):
    owns_switch_healer_config = False
    TEAM_CHECK_INTERVAL = 1.5
    TEAM_OLD_KEEP_THRESHOLD = 0.72
    TEAM_NEW_CONFIRM_THRESHOLD = 0.80
    TEAM_SINGLE_SWAP_THRESHOLD = 0.85
    """基础战斗任务类，封装了游戏"鸣潮"中角色自动化操作的通用逻辑。"""
    CD_OCR_REFERENCE_ASPECT_RATIO = 16 / 9
    CD_OCR_SLOTS = (
        ('resonance', 0.82, 0.86),
        ('echo', 0.86, 0.91),
        ('liberation', 0.91, 0.97),
    )

    def __init__(self, *args, **kwargs):
        """初始化战斗任务。

        Args:
            *args: 传递给父类的参数。
            **kwargs: 传递给父类的关键字参数。
        """
        super().__init__(*args, **kwargs)
        self.hot_key_verified = False  # 热键是否已验证（实例级，避免跨任务污染）
        self.freeze_durations = []  # 记录冻结/卡肉的持续时间（实例级，避免共享可变列表）
        self.chars = [None, None, None]  # 角色列表
        self.char_texts = ['char_1_text', 'char_2_text', 'char_3_text']  # 角色文本标识符列表
        self.mouse_pos = None  # 当前鼠标位置
        self.combat_start = 0  # 战斗开始时间戳
        self._abyss_force_combat_until = 0
        self._abyss_combat_active = False
        self._abyss_timer_checked_at = 0
        self._abyss_timer_value = None

        self.add_text_fix({'Ｅ': 'e'})
        self.use_liberation = True
        # 由副本恢复循环维护: 本轮从信标直接进本时, 退本即回到信标并自动回血
        self.realm_entry_at_heal_point = False

    def reset_combat_state(self, reason='combat reset'):
        self.reset_to_false(reason)
        self.chars = [None, None, None]
        self.freeze_durations = []

    def add_freeze_duration(self, start, duration=-1.0, freeze_time=0.1):
        """添加冻结持续时间。用于精确计算技能冷却等。

        Args:
            start (float): 冻结开始时间。
            duration (float, optional): 冻结持续时间。如果为-1.0, 则根据当前时间计算。默认为 -1.0。
            freeze_time (float, optional): 认为发生冻结的最小持续时间。默认为 0.1。
        """
        if duration < 0:
            duration = time.time() - start
        if start > 0 and duration > freeze_time:
            current_time = time.time()
            self.freeze_durations = [item for item in self.freeze_durations if item[0] > current_time - 60]
            self.freeze_durations.append((start, duration, freeze_time))

    def time_elapsed_accounting_for_freeze(self, start, intro_motion_freeze=False):
        """计算扣除冻结时间后经过的时间。

        Args:
            start (float): 开始时间戳。
            intro_motion_freeze (bool, optional): 是否考虑角色入场动画的特殊冻结。默认为 False。

        Returns:
            float: 扣除冻结后实际经过的时间 (秒)。
        """
        if start < 0:
            return 10000
        to_minus = 0
        for freeze_start, duration, freeze_time in self.freeze_durations:
            if start < freeze_start:
                if intro_motion_freeze:
                    if freeze_time == -100:
                        freeze_time = 0
                elif freeze_time == -100:
                    continue
                to_minus += duration - freeze_time
        if to_minus != 0:
            self.log_debug(f'time_elapsed_accounting_for_freeze to_minus {to_minus}')
        return time.time() - start - to_minus

    def send_key_and_wait_animation(self, key, check_function, total_wait=7, enter_animation_wait=0.6):
        """发送按键并等待动画完成。

        Args:
            key (str): 要发送的按键。
            check_function (callable): 检查动画是否结束的函数，返回 True 表示动画已结束。
            total_wait (int, optional): 总等待超时时间 (秒)。默认为 7。
            enter_animation_wait (float, optional): 进入动画的等待时间 (秒)。默认为 0.6。
        """
        start = time.time()
        animation_start = 0
        while time.time() - start < total_wait:
            if check_function():
                if animation_start > 0:
                    self._in_liberation = False
                    logger.debug(f'animation ended')
                    return
                else:
                    if time.time() - start > enter_animation_wait:
                        logger.info(f'send_key_and_wait_animation failed to enter animation')
                        return
                    logger.debug(f'animation not started send key {key}')
                    self.send_key(key, after_sleep=0.1)
            else:
                if animation_start == 0:
                    animation_start = time.time()
                    logger.debug(f'animation started: {animation_start}')
                self._in_liberation = True
            self.next_frame()
        logger.info(f'send_key_and_wait_animation timed out {key}')

    def refresh_cd(self):
        if self.scene.cd_refreshed:
            return
        index = self.get_current_char().index
        cds = self.cds.get(index)
        if cds is None:
            cds = {}
            self.cds[index] = cds
        cds['time'] = time.time()
        cds['resonance'] = 0
        cds['liberation'] = 0
        cds['echo'] = 0
        cd_x = self._cd_ocr_relative_x
        texts = self._cd_ocr_text(cd_x(0.82), 0.86, cd_x(0.97), 0.93)
        resonance_boundary = self.width_of_screen(cd_x(0.86))
        liberation_boundary = self.width_of_screen(cd_x(0.91))
        crossed_slots = set()
        for text in texts:
            left = text.x
            right = left + max(0, getattr(text, 'width', 0))
            if left < resonance_boundary < right or left < liberation_boundary < right:
                for slot_name, slot_x1, slot_x2 in self.CD_OCR_SLOTS:
                    if left < self.width_of_screen(cd_x(slot_x2)) and right > self.width_of_screen(cd_x(slot_x1)):
                        crossed_slots.add(slot_name)
                continue
            cd = convert_cd(text)
            if left < resonance_boundary:
                cds['resonance'] = cd
            elif left > liberation_boundary:
                cds['liberation'] = cd
            else:
                cds['echo'] = cd
        slot_processor = (
            isolate_dim_text_to_black
            if getattr(self, '_cd_dim_text', False)
            else isolate_white_text_to_black
        )
        for slot_name, slot_x1, slot_x2 in self.CD_OCR_SLOTS:
            if slot_name not in crossed_slots:
                continue
            slot_texts = self.ocr(cd_x(slot_x1), 0.86, cd_x(slot_x2), 0.93,
                                  frame_processor=slot_processor, match=cd_regex)
            if slot_texts:
                cds[slot_name] = convert_cd(slot_texts[0])
        self.scene.cd_refreshed = True
        self.log_debug(f'cd refreshed: {cds} {time.time() - cds["time"]}')

    def _cd_ocr_text(self, x1, y1, x2, y2):
        """读取 CD 数字: 先按近白阈值, 一个数字都没有时再按暗态阈值补读。

        技能图标冷却时会被整体压暗, CD 数字从纯白降到约 137 灰度(半透明白);
        近白阈值(240)会把它们和背景一起抹掉, 于是 CD 读成 0、技能被误判为可用
        而空按。命中暗态后记住状态, 稳态下每帧仍然只做一次 OCR。
        """
        dim = getattr(self, '_cd_dim_text', False)
        if dim:
            texts = self.ocr(x1, y1, x2, y2,
                             frame_processor=isolate_dim_text_to_black, match=cd_regex)
            if texts:
                return texts
            self._cd_dim_text = False
            return self.ocr(x1, y1, x2, y2,
                            frame_processor=isolate_white_text_to_black, match=cd_regex)
        texts = self.ocr(x1, y1, x2, y2,
                         frame_processor=isolate_white_text_to_black, match=cd_regex)
        if texts:
            return texts
        dim_texts = self.ocr(x1, y1, x2, y2,
                             frame_processor=isolate_dim_text_to_black, match=cd_regex)
        if dim_texts:
            self._cd_dim_text = True
        return dim_texts

    def _cd_ocr_relative_x(self, x):
        """Translate a 16:9 HUD x-coordinate to the current screen width.

        The skill row keeps its size relative to screen height, so ultrawide
        displays add horizontal space outside the 16:9 HUD layout.
        """
        screen_width = self.width_of_screen(1)
        reference_width = min(screen_width, self.height_of_screen(1) * self.CD_OCR_REFERENCE_ASPECT_RATIO)
        return 1 - (1 - x) * reference_width / screen_width

    def get_cd(self, box_name, char_index=None):
        self.refresh_cd()
        if char_index is None:
            char_index = self.get_current_char().index
        if cds := self.cds.get(char_index):
            time_elapsed = self.time_elapsed_accounting_for_freeze(cds['time'])
            return cds[box_name] - time_elapsed
        else:
            return 0

    def close_revive_popup(self):
        """关闭角色死亡弹窗。

        优先点击弹窗按钮 (避免 ESC 注入偶发不生效)，依次尝试:
        cancel_button → btn_dialog_close → 最后回退 ESC。
        供 BaseCombatTask 与 DomainTask 的死亡恢复共用, 保证关弹窗稳定。

        Returns:
            bool: True 表示通过点击按钮关闭, False 表示回退到了 ESC。
        """
        if self.wait_click_feature(['cancel_button_hcenter_vcenter',
                                    'cancel_button_highlight_hcenter_vcenter'],
                                   raise_if_not_found=False,
                                   time_out=1.2,
                                   click_after_delay=0.2,
                                   threshold=0.7):
            return True
        btn_dialog_close = self.find_one('btn_dialog_close', threshold=0.8)
        if btn_dialog_close:
            self.click(btn_dialog_close, move_back=True)
            return True
        self.send_key('esc', after_sleep=2)
        self.sleep(1)
        return False

    def revive_action(self):
        """角色死亡恢复：关闭弹窗 → 传最近传送点回血。"""
        try:
            self.close_revive_popup()  # ① 关闭复活弹窗 (点按钮优先, esc 兜底)
            if self.realm_entry_at_heal_point and self.in_realm():
                self.ensure_main(time_out=120)  # 退本回到信标, 游戏自动回血
                logger.info('revive_action: left realm at heal point, skip teleport')
                return True
            self.revive_at_tower_and_heal()
            logger.info(f'revive_action success')
            return True
        except (TaskDisabledException, FinishedException):
            raise
        except Exception as e:
            logger.error(f'revive_action failed', e)
            return False

    def get_revive_search_boss_name(self):
        revive_search_names = {
            'zh_CN': '无冠者',
            'zh_TW': '無冠者',
            'en_US': 'Crownless',
        }
        return revive_search_names.get(self.game_lang, '无冠者')

    def revive_at_tower_and_heal(self):
        """优先直接按 M 开大地图找最近传送点回血；找不到时回退到 F2 图鉴搜无冠者探测。

        直接按 M 开大地图不依赖 F2 图鉴搜索框焦点与坐标，稳定性更高；仅当前地图视野
        内没有可用传送点时，才回退到 F2 全部怪物 → 搜索对应语言无冠者/Crownless →
        点击探测（优先 OCR 定位「探测」按钮）定位到固定有信标的区域再传送回血。
        前提：调用前已回到大世界 (副本内死亡需先退本)。
        """
        # 退本后可能仍在加载黑屏, 给足超时等待真正回到大世界 (原 go_to_tower 用 80s)
        self.ensure_main(time_out=120)
        try:
            self.teleport_to_heal()
            return
        except TaskDisabledException:
            raise
        except Exception as err:
            logger.warning(f'revive_at_tower_and_heal: map heal failed ({err}), falling back to F2 detect')
            self.ensure_main(time_out=30)

        # ① F2 图鉴 → 全部怪物（先校验未停留在队伍 HUD 或复活框，避免误点）→ 搜索对应语言的无冠者
        gray_book = self.openF2Book("gray_book_all_monsters", select_tab=False)
        if getattr(self, '_executor', None) is not None:
            if self.in_team_and_world() or self.find_one('revive_confirm_hcenter_vcenter', threshold=0.8):
                raise RuntimeError('Party HUD or revive prompt still visible after opening the guide')
        self.click_box(gray_book, after_sleep=1.5)
        self.click(0.13, 0.14, after_sleep=0.5)  # 搜索图标
        self.input_text(self.get_revive_search_boss_name())
        self.sleep(0.3)
        self.click(0.20, 0.14, after_sleep=0.3)  # 点搜索框确保焦点
        self.send_key('enter', after_sleep=0.5)  # 回车确认搜索, 刷新结果列表
        self.click(0.13, 0.24, after_sleep=0.5)  # 选中第一条结果

        def _click_detect():
            if hasattr(self, 'ocr'):
                boxes = self.ocr(0.75, 0.85, 0.98, 0.97,
                                 match=re.compile(r'探[测測]|Detect|Track', re.IGNORECASE)) or []
                if boxes:
                    self.click(boxes[0], after_sleep=1)
                    return
            self.click(0.89, 0.92, after_sleep=1)

        # ② 点"探测"打开地图并定位到目标 boss (只点一次, 避免地图打开后误触传送点)
        _click_detect()
        # ③ 等待地图打开 (检测地图传送点), 若未打开则补点一次兜底
        if not self.wait_until(lambda: self.find_best_match_in_box(
                self.box_of_screen(0.1, 0.1, 0.9, 0.9),
                ['map_way_point', 'map_way_point_big'], 0.6) is not None,
                               time_out=4, raise_if_not_found=False):
            logger.warning('revive_at_tower_and_heal: map not opened, retry探测')
            _click_detect()
        # ④ 在已打开的地图上找最近传送点回血
        self._travel_to_nearest_waypoint()

    def teleport_to_heal(self):
        """按 M 开图, 就近找传送点回血 (供 FarmEchoTask 在 boss 点使用)。"""
        self.ensure_main(time_out=10)
        self.log_info(self.tr('click m to open the map'))
        start = time.time()
        while self.in_team_and_world() and time.time() - start < 20:
            self.send_key('m', after_sleep=2)
        self._travel_to_nearest_waypoint()

    def _travel_to_nearest_waypoint(self):
        """在已打开的地图界面上, 按距离从近到远尝试传送点, 等回到大世界。"""
        self.sleep(2)
        area = self.box_of_screen(0.1, 0.1, 0.9, 0.9)
        teleports = []
        for name in ('map_way_point', 'map_way_point_big'):
            for box in self.find_feature(name, box=area, threshold=0.6):
                if all(abs(box.x - other.x) > 30 or abs(box.y - other.y) > 30
                       for other in teleports):
                    teleports.append(box)
        if not teleports:
            raise RuntimeError(self.tr('Can not find a teleport to heal'))
        center_x, center_y = self.width / 2, self.height / 2
        teleports.sort(key=lambda box: (box.x + box.width / 2 - center_x) ** 2
                       + (box.y + box.height / 2 - center_y) ** 2)
        travel = None
        for teleport in teleports:
            self.click(teleport, after_sleep=1)
            travel = self.wait_feature('gray_teleport', raise_if_not_found=False, time_out=3)
            if travel:
                break
            # 传送点与其它图标重叠时, 游戏会先弹出图标选择列表, 点地图空白关闭后换下一个传送点
            self.click(0.06, 0.5, after_sleep=1)
        if not travel:
            raise RuntimeError(self.tr('Can not find the travel button'))
        self.click_box(travel, relative_x=1.5)
        self.wait_in_team_and_world(time_out=120)
        self.sleep(2)

    def raise_not_in_combat(self, message):
        """抛出未在战斗状态的异常。

        Args:
            message (str): 异常信息。
            exception_type (Exception, optional): 要抛出的异常类型。默认为 NotInCombatException。
        """
        exception_type = None
        logger.info(message)
        if self.wait_feature('revive_confirm_hcenter_vcenter', threshold=0.8, time_out=2):
            self.log_info(self.tr('raise_not_in_combat char dead'))
            if self.reset_to_false(reason=message):
                logger.error(f'reset to false failed: {message}')
            from src.task.AutoCombatTask import AutoCombatTask
            if not isinstance(self, AutoCombatTask) and self.revive_action():
                exception_type = CharRevivedException
                self.info_set('Revive', 'Success')
            else:
                exception_type = CharDeadException
                self.info_set('Revive', 'Failed')
        elif self.reset_to_false(reason=message):
            logger.error(f'reset to false failed: {message}')
        if exception_type is None:
            exception_type = NotInCombatException
        raise exception_type(message)

    _ALL_DEAD_REVIVE_TEXT = re.compile(r'立即复[活活]|立即復[活活]|复[活活]|復[活活]|Revive', re.IGNORECASE)

    def _try_immediate_revive_popup(self):
        """全队阵亡时检测「立即复活」界面并直接点击复活，返回 True 表示已点击并复活。"""
        if not hasattr(self, 'ocr') or not hasattr(self, 'find_boxes'):
            return False
        try:
            texts = self.ocr(log=getattr(self, 'debug', False))
            if not texts:
                return False
            btn = self.find_boxes(texts, match=self._ALL_DEAD_REVIVE_TEXT)
            if not btn:
                return False
            self.log_info(self.tr('All characters defeated; clicking immediate revive'))
            self.click(btn[0], after_sleep=2)
            # 等待全队复活回到可操作队伍状态
            if hasattr(self, 'wait_in_team_and_world'):
                if self.wait_in_team_and_world(time_out=60, raise_if_not_found=False):
                    return True
            return bool(self.in_team()[0])
        except Exception as error:
            if type(error).__name__ in ('TaskDisabledException', 'FinishedException'):
                raise
            logger.debug(f'immediate revive check failed: {error}')
            return False

    def _revive_on_combat_exit(self, not_in_combat_error):
        """战斗退出（含正常脱战与异常脱战）时的死亡兜底检测。

        ``raise_not_in_combat`` 的复活检测窗口较短，死亡弹窗若晚于脱战判定
        渲染（过场/动画延迟）就会漏检，把死亡当成普通脱战走进领奖流程，最终
        卡在「请在大世界并在队伍中」。这里用较长窗口再查一次弹窗，并要求
        「不在队伍」持续存在，避免过场动画短暂隐藏 HUD 造成误判；若全队阵亡
        弹出「立即复活」界面，直接点击复活并抛 ``CharRevivedException``。

        命中且复活成功抛 ``CharRevivedException``，失败抛 ``CharDeadException``，
        两者都会打断当前战斗上下文，交给上层任务的死亡恢复链路重进。
        """
        revive_popup = 'revive_confirm_hcenter_vcenter'
        found_popup = False
        try:
            if self.in_team()[0]:
                return
            # 给死亡弹窗留出渲染时间；短于此直接返回，正常脱战不受影响。
            if self.wait_feature(revive_popup, threshold=0.8, time_out=5):
                self.next_frame()
                if not self.in_team()[0] and self.find_one(revive_popup, threshold=0.8):
                    found_popup = True
            elif not self.in_team()[0]:
                # 全队阵亡「立即复活」界面（非单角色复苏吸雾器弹窗）：点击直接复活继续。
                from src.task.AutoCombatTask import AutoCombatTask
                if not isinstance(self, AutoCombatTask) and self._try_immediate_revive_popup():
                    self.info_set('Revive', 'Success')
                    raise CharRevivedException(str(not_in_combat_error))
                return
        except CharDeadException:
            raise
        except Exception as error:
            if type(error).__name__ in ('TaskDisabledException', 'FinishedException'):
                raise
            logger.debug(f'revive-on-exit probe failed: {error}')
            return
        if not found_popup:
            return

        from src.task.AutoCombatTask import AutoCombatTask
        self.log_info(self.tr('raise_not_in_combat char dead'))
        if not isinstance(self, AutoCombatTask) and self.revive_action():
            self.info_set('Revive', 'Success')
            raise CharRevivedException(str(not_in_combat_error))
        self.info_set('Revive', 'Failed')
        raise CharDeadException(str(not_in_combat_error))

    def do_reset_to_false(self):
        self.scene.reset_abyss_start()
        self._abyss_force_combat_until = 0
        self._abyss_combat_active = False
        self._abyss_timer_checked_at = 0
        self._abyss_timer_value = None
        return super().do_reset_to_false()

    def do_check_in_combat(self, target):
        if time.monotonic() < self._abyss_force_combat_until:
            return True
        # A lost lock-on during an Abyss phase is not the end of the challenge.
        # Require actual timer OCR instead of trusting white HUD pixels.
        if getattr(self, '_abyss_combat_active', False) and self.in_team()[0]:
            remaining = self.get_abyss_remaining_time()
            if remaining is not None and remaining > 0:
                return self.scene.set_in_combat()
        return super().do_check_in_combat(target)

    def get_abyss_remaining_time(self, force=False):
        now = time.monotonic()
        if not force and now - getattr(self, '_abyss_timer_checked_at', 0) < 0.4:
            return self._abyss_timer_value
        self._abyss_timer_checked_at = now
        box = self.box_of_screen_scaled(3840, 2160, 1820, 266, 2100, 340,
                                        name='abyss_remaining_time', hcenter=True)
        self._abyss_timer_value = None
        for item in self.ocr(box=box):
            text = unicodedata.normalize('NFKC', item.name).strip()
            if match := re.fullmatch(r'(\d{1,2}):([0-5]\d)(?:[:.](\d{1,2}))?', text):
                fraction = int(match[3]) / 10 ** len(match[3]) if match[3] else 0
                self._abyss_timer_value = int(match[1]) * 60 + int(match[2]) + fraction
                break
        return self._abyss_timer_value

    def find_abyss_start_marker(self, box=None):
        # Exclude the identical quest icon at the left edge of the HUD.
        if box is None:
            box = self.box_of_screen(0.15, 0.15, 0.85, 0.85)
        return (self.find_one('abyss_start_marker', box=box, threshold=0.75)
                or self.find_one('abyss_tower_start_marker', box=box, threshold=0.75,
                                 frame_processor=binarize_for_matching))

    def check_abyss_start(self, has_f):
        now = time.monotonic()
        last_seen = self.scene.abyss_start_seen_at
        if not has_f:
            if last_seen is None or now - last_seen >= 5:
                self.scene.reset_abyss_start()
                return False
            if self.scene.abyss_f_disappeared_at is None:
                self.scene.abyss_f_disappeared_at = now
            elif now - self.scene.abyss_f_disappeared_at > 0.5:
                self.scene.reset_abyss_start()
                return False
        marker = self.find_abyss_start_marker(box=None if has_f else self.scene.abyss_start_marker_box)
        if has_f:
            self.scene.abyss_start_seen_at = time.monotonic() if marker else None
            self.scene.abyss_f_disappeared_at = None
            # Keep some margin for the marker's motion while it fades out.
            self.scene.abyss_start_marker_box = marker.scale(1.5) if marker else None
            return False
        if marker:
            # F can disappear slightly before the start marker fades out.
            return False
        self.scene.reset_abyss_start()
        if not self.in_team()[0] or not self.load_chars():
            return False
        msg = 'Abyss start prompt disappeared, force enter combat'
        if getattr(self, '_app', None) is not None:
            msg = self.tr(msg)
        self.log_info(msg)
        return self.force_abyss_combat(started_at=last_seen)

    def force_abyss_combat(self, started_at=None):
        self._in_combat = True
        self._abyss_combat_active = True
        self._abyss_force_combat_until = (time.monotonic() if started_at is None else started_at) + 5
        return self.scene.set_in_combat()

    def dismiss_abyss_character_info(self):
        """Close the optional character introduction shown by some Abyss arenas."""
        header = self.ocr(
            box=self.box_of_screen(0.38, 0.16, 0.85, 0.25),
            match=re.compile(
                r'^\s*(?:战斗特色|戰鬥特色|Combat\s+(?:Features|Characteristics|Style))\s*$', re.I))
        if not header:
            return False
        # This overlay's top-right close control skips all introduction pages.
        self.click(0.942, 0.058, after_sleep=0.5)
        self.next_frame()
        return True

    def restart_combat_in_abyss(self):
        """Restart the current Abyss challenge and return with combat active.

        Call from an Abyss arena, its pause/result screen, or its selected floor.
        Combat detection is forced true for five seconds after pressing F;
        subsequent combat loops use the usual checks again.
        """
        rechallenge_text = re.compile(r'^\s*(?:重新挑战|重新挑戰|再次挑战|再次挑戰|Rechallenge)\s*$',
                                      re.IGNORECASE)
        confirm_text = re.compile(r'^\s*(?:确认|確認|确定|確定|Confirm)\s*$', re.IGNORECASE)
        start_text = re.compile(r'^\s*(?:挑战开始|挑戰開始|开始挑战|開始挑戰|开启挑战|開啟挑戰|Start\s*Challenge)\s*$', re.I)

        def dismiss_arena_details():
            if self.dismiss_abyss_character_info():
                return True
            if self.ocr(box=self.box_of_screen(0.02, 0.25, 0.35, 0.4),
                        match=re.compile(r'^\s*(?:环境特性|環境特性|Environment(?:al)?\s*(?:Details|Features))\s*$', re.I)):
                self.send_key('esc', after_sleep=0.5)
                self.next_frame()
                return True
            return False

        def find_start_for_restart():
            # This help overlay may appear after the arena has already loaded.
            dismiss_arena_details()
            marker = self.find_abyss_start_marker()
            if not marker:
                handle_restart_dialog()
            return marker

        def handle_restart_dialog():
            # Result screens ask whether to reuse the current team. A result
            # can also replace the pause menu if its timer expires meanwhile.
            if dismiss_arena_details():
                return
            if buttons := self.ocr(box=self.box_of_screen(0.5, 0.5, 0.8, 0.75), match=confirm_text):
                self.click(buttons[0], after_sleep=1)
            elif buttons := self.ocr(match=rechallenge_text):
                self.click(buttons[0], after_sleep=1)
            elif buttons := self.ocr(box=self.box_of_screen(0.55, 0.75, 0.98, 0.98), match=start_text):
                # Tower success returns to the still-selected floor/team.
                self.click(buttons[0], after_sleep=1)

        previous_skip = self.skip_combat_check
        self.reset_to_false(reason='restart Abyss challenge')
        self.skip_combat_check = True
        try:
            dismiss_arena_details()
            result_confirm_text = re.compile(r'^\s*(?:确认成绩|確認成績|Confirm\s*Results?)\s*$', re.I)
            result_button = self.ocr(box=self.box_of_screen(0.3, 0.7, 0.7, 0.95), match=result_confirm_text)
            if not result_button and self.ocr(box=self.box_of_screen(0.3, 0.2, 0.7, 0.4),
                                              match=re.compile(r'挑战成功|挑戰成功|Challenge\s*(?:Complete|Success)', re.I)):
                result_button = self.wait_ocr(match=result_confirm_text, time_out=5)
            if result_button:
                self.click(result_button[0], after_sleep=1)
                if self.ocr(box=self.box_of_screen(0.2, 0.3, 0.8, 0.6),
                            match=re.compile(r'是否覆盖|是否覆蓋|overwrite', re.I)):
                    self.send_key('esc', after_sleep=0.5)
            rechallenge = self.ocr(match=rechallenge_text)
            if not rechallenge and not self.find_abyss_start_marker():
                if start_buttons := self.ocr(box=self.box_of_screen(0.55, 0.75, 0.98, 0.98), match=start_text):
                    self.click(start_buttons[0], after_sleep=1)
                    self.wait_until(self.find_abyss_start_marker, time_out=30,
                                    raise_if_not_found=True, post_action=handle_restart_dialog)
                else:
                    # Active combat and dead characters both use the pause menu.
                    self.send_key('esc', after_sleep=1)
                    rechallenge = self.wait_ocr(match=rechallenge_text, time_out=5)
            if rechallenge:
                self.click(rechallenge[0], after_sleep=1)
                self.wait_until(self.find_abyss_start_marker, time_out=30,
                                raise_if_not_found=True, post_action=handle_restart_dialog)
            if not self.walk_to_box(find_start_for_restart,
                                    end_condition=self.find_f_with_text, time_out=30):
                raise RuntimeError(self.tr('Could not reach the Abyss challenge start'))
            if not self.load_chars():
                raise RuntimeError(self.tr('Could not load the Abyss team'))
            self.send_key('f')
            return self.force_abyss_combat()
        finally:
            self.skip_combat_check = previous_skip

    def wait_combat(self, target=True, time_out=10, raise_if_not_found=True):
        start = time.time()
        result = None
        while time.time() - start < time_out:
            if result := self.in_combat():
                break
            if target:
                self.middle_click(interval=0.5)
            self.sleep(0.02)

        if raise_if_not_found and not result:
            raise Exception(self.tr('wait condition failed while walking'))
        return result

    def available(self, name, check_color=True, check_cd=True):
        """检查指定名称的技能或动作是否可用 (通过颜色百分比和冷却时间判断)。

        Args:
            name (str): 技能或动作的名称 (例如 'resonance', 'echo')。

        Returns:
            bool: 如果可用则返回 True, 否则 False。
        """
        if check_color:
            current = self.box_highlighted(name)
        else:
            current = 1
        if current > 0 and (not check_cd or not self.has_cd(name)):
            return True

    def box_highlighted(self, name):
        current = self.calculate_color_percentage(text_white_color,
                                                  self.get_box_by_name(f'box_{name}'))
        if current > 0:
            current = 1
        else:
            current = 0
        return current

    def combat_once(self, wait_combat_time=200, raise_if_not_found=True, target=False, combat_time_out=480):
        """执行一次完整的战斗流程。

        Args:
            wait_combat_time (int, optional): 等待进入战斗状态的超时时间 (秒)。默认为 200。
            raise_if_not_found (bool, optional): 如果未找到战斗状态是否抛出异常。默认为 True。
            combat_time_out (int, optional): 单次战斗循环最大超时时间 (秒)。默认为 480。
        """
        result = None
        if wait_combat_time > 0:
            result = self.wait_combat(target=target, time_out=wait_combat_time, raise_if_not_found=raise_if_not_found)
        if self.switch_healer_enabled():
            self.load_chars()
            self.switch_healer()
        self.info['Combat Count'] = self.info.get('Combat Count', 0) + 1
        executor = getattr(self, 'executor', None)
        parent_task = getattr(executor, 'current_task', None) if executor is not None else None
        try:
            with delegate_sleep_check(parent_task, self):
                if self.combat_axis_enabled():
                    try:
                        if self._combat_loop_axis(combat_time_out=combat_time_out):
                            handled_by_axis = True
                        else:
                            handled_by_axis = False
                    except (TaskDisabledException, CharDeadException, NotInCombatException, TeamChangedException):
                        raise
                    except Exception as axis_err:
                        logger.warning(f'combat axis error, falling back to character scripts: {axis_err}')
                        handled_by_axis = False
                else:
                    handled_by_axis = False
                if not handled_by_axis:
                    combat_start = time.monotonic()
                    while self.in_combat():
                        if combat_time_out and time.monotonic() - combat_start > combat_time_out:
                            logger.warning(f'combat_once exceeded timeout {combat_time_out}s; aborting combat loop')
                            self.raise_not_in_combat('combat_once timed out')
                        logger.debug(f'combat_once loop {self.chars}')
                        try:
                            current_char = self.get_current_char()
                            was_macro = bool(
                                current_char is not None
                                and callable(getattr(current_char, 'skip_combat_check', None))
                                and current_char.skip_combat_check() is True
                            )
                            current_char.perform()
                            # Clear cached combat state (never force False!) so the next
                            # in_combat() check re-evaluates fresh frames without aborting
                            # active fights for ShoreKeeper/Lily/Ciaccona/Phrolova/Hsin.
                            if was_macro and hasattr(self, 'scene') and hasattr(self.scene, 'clear_in_combat'):
                                self.scene.clear_in_combat()
                        except StuckCharTurnException as e:
                            logger.warning(f'combat_once aborting stuck char turn: {e}')
                            current = self.get_current_char(raise_exception=False)
                            if current is not None:
                                current.switch_next_char()
            revive_popup = 'revive_confirm_hcenter_vcenter'
            if self.find_one(revive_popup, threshold=0.8) and not self.in_team()[0]:
                self.next_frame()
                if self.find_one(revive_popup, threshold=0.8) and not self.in_team()[0]:
                    self.raise_not_in_combat('combat_once ended with revive popup')
            elif not self.in_team()[0]:
                # 正常脱战分支（while self.in_combat() 返回 False）同样可能遭遇延迟渲染的死亡/全灭弹窗。
                self._revive_on_combat_exit(NotInCombatException('combat_once ended not in team'))
        except TeamChangedException as e:
            logger.info(f'combat_once team changed break {e}')
            self.chars = [None, None, None]
        except CharDeadException as e:
            raise e
        except NotInCombatException as e:
            logger.info(f'combat_once out of combat break {e}')
            # 死亡弹窗可能晚于脱战判定渲染：raise_not_in_combat 的短窗口
            # 检测不到时，这里在异常退出路径上再兜底一次。正常脱战角色仍在
            # 队伍中，不会进入；二次确认避免过场动画短暂隐藏 HUD 造成误判。
            self._revive_on_combat_exit(e)
        self.combat_end()
        if self.switch_healer_enabled():
            self.switch_healer()
            # 切治疗位时若治疗角色刚阵亡，会在此刻弹出复活确认框；立即兜底处理。
            if not self.in_team()[0]:
                self._revive_on_combat_exit(NotInCombatException('switch_healer triggered revive popup'))
        self.wait_in_team_and_world(time_out=10, raise_if_not_found=False)
        return result

    def combat_axis_enabled(self):
        """Return True when Cloud Game -> Enable Combat Axis is turned on."""
        try:
            from src.combat.axis_settings import axis_enabled
            return bool(axis_enabled())
        except Exception as error:
            logger.debug(f'combat axis switch read failed: {error}')
            return False

    def _combat_loop_axis(self, combat_time_out=None):
        """Run one fight using the fixed timeline combat axis; returns True if handled."""
        from src.combat import axis_settings
        from src.combat.axis_driver import (
            AxisDriver, AXIS_ATTACK_CLICK_INTERVAL, AXIS_HEAVY_HOLD_MS,
            AXIS_COMBAT_CHECK_INTERVAL,
        )
        from src.task import CombatAxis as axis

        mode = axis_settings.mode_for_task(self)
        store = axis_settings.load_axis_store()
        modules = axis.active_modules(store, mode)
        driver = AxisDriver(self)
        clock = axis.RotationClock(
            modules, driver.now(), AXIS_ATTACK_CLICK_INTERVAL,
            axis.active_slot_times(store, mode), axis.active_slot_order(store, mode),
            background_idle=True, start_slot=driver.current_slot(),
        )
        deadline = (driver.now() + combat_time_out) if combat_time_out else None
        runner = axis.AxisRunner(
            driver, clock, deadline=deadline, heavy_hold_ms=AXIS_HEAVY_HOLD_MS,
            on_event=lambda name, *args: logger.debug(f'axis event {name} {args}'),
        )
        self.log_info(f'CombatAxis: running {mode} timeline ({len(modules)} modules)')
        next_combat_check = 0.0
        try:
            while True:
                now = driver.now()
                if now >= next_combat_check:
                    if not self.in_combat():
                        break
                    next_combat_check = now + AXIS_COMBAT_CHECK_INTERVAL
                if not runner.step(now):
                    break
                self.sleep(axis.AxisRunner.TICK)
        finally:
            driver.release()
        return True

    def _axis_select_slot(self, slot):
        """Switch to character slot (1-3) and verify the switch succeeded."""
        from src.combat.axis_driver import AXIS_TAP_SECONDS
        index = slot - 1
        try:
            self.send_key(str(slot), AXIS_TAP_SECONDS, after_sleep=0.05)

            def _at_slot():
                _, current, _ = self.in_team()
                return current == index

            if callable(getattr(self, 'wait_until', None)):
                is_cloud = False
                if callable(getattr(self, 'is_browser_safe', None)):
                    is_cloud = bool(self.is_browser_safe())
                elif callable(getattr(self, 'is_browser', None)):
                    is_cloud = bool(self.is_browser())
                wait_s = 1.0 if is_cloud else 0.35
                try:
                    return bool(self.wait_until(_at_slot, time_out=wait_s, raise_if_not_found=False))
                except TaskDisabledException:
                    raise
                except Exception:
                    return True
            self.next_frame()
            try:
                _, current, _ = self.in_team()
            except Exception:
                return True
            return current == index
        except TaskDisabledException:
            raise
        except Exception as error:
            logger.warning(f'combat axis switch failed slot={slot}: {error}')
            return False

    def run_in_circle_to_find_echo(self, circle_count=3):
        """通过绕圈移动来尝试拾取声骸。

        Args:
            circle_count (int, optional): 绕圈的次数。默认为 3。

        Returns:
            bool: 如果成功拾取到声骸则返回 True, 否则 False。
        """
        directions = ['w', 'a', 's', 'd']
        step = 0.8
        duration = 0.8
        total_index = 0
        for count in range(circle_count):
            logger.debug(f'running first circle_count{circle_count} circle {total_index} duration:{duration}')
            for direction in directions:
                if total_index > 2 and (total_index + 1) % 2 == 0:
                    if not (count == circle_count - 1 and direction == directions[-1]):
                        duration += step

                if self.send_key_and_wait_f(direction, False, time_out=duration, running=True,
                                            target_text=self.absorb_echo_text()):
                    if self.pick_f():
                        return True
                total_index += 1

    def _oldest_switch_target(self, chars):
        chars = [char for char in chars if char is not None]
        if not chars:
            return None
        return min(chars, key=lambda char: (char.last_switch_in_time, char.index))

    def _unbuffed_support_target(self, candidates, allow_healer=True):
        role_order = ('is_healer', 'is_sub_dps') if allow_healer else ('is_sub_dps',)
        for role in role_order:
            target = self._oldest_switch_target([
                char for char in candidates
                if getattr(char, role) and char.buff_time > 0 and not char.has_buff()
            ])
            if target:
                return target
        return None

    def _switch_rule_3_target(self, candidates, allow_healer=True):
        unbuffed_support = self._unbuffed_support_target(candidates, allow_healer)
        if unbuffed_support:
            return unbuffed_support

        main_dps = [char for char in candidates if char.is_main_dps]
        if main_dps:
            return self._oldest_switch_target(main_dps)

        return self._oldest_switch_target(candidates)

    def _target_has_switch_cd(self, char):
        return char.time_elapsed_accounting_for_freeze(char.last_switch_time) <= 1

    def _log_switch_candidate(self, char, priority):
        buff_active = char.has_buff()
        buff_remaining = self._buff_remaining(char) if buff_active else 0
        switch_cd = char.last_switch_time >= 0 and self._target_has_switch_cd(char)
        logger.debug(
            f'switch selection candidate={char} index={char.index} role={char.char_type} '
            f'priority={priority} buff_active={buff_active} buff_remaining={buff_remaining:.2f} '
            f'buff_time={char.buff_time} last_buff_time={char.last_buff_time:.3f} '
            f'switch_cd={switch_cd} last_switch_time={char.last_switch_time:.3f}')

    def _log_switch_choice(self, current_char, target, has_intro, reason):
        logger.info(
            f'switch selection result current={current_char}({current_char.char_type}) '
            f'target={target}({target.char_type}) has_intro={has_intro} reason={reason}')
        return target

    def _buff_remaining(self, char):
        if char.buff_time <= 0 or not char.has_buff():
            return 0
        return max(0, char.buff_time - char.time_elapsed_accounting_for_freeze(char.last_buff_time))

    def _lowest_buff_remaining_target(self, candidates):
        buffers = [char for char in candidates if not char.is_main_dps and char.buff_time > 0]
        if not buffers:
            return None
        return min(buffers, key=lambda char: (self._buff_remaining(char), char.last_switch_in_time, char.index))

    def _unbuffed_non_main_target(self, current_char, candidates):
        if current_char.is_main_dps or current_char.buff_time <= 0:
            return None
        unbuffed_non_main = [
            char for char in candidates
            if not char.is_main_dps and char.buff_time > 0
               and not char.has_buff()
        ]
        return self._oldest_switch_target(unbuffed_non_main)

    def _choose_intro_switch_target(self, candidates):
        unbuffed_support = self._unbuffed_support_target(candidates)
        if unbuffed_support:
            return unbuffed_support

        role_order = ('is_main_dps', 'is_sub_dps', 'is_healer')
        for char_type in role_order:
            target = self._oldest_switch_target([char for char in candidates if getattr(char, char_type)])
            if target:
                return target
        return None

    def _choose_switch_target_by_buff_time(self, current_char, candidates):
        if not candidates:
            return current_char

        if current_char.is_main_dps:
            lowest_buff_remaining = self._lowest_buff_remaining_target(candidates)
            if lowest_buff_remaining:
                return lowest_buff_remaining

        if self._support_chain_limit_reached(current_char):
            main_dps = [char for char in candidates if char.is_main_dps]
            if main_dps:
                return self._oldest_switch_target(main_dps)

        unbuffed_non_main = self._unbuffed_non_main_target(current_char, candidates)
        if unbuffed_non_main:
            return unbuffed_non_main

        if current_char.is_sub_dps or current_char.is_healer:
            main_dps = [char for char in candidates if char.is_main_dps]
            if main_dps:
                return self._oldest_switch_target(main_dps)

        return self._switch_rule_3_target(candidates)

    def _support_chain_limit_reached(self, current_char):
        """True when a support was itself reached by a support-to-support switch without intro.

        Supports only count as buffed after leaving with full concerto. When they keep
        leaving early, unbuffed supports would hand the field to each other and the
        main DPS never gets a turn, so allow one such hand-off and then return.
        """
        return (not current_char.is_main_dps
                and getattr(self, 'support_chain_without_intro', 0) >= MAX_SUPPORT_CHAIN_WITHOUT_INTRO)

    def _record_switch_chain(self, current_char, switch_to, has_intro):
        if has_intro or current_char.is_main_dps or switch_to.is_main_dps:
            self.support_chain_without_intro = 0
        else:
            self.support_chain_without_intro = getattr(self, 'support_chain_without_intro', 0) + 1

    def switchable(self, char):
        """切人时能不能选他。默认都能; 自动矩阵里切不上的人(多半倒了)那一局不再选。"""
        return True

    def _choose_switch_target(self, current_char, has_intro, target_low_con=False):
        candidates = [
            char for char in self.chars
            if char is not None and char != current_char and self.switchable(char)
        ]
        if not candidates:
            return current_char

        prioritized_candidates = []
        locked_healers = []
        for char in candidates:
            switch_priority = char.get_switch_priority(current_char=current_char, has_intro=has_intro,
                                                       target_low_con=target_low_con)
            if char.healer_full_con_switch_locked():
                if switch_priority > SwitchPriority.NO:
                    locked_healers.append(char)
                switch_priority = SwitchPriority.NO
            self._log_switch_candidate(char, switch_priority)
            if switch_priority > SwitchPriority.NO:
                prioritized_candidates.append((switch_priority, char))

        if not prioritized_candidates:
            if locked_healers and (not current_char.is_healer or has_intro):
                target = min(locked_healers, key=lambda char: (
                    char.HEALER_FULL_CON_SWITCH_LOCKOUT
                    - char.time_elapsed_accounting_for_freeze(char.last_full_con_switch_time),
                    char.last_switch_in_time, char.index))
                return self._log_switch_choice(current_char, target, has_intro, 'healer_lockout_fallback')
            return self._log_switch_choice(
                current_char, current_char, has_intro, 'no_candidate_above_no_priority')

        highest_priority = max(priority for priority, _ in prioritized_candidates)
        candidates = [char for priority, char in prioritized_candidates if priority == highest_priority]

        if has_intro:
            if highest_priority >= SwitchPriority.MUST:
                target = self._oldest_switch_target(candidates) or current_char
                return self._log_switch_choice(
                    current_char, target, has_intro, f'priority_{highest_priority}')
            target = self._choose_intro_switch_target(candidates) or current_char
            if target != current_char and not target.is_main_dps and not target.has_buff():
                reason = f'intro_unbuffed_{target.char_type.value.lower()}'
            else:
                reason = 'intro_role_order_main_sub_healer'
            return self._log_switch_choice(current_char, target, has_intro, reason)

        candidates_without_switch_cd = [char for char in candidates if not self._target_has_switch_cd(char)]
        if candidates_without_switch_cd:
            candidates = candidates_without_switch_cd

        chain_limited = self._support_chain_limit_reached(current_char)
        target = self._choose_switch_target_by_buff_time(current_char, candidates)
        if chain_limited and target.is_main_dps:
            reason = 'support_chain_limit_return_to_main_dps'
        elif target != current_char and not target.is_main_dps and not target.has_buff():
            reason = f'unbuffed_{target.char_type.value.lower()}'
        elif current_char.is_main_dps and not target.is_main_dps:
            reason = 'lowest_support_buff_remaining'
        elif not current_char.is_main_dps and target.is_main_dps:
            reason = 'support_buffs_active_return_to_main_dps'
        else:
            if (highest_priority <= SwitchPriority.NORMAL and not has_intro
                    and current_char.is_main_dps and target.is_main_dps
                    and current_char.last_switch_in_time >= 0
                    and current_char.time_elapsed_accounting_for_freeze(current_char.last_switch_in_time) < 2.0):
                return self._log_switch_choice(current_char, current_char, has_intro, 'keep_main_dps_build_concerto')
            reason = 'fallback_role_order'
        return self._log_switch_choice(current_char, target, has_intro, reason)

    def _apply_intro_flags(self, current_char, switch_to, has_intro):
        switch_to.has_intro = has_intro
        switch_to.has_sub_dps_intro = has_intro and current_char.is_sub_dps

    def switch_next_char(self, current_char, post_action=None, free_intro=False, target_low_con=False):
        """切换到下一个最优角色。

        Args:
            current_char (BaseChar): 当前角色对象。
            post_action (callable, optional): 切换后执行的动作 (回调函数)。默认为 None。
            free_intro (bool, optional): 是否强制认为拥有入场技 (通常在协奏值满时)。默认为 False。
            target_low_con (bool, optional): 是否优先切换到协奏值较低的角色。默认为 False。
        """
        has_intro = free_intro
        current_con = 0
        self.update_lib_portrait_icon()
        if not has_intro:
            current_con = current_char.get_current_con()
            if current_con > 0.8 and current_con != 1:
                logger.info(f'switch_next_char current_con {current_con:.2f} almost full, sleep and check again')
                self.sleep(0.05)
                self.next_frame()
                current_con = current_char.get_current_con()
            if current_con == 1:
                has_intro = True

        switch_to = self._choose_switch_target(current_char, has_intro, target_low_con=target_low_con)
        if not switch_to or switch_to == current_char:
            logger.warning(f"{current_char} can't find next char to switch to, performing too fast add a normal attack")
            current_char.continues_normal_attack(0.2)
            return
        self._apply_intro_flags(current_char, switch_to, has_intro)
        logger.info(
            f'switch_next_char {current_char}({current_char.char_type}) -> {switch_to}({switch_to.char_type}) '
            f'has_intro {switch_to.has_intro} has_sub_dps_intro {switch_to.has_sub_dps_intro} '
            f'current_con {current_con}')
        # if self.debug:
        #     self.screenshot(f'switch_next_char_{current_con}')
        from src.char.ShoreKeeper import ShoreKeeper
        last_click = 0
        start = time.time()
        while True:
            in_team, current_index, _ = self.in_team()
            already_switched = in_team and current_index == switch_to.index
            if not already_switched and not (isinstance(switch_to, ShoreKeeper) and has_intro):
                self.check_combat()
            now = time.time()
            if in_team and current_index == current_char.index:
                self.update_lib_portrait_icon()
                if not has_intro and current_char.is_con_full():
                    self.sleep(0.02)
                    if current_char.is_con_full():
                        has_intro = True
                        switch_to = self._choose_switch_target(current_char, has_intro,
                                                               target_low_con=target_low_con)
                        if not switch_to or switch_to == current_char:
                            logger.warning(
                                f"{current_char} can't find next char to switch to after intro "
                                f"refresh, performing too fast add a normal attack")
                            current_char.continues_normal_attack(0.2)
                            return
                        logger.info(
                            f'switch_next_char refreshed target after intro became available: '
                            f'{switch_to}')
                self._apply_intro_flags(current_char, switch_to, has_intro)
                if has_intro:
                    current_char.f_break(check_f_on_switch=True)
            if not already_switched:
                if switch_to.wait_switch():
                    self.click()
                    self.sleep(0.1)
                    continue
                if now - last_click > 0.1:
                    self.send_key(switch_to.index + 1)
                    self.sleep(0.001)
                    last_click = now
                    self.log_debug('switch not detected, send click')
                    self.click()
                    self.sleep(0.001)
                in_team, current_index, _ = self.in_team()
            if not in_team:
                logger.info(f'not in team while switching chars_{current_char}_to_{switch_to} {now - start}')
                # if self.debug:
                #     self.screenshot(f'not in team while switching chars_{current_char}_to_{switch_to} {now - start}')
                # Intro animations can briefly hide the whole party HUD.
                # Wait for it to return before deciding that combat ended.
                if now - start > self.switch_char_time_out:
                    self.raise_not_in_combat(
                        f'switch too long failed chars_{current_char}_to_{switch_to}, {now - start}')
                self.next_frame()
                continue
            if current_index != switch_to.index:
                if now - start > 10:
                    if self.debug:
                        self.screenshot(f'switch_not_detected_{current_char}_to_{switch_to}')
                    self.raise_not_in_combat('failed switch chars')
            else:
                self.in_liberation = False
                if not has_intro:
                    current_char.f_break(check_f_on_switch=True)
                current_char.switch_out(con_full=has_intro)
                switch_to.is_current_char = True
                switch_to.last_switch_in_time = time.time()
                self._record_switch_chain(current_char, switch_to, has_intro)
                if has_intro:
                    current_time = time.time()
                    self.add_freeze_duration(current_time, switch_to.intro_motion_freeze_duration, -100)
                    current_char.last_outro_time = current_time
                break
            self.next_frame()

        if post_action:
            logger.debug(f'post_action {post_action}')
            post_action(switch_to, has_intro)
        logger.info(f'switch_next_char end {(current_char.last_switch_time - start):.3f}s')

    def find_mouse_forte(self):
        return self.find_one('mouse_forte', horizontal_variance=0.025, vertical_variance=0.015, threshold=0.6,
                             frame_processor=binarize_for_matching)

    def find_e_forte(self):
        return self.find_one('e_forte', horizontal_variance=0.025, threshold=0.6,
                             frame_processor=lambda img: binarize_for_matching(img, 220))

    def get_liberation_key(self):
        """获取共鸣解放技能的按键。

        Returns:
            str: 共鸣解放技能的按键字符串。
        """
        return self.key_config['Liberation Key']

    def get_echo_key(self):
        """获取声骸技能的按键。

        Returns:
            str: 声骸技能的按键字符串。
        """
        return self.key_config['Echo Key']

    def get_resonance_key(self):
        """获取共鸣技能的按键。

        Returns:
            str: 共鸣技能的按键字符串。
        """
        return self.key_config['Resonance Key']

    def has_resonance_cd(self):
        """检查共鸣技能是否在冷却中。

        Returns:
            bool: 如果在冷却中则返回 True, 否则 False。
        """
        return self.has_cd('resonance')

    def has_cd(self, box_name, char_index=None):
        """检查指定UI区域是否处于冷却状态 (通过检测特定颜色的点和数字)。

        Args:
            box_name (str): UI区域的名称 (例如 'resonance', 'echo', 'liberation')。

        Returns:
            bool: 如果在冷却中则返回 True, 否则 False。
        """
        return self.get_cd(box_name, char_index) > 0.2

    def get_current_char(self, raise_exception=False) -> BaseChar:
        """获取当前操作的角色对象。

        Args:
            raise_exception (bool, optional): 如果找不到当前角色是否抛出异常。默认为 True。

        Returns:
            BaseChar: 当前角色对象 (`BaseChar`) 或 None。
        """
        for char in self.chars:
            if char and char.is_current_char:
                return char
        if raise_exception and not self.in_team()[0]:
            self.raise_not_in_combat('can find current char!!')
        # self.load_chars()
        return None

    def combat_end(self):
        """战斗结束时调用的清理方法。"""
        current_char = self.get_current_char(raise_exception=False)
        if current_char:
            current_char.on_combat_end(self.chars)
            post_char = self.get_current_char(raise_exception=False)
            if (post_char is not None and post_char is not current_char
                    and getattr(post_char, 'avoid_post_combat_stand', False)):
                post_char.on_combat_end(self.chars)
        for char in self.chars:
            if char:
                char.reset_state()

    def switch_healer(self):
        if self.switch_healer_enabled():
            current_char = self.get_current_char()
            has_healer = any(
                char and char.is_healer
                and not getattr(char, 'avoid_post_combat_stand', False)
                and char.get_switch_priority(current_char=current_char, has_intro=False)
                > SwitchPriority.NO
                for char in self.chars
            )
            if current_char and not current_char.is_healer and has_healer:
                current_char.switch_other_char(allow_auto_combat=True)

    def switch_healer_enabled(self):
        config_task = self
        if not self.owns_switch_healer_config:
            from src.task.AutoCombatTask import AutoCombatTask
            config_task = self.get_task_by_class(AutoCombatTask)
        return bool(config_task and config_task.config.get('Switch to Healer before and after Combat'))

    def sleep_check(self):
        """休眠指定时间, 并在休眠前后检查战斗状态。

        Args:
            timeout (float): 休眠的秒数。
            check_combat (bool, optional): 是否在休眠前检查战斗状态。默认为 True。
        """
        if self._run_delegated_sleep_check():
            return
        if self.skip_combat_check:
            return
        # self.log_debug(f'sleep_check {self._in_combat}')
        if self._in_combat:
            self.next_frame()
            if not self.in_combat():
                self.raise_not_in_combat('sleep check not in combat')

    def detect_team_changed(self, force=False):
        """检查战斗中队伍头像是否已更换（如冥歌海墟上下半自动切队），不直接抛异常。"""
        if getattr(self, '_team_check_in_progress', False):
            return False
        if not getattr(self, '_in_combat', False) or getattr(self, 'in_liberation', False):
            return False
        try:
            if self.frame is None:
                return False
        except Exception:
            return False
        chars = getattr(self, 'chars', None) or ()
        valid_chars = [c for c in chars if c is not None and getattr(c, 'char_name', None) in char_names]
        unknown_slots = [c for c in chars if c is not None and getattr(c, 'char_name', None) not in char_names]
        if len(chars) < 2 or (not valid_chars and not unknown_slots):
            return False
        now = time.monotonic()
        last_check = getattr(self, '_team_check_at', 0.0)
        if not force and now - last_check < self.TEAM_CHECK_INTERVAL:
            return False
        in_team, _, count = self.in_team()
        if not in_team:
            return False
        self._team_check_at = now
        self._team_check_in_progress = True
        try:
            mismatches = []
            resolved_unknown = []
            for i in range(min(count, len(chars))):
                old_char = chars[i]
                if old_char is None:
                    continue
                old_name = getattr(old_char, 'char_name', None)
                box = self.get_box_by_name(f'box_char_{i + 1}')
                if old_name not in char_names:
                    best = self.find_best_match_in_box(box, char_names, threshold=self.TEAM_NEW_CONFIRM_THRESHOLD)
                    if best is not None:
                        new_name = char_dict[best.name]['canonical_name']
                        resolved_unknown.append((i, new_name, float(best.confidence)))
                    continue
                if _find_registered_char(self, box, char_dict[old_name], threshold=self.TEAM_OLD_KEEP_THRESHOLD):
                    continue
                best = self.find_best_match_in_box(box, char_names, threshold=self.TEAM_NEW_CONFIRM_THRESHOLD)
                if best is not None:
                    new_name = char_dict[best.name]['canonical_name']
                    if new_name != old_name:
                        mismatches.append((i, old_name, new_name, float(best.confidence)))

            if resolved_unknown:
                max_conf = max(conf for _, _, conf in resolved_unknown)
                if max_conf >= self.TEAM_SINGLE_SWAP_THRESHOLD:
                    self._team_change_streak = 0
                    self._team_change_sig = None
                    desc = ', '.join(f'{i + 1}:unknown->{new}({conf:.2f})' for i, new, conf in resolved_unknown)
                    logger.info(f'detect_team_changed resolved unknown slot: {desc}')
                    return True
                sig = tuple(('u', i, new) for i, new, _ in resolved_unknown)
                if getattr(self, '_team_change_sig', None) == sig:
                    self._team_change_streak = getattr(self, '_team_change_streak', 0) + 1
                else:
                    self._team_change_sig = sig
                    self._team_change_streak = 1
                if self._team_change_streak >= 2:
                    self._team_change_streak = 0
                    self._team_change_sig = None
                    desc = ', '.join(f'{i + 1}:unknown->{new}({conf:.2f})' for i, new, conf in resolved_unknown)
                    logger.info(f'detect_team_changed resolved unknown slot (2x): {desc}')
                    return True
                self._team_check_at = now - self.TEAM_CHECK_INTERVAL + 0.25
                return False

            if not mismatches:
                self._team_change_streak = 0
                self._team_change_sig = None
                return False
            if len(mismatches) >= 2:
                self._team_change_streak = 0
                self._team_change_sig = None
                desc = ', '.join(f'{i + 1}:{old}->{new}({conf:.2f})' for i, old, new, conf in mismatches)
                logger.info(f'detect_team_changed confirmed multi-slot swap: {desc}')
                return True
            idx, old_name, new_name, conf = mismatches[0]
            if conf >= self.TEAM_SINGLE_SWAP_THRESHOLD:
                sig = ((idx, new_name),)
                if getattr(self, '_team_change_sig', None) == sig:
                    self._team_change_streak = getattr(self, '_team_change_streak', 0) + 1
                else:
                    self._team_change_sig = sig
                    self._team_change_streak = 1
                if self._team_change_streak >= 2:
                    self._team_change_streak = 0
                    self._team_change_sig = None
                    logger.info(f'detect_team_changed confirmed single-slot swap: {idx + 1}:{old_name}->{new_name}({conf:.2f})')
                    return True
                self._team_check_at = now - self.TEAM_CHECK_INTERVAL + 0.25
                return False
            self._team_change_streak = 0
            self._team_change_sig = None
            return False
        finally:
            self._team_check_in_progress = False

    def check_team_changed(self, force=False):
        if not getattr(self, 'auto_refresh_team', False):
            return False
        if self.detect_team_changed(force=force):
            release = getattr(self, 'release_held_inputs', None)
            if callable(release):
                release()
            raise TeamChangedException('team changed')
        return False

    def next_frame(self):
        if not getattr(self, 'in_sleep_check', False):
            self.check_team_changed()
        return super().next_frame()

    def check_combat(self):
        """检查当前是否处于战斗状态, 如果不是则抛出异常。"""
        self.check_team_changed()
        if self.skip_combat_check:
            return
        if self._in_combat and not self.in_combat():
            # if self.debug:
            #     self.screenshot('not_in_combat_calling_check_combat')
            self.raise_not_in_combat('combat check not in combat')

    def set_key(self, key, box):
        current_key = self.key_config.get(key)
        # If the user explicitly configured mouse4, mouse5 or xbutton, never override it
        if current_key and current_key.lower() in ['mouse4', 'mouse5', 'xbutton1', 'xbutton2']:
            return
        best = self.find_best_match_in_box(box, ['t', 'e', 'r', 'q'], threshold=0.7)
        logger.debug(f'set_key best match {key}: {best}')
        if best and best.name != self.key_config[key]:
            self.key_config[key] = best.name
            self.log_info(self.tr('set_key {key} to {name}').format(key=key, name=best.name))

    def has_short_action(self):
        """是否有短动作条"""
        return self.find_one(self.get_target_names()[0], box='target_box_short', threshold=0.6)

    def load_hotkey(self, force=False):
        """加载或自动设置游戏内技能热键。

        Args:
            force (bool, optional): 是否强制重新加载热键。默认为 False。
        """
        if not self.hot_key_verified or force:
            self.hot_key_verified = True
            scale = 1.2
            if not self.has_short_action():
                # self.set_key('Resonance Key', self.get_box_by_name('e').scale(scale))
                self.set_key('Echo Key', self.get_box_by_name('r').scale(scale))
                self.set_key('Liberation Key', self.get_box_by_name('q').scale(scale))
                # self.set_key('Tool Key', self.get_box_by_name('t').scale(scale))

            self.info_set('Liberation Key', self.get_liberation_key())
            # self.info_set('Resonance Key', self.get_resonance_key())
            self.info_set('Echo Key', self.get_echo_key())
            # self.info_set('Tool Key', self.key_config['Tool Key'])
        return self.key_config

    def has_char(self, char_cls):
        target_name = getattr(char_cls, '__name__', None)
        for char in self.chars:
            if char is None:
                continue
            if isinstance(char, char_cls):
                return char
            # 工坊自定义角色继承 BaseChar 而非内置子类，按规范类名匹配以保持队友联动生效
            if target_name and type(char).__name__ == target_name:
                return char
        return None

    def load_chars(self):
        """加载队伍中的角色信息。"""
        self.load_hotkey()
        in_team, current_index, count = self.in_team()
        if not in_team:
            return
        previous_char_identity = self._char_identity(self.chars)
        old_chars = list(self.chars)
        # self.log_info('load chars')
        self.chars[0] = get_char_by_pos(self, self.get_box_by_name('box_char_1'), 0, safe_get(self.chars, 0))
        self.chars[1] = get_char_by_pos(self, self.get_box_by_name('box_char_2'), 1, safe_get(self.chars, 1))

        if count == 3:
            new_char = get_char_by_pos(self, self.get_box_by_name('box_char_3'), 2, safe_get(self.chars, 2))
            if len(self.chars) == 2:
                self.chars.append(new_char)
            else:
                self.chars[2] = new_char
        else:
            if len(self.chars) == 3:
                self.chars = self.chars[:2]
                logger.info(f'team size changed to 2')

        self._drop_doubted_chars(old_chars)

        # 完整识别三人队伍后应用工坊/自定义队伍角色类
        try:
            apply_team_char_classes(self, self.chars)
        except Exception as exc:
            logger.warning(f'apply_team_char_classes skipped: {exc}')

        self._record_current_team_for_account()

        for char in self.chars:
            if char is not None:
                char.reset_state()
                if char.index == current_index:
                    char.is_current_char = True
                else:
                    char.is_current_char = False
        self.combat_start = time.time()
        self.support_chain_without_intro = 0
        if len(self.chars) >= 2:
            if self._char_identity(self.chars) != previous_char_identity:
                translated_names = []
                for c in self.chars:
                    if c is not None:
                        if hasattr(c, 'ensure_display_form'):
                            c.ensure_display_form()
                        official_name = getattr(c, 'display_name', None) or mismatched_names.get(
                            c.name, c.name
                        )
                        # 单元测试时 self._app 为 None，此时不进行翻译，直接回传原名
                        translated_name = self.tr(official_name) if getattr(self, '_app', None) is not None else official_name
                        translated_names.append(translated_name)
                self.info_set('Chars', ', '.join(translated_names))
                for c in self.chars:
                    if c is not None:
                        self.log_info(self.tr('loaded chars success {c} {confidence}').format(c=c, confidence=c.confidence))
            return True

    def _record_current_team_for_account(self):
        """静默记录当前账号识别到的 3 人配队，供队伍轴界面按当前配队推荐（绝不影响战斗）。"""
        try:
            chars = list(getattr(self, 'chars', None) or [])
            if len(chars) != 3 or any(c is None for c in chars):
                return
            names = [type(c).__name__ for c in chars]
            if any(not n or n == 'BaseChar' for n in names):
                return
            key = tuple(sorted(names, key=str.casefold))
            if getattr(self, '_last_recorded_team', None) == key:
                return
            account_key = ''
            try:
                from src.endgame.accounts import resolve_task_account
                account_key = str(resolve_task_account(self) or '').strip()
            except Exception:
                account_key = ''
            from src.endgame.paths import config_dir
            from src.task.account.AccountProfileStore import AccountProfileStore
            AccountProfileStore(config_dir()).record_current_team(account_key, names)
            self._last_recorded_team = key
        except Exception as exc:
            logger.debug(f'record current team skipped: {exc}')

    def _drop_doubted_chars(self, old_chars):
        """别的位置明显换了人(分够高)就是换了队: 拿不准、先留着原来的人的那几格, 按这一帧最像的认。"""
        pairs = [(old, new) for old, new in zip(old_chars, self.chars) if old is not None and new is not None]
        if not any(new.char_name in char_names and new.char_name != old.char_name and new.confidence >= DOUBT_SCORE
                   for old, new in pairs):
            return
        for index, char in enumerate(self.chars):
            if getattr(char, 'slot_doubt', None):
                self.chars[index] = get_char_by_pos(self, self.get_box_by_name(f'box_char_{index + 1}'), index, None)

    @staticmethod
    def _char_identity(chars):
        return tuple((char.char_name, char.name) if char is not None else None for char in chars)

    @staticmethod
    def should_update(the_char, old_char):
        """判断是否应该更新角色对象 (例如, 识别到新角色或角色类型变化)。

        Args:
            the_char (BaseChar): 新的角色对象。
            old_char (BaseChar): 旧的角色对象。

        Returns:
            bool: 如果需要更新则返回 True, 否则 False。
        """
        return (type(the_char) is BaseChar and old_char is None) or (
                type(the_char) is not BaseChar and old_char != the_char)

    def box_resonance(self):
        """获取共鸣技能冷却UI区域的盒子对象。

        Returns:
            Box: 盒子对象。
        """
        return self.get_box_by_name('box_resonance_cd')

    def get_resonance_cd_percentage(self):
        """获取共鸣技能冷却UI区域白色像素百分比。

        Returns:
            float: 白色像素百分比。
        """
        return self.calculate_color_percentage(white_color, self.get_box_by_name('box_resonance_cd'))

    def get_resonance_percentage(self):
        """获取共鸣技能UI区域可用状态的白色像素百分比。

        Returns:
            float: 白色像素百分比。
        """
        return self.calculate_color_percentage(white_color, self.get_box_by_name('box_resonance'))

    def is_con_full(self):
        """检查当前角色的协奏值是否已满。

        Returns:
            bool: 如果协奏值已满则返回 True, 否则 False。
        """
        return self.get_current_con() == 1

    def _ensure_ring_index(self):
        """确保当前角色协奏值环的颜色索引已识别。

        Returns:
            int: 协奏值环的颜色索引。
        """
        if self.get_current_char().ring_index < 0:
            box = self.get_con_box()

            best_index = 0
            best_percentage = 0
            for i in range(len(con_colors)):
                percent = self.calculate_color_percentage(con_colors[i], box)
                if percent > best_percentage:
                    best_percentage = percent
                    best_index = i
            self.get_current_char().ring_index = best_index
            self.log_debug(
                f'_ensure_ring_index {self.get_current_char()} to {self.get_current_char().ring_index} {con_templates[best_index]}')
        return self.get_current_char().ring_index

    def get_con_box(self):
        """获取协奏值能量环的UI区域盒子对象。

        Returns:
            Box: 盒子对象。
        """
        return self.box_of_screen_scaled(3840, 2160, 1431, 1942, 1557, 2068, name='con_full',
                                         hcenter=True)

    def get_current_con(self):
        """获取当前角色的协奏值百分比。

        The concerto bar is a coloured arc on a grey track. It does not fill as a
        single clockwise sweep, so the value is the share of the ring's angle
        covered by element-coloured pixels. This needs no per-resolution
        calibration and counts short arcs that a minimum-area filter would drop.

        Returns:
            float: 协奏值百分比 (0.0 到 1.0)。只有整圈都被覆盖时才返回 1。
        """
        box = self.get_con_box()
        target_index = self._ensure_ring_index()
        percent = self.measure_con_arc(box.crop_frame(self.frame), target_index)
        box.confidence = percent
        self.draw_boxes(f'is_con_full_{self}', box)
        return percent

    # 保持单层显式 staticmethod(_cached_con_polar_grid)，避免 Cython 在类体内把
    # @staticmethod + @lru_cache 叠放顺序反转而触发多传 self 的 TypeError。
    _con_polar_grid = staticmethod(_cached_con_polar_grid)

    def measure_con_arc(self, image, ring_index):
        """Return the fraction (0..1) of the concerto ring covered by its element colour.

        Args:
            image (numpy.ndarray): BGR crop of the con box (``get_con_box``).
            ring_index (int): Index into ``con_colors`` / ``Elements``.
        """
        if image is None or image.size == 0 or ring_index < 0:
            return 0
        h, w = image.shape[:2]
        if h < CON_REFERENCE_HEIGHT:
            # Below 1080p the band is too thin to put enough pixels in every bin,
            # so a full ring would never read as full.
            scale = CON_REFERENCE_HEIGHT / h
            image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
            h, w = image.shape[:2]
        band, angle_bins = self._con_polar_grid(h, w)
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        hue_diff = np.abs(hsv[..., 0].astype(np.int16) - con_hues[ring_index])
        hue_diff = np.minimum(hue_diff, 180 - hue_diff)
        mask = (band & (hue_diff <= CON_HUE_TOLERANCE) & (hsv[..., 1] >= CON_MIN_SATURATION)
                & (hsv[..., 2] >= CON_MIN_VALUE))
        counts = np.bincount(angle_bins[mask], minlength=CON_ANGLE_BINS)
        # CON_MIN_PIXELS_PER_BIN (=3) was calibrated for 1080p (h=63); at 900p/720p
        # bins contain only ~5-6 ring pixels so full rings drop to 0.89-0.94.
        min_pixels = max(1, (h * CON_MIN_PIXELS_PER_BIN) // 63)
        covered = counts >= min_pixels
        if covered.all():
            return 1
        if not covered.any():
            return 0
        # Bridge single-bin gaps left by the white tick marks crossing the ring.
        bridged = covered.copy()
        for i in range(CON_ANGLE_BINS):
            if not covered[i] and covered[i - 1] and covered[(i + 1) % CON_ANGLE_BINS]:
                bridged[i] = True
        if bridged.all():
            return 1
        return min(float(bridged.sum()) / CON_ANGLE_BINS, 0.99)

    def update_lib_portrait_icon(self):
        # self.ensure_con_lib_boxes()
        for i in range(len(self.chars)):
            char_index = i + 1
            char = self.chars[i]
            if char is None:
                continue
            if not char.is_current_char and char.ring_index >= 0 and not char._liberation_available:
                box = self.get_box_by_name("lib_mark_char_{}".format(char_index))
                match = self.find_one(lib_ready_templates[char.ring_index], box=box, threshold=0.8)
                if match:
                    char._liberation_available = True
                    self.log_debug('checking liberation_available by template {} {}'.format(char, match))
                    # self.screenshot('liberation_available_{}_{}_{}'.format(char, match.name, match.confidence))


white_color = {  # 用于检测UI元素可用状态的白色颜色范围。
    'r': (253, 255),  # Red range
    'g': (253, 255),  # Green range
    'b': (253, 255)  # Blue range
}

con_colors = [  # 不同角色属性的协奏值能量环的颜色范围列表。
    {
        'r': (205, 235),
        'g': (190, 222),  # for yellow spectro
        'b': (90, 130)
    },
    {
        'r': (150, 190),  # Red range
        'g': (95, 140),  # Green range for purple electric
        'b': (210, 249)  # Blue range
    },
    {
        'r': (200, 230),  # Red range
        'g': (100, 130),  # Green range    for red fire
        'b': (75, 105)  # Blue range
    },
    {
        'r': (60, 95),  # Red range
        'g': (150, 180),  # Green range    for blue ice
        'b': (210, 245)  # Blue range
    },
    {
        'r': (70, 110),  # Red range
        'g': (215, 250),  # Green range    for green wind
        'b': (155, 190)  # Blue range
    },
    {
        'r': (190, 220),  # Red range
        'g': (65, 105),  # Green range    for havoc
        'b': (145, 175)  # Blue range
    }
]

def _con_color_hue(color_range):
    center = np.uint8([[[sum(color_range['b']) // 2, sum(color_range['g']) // 2, sum(color_range['r']) // 2]]])
    return int(cv2.cvtColor(center, cv2.COLOR_BGR2HSV)[0, 0, 0])


con_hues = [_con_color_hue(color_range) for color_range in con_colors]  # OpenCV hue (0-179) per element
MAX_SUPPORT_CHAIN_WITHOUT_INTRO = 1  # support-to-support switches without intro before returning to main DPS
CON_RING_INNER_RATIO = 0.35119  # ring band radius as a fraction of the con box height
CON_RING_OUTER_RATIO = 0.42261
CON_ANGLE_BINS = 72  # 5 degrees per bin
CON_HUE_TOLERANCE = 8
CON_MIN_SATURATION = 100  # filled arc ~130-160; the empty grey track is ~40-65
CON_MIN_VALUE = 170  # filled arc ~215-235; the empty track is ~120-170
CON_MIN_PIXELS_PER_BIN = 3
CON_REFERENCE_HEIGHT = 63  # con box height at 1080p, where the values above were calibrated

con_templates = [  # 协奏值能量环的模板名称列表 (对应 `con_colors`)。
    'con_spectro',
    'con_electric',
    'con_fire',
    'con_ice',
    'con_wind',
    'con_havoc',
]

lib_ready_templates = [  # 头像右边大招可用对号
    'lib_ready_spectro',  # 3
    'lib_ready_electric',  # 3
    'lib_ready_fire',  # 2
    'lib_ready_ice',  # 2
    'lib_ready_wind',  # 1
    'lib_ready_havoc',  # 3
]

con_full_templates = [  # 头像右边表示当前角色 协奏满
    'con_full_spectro',  # 3
    'con_full_electric',  # 3
    'con_full_fire',  # 2
    'con_full_ice',  # 2
    'con_full_wind',  # 1
    'con_full_havoc',  # 3
]


def convert_cd(text):
    """
    Strips a string to only keep the first part that matches the regex pattern.
    Args:
      text: The input string.
      pattern: The regex pattern to match.
    Returns:
      The first matching substring, or None if no match is found.
    """
    try:
        return float(text.name)
    except ValueError:
        match = re.search(cd_regex, text.name)
        if match:
            return float(match.group(0))
        else:
            return 1


# 兼容 shim: 本地 FarmEchoTask 从 BaseCombatTask import white_color, 上游已无此符号。
white_color = {  # 用于检测UI元素可用状态的白色颜色范围。
    'r': (253, 255),  # Red range
    'g': (253, 255),  # Green range
    'b': (253, 255)  # Blue range
}
