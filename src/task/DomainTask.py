import re


from Mon import FinishedException, Logger, TaskDisabledException
from Mon.task.exceptions import CannotFindException, WaitFailedException
from src.task.BaseCombatTask import (
    BaseCombatTask, NotInCombatException, CharDeadException, CharRevivedException,
    ClaimRewardException,
)
from src.task.WWOneTimeTask import WWOneTimeTask

logger = Logger.get_logger(__name__)

DOMAIN_FALLBACK_KEY = 'Fallback Domain Region If Not Found'
AUTO_LATEST_DOMAIN_KEY = 'Auto Select Latest Domain'


class DomainNotFoundException(Exception):
    """配置的副本在所有备选地区都不可用（例如地图未解锁）。"""


class DomainTask(WWOneTimeTask, BaseCombatTask):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.teleport_timeout = 100
        self.stamina_once = 0

    # 「找不到副本」的底层异常文案（中英）。只有这类异常才触发地区回退；
    # 其它错误（体力、OCR、战斗等）照常抛出，避免掩盖真实故障。
    DOMAIN_NOT_FOUND_MARKERS = (
        "can't find boss_proceed", "找不到前往挑战按钮",
        "challenge: not in world after", "Index out of range", "索引超出范围",
        "not directly challengeable", "不可直接挑战", "地图未解锁",
    )

    @classmethod
    def _is_domain_not_found(cls, error):
        if isinstance(error, DomainNotFoundException):
            return True
        text = str(error)
        return any(marker in text for marker in cls.DOMAIN_NOT_FOUND_MARKERS)

    def _is_auto_latest_enabled(self, config=None, extra_keys=()):
        cfg = config if config is not None else getattr(self, 'config', None)
        if not cfg:
            return False
        for key in (AUTO_LATEST_DOMAIN_KEY, '自动选择最新副本', *extra_keys):
            if cfg.get(key, False):
                return True
        return False

    def teleport_into_domain_with_fallback(self, candidates, label, force_fallback=False):
        """依次尝试候选副本；开关关闭时只尝试第一个，保持原有行为。

        candidates: [(地区/副本名, callable)]，callable 负责传送进该副本。
        找到副本后返回候选名；全部找不到抛 DomainNotFoundException，
        让上层流水线按“跳过”处理并继续下一步。
        """
        config = getattr(self, 'config', None)
        enabled = bool(force_fallback) or (bool(config.get(DOMAIN_FALLBACK_KEY, False)) if config else False)
        if not enabled:
            try:
                from Mon import og
                basic = og.global_config.get_config('Basic Options')
                enabled = bool(basic.get(DOMAIN_FALLBACK_KEY, False))
            except Exception:
                pass
        attempts = list(candidates) if enabled else candidates[:1]
        errors = []
        for index, (name, attempt) in enumerate(attempts):
            try:
                attempt()
                if index:
                    self.log_info(self.tr('Domain fallback: using {name} for {label}').format(
                        name=name, label=label), notify=True)
                return name
            except Exception as error:
                if not enabled or not self._is_domain_not_found(error):
                    raise
                errors.append(f'{name}: {error}')
                self.log_warning(self.tr('Domain {name} unavailable ({error}), try another region').format(
                    name=name, error=error))
                # 失败可能停在书页/队伍页，先回主界面再尝试下一个候选
                try:
                    self.make_sure_in_world()
                except Exception:
                    pass
        raise DomainNotFoundException(self.tr(
            'Domain {label} not found in any region: {errors}').format(
            label=label, errors='; '.join(errors)))

    def revive_action(self):
        """副本/大世界死亡恢复：关闭弹窗 → 若在副本内则退出副本 → 传最近传送点回血。

        若已在大世界（如大世界 BOSS / 全灭后被踢出副本），绝不盲按 ESC 打开暂停菜单
        导致 120s 卡死；所有非取消异常均收敛为返回 False，交由上层抛出 CharDeadException。
        """
        from Mon.task.exceptions import TaskDisabledException
        try:
            # ① 关闭复活弹窗 (点按钮优先, esc 兜底, 与 BaseCombatTask 共用)
            self.close_revive_popup()

            # ② 仅在未明确处于大世界时执行退本流程（避免大世界 BOSS 误按 ESC 打开暂停菜单）
            in_world_now = False
            try:
                in_world_now = self.in_world() is True
            except Exception:
                in_world_now = False
            if not in_world_now:
                self.send_key('esc')
                self.sleep(1)
                clicked = self.wait_click_feature(
                    'gray_confirm_exit_button',
                    relative_x=-1, raise_if_not_found=False,
                    time_out=3, click_after_delay=0.5, threshold=0.7)
                if not clicked:
                    clicked = self.wait_click_feature(
                        ['confirm_btn_hcenter_vcenter', 'confirm_btn_highlight_hcenter_vcenter'],
                        raise_if_not_found=False, time_out=2, click_after_delay=0.5, threshold=0.7)
                if not clicked:
                    try:
                        if self.find_one('esc_setting', threshold=0.7):
                            self.send_key('esc', after_sleep=0.5)
                    except Exception:
                        pass

            # ③ 必须确认已回到大世界队伍态后，再继续走 F2/传送流程
            if not self.wait_in_team_and_world(time_out=max(self.teleport_timeout, 120), raise_if_not_found=False):
                return False
            self.sleep(0.5)
            if self.realm_entry_at_heal_point and not in_world_now:
                logger.info('revive_action: left realm at heal point, skip teleport')
                return True
            self.revive_at_tower_and_heal()
            return True
        except (TaskDisabledException, FinishedException):
            raise
        except Exception as error:
            logger.warning(f'DomainTask.revive_action failed: {error}')
            return False

    def make_sure_in_world(self):
        if self.in_realm():
            self.send_key('esc', after_sleep=1)
            self.wait_click_feature('gray_confirm_exit_button', relative_x=-1, raise_if_not_found=False,
                                    time_out=3, click_after_delay=0.5, threshold=0.7, after_sleep=1)
            self.wait_in_team_and_world(time_out=self.teleport_timeout)
        else:
            self.ensure_main()

    def open_F2_book_and_get_stamina(self):
        self.openF2Book('gray_book_boss')
        return self.get_stamina()

    def farm_domain_with_recovery_loop(self, must_use, teleport_into_domain_once, max_recovery_retries=3,
                                       max_runs=0):
        """包装副本刷取循环：死亡恢复后自动从 F2 重新进入，并限制重试次数。

        max_runs > 0 时刷够次数就退出；0 表示沿用原逻辑（刷到体力耗尽）。
        """
        recovery_retries = 0
        stamina_waited = False
        stamina_retry = False
        self.realm_entry_at_heal_point = False
        self._last_recovery_reason = 'death'
        # 恢复重进时 runs 必须跨段累计，否则每段都从头按双倍领奖：
        # 配置 3 次会变成 3 段 × 双倍 = 6 次，把体力一路刷到耗尽。
        self._domain_runs_done = 0
        while True:
            current, back_up, total = self.open_F2_book_and_get_stamina()
            if current < 0:
                self.click_relative(0.04, 0.4, after_sleep=1.5)
                current, back_up, total = self.get_stamina()
                if current < 0:
                    self.ensure_main(time_out=60)
                    current, back_up, total = self.open_F2_book_and_get_stamina()
            if current < 0:
                msg = '无法读取当前体力，中止副本刷取（避免误判体力不足）'
                self.log_warning(msg, notify=True)
                raise RuntimeError(msg)
            # 日常模式（must_use > 0）允许用备用结晶补足；自然体力足够单次或总计够单次即可进本，
            # 避免玩家拥有 160 自然体力时因 160 < must_use(180) 直接放弃浪费全部体力。
            enough_to_enter = (
                (current >= self.stamina_once)
                or (must_use > 0 and total >= self.stamina_once)
                or self._can_afford_with_backup(current, back_up, self.stamina_once)
            )
            if not enough_to_enter:
                # Routine runs may wait once for natural stamina recovery.
                # With an unlimited configured count, cap the session to one run
                # after recovery so the routine ends with stamina instead of
                # immediately burning everything again.
                waited_ok = False
                if (not stamina_waited and getattr(self, '_routine_wait_stamina', False)
                        and self.stamina_once):
                    stamina_waited = True
                    gap = getattr(self, '_routine_stamina_gap', 10)
                    if self.wait_for_stamina_enough(self.stamina_once, gap):
                        waited_ok = True
                        if (must_use == 0 and not max_runs
                                and getattr(self, '_routine_stamina_single_run', False)):
                            max_runs = self._domain_runs_done + 1
                if not waited_ok:
                    self.log_info(self.tr('not enough stamina'), notify=True)
                    self.back()
                    return
            teleport_into_domain_once()
            self.sleep(1)
            finished, must_use = self.farm_in_domain(must_use=must_use, max_runs=max_runs)
            if finished:
                # 次数不限或有限次数未刷满且体力不足时，若开了等待且还没等过，
                # 回顶层让等待分支判断：差一点就等恢复后补刷，耗尽当天体力；缺口大则正常结束。
                wants_more_runs = (not max_runs and getattr(self, '_routine_stamina_single_run', False)) or (
                    bool(max_runs) and self._domain_runs_done < max_runs
                )
                if (wants_more_runs and not stamina_waited and not stamina_retry
                        and getattr(self, '_routine_wait_stamina', False)):
                    stamina_retry = True
                    continue
                return
            recovery_retries += 1
            if recovery_retries >= max_recovery_retries:
                self.log_info(self.tr('farm_domain: exceeded recovery retries ({max_recovery_retries}), stop farming').format(max_recovery_retries=max_recovery_retries),
                              notify=True)
                self.make_sure_in_world()
                return
            self.log_info(self.tr('farm_domain: recovered ({reason}), re-enter from F2 book').format(
                reason=getattr(self, '_last_recovery_reason', 'death')))
            # 死亡恢复站在信标上可从 F2 直接进本；领奖失败可能停在副本内
            # 任意位置，需先退出副本再传送，因此只在死亡时跳过传送回血。
            self.realm_entry_at_heal_point = getattr(self, '_last_recovery_reason', 'death') == 'death'
            self.sleep(1)

    def farm_in_domain(self, must_use=0, max_runs=0):
        """刷本循环；返回 (是否整段正常结束, 剩余 must_use)。

        第二项在死亡提前退出时仍会带上本局内已扣过的额度，供外层恢复循环继续传参。
        max_runs > 0 时刷够次数正常结束。
        """
        if self.stamina_once <= 0:
            raise RuntimeError(self.tr('"self.stamina_once" must be override'))
        self.info_incr('used stamina', 0)
        # runs 跨「退出重进」累计：恢复前已经领过的次数要算进配置次数，
        # 否则每次重进都从头双倍，3 次配置能跑出 6 次。
        runs = getattr(self, '_domain_runs_done', 0)
        while True:
            # 进本后找不到 F（重新挑战没真正进本 / 被弹窗挡住）属于可恢复错误：
            # 退回大世界并从 F2 重进，而不是让整个流水线步骤直接失败。
            try:
                self.walk_until_f(time_out=4, backward_time=0, raise_if_not_found=True)
            except CannotFindException as f_error:
                self._last_recovery_reason = 'no_f'
                self.log_warning(self.tr('farm_in_domain: cannot find F ({error}), exit and re-enter domain').format(
                    error=f_error))
                self.make_sure_in_world()
                self._domain_runs_done = runs
                return False, must_use
            self.pick_f()
            try:
                self.combat_once()
                if hasattr(self, 'find_challenge_failed_exit') and self.find_challenge_failed_exit():
                    raise ClaimRewardException('challenge failed')
                self.sleep(3)
                # 领奖识别失败属于可恢复错误：转成专用异常，交给外层恢复循环
                # 走「退本 → 回大世界 → F2 重进」，而不是冒泡到框架直接停任务。
                try:
                    self.walk_to_treasure()
                    self.pick_f(handle_claim=False)
                except Exception as claim_error:
                    if isinstance(claim_error, (TaskDisabledException, FinishedException, NotInCombatException, CharDeadException)):
                        raise
                    # 宝箱未到达：可能是战后延时死亡弹出复活框，先处理复活再退本重进 (#1668)
                    # walk_to_treasure() wraps WaitFailedException into RuntimeError, so check on any non-control error.
                    died = bool(self.find_one('revive_confirm_hcenter_vcenter', threshold=0.8))
                    if died:
                        self.realm_entry_at_heal_point = False
                        self.revive_action()
                        self.make_sure_in_world()
                        self.realm_entry_at_heal_point = True
                        self._last_recovery_reason = 'death'
                        self._domain_runs_done = runs
                        return False, must_use
                    raise ClaimRewardException(str(claim_error)) from claim_error
            except (NotInCombatException, CharDeadException) as death_err:
                revived = isinstance(death_err, CharRevivedException)
                self._last_recovery_reason = 'death' if revived else 'revive_failed'
                self.log_info(self.tr('farm_in_domain: death recovered, exiting domain'))
                self.make_sure_in_world()
                if not revived:
                    try:
                        self.revive_at_tower_and_heal()
                        self._last_recovery_reason = 'death'
                    except (TaskDisabledException, FinishedException):
                        raise
                    except Exception as heal_err:
                        logger.warning(f'farm_in_domain fallback heal failed: {heal_err}')
                self._domain_runs_done = runs
                return False, must_use
            except ClaimRewardException as claim_error:
                self._last_recovery_reason = 'claim'
                if hasattr(self, '_save_error_screenshot'):
                    self._save_error_screenshot('domain_claim_fail')
                self.log_warning(self.tr('farm_in_domain: claim reward failed ({error}), exiting domain to retry').format(error=claim_error))
                self.make_sure_in_world()
                self._domain_runs_done = runs
                return False, must_use
            # 按次数的副本：只剩最后一次时用单倍领取，避免双倍一次记 2 次
            # 导致 3 次配置跑出 4 次（双倍 + 双倍）；日常体力模式不限制。
            remaining_runs = max_runs - runs if max_runs else 0
            force_single = bool(max_runs and remaining_runs <= 1)
            can_continue, used = self.use_stamina(once=self.stamina_once, must_use=must_use,
                                                  force_single=force_single)
            self.info_incr('used stamina', used)
            self.report_stamina_used(used)
            must_use -= used
            # 双倍领取算两次：used=once→1 次，used=once*2→2 次。
            runs += used // self.stamina_once if self.stamina_once else 1
            self._domain_runs_done = runs
            self.sleep(4)
            if max_runs and runs >= max_runs:
                self.log_info(self.tr('reached configured run count ({runs})').format(runs=runs))
                break
            if not can_continue:
                self.log_info(self.tr('used all stamina'))
                break
            # 重新挑战: OCR 找按钮, 找不到回落到旧坐标(0.68, 0.84)。
            # 重新挑战漏点导致 wait_in_team_and_world 超时时退本走 F2 重进，不中断整个刷本流程。
            try:
                self.rechallenge(fallback=(0.68, 0.84), time_out=3)
                if confirm := self.wait_feature(
                        ['confirm_btn_hcenter_vcenter', 'confirm_btn_highlight_hcenter_vcenter'],
                        raise_if_not_found=False,
                        threshold=0.6,
                        time_out=2):
                    self.click(0.49, 0.55, after_sleep=0.5)  # 点击不再提醒
                    self.click(confirm, after_sleep=0.5)
                    self.wait_click_feature(
                        ['confirm_btn_hcenter_vcenter', 'confirm_btn_highlight_hcenter_vcenter'],
                        relative_x=-1, raise_if_not_found=False,
                        threshold=0.6,
                        time_out=1)
                self.wait_in_team_and_world(time_out=self.teleport_timeout)
                self.sleep(1)
            except WaitFailedException as rech_err:
                self._last_recovery_reason = 'rechallenge'
                self.log_warning(self.tr('farm_in_domain: rechallenge timed out ({error}), exiting domain to re-enter').format(
                    error=rech_err))
                self.make_sure_in_world()
                self._domain_runs_done = runs
                return False, must_use
        #
        self.click(0.42, 0.84, after_sleep=2)  # back to world
        self.make_sure_in_world()
        self._domain_runs_done = runs
        return True, must_use
