import re
import cv2
import time

import numpy as np

from Mon import FinishedException, Logger, TaskDisabledException, WaitFailedException, color_range_to_bound
from src.task import boss_picker
from src.task.BaseWWTask import FIELD_BOSS_COUNT, TEAM_SCREEN_FEATURES
from src.task.BaseCombatTask import (
    BaseCombatTask, CharDeadException, CharRevivedException, ClaimRewardException,
    white_color,
)
from src.task.DomainTask import AUTO_LATEST_DOMAIN_KEY, DomainNotFoundException
from src.task.WWOneTimeTask import WWOneTimeTask
from Mon import find_boxes_by_name
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)
DIRECT_REALM = object()
DIRECT_WORLD = object()

_CLAIM_COST_RE = re.compile(r'领取奖励需消耗\s*(\d+)\s*点结晶波片')
_WEEKLY_ZERO_RE = re.compile(r'本周剩余可收取次数[:：]?\s*0\s*/\s*\d+')
_WEEKLY_CLAIMS_RE = re.compile(
    r'(?:(?:本[周週]|剩[余餘]|可收取|次[数數]|Weekly|Reward|Claims?|Attempts?|Remaining)[^0-9\r\n]{0,24})'
    r'(\d+)\s*/\s*(\d+)',
    re.IGNORECASE,
)
_DOUBLE_CLAIM_RE = re.compile(r'双倍|雙倍|Double|\b120\b|2x', re.IGNORECASE)
_BOSS_LEVEL_CHOICE_RE = re.compile(r'\b(?:40|50|60|70|80|90|100)\b')
_SOLO_CHALLENGE_BTN_RE = re.compile(r'单人挑[战戰]|單人挑[戰]|Solo\s*Challenge', re.IGNORECASE)
_RESULT_REMAINING_RE = re.compile(r'(?:剩[余餘]|Remaining)\s*[:：]?\s*(\d+)', re.IGNORECASE)
_BOSS_CLAIM_COST = 60


class _WeeklyClaimsExhausted(Exception):
    """本周战歌重奏可领奖次数已用尽。"""


class RealmRestartError(WaitFailedException):
    """副本内重新挑战或找怪失败；禁止云游戏自动重启浏览器。"""
    no_cloud_restart = True


def _cloud_auto_restart_enabled(task):
    """是否允许在云鸣潮刷 4C 出错时自动重启浏览器并从头重跑。"""
    try:
        # DailyTask can call this task inline. Never restart its browser.
        if getattr(getattr(task, 'executor', None), 'current_task', task) is not task:
            return False
        teleport = getattr(task, 'teleport_to_boss_enabled', None)
        is_browser = getattr(task, 'is_browser', None)
        if not (teleport and teleport() and is_browser and is_browser()):
            return False
        from src.cloud_restart import restart_limit
        return restart_limit(task) > 0
    except Exception as error:
        logger.debug(f'farm 4c cloud restart check failed: {error}')
        return False


class _NoClaimableReward(Exception):
    """进入副本前提示无法获取奖励。"""


class _CombatResumedDuringClaim(Exception):
    """战后或等领奖阶段检测到仍在战斗，需要重新打完。"""


