"""Scan owned Resonators and Resonance Chains in-game for the active account."""

import re

from Mon import Logger

from src.endgame.accounts import resolve_task_account
from src.endgame.roster import load_book, save_book
from src.endgame.roster_scan import count_lit_chain_nodes, merge_scanned_roster, parse_chain_count, parse_resonator_name
from src.task.BaseWWTask import BaseWWTask
from src.task.WWOneTimeTask import WWOneTimeTask
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)

# 共鸣者界面左侧竖排头像槽位（16:9 归一化比例，最多 7 个可见槽位）
LEFT_SLOT_X = 0.055
LEFT_SLOT_YS = (0.165, 0.275, 0.385, 0.495, 0.605, 0.715, 0.825)
RESONATOR_SCREEN_RE = re.compile(r'属性|屬性|共鸣链|共鳴鏈|武器|声骸|聲骸')
CHAIN_TAB_RE = re.compile(r'^共鸣链$|^共鳴鏈$')


class ScanRosterTask(WWOneTimeTask, BaseWWTask):
    CONFIG_READ_CHAINS = '同时识别共鸣链'
    CONFIG_REPLACE_OWNED = '覆盖未拥有状态'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '扫描角色库'
        self.description = '打开游戏共鸣者界面自动识别已拥有角色与共鸣链，保存到当前账号的「自动打本」角色库'
        self.icon = task_icon('settings')
        self.group_name = '周期活动'
        self.group_icon = task_icon('category-daily')
        self.default_config.update({
            self.CONFIG_READ_CHAINS: True,
            self.CONFIG_REPLACE_OWNED: True,
        })
        self.config_description.update({
            self.CONFIG_READ_CHAINS: '切换到共鸣链页签自动识别 0~6 链（会多花约 1 秒/角色）',
            self.CONFIG_REPLACE_OWNED: '按本次扫描结果覆盖当前账号已勾选的可用角色',
        })

    def _on_resonator_screen(self):
        texts = self.ocr(0.02, 0.05, 0.25, 0.85, match=RESONATOR_SCREEN_RE, name='scan_resonator_nav') or []
        return bool(texts)

    def _open_resonator_screen(self):
        if self._on_resonator_screen():
            return True
        self.ensure_main(time_out=60)
        self.send_key('c')
        return self.wait_until(self._on_resonator_screen, time_out=8, settle_time=0.4)

    def _read_current_name(self):
        texts = self.ocr(0.70, 0.05, 0.98, 0.30, name='scan_resonator_name') or []
        name = parse_resonator_name(texts)
        if name is not None:
            return name
        texts = self.ocr(0.08, 0.04, 0.40, 0.18, name='scan_resonator_title') or []
        return parse_resonator_name(texts)

    def _read_current_chain(self):
        tab = self.ocr(0.02, 0.45, 0.18, 0.85, match=CHAIN_TAB_RE, name='scan_chain_tab')
        if tab:
            self.click_box(tab[0])
            self.sleep(0.45)
        self.next_frame()
        texts = self.ocr(0.50, 0.15, 0.95, 0.85, name='scan_chain_text') or []
        parsed = parse_chain_count(texts)
        if parsed is not None:
            return parsed
        return count_lit_chain_nodes(self.frame)

    def run(self):
        account = resolve_task_account(self)
        if not self._open_resonator_screen():
            raise RuntimeError('无法打开共鸣者界面，请手动进入共鸣者界面后再试')

        read_chains = bool(self.config.get(self.CONFIG_READ_CHAINS, True))
        replace_owned = bool(self.config.get(self.CONFIG_REPLACE_OWNED, True))
        scanned = {}
        stale_pages = 0

        for _page in range(18):
            before = len(scanned)
            for y_ratio in LEFT_SLOT_YS:
                self.click(LEFT_SLOT_X, y_ratio, after_sleep=0.35)
                self.next_frame()
                name = self._read_current_name()
                if name is None or name in scanned:
                    continue
                chain = self._read_current_chain() if read_chains else None
                scanned[name] = chain
                self.log_info(f'扫描到角色: {name}' + (f' ({chain} 链)' if chain is not None else ''))

            if len(scanned) == before:
                stale_pages += 1
                if stale_pages >= 2:
                    break
            else:
                stale_pages = 0

            # 向下滚动左侧角色列表
            self.scroll_relative(LEFT_SLOT_X, 0.50, -6)
            self.sleep(0.45)

        if not scanned:
            raise RuntimeError('未识别到任何共鸣者，请确认游戏语言为简体或繁体中文')

        existing = load_book(account=account)
        updated = merge_scanned_roster(existing, scanned, replace_owned=replace_owned)
        save_book(updated, account=account)
        self.log_info(f'角色库扫描完成：共识别 {len(scanned)} 名角色，已保存到账号「{account or "默认（全局）"}」')
        try:
            self.send_key('esc', after_sleep=0.4)
            self.ensure_main(time_out=15)
        except Exception:
            pass
        return scanned
