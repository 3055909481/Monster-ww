import random
import re


from Mon import Logger, TaskDisabledException
from src.Labels import Labels
from src.task import guide_targets as guide
from src.task.BaseWWTask import CONTINUE_PROMPT_PATTERN, NOTIFICATION_RED, f_white_color, number_re
from src.task.CultivationTask import CultivationTask
from src.task.FarmEchoTask import FarmEchoTask
from src.task.ForgeryTask import ForgeryTask
from src.task.GardenTask import GardenTask
from src.task.MergeEchoTask import MergeEchoTask
from src.task.NightmareNestTask import NightmareNestTask
from src.task.TacetTask import TacetTask
from src.task.SimulationTask import SimulationTask
from src.task.WWOneTimeTask import WWOneTimeTask
from src.task.BaseCombatTask import BaseCombatTask
from src.task.EchoBoxMixin import EchoBoxMixin
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)

BATTLE_PASS_TITLE = re.compile(r'^(?:先[约約][电電][台臺]|Pioneer\s*Podcast|先駆ラジオ)$', re.I)
BATTLE_PASS_UNLOCK = re.compile(r'^(?:立即解[锁鎖]|Unlock Now)$', re.I)
BATTLE_PASS_CONFIRM = re.compile(r'^(?:确定|確定|Confirm|OK)$', re.I)
EVENTS_HEADER = re.compile(r'^(推荐活动|推薦活動|Featured Events|Recommended Events|Events)$', re.I)
GIFT_EVENT = re.compile(r'赠礼|贈禮|签到|簽到|献礼|獻禮|\b(?:gifts?|check[ -]?in|log[ -]?in)\b', re.I)
CLAIM_CARD = re.compile(r'^(可[领領]取|Claimable|Claim)$', re.I)
CHECK_IN_STATE = re.compile(r'^(?:[待已](?:签到|簽到|[领領]取)|Claimed|Locked|Not Claimed)$', re.I)
CLAIM_GIFT = re.compile(r'^(?:(?:免费|免費|全部|可)?[领領]取(?:[奖獎][励勵])?|Claim(?: All| Rewards?)?)$', re.I)
GIFT_RESTRICTIONS = re.compile(r'购买|購買|消耗|充值|自选|自選|兑换|兌換|purchase|spend|select one|exchange', re.I)
REWARD_POPUP = re.compile(r'^(?:获得|獲得|获得物品|獲得物品|获得奖励|獲得獎勵|Items Obtained|Rewards Obtained)$', re.I)

CHECK_WEEKLY_GARDEN = 'Check Weekly Garden'
AUTO_FARM_NIGHTMARE_NEST = 'Auto Farm all Nightmare Nest'
MERGE_ECHO_IF_DISCARDED_OVER_1000 = 'Merge Echo If discarded > 1000'
TELEPORT_AND_FARM_4C_ECHO = 'Teleport and Farm 4C Echo'
ADDITIONAL_TASKS = 'Additional Tasks to Run After Daily Task'
USE_ECHO_BOX_FOR_DAILY = 'Use Echo Box for Daily Echo'
CULTIVATION_TARGET = 'Cultivation Target'


_SETTINGS_SCREEN_RE = re.compile(
    r'其他[设設]置|声\s*音|聲\s*音|图\s*像|圖\s*像|Other\s*Settings|Audio|Graphics',
    re.IGNORECASE,
)
_OTHER_SETTINGS_RE = re.compile(
    r'其他[设設]置|Other\s*Settings|账\s*[户戶]|Account',
    re.IGNORECASE,
)
_REDEEM_ROW_RE = re.compile(r'兑[换換][码碼]|Redemption\s*Code', re.IGNORECASE)
_REDEEM_BTN_RE = re.compile(r'^(?:兑[换換]|Redeem)$', re.IGNORECASE)
_REDEEM_DIALOG_HINT_RE = re.compile(
    r'兑[换換][码碼]|Redemption\s*Code|请[输輸]入|Enter|确[认認]|Confirm|取\s*消|Cancel',
    re.IGNORECASE,
)
_REDEEM_PLACEHOLDER_RE = re.compile(r'请[输輸]入|Enter', re.IGNORECASE)
_REDEEM_CONFIRM_RE = re.compile(r'^(?:确[认認]|Confirm|Redeem|OK)$', re.IGNORECASE)
_REDEEM_NOTICE_DISMISS_RE = re.compile(r'^(?:确[认認]|确定|確定|Confirm|OK|取\s*消|Cancel)$', re.IGNORECASE)
_REDEEM_SUCCESS_RE = re.compile(
    r'兑[换換]成功|请前往[邮郵]箱|前往[邮郵]件|reward.*sent|redemption\s*succeed|redeem.*success|claimed\s*via\s*mail',
    re.IGNORECASE,
)
_REDEEM_TERMINAL_ERR_RE = re.compile(
    r'已使用|已兑[换換]|已[过過]期|无\s*效|無\s*效|不存在|上限|失效|格式[错錯][误誤]|already|expired|invalid|limit|claimed|cannot\s*be\s*used|incorrect',
    re.IGNORECASE,
)