class FarmEchoTask(WWOneTimeTask, BaseCombatTask):
    owns_switch_healer_config = True
    # 这几个的重开流程要开地图传送/走去宝箱按 F, 只在大世界里走得通; 副本里会反复弹领奖窗、找不到首领停掉
    WORLD_RESTART_BOSSES = ('Fallacy of No Return', 'Fenrico', 'Nameless Explorer')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.description = "Click Start after Entering Dungeon or Teleporting to The Boss"
        self.name = "🌀 Farm 4C Echo in Dungeon/World"
        self.icon = task_icon('boss')
        self.group_name = 'Daily Activities'
        self.group_icon = task_icon('category-daily')
        from src.task.routine import RoutineCatalog as catalog
        weekly_names = catalog.weekly_display_names()
        weekly_options = [catalog.BY_SERIAL_OPTION, catalog.AUTO_LATEST_OPTION, *weekly_names]
        self.default_config.update({
            'Teleport to Boss': 'No',
            'Boss Level': "80",
            'Boss': 'Other',
            'Repeat Farm Count': 10000,
            'Combat Wait Time': 0,
            'Echo Pickup Method': 'Walk',
            'Use Liberation': True,
            'Switch to Healer before and after Combat': True,
            'Weekly Boss Selection': catalog.BY_SERIAL_OPTION,
            'Which Weekly Boss to Teleport': 1,
            'Auto Select Latest Weekly Boss': False,
            'Which Boss Challenge to Teleport': 1,
            **dict.fromkeys(boss_picker.IDS.values(), 0),  # 0 keeps selection by number.
            'Which Special Nightmare to Teleport': 1,
            'Cloud Error Restarts': '0',
            'Skip Echo Absorb': False,
        })
        self.config_description.update({
            'Boss': 'Select boss profile (includes Combat Wait Time)',
            'Teleport to Boss': 'Teleport to Boss in F2 Menu',
            'Boss Level': "Choose the Lowest that Drop a Echo",
            'Combat Wait Time': 'Wait time before each combat (seconds), overrides Boss profile if set',
            'Use Liberation': 'Do not use Liberation to Save Time',
            'Switch to Healer before and after Combat': 'Better Chance to Keep Character Alive',
            'Weekly Boss Selection': '按编号 / 自动 / 指定战歌重奏 BOSS；选「自动」将选择最新可直接挑战的周本。',
            'Which Weekly Boss to Teleport': 'From Top to Bottom, Starting with 1',
            'Auto Select Latest Weekly Boss': '即使未将战歌重奏设为「自动」，开启后也会从上往下选择最新可直接挑战的战歌重奏副本（跳过未开图区域），适配多账号开图差异。',
            'Which Boss Challenge to Teleport': 'From Top to Bottom, Starting with 1',
            'Which Special Nightmare to Teleport': 'From Top to Bottom, Starting with 1',
            'Cloud Error Restarts': 'Cloud game only: how many times the browser may restart after a freeze, '
                                    'a disconnect or a screen that keeps timing out, before the task stops. '
                                    '0 keeps the old behaviour (no restart). Entering the cloud game again can '
                                    'queue or use play time, so this is off by default.',
            'Skip Echo Absorb': 'Skip automatic Echo absorption after defeating the boss (useful when farming materials or testing rotations).',
        })
        self.find_echo_method = ['Yolo', 'Run in Circle', 'Walk']
        self.config_type['Teleport to Boss'] = {'type': "drop_down",
                                                'options': ['No', 'Weekly Challenge',
                                                            'Boss Challenge', 'Special Nightmare'],
                                                'sub_configs': {
                                                    'Weekly Challenge': [
                                                        'Weekly Boss Selection',
                                                        'Auto Select Latest Weekly Boss',
                                                        'Boss Level',
                                                    ],
                                                    'Boss Challenge': ['Which Boss Challenge to Teleport',
                                                                       'Boss Level'],
                                                    'Special Nightmare': ['Which Special Nightmare to Teleport',
                                                                          'Boss Level'],
                                                }}
        self.config_type['Weekly Boss Selection'] = {
            'type': 'drop_down',
            'options': weekly_options,
            'option_icons': catalog.weekly_boss_icons(),
            'option_labels': catalog.weekly_boss_labels(),
            'sub_configs': {
                catalog.BY_SERIAL_OPTION: ['Which Weekly Boss to Teleport'],
                **{opt: [] for opt in (catalog.AUTO_LATEST_OPTION, *weekly_names)},
            },
        }
        self.config_type['Boss Level'] = {'type': "drop_down", 'options': ['50', '60', '70', '80', '90'], }
        self.config_type['Echo Pickup Method'] = {'type': "drop_down", 'options': self.find_echo_method}
        self.config_type['Cloud Error Restarts'] = {'type': "drop_down", 'options': ['0', '1', '3', '5']}
        self.boss_list = ['Other', 'Hyvatia', 'Fallacy of No Return', 'Sentry Construct', 'Lorelei', 'Lioness of Glory',
                          'Nightmare: Hecate', 'Fenrico', 'Nameless Explorer']
        self.config_type['Boss'] = {'type': "drop_down", 'options': self.boss_list}
        from src.task.routine import RoutineCatalog as catalog
        self.combat_end_condition = self.find_echos
        self.total_weekly_number = len(catalog.weekly_entries())
        self.total_boss_number = len(catalog.boss_challenges())
        # F2 Nightmare Purification list: nightmare nests, then special nightmares
        self.nightmare_structure = [5, 10]
        self.add_exit_after_config()
        self._has_treasure = False
        self._in_realm = False
        self._farm_start_time = time.time()
        self.last_night_change = 0
        self.aim_boss = None
        self.combat_wait_time = 0
        self.set_night = False
        self.bypass_end_wait = False
        self._teleport_walk_result = None
        self._just_entered_boss_realm = False
        self.boss_dict = {
            '伪作的神王': {'name': r'伪作的神王'},
            '异构武装': {'name': r'(异构武装|加尔古耶)', 'set_combat_wait': 5},
            '荣耀狮像': {'name': r'(狮像|亚狮诺索)', 'set_combat_wait': 5},
            '罗蕾莱': {'name': r'(罗蕾莱|夜之女皇)', 'set_night': True},
        }
        self.is_revived = False
        self._claim_rewards = False
        self._weekly_claims_exhausted = False
        self._last_claim_completed_quota = False
        self._known_weekly_remaining = None
        self._known_weekly_cap = None

    def on_combat_check(self):
        if not self._in_realm:
            if getattr(self, '_claim_rewards', False):
                self.incr_drop(self.pick_echo())
            else:
                self.incr_drop(self.pick_f(handle_claim=True))
        self.in_realm_check(20)
        return True

    def _unbuffed_non_main_target(self, current_char, candidates):
        # 刷声骸以主C输出为主：奶没带变奏时不去切另一个没增益的奶，直接回主C
        if current_char.is_healer:
            candidates = [char for char in candidates if not char.is_healer]
        return super()._unbuffed_non_main_target(current_char, candidates)

    def revive_action(self):
        if self._in_realm:
            # 副本内只有开启传送才能回到 boss，此时先退本回血，由 do_run 重新传送
            if not self.teleport_to_boss_enabled():
                return False
            return super().revive_action()
        try:
            self.close_revive_popup()
            self.teleport_to_heal()
            self.run_until(lambda: False, 's', 1, running=True)
            self.teleport_to_nearest_boss()
            self.sleep(0.5)
            self.run_until(lambda: self.in_combat() or self.find_treasure_icon(), 'w', time_out=12, running=True,
                           target=True)
            self.execute_treasure_hunt()
        except (TaskDisabledException, FinishedException):
            raise
        except Exception as error:
            logger.error('Open-world boss recovery failed', error)
            return False
        self.is_revived = True
        return True

    def post_init(self):
        super().post_init()
        try:
            locale = self.executor.locale
            language = locale.name() if hasattr(locale, 'name') else str(locale)
            if language == 'zh_CN' or self.game_lang == 'zh_CN' or any(
                    self.config.get(key) for key in boss_picker.IDS.values()):
                boss_picker.install_ui(self)
        except (ImportError, AttributeError) as exc:
            logger.info(f'Boss portrait editor unavailable: {exc}')

    def _boss_profile(self):
        if self._portrait_target:
            mode, _, name, _ = self._portrait_target
            return boss_picker.PROFILES.get(name, 'Other') if mode == boss_picker.FIELD else 'Other'
        return self.config.get('Boss')

    def _teleport_mode(self):
        if self._portrait_target:
            return self._portrait_target[0]
        return self.config.get('Teleport to Boss', 'No')

    _portrait_target = None

    def run(self, retries=3):
        if _cloud_auto_restart_enabled(self):
            from src.cloud_restart import run_with_cloud_restart
            self.log_info('cloud game: on error the browser will restart and teleport back to the boss')
            return run_with_cloud_restart(self, lambda: self.farm_once(retries),
                                          name=getattr(self, 'name', None))
        return self.farm_once(retries)

    def farm_once(self, retries=3):
        self.aim_boss = None
        self._known_weekly_remaining = None
        self._known_weekly_cap = None
        # 一条龙调用也需设置计时；领奖重试保留本次会话状态。
        if not self.info.get('Echo Count'):
            self.start_time = time.time()
        WWOneTimeTask.run(self)
        self.use_liberation = self.config.get('Use Liberation')
        for attempt in range(retries + 1):
            try:
                return self.do_run()
            except TaskDisabledException:
                raise
            except Exception as e:
                logger.error('farm 4c error, try handle monthly card', e)
                if attempt >= retries or not (self.handle_claim_button() or self.handle_monthly_card()
                                              or self.handle_cloud_disconnect()):
                    raise

    def do_run(self, max_recovery_retries=3):
        target = boss_picker.selected(self.config)
        if target and self.game_lang != 'zh_CN':
            raise RuntimeError('F2 portrait matching requires a Simplified Chinese game client')
        self._portrait_target = target
        try:
            self.aim_boss = None
            return self._farm_rounds(max_recovery_retries)
        finally:
            self._portrait_target = None

    def _farm_rounds(self, max_recovery_retries=3):
        count = 0
        recovery_retries = 0
        self.realm_entry_at_heal_point = False
        self._in_realm = self.in_realm()
        self.manage_boss_parameters()
        self.log_info(self.tr('in_realm: {_in_realm}').format(_in_realm=self._in_realm))
        self._farm_start_time = time.time()
        self._has_treasure = False
        self.is_revived = False
        self.init_parameters()
        if self.teleport_to_boss_enabled():
            self.teleport_to_configured_boss_and_prepare()
        while count < self.config.get("Repeat Farm Count", 0):
            round_start_count = count
            try:
                self.in_realm_check(60)
                self.log_debug(f'start farming {count} {self._in_realm}')
                if not self.is_revived:
                    self.manage_boss_interactions()
                else:
                    self.is_revived = False
                if self._just_entered_boss_realm:
                    self._just_entered_boss_realm = False
                elif not self.in_combat():
                    if self._in_realm and not self.in_world():
                        self.send_key('esc', after_sleep=0.5)
                        self.wait_click_feature('claim_cancel_button_hcenter_vcenter', relative_x=2,
                                                raise_if_not_found=True,
                                                post_action=lambda: self.send_key('esc', after_sleep=1),
                                                settle_time=1)
                        self.wait_in_team_and_world(time_out=120)
                        self.sleep(0.1)
                    else:
                        if self._has_treasure:
                            self.wait_until(
                                lambda: self.find_treasure_icon() or self.in_combat(
                                    target=True) or self.find_f_with_text(),
                                time_out=5, raise_if_not_found=False)
                        if not self.in_combat():
                            self.log_info(self.tr('not in combat try click restart'))
                            if self.walk_to_treasure_and_restart():
                                self.handle_boss_restart_after_treasure()
                            else:
                                self.scroll_and_click_buttons()

                count += 1
                self.log_info(self.tr('start wait in combat'))
                if not self._in_realm and not self._has_treasure and not self.in_combat():
                    self.go_to_boss_minimap()
                    self.execute_treasure_hunt()

                self.sleep(self.combat_wait_time)
                self.log_info(self.tr('combat_wait_time: {combat_wait_time}').format(combat_wait_time=self.combat_wait_time))
                self.check_boss_name()

                self.combat_once(wait_combat_time=5, raise_if_not_found=False)

                dropped = self._pickup_boss_echo(default_method='Yolo')
                if count < self.config.get("Repeat Farm Count", 0) and self.should_esc_rechallenge_after_pickup():
                    self.esc_rechallenge_after_pickup()
                if not self.bypass_end_wait:
                    if dropped and not self._has_treasure:
                        self.wait_until(self.in_combat, raise_if_not_found=False, time_out=5)
                    else:
                        self.wait_until(self.in_combat, raise_if_not_found=False, time_out=1)
            except CharRevivedException:
                if not self.is_revived and not self.teleport_to_boss_enabled():
                    raise
                recovery_retries += 1
                if recovery_retries >= max_recovery_retries:
                    self.log_info(self.tr('farm 4c: exceeded recovery retries ({max_recovery_retries}), stop farming').format(max_recovery_retries=max_recovery_retries),
                                  notify=True)
                    return
                count = round_start_count  # 死亡那一轮不计入刷取次数
                if self.is_revived:
                    continue
                self.log_info(self.tr('farm 4c: death recovered, teleport to boss again'))
                self.realm_entry_at_heal_point = True  # 恢复后站在信标上; 走大世界进本时会被重置
                self.teleport_to_configured_boss_and_prepare()
                continue
            except (TaskDisabledException, CharDeadException):
                raise
            except Exception as e:
                if self.should_reteleport_after_farm_exception():
                    recovery_retries += 1
                    if recovery_retries >= max_recovery_retries:
                        self.log_error(self.tr('farm 4c: exceeded recovery retries ({max_recovery_retries}), stop farming').format(
                            max_recovery_retries=max_recovery_retries), e)
                        raise
                    self.log_error(self.tr('Farm failed after walking into boss combat, teleporting again'), e)
                    self.is_revived = False
                    self.teleport_to_configured_boss_and_prepare()
                    continue
                raise

    def _pickup_boss_echo(self, default_method='Walk'):
        """战后先尝试寻找并吸收掉落声骸（刷 4C 与领奖模式共用）。"""
        if not getattr(self, '_claim_rewards', False) and self.config.get('Skip Echo Absorb', False):
            logger.info('Skip Echo Absorb enabled; skipping post-combat echo pickup')
            return False
        dropped = False
        if self.pick_echo():
            logger.info('farm echo on the face')
            dropped = True
        elif (
            getattr(getattr(self, 'executor', None), 'method', None) is not None
            or 'middle_click' in getattr(self, '__dict__', {})
        ):
            self.middle_click(after_sleep=0.2)
            method = self.config.get('Echo Pickup Method', default_method)
            if method == 'Yolo':
                dropped = self.yolo_find_echo(
                    turn=self._in_realm, use_color=False,
                    time_out=self.yolo_time_out, threshold=self.yolo_threshold,
                )[0]
                logger.info(f'farm echo yolo find {dropped}')
            elif method == 'Run in Circle':
                dropped = self.run_in_circle_to_find_echo(circle_count=2)
                logger.info(f'farm echo walk_circle_find_echo {dropped}')
            else:
                dropped = self._walk_for_farm_echo()
                logger.info(f'farm echo walk_find_echo {dropped}')
        self.incr_drop(dropped)
        return dropped

    def _walk_for_farm_echo(self):
        if not self._in_realm or self._boss_profile() != 'Fenrico':
            return self.walk_find_echo()
        target = self.absorb_echo_text()
        if target is None:
            return self.walk_find_echo()

        deadline = time.monotonic() + 10

        def check():
            if time.monotonic() >= deadline:
                return 'timeout'
            if self.in_combat():
                return 'combat'
            if self.find_f_with_text(target_text=target):
                return 'absorb'

        def wait(seconds):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return 'timeout'
            return self.wait_until(check, time_out=min(seconds, remaining), settle_time=0)

        for key, seconds in (('w', 7), ('s', 2)):
            state = check()
            if not state and time.monotonic() < deadline:
                logger.info(f'Fenrico: searching for Absorb, {key} for up to {seconds}s')
                self.send_key_down(key)
                try:
                    state = wait(seconds)
                finally:
                    try:
                        self.send_key_up(key)
                    except TaskDisabledException:
                        self.executor.interaction.send_key_up(key)
                        raise
            if state not in ('combat', 'timeout'):
                state = wait(.5)
            if state == 'combat':
                logger.info('Fenrico: back in combat, stop searching')
                return False
            if state == 'timeout' or time.monotonic() >= deadline:
                break
            if state == 'absorb':
                self.send_key('f')
                if not self.handle_claim_button():
                    return True
        logger.info('Fenrico: no Echo collected within the search window')
        return False

    def should_esc_rechallenge_after_pickup(self):
        """4C realm runs use ESC -> Rechallenge after pickup; Special Nightmare, Lady of the Sea and claim runs do not."""
        if getattr(self, '_claim_rewards', False):
            return False
        if not getattr(self, '_in_realm', False):
            return False
        if getattr(self, 'treat_as_not_in_realm', False):
            return False
        if getattr(self, '_executor', None) is None and 'wait_until' not in getattr(self, '__dict__', {}):
            return False
        if self._teleport_mode() == 'Special Nightmare':
            return False
        if hasattr(self, '_boss_profile') and self._boss_profile() == 'Lady of the Sea':
            return False
        return True

    def _find_rechallenge_text(self):
        from src.task.BaseWWTask import BaseWWTask
        try:
            matcher = getattr(self, 'ocr_match_with_invert', None)
            pattern = BaseWWTask.RECHALLENGE_TEXT
            if callable(matcher):
                found = matcher(
                    box=self.box_of_screen(0.08, 0.12, 0.95, 0.95, name='esc_rechallenge_area'),
                    match=pattern,
                    name='esc_rechallenge_text',
                ) or []
            else:
                found = self.ocr(
                    box=self.box_of_screen(0.08, 0.12, 0.95, 0.95, name='esc_rechallenge_area'),
                    match=pattern,
                    name='esc_rechallenge_text',
                ) or []
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_debug(f'rechallenge OCR failed: {error}')
            found = []
        return found[0] if found else None

    def esc_rechallenge_after_pickup(self):
        """Press ESC and click Rechallenge after combat + pickup in a 4C realm."""
        if not self.should_esc_rechallenge_after_pickup():
            return False
        if self.in_combat():
            self.wait_until(lambda: not self.in_combat(), raise_if_not_found=False, time_out=3)
        if self.in_combat():
            self.log_warning('esc rechallenge skipped: still in combat')
            return False
        sent_esc = False
        box = self._find_rechallenge_text()
        if box is None:
            self.log_info('after pickup: send ESC for rechallenge')
            self.send_key('esc', after_sleep=0.6)
            sent_esc = True
            box = self.wait_until(self._find_rechallenge_text, raise_if_not_found=False, time_out=4)
        if not box:
            self.sleep(0.4)
            box = self._find_rechallenge_text()
        if not box:
            self.log_warning('after pickup: ESC menu did not show Rechallenge button')
            if sent_esc:
                self.send_key('esc', after_sleep=0.5)
            return False
        if callable(getattr(self, 'click_rechallenge_and_wait', None)):
            if not self.click_rechallenge_and_wait(box):
                self.log_warning(self.tr('rechallenge click did not take effect, continue farming'))
                if sent_esc:
                    self.send_key('esc', after_sleep=0.5)
                return False
        else:
            self.click(box, after_sleep=0.8)
            if hasattr(self, 'wait_click_skip_dialog_confirm'):
                self.wait_click_skip_dialog_confirm(time_out=1)
        try:
            self.wait_in_team_and_world(time_out=120)
        except WaitFailedException as exc:
            raise RealmRestartError(self.tr('Rechallenge did not finish loading. Stopped.')) from exc
        self._just_entered_boss_realm = True
        return True

    def execute_treasure_hunt(self):
        if not self.in_combat() and self.find_treasure_icon() and self.walk_to_treasure_and_restart():
            self.handle_boss_restart_after_treasure()

    def in_realm_check(self, time_threshold):
        if not self._in_realm and time.time() - self._farm_start_time < time_threshold:
            self._in_realm = self.in_realm()
            if self._in_realm:
                self.init_parameters()
                self.log_info(self.tr('in_realm: {_in_realm}').format(_in_realm=self._in_realm))

    def teleport_to_boss_enabled(self):
        return self._teleport_mode() != 'No'

    def should_reteleport_after_farm_exception(self):
        return self.teleport_to_boss_enabled() and getattr(self, '_teleport_walk_result', None) == 'combat'

    def teleport_to_configured_boss_and_prepare(self):
        self._teleport_walk_result = None
        try:
            is_team = self.teleport_to_configured_boss()
            if is_team:
                walk_result = 'realm'
                self._just_entered_boss_realm = True
            else:
                walk_result = self.walk_after_boss_teleport()
        except (TaskDisabledException, _WeeklyClaimsExhausted, _NoClaimableReward, DomainNotFoundException):
            raise
        except Exception as e:
            raise RuntimeError(self.tr('Teleport to boss failed')) from e

        self._teleport_walk_result = walk_result
        self._has_treasure = False
        if walk_result == 'combat':
            self._in_realm = False
            self.treat_as_not_in_realm = True
        elif walk_result == 'realm':
            self._in_realm = True
            self.treat_as_not_in_realm = False
        else:
            raise RuntimeError(self.tr('Teleport to boss failed'))
        self.init_parameters()
        self.log_info(self.tr('teleport_to_boss prepared as {walk_result}').format(walk_result=walk_result))

    def _early_travel_confirm(self):
        if not self.find_one('claim_cancel_button_hcenter_vcenter'):
            return None
        message = ''.join(b.name for b in self.ocr(0.286, 0.438, 0.714, 0.527))
        if re.sub(r'[\s,，?？]', '', message) != '提前到达目标位置可能影响剧情体验是否确认前往':
            return None
        left = self.ocr(0.23, 0.59, 0.45, 0.67)
        right = self.ocr(0.55, 0.59, 0.77, 0.67)
        if len(left) == len(right) == 1 and left[0].name.strip() == '取消' and right[0].name.strip() == '确认':
            return right[0]

    def _wait_book_destination(self, serial_number, structure):
        mode = self._teleport_mode()
        if structure or serial_number != 1 or mode not in ('Weekly Challenge', 'Boss Challenge'):
            return super()._wait_book_destination(serial_number, structure)

        direct = mode == 'Boss Challenge'
        features = ['fast_travel_custom', 'gray_teleport', 'remove_custom', *TEAM_SCREEN_FEATURES]

        def destination(check_story):
            if check_story and self._early_travel_confirm():
                return 'story'
            feature = self.find_one(features)
            if feature:
                return feature.name
            if direct and self.in_team()[0]:
                if self.in_realm():
                    return DIRECT_REALM
                if self.in_world():
                    return DIRECT_WORLD

        def wait(check_story):
            return self.wait_until(lambda: destination(check_story), time_out=120 if direct else 10,
                                   settle_time=0.5, raise_if_not_found=True)

        state = wait(check_story=True)
        if state == 'story':
            self.next_frame()
            button = self._early_travel_confirm()
            if button:
                self.click(button, after_sleep=0.6)
            state = wait(check_story=False)
        if state is DIRECT_REALM or state is DIRECT_WORLD:
            return state
        return state in TEAM_SCREEN_FEATURES

    def teleport_to_configured_boss(self):
        from src.task.routine import RoutineCatalog as catalog

        teleport_to_boss = self._teleport_mode()
        self.ensure_main(time_out=180)
        structure = None
        target_name = ''
        auto_latest_weekly = False
        if teleport_to_boss == 'Weekly Challenge':
            feature = 'zhange'
            weekly_sel = self.config.get('Weekly Boss Selection', catalog.BY_SERIAL_OPTION)
            auto_latest_weekly = (
                catalog.is_auto_latest(weekly_sel)
                or bool(self.config.get('Auto Select Latest Weekly Boss', False))
                or bool(self.config.get(AUTO_LATEST_DOMAIN_KEY, False))
                or bool(self.config.get('自动选择最新副本', False))
            )
            if weekly_sel not in (catalog.BY_SERIAL_OPTION, catalog.AUTO_LATEST_OPTION, '', None):
                serial_number = catalog.weekly_serial(weekly_sel)
                target_name = catalog.weekly_dungeon(weekly_sel)
            else:
                serial_number = self.config.get('Which Weekly Boss to Teleport', 1)
            total_number = self.total_weekly_number
        elif teleport_to_boss == 'Boss Challenge':
            feature = 'qiangdi'
            serial_number = self.config.get('Which Boss Challenge to Teleport', 1)
            total_number = self.total_boss_number
        elif teleport_to_boss == 'Special Nightmare':
            feature = 'mengyan'
            serial_number = self.config.get('Which Special Nightmare to Teleport', 1)
            structure = self.nightmare_structure
            total_number = sum(structure)
        else:
            raise RuntimeError(self.tr('Unknown Teleport to Boss config: {teleport_to_boss}').format(teleport_to_boss=teleport_to_boss))

        self.info_set('Teleport to Boss', f'{teleport_to_boss} {serial_number - 1}')
        self.openF2Book('gray_book_boss')
        self.open_boss_book(feature)
        if feature == 'zhange':
            parsed = self._sync_weekly_claims_from_screen('book')
            if parsed is None and self._has_feature_safe('ocr') and self._has_feature_safe('sleep'):
                self.sleep(0.4)
                parsed = self._sync_weekly_claims_from_screen('book')
            if parsed is not None and parsed[0] <= 0 and getattr(self, '_claim_rewards', False):
                raise _WeeklyClaimsExhausted(f'Weekly challenge claims exhausted (0/{parsed[1]})')
        # special nightmares are listed after the nightmare nests
        book_serial = serial_number + sum(structure[:-1]) if structure else serial_number
        if self._portrait_target:
            mode, code, name, sample = self._portrait_target
            button = boss_picker.BossRows.select(self, mode, name, sample)
            self.draw_boxes(boxes=button, color='red')
            self.click(button, after_sleep=.8)
            is_team = self._wait_book_destination(code, structure)
        elif teleport_to_boss == 'Weekly Challenge' and auto_latest_weekly:
            self.click_latest_direct_challenge_in_book(
                feature,
                region_names=catalog.weekly_region_groups(),
            )
            is_team = True
        elif teleport_to_boss in ('Weekly Challenge', 'Boss Challenge'):
            # 按「从上往下第 N 个有按钮的行」找, 不再写死列表总数去点滚动条:
            # 游戏新增 Boss 后旧写死值会整体错位(讨伐写死 20 实际 23、周本写死 9 实际 11)。
            self.click_book_target_by_name(feature, target=target_name, serial=book_serial)
            is_team = self.wait_after_book_click()
            if teleport_to_boss == 'Weekly Challenge' and not is_team:
                raise DomainNotFoundException(self.tr('Weekly challenge is not directly challengeable'))
        else:
            is_team = self.click_on_book_target(book_serial, total_number, structure)
        if is_team is DIRECT_WORLD:
            self.realm_entry_at_heal_point = False
            return False
        if is_team is DIRECT_REALM:
            return True
        if is_team and self._has_feature_safe('find_one') and any(
            self.find_one(name) for name in ('fast_travel_custom', 'gray_teleport', 'remove_custom')
        ):
            is_team = False
        if is_team:
            if teleport_to_boss == 'Weekly Challenge':
                already_team = self._has_feature_safe('find_one') and self.find_one('team_start_challenge')
                if not already_team:
                    self.click_configured_boss_level()
                    self.click_solo_challenge()
            self.click_team_challenge()
        else:
            self.realm_entry_at_heal_point = False  # 传送到 boss 附近再走进本, 退本不会回到信标
            self.wait_click_travel()
        self.wait_in_team_and_world(time_out=120)
        self.sleep(2)
        return is_team

    def walk_after_boss_teleport(self):
        self.log_info(self.tr('walk after boss teleport until combat or F'))
        result = self.walk_until_f_or_combat(time_out=20)
        if result == 'combat':
            return 'combat'
        if result == 'f':
            self.enter_configured_boss_realm_from_f()
            return 'realm'
        raise RuntimeError(self.tr('Teleport to boss failed'))

    def walk_until_f_or_combat(self, direction='w', time_out=20):
        if self.wait_until(lambda: self.in_combat(target=True) or self.in_combat() or self.find_f_with_text(),
                           time_out=1.5, raise_if_not_found=False):
            if self.in_combat(target=True) or self.in_combat():
                return 'combat'
            return 'f'

        self.middle_click(after_sleep=0.2)
        with self.hold_movement(direction, running=True):
            start = time.time()
            while time.time() - start < time_out:
                if self.in_combat(target=True) or self.in_combat():
                    return 'combat'
                if self.find_f_with_text():
                    return 'f'
                self.middle_click(interval=0.5)
                self.sleep(0.02)
        raise RuntimeError(self.tr('Teleport to boss failed: can not walk to combat or F'))

    def enter_configured_boss_realm_from_f(self):
        if not self.wait_until(self.find_f_with_text, time_out=2, raise_if_not_found=False):
            raise RuntimeError(self.tr('Teleport to boss failed: can not find F before entering realm'))
        self.send_key('f', after_sleep=3)
        self.click_configured_boss_level()
        self.sleep(1)
        self.click_solo_challenge()
        self.click(0.908, 0.919, after_sleep=5)
        self.wait_in_team_and_world(time_out=120)
        self._in_realm = True
        self.treat_as_not_in_realm = False
        self._has_treasure = False
        self._just_entered_boss_realm = True
        self.init_parameters()

    def _has_feature_safe(self, attr):
        return getattr(self, 'executor', None) is not None or attr in getattr(self, '__dict__', {})

    def click_configured_boss_level(self):
        boss_level = str(self.config.get('Boss Level', '80')).strip()
        exact_re = re.compile(rf'(?<!\d){re.escape(boss_level)}(?!\d)')
        level_boxes = self.wait_ocr(0.030, 0.113, 0.323, 0.660, match=exact_re,
                                    raise_if_not_found=False, time_out=4, settle_time=0.5)
        if not level_boxes:
            level_boxes = self.wait_ocr(0.020, 0.080, 0.450, 0.880, match=exact_re,
                                        raise_if_not_found=False, time_out=4, settle_time=0.5)
        if not level_boxes:
            candidates = self.ocr(0.020, 0.080, 0.450, 0.880, match=_BOSS_LEVEL_CHOICE_RE) or []
            if candidates:
                try:
                    target_val = int(boss_level)
                except ValueError:
                    target_val = 80
                scored = []
                for box in candidates:
                    m = _BOSS_LEVEL_CHOICE_RE.search(str(getattr(box, 'name', '') or ''))
                    if m:
                        val = int(m.group(0))
                        scored.append((0 if val <= target_val else 1, abs(target_val - val), -val, box, val))
                if scored:
                    scored.sort(key=lambda item: item[:3])
                    chosen_box, chosen_val = scored[0][3], scored[0][4]
                    self.log_warning(self.tr('Boss level {req} not found; using {chosen}').format(
                        req=boss_level, chosen=chosen_val))
                    self.click_box(chosen_box)
                    return
            solo_btns = self.ocr(0.74, 0.84, 0.98, 0.97, match=_SOLO_CHALLENGE_BTN_RE) or []
            if solo_btns:
                self.log_warning(self.tr('No selectable boss level found; using preselected solo challenge'))
                return
            raise RuntimeError(self.tr('Can not find boss level {boss_level}').format(boss_level=boss_level))
        if isinstance(level_boxes, list):
            level_box = level_boxes[0] if level_boxes else None
        else:
            level_box = level_boxes
        if not level_box:
            raise RuntimeError(self.tr('Can not find boss level {boss_level}').format(boss_level=boss_level))
        self.click_box(level_box)

    def click_solo_challenge(self):
        if getattr(self, '_claim_rewards', False):
            if self.config.get('Teleport to Boss') == 'Weekly Challenge':
                parsed = self._sync_weekly_claims_from_screen('challenge')
                if (parsed is not None and parsed[0] <= 0) or self._is_weekly_claims_zero():
                    cap = parsed[1] if parsed else (getattr(self, '_known_weekly_cap', None) or 3)
                    self._record_profile_weekly_boss(remaining=0, cap=cap, source='game')
                    raise _WeeklyClaimsExhausted(f'Weekly challenge claims exhausted (0/{cap})')
        self.click(0.880, 0.911, after_sleep=2)
        if getattr(self, '_claim_rewards', False):
            if self.wait_feature('skip_dialog_check', horizontal_variance=0.1, vertical_variance=0.1,
                                 raise_if_not_found=False, time_out=1):
                self.send_key('esc', after_sleep=0.5)
                if self.config.get('Teleport to Boss') == 'Weekly Challenge':
                    raise _WeeklyClaimsExhausted('Weekly challenge has no claimable rewards')
                raise _NoClaimableReward('Challenge has no claimable rewards')
            return
        # 结晶波片(含备用)不足时, 进队伍界面前会弹「无法获取奖励, 是否继续进入」;
        # 勾选本次登录不再提示并确认, 刷声骸不需要领奖励. 弹窗点击后立即出现, 不弹时只多等 1 秒
        self.wait_click_skip_dialog_confirm(time_out=1)

    def handle_boss_restart_after_treasure(self):
        self._has_treasure = True
        self.log_info(self.tr('_has_treasure = True'))
        if self.teleport_to_boss_enabled() and self._in_realm:
            self.enter_configured_boss_realm_from_f()
        else:
            self.scroll_and_click_buttons()

    def manage_boss_parameters(self):
        boss = self._boss_profile()
        if boss in ('Sentry Construct', 'Lioness of Glory', 'Fallacy of No Return'):
            self.combat_wait_time = self.config.get("Combat Wait Time", 0) or 5
        elif boss in ('Hyvatia'):
            self.combat_wait_time = self.config.get("Combat Wait Time", 0) or 7
        else:
            self.combat_wait_time = self.config.get("Combat Wait Time", 0)
        if boss in ('Lady of the Sea'):
            self.log_debug('manage_boss_parameters Lady of the Sea')
            self._in_realm = True
        self.bypass_end_wait = boss in ('Fenrico', 'Fallacy of No Return', 'Lady of the Sea',
                                        'Nameless Explorer')
        self.treat_as_not_in_realm = boss in ('Nightmare: Hecate')
        self.log_info(
            self.tr('profile: {boss} {settings}').format(boss=boss, settings={'combat_wait_time': self.combat_wait_time, 'bypass_end_wait': self.bypass_end_wait, 'treat_as_not_in_realm': self.treat_as_not_in_realm})
        )

    def manage_boss_interactions(self):
        if self.in_combat():
            return
        boss = self._boss_profile()
        if boss in self.WORLD_RESTART_BOSSES and self._in_realm and not self.in_world():
            return  # 副本里由 do_run 按 esc 点「重新挑战」
        if boss != 'Other':
            if boss in ('Lorelei'):
                night_elapsed = time.time() - self.last_night_change
                self.log_info(self.tr('Night elapsed: {night_elapsed:.1f}s').format(night_elapsed=night_elapsed))
                if night_elapsed > 660:
                    self.change_time_to_night()
                    self.last_night_change = time.time()
            if boss in ('Fallacy of No Return'):
                if not self.find_f_with_text():
                    self.teleport_to_nearest_boss()
                    self.send_key('d', down_time=0.25, after_sleep=0.5)
                    self.send_key('w', after_sleep=0.5)
                if self.walk_until_f(time_out=20, check_combat=True, running=True):
                    self.scroll_and_click_buttons()
                self.wait_until(self.in_combat, raise_if_not_found=False, time_out=60)
            if boss in ('Fenrico') and not self._in_realm:
                for _ in range(5):
                    if not self.find_f_with_text():
                        break
                    self.sleep(1)
                    self.incr_drop(self.pick_echo())
                try:
                    self.teleport_to_nearest_boss()
                    self.sleep(2)
                except Exception:
                    self.log_info(self.tr('Fenrico teleport_to_nearest_boss failed'))
                    self.ensure_main()
                self.run_until(lambda: self.find_treasure_icon() or self.in_combat() or self.find_f_with_text(), 'w',
                               time_out=5, target=True)
                self.execute_treasure_hunt()
                self.wait_until(self.in_combat, raise_if_not_found=False, time_out=60)
            if boss in ('Lady of the Sea'):
                self.log_debug('manage_boss_interactions Lady of the Sea')
                self._in_realm = True
                if not self.in_world():
                    self.log_debug('manage_boss_interactions Lady of the Sea not self.in_world()')
                    self.send_key('esc', after_sleep=0.5)
                    self.wait_click_feature(
                        ['confirm_btn_hcenter_vcenter', 'confirm_btn_highlight_hcenter_vcenter'],
                        relative_x=-1, raise_if_not_found=True,
                        post_action=lambda: self.send_key('esc', after_sleep=1),
                        settle_time=1)
                    self.sleep(2)
                    self.wait_in_team_and_world(time_out=120)
                    self.sleep(2)
                if self.in_world():
                    self.log_debug('manage_boss_interactions Lady of the Sea self.in_world()')
                    self.pick_f()
                    self.sleep(2)
                    self.wait_in_team_and_world(time_out=120)
                    self.sleep(2)
                    self.wait_until(self.in_combat, raise_if_not_found=False, time_out=10)
            if boss == 'Nameless Explorer':
                # 无铭探索者无主动攻击欲望，重新挑战后需主动靠近触发战斗
                self._handle_unnamed_explorer()
            if boss not in self.boss_list:
                logger.warning(f'unknown boss profile {boss}, run as Other')

    def _explorer_state(self, *, after_restart=False):
        if self.in_combat():
            return 'combat'
        if not self.in_team()[0]:
            return None
        if self.find_treasure_icon() or self.ocr(
                0, 0.22, 0.30, 0.32, match=re.compile(r'领取奖励|領取獎勵|Claim Rewards?', re.I)):
            return None if after_restart else 'reward'
        if self.is_boss() or self.ocr(
                0.28, 0, 0.72, 0.085,
                match=re.compile(r'无铭探索者|無銘探索者|Nameless Explorer|名もない探索者|이름없는 탐색자', re.I)):
            return 'spawn'

    def _handle_unnamed_explorer(self):
        if not self._in_realm and self.in_world():
            self._approach_overworld_explorer()
            return
        state = self._explorer_state() or self.wait_until(self._explorer_state, time_out=15)
        if state == 'reward':
            self.restart_in_realm()
            state = self.wait_until(lambda: self._explorer_state(after_restart=True), time_out=30)
        if state == 'combat':
            return
        if state != 'spawn' or not self.run_until(self.in_combat, 'w', time_out=8, running=True, target=True):
            raise RealmRestartError(self.tr('boss not found'))

    def _approach_overworld_explorer(self):
        # 尝试走向宝箱图标并点击重新挑战
        if self.find_treasure_icon() or self.find_f_with_text():
            if self.walk_to_treasure_and_restart():
                self._has_treasure = True
            self.scroll_and_click_buttons()
        # 重新挑战后等待1秒让场景加载
        self.sleep(1)
        if not self.in_combat():
            if not self._has_treasure:
                self.teleport_to_nearest_boss()
                self.run_until(lambda: self.in_combat() or self.find_treasure_icon(), 'w', time_out=12, running=True,
                               target=True)
            else:
                # 无铭探索者重新挑战后，boss在前方一段距离处刷新，需主动向前跑靠近触发战斗
                self.run_until(lambda: self.in_combat(), 'w', time_out=8, running=True, target=True)
                if not self.in_combat():
                    # 向前跑仍未触发战斗，回退到小地图导航
                    self.go_to_boss_minimap(time_out=10)
            self.execute_treasure_hunt()
        # 等待进入战斗，无铭探索者可能需要更长时间
        self.wait_until(
            self.in_combat, raise_if_not_found=False, time_out=10
        )

    def init_parameters(self):
        self.target_enemy_time_out = 3 if self._in_realm else 1.2
        self.switch_char_time_out = 5 if self._in_realm else 3
        self.yolo_threshold = 0.25 if self._in_realm else 0.65
        self.yolo_time_out = 12 if self._in_realm else 4

    def go_to_boss_minimap(self, threshold=0.5, time_out=15):
        start_time = time.time()
        current_direction = None
        current_adjust = None
        self.center_camera()
        try:
            while time.time() - start_time < time_out:
                self.sleep(0.01)
                if self.in_combat(target=True):
                    break
                angle = self.get_mini_map_turn_angle('boss_check_mark_minimap', threshold=threshold, x_offset=-1,
                                                     y_offset=1)
                if angle is None:
                    angle = 0
                current_direction, current_adjust, should_continue = self._navigate_based_on_angle(
                    angle, current_direction, current_adjust
                )
                if should_continue:
                    continue
        finally:
            self._stop_movement(current_direction)
        if not self.in_combat(target=True):
            self.teleport_to_nearest_boss()
            self.sleep(0.5)
            self.run_until(lambda: self.in_combat() or self.find_treasure_icon(), 'w', time_out=12, running=True,
                           target=True)

    def find_boss_check_mark(self):
        box = self.find_best_match_in_box(self.box_of_screen(0.3, 0.3, 0.7, 0.7),
                                          ['boss_check_mark'], threshold=0.8)
        if not box:
            boss_template = self.get_feature_by_name('boss_no_check_mark')
            original_mat = boss_template.mat
            (h, w) = boss_template.mat.shape[:2]
            center = (w // 2, h // 2)
            targets = []
            for angle in range(0, 270, 90):
                # Rotate the template image
                rotation_matrix = cv2.getRotationMatrix2D(center, -angle, 1.0)
                template = cv2.warpAffine(original_mat, rotation_matrix, (w, h))
                boxes = self.find_feature(box=self.box_of_screen(0.3, 0.3, 0.7, 0.7), template=template, threshold=0.7)
                targets.extend(boxes)
                box = max(targets, key=lambda box: box.confidence, default=None)
            if box is None:
                raise Exception(self.tr('boss not found'))
        return box

    def teleport_to_nearest_boss(self):
        if self.aim_boss is not None:
            self.log_info(self.tr('teleport_to_nearest_boss {aim_boss}').format(aim_boss=self.aim_boss))
            self.ensure_main(time_out=180)
            self.openF2Book("gray_book_all_monsters")
            self.click(0.13, 0.14, after_sleep=0.5)
            self.input_text(self.aim_boss)
            self.click(0.39, 0.13, after_sleep=0.5)
            self.click(0.13, 0.24, after_sleep=0.5)
            self.click(0.89, 0.92, after_sleep=1)
            self.click(0.89, 0.92)
            self.wait_in_team_and_world(time_out=30, raise_if_not_found=False)
            return
        self.send_key('m', after_sleep=2)

        boss = self._boss_profile()
        if boss == 'Nameless Explorer':
            self.click(0.06, 0.50, after_sleep=0.5)  # 无铭探索者图标在上层地图，切换到上层

        box = self.find_boss_check_mark()

        self.log_info(self.tr('teleport_to_nearest_boss {box}').format(box=box))
        if box:
            self.click_box(box)
            self.wait_click_travel()
            self.wait_in_team_and_world(time_out=30)

    def click_boss_octagon(self):
        # === 1. 读取图像 ===
        img = self.box_of_screen(0.3, 0.3, 0.7, 0.7).crop_frame(self.frame)

        # === 2. 提取白色部分（白边）===
        lower_white, upper_white = color_range_to_bound(white_color)
        mask = cv2.inRange(img, lower_white, upper_white)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))

        # 2. 找轮廓
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        # 3. 生成理想梯形轮廓（用于形状比对）
        h, w = self.frame.shape[:2]

        # 缩放比例
        scale_x = w / 2560
        scale_y = h / 1440

        # 原梯形轮廓
        trapezoid = np.array([
            [35, 0], [0, 35], [92, 36], [56, 0]
        ], np.int32).reshape((-1, 1, 2))

        # 等比例缩放
        trapezoid_scaled = np.zeros_like(trapezoid, dtype=np.int32)
        trapezoid_scaled[:, 0, 0] = (trapezoid[:, 0, 0] * scale_x).astype(np.int32)
        trapezoid_scaled[:, 0, 1] = (trapezoid[:, 0, 1] * scale_y).astype(np.int32)

        # 定义匹配阈值
        best_mat = None
        best_match = None
        best_ratio = 0

        for cnt in contours:
            cnt = cv2.convexHull(cnt)
            x, y, _, _ = cv2.boundingRect(cnt)
            for dx in range(-10, 11, 2):
                for dy in range(-10, 11, 2):
                    shifted = trapezoid_scaled + [x + dx, y + dy]
                    area_i, mat_i = cv2.intersectConvexConvex(cnt.astype(np.float32), shifted.astype(np.float32))
                    ratio = area_i / cv2.contourArea(trapezoid_scaled)
                    if ratio > best_ratio:
                        best_ratio = ratio
                        best_match = cnt
                        best_mat = mat_i

        # # 画出匹配到的轮廓
        # if best_match is not None:
        #     cv2.polylines(img, [best_match], isClosed=False, color=(0,255,0), thickness=2)

        # if best_mat is not None and len(best_mat) > 0:
        #     best_mat = best_mat.astype(np.int32)
        #     cv2.polylines(img, [best_mat], isClosed=False, color=(255,0,0), thickness=2)

        # # 显示结果
        # print(f'Best match ratio: {best_ratio:.2f}')
        # cv2.imshow("mask", mask)
        # cv2.imshow("Matched", img)
        # cv2.waitKey(1)

        # 点击轮廓中心
        if best_match is None:
            raise RuntimeError(self.tr('Can not find the boss octagon on map'))

        x0, y0 = self.width_of_screen(0.3), self.height_of_screen(0.3)
        x, y, w, h = cv2.boundingRect(best_match)
        cx = x0 + x + w // 2
        cy = y0 + y + h // 2
        self.click(cx, cy, after_sleep=1)

    def teleport_to_octagon_boss(self):
        """传送到八边形Boss图标。"""
        self.log_info(self.tr('click m to open the map'))
        self.send_key('m', after_sleep=2)

        self.click_boss_octagon()
        travel = self.wait_feature('gray_teleport', raise_if_not_found=True, time_out=3)
        if not travel:
            pop_up = self.find_feature('map_way_point', box='map_way_point_pop_up_box')
            if pop_up:
                self.click(pop_up, after_sleep=1)
                travel = self.wait_feature('gray_teleport', raise_if_not_found=True, time_out=3)
        if not travel:
            raise RuntimeError(self.tr('Can not find the travel button'))
        self.click_box(travel, relative_x=1.5)
        self.wait_in_team_and_world(time_out=20)
        self.sleep(2)

    def scroll_and_click_buttons(self):
        self.sleep(0.2)
        start = time.time()
        if self._has_treasure and not self.find_f_with_text():
            self.scroll_relative(0.5, 0.5, 1)
            self.sleep(0.2)
        while self.find_f_with_text() and not self.in_combat() and time.time() - start < 5:
            self.log_info(self.tr('scroll_and_click_buttons'))
            self.scroll_relative(0.5, 0.5, 1)
            self.sleep(0.2)
            self.send_key('f')
            if self.handle_claim_button():
                self._has_treasure = True

    def walk_to_treasure_and_restart(self):
        if self.find_treasure_icon():
            self.walk_to_box(self.find_treasure_icon, end_condition=self.find_f_with_text, y_offset=0.1)
            return True

    def choose_level(self, start):
        y = 0.17
        x = 0.15
        distance = 0.08

        logger.info(f'choose level {start}')
        self.click_relative(x, y + (start - 1) * distance)
        self.sleep(0.5)

        self.wait_click_feature('gray_button_challenge', raise_if_not_found=True,
                                click_after_delay=0.5)
        self.wait_click_feature('gray_confirm_exit_button', relative_x=-1, raise_if_not_found=False,
                                time_out=3, click_after_delay=0.5, threshold=0.8)
        self.wait_click_feature('gray_start_battle', relative_x=-1, raise_if_not_found=True,
                                click_after_delay=0.5, threshold=0.8)

    def check_boss_name(self):
        # self.combat_wait_time = self.config.get("Combat Wait Time", 0)
        # self.set_night = self.config.get('Change Time to Night')
        if self.game_lang != 'zh_CN':
            return
        texts = self.ocr(box=self.box_of_screen(1269 / 3840, 10 / 2160, 2533 / 3840, 140 / 2160, hcenter=True),
                         target_height=540, name='boss_lv_text')
        for key, value in self.boss_dict.items():
            s = value.get('name')
            fps_text = find_boxes_by_name(texts, re.compile(s, re.IGNORECASE))
            if fps_text:
                self.aim_boss = key
                # if value.get('set_combat_wait'):
                #     self.combat_wait_time = value.get('set_combat_wait')
                # if value.get('set_night'):
                #     self.set_night = True
                break
        if self.aim_boss is not None:
            logger.info(f'combat with {self.aim_boss}')
        else:
            logger.info(f"boss_string is {find_boxes_by_name(texts, [re.compile(r'(?i)^L[Vv].*')])}")

    # ------------------------------------------------- Boss / Weekly Claim Mode
    @staticmethod
    def _parse_weekly_claims_boxes(boxes):
        if not boxes:
            return None
        texts = [str(getattr(b, 'name', '') or '').strip() for b in boxes]
        for text in texts:
            if m := _WEEKLY_CLAIMS_RE.search(text):
                rem, cap = int(m.group(1)), int(m.group(2))
                if 1 <= cap <= 10 and 0 <= rem <= cap:
                    return rem, cap
        ordered = sorted(boxes, key=lambda b: (round(getattr(b, 'y', 0) / 20), getattr(b, 'x', 0)))
        joined = ' '.join(str(getattr(b, 'name', '') or '').strip() for b in ordered)
        if m := _WEEKLY_CLAIMS_RE.search(joined):
            rem, cap = int(m.group(1)), int(m.group(2))
            if 1 <= cap <= 10 and 0 <= rem <= cap:
                return rem, cap
        return None

    def _read_weekly_claims_count(self, location='book'):
        if not self._has_feature_safe('ocr'):
            return None
        bounds = (0.32, 0.11, 0.66, 0.22) if location == 'book' else (0.30, 0.70, 0.96, 0.96)
        try:
            boxes = self.ocr(*bounds) or []
        except Exception:
            return None
        return self._parse_weekly_claims_boxes(boxes)

    def _sync_weekly_claims_from_screen(self, location='book'):
        parsed = self._read_weekly_claims_count(location)
        if parsed is None:
            return None
        rem, cap = parsed
        self._known_weekly_remaining = rem
        self._known_weekly_cap = cap
        self._record_profile_weekly_boss(remaining=rem, cap=cap, source='game')
        if self._has_feature_safe('log_info'):
            self.log_info(self.tr('战歌重奏本周剩余可收取次数：{rem}/{cap}').format(rem=rem, cap=cap))
        return rem, cap

    def _record_weekly_claim_spent(self, claim_count):
        if claim_count <= 0:
            return
        cap = getattr(self, '_known_weekly_cap', None) or 3
        known = getattr(self, '_known_weekly_remaining', None)
        if known is not None:
            new_rem = max(0, known - claim_count)
            self._known_weekly_remaining = new_rem
            self._record_profile_weekly_boss(remaining=new_rem, cap=cap, source='game')
            if new_rem <= 0:
                self._weekly_claims_exhausted = True
        else:
            self._record_profile_weekly_boss(used_delta=claim_count, cap=cap)

    def _is_weekly_claims_zero(self):
        try:
            boxes = self.ocr(0.30, 0.70, 0.96, 0.96, match=_WEEKLY_ZERO_RE)
            return bool(boxes)
        except Exception:
            return False

    def _make_sure_in_world(self):
        try:
            if self.in_realm():
                self.esc_world_confirm()
                return
        except TaskDisabledException:
            raise
        except Exception:
            pass
        self.ensure_main(time_out=120)

    def _has_any_claim_dialog(self):
        in_team = False
        try:
            in_team = bool(self.in_team()[0])
        except Exception:
            in_team = False
        if in_team:
            return False
        if self.find_one('claim_stamina_sign'):
            return True
        if self.find_one('claim_cancel_button_hcenter_vcenter',
                         horizontal_variance=0.05, vertical_variance=0.1, threshold=0.8):
            return True
        return self._read_claim_cost_text() is not None

    def _read_claim_cost_text(self, boxes=None):
        if boxes is None:
            boxes = self.ocr(0.25, 0.35, 0.75, 0.72) or []
        for box in boxes:
            text = getattr(box, 'name', '') or ''
            if match := _CLAIM_COST_RE.search(text):
                return int(match.group(1))
        return None

    def _boss_result_buttons(self):
        boxes = self.ocr(0.25, 0.78, 0.76, 0.90) or []
        buttons = {}
        for box in boxes:
            text = re.sub(r'\s+', '', getattr(box, 'name', '') or '')
            if text:
                buttons[text] = box
        if '退出副本' in buttons and '重新挑战' in buttons:
            return buttons
        return None

    def _is_combat_resumed_before_claim(self):
        if not getattr(self, '_in_realm', False):
            return False
        if self._has_any_claim_dialog() or self.find_treasure_icon() or self.find_f_with_claim_text():
            return False
        if getattr(self, '_in_combat', False):
            return True
        can_check = (
            getattr(getattr(self, 'executor', None), 'method', None) is not None
            or 'in_combat' in getattr(self, '__dict__', {})
        )
        return bool(can_check and self.in_combat())

    def _open_boss_claim_dialog(self):
        """Walk to the reward treasure and open the Waveplate claim dialog."""
        if self._has_any_claim_dialog():
            return
        if self._is_combat_resumed_before_claim():
            raise _CombatResumedDuringClaim()
        self.wait_until(
            lambda: (
                self._has_any_claim_dialog()
                or self.find_treasure_icon()
                or self.find_f_with_claim_text()
                or self._is_combat_resumed_before_claim()
            ),
            time_out=8, raise_if_not_found=False,
        )
        if self._is_combat_resumed_before_claim():
            raise _CombatResumedDuringClaim()
        can_center = (
            self._has_feature_safe('middle_click')
            and getattr(getattr(self, 'executor', None), 'method', None) is not None
        )
        for attempt in range(2):
            if self._has_any_claim_dialog():
                return
            if self._is_combat_resumed_before_claim():
                raise _CombatResumedDuringClaim()
            if not self.find_f_with_claim_text():
                if not self.find_treasure_icon() and can_center:
                    self.middle_click(after_sleep=0.3)
                    self.wait_until(
                        lambda: (
                            self._has_any_claim_dialog()
                            or self.find_treasure_icon()
                            or self.find_f_with_claim_text()
                            or self._is_combat_resumed_before_claim()
                        ),
                        time_out=2.5, raise_if_not_found=False,
                    )
                    if self._is_combat_resumed_before_claim():
                        raise _CombatResumedDuringClaim()
                if not self._has_any_claim_dialog() and not self.find_f_with_claim_text() and self.find_treasure_icon():
                    self.walk_to_box(
                        self.find_treasure_icon,
                        time_out=15,
                        end_condition=self.find_f_with_claim_text,
                    )
                    if (not self._has_any_claim_dialog()
                            and not self.find_f_with_claim_text()
                            and not self.find_f_with_text()
                            and self.find_treasure_icon()):
                        self.walk_to_box(
                            self.find_treasure_icon,
                            time_out=8,
                            end_condition=lambda: self.find_f_with_claim_text() or self.find_f_with_text(),
                        )
            if self._has_any_claim_dialog():
                return
            for _ in range(6):
                if self.find_f_with_claim_text():
                    break
                if self.find_f_with_text():
                    self.scroll_relative(0.5, 0.5, 1)
                    self.sleep(0.4)
                else:
                    self.sleep(0.3)
            if self.find_f_with_claim_text() or self.find_f_with_text():
                self.send_key('f', after_sleep=1.5)
            if self.wait_until(self._has_any_claim_dialog, time_out=4, raise_if_not_found=False):
                return
            if self._is_combat_resumed_before_claim():
                raise _CombatResumedDuringClaim()
            if attempt == 0:
                self.sleep(0.3)
        raise ClaimRewardException(self.tr('Boss claim dialog did not open'))

    def _read_result_screen_remaining_stamina(self):
        """挑战成功结算页底部（「重新挑战」下方「剩余164」）直读剩余结晶波片，避免误等右上角体力条超时。"""
        if not self._has_feature_safe('ocr'):
            return -1
        boxes = self.ocr(0.50, 0.86, 0.74, 0.96) or []
        for box in boxes:
            m = _RESULT_REMAINING_RE.search(getattr(box, 'name', '') or '')
            if m:
                try:
                    return int(m.group(1))
                except (TypeError, ValueError):
                    pass
        return -1

    def _confirm_boss_claim_dialog(self, force_single=False, weekly=False):
        """Confirm boss/weekly reward claim and report actual Waveplates spent.

        Handles both 2-option (60/120) and single-confirm (取消 + 确认 60) dialogs,
        and never records stamina unless the claim dialog actually closes and
        post-claim state / stamina reduction is verified.
        """
        before_stamina, before_backup, _ = self._read_stamina_reliable()
        boxes = self.ocr(0.25, 0.35, 0.75, 0.75) or []
        cost = self._read_claim_cost_text(boxes)
        joined = ' '.join(getattr(b, 'name', '') or '' for b in boxes)
        has_double = bool(_DOUBLE_CLAIM_RE.search(joined))

        report_label = '战歌重奏' if weekly else '讨伐强敌'
        report_reward = ['星声', '技能材料'] if weekly else ['贝币', '声骸']

        if (has_double or self.find_one('claim_stamina_sign')) and cost is None:
            if before_stamina >= 0 and not self._can_afford_with_backup(before_stamina, before_backup, _BOSS_CLAIM_COST):
                self.send_key('esc', after_sleep=0.5)
                return 0, before_stamina
            # use_stamina() calls probe_stamina(used) internally.
            _, used = self.use_stamina(once=_BOSS_CLAIM_COST, must_use=0, force_single=force_single)
            self.info_incr('used stamina', used)
            self.report_stamina_used(used, label=report_label, reward=report_reward)
            if weekly and used > 0:
                self._record_weekly_claim_spent(max(1, used // _BOSS_CLAIM_COST))
            return used, (before_stamina - used if before_stamina >= used else -1)

        expected_cost = cost or _BOSS_CLAIM_COST
        if before_stamina >= 0 and not self._can_afford_with_backup(before_stamina, before_backup, expected_cost):
            self.send_key('esc', after_sleep=0.5)
            return 0, before_stamina
        btn = self.click_dialog_right_button()
        if 0 <= before_stamina < expected_cost and self._effective_backup_budget(before_backup) > 0:
            self._confirm_backup_crystal_dialog(
                btn, max_amount=self._effective_backup_budget(before_backup)
            )
        closed = self.wait_until(lambda: not self._has_any_claim_dialog(), time_out=10, raise_if_not_found=False)
        if not closed:
            self.send_key('esc', after_sleep=0.5)
            raise ClaimRewardException(self.tr('Boss claim dialog did not close after confirmation'))

        if self._in_realm:
            confirmed = self.wait_until(
                lambda: self._boss_result_buttons() or self.in_team_and_world(),
                time_out=15, raise_if_not_found=False,
            )
            if not confirmed:
                raise ClaimRewardException(self.tr('Boss claim result not confirmed in realm'))
        else:
            self.wait_in_team_and_world(time_out=8, raise_if_not_found=False)

        if '_read_stamina_reliable' in getattr(self, '__dict__', {}):
            after_stamina = self._read_stamina_reliable()[0]
        elif self._in_realm and self._boss_result_buttons():
            after_stamina = self._read_result_screen_remaining_stamina()
        elif self.in_team_and_world():
            after_stamina = self._read_stamina_reliable()[0]
        else:
            after_stamina = -1
        if before_stamina >= expected_cost and after_stamina >= 0:
            if after_stamina > before_stamina - expected_cost + 2:
                raise ClaimRewardException(self.tr('Remaining Waveplates did not decrease after boss claim'))

        try:
            from src.daily_report import probe_stamina
            probe_stamina(expected_cost)
        except Exception:
            pass
        self.info_incr('used stamina', expected_cost)
        self.report_stamina_used(expected_cost, label=report_label, reward=report_reward)
        remaining = after_stamina if after_stamina >= 0 else (before_stamina - expected_cost if before_stamina >= expected_cost else -1)
        if remaining >= 0:
            self._record_profile_stamina(remaining)
        if weekly:
            self._record_weekly_claim_spent(max(1, expected_cost // _BOSS_CLAIM_COST))
        return expected_cost, remaining

    def farm_and_claim(self, max_runs=0, weekly=False, max_recovery_retries=3):
        """Run Boss Challenge or Weekly Challenge and claim Waveplate rewards.

        Only Waveplates spent on confirmed reward claims are recorded via
        ``probe_stamina`` and ``report_stamina_used``. Returns total stamina spent.
        """
        self.aim_boss = None
        if not self.info.get('Echo Count'):
            self.start_time = time.time()
        WWOneTimeTask.run(self)
        self.use_liberation = self.config.get('Use Liberation')
        self._claim_rewards = True
        self._weekly_claims_exhausted = False
        self._last_claim_completed_quota = False
        self._known_weekly_remaining = None
        self._known_weekly_cap = None
        self.info_incr('used stamina', 0)

        requested_runs = int(max_runs or 0)
        requested_unlimited = requested_runs <= 0
        if weekly:
            effective_cap = 3 if requested_unlimited else min(3, requested_runs)
        else:
            effective_cap = requested_runs

        stamina_spent = 0
        runs = 0
        recovery_retries = 0
        stamina_waited = False

        target = boss_picker.selected(self.config)
        if target and getattr(self, 'game_lang', None) != 'zh_CN':
            raise RuntimeError('F2 portrait matching requires a Simplified Chinese game client')
        self._portrait_target = target

        try:
            self.realm_entry_at_heal_point = False
            self._in_realm = False
            self._has_treasure = False
            self.is_revived = False
            self.treat_as_not_in_realm = False
            self._just_entered_boss_realm = False
            self.manage_boss_parameters()

            while True:
                if effective_cap > 0 and runs >= effective_cap:
                    self._last_claim_completed_quota = True
                    if weekly:
                        cap = getattr(self, '_known_weekly_cap', None) or 3
                        if getattr(self, '_known_weekly_remaining', None) == 0 or runs >= cap:
                            self._weekly_claims_exhausted = True
                    self.log_info(self.tr('reached configured boss claim count ({runs})').format(runs=runs))
                    return stamina_spent

                self.openF2Book('gray_book_boss')
                current, back_up, _ = self._read_stamina_reliable()
                if not self._can_afford_with_backup(current, back_up, _BOSS_CLAIM_COST):
                    waited_ok = False
                    if (not stamina_waited and getattr(self, '_routine_wait_stamina', False)):
                        stamina_waited = True
                        gap = getattr(self, '_routine_stamina_gap', 10)
                        if self.wait_for_stamina_enough(_BOSS_CLAIM_COST, gap):
                            waited_ok = True
                            if requested_unlimited and getattr(self, '_routine_stamina_single_run', False):
                                effective_cap = min(3, runs + 1) if weekly else (runs + 1)
                    if not waited_ok:
                        self.log_info(self.tr('not enough stamina'), notify=True)
                        self.back()
                        return stamina_spent

                try:
                    self.teleport_to_configured_boss_and_prepare()
                except _WeeklyClaimsExhausted as info:
                    self.log_info(str(info))
                    cap = getattr(self, '_known_weekly_cap', None) or 3
                    self._known_weekly_remaining = 0
                    self._weekly_claims_exhausted = True
                    self._last_claim_completed_quota = True
                    self._record_profile_weekly_boss(remaining=0, cap=cap, source='game')
                    self._make_sure_in_world()
                    return stamina_spent
                except _NoClaimableReward as info:
                    self.log_info(str(info))
                    self._make_sure_in_world()
                    return stamina_spent

                if weekly and getattr(self, '_known_weekly_remaining', None) is not None:
                    cap = getattr(self, '_known_weekly_cap', None) or 3
                    max_possible_total = runs + self._known_weekly_remaining
                    if max_possible_total <= runs:
                        self._weekly_claims_exhausted = True
                        self._last_claim_completed_quota = True
                        self._record_profile_weekly_boss(remaining=0, cap=cap, source='game')
                        self._make_sure_in_world()
                        return stamina_spent
                    if effective_cap <= 0 or effective_cap > max_possible_total:
                        effective_cap = max_possible_total

                while True:
                    try:
                        if not self.is_revived:
                            self.manage_boss_interactions()
                        else:
                            self.is_revived = False
                        if self._just_entered_boss_realm:
                            self._just_entered_boss_realm = False
                        elif not self.in_combat() and not self._in_realm:
                            self.go_to_boss_minimap()
                        self.sleep(getattr(self, 'combat_wait_time', 0))
                        self.check_boss_name()
                        for combat_round in range(4):
                            self.combat_once(
                                wait_combat_time=5 if combat_round == 0 else 0,
                                raise_if_not_found=False,
                            )
                            self._pickup_boss_echo(default_method='Walk')
                            try:
                                self._open_boss_claim_dialog()
                                break
                            except _CombatResumedDuringClaim:
                                if combat_round >= 3:
                                    raise ClaimRewardException(self.tr('Boss claim dialog did not open'))
                                self.log_info('boss still in combat before claim, resuming combat')
                        remaining_runs = (effective_cap - runs) if effective_cap > 0 else 0
                        force_single = bool(effective_cap > 0 and remaining_runs <= 1)
                        used, remaining_stamina = self._confirm_boss_claim_dialog(
                            force_single=force_single, weekly=weekly)
                        if used <= 0:
                            recovery_retries += 1
                            self._make_sure_in_world()
                            if recovery_retries >= max_recovery_retries:
                                self.log_warning(self.tr('Boss claim returned 0 stamina repeatedly; stopping.'))
                                return stamina_spent
                            break
                        stamina_spent += used
                        runs += max(1, used // _BOSS_CLAIM_COST)
                        self.sleep(2)

                        reached_cap = bool(effective_cap > 0 and runs >= effective_cap)
                        if reached_cap:
                            self._last_claim_completed_quota = True
                        if weekly:
                            known_rem = getattr(self, '_known_weekly_remaining', None)
                            cap = getattr(self, '_known_weekly_cap', None) or 3
                            if (known_rem is not None and known_rem <= 0) or runs >= cap:
                                self._weekly_claims_exhausted = True

                        if self._in_realm and (buttons := self._boss_result_buttons()):
                            can_rechallenge = (
                                not reached_cap
                                and (remaining_stamina < 0 or remaining_stamina >= _BOSS_CLAIM_COST)
                            )
                            if can_rechallenge:
                                self.rechallenge()
                                if self.wait_feature('skip_dialog_check', horizontal_variance=0.1,
                                                     vertical_variance=0.1, raise_if_not_found=False, time_out=1):
                                    self.send_key('esc', after_sleep=0.5)
                                    if weekly:
                                        cap = getattr(self, '_known_weekly_cap', None) or 3
                                        self._known_weekly_remaining = 0
                                        self._weekly_claims_exhausted = True
                                        self._last_claim_completed_quota = True
                                        self._record_profile_weekly_boss(remaining=0, cap=cap, source='game')
                                    if exit_buttons := self._boss_result_buttons():
                                        self.click(exit_buttons['退出副本'], after_sleep=1)
                                    self._make_sure_in_world()
                                    return stamina_spent
                                self.wait_in_team_and_world(time_out=120)
                                self.is_revived = False
                                continue
                            self.click(buttons['退出副本'], after_sleep=1)
                            if not self.wait_until(self.in_world, time_out=60, raise_if_not_found=False):
                                self._make_sure_in_world()
                            if reached_cap:
                                return stamina_spent
                            break

                        self.ensure_main(time_out=60)
                        if reached_cap:
                            return stamina_spent
                        break
                    except CharRevivedException:
                        recovery_retries += 1
                        if recovery_retries >= max_recovery_retries:
                            self.log_info(
                                self.tr('farm_and_claim: exceeded recovery retries ({max_recovery_retries})').format(
                                    max_recovery_retries=max_recovery_retries),
                                notify=True,
                            )
                            return stamina_spent
                        self._make_sure_in_world()
                        break
                    except ClaimRewardException as claim_error:
                        recovery_retries += 1
                        self.log_warning(
                            self.tr('farm_and_claim: claim failed ({error}) ({attempt}/{max})').format(
                                error=claim_error, attempt=recovery_retries, max=max_recovery_retries))
                        self._make_sure_in_world()
                        if recovery_retries >= max_recovery_retries:
                            return stamina_spent
                        break
        finally:
            self._claim_rewards = False
            self._portrait_target = None

from Mon import run_task
from config import config

if __name__ == "__main__":
    run_task(config, task=FarmEchoTask, debug=True)
