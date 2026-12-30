import re

from Mon import FinishedException, Logger, TaskDisabledException
from Mon.task.exceptions import WaitFailedException
from src.task import guide_targets as guide
from src.task.BaseWWTask import _EXIT_DOMAIN_BTN_RE
from src.task.BaseCombatTask import (
    BaseCombatTask, CharDeadException, CharRevivedException, ClaimRewardException,
)
from src.task.DomainTask import AUTO_LATEST_DOMAIN_KEY, DomainNotFoundException
from src.task.WWOneTimeTask import WWOneTimeTask
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)
RECHALLENGE_TEXT = re.compile(r'^\s*(?:重新挑战|重新挑戰|再次挑战|再次挑戰|Rechallenge)\s*$', re.IGNORECASE)


def _tacet_target_names(zone_name: str) -> tuple[str, ...]:
    """Return OCR match candidates for a named Tacet Suppression zone."""
    name = str(zone_name or '').strip()
    if not name:
        return ()
    stripped = name.replace('无音区', '').strip()
    if stripped and stripped != name:
        return (name, stripped)
    return (name,)


class TacetTask(WWOneTimeTask, BaseCombatTask):

    _abort_walk_in_combat = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.description = "Farms the selected Tacet Suppression, until no stamina. Must be able to teleport (F2)."
        self.name = "🌊 Tacet Suppression"
        self.icon = task_icon('tacet')
        self.group_name = 'Daily Activities'
        self.group_icon = task_icon('category-daily')
        self.support_schedule_task = True
        from src.task.routine import RoutineCatalog as catalog
        zones = catalog.tacet_zones()
        selection_options = [catalog.BY_SERIAL_OPTION, catalog.AUTO_LATEST_OPTION, *zones]
        default_config = {
            'Tacet Suppression Selection': catalog.BY_SERIAL_OPTION,
            'Which Tacet Suppression to Farm': 1,  # starts with 1
            AUTO_LATEST_DOMAIN_KEY: False,
        }
        self.structure = list(catalog.load_catalog()['tacet']['structure'])
        self.total_number = sum(self.structure)
        self.target_enemy_time_out = 10
        default_config.update(self.default_config)
        self.config_type['Tacet Suppression Selection'] = {
            'type': 'drop_down',
            'options': selection_options,
            'option_icons': catalog.tacet_zone_icons(),
            'sub_configs': {
                catalog.BY_SERIAL_OPTION: ['Which Tacet Suppression to Farm'],
                **{opt: [] for opt in (catalog.AUTO_LATEST_OPTION, *zones)},
            },
        }
        self.config_description = {
            'Tacet Suppression Selection': '按编号 / 自动 / 指定无音区；选「自动」将选择最新可直接挑战的无音区。',
            'Which Tacet Suppression to Farm': 'The Tacet Suppression number in the F2 list.',
            AUTO_LATEST_DOMAIN_KEY: '即使未将无音区设为「自动」，开启后也会从上往下选择最新可直接挑战的无音区（跳过未开图区域），适配多账号开图差异。',
        }
        self.default_config = default_config
        self.door_walk_method = {  # starts with 0
            0: [],
            1: [],
            2: [],
            3: [],
            4: [],
            5: [],
            6: [],
            7: [],
            8: [],
            9: [],
            10: [["a", 0.3]],
            11: [["d", 0.6]],
            12: [["a", 1.5], ["w", 3], ["a", 2.5]],
        }
        # 无音清剿单次固定 60 体力（双倍领取由 use_stamina 按 once*2 自动处理）。
        # 凝素领域/模拟领域固定 40，由各自的 ForgeryTask/SimulationTask 定义，不在此配置。
        self.stamina_once = 60

    def post_init(self):
        super().post_init()
        guide.install_target_editor(self)

    def run(self):
        super().run()
        self.ensure_main(time_out=180)
        self.wait_in_team_and_world(esc=True)
        self.farm_tacet()

    def farm_tacet(self, daily=False, used_stamina=0, config=None, max_recovery_retries=3, max_runs=0,
                   open_entry=None, enter_tacet=None):
        """Farm Tacet Suppression until stamina runs out.

        open_entry/enter_tacet let other tasks reuse this loop from another page:
        open_entry() must show the stamina bar, enter_tacet() must open the team screen.
        Both default to the F2 Tacet list selected by config.
        """
        if config is None:
            config = self.config
        if daily:
            must_use = 180 - used_stamina
        else:
            must_use = 0
        self.info_incr('used stamina', 0)
        stamina_spent = 0
        return_spent = (open_entry is not None) or bool(daily)
        recovery_retries = 0
        runs = 0
        stamina_waited = False
        stamina_confirmed = False
        self.realm_entry_at_heal_point = False
        while True:
            self.sleep(1)
            if open_entry is None:
                self.openF2Book("gray_book_boss")
            else:
                open_entry()
            current, back_up, _ = self.get_stamina()
            if current < 0 and not stamina_confirmed:
                if open_entry is None:
                    self.click_relative(0.04, 0.4, after_sleep=1.5)
                    current, back_up, _ = self.get_stamina()
                    if current < 0:
                        self.ensure_main(time_out=60)
                        self.openF2Book("gray_book_boss")
                        self.sleep(1.5)
                        current, back_up, _ = self.get_stamina()
                else:
                    self.sleep(2)
                    open_entry()
                    current, back_up, _ = self.get_stamina()
            if stamina_confirmed:
                stamina_confirmed = False
            elif current < 0:
                msg = '无法读取当前体力，中止无音清剿（避免误判体力已用尽）'
                self.log_warning(msg, notify=True)
                raise RuntimeError(msg)
            elif not (self._can_afford_with_backup(current, back_up, self.stamina_once)
                      or (must_use > 0 and (current + max(0, back_up)) >= self.stamina_once)):
                # Routine runs may wait once for natural recovery. An unlimited
                # count is capped to one run after the wait so the task ends with
                # stamina rather than burning it all again.
                waited_ok = False
                if (not stamina_waited and getattr(self, '_routine_wait_stamina', False)
                        and self.stamina_once):
                    stamina_waited = True
                    gap = getattr(self, '_routine_stamina_gap', 10)
                    if self.wait_for_stamina_enough(self.stamina_once, gap):
                        waited_ok = True
                        if (must_use == 0 and not max_runs
                                and getattr(self, '_routine_stamina_single_run', False)):
                            max_runs = 1
                if not waited_ok:
                    result = self.not_enough_stamina()
                    # Hook callers (CultivationTask) expect a spent-stamina count;
                    # default callers keep the historical None return.
                    return stamina_spent if return_spent else result

            if enter_tacet is None:
                self.open_boss_book('wuyin')
                from src.task.routine import RoutineCatalog as catalog
                selection = config.get('Tacet Suppression Selection', catalog.BY_SERIAL_OPTION)
                auto_latest = (
                    catalog.is_auto_latest(selection)
                    or bool(config.get(AUTO_LATEST_DOMAIN_KEY, False))
                    or bool(config.get('Auto Select Latest Tacet', False))
                    or bool(config.get('自动选择最新副本', False))
                )
                if auto_latest:
                    chosen = self.click_latest_direct_challenge_in_book(
                        'wuyin', region_names=catalog.tacet_region_groups())
                    self.info_set('Teleport to Tacet Suppression', chosen)
                elif selection != catalog.BY_SERIAL_OPTION and selection in catalog.tacet_zones():
                    can_probe = getattr(self, '_can_probe_attr', None)
                    if ('teleport_to_tacet' not in getattr(self, '__dict__', {})
                            and callable(can_probe)
                            and can_probe('ocr')
                            and can_probe('scroll_relative')):
                        chosen = self.click_latest_direct_challenge_in_book(
                            'wuyin',
                            target_names=_tacet_target_names(selection),
                            region_names=catalog.tacet_region_groups(),
                        )
                        self.info_set('Teleport to Tacet Suppression', chosen)
                    else:
                        self.teleport_to_tacet(catalog.tacet_serial(selection) - 1)
                else:
                    number = config.get(guide.TACET, 1)
                    if self._can_use_guide_tacet():
                        if not self._enter_guide_target(number):
                            return stamina_spent
                    else:
                        self.teleport_to_tacet(number - 1)
            else:
                enter_tacet()
            self.click_team_challenge()
            while True:
                self.wait_in_team_and_world(time_out=120)
                try:
                    self.clear_tacet_and_reach_reward()
                except CharDeadException as death_error:
                    # 两种死亡都要接住并退本重进, 否则体力刷不完:
                    # - CharRevivedException: 原地复活成功
                    # - CharDeadException: 复活失败(传送回血超时等), 曾直接冒泡
                    #   到 RoutineTask 中断整步, 导致体力没用完。
                    recovery_retries += 1
                    if recovery_retries >= max_recovery_retries:
                        self.log_info(self.tr('farm_tacet: exceeded recovery retries ({max_recovery_retries}), stop farming').format(max_recovery_retries=max_recovery_retries),
                                      notify=True)
                        try:
                            self.ensure_main(time_out=120)
                        except (TaskDisabledException, FinishedException):
                            raise
                        except Exception:
                            pass  # 清理失败不应掩盖已到上限的退出
                        return stamina_spent if return_spent else None
                    revived = isinstance(death_error, CharRevivedException)
                    self.log_info(self.tr('farm_tacet: {kind}, re-enter from F2 book').format(
                        kind='death recovered' if revived else 'revive failed'))
                    # 复活成功站在信标上可直接 F2 进本；复活失败状态未知，
                    # 先 ensure_main 退本回大世界, 再完整走传送流程重进。
                    if not revived:
                        try:
                            self.ensure_main(time_out=120)
                        except (TaskDisabledException, FinishedException):
                            raise
                        except Exception as cleanup_error:
                            self.log_warning(self.tr('Failed to leave realm after revive failure: {error}').format(error=cleanup_error))
                    self.realm_entry_at_heal_point = revived
                    break
                except ClaimRewardException as claim_error:
                    # 领奖识别失败：计入重试上限，退本回主页后从 F2 重新进本，
                    # 而不是冒泡到框架直接停任务。
                    recovery_retries += 1
                    if hasattr(self, '_save_error_screenshot'):
                        self._save_error_screenshot(f'tacet_claim_fail_{recovery_retries}')
                    if recovery_retries >= max_recovery_retries:
                        self.log_info(self.tr('farm_tacet: exceeded recovery retries ({max_recovery_retries}), stop farming').format(max_recovery_retries=max_recovery_retries),
                                      notify=True)
                        self.ensure_main(time_out=120)
                        return stamina_spent if return_spent else None
                    self.log_warning(self.tr('farm_tacet: claim reward failed ({error}), exiting domain to retry').format(error=claim_error))
                    self.ensure_main(time_out=120)
                    self.realm_entry_at_heal_point = False
                    break
                self.pick_f(handle_claim=False)
                self.sleep(2)
                if not self.has_claim_stamina():
                    # 领奖标记未出现也计一次恢复。连续失败时退本重进，避免
                    # 原逻辑 esc_cancel()+continue 在同一状态无限循环。
                    recovery_retries += 1
                    if hasattr(self, '_save_error_screenshot'):
                        self._save_error_screenshot(f'tacet_no_claim_stamina_{recovery_retries}')
                    if recovery_retries >= max_recovery_retries:
                        self.log_info(self.tr('farm_tacet: exceeded recovery retries ({max_recovery_retries}), stop farming').format(max_recovery_retries=max_recovery_retries),
                                      notify=True)
                        self.ensure_main(time_out=120)
                        return stamina_spent if return_spent else None
                    self.esc_cancel()
                    self.log_info(self.tr('is not claim treasure, re-enter from F2 book ({attempt}/{max})').format(
                        attempt=recovery_retries, max=max_recovery_retries))
                    self.ensure_main(time_out=120)
                    self.realm_entry_at_heal_point = False
                    break
                # 只剩最后一次时单倍领取，避免双倍一次记 2 次导致次数超额。
                remaining_runs = max_runs - runs if max_runs else 0
                force_single = bool(max_runs and remaining_runs <= 1)
                self._last_stamina_remaining = None
                can_continue, used = self.use_stamina(once=self.stamina_once, must_use=must_use,
                                                      force_single=force_single)
                stamina_spent += used
                self.info_incr('used stamina', used)
                self.report_stamina_used(used)
                self.sleep(4)
                # 双倍领取一次扣双份体力，次数也按两次算：
                # used=once→1 次，used=once*2→2 次，max_runs 按双倍扣减。
                runs += used // self.stamina_once if self.stamina_once else 1
                if max_runs and runs >= max_runs:
                    self._exit_tacet_reward_screen()
                    self.log_info(self.tr('reached configured run count ({runs})').format(runs=runs))
                    return stamina_spent if return_spent else None
                if not can_continue:
                    self._exit_tacet_reward_screen()
                    # 次数不限或有限次数未刷满且体力不足时，若开了等待且还没等过，
                    # 先打开 F2 体力页再等恢复，补刷一轮耗尽当天体力。
                    wants_wait = (
                        (not max_runs and getattr(self, '_routine_stamina_single_run', False))
                        or (bool(max_runs) and runs < max_runs)
                    )
                    if (wants_wait and not stamina_waited
                            and getattr(self, '_routine_wait_stamina', False)
                            and self.stamina_once):
                        stamina_waited = True
                        gap = getattr(self, '_routine_stamina_gap', 10)
                        known_rem = getattr(self, '_last_stamina_remaining', None)
                        if (open_entry is None and known_rem is not None
                                and not getattr(self, '_routine_use_backup_crystal', False)
                                and (self.stamina_once - known_rem) > gap + 1):
                            self.log_info(self.tr(
                                'Stamina short by {gap}, above the {limit} limit; skip waiting.'
                            ).format(gap=self.stamina_once - known_rem, limit=gap))
                            return stamina_spent if return_spent else None
                        if open_entry is None:
                            self.openF2Book("gray_book_boss")
                        else:
                            open_entry()
                        if self.wait_for_stamina_enough(self.stamina_once, gap):
                            if not max_runs:
                                max_runs = runs + 1  # 补刷一轮后由次数判断正常结束
                            stamina_confirmed = True
                            break  # 回外层重新进本
                    return stamina_spent if return_spent else None
                else:
                    self.rechallenge_tacet()
                must_use -= used

    def _exit_tacet_reward_screen(self):
        """退出无音区领奖结算页：优先 OCR 点击退出副本，带弹窗清理与重试，避免单次盲点卡死 120s。"""
        ex = getattr(self, '_executor', None)
        has_frame = ex is not None and hasattr(ex, 'frame')
        own_dict = getattr(self, '__dict__', {})
        can_world = has_frame or 'in_team_and_world' in own_dict
        can_ocr = has_frame or 'ocr' in own_dict
        for _ in range(3):
            if can_world and self.in_team_and_world():
                return
            if hasattr(self, 'dismiss_companion_milestone_popup') and self.dismiss_companion_milestone_popup():
                if self.wait_in_team_and_world(time_out=10, raise_if_not_found=False):
                    return
            exits = (
                self.ocr(0.20, 0.78, 0.52, 0.90, match=_EXIT_DOMAIN_BTN_RE, name='tacet_exit_domain') or []
                if can_ocr else []
            )
            if exits:
                self.click(exits[0], after_sleep=0.5)
            else:
                self.click_relative(0.365, 0.853, hcenter=True)
            if self.wait_in_team_and_world(time_out=15, raise_if_not_found=False):
                return
        if hasattr(self, 'ensure_main'):
            self.ensure_main(time_out=120)
        else:
            self.wait_in_team_and_world(time_out=120)

    def clear_tacet_and_reach_reward(self):
        """打完无音区并走到领奖点；领奖点超时但仍在副本且战斗未结束时续战再走。

        续战一次后仍识别不到领奖点时抛 ClaimRewardException，交由 farm_tacet
        的恢复循环退本重进（不再把普通识别失败冒泡到框架停任务）。
        """
        try:
            self.combat_once(target=True)
            if hasattr(self, 'find_challenge_failed_exit') and self.find_challenge_failed_exit():
                raise ClaimRewardException('challenge failed')
            self.walk_to_treasure()
        except (TaskDisabledException, FinishedException, CharDeadException, ClaimRewardException):
            raise  # 任务中止/完成/死亡/复活失败或挑战失败原样上抛
        except Exception as first_error:
            if hasattr(self, 'find_challenge_failed_exit') and self.find_challenge_failed_exit():
                raise ClaimRewardException('challenge failed') from first_error
            if not self.in_realm():
                raise ClaimRewardException(str(first_error) or type(first_error).__name__) from first_error
            in_combat = self.wait_combat(target=True, time_out=5, raise_if_not_found=False)
            can_send = getattr(self, '_executor', None) is not None or 'send_key' in getattr(self, '__dict__', {})
            if not in_combat and can_send:
                # 副本内宝箱未出现且原地锁不到怪时，向前迈一步再查一次战斗状态（应对残留残血/被击退敌人）
                self.send_key('w', down_time=0.35)
                in_combat = self.wait_combat(target=True, time_out=4, raise_if_not_found=False)
            if not in_combat:
                raise ClaimRewardException(str(first_error) or type(first_error).__name__) from first_error
            logger.info('Tacet reward is unavailable and combat is still active. Resuming in the same arena.')
            self.combat_once(target=True, wait_combat_time=5)
            try:
                self.walk_to_treasure()
            except (TaskDisabledException, FinishedException, CharDeadException):
                raise
            except Exception as second_error:
                raise ClaimRewardException(str(second_error) or type(second_error).__name__) from second_error

    def find_rechallenge_button(self):
        buttons = self.ocr(0.54, 0.81, 0.72, 0.90, match=RECHALLENGE_TEXT)
        return buttons[0] if buttons else None

    def rechallenge_tacet(self):
        """优先 OCR 识别「重新挑战」按钮，找不到时沿用旧固定坐标兜底。"""
        # 通用实现在 BaseWWTask, Domain/Tacet 共用同一套 OCR + 坐标兜底。
        return self.rechallenge(ocr_box=(0.54, 0.81, 0.72, 0.90),
                                fallback=(0.640, 0.851))

    def not_enough_stamina(self, back=True):
        self.log_info(self.tr('used all stamina'))
        if back:
            self.back(after_sleep=1)

    def _can_use_guide_tacet(self):
        if 'teleport_to_tacet' in getattr(self, '__dict__', {}):
            return False
        executor = getattr(self, '_executor', None)
        if executor is None or getattr(executor, 'device_manager', None) is None:
            return False
        try:
            return (self.game_lang == 'zh_CN'
                    and abs(self.width / max(1, self.height) - 16 / 9) <= .02)
        except Exception:
            return False

    def _enter_guide_target(self, number):
        if type(number) is not int or not 1 <= number <= self.total_number:
            self.log_warning(f'无音区序号无效（{number}），跳过本次无音区')
            self.back(after_sleep=1)
            return False
        self.info_set('Teleport to Tacet Suppression', number)
        for attempt in range(2):
            if attempt:
                self.openF2Book('gray_book_boss')
                self.open_boss_book('wuyin')
            try:
                guide.GuideRows.select(self, number)
            except guide.TargetNotFound:
                state = 'not_found'
            except WaitFailedException:
                # A locked map may have no travel feature, inspect its message.
                state = guide.tacet_destination(self)
            else:
                state = guide.tacet_destination(self)
            if state == 'team':
                return True
            self.screenshot(f'Tacet_{number}_{state}')
            guide.return_to_world(self, f'无音区 {number} 未能确认编队')
            if state == 'locked':
                break
        return False

    def teleport_to_tacet(self, index):
        self.info_set('Teleport to Tacet Suppression', index)
        if not 0 <= index < self.total_number:
            raise IndexError(self.tr('Index out of range, max is {total_number}').format(total_number=self.total_number))
        is_team = self.click_on_book_target(index + 1, self.total_number, self.structure)
        if not is_team:
            raise DomainNotFoundException(
                self.tr('Tacet Suppression #{serial}: not directly challengeable').format(serial=index + 1))
        return True