class DailyTask(EchoBoxMixin, WWOneTimeTask, BaseCombatTask):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "📅 Daily Task"
        self.icon = task_icon('daily')
        self.group_name = 'Daily Activities'
        self.group_icon = task_icon('category-daily')
        self.support_schedule_task = True
        self.support_tasks = ["Tacet Suppression", "Forgery Challenge", "Simulation Challenge", CULTIVATION_TARGET]
        from src.task.routine import RoutineCatalog as catalog
        tacet_zones = catalog.tacet_zones()
        tacet_options = [catalog.BY_SERIAL_OPTION, catalog.AUTO_LATEST_OPTION, *tacet_zones]
        forgery_regions = catalog.forgery_region_names()
        forgery_options = [catalog.BY_SERIAL_OPTION, catalog.AUTO_LATEST_OPTION, *forgery_regions]
        weapons = catalog.forgery_weapon_types()
        sim_regions = catalog.simulation_regions()
        sim_options = [catalog.AUTO_LATEST_OPTION, *sim_regions]
        self.default_config = {
            'Which to Farm': self.support_tasks[0],
            'Tacet Suppression Selection': catalog.BY_SERIAL_OPTION,
            'Which Tacet Suppression to Farm': 1,  # starts with 1
            'Auto Select Latest Tacet': False,
            'Forgery Region': catalog.BY_SERIAL_OPTION,
            'Which Forgery Challenge to Farm': 1,  # starts with 1
            'Weapon Type': weapons[0],
            'Auto Select Latest Forgery': False,
            'Region Selection': sim_regions[0],
            'Material Selection': 'Shell Credit',
            'Auto Select Latest Simulation': False,
            'Farm Nightmare Nest for Daily Echo': True,
            USE_ECHO_BOX_FOR_DAILY: False,
            ADDITIONAL_TASKS: [CHECK_WEEKLY_GARDEN],
        }
        self.config_description = {
            'Tacet Suppression Selection': '按编号 / 自动 / 指定无音区；选「自动」将选择最新可直接挑战的无音区。',
            'Which Tacet Suppression to Farm': 'The Tacet Suppression number in the F2 list.',
            'Auto Select Latest Tacet': '即使未将无音区设为「自动」，开启后也会自动选择最新可直接挑战的无音区（跳过未开图区域），适配多账号开图差异。',
            'Forgery Region': '按编号 / 自动 / 指定地区；选「自动」将选择对应武器最新可直接挑战的副本。',
            'Which Forgery Challenge to Farm': 'The Forgery Challenge number in the F2 list.',
            'Weapon Type': '长刃 / 迅刃 / 佩枪 / 臂铠 / 音感仪。',
            'Auto Select Latest Forgery': '即使未将凝素地区设为「自动」，开启后也会自动选择最新可直接挑战的副本（跳过未开图区域），适配多账号开图差异。',
            'Region Selection': '自动 / 瑾珑·梦州 / 索拉里斯之极·拉海洛 / 黎那汐塔 / 瑾珑·今州',
            'Auto Select Latest Simulation': '即使未将模拟领域设为「自动」，开启后也会自动选择最新可直接挑战的副本（跳过未开图区域），适配多账号开图差异。',
            'Which to Farm': 'Cultivation Target follows the Guidebook cultivation target and the '
                             'Cultivation Resource Farm task settings (Simplified Chinese, 16:9).',
            'Material Selection': 'Resonator EXP / Weapon EXP / Shell Credit',
            'Farm Nightmare Nest for Daily Echo': 'Farm 1 Echo from Nightmare Nest to complete Daily Task when needed.',
            USE_ECHO_BOX_FOR_DAILY: 'When needed (180 Waveplate task completed but activity still below 100), use an Echo box from the Bag to obtain an Echo and complete daily activities.',
            ADDITIONAL_TASKS: 'Nightmare Nest runs after stamina farming. If Tacet Suppression yielded rewards, '
                              'daily rewards are claimed before Nightmare Nest.',
        }
        material_option_list = ['Resonator EXP', 'Weapon EXP', 'Shell Credit']
        forgery_sub = {catalog.BY_SERIAL_OPTION: ['Which Forgery Challenge to Farm']}
        for opt in (catalog.AUTO_LATEST_OPTION, *forgery_regions):
            forgery_sub[opt] = ['Weapon Type']
        self.config_type = {
            'Which to Farm': {
                'type': "drop_down",
                'options': self.support_tasks,
                'sub_configs': {
                    'Tacet Suppression': [
                        'Tacet Suppression Selection',
                        'Auto Select Latest Tacet',
                    ],
                    'Forgery Challenge': [
                        'Forgery Region',
                        'Auto Select Latest Forgery',
                    ],
                    'Simulation Challenge': [
                        'Region Selection',
                        'Material Selection',
                        'Auto Select Latest Simulation',
                    ],
                    CULTIVATION_TARGET: [],
                }
            },
            'Tacet Suppression Selection': {
                'type': 'drop_down',
                'options': tacet_options,
                'sub_configs': {
                    catalog.BY_SERIAL_OPTION: ['Which Tacet Suppression to Farm'],
                    **{opt: [] for opt in (catalog.AUTO_LATEST_OPTION, *tacet_zones)},
                },
            },
            'Forgery Region': {
                'type': 'drop_down',
                'options': forgery_options,
                'sub_configs': forgery_sub,
            },
            'Weapon Type': {
                'type': 'drop_down',
                'options': weapons,
            },
            'Region Selection': {
                'type': 'drop_down',
                'options': sim_options,
            },
            'Material Selection': {
                'type': 'drop_down',
                'options': material_option_list
            },
            ADDITIONAL_TASKS: {
                'type': 'multi_selection',
                'options': [
                    CHECK_WEEKLY_GARDEN,
                    AUTO_FARM_NIGHTMARE_NEST,
                    MERGE_ECHO_IF_DISCARDED_OVER_1000,
                    TELEPORT_AND_FARM_4C_ECHO,
                ],
            },
        }
        self.add_exit_after_config()
        self.description = "Login, claim monthly card, farm echo, and claim daily reward"

    def post_init(self):
        super().post_init()
        guide.install_target_editor(self)

    def run(self):
        self.validate_additional_tasks()

        WWOneTimeTask.run(self)
        self.logged_in = False
        self.ensure_main(time_out=180)
        self.leave_realm_after_login()
        self.redeem_codes_once()

        additional_tasks = self.config.get(ADDITIONAL_TASKS) or []
        condition1 = AUTO_FARM_NIGHTMARE_NEST in additional_tasks
        condition2 = self.config.get('Farm Nightmare Nest for Daily Echo')

        used_stamina, daily_reward_ready = self.open_daily()
        need_stamina = not daily_reward_ready and used_stamina < 180
        target = self.config.get('Which to Farm', self.support_tasks[0])
        # CultivationTask requires Simplified Chinese game UI (game_lang, not app UI locale).
        cultivation_task = (
            self.get_task_by_class(CultivationTask)
            if target == CULTIVATION_TARGET and self.game_lang == 'zh_CN'
            else None
        )
        if target == CULTIVATION_TARGET and cultivation_task is None:
            # CultivationTask is only registered for zh_CN (supported_languages).
            self.log_info(self.tr('Cultivation Target requires Simplified Chinese; farming Tacet Suppression instead.'),
                          notify=True)
            target = self.support_tasks[0]

        # Stamina farming first: if it yielded rewards, claim the daily reward
        # before Nightmare Nest so the guidebook is not closed by the nest run.
        tacet_farmed = False
        if need_stamina:
            if target == CULTIVATION_TARGET:
                try:
                    spent = cultivation_task.farm_cultivation(daily=True, used_stamina=used_stamina)
                    tacet_farmed = spent > 0
                except TaskDisabledException:
                    raise
                except Exception as e:
                    self.log_error(self.tr('CultivationTask Failed'), e)
                    self.ensure_main(time_out=180)
            elif target == self.support_tasks[0]:
                try:
                    spent = self.get_task_by_class(TacetTask).farm_tacet(daily=True, used_stamina=used_stamina,
                                                                         config=self.config)
                    tacet_farmed = bool(spent and spent > 0)
                except TaskDisabledException:
                    raise
                except Exception as e:
                    self.log_error(self.tr('TacetTask Failed'), e)
                    self.ensure_main(time_out=180)
            elif target == self.support_tasks[1]:
                try:
                    self.get_task_by_class(ForgeryTask).farm_forgery(daily=True, used_stamina=used_stamina,
                                                                     config=self.config)
                except TaskDisabledException:
                    raise
                except Exception as e:
                    self.log_error(self.tr('ForgeryTask Failed'), e)
                    self.ensure_main(time_out=180)
            else:
                try:
                    self.get_task_by_class(SimulationTask).farm_simulation(daily=True, used_stamina=used_stamina,
                                                                           config=self.config)
                except TaskDisabledException:
                    raise
                except Exception as e:
                    self.log_error(self.tr('SimulationTask Failed'), e)
                    self.ensure_main(time_out=180)
            self.sleep(4)

        if tacet_farmed:
            self.claim_daily()

        need_nightmare = condition1 or (
                condition2
                and not daily_reward_ready
                and target != self.support_tasks[0]
                # Cultivation target already clears its echo set Nightmare Nest.
                and not (cultivation_task and need_stamina and cultivation_task.nightmare_enabled())
        )
        if need_nightmare:
            nightmare_task = self.get_task_by_class(NightmareNestTask)
            try:
                # 仅跳过启动阶段首次 ensure_main，绝不覆盖整个运行期的 ensure_main，
                # 否则巢穴内死亡复活时 revive_action -> ensure_main 会变成空操作导致卡死！
                nightmare_task._skip_initial_ensure_main = not tacet_farmed

                if condition1:
                    self.log_debug('Auto Farm all Nightmare Nest')
                    self.run_task_by_class(NightmareNestTask)
                elif condition2:
                    self.log_debug('Farm Nightmare Nest for Daily Echo')
                    nightmare_task.run_capture_mode()
            except TaskDisabledException:
                raise
            except Exception as e:
                self.log_error(self.tr('NightmareNestTask Failed'), e)
                self.screenshot('NightmareNestTask')
                self.ensure_main(time_out=180)
            finally:
                nightmare_task._skip_initial_ensure_main = False

        if not tacet_farmed:
            self.claim_daily()

        self.claim_mail()
        self.sleep(1)
        self.claim_battle_pass()
        self.run_additional_tasks()
        if self.config.get(USE_ECHO_BOX_FOR_DAILY, False):
            self.complete_daily_with_echo_box()
        self.log_info(self.tr('Daily Task Completed'), notify=True)

    def leave_realm_after_login(self, time_out=20):
        """Leave a realm the game logged back into, so the daily starts in the open world.

        ensure_main() sends Esc while the game loads. In a realm that opens the "Leave now?" dialog,
        and right after a login the team HUD is still drawn behind it, so is_main() returns True
        while in_realm() cannot see the realm. The guidebook does not open there (#1802).
        """

        def in_open_world():
            if self.in_world():
                return True
            if self.in_realm():
                self.log_info('Daily Task started inside a realm, leaving it first')
                self.esc_world_confirm()
            elif self.find_one([Labels.confirm_btn_hcenter_vcenter, Labels.confirm_btn_highlight_hcenter_vcenter]):
                self.log_info('a dialog covers the HUD after login, closing it')
                self.back(after_sleep=2)
            return False

        if not self.wait_until(in_open_world, time_out=time_out, raise_if_not_found=False) and not self.in_world():
            self.log_info('world icon not found after login, continuing')

    def complete_daily_with_echo_box(self):
        """原日常领取完成后检查积分，仅在 180 活跃度任务已完成且仍不足 100 时使用声骸箱。

        不改变梦魇或体力流程；180 任务未完成、积分读不清、无箱子或开箱失败时继续后续日常。
        """
        completed = False
        try:
            self._echo_box_step(self.tr('Checking daily activity after claiming rewards'))
            self.openF2Book('gray_book_quest')
            self.click(0.17, 0.12, after_sleep=1)
            points = self._wait_for_daily_points()
            if points is None:
                self.log_info(self.tr('Could not read daily activity. No Echo box was used.'))
            elif points < 100 and not self._is_180_stamina_task_completed(points=points):
                self.log_info(self.tr('180 Waveplate daily task is not completed yet. No Echo box was used.'))
            elif points < 100:
                self.ensure_main()
                if self.use_one_echo_box():
                    self.ensure_main()
                    self.log_info(self.tr('Claiming daily rewards after using one Echo box'))
                    self.claim_daily()
                    completed = True
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_error(self.tr('Echo box daily completion failed; continuing daily tasks: {error}').format(
                error=error))
            self.screenshot('DailyEcho_box_failed')

        # 满分、读不清和无箱子时也可能停留在清单或背包，结束时恢复主界面。
        # 不使用 finally 恢复页面，确保手动停止后不再操作游戏。
        try:
            self.ensure_main()
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_error(self.tr('Could not return to the open world after the Echo box step: {error}').format(
                error=error))
            self.screenshot('DailyEcho_return_failed')
        return completed

    def _read_180_stamina_progress(self):
        """在当前活跃度列表中读取 X/180 进度值；未找到返回 None。"""
        boxes = self.ocr(0.1, 0.1, 0.5, 0.78, match=re.compile(r'^(\d+)\s*/\s*180$'))
        if not boxes:
            return None
        match = re.search(r'(\d+)\s*/\s*180', boxes[0].name)
        return int(match.group(1)) if match else None

    def _is_180_stamina_task_completed(self, points=None):
        """判断「累计消耗180点结晶波片」任务是否已完成。

        只有在 180 体力任务已完成（180/180）时才允许用声骸箱补充活跃度；
        未完成（如 120/180）或无法确认完成状态时返回 False。
        """
        if points is not None and points < 60:
            return False
        progress = self._read_180_stamina_progress()
        if progress is None:
            self.click(0.974, 0.6, after_sleep=1)
            progress = self._read_180_stamina_progress()
        if progress is None:
            self.click(0.974, 0.74, after_sleep=1)
            progress = self._read_180_stamina_progress()
        return progress is not None and progress >= 180

    def _row1_is_proceed(self):
        """检查活跃度首行右侧按钮是否为「前往」（避免模板漏检时误点跳转）。"""
        row1_box = self.box_of_screen(0.803, 0.189, 0.960, 0.312)
        if self.find_one('boss_proceed', box=row1_box):
            return True
        return bool(self.ocr(0.803, 0.189, 0.960, 0.312, match=re.compile(r'前往|Proceed', re.IGNORECASE)))

    def claim_activity_points(self):
        """领取每日面板上已完成任务的活跃度点数，使活跃度数值到账。

        与 claim_daily 中相同：打开面板后若首项没有「前往」按钮（说明任务已完成、
        显示「领取」），就点击领取。开箱完成声骸任务后再次调用，可让 +20 活跃度
        到账后再判断。返回本次是否点到领取。
        """
        try:
            self.openF2Book('gray_book_quest')
            self.click(0.17, 0.12, after_sleep=1)
            if not self._row1_is_proceed():
                self.log_info(self.tr('no_boss_proceed, click claim activity points'))
                self.click(0.885, 0.250, after_sleep=2)
                return True
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_error(self.tr('Could not claim daily activity points: {error}').format(error=error))
        return False

    def claim_daily_with_echo_box_topup(self, use_echo_box=False):
        """领取活跃度奖励；仅在 180 体力任务已完成且仍不足 100 时用声骸箱补齐再领取。

        供日常一条龙与自定义任务流的领取步骤调用。先领取已完成任务的任务活跃度，再判断数值，
        避免把「已完成但未领取」的活跃度误判为不足；同时确认 180 体力任务已完成（180/180）。
        开箱完成任务后再次领取活跃度并重新判断。读取失败、无箱子或开箱异常都会降级为原样的领取动作。
        """
        if not use_echo_box:
            self.claim_daily()
            return False
        used = False
        try:
            self._echo_box_step(self.tr('Claiming daily activity before checking rewards'))
            self.claim_activity_points()
            points = self._wait_for_daily_points()
            if points is None:
                self.log_info(self.tr('Could not read daily activity. Claiming rewards without an Echo box.'))
            elif points >= 100:
                self.log_info(self.tr('Daily activity already reached 100; claiming rewards directly'))
                self.claim_daily(already_open=True)
                return used
            elif points < 100:
                if not self._is_180_stamina_task_completed(points=points):
                    self.log_info(self.tr(
                        '180 Waveplate daily task is not completed yet. Claiming rewards without an Echo box.'
                    ))
                else:
                    self.ensure_main()
                    if self.use_one_echo_box():
                        used = True
                        self.ensure_main()
                        self.log_info(self.tr('Claiming activity from the Echo box task before checking again'))
                        self.claim_activity_points()
                        points = self._wait_for_daily_points()
                        if points is not None and points >= 100:
                            self.log_info(self.tr('Daily activity is full after using one Echo box'))
                            self.claim_daily(already_open=True)
                            return used
                        else:
                            self.log_info(self.tr('Daily activity is still below 100 after using one Echo box'))
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_error(self.tr('Echo box top-up before claim failed; claiming rewards anyway: {error}').format(
                error=error))
            self.screenshot('DailyEcho_topup_failed')
            try:
                self.ensure_main()
            except TaskDisabledException:
                raise
            except Exception:
                pass
        self.claim_daily()
        return used

    def validate_additional_tasks(self):
        additional_tasks = self.config.get(ADDITIONAL_TASKS) or []
        if TELEPORT_AND_FARM_4C_ECHO in additional_tasks:
            farm_echo_task = self.get_task_by_class(FarmEchoTask)
            if farm_echo_task.config.get('Teleport to Boss', 'No') == 'No':
                raise Exception(
                    self.tr(
                        'Teleport and Farm 4C Echo requires "Teleport to Boss" to be enabled in Farm Echo Task.'
                    )
                )
        if AUTO_FARM_NIGHTMARE_NEST in additional_tasks:
            nightmare_task = self.get_task_by_class(NightmareNestTask)
            if not nightmare_task.config.get('Which to Farm'):
                raise Exception(
                    self.tr(
                        'Auto Farm all Nightmare Nest requires at least one "Which to Farm" option.'
                    )
                )
        return True

    def run_additional_tasks(self):
        additional_tasks = self.config.get(ADDITIONAL_TASKS) or []
        if CHECK_WEEKLY_GARDEN in additional_tasks:
            self.check_weekly_garden()
        if MERGE_ECHO_IF_DISCARDED_OVER_1000 in additional_tasks:
            self.check_discarded_echo()
        if TELEPORT_AND_FARM_4C_ECHO in additional_tasks:
            self.log_info(self.tr('Daily task completed, start teleport to farm 4C echo'), notify=True)
            self.run_task_by_class(FarmEchoTask)

    def check_weekly_garden(self, raise_on_error=False):
        self.info_set('current task', 'check weekly garden')
        self.log_info(self.tr('check weekly garden'))
        try:
            garden_task = self.get_task_by_class(GardenTask)
            garden_task.open_garden_weekly_page()
            if garden_task.is_weekly_garden_completed():
                self.log_info(self.tr('weekly garden already completed'))
                self._record_profile_weekly_garden(True)
                self.ensure_main(time_out=60)
                return True
            self.log_info(self.tr('weekly garden not completed, run GardenTask'))
            self.run_task_by_class(GardenTask)
            self._record_profile_weekly_garden(True)
            self.report_reward('weekly_garden')
            return True
        except TaskDisabledException:
            raise
        except Exception as e:
            self.log_error(self.tr('GardenTask Failed'), e)
            self.screenshot('GardenTask')
            try:
                self.ensure_main(time_out=180)
            except Exception:
                pass
            if raise_on_error:
                raise
            return False

    def check_discarded_echo(self):
        self.info_set('current task', 'check discarded echo')
        self.log_info(self.tr('check discarded echo'))
        merge_echo_task = self.get_task_by_class(MergeEchoTask)
        old_notify_if_not_enough = merge_echo_task.notify_if_not_enough
        old_allow_standard_fusion = getattr(merge_echo_task, '_allow_standard_fusion', True)
        try:
            merge_echo_task.notify_if_not_enough = False
            merge_echo_task._allow_standard_fusion = False
            self.run_task_by_class(MergeEchoTask)
        except TaskDisabledException:
            raise
        except Exception as e:
            self.log_error(self.tr('MergeEchoTask Failed'), e)
            self.screenshot('MergeEchoTask')
            self.ensure_main(time_out=180)
        finally:
            merge_echo_task.notify_if_not_enough = old_notify_if_not_enough
            merge_echo_task._allow_standard_fusion = old_allow_standard_fusion

    def battle_pass_open(self):
        # A number alone can also appear over the world HUD.
        if self.in_team()[0] or self.in_world():
            return False
        if self.is_browser():
            if self.find_one(Labels.esc_setting):
                return False
            if len(self.ocr(0.048, 0.03, 0.23, 0.095, match=BATTLE_PASS_TITLE)) != 1:
                return False
            # The level badge sits to the left of the XP fraction.
            return len(self.ocr(0.12, 0.17, 0.20, 0.26, match=re.compile(r'^(?:Lv\.?\s*)?\d{1,3}$', re.I))) == 1
        return bool(self.ocr(0.2, 0.13, 0.32, 0.22, match=re.compile(r'\d+')))

    def _terminal_battle_pass(self):
        if not self.find_one(Labels.esc_setting):
            return None
        entries = self.ocr(0.40, 0.20, 0.94, 0.36, match=BATTLE_PASS_TITLE)
        return entries[0] if len(entries) == 1 else None

    def _open_battle_pass(self):
        if self.is_browser():
            # Escape opens the Terminal without holding a browser modifier.
            self.send_key('esc')
            entry = self.wait_until(self._terminal_battle_pass, time_out=5, settle_time=0.3)
            if not entry:
                return False
            # The icon is directly above its caption in the first row.
            self.click(entry.center()[0], round(self.height * 0.19))
        else:
            try:
                self.send_key_down('alt')
                self.sleep(0.05)
                self.click_relative(0.86, 0.05)
            finally:
                self.send_key_up('alt')
        return self.wait_until(self.battle_pass_open, time_out=10, settle_time=1)

    def _battle_pass_reward_button(self):
        # Read a single frame. The paid unlock and free dismissal share a row.
        # With the paid channel unlocked the game skips that prompt and leaves
        # a reward summary that expects a click on its continue text.
        texts = self.ocr(0.16, 0.18, 0.84, 0.96, threshold=0.8)
        if not self.find_boxes(texts, REWARD_POPUP, self.box_of_screen(0.35, 0.19, 0.65, 0.34)):
            return None
        if self.find_boxes(texts, GIFT_RESTRICTIONS):
            return None
        unlock = self.find_boxes(texts, BATTLE_PASS_UNLOCK)
        confirm = self.find_boxes(texts, BATTLE_PASS_CONFIRM)
        if unlock or confirm:
            if len(unlock) != 1 or len(confirm) != 1:
                return None
            if not self.find_boxes(unlock, boundary=self.box_of_screen(0.21, 0.85, 0.46, 0.96)):
                return None
            if self.find_boxes(confirm, boundary=self.box_of_screen(0.54, 0.85, 0.79, 0.96)):
                return confirm[0]
            return None
        prompts = self.find_boxes(texts, CONTINUE_PROMPT_PATTERN,
                                  self.box_of_screen(0.22, 0.82, 0.78, 0.96))
        return prompts[0] if len(prompts) == 1 else None

    def _wait_for_battle_pass_rewards(self):
        confirmed = False

        def page_ready():
            nonlocal confirmed
            if button := self._battle_pass_reward_button():
                if not confirmed:
                    self.click(button, after_sleep=0.5)
                    confirmed = True
                return False
            return self.battle_pass_open()

        return self.wait_until(page_ready, time_out=10, settle_time=1)

    def claim_battle_pass(self):
        self.log_info(self.tr('battle pass'))
        opened = self._open_battle_pass()
        if opened:
            self.click_relative(0.04, 0.3, after_sleep=1)
            self.click_relative(0.68, 0.91, hcenter=True, after_sleep=3)
            self.click_relative(0.04, 0.17, after_sleep=2)
            # Never send the claim coordinate through a dialog left by the first tab.
            opened = self._wait_for_battle_pass_rewards()
            if opened:
                self.click_relative(0.68, 0.91, hcenter=True, after_sleep=2)
                opened = self._wait_for_battle_pass_rewards()
                if opened:
                    self.report_reward('battle_pass')
        if not opened:
            self.log_warning(self.tr('Battle Pass page not detected. Skipping rewards.'), screenshot=True)
        self.ensure_main()
        return bool(opened)

    def claim_version_rewards(self):
        self.info_set('current task', 'check version rewards')
        try:
            self.send_key('f1', after_sleep=1.5)
            self.check_event_gifts()
        except TaskDisabledException:
            raise
        except Exception as e:
            self.log_warning(f'Skipping event gifts: {e}')
        self.ensure_main(time_out=20)
        try:
            self.claim_mail(only_if_new=True)
        except TaskDisabledException:
            raise
        except Exception as e:
            self.log_warning(f'Skipping version mail: {e}')
            self.ensure_main(time_out=20)

    def check_event_gifts(self):
        visited = set()
        for _ in range(3):
            texts = self.ocr(log=False)
            if not self.find_boxes(texts, EVENTS_HEADER, self.box_of_screen(0, 0, 0.3, 0.12)):
                return
            sidebar = self.box_of_screen(0.078, 0.12, 0.21, 0.95)
            for event in self.find_boxes(texts, GIFT_EVENT, sidebar):
                if event.name in visited:
                    continue
                visited.add(event.name)
                self.click(event, after_sleep=1.2)
                if not self.claim_event_gift(event.name):
                    return
            arrow = self.box_of_screen(0.135, 0.925, 0.153, 0.945)
            if self.calculate_color_percentage(NOTIFICATION_RED, arrow) < 0.25:
                return
            self.click(arrow, after_sleep=1)

    def claim_event_gift(self, name):
        texts = self.ocr(log=False)
        title = self.box_of_screen(0.5, 0.09, 1, 0.25)
        if not any(b.name == name for b in self.find_boxes(texts, boundary=title)):
            return True
        if self.find_boxes(texts, GIFT_RESTRICTIONS, self.box_of_screen(0.22, 0.1, 1, 0.96)):
            return True
        cards = self.box_of_screen(0.5, 0.3, 1, 0.86)
        targets = self.find_boxes(texts, CLAIM_CARD, cards)
        if len(targets) > 1:
            grid = self._check_in_days(name, texts)
            if grid:
                return self._claim_check_in_days(name, grid)
        if not self.find_boxes(texts, CHECK_IN_STATE, cards):
            targets = self.find_boxes(texts, CLAIM_GIFT, self.box_of_screen(0.74, 0.87, 0.98, 0.96))
        if len(targets) != 1:
            return True
        return self._claim_one_gift(name, targets[0])

    def _claim_one_gift(self, name, button):
        self.log_info(f'Claiming event gift: {name}')
        self.click(button, after_sleep=1.5)
        if not self.ocr(0.3, 0.15, 0.7, 0.35, match=REWARD_POPUP, log=False):
            # Stop on an unexpected dialog. Returning to the world will cancel it.
            return False
        self.back(after_sleep=1)
        return True

    def _check_in_days(self, name, texts):
        # Require a complete, numbered CN seven-day grid. The last card spans two columns.
        if not self.find_boxes(texts, EVENTS_HEADER, self.box_of_screen(0, 0, 0.3, 0.12)):
            return
        if len(self.find_boxes(texts, name, self.box_of_screen(0.5, 0.09, 1, 0.25))) != 1:
            return
        if self.find_boxes(texts, GIFT_RESTRICTIONS, self.box_of_screen(0.22, 0.1, 1, 0.96)):
            return
        panel = self.box_of_screen(0.5, 0.3, 1, 0.86)
        labels = self.find_boxes(texts, re.compile(r'^(?:可领取|已领取|待签到)$'), panel)
        digits = self.find_boxes(texts, re.compile(r'^0[1-7]$'), panel)
        if len(labels) != 7 or len(digits) != 7 or self.find_boxes(texts, REWARD_POPUP):
            return
        if self.find_boxes(texts, re.compile('补签|支付|确认|奖励预览'), self.box_of_screen(0.22, 0.1, 1, 0.96)):
            return

        # Match each day to its own label, independent of OCR traversal order.
        def at(box, x, y):
            bx, by = box.center()
            return (box.confidence >= 0.93 and abs(bx / self.width - x) < 0.025
                    and abs(by / self.height - y) < 0.025)

        result = []
        for day in range(7):
            row, col = divmod(day, 4)
            x = 0.568 + col * 0.1094
            number = [b.name for b in digits if at(b, x, 0.346 + row * 0.272)]
            label = [b for b in labels if at(b, x + (0.081 if day == 6 else 0.027), 0.544 + row * 0.272)]
            if number != [f'{day + 1:02}'] or len(label) != 1:
                return
            if result and result[-1].name == '待签到' and label[0].name != '待签到':
                return
            result.append(label[0])
        return result

    def _claim_check_in_days(self, name, grid):
        expected = [box.name for box in grid]
        # One claim per observed day. Never proceed from a stale button or changed page.
        while '可领取' in expected:
            self.next_frame()
            grid = self._check_in_days(name, self.ocr(log=False))
            if not grid or [box.name for box in grid] != expected:
                return False
            day = expected.index('可领取')
            if not self._claim_one_gift(name, grid[day]):
                return False
            expected[day] = '已领取'
            grid = self._check_in_days(name, self.ocr(log=False))
            if not grid or [box.name for box in grid] != expected:
                return False
        return True

    def open_daily(self):
        self.log_info(self.tr('open_daily'))
        self.openF2Book("gray_book_quest")
        self.click(0.17, 0.12, after_sleep=1)
        progress = self.ocr(0.1, 0.1, 0.5, 0.75, match=re.compile(r'^(\d+)/180$'))
        if not progress:
            self.click(0.974, 0.6, after_sleep=1)
            progress = self.ocr(0.1, 0.1, 0.5, 0.75, match=re.compile(r'^(\d+)/180$'))
        if progress:
            current = int(progress[0].name.split('/')[0])
        else:
            current = 0
        self.info_set('current daily progress', current)
        points = self.get_total_daily_points()
        self._record_profile_activity(points=points)
        return current, points >= 100
        # 请注意：如果任务【累计消耗180点结晶波片】已完成，current 也可能为 0，因为翻页后也有可能识别不到已用体力。

    def get_total_daily_points(self):
        # 保留原有整数接口；开箱判断使用严格接口区分有效的 0 与识别失败。
        points = self._read_daily_points()
        points = points if points is not None else 0
        self.info_set('total daily points', points)
        return points

    def _read_daily_points(self):
        """只读取活跃度数字，不包含下方标题与里程碑；识别失败返回 None。"""
        boxes = self.ocr(0.17, 0.85, 0.285, 0.935,
                         match=re.compile(r'^\s*[0-9]{1,3}\s*$'), threshold=0.8)
        if len(boxes) == 1 and re.fullmatch(r'\s*[0-9]{1,3}\s*', boxes[0].name):
            return int(boxes[0].name.strip())
        return None

    def _wait_for_daily_points(self):
        """等待连续两帧一致，用元组保留有效的 0 点。"""
        previous = None

        def read_stable():
            nonlocal previous
            points = self._read_daily_points()
            result = (points,) if points is not None and points == previous else None
            previous = points
            return result

        result = self.wait_until(read_stable, time_out=5, settle_time=0)
        if result is not None:
            self.info_set('total daily points', result[0])
            return result[0]
        return None

    def claim_daily(self, already_open=False):
        self.info_set('current task', 'claim daily')
        if not already_open:
            self.openF2Book('gray_book_quest')
            self.click(0.17, 0.12, after_sleep=1)
            if not self._row1_is_proceed():
                self.log_info(self.tr('no_boss_proceed, click claim'))
                # Click [Guidebook] in [Terminal] interface
                self.click(0.885, 0.250, after_sleep=2)
        self.log_info(self.tr('claim daily reward via  coordinate'))
        self.click(0.930, 0.882, after_sleep=1)
        self.ensure_main(time_out=10)
        self._record_profile_activity(claimed=True)
        self.report_reward('claim_daily')

    def claim_mail(self, only_if_new=False):
        self.info_set('current task', 'claim mail')
        self.back(after_sleep=1.5)
        # The new terminal added a clock in the old mail slot. The envelope
        # has a solid white base, while the clock is hollow.
        for x in (0.573, 0.64):
            base = self.box_of_screen(x - 0.01, 0.962, x + 0.01, 0.972)
            if self.calculate_color_percentage(f_white_color, base) < 0.65:
                continue
            # Claim All remains enabled even with no attachments left.
            badge = self.box_of_screen(x + 0.011, 0.93, x + 0.02, 0.945)
            if only_if_new and self.calculate_color_percentage(NOTIFICATION_RED, badge) < 0.12:
                break
            self.click(x, 0.958, after_sleep=1.2)
            # The adjacent button deletes read mail. Require the exact label
            # and a lit button before claiming any attachments.
            buttons = self.ocr(0.03, 0.87, 0.21, 0.96, log=False, match=re.compile(
                r'^(全部[领領]取|一[键鍵][领領]取|Claim\s*All|Collect\s*All|一括受取|すべて受け取る|'
                r'모두\s*받기|Reclamar todo)$', re.I))
            if len(buttons) == 1 and self.calculate_color_percentage(
                    f_white_color, self.box_of_screen(0.07, 0.91, 0.086, 0.925)) > 0.6:
                self.click(buttons[0], after_sleep=1.5)
            break
        self.ensure_main(time_out=20)

    def redeem_codes(self, raw_codes, skip_recorded=True, claim_mail=True):
        """Redeem one or more gift codes via ESC -> Settings -> Other Settings."""
        from src.task.routine.RedeemCodes import (
            RedeemHistoryStore, mask_redeem_code, parse_redeem_codes,
        )

        codes = parse_redeem_codes(raw_codes)
        if not codes:
            self.log_info(self.tr('未配置兑换码，跳过使用兑换码步骤。'))
            return {'total': 0, 'redeemed': [], 'already_done': [], 'skipped': [], 'failed': []}

        account, _, folder = self._daily_report_context()
        store = RedeemHistoryStore(folder)
        if skip_recorded:
            pending, skipped = store.filter_pending(codes, account=account)
        else:
            pending, skipped = list(codes), []

        if not pending:
            self.log_info(self.tr('所配 {n} 个兑换码均已在该账号记录，跳过兑换。').format(n=len(codes)))
            return {'total': len(codes), 'redeemed': [], 'already_done': [], 'skipped': skipped, 'failed': []}

        self.info_set('current task', 'redeem codes')
        self.ensure_main(time_out=180)

        redeemed, already_done, failed = [], [], []
        redeem_btn_y = None
        try:
            redeem_btn_y = self._open_other_settings_for_redeem()
            if redeem_btn_y is None:
                raise RuntimeError(self.tr('未在设置「其他设置」页面找到「兑换码」入口'))
            for idx, code in enumerate(pending, 1):
                self.log_info(self.tr('正在兑换第 {i}/{n} 个兑换码…').format(i=idx, n=len(pending)))
                redeem_btn_y = self._ensure_fresh_redeem_dialog(redeem_btn_y)
                if redeem_btn_y is None:
                    raise RuntimeError(self.tr('无法打开兑换码输入弹窗'))
                self._enter_redeem_code(code)
                self._click_redeem_confirm()
                outcome = self._consume_redeem_feedback()
                masked = mask_redeem_code(code)
                if outcome == 'success':
                    redeemed.append(code)
                    store.record(code, 'success', account=account)
                    self.log_info(self.tr('兑换码兑换成功：{code}').format(code=masked))
                elif outcome == 'used_or_invalid':
                    already_done.append(code)
                    store.record(code, 'used_or_invalid', account=account)
                    self.log_warning(self.tr('兑换码已使用或无效/已过期，已跳过：{code}').format(code=masked))
                else:
                    failed.append(code)
                    self.log_warning(self.tr('兑换码未能确认结果，留待下次重试：{code}').format(code=masked))
        finally:
            try:
                self.ensure_main(time_out=30)
            except TaskDisabledException:
                raise
            except Exception:
                pass

        if claim_mail and redeemed:
            try:
                self.claim_mail()
            except TaskDisabledException:
                raise
            except Exception as err:
                self.log_warning(self.tr('兑换后自动领取邮件失败：{err}').format(err=err))
        if redeemed:
            self.report_reward('redeem_code')

        self.log_info(self.tr(
            '兑换码处理完成：成功 {ok} 个 · 已失效/已用 {done} 个 · 已记录跳过 {skip} 个 · 未确认 {fail} 个。'
        ).format(ok=len(redeemed), done=len(already_done), skip=len(skipped), fail=len(failed)))
        return {
            'total': len(codes),
            'redeemed': redeemed,
            'already_done': already_done,
            'skipped': skipped,
            'failed': failed,
        }

    def _open_other_settings_for_redeem(self):
        """Open ESC terminal -> Settings gear -> Other Settings -> scroll to 兑换码."""
        esc_found = False
        for _ in range(3):
            self.send_key('esc', after_sleep=1.2)
            if self.wait_feature('esc_setting', time_out=4, raise_if_not_found=False):
                esc_found = True
                break
        if not esc_found:
            self.wait_feature('esc_setting')

        entered_settings = False
        for _ in range(2):
            setting_btn = self.find_one('esc_setting')
            if setting_btn:
                self.click(setting_btn, after_sleep=1.2)
            else:
                self.click(0.918, 0.953, after_sleep=1.2)
            texts = self.ocr(0.05, 0.02, 0.55, 0.45) or []
            if self.find_boxes(texts, match=_SETTINGS_SCREEN_RE):
                entered_settings = True
                break
        if not entered_settings:
            return None

        # Wrench tab ("其他设置") sits at the 6th slot on the left icon rail.
        self.click(0.041, 0.796, after_sleep=1.0)
        head = self.ocr(0.06, 0.02, 0.45, 0.90) or []
        if not self.find_boxes(head, match=_OTHER_SETTINGS_RE):
            self.click(0.041, 0.796, after_sleep=1.0)

        for _ in range(8):
            y = self._find_redeem_button_y()
            if y is not None:
                return y
            self.scroll_relative(
                random.uniform(0.48, 0.62), random.uniform(0.48, 0.62), -5,
            )
            self.sleep(random.uniform(0.5, 0.8))
        return self._find_redeem_button_y()

    def _find_redeem_button_y(self):
        """Return normalized y coordinate of the 兑换 button row, or None."""
        panel = self.ocr(0.10, 0.12, 0.88, 0.90) or []
        rows = self.find_boxes(panel, match=_REDEEM_ROW_RE)
        if not rows:
            return None
        row = rows[0]
        h = max(1, getattr(self, 'height', 0) or 1080)
        w = max(1, getattr(self, 'width', 0) or 1920)
        row_y = (row.y + row.height / 2) / h if row.y > 2 else float(row.y)
        btns = [
            b for b in self.find_boxes(panel, match=_REDEEM_BTN_RE)
            if ((b.x / w) if b.x > 2 else b.x) > 0.45
        ]
        for b in btns:
            by = (b.y + b.height / 2) / h if b.y > 2 else float(b.y)
            if abs(by - row_y) <= 0.09:
                return by
        return row_y

    def _is_redeem_dialog_open(self):
        box = self.ocr(0.18, 0.27, 0.82, 0.73) or []
        has_title = bool(self.find_boxes(box, match=_REDEEM_ROW_RE))
        has_ctrl = bool(self.find_boxes(box, match=_REDEEM_DIALOG_HINT_RE))
        return has_title and has_ctrl

    def _ensure_fresh_redeem_dialog(self, redeem_btn_y):
        """Ensure an empty/clean 兑换码 input dialog is open before entering a code."""
        if self._is_redeem_dialog_open():
            cancel = self.find_boxes(
                self.ocr(0.20, 0.54, 0.50, 0.72) or [],
                match=re.compile(r'取\s*消|Cancel', re.IGNORECASE),
            )
            if cancel:
                self.click(cancel[0], after_sleep=0.6)
            else:
                self.click(0.335, 0.627, after_sleep=0.6)

        y = self._find_redeem_button_y() or redeem_btn_y
        if y is None:
            return None
        for _ in range(3):
            self.click(0.735, y, after_sleep=random.uniform(0.68, 0.96))
            if self._is_redeem_dialog_open():
                return y
            self.sleep(random.uniform(0.42, 0.68))
        return y if self._is_redeem_dialog_open() else None

    def _enter_redeem_code(self, code):
        """Fill ``code`` via clipboard+paste button first, then keyboard fallback."""
        previous_clip = None
        clip_written = False
        try:
            previous_clip, clip_written = self._set_clipboard_text(code)
            if clip_written:
                # Built-in paste icon at the right edge of the input field works even in background mode.
                self.click(0.734, 0.471, after_sleep=random.uniform(0.38, 0.58))
        finally:
            if clip_written:
                self._restore_clipboard_text(previous_clip)

        if self._input_box_populated(code):
            return

        # Fallback: focus input field, clear any text, and type characters directly.
        self.click(0.46, 0.471, after_sleep=random.uniform(0.20, 0.34))
        self._clear_input_field()
        interaction = getattr(getattr(self, 'executor', None), 'interaction', None)
        is_pm = interaction is not None and type(interaction).__name__ in (
            'PostMessageInteraction', 'ForegroundPostMessageInteraction', 'BrowserInteraction',
        )
        if is_pm and hasattr(self, 'input_text'):
            self.input_text(code)
        else:
            for ch in code:
                self.send_key(
                    ch,
                    down_time=random.uniform(0.014, 0.028),
                    after_sleep=random.uniform(0.025, 0.065),
                )
        self.sleep(random.uniform(0.28, 0.45))

    def _input_box_populated(self, code):
        texts = self.ocr(0.22, 0.42, 0.72, 0.52) or []
        if any(_REDEEM_PLACEHOLDER_RE.search(str(getattr(b, 'name', '') or '')) for b in texts):
            return False
        joined = ''.join(str(getattr(b, 'name', '') or '').strip() for b in texts)
        if not joined:
            return False
        return len(joined) >= min(4, len(code))

    def _clear_input_field(self):
        try:
            self.send_key_down('lctrl')
            self.send_key('a', down_time=0.02, after_sleep=random.uniform(0.04, 0.08))
        finally:
            try:
                self.send_key_up('lctrl')
            except Exception:
                pass
        self.send_key('backspace', down_time=0.02, after_sleep=random.uniform(0.08, 0.14))

    def _set_clipboard_text(self, text):
        try:
            import win32clipboard
            import win32con
        except Exception:
            return None, False
        prev = None
        for _ in range(3):
            try:
                win32clipboard.OpenClipboard()
                try:
                    if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                        prev = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, str(text))
                    return prev, True
                finally:
                    win32clipboard.CloseClipboard()
            except Exception:
                self.sleep(0.05)
        return None, False

    def _restore_clipboard_text(self, prev):
        if prev is None:
            return
        try:
            import win32clipboard
            import win32con
        except Exception:
            return
        for _ in range(2):
            try:
                win32clipboard.OpenClipboard()
                try:
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, str(prev))
                    return
                finally:
                    win32clipboard.CloseClipboard()
            except Exception:
                self.sleep(0.05)

    def _click_redeem_confirm(self):
        btns = self.find_boxes(
            self.ocr(0.48, 0.54, 0.84, 0.72) or [],
            match=_REDEEM_CONFIRM_RE,
        )
        wait = random.uniform(1.0, 1.38)
        if btns:
            self.click(btns[0], after_sleep=wait)
        else:
            self.click(0.656, 0.627, after_sleep=wait)

    def _consume_redeem_feedback(self):
        """Read success/error toast or popup after clicking Confirm and dismiss it."""
        outcome = 'unknown'
        for _ in range(4):
            texts = self.ocr(0.15, 0.15, 0.85, 0.82) or []
            if self.find_boxes(texts, match=_REDEEM_SUCCESS_RE):
                outcome = 'success'
                break
            if self.find_boxes(texts, match=_REDEEM_TERMINAL_ERR_RE):
                outcome = 'used_or_invalid'
                break
            # If the redeem dialog closed cleanly on its own without an error banner, treat as success.
            if self._find_redeem_button_y() is not None and not self._is_redeem_dialog_open():
                outcome = 'success'
                break
            self.sleep(random.uniform(0.5, 0.78))

        # Dismiss any feedback popup if still present on screen.
        for _ in range(2):
            if self._find_redeem_button_y() is not None and not self._is_redeem_dialog_open():
                break
            texts = self.ocr(0.18, 0.22, 0.82, 0.85) or []
            has_feedback = bool(
                self.find_boxes(texts, match=_REDEEM_SUCCESS_RE)
                or self.find_boxes(texts, match=_REDEEM_TERMINAL_ERR_RE)
            )
            ok_btns = self.find_boxes(
                texts,
                match=re.compile(r'^(?:确定|確定|OK)$', re.IGNORECASE),
            )
            if ok_btns:
                self.click(ok_btns[0], after_sleep=0.6)
                continue
            if has_feedback:
                confirm_btns = self.find_boxes(
                    texts,
                    match=re.compile(r'^(?:确[认認]|Confirm)$', re.IGNORECASE),
                )
                if confirm_btns:
                    self.click(confirm_btns[0], after_sleep=0.6)
                    continue
            if self._is_redeem_dialog_open() and outcome != 'unknown':
                cancel = self.find_boxes(
                    texts,
                    match=re.compile(r'^(?:取\s*消|Cancel)$', re.IGNORECASE),
                )
                if cancel:
                    self.click(cancel[0], after_sleep=0.6)
                    continue
            self.click(0.50, 0.88, after_sleep=0.5)
        return outcome


from Mon import run_task
from config import config

if __name__ == "__main__":
    run_task(config, task=DailyTask, debug=True)
