import logging
import math
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import List

import numpy as np

from Mon import BaseTask, Logger, TriggerTask, find_boxes_by_name, og, find_color_rectangles, mask_white, Box
from Mon import CannotFindException, FinishedException, TaskDisabledException
from Mon.task.exceptions import WaitFailedException
import cv2

from src.Labels import Labels
from src.scene.WWScene import WWScene
from src.task import BossBook

logger = Logger.get_logger(__name__)


def invert_for_ocr(image):
    """OCR invert preprocessing: white text -> black text, bright bg -> dark bg."""
    if image is None:
        return image
    if getattr(image, 'ndim', 0) == 3 and image.shape[2] == 4:
        out = image.copy()
        out[..., :3] = 255 - out[..., :3]
        return out
    return 255 - image


COMBAT_END_NOTICE_RE = re.compile(
    r'挑战成功|挑戰成功|挑战完成(?!条件)|挑戰完成(?!條件)|挑战结束|挑戰結束|'
    r'战斗结束|戰鬥結束|战斗胜利|戰鬥勝利|挑战胜利|挑戰勝利|'
    r'讨伐成功|討伐成功|讨伐完成|討伐完成|征讨完成|征討完成|清理完成|清除完成|任务完成|任務完成|'
    r'Challenge\s*(?:Complete|Success|Clear)',
    re.IGNORECASE,
)
COMBAT_END_CENTER_BOX = (0.20, 0.20, 0.80, 0.72)
COMBAT_END_LEFT_BOX = (0.0, 0.06, 0.38, 0.60)
COMBAT_END_NOTICE_TTL = 0.6
PICKUP_PROMPT_BOX = (0.22, 0.28, 0.82, 0.80)
_BOSS_BOOK_CATEGORY_PATTERNS = {
    'moni': re.compile(r'模拟领域|模擬領域|Simulation\s*Challenge|シミュレーション領域|시뮬레이션\s*영역', re.IGNORECASE),
    'ningsu': re.compile(r'凝素领域|凝素領域|Forgery\s*Challenge|凝素領域|응소\s*영역', re.IGNORECASE),
    'qiangdi': re.compile(r'讨伐强敌|討伐強敵|Boss\s*Challenge|強敵討伐|강적\s*토벌', re.IGNORECASE),
    'zhange': re.compile(r'战歌重奏|戰歌重奏|Weekly\s*Challenge|戦歌の重奏|전가\s*중주', re.IGNORECASE),
    'wuyin': re.compile(r'无音清剿|無音清剿|Tacet\s*Suppression|無音掃討|무음\s*소탕', re.IGNORECASE),
    'canxiang': re.compile(r'梦魇残象|夢魘殘象|Nightmare\s*(?:Echo|Nest)|夢魘残像|악몽\s*잔상', re.IGNORECASE),
    'mengyan': re.compile(r'梦魇讨伐|夢魘討伐|Special\s*Nightmare|夢魘討伐|악몽\s*토벌', re.IGNORECASE),
}
_SIMULATION_ROW_RE = re.compile(
    r'武器与技能素材|武器與技能素材|共鸣者经验|共鳴者經驗|武器经验|武器經驗|贝币|貝幣|'
    r'Resonator\s*EXP|Weapon\s*EXP|Shell\s*Credit',
    re.IGNORECASE,
)
number_re = re.compile(r'(\d+)')
stamina_re = re.compile(r'(\d+)/(\d+)')
_BACKUP_CRYSTAL_OK_RE = re.compile(r'单\s*质|單\s*質', re.IGNORECASE)
_BACKUP_CRYSTAL_FORBID_RE = re.compile(r'溶\s*剂|溶\s*劑|星\s*声|星\s*聲|Solvent|Astrite', re.IGNORECASE)
_BACKUP_CRYSTAL_AMOUNT_RE = re.compile(r'(?:[x×]\s*(\d+)|次数\s*[:：]?\s*(\d+))', re.IGNORECASE)
# OCR auto_simplify can turn 連線 and 連接 into 联线 and 联接.
CONNECT_TEXT = re.compile(r'點擊連線|點擊連接|点击连接|点击联[线接]|Click\s+to\s+Connect', re.IGNORECASE)
LOGIN_TEXTS = ["登录", re.compile(r'\bLog\s*In\b|\bLogin\b|点击连接|点击联[线接]|點擊連線|點擊連接|Click to Connect', re.IGNORECASE), '登入']

LAUNCH_LOADING_PROGRESS_RE = re.compile(
    r'补丁合成|補丁合成|正在更新|正在下载|正在下載|资源校验|資源校驗|'
    r'资源解压|資源解壓|解压中|解壓中|着色器|著色器|'
    r'patching|downloading|verifying|extracting|decompressing|compiling\s*shader',
    re.IGNORECASE,
)
_LOGIN_STATUS_TEXT_RE = re.compile(r'登[录錄]状[态態]', re.IGNORECASE)
_DISCONNECT_POPUP_TEXT_RE = re.compile(r'重新连[接線]|重新連[接線]|连[接線]超时|連[接線]超時|重新登[录錄]|服务器数据已更新|伺服器資料已更新|Connection timed out|Reconnect', re.IGNORECASE)
_DISCONNECT_CONFIRM_TEXTS = ["确认", "確認", "重新连接", "重新連線", "确定", "確定", "Confirm", "Reconnect"]
CONTINUE_PROMPT_PATTERN = re.compile(
    r'点击(?:任意)?空白处(?:继续|关闭)|點擊(?:任意)?空白處(?:繼續|關閉)|'
    r'(?:click|tap)\s+(?:anywhere|(?:the\s+)?blank\s+(?:area|space))\s+to\s+(?:continue|close)|'
    r'(?:click|tap)\s+to\s+continue',
    re.IGNORECASE,
)
LOGIN_CLICK_SETTLE_TIME = 4  # seconds; keep below AutoLoginTask trigger_interval (5) so triggers don't overlap
# 云游戏网页弹窗, 如「云服务错误：1020」长时间无操作断开连接。
# 1020 弹窗按钮是"退出游戏", 4012 只有"确定"; 两者都会回到云游戏首页。
CLOUD_DISCONNECT_TEXTS = re.compile(r'云服务错误|服务器断开|断开连接')
CLOUD_EXIT_GAME_TEXTS = re.compile(r'^(退出游戏|确定)$')
CLOUD_TIME_EXHAUSTED_RE = re.compile(
    r'时长不足|时长已用完|免费时长.*用完|畅玩卡.*到期|购买时长|充值时长|剩余时长[:：]?\s*0\s*分钟',
    re.IGNORECASE,
)
CLOUD_QUEUE_RE = re.compile(r'排队中|前方还有\s*\d+|当前排队|预计等待|队列中', re.IGNORECASE)
CLOUD_QUEUE_PREF_TITLE_RE = re.compile(r'排队模式偏好', re.IGNORECASE)
CLOUD_QUEUE_PREF_OPTION_RE = re.compile(r'排队速度优先', re.IGNORECASE)
CLOUD_QUEUE_PREF_FALLBACK_RE = re.compile(r'游戏体验优先', re.IGNORECASE)
CLOUD_FREE_TIME_TITLE_RE = re.compile(r'免费时长|每日免费|领取.*时长|赠送.*时长', re.IGNORECASE)
CLOUD_FREE_TIME_CLAIM_BTN_RE = re.compile(
    r'^(?:立即领取|免费领取|点击领取|领取免费时长|确认领取|领取(?:\s*\d+\s*分钟)?)$'
)
CLOUD_FREE_TIME_CLOSE_BTN_RE = re.compile(r'^(?:我知道了|知道了|确定|确认)$')
CLOUD_WEB_AUTH_RE = re.compile(
    r'获取验证码|短信验证码|请输入手机号|请输入验证码|密码登录|扫码登录|请先登录|账号密码登录|手机验证码',
    re.IGNORECASE,
)
CLOUD_RELOGIN_TIMEOUT = 600


class CloudTimeExhaustedException(RuntimeError):
    """Cloud game free/card playtime exhausted; retrying cannot recover."""


class CloudAuthRequiredException(RuntimeError):
    """Cloud game web session expired and requires manual login/verification."""
# 热更新弹窗确认后允许游戏自行重启的时间；期间绝不调用 start_device，
# 否则更新程序拉起的客户端会被再启动一份。
GAME_UPDATE_RESTART_TIMEOUT = 120
GAME_UPDATE_RESTART_POLL_INTERVAL = 2
# 更新重启后允许重新走「账号框 / 切换账号」判定的次数；
# 避免界面一直异常时无限重试，也避免一次偶发重启就判登录失败。
LOGIN_UPDATE_RESTART_RETRIES = 3
# 游戏中资源校验失败弹窗：「资源校验失败，点击确认将退出游戏，重新启动后自动进行修复」。
# 确认后游戏会自行退出并交给启动器修复，脚本不应再手动拉起或强杀，否则修复会反复失败。
RESOURCE_VERIFY_FAIL_TEXTS = [
    re.compile("资源校验失败"),
    re.compile("資源校驗失敗"),
    re.compile("resource verification failed", re.IGNORECASE),
]
RESOURCE_VERIFY_CONFIRM_TEXTS = ["确认", "確認", "Confirm"]
# 队伍 HUD「不在」要一直有人看着才连成一段: 两次看到不在隔了这么久 (中间没人看), 从后一次重新算。见 note_team_hud
TEAM_HUD_GAP = 5.0
# 诊断节流：同类日志/截图至少间隔这么久再记一次，避免刷屏。
DIAGNOSTIC_LOG_INTERVAL = 10
DIAGNOSTIC_SHOT_INTERVAL = 30


def _base_diag(event, level=logging.INFO, **fields):
    """统一运行期诊断日志：用 key=value 记录判定依据，便于按事件检索。"""
    detail = ' '.join('{}={!r}'.format(key, value) for key, value in fields.items())
    message = 'runtime diagnostic [%s] %s' % (event, detail)
    if level >= logging.ERROR:
        logger.error(message)
    elif level >= logging.WARNING:
        logger.warning(message)
    else:
        logger.info(message)


class LoginRestartedException(Exception):
    """登录过程中游戏因更新重启，当前账号列表已失效，必须重新选号。"""


class AccountBannedException(Exception):
    """账号已被封禁，需跳过该账号并在看板记录封禁时间。"""

    def __init__(self, message='', *, remaining_seconds=0, remaining_text='',
                 banned_at='', unban_at='', raw_text='', reason='', recorded=False):
        super().__init__(message)
        self.remaining_seconds = int(remaining_seconds or 0)
        self.remaining_text = str(remaining_text or '')
        self.banned_at = str(banned_at or '')
        self.unban_at = str(unban_at or '')
        self.raw_text = str(raw_text or '')
        self.reason = str(reason or '')
        self.recorded = bool(recorded)


_BAN_POPUP_TEXT_RE = re.compile(
    r'已经被封禁|已被封禁|账号.*封禁|賬號.*封禁|封禁.*剩余时间|封禁.*剩餘時間|account.*banned',
    re.IGNORECASE,
)
_BAN_DURATION_RE = re.compile(
    r'剩[余餘]时间[:：]?\s*(?:(\d+)\s*天)?\s*(?:(\d+)\s*小[时時])?\s*(?:(\d+)\s*分(?:[钟鐘])?)?\s*(?:(\d+)\s*秒)?'
)
_BAN_DURATION_EN_RE = re.compile(
    r'remaining\s*time[:：]?\s*(?:(\d+)\s*d(?:ays?)?)?\s*(?:(\d+)\s*h(?:ours?|rs?)?)?\s*(?:(\d+)\s*m(?:in(?:utes?)?)?)?\s*(?:(\d+)\s*s(?:ec(?:onds?)?)?)?',
    re.IGNORECASE,
)
_BAN_EXIT_TEXT_RE = re.compile(
    r'^(?:确认登出|確認登出|退出游戏|退出遊戲|Exit\s*Game|Confirm\s*Logout)$',
    re.IGNORECASE,
)
_DISCONNECT_RETURN_LOGIN_RE = re.compile(
    r'与服务器断开连接|與伺服器斷開連接|点击确认返回登录界面|點擊確認返回登錄界面|disconnected\s*from\s*(?:the\s*)?server|return\s*to\s*(?:the\s*)?login\s*screen',
    re.IGNORECASE,
)
_DISCONNECT_CONFIRM_BTN_RE = re.compile(r'^(?:确认|確認|Confirm|OK)$', re.IGNORECASE)


def parse_ban_popup_text(text, now=None):
    """解析封禁弹窗 OCR 文本，返回封禁时间、预计解封时间与剩余时长；未命中返回 None。"""
    raw = str(text or '').strip()
    if not raw:
        return None
    compact = re.sub(r'\s+', '', raw)
    if not _BAN_POPUP_TEXT_RE.search(compact):
        if not ('封禁' in compact and (
            '剩余时间' in compact or '剩餘時間' in compact
            or '退出游戏' in compact or '退出遊戲' in compact
            or '确认登出' in compact or '確認登出' in compact
        )):
            return None
    days = hours = minutes = seconds = 0
    remaining_text = ''
    dur_match = _BAN_DURATION_RE.search(compact)
    if dur_match and any(dur_match.groups()):
        days = int(dur_match.group(1) or 0)
        hours = int(dur_match.group(2) or 0)
        minutes = int(dur_match.group(3) or 0)
        seconds = int(dur_match.group(4) or 0)
        parts = []
        if days or ('天' in dur_match.group(0)):
            parts.append(f'{days}天')
        if hours or ('小时' in dur_match.group(0)) or ('小時' in dur_match.group(0)):
            parts.append(f'{hours}小时')
        if minutes or ('分' in dur_match.group(0)):
            parts.append(f'{minutes}分钟')
        if seconds or ('秒' in dur_match.group(0)):
            parts.append(f'{seconds}秒')
        remaining_text = ''.join(parts)
    else:
        en_match = _BAN_DURATION_EN_RE.search(raw)
        if en_match and any(en_match.groups()):
            days = int(en_match.group(1) or 0)
            hours = int(en_match.group(2) or 0)
            minutes = int(en_match.group(3) or 0)
            seconds = int(en_match.group(4) or 0)
            parts = []
            if days:
                parts.append(f'{days}天')
            if hours:
                parts.append(f'{hours}小时')
            if minutes:
                parts.append(f'{minutes}分钟')
            if seconds:
                parts.append(f'{seconds}秒')
            remaining_text = ''.join(parts)
    remaining_seconds = days * 86400 + hours * 3600 + minutes * 60 + seconds
    moment = now or datetime.now().astimezone()
    if getattr(moment, 'tzinfo', None) is None:
        moment = moment.astimezone()
    banned_at = moment.isoformat(timespec='seconds')
    unban_at = (
        (moment + timedelta(seconds=remaining_seconds)).isoformat(timespec='seconds')
        if remaining_seconds > 0 else ''
    )
    reason = '使用第三方软件' if ('第三方' in compact) else '账号封禁'
    return {
        'reason': reason,
        'remaining_seconds': remaining_seconds,
        'remaining_text': remaining_text or '未知时长',
        'banned_at': banned_at,
        'unban_at': unban_at,
        'raw_text': raw,
    }


def _cloud_mode(task):
    """只接受真正的 bool；mock/autospec 的 Mock 返回值一律视为 PC。"""
    try:
        result = task.is_browser()
        return result if isinstance(result, bool) else False
    except Exception:
        return False
NOTIFICATION_RED = {'r': (150, 255), 'g': (0, 100), 'b': (0, 150)}
f_white_color = {
    'r': (235, 255),  # Red range
    'g': (235, 255),  # Green range
    'b': (235, 255)  # Blue range
}
processed_feature = False
WIDE_MODE_UI_SCALE = 0.75
# 编队界面的判据。team_close 是可交互按钮, 鼠标悬停时会放大变形, 匹配分数掉到 0.62;
# team_start_challenge 在同一帧不随悬停变化, 且下一步本来就要点它。
TEAM_SCREEN_FEATURES = ('team_start_challenge', 'team_close')
BOOK_SCROLL_X = 0.973
BOOK_SCROLL_BOTTOM = 0.8806
BOOK_VISIBLE_ROWS = 4
FIELD_BOSS_COUNT = 25
_CHALLENGE_FAILED_RE = re.compile(r'挑[战戰]失[败敗]|Challenge\s*Failed', re.IGNORECASE)
_EXIT_DOMAIN_BTN_RE = re.compile(r'^\s*(?:退[出齣]\s*副[本本]|Leave\s*Domain|Quit|Exit)\s*$', re.IGNORECASE)
_COMPANION_GIFT_BTN_RE = re.compile(
    r'领\s*取\s*伴\s*行\s*赠\s*礼|領\s*取\s*伴\s*行\s*贈\s*禮|Claim\s*(?:Companion\s*)?Gift',
    re.IGNORECASE,
)
_COMPANION_HEADER_RE = re.compile(
    r'长\s*迹\s*伴\s*行|長\s*跡\s*伴\s*行|Long\s*Journey|Companion\s*Milestone',
    re.IGNORECASE,
)
_MAP_TRAVEL_BTN_RE = re.compile(r'传\s*送|傳\s*送|快速旅行|Fast\s*Travel', re.IGNORECASE)
_SOLO_OR_TEAM_BTN_RE = re.compile(
    r'单人挑[战戰]|單人挑[戰]|开始挑[战戰]|開始挑[戰]|开启挑[战戰]|開啟挑[戰]|Solo|Start\s*Challenge',
    re.IGNORECASE,
)


@contextmanager
def delegate_sleep_check(parent, child):
    """在嵌套子任务期间将执行器 sleep_check 与检测间隔代理到活动子任务。"""
    if parent is None or child is None or parent is child:
        yield
        return
    stack = parent.__dict__.setdefault('_sleep_check_stack', [])
    prev_interval = getattr(parent, 'sleep_check_interval', -1)
    child_interval = getattr(child, 'sleep_check_interval', -1)
    stack.append(child)
    if child_interval >= 0 and (prev_interval < 0 or child_interval < prev_interval):
        parent.sleep_check_interval = child_interval
    try:
        yield
    finally:
        if stack and stack[-1] is child:
            stack.pop()
        elif child in stack:
            stack.remove(child)
        parent.sleep_check_interval = prev_interval


class BaseWWTask(BaseTask):
    map_zoomed = False
    # 最近一次看到队伍 HUD 在 / 这一段「不在」从哪一帧起 / 最近一次看到不在, 都是画面截下来的时刻。见 note_team_hud
    team_hud = (0.0, 0.0, 0.0)
    _GARDEN_SETTLE_LEAVE_POS = (0.425, 0.47)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.monthly_card_config = self.get_global_config('Monthly Card Config')
        self.char_config = self.get_global_config('Character Config')
        self.key_config = self.get_global_config('Game Hotkey')  # 游戏热键配置
        self.next_monthly_card_start = 0
        # 登录页可见标志: ensure_main 超时且确实卡在登录页时抛 CannotFindException
        # 让执行器退出, 不被外层恢复循环接住反复重试(上游原版 c0d097d0)。
        self.login_screen_visible = False
        self.scene: WWScene | None = None
        self._resource_verify_pending = False
        self._resource_verify_recovered = False
        self._handling_resource_verify = False
        self._in_resource_verify_check = False
        self._resource_verify_last_check = 0
        self._diag_last_log_time = 0
        self._diag_last_shot_time = 0
        self._sleep_check_stack = []
        self._delegating_sleep_check = False

    # ------------------------------------------------------------ 诊断辅助
    def _diag_log(self, message):
        """节流诊断日志，避免捕获异常时刷屏。"""
        now = time.monotonic()
        if now - self._diag_last_log_time < DIAGNOSTIC_LOG_INTERVAL:
            return
        self._diag_last_log_time = now
        try:
            self.log_warning(message)
        except Exception:
            logger.warning(message)

    def _diag_screenshot(self, tag, frame=None):
        """把关键帧落盘并记录路径；失败静默，绝不影响任务。

        返回落盘路径，供调用方写进诊断日志；节流时返回 None。
        """
        now = time.monotonic()
        if now - self._diag_last_shot_time < DIAGNOSTIC_SHOT_INTERVAL:
            return None
        self._diag_last_shot_time = now
        try:
            if frame is None:
                frame = self.executor.frame
            if frame is None:
                return None
            folder = os.path.join(os.getcwd(), 'screenshots', 'diagnostics')
            os.makedirs(folder, exist_ok=True)
            stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            path = os.path.join(folder, f'{tag}_{stamp}.png')
            cv2.imwrite(path, frame)
            logger.info('diagnostic screenshot saved: {} tag={}'.format(path, tag))
            return path
        except Exception as error:
            logger.debug(f'diagnostic screenshot {tag} failed: {error}')
            return None

    def ocr(self, *args, **kwargs):
        """OCR 包一层诊断：无效帧记录日志/截图，并识别资源校验失败弹窗。"""
        frame = kwargs.get('frame')
        # 判断本次调用是否为局部裁剪 OCR（如战斗 CD 栏、体力数字）：局部 OCR 只复用
        # 已返回的 texts 匹配弹窗，绝不每 2s 同步补跑全屏 OCR 拖慢战斗。
        is_cropped = bool(
            args
            or kwargs.get('box') is not None
            or any(kwargs.get(k) not in (None, 0, 1) for k in ('x', 'y', 'to_x', 'to_y'))
        )
        result = super().ocr(*args, **kwargs)
        try:
            self._diagnose_ocr_frame(frame, result)
            self._last_ocr_was_cropped = is_cropped
            self._check_resource_verify_failure(result, frame=frame)
        except Exception as error:
            if type(error).__name__ in ('TaskDisabledException', 'FinishedException'):
                raise
            logger.debug(f'ocr diagnostics failed: {error}')
        return result

    def _diagnose_ocr_frame(self, frame, result):
        now = time.monotonic()
        if now - getattr(self, '_diag_last_frame_check', 0) < DIAGNOSTIC_LOG_INTERVAL:
            return
        self._diag_last_frame_check = now
        if frame is None:
            try:
                frame = self.executor.frame
            except Exception:
                frame = None
        if frame is None:
            self._diag_log('OCR diagnostic: no frame available (capture restarting or game relaunching)')
            self._diag_screenshot('ocr_no_frame')
            return
        try:
            mean = float(np.mean(frame))
            if frame.size == 0 or mean < 3:
                self._diag_log(f'OCR diagnostic: suspicious frame shape={frame.shape} mean={mean:.2f}')
                self._diag_screenshot('ocr_invalid_frame', frame=frame)
        except Exception:
            pass

    @property
    def logged_in(self):
        return og.my_app.logged_in

    @logged_in.setter
    def logged_in(self, value):
        og.my_app.logged_in = value

    def is_open_world_auto_combat(self):
        from src.task.AutoCombatTask import AutoCombatTask
        from src.task.TacetTask import TacetTask
        from src.task.DailyTask import DailyTask
        if isinstance(self, AutoCombatTask):
            if not self.in_realm():
                return True
        elif isinstance(self, (TacetTask, DailyTask)):
            return True
        return False

    def zoom_map(self, esc=True):
        if not self.map_zoomed:
            self.log_info(self.tr('zoom map to max'))
            self.map_zoomed = True
            self.send_key('m', after_sleep=1)
            self.click_relative(0.94, 0.33, after_sleep=0.5)
            if esc:
                self.send_key('esc', after_sleep=1)

    def validate(self, key, value):
        message = self.validate_config(key, value)
        if message:
            return False, message
        else:
            return True, None

    def absorb_echo_text(self, ignore_config=False):
        if self.game_lang == 'zh_CN' or self.game_lang == 'en_US' or self.game_lang == 'zh_TW':
            return re.compile(r'(吸收|Absorb)')
        else:
            return None

    @property
    def absorb_echo_feature(self):
        return self.get_feature_by_lang('absorb')

    def get_feature_by_lang(self, feature):
        lang_feature = feature + '_' + self.game_lang
        if self.feature_exists(lang_feature):
            return lang_feature
        else:
            return None

    def set_check_monthly_card(self, next_day=False):
        if self.monthly_card_config.get('Check Monthly Card'):
            now = datetime.now()
            hour = int(self.monthly_card_config.get('Monthly Card Time') or 4) % 24
            # Calculate the next 4 o'clock in the morning
            next_four_am = now.replace(hour=hour, minute=0, second=0, microsecond=0)
            if now >= next_four_am or next_day:
                next_four_am += timedelta(days=1)
            next_monthly_card_start_date_time = next_four_am - timedelta(seconds=30)
            # Subtract 1 minute from the next 4 o'clock in the morning
            self.next_monthly_card_start = next_monthly_card_start_date_time.timestamp()
            logger.info('set next monthly card start time to {}'.format(next_monthly_card_start_date_time))
        else:
            self.next_monthly_card_start = 0

    @property
    def f_search_box(self):
        f_search_box = self.get_box_by_name('pick_up_f_hcenter_vcenter')
        f_search_box = f_search_box.copy(x_offset=-f_search_box.width * 0.3,
                                         width_offset=f_search_box.width * 0.65,
                                         height_offset=f_search_box.height * 6.5,
                                         y_offset=-f_search_box.height * 5,
                                         name='search_dialog')
        return f_search_box

    def find_f_with_claim_text(self):
        return self.find_f_with_text(target_text=[re.compile('领取|領取|Claim', re.IGNORECASE)])

    def ocr_match_with_invert(self, *args, match=None, name=None, **kwargs):
        """Run OCR normally; fall back to inverted colors only when nothing matched."""
        boxes = self.ocr(*args, match=match, name=name, **kwargs) or []
        if boxes:
            return boxes
        if kwargs.get('frame_processor') is not None or not match:
            return boxes
        try:
            inverted = self.ocr(*args, match=match, name=name,
                                frame_processor=invert_for_ocr, **kwargs) or []
        except TaskDisabledException:
            raise
        except Exception as e:
            self.log_debug(f'OCR invert fallback failed {name or match}: {e}')
            return boxes
        if inverted:
            self.log_debug(f'OCR invert fallback hit {name or match}: {len(inverted)}')
        return inverted

    def wait_screen_stable(self, max_wait=0.35, threshold=6.0):
        """Wait until consecutive fresh frames settle before OCR (reduces motion blur misses)."""
        def grab_small():
            try:
                frame = self.next_frame()
                if frame is None:
                    frame = getattr(self, 'frame', None)
                if frame is None:
                    return None
                return cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (64, 36))
            except TaskDisabledException:
                raise
            except Exception:
                return None

        prev = grab_small()
        if prev is None:
            return
        deadline = time.monotonic() + max(0.0, float(max_wait or 0))
        while time.monotonic() < deadline:
            self.sleep(0.08)
            cur = grab_small()
            if cur is None:
                return
            if float(cv2.absdiff(prev, cur).mean()) < threshold:
                return
            prev = cur

    def check_combat_end_notice(self):
        """Check center & left banners for explicit combat completion text (TTL-cached)."""
        if not self._can_probe_attr('ocr'):
            return False
        now = time.monotonic()
        last_at = getattr(self, '_combat_end_notice_at', -999.0)
        if now - last_at < COMBAT_END_NOTICE_TTL:
            return bool(getattr(self, '_combat_end_notice_hit', False))
        self._combat_end_notice_at = now
        hit = False
        for key, box in (('center', COMBAT_END_CENTER_BOX), ('left', COMBAT_END_LEFT_BOX)):
            try:
                found = self.ocr_match_with_invert(
                    box=self.box_of_screen(*box, name=f'combat_end_{key}'),
                    match=COMBAT_END_NOTICE_RE,
                    name=f'combat_end_{key}',
                )
            except TaskDisabledException:
                raise
            except Exception as error:
                self.log_debug(f'combat end notice OCR failed ({key}): {error}')
                found = []
            if found:
                self.log_info(f'Detected combat end notice ({key}): {getattr(found[0], "name", found[0])}')
                hit = True
                break
        self._combat_end_notice_hit = hit
        return hit

    def pickup_prompt_white_lines_present(self):
        """Detect two thin horizontal white border lines around the pickup prompt without OCR."""
        frame = getattr(self, 'frame', None)
        if frame is None or getattr(frame, 'size', 0) == 0 or getattr(frame, 'ndim', 0) != 3:
            return False
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = (int(v) for v in (
            PICKUP_PROMPT_BOX[0] * w, PICKUP_PROMPT_BOX[1] * h,
            PICKUP_PROMPT_BOX[2] * w, PICKUP_PROMPT_BOX[3] * h,
        ))
        crop = frame[max(0, y1):min(h, y2), max(0, x1):min(w, x2)]
        if crop.size == 0 or crop.shape[0] < 10 or crop.shape[1] < 40:
            return False
        pixels = crop[..., :3].astype(np.int16)
        max_c = pixels.max(axis=2)
        min_c = pixels.min(axis=2)
        white = ((max_c >= 200) & ((max_c - min_c) <= 45)).astype(np.uint8) * 255
        kernel_w = max(18, crop.shape[1] // 35)
        horizontal = cv2.morphologyEx(
            white, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (kernel_w, 1)))
        contours, _ = cv2.findContours(horizontal, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        lines = []
        for contour in contours:
            bx, by, bw, bh = cv2.boundingRect(contour)
            if bw < crop.shape[1] * 0.18:
                continue
            if bh > max(4, crop.shape[0] * 0.015):
                continue
            if bw / max(1, bh) < 10:
                continue
            lines.append((by, bx, bw))
        if len(lines) < 2:
            return False
        lines.sort()
        for i in range(len(lines)):
            for j in range(i + 1, len(lines)):
                dy = lines[j][0] - lines[i][0]
                if crop.shape[0] * 0.04 <= dy <= crop.shape[0] * 0.35:
                    overlap = min(lines[i][1] + lines[i][2], lines[j][1] + lines[j][2]) - max(lines[i][1], lines[j][1])
                    if overlap >= min(lines[i][2], lines[j][2]) * 0.5:
                        return True
        return False

    def find_f_with_text(self, target_text=None):
        f = self.find_one(Labels.pick_up_f_hcenter_vcenter, box=self.f_search_box, threshold=0.8)
        if not f:
            return None
        if not target_text:
            return f

        start = time.time()
        percent = 0.0
        while time.time() - start < 1:
            percent = self.calculate_color_percentage(f_white_color, f)
            if percent > 0.5:
                break
            self.next_frame()
            self.log_debug(f'f white color percent: {percent} wait')
        if percent < 0.5:
            return None

        if target_text:
            search_text_box = f.copy(x_offset=f.width * 5.2, width_offset=f.width * 6, height_offset=4.5 * f.height,
                                     y_offset=-0.8 * f.height, name='search_text_box')
            text = self.ocr_match_with_invert(box=search_text_box, match=target_text)
            logger.debug(f'found f with text {text}, target_text {target_text}')
            if text:
                if text[0].y > search_text_box.y + f.height * 1:
                    logger.debug(f'found f with text {text} below, target_text {target_text}')
                    self.scroll_relative(0.5, 0.5, 1)
                return f
        else:
            return f

    def has_target(self):
        return False

    def walk_to_yolo_echo(self, time_out=8, update_function=None, echo_threshold=0.5):
        last_direction = None
        start = time.time()
        no_echo_start = 0
        try:
            while time.time() - start < time_out:
                self.next_frame()
                if self.pick_f():
                    self.log_debug('pick echo success')
                    return True
                if self.in_combat():
                    self.log_debug('pick echo has_target return fail')
                    return False
                echos = self.find_echos(threshold=echo_threshold)
                if not echos:
                    if no_echo_start == 0:
                        no_echo_start = time.time()
                    elif time.time() - no_echo_start > 3:
                        self.log_debug(f'walk front to_echo, no echos found, break')
                        break
                    next_direction = 'w'
                else:
                    no_echo_start = 0
                    echo = echos[0]
                    center_distance = echo.center()[0] - self.width_of_screen(0.5)
                    threshold = 0.05 if not last_direction else 0.15
                    if abs(center_distance) < self.height_of_screen(threshold):
                        if echo.y + echo.height > self.height_of_screen(0.65):
                            next_direction = 's'
                        else:
                            next_direction = 'w'
                    elif center_distance > 0:
                        next_direction = 'd'
                    else:
                        next_direction = 'a'
                last_direction = self._walk_direction(last_direction, next_direction)
                if update_function is not None:
                    update_function()
        finally:
            self._stop_last_direction(last_direction)

    def _walk_direction(self, last_direction, next_direction):
        if next_direction != last_direction:
            self._stop_last_direction(last_direction)
            if next_direction:
                try:
                    self.send_key_down(next_direction)
                except BaseException:
                    self.send_key_up(next_direction)
                    raise
        return next_direction

    def _stop_last_direction(self, last_direction):
        if last_direction:
            self.send_key_up(last_direction)
        return None

    def walk_to_box(self, find_function, time_out=30, end_condition=None, y_offset=0.05, x_threshold=0.07,
                    use_hook=False, abort_condition=None):
        start = time.time()
        while time.time() - start < time_out:
            if ended := self.do_walk_to_box(find_function, time_out=time_out - (time.time() - start),
                                            end_condition=end_condition, y_offset=y_offset,
                                            x_threshold=x_threshold, use_hook=use_hook,
                                            abort_condition=abort_condition):
                return ended

    def do_walk_to_box(self, find_function, time_out=30, end_condition=None, y_offset=0.05, x_threshold=0.07,
                       use_hook=False, abort_condition=None):
        if find_function:
            aborted = False

            def _wait_pred():
                nonlocal aborted
                if abort_condition and abort_condition():
                    aborted = True
                    return True
                return (not end_condition or end_condition()) or find_function()

            self.wait_until(_wait_pred, raise_if_not_found=True, time_out=time_out)
            if aborted:
                raise RuntimeError('walk aborted by screen state')
        last_direction = None
        start = time.time()
        ended = False
        running = False
        last_target = None
        centered = False
        try:
            while time.time() - start < time_out:
                self.next_frame()
                if abort_condition and abort_condition():
                    raise RuntimeError('walk aborted by screen state')
                if end_condition:
                    ended = end_condition()
                    if ended:
                        logger.info(f'do_walk_to_box ended {ended}')
                        break
                treasure_icon = find_function()
                if isinstance(treasure_icon, list):
                    if len(treasure_icon) > 0:
                        treasure_icon = treasure_icon[0]
                    else:
                        treasure_icon = None
                if treasure_icon:
                    last_target = treasure_icon
                if last_target is None:
                    next_direction = self.opposite_direction(last_direction)
                    self.log_info(self.tr('find_function not found, change to opposite direction'))
                else:
                    x, y = last_target.center()
                    y = max(0, y - self.height_of_screen(y_offset))
                    x_abs = abs(x - self.width_of_screen(0.5))
                    threshold = 0.04 if not last_direction else x_threshold
                    recenter_threshold = max(x_threshold * 1.6, 0.12)
                    if centered:
                        if x_abs > self.width_of_screen(recenter_threshold):
                            centered = False
                    elif x_abs <= self.width_of_screen(threshold):
                        centered = True
                    if not centered:
                        if x > self.width_of_screen(0.5):
                            next_direction = 'd'
                        else:
                            next_direction = 'a'
                    else:
                        if last_direction == 's':
                            center = 0.45
                        elif last_direction == 'w':
                            center = 0.6
                        else:
                            center = 0.5
                        if y > self.height_of_screen(center):
                            next_direction = 's'
                        else:
                            next_direction = 'w'
                if next_direction != last_direction:
                    if last_direction:
                        self.send_key_up(last_direction)
                    last_direction = next_direction
                    if next_direction:
                        self.send_key_down(next_direction)
                if running:
                    if not self.find_one('on_the_wall', threshold=0.7):
                        self.log_info(self.tr('not on the wall, stop running'))
                        self.mouse_up(key='right')
                        running = False
                elif next_direction == 'w' and self.find_one('on_the_wall', threshold=0.7):
                    self.log_info(self.tr('on the wall, start running'))
                    running = True
                    self.mouse_down(key='right')
                    self.sleep(0.1)
                if use_hook and next_direction == 'w':
                    if self.find_one('tool_teleport', 0.75):
                        self.send_key(self.key_config['Tool Key'])
                        self.sleep(3)
                        continue
        finally:
            try:
                if last_direction:
                    self.send_key_up(last_direction)
            finally:
                if running:
                    self.mouse_up(key='right')
        if not end_condition:
            return last_direction is not None
        else:
            return ended

    def opposite_direction(self, direction):
        if direction == 'w':
            return 's'
        elif direction == 's':
            return 'w'
        elif direction == 'a':
            return 'd'
        elif direction == 'd':
            return 'a'
        else:
            return 'w'

    def get_direction(self, location_x, location_y, screen_width, screen_height, centered, current_direction):
        """
        Determines the direction ('w', 'a', 's', 'd') closest to the screen center.
        Args:
            location_x: The x-coordinate of the point.
            location_y: The y-coordinate of the point.
            screen_width: The width of the screen.
            screen_height: The height of the screen.
        Returns:
            A string "w", "a", "s", or "d".
        """
        if screen_width <= 0 or screen_height <= 0:
            # Handle invalid dimensions, default based on horizontal position
            return "a" if location_x < screen_width / 2 else "d"
        center_x = screen_width / 2
        center_y = screen_height / 2
        # Calculate vector from point towards the center
        delta_x = center_x - location_x
        delta_y = center_y - location_y
        # Determine dominant direction based on vector magnitude
        direction = None
        if (abs(delta_x) > abs(delta_y) or (not current_direction and abs(delta_x) > 0.05 * screen_height)
                or abs(delta_x) > 0.15 * screen_height):
            # More horizontal movement needed
            return "a" if delta_x > 0 else "d"

            # More vertical movement needed (or equal)
        return "w" if delta_y > 0 else "s"

    def find_treasure_icon(self):
        is_cloud = _cloud_mode(self)
        threshold = 0.72 if is_cloud else 0.8
        box = self.box_of_screen(0.01, 0.06, 0.99, 0.92, hcenter=True, vcenter=True)
        # Downscaling blurs the thin icon when it starts on odd pixels (0.79 instead of 0.99 at 1440p).
        # Check at full size before reporting it missing.
        hit = (self.find_one('treasure_icon', box=box, threshold=threshold, target_height=720)
               or self.find_one('treasure_icon', box=box, threshold=threshold))
        if hit or not is_cloud:
            return hit
        # Cloud streaming compression/scaling can push valid icons slightly below 0.72;
        # retry at 0.64 (preferring 720p normalized height) while ignoring top-left minimap hits.
        def _is_minimap_hit(candidate):
            w = max(1, int(getattr(self, 'width', 0) or 1920))
            h = max(1, int(getattr(self, 'height', 0) or 1080))
            cx, cy = candidate.center()
            minimap_box = None
            getter = getattr(self, 'get_box_by_name', None)
            if callable(getter):
                try:
                    raw = getter('box_minimap')
                    if raw is not None and all(
                        isinstance(getattr(raw, attr, None), (int, float))
                        for attr in ('x', 'y', 'width', 'height')
                    ):
                        minimap_box = raw
                except Exception:
                    minimap_box = None
            if minimap_box is not None:
                pad = 6
                return (minimap_box.x - pad <= cx <= minimap_box.x + minimap_box.width + pad
                        and minimap_box.y - pad <= cy <= minimap_box.y + minimap_box.height + pad)
            return cx < 0.16 * w and cy < 0.24 * h

        has_find_feature = (
            'find_feature' in getattr(self, '__dict__', {})
            or getattr(getattr(self, '_executor', None), 'feature_set', None) is not None
        )
        if has_find_feature and callable(getattr(self, 'find_feature', None)):
            for th_kwargs in ({'target_height': 720}, {}):
                hits = self.find_feature('treasure_icon', box=box, threshold=0.64, **th_kwargs) or []
                valid_hits = [h for h in hits if not _is_minimap_hit(h)]
                if valid_hits:
                    return max(valid_hits, key=lambda b: float(getattr(b, 'confidence', 0.0)))
            return None

        fallback = (self.find_one('treasure_icon', box=box, threshold=0.64, target_height=720)
                    or self.find_one('treasure_icon', box=box, threshold=0.64))
        if fallback and _is_minimap_hit(fallback):
            return None
        return fallback

    # 前台输入(SendInput)下脚本自己按的 F 会改按键状态, 让 "按 F 开战" 把
    # 开箱/领奖的 F 误判成玩家开战。发键前通知 watcher, 这段上升沿会被忽略。
    # 后台 PostMessage 下 watcher 本就读不到, note 是 no-op, 无副作用。
    def _note_self_f(self, key, down_time=None):
        if str(key).lower() != 'f':
            return
        try:
            from src.combat.FKeyStart import f_key_watcher
            f_key_watcher.note_self_key(key, down_time=down_time)
        except Exception:
            pass

    def _note_self_f_up(self, key):
        if str(key).lower() != 'f':
            return
        try:
            from src.combat.FKeyStart import f_key_watcher
            f_key_watcher.note_self_key_up(key)
        except Exception:
            pass

    def send_key(self, key, down_time=0.02, interval=-1, after_sleep=0):
        self._note_self_f(key, down_time=down_time)
        try:
            return super().send_key(key, down_time=down_time, interval=interval, after_sleep=after_sleep)
        finally:
            self._note_self_f_up(key)

    def send_key_down(self, key, after_sleep=0):
        self._note_self_f(key)  # 按住, 等 send_key_up / note_self_key_up 才放行
        return super().send_key_down(key, after_sleep=after_sleep)

    def send_key_up(self, key, after_sleep=0):
        try:
            return super().send_key_up(key, after_sleep=after_sleep)
        finally:
            self._note_self_f_up(key)

    def click(self, x=-1, y=-1, move_back=False, name=None, interval=-1, move=False, down_time=None, after_sleep=0,
              key="left"):
        if x == -1 and y == -1:
            x = self.width_of_screen(0.5)
            y = self.height_of_screen(0.5)
            move = False
            if down_time is None:
                down_time = 0.01
        elif down_time is None:
            down_time = 0.2
        return super().click(x, y, move_back, name, interval, move=move, down_time=down_time, after_sleep=after_sleep,
                             key=key)

    def check_for_monthly_card(self):
        if not getattr(self, 'in_sleep_check', False) and self.should_check_monthly_card():
            start = time.time()
            logger.info(f'check_for_monthly_card start check')
            if self.in_combat():
                logger.info(f'check_for_monthly_card in combat return')
                return time.time() - start
            if self.in_team_and_world():
                prev_in_sleep = getattr(self, 'in_sleep_check', False)
                self.in_sleep_check = True
                try:
                    logger.info(f'check_for_monthly_card in team send sleep until monthly card popup')
                    monthly_card = self.wait_until(self.handle_monthly_card, time_out=120, raise_if_not_found=False)
                    logger.info(f'wait monthly card end {monthly_card}')
                finally:
                    self.in_sleep_check = prev_in_sleep
                cost = time.time() - start
                return cost
        return 0

    def in_realm(self):
        return not bool(getattr(self, 'treat_as_not_in_realm', False)) and self.find_one('illusive_realm_exit',
                                                                                         threshold=0.7,
                                                                                         frame_processor=convert_bw) and self.in_team()[0] and not self.find_one(
            'world_earth_icon', threshold=0.55,
            frame_processor=convert_bw)

    def in_world(self):
        return self.find_one('world_earth_icon', threshold=0.55,
                             frame_processor=convert_bw) and self.in_team()[0] and not self.find_one('illusive_realm_exit',
                                                                                                  threshold=0.7,
                                                                                                  frame_processor=convert_bw)

    def in_illusive_realm(self):
        return self.find_one('new_realm_4') and self.in_realm() and self.find_one('illusive_realm_menu', threshold=0.6)

    def walk_until_f(self, direction='w', time_out=1, raise_if_not_found=True, backward_time=0, target_text=None,
                     check_combat=False, running=False):
        logger.info(f'walk_until_f direction {direction} target_text: {target_text}')
        if not self.find_f_with_text(target_text=target_text):
            # 视角朝前
            self.middle_click(after_sleep=0.2)
            if backward_time > 0:
                if self.send_key_and_wait_f('s', raise_if_not_found, backward_time, target_text=target_text,
                                            running=running, check_combat=check_combat):
                    logger.info('walk backward found f')
                    return True
            if self.send_key_and_wait_f(direction, raise_if_not_found, time_out, target_text=target_text,
                                        running=running, check_combat=check_combat):
                logger.info('walk forward found f')
                return True
            return False
        else:
            return True

    def get_stamina(self):
        boxes = self.wait_ocr(0.49, 0.0, 0.92, 0.12, raise_if_not_found=False,
                              match=[number_re, stamina_re])
        if not boxes:
            self._screenshot_stamina_error_throttled()
            return -1, -1, -1
        current = -1
        stamina_box = None
        backup_480_boxes = []
        digit_boxes = []
        for box in boxes:
            text = str(getattr(box, 'name', '') or '').strip()
            if match := stamina_re.search(text):
                if int(match.group(2)) == 480:
                    backup_480_boxes.append((box, int(match.group(1))))
                else:
                    current = int(match.group(1))
                    stamina_box = box
            else:
                cleaned = re.sub(r'[\s,]', '', text)
                if re.fullmatch(r'\d+', cleaned):
                    digit_boxes.append((box, int(cleaned)))
        if current < 0:
            # 仅读到零散数字（如延迟/FPS/备用结晶）而未读到「当前/240」时视为失败，
            # 绝不能退回 current=0 误判体力耗尽或触发 90 分钟空等。
            self._screenshot_stamina_error_throttled()
            return -1, -1, -1
        sx = getattr(stamina_box, 'x', None)
        width = getattr(self, 'width', 0) or 0
        max_dx = width * 0.22 if width > 0 else None

        def _pick_left(candidates):
            if not candidates:
                return None
            if sx is not None:
                left_boxes = [
                    (b, val) for b, val in candidates
                    if getattr(b, 'x', None) is not None
                    and b.x < sx
                    and 0 <= val <= 480
                    and (max_dx is None or (sx - b.x) <= max_dx)
                ]
                if left_boxes:
                    return max(left_boxes, key=lambda item: item[0].x)[1]
                return None
            valid = [val for _, val in candidates if 0 <= val <= 480]
            return valid[0] if valid else None

        picked_480 = _pick_left(backup_480_boxes)
        if picked_480 is not None:
            back_up = picked_480
        else:
            picked_digit = _pick_left(digit_boxes)
            back_up = picked_digit if picked_digit is not None else 0
        if back_up == 0:
            raw_desc = [(str(getattr(b, 'name', '') or '').strip(), getattr(b, 'x', None)) for b in boxes]
            sig = tuple(raw_desc)
            if getattr(self, '_last_zero_backup_raw_sig', None) != sig:
                self._last_zero_backup_raw_sig = sig
                logger.info(f'get_stamina backup=0 raw_boxes={raw_desc}')
        else:
            self._last_zero_backup_raw_sig = None
        self.info_set('current_stamina', current)
        self.info_set('back_up_stamina', back_up)
        self._record_profile_stamina(current, back_up)
        return current, back_up, current + back_up

    def _record_profile_stamina(self, current, back_up=None):
        """Best-effort snapshot of current/backup Waveplates for DailyReport cards."""
        try:
            key_acct, server, folder = self._daily_report_context()
            if not key_acct:
                return
            snap = (key_acct, int(current), int(back_up) if back_up is not None and back_up >= 0 else None)
            now_mono = time.monotonic()
            prev = getattr(self, '_last_profile_stamina_snap', None)
            prev_ts = getattr(self, '_last_profile_stamina_ts', 0.0)
            if prev == snap and now_mono - prev_ts < 45:
                return
            self._last_profile_stamina_snap = snap
            self._last_profile_stamina_ts = now_mono
            from src.task.account.AccountProfileStore import AccountProfileStore
            AccountProfileStore(folder).update_stamina(
                key_acct, current, back_up=back_up, server=server, source='game')
        except Exception:
            pass

    def _record_profile_activity(self, points=None, claimed=None):
        """Best-effort snapshot of daily activity points / claim status."""
        try:
            key_acct, _, folder = self._daily_report_context()
            if not key_acct:
                return
            from src.task.account.AccountProfileStore import AccountProfileStore
            AccountProfileStore(folder).record_activity(
                key_acct, points=points, claimed=claimed)
        except Exception:
            pass

    def _record_profile_weekly_boss(self, used_delta=0, remaining=None, cap=None, source=None):
        """Best-effort update of Weekly Boss remaining claims."""
        try:
            key_acct, _, folder = self._daily_report_context()
            if not key_acct:
                return
            from src.task.account.AccountProfileStore import AccountProfileStore, WEEKLY_BOSS_CAP
            AccountProfileStore(folder).record_weekly_boss(
                key_acct, used_delta=used_delta, remaining=remaining,
                cap=cap or WEEKLY_BOSS_CAP, source=source)
        except Exception:
            pass

    def _record_profile_weekly_garden(self, done=True):
        """Best-effort update of Weekly Garden completion."""
        try:
            key_acct, _, folder = self._daily_report_context()
            if not key_acct:
                return
            from src.task.routine.StaminaBudget import WeeklyCompletionStore
            from src.task.account.AccountProfileStore import AccountProfileStore
            if done:
                WeeklyCompletionStore(folder).mark_done('weekly_garden', account=key_acct)
            AccountProfileStore(folder).record_weekly_garden(key_acct, done=done)
        except Exception:
            pass

    def capture_esc_profile(self):
        """Read nickname / union level / feature code when the ESC menu is already visible."""
        try:
            from src.task.account.FeatureCodeStore import FeatureCodeStore, extract_feature_code
            from src.task.account.AccountProfileStore import AccountProfileStore
            key_acct, server, folder = self._daily_report_context()
            boxes = self.ocr(0.02, 0.04, 0.32, 0.24) or []
            if not boxes:
                return
            feature_code = None
            union_level = None
            nickname = None
            union_re = re.compile(r'(?:联觉等级|聯覺等級|Union\s*Level)\s*[:：]?\s*(\d{1,3})', re.IGNORECASE)
            skip_re = re.compile(r'特征码|特徵碼|UID|联觉|聯覺|Union|SOL|等级|等級|Lv', re.IGNORECASE)
            for box in boxes:
                text = str(getattr(box, 'name', '') or '').strip()
                if not text:
                    continue
                if feature_code is None:
                    code = extract_feature_code(text)
                    if code:
                        feature_code = code
                if union_level is None:
                    if m := union_re.search(text):
                        union_level = int(m.group(1))
            for box in sorted(boxes, key=lambda b: getattr(b, 'y', 0)):
                text = str(getattr(box, 'name', '') or '').strip()
                if not text or skip_re.search(text) or text.isdigit() or len(text) > 24:
                    continue
                nickname = text
                break
            if not (feature_code or nickname or union_level):
                return
            if not key_acct and feature_code:
                key_acct = FeatureCodeStore(folder).account_for(feature_code) or ''
            if key_acct:
                if feature_code:
                    FeatureCodeStore(folder).learn(key_acct, feature_code)
                AccountProfileStore(folder).update_identity(
                    key_acct, nickname=nickname, union_level=union_level,
                    feature_code=feature_code, server=server or None)
        except Exception:
            pass

    def capture_profile_if_incomplete(self, account_key=''):
        """When nickname or union level is still unknown, peek ESC once from overworld."""
        if not (hasattr(self, 'ocr') and hasattr(self, 'wait_feature') and hasattr(self, 'send_key')):
            return False
        try:
            from src.task.account.AccountProfileStore import AccountProfileStore
            ctx_acct, _, folder = self._daily_report_context()
            key_acct = str(account_key or ctx_acct or '').strip()
            if not key_acct:
                return False
            prof = AccountProfileStore(folder).get(key_acct)
            if prof.get('nickname') and prof.get('union_level'):
                return False
            self.send_key('esc', after_sleep=1.2)
            try:
                if self.wait_feature('esc_setting', time_out=3, raise_if_not_found=False):
                    self.capture_esc_profile()
                    return True
            finally:
                if hasattr(self, 'back'):
                    self.back(after_sleep=0.5)
                else:
                    self.send_key('esc', after_sleep=0.5)
        except Exception as err:
            if type(err).__name__ in ('TaskDisabledException', 'FinishedException'):
                raise
        return False

    def _screenshot_stamina_error_throttled(self):
        now = time.monotonic()
        last = getattr(self, '_last_stamina_error_shot', -math.inf)
        if now - last >= 30:
            self._last_stamina_error_shot = now
            self.screenshot('stamina_error')

    # 自然恢复上限 240 点/天 => 1440/240 = 6 分钟/点。等待估算与账本口径一致；
    # 之前按 4 分钟/点(240s)算会让超时系统性偏短 1/3，攒不够就放弃。
    STAMINA_RECOVER_SECONDS = 360
    # 单缺口最多等 90 分钟(15 点 @6min)，超时就放弃继续后面的步骤。
    STAMINA_WAIT_HARD_CAP = 5400
    STAMINA_READ_RETRIES = 3  # OCR 偶发读不到体力时重试次数
    STAMINA_READ_RETRY_SLEEP = 1.0

    def _read_stamina_reliable(self):
        """读体力；OCR 偶发失败时重试，避免一次读不到就放弃整个等待。"""
        for attempt in range(self.STAMINA_READ_RETRIES):
            current, back_up, total = self.get_stamina()
            if current >= 0:
                return current, back_up, total
            if attempt + 1 < self.STAMINA_READ_RETRIES:
                self.sleep(self.STAMINA_READ_RETRY_SLEEP)
        return -1, -1, -1

    def _configured_backup_crystal_cap(self):
        """Return configured backup crystal max points if enabled, else 0."""
        if not (getattr(self, '_routine_wait_stamina', False)
                and getattr(self, '_routine_use_backup_crystal', False)):
            return 0
        return max(0, int(getattr(self, '_routine_backup_crystal_max', 0) or 0))

    def _effective_backup_budget(self, back_up=0):
        """Return usable backup crystal points under the current routine stamina settings."""
        cap = self._configured_backup_crystal_cap()
        if cap <= 0 or back_up is None or back_up < 0:
            return 0
        return min(cap, int(back_up))

    def _can_afford_with_backup(self, current, back_up, need):
        """Whether current natural stamina plus permitted backup crystal covers ``need``."""
        if current < 0:
            return False
        if current >= need:
            return True
        return (current + self._effective_backup_budget(back_up)) >= need

    def _confirm_backup_crystal_dialog(self, claim_btn, max_amount=None):
        """Confirm ``补充结晶波片 -> 兑换结晶波片`` and re-click claim if shown.

        Triple-lock safety check: only ever exchanges the leftmost green
        ``结晶单质`` (never ``结晶溶剂`` or ``星声`` / Astrite), and cancels
        immediately if OCR cannot confirm it or if the amount exceeds ``max_amount``.
        """
        if not self.wait_feature('gem_add_stamina', horizontal_variance=0.4, vertical_variance=0.05,
                                 time_out=2, settle_time=0.5):
            return False

        def _ocr_text(x1, y1, x2, y2):
            boxes = self.ocr(x1, y1, x2, y2) or []
            return ' '.join(str(getattr(b, 'name', '') or '').strip() for b in boxes if getattr(b, 'name', None))

        def _cancel_dialog(close_outer=False):
            self.click_relative(0.30, 0.71, hcenter=True, after_sleep=0.8)
            if close_outer:
                # Lock 2 / Lock 3 run inside the second confirmation dialog; closing
                # it can leave the outer gem_add_stamina dialog open on screen.
                try:
                    if self.find_one('gem_add_stamina', horizontal_variance=0.4,
                                     vertical_variance=0.05, threshold=0.7):
                        self.click_relative(0.30, 0.71, hcenter=True, after_sleep=0.6)
                except Exception:
                    pass
            return False

        # Check disabled budget before clicking through Lock 1 into the second dialog.
        if max_amount is not None and max_amount <= 0:
            logger.warning(f'Refusing backup crystal exchange: disabled (max_amount={max_amount})')
            return _cancel_dialog()

        # Lock 1: 补充结晶波片弹窗必须确认选中「结晶单质」，否则尝试点最左侧绿色卡片再复核；仍不对则取消
        text1 = _ocr_text(0.35, 0.53, 0.65, 0.62)
        if not (_BACKUP_CRYSTAL_OK_RE.search(text1) and not _BACKUP_CRYSTAL_FORBID_RE.search(text1)):
            self.click_relative(0.405, 0.46, hcenter=True, after_sleep=0.5)
            text1 = _ocr_text(0.35, 0.53, 0.65, 0.62)
        if not (_BACKUP_CRYSTAL_OK_RE.search(text1) and not _BACKUP_CRYSTAL_FORBID_RE.search(text1)):
            logger.warning(f'Refusing backup crystal dialog 1: expected 结晶单质, got {text1!r}')
            return _cancel_dialog()

        self.click_relative(0.70, 0.71, hcenter=True, after_sleep=1)

        # Lock 2: 兑换结晶波片二次确认弹窗左侧必须是「结晶单质」，且全区不含溶剂/星声
        left_text = _ocr_text(0.22, 0.44, 0.50, 0.56)
        full_text = f'{left_text} {_ocr_text(0.20, 0.56, 0.78, 0.64)}'.strip()
        if not (_BACKUP_CRYSTAL_OK_RE.search(left_text)
                and not _BACKUP_CRYSTAL_FORBID_RE.search(left_text)
                and not _BACKUP_CRYSTAL_FORBID_RE.search(full_text)):
            logger.warning(f'Refusing backup crystal dialog 2: left={left_text!r}, full={full_text!r}')
            return _cancel_dialog(close_outer=True)

        # Lock 3: 数量上限校验（如配置最大使用 5 点则绝不兑换超过 5 点；0 表示禁用兑换）
        if max_amount is not None:
            amt_match = _BACKUP_CRYSTAL_AMOUNT_RE.search(left_text) or _BACKUP_CRYSTAL_AMOUNT_RE.search(full_text)
            if not amt_match:
                logger.warning(f'Refusing backup crystal exchange: amount unreadable in {left_text!r} / {full_text!r}')
                return _cancel_dialog(close_outer=True)
            amt = int(amt_match.group(1) or amt_match.group(2))
            if amt > max_amount:
                logger.warning(f'Refusing backup crystal exchange: amount {amt} exceeds max {max_amount}')
                return _cancel_dialog(close_outer=True)

        logger.info('Backup crystal verified (结晶单质); exchanging and re-claiming reward.')
        self.click_relative(0.70, 0.71, hcenter=True, after_sleep=1)
        self.back(after_sleep=1)
        self.click(claim_btn, after_sleep=1)
        return True

    def wait_for_stamina_enough(self, need, gap_limit=10):
        """有限次数副本体力不足时，等自然恢复到够本次所需（或进入备用结晶阈值内）。

        Only waits when the total shortfall is small (<= gap_limit) so an abnormal
        large shortfall can never stall the routine for hours. When auto backup
        crystal is enabled, waits only until natural stamina reaches
        ``need - usable_backup`` so the remaining shortfall is covered by backup
        crystals. Caller must be on a screen where get_stamina() works (e.g. F2 book).

        Returns True if enough stamina is available now or after waiting,
        False if the gap is too large or the wait timed out.
        """
        current, back_up, _ = self._read_stamina_reliable()
        if current < 0:
            return False
        if current >= need:
            return True
        usable_backup = self._effective_backup_budget(back_up)
        target_natural = max(0, need - usable_backup)
        wait_gap = max(0, target_natural - current)
        if wait_gap > gap_limit:
            self.log_info(self.tr('Stamina short by {gap}, above the {limit} limit; skip waiting.').format(
                gap=wait_gap, limit=gap_limit))
            return False

        if current >= target_natural:
            use_backup = need - current
            self.log_info(self.tr(
                'Stamina short by {gap}, within backup crystal limit ({usable}); using {use_backup} backup crystal.'
            ).format(gap=need - current, usable=usable_backup, use_backup=use_backup))
            self.set_flow_detail(f'体力 {current}/{need}，使用 {use_backup} 点备用结晶补齐')
            return True

        # Same daily ledger as the custom-flow wait step: at most 240 natural
        # stamina per 04:00 game-day, isolated per account. Best-effort so
        # mocks/tasks without an executor keep the old behaviour.
        ledger, account = self._stamina_wait_ledger()
        if ledger is not None:
            remaining = ledger.remaining(account=account)
            if remaining < wait_gap:
                self.log_info(self.tr(
                    'Stamina wait skipped: needs {gap}, today left {left}.'
                ).format(gap=wait_gap, left=remaining))
                return False

        # +300s 余量: wait_gap 点恢复恰好需要 wait_gap*360 秒, 不留余量会在差 1 点时
        # 因 OCR 轮询开销必然超时。记录等待开始时间，跨凌晨 4 点时不挤占次日额度。
        from src.task.routine.StaminaBudget import reset_day
        start_now = datetime.now()
        start_day = reset_day(start_now)
        time_out = min(max(wait_gap * self.STAMINA_RECOVER_SECONDS + 300, 60), self.STAMINA_WAIT_HARD_CAP)
        self.log_info(self.tr('Stamina short by {gap}; waiting up to {minutes:.0f} min for recovery.').format(
            gap=wait_gap, minutes=time_out / 60))
        if usable_backup > 0:
            self.set_flow_detail(
                f'体力不足（{current}/{need}），等待恢复至 {target_natural} 后用备用结晶补齐（约 {max(1, int(round(time_out / 60)))} 分钟）'
            )
        else:
            self.set_flow_detail(f'体力不足（{current}/{need}），等待自然恢复（约 {max(1, int(round(time_out / 60)))} 分钟）')

        def _poll_recover_if_needed():
            # 长时间等体力期间：避免紧密轮询刷屏，同时处理月卡/云游戏断线/网络重连弹窗。
            try:
                if hasattr(self, 'handle_monthly_card'):
                    self.handle_monthly_card()
                if hasattr(self, 'handle_cloud_disconnect'):
                    self.handle_cloud_disconnect()
                if hasattr(self, '_cloud_keepalive_nudge'):
                    self._cloud_keepalive_nudge()
                if hasattr(self, '_handle_disconnect_popup'):
                    self._handle_disconnect_popup()
            except Exception as err:
                if type(err).__name__ in (
                    'TaskDisabledException', 'FinishedException',
                    'AccountBannedException', 'CloudTimeExhaustedException',
                    'CloudAuthRequiredException',
                ):
                    raise
            sleep_fn = getattr(self, 'sleep', None)
            if callable(sleep_fn):
                sleep_fn(15)

        state = {'crossed_reset': False, 'aborted': False, 'consec_neg': 0, 'reopened': False}

        def _stamina_ready():
            if reset_day() != start_day:
                state['crossed_reset'] = True
                return True
            val, poll_backup, _ = self._read_stamina_reliable()
            if val < 0:
                state['consec_neg'] += 1
                if state['consec_neg'] >= 3 and not state['reopened']:
                    state['reopened'] = True
                    if hasattr(self, 'openF2Book'):
                        try:
                            self.openF2Book('gray_book_boss')
                        except Exception:
                            pass
                    return False
                if state['consec_neg'] >= 6:
                    state['aborted'] = True
                    return True
                return False
            state['consec_neg'] = 0
            poll_usable = self._effective_backup_budget(poll_backup)
            poll_target = max(0, need - poll_usable)
            if poll_usable > 0:
                self.set_flow_detail(f'体力不足（{val}/{poll_target}），等待恢复后用备用结晶补齐...')
            else:
                self.set_flow_detail(f'体力不足（{val}/{need}），等待自然恢复中...')
            if val < poll_target:
                return False
            if val < need and poll_usable > 0:
                val2, poll_backup2, _ = self._read_stamina_reliable()
                return self._can_afford_with_backup(val2, poll_backup2, need)
            return True

        result = self.wait_until(
            _stamina_ready,
            time_out=time_out, settle_time=0, raise_if_not_found=False,
            post_action=_poll_recover_if_needed)
        if result and not state['crossed_reset'] and not state['aborted']:
            if ledger is not None:
                ledger.add(wait_gap, now=start_now, account=account)
            self.log_info(self.tr('Stamina recovered; continue.'))
            return True
        # Credit only what actually recovered so a timeout/reset cannot burn the
        # whole daily allowance.
        after, _, _ = self._read_stamina_reliable()
        actual = max(0, int(after - current)) if after > 0 else 0
        if ledger is not None and actual:
            ledger.add(actual, now=start_now, account=account)
        if state['crossed_reset']:
            self.log_info(self.tr('Stamina wait stopped at 04:00 daily reset; continue.'))
        elif state['aborted']:
            self.log_warning(self.tr('Stamina unreadable repeatedly during wait; aborting wait.'))
        else:
            self.log_info(self.tr('Timed out waiting for stamina; continue with remaining steps.'))
        return False

    def _handle_disconnect_popup(self):
        """等待体力/长任务期间处理 PC 端网络断线/重连弹窗，防止长时间卡死。"""
        if not hasattr(self, 'ocr') or not hasattr(self, 'box_of_screen'):
            return False
        texts = self.ocr(box=self.box_of_screen(0.2, 0.25, 0.8, 0.75, hcenter=True, vcenter=True),
                         log=getattr(self, 'debug', False))
        if not texts or not self.find_boxes(texts, match=_DISCONNECT_POPUP_TEXT_RE):
            return False
        btn = self.find_boxes(texts, match=_DISCONNECT_CONFIRM_TEXTS)
        if btn:
            self.log_info(self.tr('Network disconnect popup detected; clicking reconnect'))
            self.click(btn[0], after_sleep=3)
            return True
        return False

    def _stamina_wait_ledger(self):
        """Best-effort (ledger, account key); (None, '') when unavailable."""
        try:
            from src.task.routine.StaminaBudget import StaminaWaitLedger
            config_folder = getattr(getattr(self, 'executor', None), 'config_folder', None) or 'configs'
            account = ''
            try:
                from src import schedule_runtime
                # 进程级当前账号优先: CLI --schedule-account 在切号后不变,
                # 流程内嵌任务还会临时屏蔽它, 都会导致退化成空账号共享桶。
                account = str(schedule_runtime.current_account() or '').strip()
                if not account:
                    account = str(schedule_runtime.scheduled_account() or '').strip()
            except Exception:
                pass
            if not account:
                account = str(self.config.get('Account') or self.info.get('account') or '').strip()
            return StaminaWaitLedger(config_folder), account
        except Exception:
            return None, ''

    def _daily_report_context(self):
        """Best-effort (account, server, config folder) for daily reporting."""
        config_folder = getattr(getattr(self, 'executor', None), 'config_folder', None) or 'configs'
        account = ''
        server = ''
        try:
            from src import schedule_runtime
            account = str(schedule_runtime.current_account() or '').strip()
            if not account:
                account = str(schedule_runtime.scheduled_account() or '').strip()
            server = str(schedule_runtime.scheduled_server() or '').strip()
        except Exception:
            pass
        if not account:
            account = str(self.config.get('Account') or self.info.get('account') or '').strip()
        # 直接运行单个副本/日常任务（没走登录、没命令行账号）时，从游戏内
        # 特征码反查账号。每个任务实例只尝试一次，避免每次领奖都做全屏 OCR。
        if not account and not getattr(self, '_feature_account_resolved', False):
            attempts = int(getattr(self, '_feature_code_attempts', 0) or 0)
            if attempts < 2:
                self._feature_code_attempts = attempts + 1
                try:
                    from src.task.account.FeatureCodeStore import resolve_account
                    resolved, _ = resolve_account(self, str(config_folder))
                    if resolved:
                        account = resolved
                        self._feature_account_resolved = True
                        try:
                            from src.schedule_runtime import set_current_account
                            set_current_account(resolved)
                        except Exception:
                            pass
                except Exception:
                    pass
        if not server:
            server = str(self.config.get('Server') or self.info.get('server') or '').strip()
        if account and not server:
            try:
                from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore
                for row in MultiAccountConfigStore(str(config_folder)).load():
                    if row.get('account_key') == account:
                        server = str(row.get('server') or '').strip()
                        break
            except Exception:
                pass
        return account, server, str(config_folder)

    def report_stamina_used(self, used, label=None, reward=None):
        """Record a real Waveplate spend for a standalone task (best effort).

        Routine steps are recorded by RoutineTask from the shared probe, and
        mark themselves active, so a spend inside the pipeline is not counted
        twice. A task reused as a sub-task of another task sets the instance
        flag to let the owner report the whole spend once. Reporting failures
        are swallowed and never affect automation.
        """
        if getattr(self, '_daily_report_suppressed', False):
            return
        try:
            from src.daily_report import record_stamina_spend
            account, server, folder = self._daily_report_context()
            record_stamina_spend(used, type(self).__name__, account=account,
                                 server=server, config_folder=folder,
                                 label=label, reward=reward)
        except Exception:
            pass

    def report_reward(self, key):
        """Record a claimed daily / weekly reward (best effort, read-only)."""
        if getattr(self, '_daily_report_suppressed', False):
            return
        try:
            from src.daily_report import record_reward
            account, server, folder = self._daily_report_context()
            record_reward(key, account=account, server=server, config_folder=folder)
        except Exception:
            pass

    def use_stamina(self, once=60, must_use=0, force_single=False):
        """选择单倍/双倍领取；force_single 用于只剩最后一次时避免次数超额。

        按次数的副本（如模拟领域 3 次）若最后一次仍双倍领取，会一次记 2 次
        导致实际跑出 4 次；调用方按剩余次数传 force_single 强制单倍收尾。
        默认 False 保持原行为，不影响日常体力模式与不限次数场景。
        """
        self.sleep(1)
        current, back_up, total = self._read_stamina_reliable()
        ocr_ok = current >= 0
        if not ocr_ok:
            current, back_up, total = 0, 0, 0
        if not force_single and current >= once * 2:
            used = once * 2
            use_double = True
            logger.info(f"当前体力大于等于双倍, {current} >= {once * 2}")
        elif not force_single and must_use > once and total >= once * 2:
            used = once * 2
            use_double = True
            logger.info(f"当前加备用大于日常剩余所需, 使用双倍, {must_use} >= {once} and {total} >= {once * 2}")
        else:
            used = once
            use_double = False
            logger.info(f"使用单倍体力")
        if use_double:
            btn = self.click_dialog_right_button()
        else:
            btn = self.click_dialog_left_button()
        if must_use == 0:
            dialog_max = (
                self._effective_backup_budget(back_up)
                if back_up and back_up > 0
                else self._configured_backup_crystal_cap()
            )
        else:
            dialog_max = None
        exchanged = self._confirm_backup_crystal_dialog(btn, max_amount=dialog_max)
        if ocr_ok and current < used and not exchanged:
            logger.warning(f'Backup crystal exchange refused/cancelled (current={current} < used={used}); skipping stamina accounting.')
            self._last_stamina_remaining = current
            return False, 0

        # 非日常/不限次数模式只看当前自然体力，不算备用结晶（便于外层触发小缺口等待恢复）；
        # 日常任务（must_use > 0）允许消耗备用结晶完成剩余额度。
        remaining = current - used
        remaining_total = total - used
        is_daily = must_use > 0  # must_use=0 表示次数不限/非日常，并非额度已用完
        must_use -= used
        if is_daily and must_use <= 0:
            can_continue = False
            logger.info(f"current stamina: {remaining} must_use completed, stop")
        elif is_daily and remaining_total >= once:
            can_continue = True
        elif remaining < once:
            logger.info(f"current stamina: {remaining} not enough to continue")
            can_continue = False
        else:
            can_continue = True
        # 每日执行统计：旁路累计真实体力消耗，失败静默降级，绝不影响战斗。
        try:
            from src.daily_report import probe_stamina
            probe_stamina(used)
        except Exception:
            pass
        if ocr_ok:
            if remaining >= 0:
                self._record_profile_stamina(remaining, back_up if back_up >= 0 else None)
            elif back_up >= 0:
                self._record_profile_stamina(0, max(0, back_up + remaining))
        self._last_stamina_remaining = max(0, remaining) if ocr_ok else None
        return can_continue, used

    @contextmanager
    def hold_movement(self, direction, running=False):
        mouse_attempted = False
        try:
            self.send_key_down(direction)
            if running:
                self.sleep(0.1)
                mouse_attempted = True
                self.mouse_down(key='right')
            yield
        finally:
            # Release even when a backend raises after partially pressing an input.
            try:
                self.send_key_up(direction)
            finally:
                if mouse_attempted:
                    self.mouse_up(key='right')

    def send_key_and_wait_f(self, direction, raise_if_not_found, time_out, running=False, target_text=None,
                            check_combat=False):
        if time_out <= 0:
            return
        with self.hold_movement(direction, running):
            f_found = self.wait_until(
                lambda: self.find_f_with_text(target_text=target_text) or (check_combat and self.in_combat()),
                time_out=time_out,
                raise_if_not_found=False)
        if not f_found:
            if raise_if_not_found:
                raise CannotFindException(self.tr('cant find the f to enter'))
            else:
                logger.warning(f"can't find the f to enter")
                return False
        return f_found

    def run_until(self, condiction, direction, time_out, raise_if_not_found=False, running=False, target=False,
                  post_walk=0):
        if time_out <= 0:
            return
        with self.hold_movement(direction, running):
            start = time.time()
            result = None
            while time.time() - start < time_out:
                if result := condiction():
                    break
                if target:
                    self.middle_click(interval=0.5)
                self.sleep(0.02)
            if result and post_walk:
                self.sleep(post_walk)

        if raise_if_not_found and not result:
            raise Exception(self.tr('wait condition failed while walking'))
        return result

    def is_moving(self):
        return False

    def handle_claim_button(self):
        while self.wait_until(self.has_claim, raise_if_not_found=False, time_out=1.5):
            self.sleep(0.5)
            self.send_key('esc')
            self.sleep(0.5)
            logger.info(f"handle_claim_button found a claim reward")
            return True

    def has_claim_stamina(self):
        return not self.in_team()[0] and self.find_one('claim_stamina_sign')

    def has_claim(self):
        return not self.in_team()[0] and self.find_one('claim_cancel_button_hcenter_vcenter', horizontal_variance=0.05,
                                                       vertical_variance=0.1, threshold=0.8)

    def test_absorb(self):
        # self.set_image('tests/images/absorb.png')
        image = cv2.imread('tests/images/absorb.png')
        result = self.executor.ocr_lib(image, use_det=True, use_cls=False, use_rec=True)
        self.logger.info(f'ocr_result {result}')

    def find_echos(self, threshold=0.3):
        """
        Main function to load ONNX model, perform inference, draw bounding boxes, and display the output image.

        Args:
            onnx_model (str): Path to the ONNX model.
            input_image (ndarray): Path to the input image.

        Returns:
            list: List of dictionaries containing detection information such as class_id, class_name, confidence, etc.
        """
        # Load the ONNX model
        ret = og.my_app.yolo_detect(self.frame, threshold=threshold, label=0)

        for box in ret:
            box.y += box.height * 1 / 3
            box.height = 1
        self.draw_boxes("echo", ret)
        return ret

    def yolo_find_all(self, threshold=0.3):
        """
        Main function to load ONNX model, perform inference, draw bounding boxes, and display the output image.

        Args:
            onnx_model (str): Path to the ONNX model.
            input_image (ndarray): Path to the input image.

        Returns:
            list: List of dictionaries containing detection information such as class_id, class_name, confidence, etc.
        """
        # Load the ONNX model
        boxes = og.my_app.yolo_detect(self.frame, threshold=threshold, label=-1)
        ret = sorted(boxes, key=lambda detection: detection.confidence, reverse=True)
        return ret

    def pick_echo(self):
        if self.find_f_with_text(target_text=self.absorb_echo_text()):
            self.send_key('f')
            if not self.handle_claim_button():
                self.log_debug('found a echo picked')
                return True

    def pick_f(self, handle_claim=True):
        if self.find_one('pick_up_f_hcenter_vcenter', box=self.f_search_box, threshold=0.8):
            self.send_key('f', after_sleep=1)
            if not handle_claim:
                return True
            if not self.handle_claim_button():
                self.log_debug('found a echo picked')
                return True

    def is_pick_f(self):
        f = self.find_one('pick_up_f_hcenter_vcenter', box=self.f_search_box,
                          threshold=0.8)
        if not f:
            return False
        dialog_search = f.copy(x_offset=f.width * 3, width_offset=f.width * 1.8, height_offset=f.height * 2,
                               y_offset=-f.height,
                               name='search_dialog')
        dialog_3_dots = self.find_feature('dialog_3_dots', box=dialog_search,
                                          threshold=0.6)
        return bool(dialog_3_dots)

    def _can_probe_attr(self, attr):
        return getattr(self, 'executor', None) is not None or attr in getattr(self, '__dict__', {})

    def find_challenge_failed_exit(self):
        """Return the ``退出副本`` button Box if the ``挑战失败`` screen is showing."""
        if not self._can_probe_attr('ocr'):
            return None
        exits = self.ocr(0.20, 0.78, 0.52, 0.90, match=_EXIT_DOMAIN_BTN_RE, name='challenge_failed_exit') or []
        if not exits:
            return None
        headers = self.ocr(0.28, 0.22, 0.72, 0.45, match=_CHALLENGE_FAILED_RE, name='challenge_failed_title') or []
        if not headers:
            return None
        return exits[0]

    def exit_challenge_failed_screen(self):
        """Dismiss the domain ``挑战失败`` result screen by clicking ``退出副本``."""
        exit_btn = self.find_challenge_failed_exit()
        if not exit_btn:
            return False
        self.log_warning(self.tr('Challenge failed screen detected, clicking exit domain'))
        self.click(exit_btn, after_sleep=2)
        if self._can_probe_attr('find_one'):
            confirm = self.find_one(
                ['confirm_btn_hcenter_vcenter', 'confirm_btn_highlight_hcenter_vcenter'],
                threshold=0.7,
            )
            if confirm:
                self.click(confirm, after_sleep=2)
        return True

    def _save_error_screenshot(self, name):
        shot = getattr(self, 'screenshot', None)
        if not callable(shot):
            return
        try:
            shot(name)
        except Exception as err:
            logger.debug(f'error screenshot {name} failed: {err}')

    def walk_to_treasure(self, send_f=True, raise_if_not_found=True):
        self.log_info(self.tr('start walk_to_treasure'))
        if self.find_challenge_failed_exit():
            raise RuntimeError('challenge failed screen detected')
        check_combat = bool(getattr(self, '_abort_walk_in_combat', False)) and self._can_probe_attr('in_combat')
        start_monotonic = time.monotonic()
        last_check = [start_monotonic]

        last_abort_reason = ['']

        def _aborted():
            now = time.monotonic()
            if check_combat and (now - start_monotonic) >= 2.0 and self.in_combat():
                last_abort_reason[0] = 'combat resumed while waiting for treasure'
                return True
            if now - last_check[0] < 2.5:
                return False
            last_check[0] = now
            if self.find_challenge_failed_exit():
                last_abort_reason[0] = 'challenge failed screen detected'
                return True
            return False

        def _raise_abort():
            if last_abort_reason[0]:
                raise RuntimeError(last_abort_reason[0])
            if check_combat and self.in_combat():
                raise RuntimeError('combat resumed while waiting for treasure')
            if self.find_challenge_failed_exit():
                raise RuntimeError('challenge failed screen detected')

        def _ensure_treasure_visible(end_cond):
            if self.find_treasure_icon() or end_cond():
                return True
            can_send = (
                'send_key' in getattr(self, '__dict__', {})
                or getattr(getattr(self, '_executor', None), 'interaction', None) is not None
            )
            if not can_send or not callable(getattr(self, 'send_key', None)):
                return False
            aborted = False

            def _visible_or_aborted():
                nonlocal aborted
                if _aborted():
                    aborted = True
                    return True
                return bool(end_cond() or self.find_treasure_icon())

            if callable(getattr(self, 'wait_until', None)) and (
                'wait_until' in getattr(self, '__dict__', {})
                or getattr(getattr(self, '_executor', None), 'wait_condition', None) is not None
            ):
                self.wait_until(_visible_or_aborted, time_out=3.0, raise_if_not_found=False)
                if aborted:
                    _raise_abort()
                if end_cond() or self.find_treasure_icon():
                    return True

            can_next_frame = (
                callable(getattr(self, 'next_frame', None))
                and (
                    'next_frame' in getattr(self, '__dict__', {})
                    or getattr(self, '_executor', None) is not None
                )
            )
            for key, down_time in (('s', 0.30), ('a', 0.30), ('d', 0.35), ('w', 0.35)):
                self.send_key(key, down_time=down_time, after_sleep=0.35)
                if can_next_frame:
                    self.next_frame()
                if _aborted():
                    _raise_abort()
                if end_cond() or self.find_treasure_icon():
                    return True
            return False

        def _log_treasure_timeout_probe():
            self._save_error_screenshot('walk_to_treasure_timeout')
            try:
                wide_box = self.box_of_screen(0.01, 0.06, 0.99, 0.92, hcenter=True, vcenter=True)
                probe = self.find_one('treasure_icon', box=wide_box, threshold=0.40)
                if probe:
                    cx, cy = probe.center()
                    conf = float(getattr(probe, 'confidence', 0.0))
                    self.log_warning(f'treasure_icon timeout probe: best={conf:.3f} at ({int(cx)}, {int(cy)})')
                else:
                    self.log_warning('treasure_icon timeout probe: none >= 0.40')
            except Exception as probe_err:
                logger.debug(f'treasure_icon timeout probe failed: {probe_err}')

        def _walk_with_reason(end_cond, timeout):
            try:
                return self.walk_to_box(self.find_treasure_icon, time_out=timeout,
                                        end_condition=end_cond, abort_condition=_aborted)
            except WaitFailedException as e:
                if check_combat and self.in_combat():
                    raise RuntimeError('combat resumed while waiting for treasure') from e
                if self.find_challenge_failed_exit():
                    raise RuntimeError('challenge failed screen detected') from e
                _log_treasure_timeout_probe()
                raise RuntimeError('walk to treasure timed out waiting for treasure icon') from e

        _ensure_treasure_visible(self.find_f_with_claim_text)
        if not _walk_with_reason(self.find_f_with_claim_text, 15):
            if not _walk_with_reason(self.find_f_with_text, 15):
                self._save_error_screenshot('walk_to_treasure_failed')
                raise Exception(self.tr('can not walk to treasure!'))
        if send_f:
            self.walk_until_f(time_out=2, backward_time=0, raise_if_not_found=raise_if_not_found)
        self.sleep(1)

    def yolo_find_echo(self, use_color=False, turn=True, update_function=None, time_out=8, threshold=0.5):
        max_echo_count = 0
        if self.pick_echo():
            self.sleep(0.5)
            return True, True
        front_box = self.box_of_screen(0.35, 0.35, 0.65, 0.53, hcenter=True)
        color_threshold = 0.02
        for i in range(4):
            if turn:
                self.center_camera()
            echos = self.find_echos(threshold=threshold)
            max_echo_count = max(max_echo_count, len(echos))
            self.log_debug(f'max_echo_count {max_echo_count}')
            if echos:
                self.log_info(self.tr('yolo found echo {echos}').format(echos=echos))
                # return self.walk_to_box(self.find_echos, time_out=15, end_condition=self.pick_echo), max_echo_count > 1
                return self.walk_to_yolo_echo(update_function=update_function, time_out=time_out), max_echo_count > 1
            if use_color:
                color_percent = self.calculate_color_percentage(echo_color, front_box)
                self.log_debug(f'pick_echo color_percent:{color_percent}')
                if color_percent > color_threshold:
                    # if self.debug:
                    #     self.screenshot('echo_color_picked')
                    self.log_debug(f'found color_percent {color_percent} > {color_threshold}, walk now')
                    # return self.walk_to_box(self.find_echos, time_out=15, end_condition=self.pick_echo), max_echo_count > 1
                    return self.walk_to_yolo_echo(update_function=update_function), max_echo_count > 1
            if not turn and i == 0:
                return False, max_echo_count > 1
            self.send_key('a', down_time=0.05)
            self.sleep(0.5)

        self.center_camera()
        return False, max_echo_count > 1

    def center_camera(self):
        # Cloud game: clicking middle at (0.5, 0.5) first moves the CDP mouse to
        # the centre; a pointer-locked cloud game reads that move as a camera
        # turn, causing jumpy camera / wrong sensitivity. Use an in-place middle
        # click (no move) when the setting is on.
        if self.is_browser():
            from src import cloud_input
            if cloud_input.middle_click_in_place(self, down_time=0.2):
                self.sleep(1)
                return
        self.click(0.5, 0.5, down_time=0.2, key='middle')
        self.sleep(1)

    def turn_direction(self, direction):
        if direction != 'w':
            self.send_key(direction, down_time=0.05, after_sleep=0.5)
        self.center_camera()

    def walk_find_echo(self, backward_time=1, time_out=3):
        if self.walk_until_f(time_out=time_out, backward_time=backward_time, target_text=self.absorb_echo_text(),
                             raise_if_not_found=False, check_combat=True):  # find and pick echo
            if getattr(self, '_in_combat', False):
                return False
            logger.debug(f'farm echo found echo move forward walk_until_f to find echo')
            return self.pick_f()

    def incr_drop(self, dropped):
        if dropped:
            self.info['Echo Count'] = self.info.get('Echo Count', 0) + 1
            self.info['Echo per Hour'] = round(
                self.info.get('Echo Count', 0) / max(time.time() - self.start_time, 1) * 3600)

    def should_check_monthly_card(self):
        if self.next_monthly_card_start > 0:
            if 0 < time.time() - self.next_monthly_card_start < 120:
                return True
        return False

    def _run_delegated_sleep_check(self):
        stack = getattr(self, '_sleep_check_stack', None)
        if not stack or getattr(self, '_delegating_sleep_check', False):
            return False
        target = stack[-1]
        if target is None or target is self:
            return False
        if getattr(target, 'in_sleep_check', False):
            return True
        self._delegating_sleep_check = True
        try:
            target.sleep_check()
        finally:
            self._delegating_sleep_check = False
        return True

    def sleep_check(self):
        self._run_delegated_sleep_check()

    def run_task_by_class(self, cls):
        task = self.get_task_by_class(cls)
        with delegate_sleep_check(self, task):
            return super().run_task_by_class(cls)

    def _active_flow_step(self):
        """Return the currently running flow/routine step dict, if any."""
        if isinstance(self, TriggerTask):
            return None
        current_task = getattr(getattr(self, 'executor', None), 'current_task', None)
        for candidate in (self, current_task):
            if candidate is None:
                continue
            steps = (getattr(candidate, 'info', None) or {}).get('步骤状态')
            if not isinstance(steps, (list, tuple)):
                continue
            for step in steps:
                if isinstance(step, dict) and step.get('status') == 'running':
                    return step
        return None

    def set_flow_detail(self, detail=None, substep=None):
        """Update live detail/substep text on the active monitor flow step."""
        step = self._active_flow_step()
        if step is None:
            return
        if substep is not None:
            step['substep'] = ' '.join(str(substep).split())[:120]
        if detail is not None:
            step['detail'] = ' '.join(str(detail).split())[:120]

    def log_info(self, message, notify=False, images=None, screenshot=False):
        result = super().log_info(message, notify=notify, images=images, screenshot=screenshot)
        try:
            if message is not None:
                text = ' '.join(str(message).split())
                if text and not text.startswith(('flow diagnostic', 'runtime diagnostic', '执行步骤：{')):
                    self.set_flow_detail(text)
        except Exception:
            pass
        return result

    def sleep(self, timeout):
        return super().sleep(timeout - self.check_for_monthly_card())

    def sleep_unattended(self, seconds):
        """不受游戏窗口前台/截图状态阻塞的可中断墙钟等待。

        客户端已关闭、正在重启/修复或尚未启动时（尤其是 Pynput/PyDirect 模式），
        ``TaskExecutor.sleep()`` 会因 ``should_capture() == False`` 永久挂起；
        本方法按墙钟计时，同时响应 ``exit_event`` 与 ``task.enabled`` 取消。
        """
        from Mon.task.exceptions import FinishedException, TaskDisabledException
        deadline = time.monotonic() + max(0.0, float(seconds or 0.0))
        executor = getattr(self, 'executor', None)
        while True:
            if executor is not None:
                exit_event = getattr(executor, 'exit_event', None)
                if exit_event is not None and exit_event.is_set() is True:
                    raise FinishedException()
            if getattr(self, 'running', False) is True and getattr(self, 'enabled', True) is False:
                raise TaskDisabledException()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.25, remaining))

    def wait_in_team_and_world(self, time_out=10, raise_if_not_found=True, esc=False):
        last_popup_check = [time.monotonic()]

        def _post_action():
            now = time.monotonic()
            if now - last_popup_check[0] >= 3.0:
                last_popup_check[0] = now
                if self.dismiss_companion_milestone_popup():
                    return
            if esc:
                self.back(after_sleep=2)

        success = self.wait_until(
            self.in_team_and_world,
            time_out=time_out,
            raise_if_not_found=raise_if_not_found,
            post_action=_post_action,
        )
        if success:
            self.sleep(0.5)
        return success

    def _click_exit_confirm_button(self, confirm):
        if getattr(confirm, 'name', None) == 'gray_confirm_exit_button':
            self.click(confirm, relative_x=-1, after_sleep=2)
        else:
            self.click(confirm, after_sleep=2)

    def esc_world_confirm(self, send_esc=True):
        if send_esc:
            self.send_key('esc', after_sleep=1)
        # 兼容常规确认按钮与副本退出界面的 gray_confirm_exit_button（后者需要 relative_x=-1）。
        confirm_features = [
            Labels.confirm_btn_hcenter_vcenter,
            Labels.confirm_btn_highlight_hcenter_vcenter,
            'gray_confirm_exit_button',
        ]
        confirm = self.wait_feature(confirm_features, threshold=0.7, time_out=3, raise_if_not_found=False)
        if confirm:
            self._click_exit_confirm_button(confirm)
        else:
            self.click_dialog_right_button()
        if self.wait_in_team_and_world(time_out=25, raise_if_not_found=False):
            return
        if hasattr(self, 'exit_challenge_failed_screen') and self.exit_challenge_failed_screen():
            self.wait_in_team_and_world(time_out=60)
            return
        if retry_confirm := self.find_one(confirm_features, threshold=0.7):
            self._click_exit_confirm_button(retry_confirm)
        elif self.find_one('revive_confirm_hcenter_vcenter', threshold=0.8) and hasattr(self, 'close_revive_popup'):
            self.close_revive_popup()
            if self.in_realm():
                self.send_key('esc', after_sleep=1)
                if confirm_again := self.wait_feature(confirm_features, threshold=0.7, time_out=3, raise_if_not_found=False):
                    self._click_exit_confirm_button(confirm_again)
        self.wait_in_team_and_world(time_out=60)

    def click_dialog_right_button(self):
        confirm = self.find_one([
            Labels.confirm_btn_hcenter_vcenter,
            Labels.confirm_btn_highlight_hcenter_vcenter,
        ])
        if not confirm:
            raise CannotFindException(self.tr("can't find dialog right button"))
        self.click(confirm, after_sleep=2)
        return confirm

    def esc_cancel(self, send_esc=True):
        if send_esc:
            self.send_key('esc', after_sleep=1)
        self.click_dialog_left_button()
        self.wait_in_team_and_world(time_out=120)

    def click_dialog_left_button(self) -> Box:
        cancel = self.find_one([
            Labels.cancel_button_hcenter_vcenter,
            Labels.cancel_button_highlight_hcenter_vcenter,
        ])
        if not cancel:
            raise CannotFindException(self.tr("can't find dialog left button"))
        self.click(cancel, after_sleep=2)
        return cancel

    def ensure_main(self, esc=True, time_out=30):
        self.info_set('current task', f'wait main esc={esc}')
        self.login_screen_visible = False
        if not self.logged_in:
            time_out = 600
        if not self.wait_until(lambda: self.is_main(esc=esc), time_out=time_out, raise_if_not_found=False):
            if not self.logged_in and self.login_screen_visible:
                # 确实卡在登录页: 单账号定时任务触发退出；多账号编排器不提前杀应用，
                # 交由外层跳过当前账号后继续执行后续账号。
                try:
                    active_task = self.executor.current_task
                    is_batch = type(active_task).__name__ in (
                        'CustomFlowTask', 'MultiAccountDailyTask', 'MultiAccountConfigTask',
                    )
                    if active_task is not None and not is_batch and getattr(active_task, 'exit_after_task', False):
                        from Mon.core.events import communicate
                        # 先让执行器记录失败与截图, 再退出。
                        self.executor.submit(communicate.quit.emit, name='quit after login timeout')
                except Exception:
                    pass
                raise CannotFindException(self.tr('Timed out on the game login screen.'))
            raise Exception(self.tr('Please start in game world and in team!'))
        self.sleep(0.5)
        self.info_set('current task', f'in main esc={esc}')

    def is_main(self, esc=True):
        if self.in_team_and_world():
            self.logged_in = True
            if self.in_realm():
                self.esc_world_confirm()
            return True
        if self.wait_login() or self.login_screen_visible:
            return False
        if self.handle_monthly_card():
            return False
        if self.dismiss_companion_milestone_popup():
            return False
        if self.handle_cloud_disconnect():
            return self.in_team_and_world()
        if self._handle_disconnect_popup():
            return False
        # 战斗外（跑图/过场/延迟伤害）弹出复活确认框时优先走复活恢复，避免盲按 ESC 卡死。
        if self.find_one('revive_confirm_hcenter_vcenter', threshold=0.8):
            from src.task.AutoCombatTask import AutoCombatTask
            if not isinstance(self, AutoCombatTask) and hasattr(self, 'revive_action'):
                self.log_info(self.tr('Revive popup detected outside combat; running revive recovery'))
                if self.revive_action():
                    return self.in_team_and_world()
            elif hasattr(self, 'close_revive_popup'):
                self.close_revive_popup()
            return False
        if hasattr(self, 'exit_challenge_failed_screen') and self.exit_challenge_failed_screen():
            return self.in_team_and_world()
        if self._exit_garden_pause_screen():
            return False
        if esc:
            self.log_debug('main esc')
            self.back(after_sleep=2)
            return False

    def _exit_garden_pause_screen(self):
        """梦幻游园内按 ESC 会弹出暂停页并反复开关；检测到暂停页时点击「结算并离开」，结算页时点击返回。"""
        if self.find_one('garden_unpause'):
            self.log_info(self.tr('Garden pause screen detected; clicking Settle and Leave'))
            self.click(*self._GARDEN_SETTLE_LEAVE_POS, after_sleep=1.5)
            if confirm := (
                self.find_one('confirm_btn_highlight_hcenter_vcenter', threshold=0.8)
                or self.find_one('confirm_btn_hcenter_vcenter', threshold=0.8)
            ):
                self.click(confirm, after_sleep=2)
            else:
                self.sleep(0.5)
            return True
        if garden_back := self.find_one('a_garden_back'):
            self.log_info(self.tr('Garden back button detected; exiting garden'))
            self.click(garden_back, after_sleep=1.5)
            return True
        return False

    def _close_companion_page(self):
        headers = self.ocr(0.02, 0.04, 0.22, 0.14, match=_COMPANION_HEADER_RE, name='companion_header') or []
        if not headers:
            return False
        self.log_info(self.tr('Companion milestone page detected; closing'))
        self.back(after_sleep=1.5)
        still_open = self.ocr(0.02, 0.04, 0.22, 0.14, match=_COMPANION_HEADER_RE, name='companion_header') or []
        if still_open:
            self.click_relative(0.945, 0.095, after_sleep=1.5)
        return True

    def dismiss_companion_milestone_popup(self):
        """关闭「长迹伴行」里程碑弹窗（领取伴行赠礼 -> 长迹伴行页面 -> 返回大世界）。"""
        ex = getattr(self, '_executor', None)
        if not ((ex is not None and hasattr(ex, 'frame')) or 'ocr' in getattr(self, '__dict__', {})):
            return False
        gift_btns = self.ocr(0.34, 0.74, 0.66, 0.89, match=_COMPANION_GIFT_BTN_RE, name='companion_gift_btn') or []
        if gift_btns:
            self.log_info(self.tr('Companion milestone popup detected; opening and dismissing'))
            self.click(gift_btns[0], after_sleep=1.5)
            for _ in range(3):
                if self._close_companion_page():
                    break
                self.sleep(0.5)
            return True
        return self._close_companion_page()

    def find_cloud_disconnect(self):
        """云游戏断线弹窗: 返回「退出游戏」按钮框, 否则 None。"""
        if not _cloud_mode(self):
            return None
        texts = self.ocr(box=self.box_of_screen(0.2, 0.25, 0.8, 0.75, hcenter=True, vcenter=True),
                         name='cloud_disconnect', log=self.debug)
        if not self.find_boxes(texts, match=CLOUD_DISCONNECT_TEXTS):
            return None
        return self.find_boxes(texts, match=CLOUD_EXIT_GAME_TEXTS) or None

    def check_cloud_status(self, texts=None):
        """Inspect cloud game screen for playtime exhaustion, web auth expiry, or queue state.

        Returns ``'queue'`` when waiting in line, or ``None`` otherwise.
        Raises ``CloudTimeExhaustedException`` / ``CloudAuthRequiredException`` on fatal states.
        """
        if not _cloud_mode(self):
            return None
        self._last_cloud_ocr_empty = False
        if texts is None:
            texts = self.ocr(log=self.debug)
        if not texts:
            self._last_cloud_ocr_empty = True
            return None
        if hasattr(self, 'handle_account_banned'):
            self.handle_account_banned(texts)
        # 先处理「排队模式偏好」弹窗（正文含「当前排队」，必须早于 CLOUD_QUEUE_RE 判定）
        if self.find_boxes(texts, match=CLOUD_QUEUE_PREF_TITLE_RE):
            target = (
                self.find_boxes(texts, match=CLOUD_QUEUE_PREF_OPTION_RE)
                or self.find_boxes(texts, match=CLOUD_QUEUE_PREF_FALLBACK_RE)
            )
            if target:
                self.log_info(self.tr('云鸣潮：自动选择排队模式偏好（排队速度优先）'))
                self.click(target[0], after_sleep=1.5)
                self.login_screen_visible = True
                return 'popup'
        # 自动领取首次登录弹出的「免费时长」弹窗（排除时长耗尽提示）
        if (self.find_boxes(texts, match=CLOUD_FREE_TIME_TITLE_RE)
                and not self.find_boxes(texts, match=CLOUD_TIME_EXHAUSTED_RE)):
            btn = (
                self.find_boxes(texts, match=CLOUD_FREE_TIME_CLAIM_BTN_RE)
                or self.find_boxes(texts, match=CLOUD_FREE_TIME_CLOSE_BTN_RE)
            )
            if btn:
                self.log_info(self.tr('云鸣潮：自动点击领取免费时长弹窗'))
                self.click(btn[0], after_sleep=1.5)
                self.login_screen_visible = True
                return 'popup'
        if self.find_boxes(texts, match=CLOUD_TIME_EXHAUSTED_RE):
            acct = getattr(self, '_flow_account_key', None)
            if acct:
                try:
                    from src.cloud_compat import update_cloud_remaining_time
                    cfg_folder = getattr(getattr(self, 'executor', None), 'config_folder', None)
                    update_cloud_remaining_time(acct, config_folder=cfg_folder, remaining_minutes=0, source='ocr')
                except Exception:
                    pass
            msg = self.tr('Cloud game playtime exhausted; please recharge or wait for daily reset.')
            self.log_error(msg, notify=True)
            raise CloudTimeExhaustedException(msg)
        acct = getattr(self, '_flow_account_key', None)
        if acct:
            try:
                from src.cloud_compat import parse_cloud_remaining_time, update_cloud_remaining_time
                joined = '\n'.join(str(getattr(b, 'name', '') or '') for b in texts)
                parsed = parse_cloud_remaining_time(joined)
                if parsed is not None:
                    cfg_folder = getattr(getattr(self, 'executor', None), 'config_folder', None)
                    update_cloud_remaining_time(
                        acct, config_folder=cfg_folder,
                        remaining_minutes=parsed['remaining_minutes'],
                        remaining_text=parsed['remaining_text'],
                        source='ocr',
                    )
            except Exception:
                pass
        if self.find_boxes(texts, match=CLOUD_WEB_AUTH_RE):
            msg = self.tr('Cloud game web session expired; please sign in manually in the browser profile.')
            self.log_warning(msg, notify=True)
            raise CloudAuthRequiredException(msg)
        if self.find_boxes(texts, match=CLOUD_QUEUE_RE):
            self.set_flow_detail('云鸣潮排队中，等待进入游戏...')
            self.login_screen_visible = True
            return 'queue'
        return None

    def _cloud_keepalive_nudge(self):
        """Subtle safe-area mouse move in cloud mode to reduce 1020 AFK disconnects."""
        if not _cloud_mode(self):
            return
        try:
            toggle = bool(getattr(self, '_cloud_keepalive_toggle', False))
            self._cloud_keepalive_toggle = not toggle
            target_x = 0.03 if toggle else 0.02
            if hasattr(self, 'move_relative'):
                self.move_relative(target_x, 0.50)
        except Exception:
            pass

    def handle_cloud_disconnect(self):
        """云游戏断线(如长时间无操作的 1020/4012 错误)后退出到首页, 再点进入游戏重新登录。"""
        exit_game = self.find_cloud_disconnect()
        if not exit_game:
            return False
        self.log_info(self.tr('Cloud game disconnected, re-entering the game'), notify=True)
        self.click(exit_game[0], after_sleep=3)
        self.logged_in = False
        self.wait_until(self.wait_login, time_out=CLOUD_RELOGIN_TIMEOUT, raise_if_not_found=True, settle_time=1)
        return True

    # 游戏启动时的热更新弹窗：「更新完成，游戏即将重启。」（保持 2 个正则项兼容测试）
    _GAME_UPDATE_RESTART_TEXT = [
        re.compile(r'游戏即将重启|请重新启动游戏|game will restart|restart the game', re.IGNORECASE),
        re.compile(r'遊戲即將重啟|請重新啟動遊戲'),
    ]
    # 资源下载完成弹窗：「资源下载已完成，可进入游戏」（点击确认直接继续，不会重启客户端）
    _RESOURCE_DOWNLOAD_COMPLETE_TEXT = [
        re.compile(r'资源下载已完成|下载已完成.*进入游戏|resource\s*download\s*complete', re.IGNORECASE),
        re.compile(r'資源下載已完成|下載已完成.*進入遊戲'),
    ]
    _DOWNLOAD_HINT_RE = re.compile(r'下载完成|下載完成')

    def _game_client_process_names(self):
        """PC 客户端游戏本体进程名（排除常驻后台的启动器，避免干扰退出/重启判定）。"""
        device_manager = getattr(og, 'device_manager', None)
        device = device_manager.get_preferred_device() if device_manager else None
        if not device or device.get('device') != 'windows':
            return set()

        launcher_names = {'wuthering waves.exe', 'launcher.exe'}
        names = set()
        exe_values = device.get('exe') or []
        if isinstance(exe_values, str):
            exe_values = [exe_values]
        for exe in exe_values:
            if exe:
                base = os.path.basename(str(exe)).lower()
                if base not in launcher_names:
                    names.add(base)
        config = getattr(device_manager, 'config', {}) or {}
        full_path = device.get('full_path') or config.get('pc_full_path')
        if full_path:
            base = os.path.basename(str(full_path)).lower()
            if base not in launcher_names:
                names.add(base)
        return names

    def _game_client_process_running(self):
        names = self._game_client_process_names()
        if not names:
            return False
        try:
            import psutil
        except ImportError:
            return False
        try:
            for process in psutil.process_iter(['name']):
                try:
                    name = (process.info.get('name') or '').lower()
                except Exception:
                    continue
                if name in names:
                    return True
        except Exception as error:
            logger.debug(f'game process check failed: {error}')
        return False

    def _game_window_connected(self):
        device_manager = getattr(og, 'device_manager', None)
        if not device_manager:
            return False
        device = device_manager.get_preferred_device()
        capture_method = getattr(device_manager, 'capture_method', None)
        if device and device.get('device') == 'browser':
            try:
                return bool(capture_method
                            and callable(getattr(capture_method, 'connected', None))
                            and capture_method.connected())
            except Exception:
                return False
        if device and device.get('device') == 'windows' and device.get('connected'):
            return True
        hwnd_window = getattr(device_manager, 'hwnd_window', None)
        try:
            return bool(hwnd_window and hwnd_window.exists and capture_method
                        and callable(getattr(capture_method, 'connected', None))
                        and capture_method.connected())
        except Exception:
            return False

    def _wait_game_restart_after_update(self,
                                        time_out=GAME_UPDATE_RESTART_TIMEOUT,
                                        poll_interval=GAME_UPDATE_RESTART_POLL_INTERVAL):
        """等待更新弹窗触发的自动重启，返回 True 表示不应再手动启动游戏。"""
        from src.bootstrap import suppress_auto_exit
        device_manager = getattr(og, 'device_manager', None)
        device = device_manager.get_preferred_device() if device_manager else None
        if not device or device.get('device') != 'windows':
            return False

        sleep_fn = getattr(self, 'sleep_unattended', self.sleep)
        initial_hwnd = device.get('real_hwnd')
        saw_disconnect = False
        deadline = time.monotonic() + time_out
        with suppress_auto_exit():
            while time.monotonic() < deadline:
                try:
                    device_manager.do_refresh(True)
                except Exception as error:
                    logger.debug(f'refresh during game update restart failed: {error}')
                if not self._game_window_connected():
                    saw_disconnect = True
                else:
                    current = device_manager.get_preferred_device() or {}
                    restarted = (saw_disconnect
                                 or bool(initial_hwnd and current.get('real_hwnd') != initial_hwnd))
                    if restarted:
                        self._update_restart_pending = False
                        self.log_info(self.tr('Game restarted after update; skipping duplicate launch'))
                        return True
                sleep_fn(poll_interval)

        # 窗口还没回来但游戏进程仍在，也是自动重启还没结束；此时再启动只会
        # 多出一份进程。交给调用方继续等登录界面，而不是兜底 launch。
        if self._game_client_process_running():
            self.log_warning(self.tr('Game process is still restarting; skipping duplicate launch'))
            return True
        self.log_warning(self.tr('Game did not restart after update; launching it manually'))
        return False

    def handle_game_update_restart(self, texts=None):
        """处理启动阶段「更新完成，游戏即将重启」弹窗。

        返回 True 表示当前确实处于该弹窗（调用方应返回 False 继续等登录）。
        `_update_restart_pending` 防止弹窗在关闭前持续可见时被反复点击/反复
        start_device；若超过 20 秒弹窗仍未关闭（首击落空或连续二次热更新），
        则允许重新点击确认。进入游戏世界后（wait_login）或检测到新窗口后会清除该标记。
        """
        texts = texts if texts is not None else self.ocr(log=self.debug)
        if not self.find_boxes(texts, match=self._GAME_UPDATE_RESTART_TEXT):
            return False
        if getattr(self, '_update_restart_pending', False):
            clicked_at = getattr(self, '_update_restart_clicked_at', 0.0)
            if clicked_at and (time.monotonic() - clicked_at) < 20.0:
                return True
        self._update_restart_pending = True
        self._update_restart_clicked_at = time.monotonic()
        self._update_restart_observed = True
        self.log_info(self.tr('Game update completed; the game will restart'), notify=True)
        confirm = self.find_boxes(texts, match=["确认", "確認", "Confirm"])
        if confirm:
            self.click(confirm, after_sleep=0)
        else:
            # OCR may miss the button while the dialog is still rendering;
            # fall back to its center instead of clicking an empty list.
            self.click(0.62, 0.62, after_sleep=0)
        sleep_fn = getattr(self, 'sleep_unattended', None) or getattr(self, 'sleep', None)
        if callable(sleep_fn):
            sleep_fn(2)
        # 确认按钮会让游戏/启动器自行重启。先等窗口回来；只有确认没有游戏
        # 进程时才手动 start_device()，避免更新重启与手动启动叠成两份进程。
        if not self._wait_game_restart_after_update():
            try:
                result = self.start_device()
                self.log_info(self.tr('start_device end {result}').format(result=result))
            except Exception as error:
                self.log_warning(self.tr('start_device after update failed: {error}').format(error=error))
        return True

    def handle_resource_download_complete(self, texts=None):
        """处理登录阶段的「资源下载已完成，可进入游戏」弹窗。

        点击「确认」后游戏会直接继续进入登录/大世界，不会重启客户端，
        因此不置 `_update_restart_pending` 或 `_login_restart_detected`。
        """
        texts = texts if texts is not None else self.ocr(log=self.debug)
        if not self.find_boxes(texts, match=self._RESOURCE_DOWNLOAD_COMPLETE_TEXT):
            return False
        self.log_info(self.tr('Resource download completed; clicking confirm to enter the game'))
        box_of_screen = getattr(self, 'box_of_screen', None)
        boundary = (
            box_of_screen(0.25, 0.30, 0.80, 0.78, hcenter=True, vcenter=True)
            if callable(box_of_screen)
            else None
        )
        confirm = self.find_boxes(texts, boundary=boundary, match=["确认", "確認", "Confirm"])
        if confirm:
            self.click(confirm[0], after_sleep=1.5)
        else:
            # OCR 漏识按钮时兜底点击弹窗「确认」按钮中心
            self.click(0.66, 0.65, after_sleep=1.5)
        return True

    def check_update_restart_during_login(self, texts=None):
        """登录/选号阶段检测更新弹窗，返回本次是否正在处理更新。

        与 ``handle_game_update_restart`` 共用 ``_update_restart_pending``：
        只有真正看见更新弹窗才置 ``_login_restart_detected``，让选号逻辑
        作废当前界面。重启后尚未消失的旧弹窗不会造成无限重试。
        更新弹窗也可能被 OCR 漏掉，此时用登录窗口句柄变化识别客户端重启。
        """
        try:
            window = getattr(self, 'hwnd', None)
            current_hwnd = getattr(window, 'hwnd', None) if window is not None else None
        except Exception:
            current_hwnd = None
        previous_hwnd = getattr(self, '_login_window_hwnd', None)
        if current_hwnd and previous_hwnd and current_hwnd != previous_hwnd:
            self._login_restart_detected = True
            _base_diag('update-restart-hwnd-change', level=logging.WARNING,
                       previous_hwnd=previous_hwnd, current_hwnd=current_hwnd)
        if current_hwnd:
            self._login_window_hwnd = current_hwnd
        try:
            if texts is None:
                texts = self.ocr()
            detected = bool(self.handle_game_update_restart(texts))
            if not detected:
                handle_download_done = getattr(self, 'handle_resource_download_complete', None)
                if callable(handle_download_done):
                    handle_download_done(texts)
        except Exception as error:
            _base_diag('update-restart-check-failed', level=logging.WARNING,
                       error='{}: {}'.format(type(error).__name__, error))
            detected = False
        if detected:
            self._login_restart_detected = True
            _base_diag('update-restart-dialog-confirmed', ocr_text_count=len(texts or []))
        return detected

    def _current_game_hwnd(self):
        return getattr(getattr(self, 'hwnd', None), 'hwnd', 0) or 0

    def reset_login_restart_state(self):
        """登录成功进入游戏后重置更新重启追踪，避免下次切号误报句柄变化。"""
        self._login_restart_detected = False
        self._update_restart_observed = False
        try:
            self._login_window_hwnd = self._current_game_hwnd()
        except Exception:
            self._login_window_hwnd = 0

    def _account_after_restart_matches(self, account_key):
        """重启后自动进大世界时，用特征码反查当前账号是否为目标账号。

        只有明确关联且一致才返回 True；读不到特征码/未关联时保守返回 False，
        继续走退回登录页重新选号的流程。
        """
        if not account_key:
            return False
        try:
            from src.task.account.FeatureCodeStore import resolve_account
            from src.task.account.MultiAccountConfigStore import display_account
            current, code = resolve_account(self, self.executor.config_folder)
            matched = bool(current) and current == account_key
            _base_diag('restart-account-check', target=display_account(account_key),
                       current=display_account(current) if current else None,
                       feature_code=code, matched=matched)
            return matched
        except Exception as error:
            from src.task.account.MultiAccountConfigStore import display_account
            _base_diag('restart-account-check-failed', level=logging.WARNING,
                       target=display_account(account_key),
                       error='{}: {}'.format(type(error).__name__, error))
            return False

    def recover_login_after_update(self, account_key=None, time_out=180,
                                   max_progress_extensions=10, max_update_restarts=3):
        """更新重启后重新等待登录界面。

        返回 True 表示重启后用记住账号进了大世界，且特征码确认当前就是目标
        账号 —— 调用方应跳过登录。其余情况返回 False 表示已回到登录页，
        由调用方重新按「有框直接选 / 没框走切换账号」选号。
        """
        from src.task.account.MultiAccountConfigStore import display_account
        masked_account = display_account(account_key) if account_key else None
        self._login_restart_detected = False
        self.logged_in = False
        _base_diag('recovery-start', target=masked_account, time_out=time_out)
        self.log_info(self.tr('Game restarted during login; reselecting the target account'))
        deadline = time.monotonic() + time_out
        progress_extensions = 0
        restarts_used = 0
        saw_loading_progress = False
        last_progress_text = ''
        while True:
            if time.monotonic() >= deadline:
                if saw_loading_progress and progress_extensions < max_progress_extensions:
                    progress_extensions += 1
                    saw_loading_progress = False
                    deadline = time.monotonic() + time_out
                    self.log_info(
                        self.tr(
                            'Game update/patching still in progress ({sample}); extending recovery wait timeout ({used}/{max_ext})'
                        ).format(
                            sample=last_progress_text or 'updating',
                            used=progress_extensions,
                            max_ext=max_progress_extensions,
                        )
                    )
                    continue
                break
            try:
                texts = self.ocr()
            except (TaskDisabledException, FinishedException):
                raise
            except Exception:
                texts = []
            if self.check_update_restart_during_login(texts):
                _base_diag('recovery-update-loop', target=masked_account)
                if restarts_used < max_update_restarts:
                    restarts_used += 1
                    deadline = time.monotonic() + time_out
                    progress_extensions = 0
                    saw_loading_progress = False
                    last_progress_text = ''
                sleep_fn = getattr(self, 'sleep_unattended', None) or getattr(self, 'sleep', None)
                if callable(sleep_fn):
                    sleep_fn(2)
                continue
            handle_disconnect = getattr(self, 'handle_server_disconnect_popup', None)
            if callable(handle_disconnect) and handle_disconnect(texts, raise_reselect=False):
                continue
            try:
                if self.in_team_and_world():
                    if self._account_after_restart_matches(account_key):
                        _base_diag('recovery-target-in-world', target=masked_account,
                                   decision='skip-account-switch')
                        self.log_info(self.tr(
                            'Restarted into the target account {account}; skipping account switch'
                        ).format(account=masked_account))
                        self.logged_in = True
                        self._login_restart_detected = False
                        self._update_restart_pending = False
                        return True
                    # 不是目标账号（或特征码无法识别）：退回登录页重新选号，
                    # 绝不沿用记忆账号直接执行任务。
                    _base_diag('recovery-world-mismatch', target=masked_account,
                               decision='back-to-login')
                    self.ensure_main(time_out=60)
                    if hasattr(self, '_switch_to_login'):
                        self._switch_to_login()
                    else:
                        # 子任务（DailyTask/SimulationTask 等）未定义 _switch_to_login，
                        # 委托给已注册的 CustomFlowTask/RoutineTask 执行登出，避免 300s 空转。
                        owner = self._resolve_login_owner()
                        if owner is not None and hasattr(owner, '_switch_to_login'):
                            owner._switch_to_login()
                    continue
            except (TaskDisabledException, FinishedException, AccountBannedException,
                    CloudAuthRequiredException, CloudTimeExhaustedException):
                raise
            except Exception as error:
                _base_diag('recovery-world-check-failed', level=logging.WARNING,
                           target=masked_account,
                           error='{}: {}'.format(type(error).__name__, error))
            combo = self._login_combo() if hasattr(self, '_login_combo') else None
            login_matches = [
                box for box in (self.find_boxes(texts, match=LOGIN_TEXTS) or [])
                if not _LOGIN_STATUS_TEXT_RE.search(getattr(box, 'name', '') or '')
            ]
            if combo or login_matches:
                # 新客户端已回到登录页：解除旧弹窗的防重复标记，
                # 后续若再次更新仍能正常确认并重新选号。
                self._update_restart_pending = False
                _base_diag('recovery-login-screen', target=masked_account,
                           combo_available=bool(combo))
                return False
            for box in (texts or ()):
                name = str(getattr(box, 'name', '') or '').strip()
                if name and LAUNCH_LOADING_PROGRESS_RE.search(name):
                    saw_loading_progress = True
                    last_progress_text = name
                    break
            getattr(self, 'sleep_unattended', self.sleep)(2)
        _base_diag('recovery-timeout', level=logging.ERROR,
                   target=masked_account, seconds=time_out)
        raise WaitFailedException(self.tr('Timed out waiting for the login screen after update restart.'))

    def _resolve_login_owner(self):
        """查找可用于登出/选号登录的任务实例（优先 CustomFlowTask，其次 RoutineTask）。"""
        executor = getattr(self, 'executor', None)
        if executor is None or not hasattr(executor, 'get_task_by_class'):
            return None
        for mod_name, cls_name in (
            ('src.task.CustomFlowTask', 'CustomFlowTask'),
            ('src.task.RoutineTask', 'RoutineTask'),
        ):
            try:
                import importlib
                cls = getattr(importlib.import_module(mod_name), cls_name)
                owner = executor.get_task_by_class(cls)
                if owner is not None:
                    return owner
            except Exception:
                continue
        return None

    def _graceful_stop_client(self):
        """切服/重启前先请求游戏窗口自行退出，避免强杀打断资源修复。"""
        from src.bootstrap import suppress_auto_exit
        sleep_fn = getattr(self, 'sleep_unattended', self.sleep)
        device_manager = getattr(og, 'device_manager', None)
        hwnd_window = getattr(device_manager, 'hwnd_window', None) if device_manager else None
        hwnd = getattr(hwnd_window, 'hwnd', None) if hwnd_window else None
        with suppress_auto_exit():
            if hwnd:
                try:
                    import win32con
                    import win32gui

                    logger.info(f'graceful stop game window {hwnd}')
                    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline:
                        if not win32gui.IsWindow(hwnd):
                            break
                        sleep_fn(1)
                except Exception as error:
                    logger.debug(f'graceful stop failed: {error}')
            if device_manager is not None:
                device_manager.stop_hwnd()

    # -------------------------------------------- 资源校验失败 / 自动修复重启
    def _target_account_key(self):
        """当前任务的目标账号 key，供游戏修复重启后确认仍是同一账号。"""
        for name in ('_flow_account_key', 'account_key'):
            value = getattr(self, name, None)
            if value:
                return value
        try:
            from src.schedule_runtime import current_account
            return current_account() or None
        except Exception:
            return None

    def _check_resource_verify_failure(self, texts=None, frame=None):
        """在任意 OCR 结果里识别「资源校验失败」弹窗并处理。"""
        if (self._resource_verify_pending or self._handling_resource_verify
                or self._in_resource_verify_check):
            return False
        now = time.monotonic()
        if now - self._resource_verify_last_check < 2:
            return False
        self._resource_verify_last_check = now
        found = False
        boxes = []
        if texts:
            try:
                boxes = self.find_boxes(texts, match=RESOURCE_VERIFY_FAIL_TEXTS)
                found = bool(boxes)
            except Exception:
                found = False
        # 局部裁剪 OCR（如技能 CD/体力栏）或已跑过全屏 OCR 时，不再同步补跑全屏 OCR，
        # 避免战斗中每 2 秒触发一次全屏推理尖峰；仅在未拿到任何文本且非局部裁剪时兜底。
        if not found and texts is None and not getattr(self, '_last_ocr_was_cropped', False):
            self._in_resource_verify_check = True
            try:
                check_frame = frame if frame is not None else self.executor.frame
                if check_frame is not None:
                    boxes = self.ocr(frame=check_frame, match=RESOURCE_VERIFY_FAIL_TEXTS,
                                     log=getattr(self, 'debug', False))
                    found = bool(boxes)
            except Exception as error:
                if type(error).__name__ in ('TaskDisabledException', 'FinishedException'):
                    raise
                _base_diag('resource-verify-check-failed', level=logging.WARNING,
                           error='{}: {}'.format(type(error).__name__, error))
                found = False
            finally:
                self._in_resource_verify_check = False
        if found:
            try:
                frame_available = frame is not None or self.executor.frame is not None
            except Exception:
                frame_available = None
            _base_diag('resource-verify-detected', level=logging.WARNING,
                       matched_texts=[getattr(box, 'name', str(box)) for box in boxes[:5]],
                       frame_available=frame_available)
            self._handle_resource_verify_failure()
            return True
        return False

    def _wait_resource_verify_restart(self, exit_timeout=180, restart_timeout=600):
        """等游戏自行退出、启动器修复、再拉起客户端，全程不手动 start_device。

        手动补启动会和启动器修复进程叠在一起，是「修复完又校验失败」的常见
        诱因，因此这里只等待并观察，不主动干预。
        """
        from src.bootstrap import suppress_auto_exit
        sleep_fn = getattr(self, 'sleep_unattended', self.sleep)
        names = self._game_client_process_names()
        _base_diag('resource-wait-start', process_names=names,
                   exit_timeout=exit_timeout, restart_timeout=restart_timeout)
        with suppress_auto_exit():
            if names:
                deadline = time.monotonic() + exit_timeout
                while time.monotonic() < deadline and self._game_client_process_running():
                    sleep_fn(2)
                still_running = self._game_client_process_running()
                _base_diag('resource-wait-exit', still_running=still_running)
                if still_running:
                    self.log_warning(self.tr('Game is still running after confirming resource repair; waiting'))
                deadline = time.monotonic() + restart_timeout
                while time.monotonic() < deadline and not self._game_client_process_running():
                    sleep_fn(3)
                _base_diag('resource-wait-relaunch', running=self._game_client_process_running())
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                try:
                    self.executor.device_manager.do_refresh(True)
                except Exception as error:
                    _base_diag('resource-wait-refresh-failed', level=logging.WARNING,
                               error='{}: {}'.format(type(error).__name__, error))
                if self._game_window_connected():
                    _base_diag('resource-wait-connected')
                    return True
                # 修复后可能再弹一次热更新，照常确认但不要重复拉起游戏。
                try:
                    self.check_update_restart_during_login()
                except Exception as error:
                    _base_diag('resource-wait-update-check-failed', level=logging.WARNING,
                               error='{}: {}'.format(type(error).__name__, error))
                sleep_fn(2)
        _base_diag('resource-wait-timeout', level=logging.ERROR, seconds=180)
        self.log_warning(self.tr('Game window did not come back after resource repair'))
        return False

    def _handle_resource_verify_failure(self):
        """确认弹窗 → 等启动器修复重启 → 回到目标账号，供上层重试当前步骤。"""
        from src.bootstrap import suppress_auto_exit
        with suppress_auto_exit():
            try:
                self._handling_resource_verify = True
                self._resource_verify_recovered = True
                # 同步标记当前顶层编排任务（如 CustomFlowTask/RoutineTask），确保子任务内触发修复时
                # 上层也能感知并重试当前步骤。
                try:
                    top_task = getattr(getattr(self, 'executor', None), 'current_task', None)
                    if top_task is not None and top_task is not self:
                        top_task._resource_verify_recovered = True
                except Exception:
                    pass
                self._resource_verify_pending = True
                self.logged_in = False
                self.login_screen_visible = False
                self.log_warning(self.tr(
                    'Resource verification failed; confirming to let the launcher repair and restart the game'))
                screenshot = self._diag_screenshot('resource_verify_failed')
                account = self._target_account_key()
                from src.task.account.MultiAccountConfigStore import display_account
                masked_account = display_account(account) if account else None
                _base_diag('resource-verify-handler-start', level=logging.WARNING,
                           target_account=masked_account, screenshot=screenshot)
                confirm_source = 'coordinate-fallback'
                try:
                    frame = self.executor.frame
                    confirm = self.ocr(frame=frame, match=RESOURCE_VERIFY_CONFIRM_TEXTS,
                                       log=getattr(self, 'debug', False))
                    if confirm:
                        confirm_source = 'ocr'
                        self.click(confirm, after_sleep=0)
                    else:
                        self.click(0.64, 0.65, after_sleep=0)
                except Exception as error:
                    if type(error).__name__ in ('TaskDisabledException', 'FinishedException'):
                        raise
                    _base_diag('resource-verify-confirm-failed', level=logging.WARNING,
                               error='{}: {}'.format(type(error).__name__, error))
                    try:
                        self.click(0.64, 0.65, after_sleep=0)
                    except Exception:
                        pass
                sleep_fn = getattr(self, 'sleep_unattended', None) or getattr(self, 'sleep', None)
                if callable(sleep_fn):
                    sleep_fn(2)
                _base_diag('resource-verify-confirmed', source=confirm_source)
                window_ready = self._wait_resource_verify_restart()
                in_world_as_target = self.recover_login_after_update(account_key=account, time_out=300)
                if not in_world_as_target and account:
                    # 修复重启后停在登录页：显式重新选目标账号，绝不留在登录页或盲登记忆号。
                    owner = self if hasattr(self, '_login_target_account') else self._resolve_login_owner()
                    if owner is not None and hasattr(owner, '_login_target_account'):
                        owner._login_target_account(account)
                self._update_restart_pending = False
                _base_diag('resource-verify-recovered', target_account=masked_account,
                           window_ready=window_ready, in_world=bool(in_world_as_target))
                self.log_info(self.tr('Game repaired and restarted; continuing the same account task'))
            except Exception as error:
                if type(error).__name__ in ('TaskDisabledException', 'FinishedException'):
                    raise
                _base_diag('resource-verify-recovery-failed', level=logging.ERROR,
                           error='{}: {}'.format(type(error).__name__, error))
                self.log_warning(self.tr('Resource verification recovery failed: {error}').format(error=error))
                if isinstance(error, WaitFailedException) and self._target_account_key():
                    raise
            finally:
                self._resource_verify_pending = False
                self._handling_resource_verify = False

    def record_account_ban(self, ban_info, account_key='', server=''):
        """将封禁状态与封禁/预计解封时间写入 AccountProfileStore 与 DailyReportStore。"""
        if not isinstance(ban_info, dict):
            return
        resolved_account = str(
            account_key
            or self._target_account_key()
            or getattr(self, '_flow_account_key', '')
            or ''
        ).strip()
        if not resolved_account:
            try:
                from src.schedule_runtime import current_account
                resolved_account = str(current_account() or '').strip()
            except Exception:
                resolved_account = ''
        resolved_server = str(server or '').strip()
        if not resolved_server:
            try:
                from config import get_current_server
                resolved_server = str(get_current_server() or '').strip()
            except Exception:
                resolved_server = ''
        config_folder = getattr(getattr(self, 'executor', None), 'config_folder', 'configs') or 'configs'
        if resolved_account:
            try:
                from src.task.account.AccountProfileStore import AccountProfileStore
                AccountProfileStore(config_folder).record_ban(
                    resolved_account,
                    banned_at=ban_info.get('banned_at', ''),
                    unban_at=ban_info.get('unban_at', ''),
                    remaining_text=ban_info.get('remaining_text', ''),
                    reason=ban_info.get('reason', ''),
                    server=resolved_server or None,
                )
            except Exception as err:
                logger.debug(f'record_account_ban profile store failed: {err}')
        try:
            from src.daily_report import DailyReportStore
            unban_at = str(ban_info.get('unban_at') or '')
            unban_short = unban_at[:16].replace('T', ' ') if unban_at else ''
            rewards = [f'预计解封 {unban_short}'] if unban_short else []
            DailyReportStore(config_folder).record_task(
                '账号封禁',
                account=resolved_account,
                server=resolved_server,
                status='banned',
                sub=ban_info.get('remaining_text', ''),
                reward=rewards,
            )
        except Exception as err:
            logger.debug(f'record_account_ban daily report failed: {err}')

    def handle_account_banned(self, texts=None):
        """检测并处理封禁弹窗；命中时记录封禁信息、关闭弹窗并抛出 AccountBannedException。"""
        if texts is None:
            texts = self.ocr(log=self.debug)
        joined = ' '.join(str(getattr(box, 'name', '') or '') for box in (texts or []))
        ban_info = parse_ban_popup_text(joined)
        if not ban_info:
            return False
        account_key = str(
            self._target_account_key()
            or getattr(self, '_flow_account_key', '')
            or ''
        ).strip()
        if not account_key:
            try:
                from src.schedule_runtime import current_account
                account_key = str(current_account() or '').strip()
            except Exception:
                account_key = ''
        self.record_account_ban(ban_info, account_key=account_key)
        try:
            self.screenshot('account_banned')
        except Exception:
            pass
        rem = ban_info.get('remaining_text') or '未知时长'
        unban_at = ban_info.get('unban_at') or ''
        msg = f'账号已被封禁（剩余 {rem}' + (f'，预计解封 {unban_at[:16].replace("T", " ")}' if unban_at else '') + '）'
        self.log_warning(msg)
        # 优先点击弹窗内明确的「确认登出 / 退出游戏」按钮；若未找到再尝试关闭右上 X 并复查。
        try:
            exit_btns = self.find_boxes(texts, match=_BAN_EXIT_TEXT_RE)
            if exit_btns:
                self.click(exit_btns[0], after_sleep=1.5)
            else:
                self.click_relative(0.758, 0.355, after_sleep=1.5)
                after_texts = self.ocr(log=self.debug)
                after_joined = ' '.join(str(getattr(box, 'name', '') or '') for box in (after_texts or []))
                if parse_ban_popup_text(after_joined):
                    exit_btns = self.find_boxes(after_texts, match=_BAN_EXIT_TEXT_RE)
                    if exit_btns:
                        self.click(exit_btns[0], after_sleep=2.0)
                    else:
                        self.click_relative(0.655, 0.642, after_sleep=2.0)
        except Exception:
            pass
        raise AccountBannedException(
            msg,
            remaining_seconds=ban_info.get('remaining_seconds', 0),
            remaining_text=rem,
            banned_at=ban_info.get('banned_at', ''),
            unban_at=unban_at,
            raw_text=ban_info.get('raw_text', ''),
            reason=ban_info.get('reason', ''),
            recorded=True,
        )

    def handle_server_disconnect_popup(self, texts=None, *, raise_reselect=None):
        """处理登录阶段的「与服务器断开连接 / 点击确认返回登录界面」弹窗。"""
        if texts is None:
            texts = self.ocr(log=self.debug)
        if not texts:
            self._disconnect_popup_no_btn_hits = 0
            return False
        joined = ' '.join(getattr(box, 'name', '') or '' for box in texts)
        matched = bool(_DISCONNECT_RETURN_LOGIN_RE.search(joined))
        if not matched:
            matched = any(_DISCONNECT_RETURN_LOGIN_RE.search(getattr(box, 'name', '') or '') for box in texts)
        if not matched:
            self._disconnect_popup_no_btn_hits = 0
            return False

        dialog_box = (
            self.box_of_screen(0.2, 0.25, 0.8, 0.78, hcenter=True, vcenter=True)
            if hasattr(self, 'box_of_screen') else None
        )
        confirm_boxes = []
        if hasattr(self, 'find_boxes'):
            confirm_boxes = (
                self.find_boxes(texts, boundary=dialog_box, match=_DISCONNECT_CONFIRM_BTN_RE)
                if dialog_box is not None
                else self.find_boxes(texts, match=_DISCONNECT_CONFIRM_BTN_RE)
            ) or []
        if confirm_boxes:
            self._disconnect_popup_no_btn_hits = 0
            self.log_warning(self.tr('检测到「与服务器断开连接」弹窗，点击确认返回登录界面'))
            self.click(confirm_boxes[0], after_sleep=2)
        else:
            hits = getattr(self, '_disconnect_popup_no_btn_hits', 0) + 1
            self._disconnect_popup_no_btn_hits = hits
            if hits < 2:
                self.log_info(self.tr('检测到断线弹窗但暂未识别到确认按钮，等待下一帧复核'))
                return False
            now = time.monotonic()
            last_ts = getattr(self, '_disconnect_fallback_last_ts', 0.0)
            if last_ts and (now - last_ts) < 5.0:
                return False
            self._disconnect_fallback_last_ts = now
            self._disconnect_popup_no_btn_hits = 0
            self.log_warning(self.tr('检测到「与服务器断开连接」弹窗，未识别到确认按钮，使用兜底坐标点击'))
            self.click_relative(0.66, 0.64, hcenter=True, vcenter=True, after_sleep=2)
        self.logged_in = False
        should_raise = (
            bool(getattr(self, '_reselect_on_disconnect', False))
            if raise_reselect is None
            else bool(raise_reselect)
        )
        if should_raise:
            raise LoginRestartedException(
                self.tr('Disconnected from server; returned to login screen to reselect account'))
        return True

    def wait_login(self):
        self.login_screen_visible = False
        if not self.logged_in:
            if self.in_team_and_world():
                self.logged_in = True
                # Back in the world after an update restart: allow a future
                # restart dialog to be handled again.
                self._update_restart_pending = False
                return True
            self.handle_monthly_card()
            if login_close := self.find_one('login_close', horizontal_variance=0.15, vertical_variance=0.1):
                self.click(login_close, after_sleep=1)
                self.log_info(self.tr('Close the notice!'))
                self.login_screen_visible = True
                return False
            texts = self.ocr(log=self.debug)

            # 云游戏特有状态：时长不足/网页需重登立刻报错通知；排队中或已点弹窗跳过本轮避免误触。
            cloud_status = self.check_cloud_status(texts) if hasattr(self, 'check_cloud_status') else None
            if cloud_status in ('queue', 'popup'):
                return False

            # 优先处理热更新重启弹窗，防止背景里的「登录」字样遮蔽弹窗判定。
            if self.handle_game_update_restart(texts):
                self.login_screen_visible = True
                return False

            # 处理「资源下载已完成，可进入游戏」弹窗（点击确认后直接继续，不会重启）。
            handle_download_done = getattr(self, 'handle_resource_download_complete', None)
            if callable(handle_download_done) and handle_download_done(texts):
                self.login_screen_visible = True
                return False

            # 检测账号封禁弹窗：记录封禁/解封时间并关闭/退出弹窗，抛出 AccountBannedException 以便跳过该账号。
            handle_ban = getattr(self, 'handle_account_banned', None)
            if callable(handle_ban):
                handle_ban(texts)

            # 检测「与服务器断开连接 / 点击确认返回登录界面」弹窗，点击确认并在多账号切号时触发重选账号。
            handle_disconnect = getattr(self, 'handle_server_disconnect_popup', None)
            if callable(handle_disconnect) and handle_disconnect(texts):
                self.login_screen_visible = True
                return False

            login_box = self.box_of_screen(0.3, 0.3, 0.7, 0.7, hcenter=True, vcenter=True)
            login = [
                box for box in (self.find_boxes(texts, boundary=login_box, match=LOGIN_TEXTS) or [])
                if not _LOGIN_STATUS_TEXT_RE.search(getattr(box, 'name', '') or '')
            ]
            if login:
                self.login_screen_visible = True
                if not self.find_boxes(texts, boundary=login_box, match="+86"):
                    # the game may be auto logging in with saved credentials, wait and
                    # confirm the login button is still there before clicking (#1356)
                    self.sleep(LOGIN_CLICK_SETTLE_TIME)
                    texts = self.ocr(log=self.debug)
                    if self.handle_game_update_restart(texts):
                        return False
                    handle_download_done = getattr(self, 'handle_resource_download_complete', None)
                    if callable(handle_download_done) and handle_download_done(texts):
                        self.login_screen_visible = True
                        return False
                    handle_disconnect = getattr(self, 'handle_server_disconnect_popup', None)
                    if callable(handle_disconnect) and handle_disconnect(texts):
                        self.login_screen_visible = True
                        return False
                    login = [
                        box for box in (self.find_boxes(texts, boundary=login_box, match=LOGIN_TEXTS) or [])
                        if not _LOGIN_STATUS_TEXT_RE.search(getattr(box, 'name', '') or '')
                    ]
                    self.login_screen_visible = bool(login)
                    if login and not self.find_boxes(texts, boundary=login_box,
                                                     match="+86"):
                        self.click(login, after_sleep=1)
                        self.log_info(self.tr('Click the Login button!'))
                return False
            if agree := self.find_boxes(texts, boundary=login_box, match="同意"):
                self.login_screen_visible = True
                self.log_debug(f'found agree {agree}')
                if self.find_boxes(texts, boundary=login_box, match=re.compile("隐私")):
                    self.click(agree, after_sleep=1)
                    self.log_info(self.tr('Click the Agree button!'))
                return False

            if start := [
                box for box in (self.find_boxes(texts, boundary='bottom_right', match=["开始游戏", re.compile("进入游戏")]) or [])
                if not BaseWWTask._DOWNLOAD_HINT_RE.search(getattr(box, 'name', '') or '')
            ]:
                if not self.find_boxes(texts, boundary='bottom_right', match=LOGIN_TEXTS):
                    self.login_screen_visible = True
                    self.click(start)
                    self.log_info(self.tr('Click Start Game! {start}').format(start=start))
                    return False
            if switch_login := self.find_one(Labels.switch_account, vertical_variance=0.1, threshold=0.7):
                if boxes := self.find_boxes(texts, boundary=self.box_of_screen(0.37, 0.63, 0.63, 0.99, hcenter=True,
                                                                               vcenter=True)):
                    self.login_screen_visible = bool(self.find_boxes(boxes, match=CONNECT_TEXT))
                    # The side template may also match a HUD icon. Never click unrelated lower text.
                    if not self.login_screen_visible:
                        return False
                    self.log_info(self.tr('wait_login {switch_login} {boxes}').format(switch_login=switch_login, boxes=boxes))
                    self.click_relative(0.503, 0.926, hcenter=True, vcenter=True, after_sleep=3)
                    return False

    def in_team_and_world(self):
        return self.in_team()[
            0]  # and self.find_one(f'gray_book_button', threshold=0.7, canny_lower=50, canny_higher=150)

    def get_angle_between(self, my_angle, angle):
        if my_angle > angle:
            to_turn = angle - my_angle
        else:
            to_turn = -(my_angle - angle)
        if to_turn > 180:
            to_turn -= 360
        elif to_turn < -180:
            to_turn += 360
        return to_turn

    def get_my_angle(self):
        return self.rotate_arrow_and_find()[0]

    def rotate_arrow_and_find(self):
        arrow_template = self.get_feature_by_name('arrow')
        original_mat = arrow_template.mat
        max_conf = 0
        max_angle = 0
        max_target = None
        (h, w) = arrow_template.mat.shape[:2]
        center = (w // 2, h // 2)
        target_box = self.get_box_by_name('arrow')

        def eval_angle(deg):
            norm_deg = deg % 360
            rotation_matrix = cv2.getRotationMatrix2D(center, -norm_deg, 1.0)
            template = cv2.warpAffine(original_mat, rotation_matrix, (w, h))
            return norm_deg, self.find_one(box=target_box, template=template, threshold=0.01)

        # 粗搜（12° 步长，30 次）+ 精搜（最佳角附近 ±12° 按 1° 步长，24 次），
        # 从 360 次全扫降至 ~54 次，提速约 6.5x 且保持 1° 精度。
        coarse_step = 12
        evaluated = {}
        for angle in range(0, 360, coarse_step):
            norm_deg, target = eval_angle(angle)
            evaluated[norm_deg] = target
            if target and target.confidence > max_conf:
                max_conf = target.confidence
                max_angle = norm_deg
                max_target = target

        coarse_best = max_angle
        for offset in range(-coarse_step + 1, coarse_step):
            norm_deg = (coarse_best + offset) % 360
            if norm_deg in evaluated:
                continue
            _, target = eval_angle(norm_deg)
            evaluated[norm_deg] = target
            if target and target.confidence > max_conf:
                max_conf = target.confidence
                max_angle = norm_deg
                max_target = target

        return max_angle, max_target

    def get_mini_map_turn_angle(self, feature, threshold=0.72, x_offset=0, y_offset=0):
        box = self.get_box_by_name('box_minimap')
        target = self.find_one(feature, box=box, threshold=threshold)
        if not target:
            self.log_info(self.tr('Can not find {feature} on minimap').format(feature=feature))
            return None
        else:
            self.log_debug(f'found {box} on minimap')
        target.x += target.width * x_offset
        target.y += target.height * y_offset
        direction_angle = calculate_angle_clockwise(box, target)
        my_angle = self.get_my_angle()
        to_turn = self.get_angle_between(my_angle, direction_angle)
        self.log_info(self.tr('angle: {my_angle}, to_turn: {to_turn}').format(my_angle=my_angle, to_turn=to_turn))
        return to_turn

    def _stop_movement(self, current_direction):
        """Releases keys and mouse to stop character movement."""
        if current_direction is not None:
            try:
                self.mouse_up(key='right')
            finally:
                self.send_key_up(current_direction)

    def _navigate_based_on_angle(self, angle, current_direction, current_adjust):
        """
        Core navigation logic to adjust movement based on a target angle.
        This contains the shared logic from the original functions.

        Returns a tuple: (new_direction, new_adjust, should_continue)
        - new_direction: The updated movement direction ('w', 'a', 's', 'd').
        - new_adjust: The updated adjustment state.
        - should_continue: A boolean indicating if the calling loop should `continue`.
        """
        # 1. Handle minor adjustments if already moving forward
        if current_direction == 'w':
            if 10 <= angle <= 80:
                minor_adjust = 'd'
            elif -80 <= angle <= -10:
                minor_adjust = 'a'
            else:
                minor_adjust = None

            if minor_adjust:
                with self.hold_movement(minor_adjust):
                    self.sleep(0.1)
                    self.middle_click(down_time=0.1)
                self.sleep(0.01)
                # Tell the caller to continue to the next loop iteration
                return current_direction, current_adjust, True

        # 2. Clean up any previous adjustments
        if current_adjust:
            self.send_key_up(current_adjust)
            current_adjust = None

        # 3. Determine the major new direction based on the angle
        if -45 <= angle <= 45:
            new_direction = 'w'
        elif 45 < angle <= 135:
            new_direction = 'd'
        elif -135 < angle <= -45:
            new_direction = 'a'
        else:
            new_direction = 's'

        # 4. Change direction if needed
        if current_direction != new_direction:
            self.log_info(self.tr('changed direction {angle} {current_direction} -> {new_direction}').format(angle=angle, current_direction=current_direction, new_direction=new_direction))
            if current_direction:
                self._stop_movement(current_direction)
                self.wait_until(self.in_combat, time_out=0.2)
            self.turn_direction(new_direction)
            try:
                self.send_key_down('w')
                self.wait_until(self.in_combat, time_out=0.2)
                self.mouse_down(key='right')
                current_direction = 'w'  # After turning, we always move forward
                self.wait_until(self.in_combat, time_out=1)
            except BaseException:
                self._stop_movement('w')
                raise

        return current_direction, current_adjust, False

    def in_team(self):
        c1 = self.find_one('char_1_text',
                           threshold=0.8)
        c2 = self.find_one('char_2_text',
                           threshold=0.8)
        c3 = self.find_one('char_3_text',
                           threshold=0.8)
        arr = [c1, c2, c3]
        # logger.debug(f'in_team check {arr}')
        current = -1
        exist_count = 0
        for i in range(len(arr)):
            if arr[i] is None:
                if current == -1:
                    current = i
            else:
                exist_count += 1
        if exist_count == 2 or exist_count == 1:
            self.logged_in = True
            self.note_team_hud(True)
            return True, current, exist_count + 1
        else:
            self.note_team_hud(False)
            return False, -1, exist_count + 1

    def note_team_hud(self, visible):
        """记下这一帧队伍 HUD 在不在 (team_hud), 按画面是哪一刻截的算, 同一帧读几遍只算一次。"""
        at = getattr(getattr(self, 'executor', None), '_last_frame_time', None)
        if at is None:
            at = time.time()
        seen, missing, gone = self.team_hud
        if visible:
            if at > seen:
                self.team_hud = (at, missing, gone)
        elif at > gone:
            if missing <= seen or at - gone > TEAM_HUD_GAP:
                missing = at
            self.team_hud = (seen, missing, at)

        # Function to check if a component forms a ring

    def find_monthly_card(self):
        # Mail screens can match this template at scores up to 0.72 (issue #1890).
        return self.find_one('monthly_card', threshold=0.75, horizontal_variance=0.05, vertical_variance=0.05)

    def handle_monthly_card(self):
        monthly_card = self.find_monthly_card()
        # self.screenshot('monthly_card1')
        if monthly_card is not None:
            # self.screenshot('monthly_card1')
            self.set_check_monthly_card(next_day=True)
            self.log_info(self.tr('monthly_card found click'))
            self.click_relative(0.50, 0.89)
            self.sleep(2)
            # self.screenshot('monthly_card2')
            self.click_relative(0.50, 0.89)
            self.sleep(2)
            self.wait_until(self.in_team_and_world, time_out=10,
                            post_action=lambda: self.click_relative(0.50, 0.89, after_sleep=1))
        # logger.debug(f'check_monthly_card {monthly_card}')
        return monthly_card is not None

    @property
    def game_lang(self):
        if '鸣潮' in self.hwnd_title or self.is_browser():
            return 'zh_CN'
        elif 'Wuthering' in self.hwnd_title:
            return 'en_US'
        elif '鳴潮' in self.hwnd_title:
            return 'zh_TW'
        return 'unknown_lang'

    def redeem_codes_once(self, claim_mail=False):
        """Redeem the hard-coded livestream codes once per account (UID) while they are valid."""
        from src.task.redeem_codes import codes_active
        if not codes_active():
            return False
        from src.task.RedeemCodeTask import RedeemCodeTask
        redeem_task = self.get_task_by_class(RedeemCodeTask)
        return redeem_task.redeem_if_needed(claim_mail) if redeem_task else False

    def claim_mail(self, only_if_new=False):
        self.info_set('current task', 'claim mail')
        self.back(after_sleep=1.5)
        # The new terminal added a clock in the old mail slot. The envelope
        # has a solid white base, while the clock is hollow.
        for x in (0.573, 0.64):
            base = self.box_of_screen(x - 0.01, 0.962, x + 0.01, 0.972)
            if self.calculate_color_percentage(f_white_color, base) < 0.65:
                continue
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

    def open_esc_menu(self):
        with self.hold_movement('alt'):
            self.sleep(0.05)
            self.click_relative(0.95, 0.04)
        self.sleep(0.5)

    def open_boss_book(self, name, after_sleep=2):
        self.log_info(self.tr('open_boss_book {name}').format(name=name))
        fallback_y = {
            'ningsu': 0.4,
            'moni': 0.3,
            'qiangdi': 0.49,
            'wuyin': 0.73,
            'zhange': 0.61,
            'canxiang': 0.83,
            'mengyan': 0.86,
        }
        if name not in fallback_y:
            raise Exception(self.tr('unknown_lang {name}').format(name=name))
        x = 0.24
        self.sleep(0.4)
        pattern = _BOSS_BOOK_CATEGORY_PATTERNS.get(name)
        mengyan_entered = False
        scrolled = False

        def _find_category():
            try:
                found = self.ocr(0.11, 0.22, 0.36, 0.92, match=pattern, name=f'boss_book_{name}') or []
            except (TaskDisabledException, FinishedException):
                raise
            except Exception as err:
                self.log_debug(f'open_boss_book OCR failed for {name}: {err}')
                return None
            return found[0] if found else None

        if pattern is not None and self._can_probe_attr('ocr'):
            hit = _find_category()
            if hit is None and name in ('wuyin', 'canxiang', 'mengyan'):
                if name == 'mengyan':
                    self.click_relative(0.356, 0.882, after_sleep=0.6)
                    mengyan_entered = True
                elif callable(getattr(self, 'scroll_relative', None)):
                    self.scroll_relative(0.24, 0.55, -3)
                    scrolled = True
                    self.sleep(0.5)
                hit = _find_category()
            if hit is not None:
                self.log_info(f'open_boss_book {name} matched via OCR: {getattr(hit, "name", hit)}')
                self.click(hit, after_sleep=after_sleep)
                return
        if scrolled and callable(getattr(self, 'scroll_relative', None)):
            # Scroll back before falling back to pre-scroll coordinates, and retry OCR once.
            self.scroll_relative(0.24, 0.55, 3)
            self.sleep(0.4)
            if pattern is not None and self._can_probe_attr('ocr'):
                hit = _find_category()
                if hit is not None:
                    self.log_info(f'open_boss_book {name} matched via OCR after scroll-back: {getattr(hit, "name", hit)}')
                    self.click(hit, after_sleep=after_sleep)
                    return
        if name == 'mengyan' and not mengyan_entered:
            self.click_relative(0.356, 0.882, after_sleep=after_sleep)
        self.click_relative(x, fallback_y[name], after_sleep=after_sleep, name=name)

    def openF2Book(self, feature="gray_book_all_monsters", *, select_tab=True):
        if hasattr(self, 'reset_to_false'):
            self.reset_to_false('opening book')
        self.ensure_main()
        book_key = self.key_config.get('Guidebook Key', self.key_config.get('索拉指南', 'f2'))
        self.log_info(self.tr('click {book_key} to open the book').format(book_key=book_key))
        if self.in_team_and_world():
            self.send_key(book_key, after_sleep=4)
            self.log_info(self.tr('send {book_key} key to open').format(book_key=book_key))
        if self.in_team_and_world():
            self.log_info(self.tr('send f2 key mouse key to open the book'))
            with self.hold_movement('alt'):
                self.sleep(0.05)
                self.click_relative(0.77, 0.05)
                self.sleep(0.02)
            self.sleep(4)
        gray_book_boss = self.wait_book(feature)
        if not gray_book_boss:
            self.log_error(self.tr("can't find gray_book_boss, make sure f2 is the hotkey for book"), notify=True)
            raise Exception(self.tr("can't find gray_book_boss, make sure f2 is the hotkey for book"))
        self.sleep(2)
        if select_tab:
            self.click_box(gray_book_boss, after_sleep=1.5)
        return gray_book_boss

    def click_traval_button(self):
        for feature_name in ['fast_travel_custom', 'gray_teleport', 'remove_custom']:
            if self.find_one(feature_name, threshold=0.7):
                self.sleep(0.5)
                feature = self.find_one(feature_name, threshold=0.7)
                if not feature:
                    continue
                self.click(feature, after_sleep=1)
                if feature.name == 'fast_travel_custom':
                    if confirm := self.wait_feature(
                            ['confirm_btn_hcenter_vcenter', 'confirm_btn_highlight_hcenter_vcenter'],
                            raise_if_not_found=False,
                            threshold=0.6,
                            time_out=2):
                        self.click(0.49, 0.55, after_sleep=0.5)  # 点击不再提醒
                        self.click(confirm, after_sleep=0.5)
                        self.click_confirm()
                if feature.name != 'remove_custom':
                    self.wait_click_skip_dialog_confirm()
                return True

    def click_confirm(self, timeout=1):
        return self.wait_click_feature(
            ['confirm_btn_hcenter_vcenter', 'confirm_btn_highlight_hcenter_vcenter'],
            relative_x=-1, raise_if_not_found=False,
            threshold=0.6,
            time_out=timeout)

    def click_skip_dialog_confirm(self):
        # Check the "skip dialog" checkbox FIRST. Other confirm dialogs (e.g.
        # the "提前到达目标位置…是否确认前往" story prompt) share the same
        # confirm-button template and would otherwise make find_one(confirm_btn)
        # match twice ("too many 2") every 0.5s from AutoDialogTask's trigger,
        # flooding the log while never being dismissed. Bail out before looking
        # for the confirm button unless this really is a skip-dialog prompt.
        skip_dialog_check = self.find_one(
            'skip_dialog_check',
            horizontal_variance=0.1,
            vertical_variance=0.1,
        )
        if not skip_dialog_check:
            check_feature = self.get_feature_by_name('skip_dialog_check')
            check_mat = getattr(check_feature, 'mat', None) if check_feature is not None else None
            if check_mat is not None:
                wide_check_template = cv2.resize(
                    check_mat,
                    (0, 0),
                    fx=WIDE_MODE_UI_SCALE,
                    fy=WIDE_MODE_UI_SCALE,
                    interpolation=cv2.INTER_AREA,
                )
                skip_dialog_check = self.find_one(
                    'skip_dialog_check',
                    box=self.box_of_screen(0.35, 0.45, 0.55, 0.65),
                    template=wide_check_template,
                )
        if not skip_dialog_check:
            return False

        skip_dialog_confirm = self.find_one(
            ['confirm_btn_hcenter_vcenter', 'confirm_btn_highlight_hcenter_vcenter'],
            horizontal_variance=0.1,
            vertical_variance=0.1,
        )
        if not skip_dialog_confirm:
            return False

        logger.info('confirm dialog exists, click confirm')
        self.sleep(0.5)
        self.click(skip_dialog_check)
        self.sleep(0.5)
        self.click(skip_dialog_confirm)
        self.sleep(0.2)
        return True

    def wait_click_skip_dialog_confirm(self, time_out=3):
        return self.wait_until(
            self.click_skip_dialog_confirm,
            time_out=time_out,
            raise_if_not_found=False,
        )

    # 「重新挑战 / 再次挑战」按钮的 OCR 文本(中繁英日韩), Domain/Tacet 共用。
    RECHALLENGE_TEXT = re.compile(
        r'^\s*(?:重新挑战|重新挑戰|再次挑战|再次挑戰|Rechallenge|再挑戦|재도전)\s*$', re.IGNORECASE)

    def rechallenge(self, ocr_box=(0.54, 0.81, 0.72, 0.90),
                    fallback=(0.640, 0.851), time_out=3):
        """副本结算页重新挑战: 先 OCR 找按钮, 找不到用固定坐标兜底。

        旧 DomainTask 只点固定坐标, 分辨率/UI 变化点空后就走恢复流程整段中断;
        与 TacetTask 的 OCR 版行为对齐, 上游原版 33ddf50c 同型修复。
        """
        def find_button():
            return self.ocr(*ocr_box, match=self.RECHALLENGE_TEXT) or None

        buttons = self.wait_until(find_button, time_out=time_out, raise_if_not_found=False)
        if buttons:
            self.click(buttons[0], after_sleep=0.2)
        else:
            self.click_relative(fallback[0], fallback[1], hcenter=True, after_sleep=0.2)
        self.wait_click_skip_dialog_confirm()

    def click_team_challenge(self, time_out=120, retry_interval=4):
        """从等级页/队伍页一路点到进副本，点击丢了会补点。

        旧实现只点一次就 wait_click_feature，点丢后停在等级页干等 120 秒。
        这里每轮看按钮还在不在：同页超过 retry_interval 秒没翻过去就再点一次。
        """
        start = time.time()
        last_page = None
        last_click = 0.0
        while time.time() - start < time_out:
            self.next_frame()
            if self.in_team_and_world():
                self.sleep(0.5)
                return True
            if self.click_skip_dialog_confirm():
                continue
            box = self.find_one('team_start_challenge')
            if box is not None:
                now = time.time()
                page = self.ocr(*self.CHALLENGE_BUTTON_BOX, name='challenge_buttons') or []
                page_key = tuple(sorted(getattr(item, 'name', '') for item in page))
                wait = 1.0 if page_key != last_page else retry_interval
                if now - last_click >= wait:
                    if page_key == last_page:
                        self.log_info(self.tr('challenge: start button did not respond, click again'))
                    self.click_box(box, after_sleep=0.5)
                    last_click, last_page = now, page_key
                    continue
            self.sleep(0.5)
        raise Exception(self.tr('challenge: not in world after {seconds}s').format(seconds=time_out))

    # 等级页「单人挑战」和队伍页「开启挑战」都在右下这一条（用于判断翻页与否）
    CHALLENGE_BUTTON_BOX = (0.60, 0.86, 0.98, 0.97)

    def wait_click_travel(self):
        self.wait_until(self.click_traval_button, raise_if_not_found=True, time_out=10)

    def wait_book(self, feature="gray_book_all_monsters", time_out=3):
        gray_book_boss = self.wait_until(
            lambda: self.find_one(feature, box='box_gray_book',
                                  threshold=0.3),
            time_out=time_out, settle_time=1)
        logger.info(f'found gray_book_boss {gray_book_boss}')
        # if self.debug:
        #     self.screenshot(feature)
        return gray_book_boss

    def check_main(self):
        if not self.in_team()[0]:
            self.click_relative(0, 0)
            self.send_key('esc')
            self.sleep(1)
            if not self.in_team()[0]:
                raise Exception(self.tr('must be in game world and in teams'))
        return True

    def _find_book_scroll_top(self):
        box = self.box_of_screen(0.969, 0.191, 0.978, 0.271, name="bar")
        self.draw_boxes(boxes=box, color="blue")
        min_width = self.width_of_screen(5 / 2560)
        min_height = self.height_of_screen(10 / 1440)
        boxes = find_color_rectangles(self.frame, book_bar_color, min_width, min_height, threshold=0.8, box=box)
        if not boxes:
            return 424 / 2160
        bar = boxes[0]
        self.draw_boxes(boxes=bar, color="red")
        return bar.y / self.height

    def _field_boss_target(self, serial_number):
        # F2 4.0.1, normalized to 1080p. Section breaks add ~68px to the
        # usual 153px pitch. A track click aligns the near edge of the thumb.
        headers = sum(serial_number >= row for row in (2, 3, 5, 9, 16, 17))
        row_y = 357 + (serial_number - 1) * 153 + headers * 68

        def locate(frame):
            # None means this layout cannot use thumb-based navigation.
            # A pair of nulls means a recognized but ambiguous target.
            if frame is None:
                return None
            height, width = frame.shape[:2]
            if abs(width / height - 16 / 9) > .02:
                return None
            track = cv2.resize(frame[:, :, :3], (1920, 1080))[214:951, 1867:1871]
            bright = np.flatnonzero(track.min(axis=2).mean(axis=1) > 165)
            if not 120 <= len(bright) <= 129 or bright[-1] - bright[0] > len(bright) + 3:
                return None
            # Moving the thumb ~612px scrolls the list ~3555px.
            expected = row_y - bright[0] * 5.81
            if 240 <= expected <= 950:
                buttons = self.find_feature('boss_proceed', box=self.box_of_screen(.9113, .217, .9613, .881),
                                            threshold=.8, frame=frame)
                matches = [b for b in buttons if abs((b.y + b.height / 2) * 1080 / height - expected) < 53]
                if len(matches) == 1:
                    return matches[0], None
                if len(matches) > 1:
                    return None, None
            edge = bright[-1] if expected > 590 else bright[0]
            return None, float(np.clip(214 + edge + (expected - 590) / 5.81, 216, 950))

        frame = self.frame
        initial = locate(frame)
        if initial is None:
            # The original page is still intact, so normal paging is safe.
            return None
        button, destination = initial
        if destination is not None:
            self.click(BOOK_SCROLL_X, destination / 1080, move=True, after_sleep=.5)
            frame = self.frame
            button, _ = locate(frame) or (None, None)
        if button is not None:
            fresh = self.next_frame()
            confirmed, _ = locate(fresh) or (None, None)
            if confirmed is not None and frame.shape == fresh.shape and abs(button.y - confirmed.y) <= 3:
                return confirmed
        raise Exception(self.tr("can't find boss_proceed after scroll"))

    def _book_proceed_buttons(self, frame=None):
        buttons = self.find_feature('boss_proceed', box=self.box_of_screen(0.9113, 0.229, 0.9613, 0.861),
                                    threshold=0.8, frame=frame)
        return sorted(buttons, key=lambda button: button.y)

    def _first_scroll_target(self, serial_number, scroll_y, item_h):
        # The first scroll can leave row four at the bottom, or expose a row
        # beyond the requested one. Track the last visible title across frames.
        frame = self.frame
        if frame is None:
            return None
        buttons = self._book_proceed_buttons(frame)
        centers = [b.y + b.height // 2 for b in buttons]
        gaps = np.diff(centers)
        if serial_number == BOOK_VISIBLE_ROWS and len(buttons) == BOOK_VISIBLE_ROWS - 1:
            # F2 can show three rows separated by section headers. At 1080p
            # adjacent centers are ~153 or ~220 px apart. Reject missed rows.
            height = frame.shape[0]
            if not (0.31 <= centers[0] / height <= 0.40 and
                    np.all((gaps >= height * 0.13) & (gaps <= height * 0.215))):
                return None
            pitch = height * 0.17
        else:
            if len(buttons) < BOOK_VISIBLE_ROWS:
                return None
            pitch = float(np.median(gaps))
            if pitch < frame.shape[0] * 0.08 or np.any(abs(gaps - pitch) > pitch * 0.2):
                return None
        if serial_number <= len(buttons):
            return buttons[serial_number - 1]

        height, width = frame.shape[:2]
        left, right = int(width * 0.39), int(width * 0.68)
        radius = int(pitch * 0.32)
        anchor = centers[-1]
        title = frame[anchor - radius:anchor + radius, left:right].copy()
        for adjustment in (0, 0.55, 1.1):
            self.click(BOOK_SCROLL_X, min(scroll_y + adjustment * item_h, BOOK_SCROLL_BOTTOM), after_sleep=1)
            frame = self.frame
            if frame is None or frame.shape[:2] != (height, width):
                return None
            top = int(height * 0.19)
            strip = frame[top:anchor + radius, left:right]
            scores = cv2.matchTemplate(strip, title, cv2.TM_CCOEFF_NORMED)[:, 0]
            peak = int(scores.argmax())
            other_rows = np.abs(np.arange(len(scores)) - peak) > pitch / 2
            if scores[peak] < 0.8 or np.any(scores[other_rows] > scores[peak] - 0.05):
                return None
            expected = top + peak + radius + (serial_number - len(buttons)) * pitch
            matches = [b for b in self._book_proceed_buttons(frame)
                       if abs(b.y + b.height // 2 - expected) < pitch * 0.25]
            if len(matches) == 1:
                return matches[0]
        return None

    def click_on_book_target(self, serial_number: int, total_number: int, structure: list[int] = None):
        def get_cross_count(structure, sn):
            current_sum = 0
            cross_count = 0
            for s in structure:
                current_sum += s
                if sn > current_sum:
                    cross_count += 1
                else:
                    break
            return cross_count

        self.sleep(0.5)
        if not 1 <= serial_number <= total_number:
            raise IndexError(self.tr('Index out of range, max is {total_number}').format(total_number=total_number))
        header_h = 0.028  # calibrated header height (~40px @1440), replaces separator=0.01
        bar_top = self._find_book_scroll_top()
        cross = get_cross_count(structure, serial_number) if structure else 0
        headers = len(structure) - 1 if structure else 0
        item_h = (BOOK_SCROLL_BOTTOM - bar_top - headers * header_h) / total_number
        scroll_y = min(bar_top + item_h * serial_number + cross * header_h, BOOK_SCROLL_BOTTOM)
        target = None
        if structure is None and total_number == FIELD_BOSS_COUNT:
            target = self._field_boss_target(serial_number)
        if target is None and serial_number <= BOOK_VISIBLE_ROWS:
            buttons = self._book_proceed_buttons()
            if serial_number <= len(buttons):
                target = buttons[serial_number - 1]
        # If row four is below the fold, the last button after scrolling
        # can already belong to row five. Track the previous title instead.
        fourth_below_fold = serial_number == BOOK_VISIBLE_ROWS and not structure and target is None
        if target is None and (fourth_below_fold or (BOOK_VISIBLE_ROWS < serial_number <= BOOK_VISIBLE_ROWS + 2 and not cross)):
            target = self._first_scroll_target(serial_number, scroll_y, item_h)
            if target is None:
                logger.warning(f'click_on_book_target failed first-scroll verification: serial={serial_number}, total={total_number}, structure={structure}')
                raise Exception(self.tr("can't find boss_proceed after scroll"))
        if target is None:
            self.click(BOOK_SCROLL_X, scroll_y, after_sleep=1)
            buttons = self._book_proceed_buttons()
            if (serial_number > BOOK_VISIBLE_ROWS and structure and len(buttons) in (3, 4)
                    and buttons[-1].y / self.height < 0.73):
                self.click(BOOK_SCROLL_X, min(scroll_y + item_h * 0.55, BOOK_SCROLL_BOTTOM), after_sleep=1)
                buttons = self._book_proceed_buttons()
            if not buttons:
                raise Exception(self.tr("can't find boss_proceed"))
            target = buttons[-1]
        self.draw_boxes(boxes=target, color="red")
        self.click(target, after_sleep=1)
        return self._wait_book_destination(serial_number, structure)

    def _wait_book_destination(self, serial_number, structure):
        feature = self.wait_feature(['fast_travel_custom', 'gray_teleport', 'remove_custom', *TEAM_SCREEN_FEATURES],
                                    time_out=10, settle_time=0.5, raise_if_not_found=True)
        return self._book_click_result_is_team(feature)

    def _book_click_result_is_team(self, feature):
        """Disambiguate map screens whose top-right X also matches ``team_close``."""
        name = getattr(feature, 'name', '')
        if name not in TEAM_SCREEN_FEATURES:
            return False
        if name == 'team_start_challenge':
            return True
        if self._can_probe_attr('find_one'):
            for map_feat in ('fast_travel_custom', 'gray_teleport', 'remove_custom'):
                if self.find_one(map_feat):
                    return False
        if self._can_probe_attr('ocr'):
            btns = self.ocr(0.74, 0.84, 0.98, 0.97, name='book_dest_action') or []
            has_travel = any(_MAP_TRAVEL_BTN_RE.search(str(getattr(b, 'name', '') or '')) for b in btns)
            has_team = any(_SOLO_OR_TEAM_BTN_RE.search(str(getattr(b, 'name', '') or '')) for b in btns)
            if has_travel and not has_team:
                return False
        return True

    # 素材获取列表：名字列（含地区标题）和每行右侧「直接挑战/前往」按钮所在的竖条
    BOOK_NAME_BOX = (0.44, 0.19, 0.70, 0.90)
    BOOK_HEADER_AND_NAME_BOX = (0.36, 0.19, 0.70, 0.90)
    BOOK_BUTTON_BOX = (0.9113, 0.229, 0.9613, 0.861)
    BOOK_RIGHT_BUTTON_BOX = (0.86, 0.19, 0.98, 0.90)
    # 名字框顶 → 同一行按钮顶，2K 实测 0.023~0.026；地区标题到下一行按钮 ≥0.09
    BOOK_ROW_BUTTON_DY = (0.0, 0.06)
    BOOK_ACTION_DY = (-0.015, 0.065)
    # 滚轮 1 格约 0.0244 屏高，一行 Boss 约 0.142；10 格 ≈1.7 行，一屏 4~5 行，翻页不会漏行
    BOOK_SCROLL_TICKS = 10
    _DIRECT_CHALLENGE_BTN_RE = re.compile(r'直接挑[战戰]|Direct\s*Challenge', re.IGNORECASE)
    _PROCEED_ONLY_BTN_RE = re.compile(r'^\s*(?:前往|Proceed|追[踪蹤]|Track)\s*$', re.IGNORECASE)

    def _read_book_rows(self):
        """当前画面列表里的行，从上往下 [(OCR 名字, 名字 y 占比, 同一行按钮或 None, 是否梦魇聚落)] 和全部按钮。"""
        texts = sorted(self.ocr(*self.BOOK_NAME_BOX, name='boss_book_names') or [], key=lambda b: b.y)
        btns = self.find_feature('boss_proceed', box=self.box_of_screen(*self.BOOK_BUTTON_BOX), threshold=0.8)
        cjk_only = self.game_lang == 'zh_CN'
        lo, hi = self.BOOK_ROW_BUTTON_DY
        progress = [t.y / self.height for t in texts if BossBook.is_progress_text(t.name)]
        rows = []
        for t in texts:
            if not BossBook.is_candidate_text(t.name, cjk_only):
                continue
            ty = t.y / self.height
            btn = next((b for b in btns if lo <= b.y / self.height - ty <= hi), None)
            nest = '聚落' in t.name or any(0.03 <= py - ty <= 0.10 for py in progress)
            rows.append((t.name, ty, btn, nest))
        return rows, btns

    @staticmethod
    def _match_region_header(name, region_names):
        if not name or not region_names:
            return None
        norm_name = BossBook.norm(name)
        if not norm_name:
            return None
        for region in region_names:
            norm_region = BossBook.norm(region)
            if not norm_region:
                continue
            if norm_name == norm_region or norm_region in norm_name or norm_name in norm_region:
                return region
        return None

    def _scan_book_rows_with_actions(self, region_names=()):
        """读取当前 F2 素材获取页的行、右侧「直接挑战/前往」状态与地区折叠标题。"""
        texts = sorted(
            self.ocr(*self.BOOK_HEADER_AND_NAME_BOX, name='boss_book_names') or [],
            key=lambda b: b.y,
        )
        btns = []
        if self._can_probe_attr('find_feature'):
            btns = self.find_feature('boss_proceed', box=self.box_of_screen(*self.BOOK_BUTTON_BOX), threshold=0.8) or []
        action_boxes = self.ocr(*self.BOOK_RIGHT_BUTTON_BOX, name='boss_book_actions') or []
        cjk_only = getattr(self, 'game_lang', 'zh_CN') == 'zh_CN'
        btn_lo, btn_hi = self.BOOK_ROW_BUTTON_DY
        act_lo, act_hi = self.BOOK_ACTION_DY
        progress = [t.y / self.height for t in texts if BossBook.is_progress_text(t.name)]
        rows = []
        for t in texts:
            if not BossBook.is_candidate_text(t.name, cjk_only):
                continue
            ty = t.y / self.height
            btn = next((b for b in btns if btn_lo <= b.y / self.height - ty <= btn_hi), None)
            act = next((a for a in action_boxes if act_lo <= a.y / self.height - ty <= act_hi), None)
            act_text = str(getattr(act, 'name', '') or '').strip()
            if act is not None:
                if self._DIRECT_CHALLENGE_BTN_RE.search(act_text):
                    direct = True
                    if btn is None:
                        btn = act
                elif self._PROCEED_ONLY_BTN_RE.search(act_text):
                    direct = False
                else:
                    direct = None
            else:
                direct = None
            nest = '聚落' in t.name or any(0.03 <= py - ty <= 0.10 for py in progress)
            matched_region = self._match_region_header(t.name, region_names) if btn is None and direct is None else None
            rows.append({
                'name': t.name,
                'box': t,
                'y': ty,
                'btn': btn,
                'action_text': act_text,
                'direct': direct,
                'nest': nest,
                'region': matched_region,
            })
        return rows, btns, action_boxes

    @staticmethod
    def _row_matches_any_target(row_name, target_names):
        if not target_names:
            return True
        norm_row = BossBook.norm(row_name)
        for target in target_names:
            if BossBook.same_name(row_name, target):
                return True
            norm_target = BossBook.norm(target)
            if norm_target and (norm_target in norm_row or norm_row in norm_target):
                return True
        return False

    def _reopen_book_category_after_map(self, category):
        try:
            self.ensure_main()
        except Exception:
            try:
                self.send_key('esc', after_sleep=0.8)
            except Exception:
                pass
        self.openF2Book('gray_book_boss')
        self.open_boss_book(category)

    def click_latest_direct_challenge_in_book(self, category, target_names=(), region_names=(),
                                              max_pages=30, excluded_names=None):
        """从上往下寻找最新且可直接挑战（非仅「前往」/未开图）的副本并点击。"""
        from src.task.DomainTask import DomainNotFoundException
        self.sleep(0.5)
        excluded = set(excluded_names or ())
        clicked_headers = set()
        category_retried = False
        last_sig = None
        for page in range(max_pages):
            self.next_frame()
            rows, btns, action_boxes = self._scan_book_rows_with_actions(region_names=region_names)
            wrong_category_row = None
            if category == 'wuyin':
                for row in rows:
                    if not row['region'] and not row['nest'] and _SIMULATION_ROW_RE.search(str(row.get('name', ''))):
                        wrong_category_row = row
                        break
            if wrong_category_row is not None:
                if not category_retried:
                    category_retried = True
                    self.log_warning(
                        f'boss book: expected wuyin but saw {wrong_category_row["name"]}; reopening category'
                    )
                    self.open_boss_book('wuyin')
                    last_sig = None
                    continue
                self._save_error_screenshot('boss_book_wrong_category_wuyin')
                raise DomainNotFoundException(
                    f'Boss book remained on non-wuyin category (saw {wrong_category_row["name"]})'
                )
            for row in rows:
                if row['region'] or row['nest']:
                    continue
                norm_name = BossBook.norm(row['name'])
                if norm_name in excluded:
                    continue
                if row['direct'] is False:
                    continue
                if row['btn'] is None:
                    continue
                if not self._row_matches_any_target(row['name'], target_names):
                    continue
                self.log_info(self.tr('boss book: direct challenge {name}').format(name=row['name']))
                self.draw_boxes(boxes=row['btn'], color='red')
                self.click(row['btn'], after_sleep=1)
                is_team = self.wait_after_book_click()
                if is_team:
                    return row['name']
                excluded.add(norm_name)
                self.log_warning(self.tr('boss book: {name} is not directly challengeable, checking older options').format(
                    name=row['name']))
                self._reopen_book_category_after_map(category)
                last_sig = None
                break
            else:
                # 当前页没有可直接挑战的目标时，若有未展开的折叠地区标题（下方紧邻下一个地区标题或无子行）则先点击展开
                collapsed_header = None
                for idx, row in enumerate(rows):
                    if not row['region'] or row['region'] in clicked_headers:
                        continue
                    has_child = False
                    for nxt in rows[idx + 1:]:
                        if nxt['region']:
                            break
                        if nxt['btn'] is not None or nxt['direct'] is not None:
                            has_child = True
                            break
                    if not has_child:
                        collapsed_header = row
                        break
                if collapsed_header is not None:
                    clicked_headers.add(collapsed_header['region'])
                    self.log_info(self.tr('boss book: expanding region {region}').format(
                        region=collapsed_header['region']))
                    self.click_box(collapsed_header['box'], after_sleep=0.6)
                    continue
                sig = (
                    tuple((BossBook.norm(r['name']), round(r['y'], 2), r['direct']) for r in rows),
                    tuple(round(b.y / self.height, 2) for b in btns),
                    len(action_boxes),
                )
                if page > 0 and sig == last_sig:
                    break
                last_sig = sig
                self._scroll_book_page_down()
        raise DomainNotFoundException(
            self.tr('No directly challengeable domain found in {category}').format(category=category))

    def click_region_domain_in_book(self, category, region, serial_number, total_number, structure,
                                    child_offset=0, target_names=(), region_names=(), max_pages=10):
        """在 F2 素材获取页定位指定地区/副本行并确认可「直接挑战」。

        优先通过 OCR 识别地区折叠栏与「直接挑战/前往」状态；未开图（显示「前往」
        或打开地图而非队伍页）时抛出 DomainNotFoundException 触发地区回退。
        未挂载 OCR（如轻量单元测试）时回退到 click_on_book_target 并校验 is_team。
        """
        from src.task.DomainTask import DomainNotFoundException
        if self._can_probe_attr('ocr') and self._can_probe_attr('scroll_relative'):
            self.sleep(0.5)
            clicked_headers = set()
            last_sig = None
            for page in range(max_pages):
                self.next_frame()
                rows, btns, action_boxes = self._scan_book_rows_with_actions(region_names=region_names)
                if not rows and not btns and not action_boxes:
                    break
                target_row = None
                if target_names:
                    for row in rows:
                        if row['region'] or row['nest']:
                            continue
                        if self._row_matches_any_target(row['name'], target_names):
                            target_row = row
                            break
                if target_row is None and region:
                    for idx, row in enumerate(rows):
                        if row['region'] != region:
                            continue
                        children = []
                        for nxt in rows[idx + 1:]:
                            if nxt['region']:
                                break
                            if nxt['btn'] is not None or nxt['direct'] is not None:
                                children.append(nxt)
                        if not children and region not in clicked_headers:
                            clicked_headers.add(region)
                            self.log_info(self.tr('boss book: expanding region {region}').format(region=region))
                            self.click_box(row['box'], after_sleep=0.6)
                            target_row = 'retry'
                            break
                        if 0 <= child_offset < len(children):
                            target_row = children[child_offset]
                            break
                if target_row == 'retry':
                    continue
                if target_row is not None:
                    if target_row['direct'] is False or target_row['btn'] is None:
                        raise DomainNotFoundException(
                            f'{region} / {target_row["name"]}: not directly challengeable')
                    self.draw_boxes(boxes=target_row['btn'], color='red')
                    self.click(target_row['btn'], after_sleep=1)
                    is_team = self.wait_after_book_click()
                    if not is_team:
                        raise DomainNotFoundException(
                            f'{region} / {target_row["name"]}: not directly challengeable')
                    return True
                # 若当前页顶部有尚未展开的其他折叠地区，先跳过；只向下滚动寻找目标地区
                sig = (
                    tuple((BossBook.norm(r['name']), round(r['y'], 2), r['direct']) for r in rows),
                    tuple(round(b.y / self.height, 2) for b in btns),
                    len(action_boxes),
                )
                if page > 0 and sig == last_sig:
                    break
                last_sig = sig
                self.scroll_relative(0.65, 0.6, -self.BOOK_SCROLL_TICKS)
                self.sleep(0.6)
        is_team = self.click_on_book_target(serial_number, total_number, structure)
        if not is_team:
            raise DomainNotFoundException(f'{region}: not directly challengeable')
        return True

    @staticmethod
    def _pick_book_row(rows, category, target, serial, seen, nests):
        """本页能点的目标行 (名字, 按钮)，没有返回 None。

        target 非空按名字匹配；serial 模式下先用序号换算出的名字匹配（抗
        OCR 漏读/乱序），匹配不到才回退到「数第 N 个有按钮的行」。
        """
        want_name = target or BossBook.serial_target(category, serial)
        if want_name:
            others = [n for n in BossBook.known_names(category) if not BossBook.same_name(n, want_name)]
            best = None
            for name, _, btn, _ in rows:
                d = BossBook.match_distance(name, want_name)
                if d is None or (d > 0 and BossBook.nearer_to_other(name, d, others)):
                    continue
                if best is None or d < best[0]:
                    best = (d, name, btn)
            if best and best[2] is not None:
                return best[1], best[2]
            # 明确指定了名字就只认名字；serial 换算的名字没匹配到则回退数行
            if target:
                return None
        eligible = [s for s in seen if not (category == 'mengyan' and BossBook.norm(s) in nests)]
        if serial < 1 or len(eligible) < serial:
            return None
        want = eligible[serial - 1]
        for name, _, btn, _ in rows:
            if btn is not None and BossBook.same_name(name, want):
                return name, btn
        return None

    def _learn_book_names(self, category, seen, reads, nests):
        """学新 Boss 名: 只认读到 2 次的, 防 OCR 错字进下拉框。"""
        observed = [n for n in seen if BossBook.norm(n) not in nests and reads.get(BossBook.norm(n), 0) >= 2]
        new = BossBook.learn_names(category, observed)
        if new:
            self.log_info(self.tr('boss book: learned new names: {names}').format(
                names='、'.join(new)))

    BOOK_BAR_X = 2491.5 / 2560
    BOOK_BAR_END = 1277 / 1440
    BOOK_BAR_LAST = 1268 / 1440
    BOOK_BAR_SLACK = 8 / 1440  # 滑块离头尾不到这么多就算到头

    def _book_bar(self):
        """列表滚动条 (top, bottom, track_top)（屏高占比），认不出返回 None。"""
        frame = getattr(self, 'frame', None)
        if frame is None:
            return None
        h, w = frame.shape[:2]

        def strip(x1, x2):
            part = frame[:int(self.BOOK_BAR_END * h), round(x1 * w / 2560):round(x2 * w / 2560), :3]
            return part.astype(np.float32).mean(axis=(1, 2))

        middle, side = strip(2490, 2494), np.minimum(strip(2480, 2485), strip(2499, 2504))
        thumb = (middle > 200) & (middle < 232) & (middle - side > 25)
        edges = np.flatnonzero(np.diff(np.concatenate(([0], thumb.astype(np.int8), [0]))))
        if not len(edges):
            return None
        top, bottom = max(zip(edges[::2], edges[1::2]), key=lambda r: r[1] - r[0])
        if bottom - top < 0.015 * h:
            return None
        track, y = top, top
        while y > 0 and track - y < 3:
            y -= 1
            if side[y] - middle[y] > 8:
                track = y
        return (float(top / h), float(bottom / h), float(track / h))

    def _book_bar_target(self, up=False):
        """翻一页该点滚动条的哪儿（屏高占比）；认不出滚动条或已到头返回 None。"""
        bar = self._book_bar()
        if bar is None:
            return None
        top, bottom, track_top = bar
        if up:
            return track_top + 0.002 if top - track_top > self.BOOK_BAR_SLACK else None
        if self.BOOK_BAR_END - bottom <= self.BOOK_BAR_SLACK:
            return None
        return min(bottom + (bottom - top) * 0.85, self.BOOK_BAR_LAST)

    def _scroll_book_page_down(self):
        """优先点滚动条翻页（后台滚轮不看真实鼠标时更稳），认不出滚动条才回退滚轮。"""
        target_y = self._book_bar_target(up=False)
        if target_y is not None:
            self.click_relative(self.BOOK_BAR_X, target_y, after_sleep=0.6)
        else:
            self.scroll_relative(0.65, 0.6, -self.BOOK_SCROLL_TICKS)
            self.sleep(0.6)

    def click_book_target_by_name(self, category, target='', serial=0, max_pages=30):
        """在已打开的素材获取分类里找 Boss，点它那一行的「直接挑战/前往」，返回点到的 OCR 名字。

        target 非空按名字模糊匹配（容 OCR 错 1 个字）；为空时把 serial 换算成
        序号对应的名字优先匹配，匹配不到再回退数第 serial 个有按钮的行。
        只用滚轮往下翻、每页 OCR，不依赖列表总数和滚动条位置，游戏新加 Boss 不会点歪。
        """
        self.sleep(0.5)
        seen = []
        nests = set()
        reads = {}
        last_sig = None
        for page in range(max_pages):
            self.next_frame()
            rows, btns = self._read_book_rows()
            frames = [rows]
            if page == 0:
                self.sleep(0.3)
                self.next_frame()
                frames.append(self._read_book_rows()[0])
            for frame_rows in frames:
                for name, _, btn, nest in frame_rows:
                    if btn is None:
                        continue
                    key = BossBook.norm(name)
                    if nest:
                        nests.add(key)
                    reads[key] = reads.get(key, 0) + 1
                    if not any(BossBook.same_name(name, s) for s in seen):
                        seen.append(name)
            hit = self._pick_book_row(rows, category, target, serial, seen, nests)
            if hit:
                name, btn = hit
                self._learn_book_names(category, seen, reads, nests)
                self.log_info(self.tr('boss book: clicked {name}').format(name=name))
                self.draw_boxes(boxes=btn, color="red")
                self.click(btn, after_sleep=1)
                return name
            sig = tuple(round(b.y / self.height, 2) for b in btns)
            if page > 0 and sig == last_sig:
                break
            last_sig = sig
            self._scroll_book_page_down()
        self._learn_book_names(category, seen, reads, nests)
        names = '、'.join(seen)
        wanted = target if target else f'#{serial}'
        raise Exception(self.tr('boss book: {wanted} not found, list has: {names}').format(
            wanted=wanted, names=names))

    # 剧情「提前到达目标位置可能影响剧情体验，是否确认前往？」二次确认弹窗。
    # 从图鉴点「直接挑战/前往」后，若剧情尚未解锁到该位置，游戏会弹这个框；
    # 不点「确认」就进不了队伍/传送界面，wait_after_book_click 会白白超时。
    _EARLY_ARRIVAL_TEXT = re.compile(r'提前到达|确认前往|確認前往|影响剧情|影響劇情')
    _EARLY_ARRIVAL_CONFIRM = re.compile(r'^\s*(?:确认|確認|确定|確定|Confirm)\s*$', re.IGNORECASE)

    def handle_early_arrival_confirm(self):
        """处理剧情「提前到达目标位置…是否确认前往」弹窗。

        返回 True 表示本次确实检测到并处理了弹窗。只扫描屏幕中部区域，
        命中文案后在弹窗右半区找「确认」按钮点击；OCR 漏识按钮文字时
        用弹窗内右侧按钮的相对坐标兜底。供 wait_after_book_click 的
        pre_action 每次轮询调用，避免这类弹窗卡住传送流程。
        """
        # 弹窗居中，标题/正文大致落在中部；限定区域降低误判与 OCR 开销。
        dialog_box = self.box_of_screen(0.22, 0.28, 0.78, 0.72)
        hit = self.ocr(box=dialog_box, match=self._EARLY_ARRIVAL_TEXT)
        if not hit:
            return False

        self.log_info(self.tr('early-arrival confirm dialog detected, clicking confirm'))
        # 「确认」按钮在弹窗右半区（截图中取消在左、确认在右）。
        confirm_box = self.box_of_screen(0.50, 0.58, 0.78, 0.72)
        confirm = self.ocr(box=confirm_box, match=self._EARLY_ARRIVAL_CONFIRM)
        if confirm:
            self.click_box(confirm[-1])
        else:
            # OCR 偶发漏识：用右侧按钮中心兜底（相对整屏坐标）。
            self.click(0.66, 0.65)
        self.sleep(1)
        return True

    def wait_after_book_click(self):
        """点了「直接挑战/前往」之后：队伍界面返回 True，地图传送界面返回 False。"""
        feature = self.wait_feature(['fast_travel_custom', 'gray_teleport', 'remove_custom', *TEAM_SCREEN_FEATURES],
                                    time_out=10, settle_time=0.5, raise_if_not_found=True,
                                    pre_action=self.handle_early_arrival_confirm)
        return self._book_click_result_is_team(feature)

    def change_time_to_night(self):
        logger.info('change time to night')
        self.send_key("esc")
        self.sleep(1)
        self.click_relative(0.71, 0.96)
        self.sleep(2)
        self.click_relative(0.19, 0.14)
        self.sleep(1)

        # 调整时间到晚上
        for _ in range(3):
            self.click_relative(0.82, 0.53)
            self.sleep(1)

        self.click_relative(0.52, 0.90)
        self.sleep(6)
        self.send_key("esc")
        self.sleep(1)
        self.send_key("esc")
        self.sleep(1)

    def jump(self, after_sleep=0.01):
        self.send_key(self.key_config.get('Jump Key'), after_sleep=after_sleep)


book_bar_color = {
    "r": (190, 255),
    "g": (190, 255),
    "b": (190, 255),
}

echo_color = {
    'r': (200, 255),  # Red range
    'g': (150, 220),  # Green range
    'b': (130, 170)  # Blue range
}


def calculate_angle_clockwise(box1, box2):
    """
    Calculates angle (radians) from horizontal right to line (x1,y1)->(x2,y2).
    Positive clockwise, negative counter-clockwise.
    """
    x1, y1 = box1.center()
    x2, y2 = box2.center()
    dx = x2 - x1
    dy = y2 - y1
    # math.atan2(dy, dx) gives angle from positive x-axis, positive CCW.
    # Negate for positive CW convention.

    degree = math.degrees(math.atan2(dy, dx))
    if degree < 0:
        degree += 360
    return degree


lower_white = np.array([244, 244, 244], dtype=np.uint8)
lower_white_none_inclusive = np.array([240, 240, 240], dtype=np.uint8)
# 技能图标冷却时整体压暗, CD 数字从纯白降到约 137 灰度(半透明白)。
# 近白阈值(240)会把它们和背景一起抹掉, 于是 CD 读成 0、技能被误判为可用而空按。
# 120 既能取到这种灰白数字, 实测又不会把普通暗背景误判成文字。
lower_dim_text = np.array([120, 120, 120], dtype=np.uint8)
upper_white = np.array([255, 255, 255], dtype=np.uint8)
black = np.array([0, 0, 0], dtype=np.uint8)


def isolate_white_text_to_black(cv_image):
    """
    Converts pixels in the near-white range (244-255) to black,
    and all others to white.
    Args:
        cv_image: Input image (NumPy array, BGR).
    Returns:
        Black and white image (NumPy array), where matches are black.
    """
    match_mask = cv2.inRange(cv_image, black, lower_white_none_inclusive)
    output_image = cv2.cvtColor(match_mask, cv2.COLOR_GRAY2BGR)

    return output_image


def isolate_dim_text_to_black(cv_image):
    """CD 数字处于"冷却暗态"时的前处理。

    技能图标冷却时会被整体压暗, 数字化成约 137 灰度的半透明白;
    近白阈值(240)会把它们和背景一起抹掉, 于是 CD 读成 0、技能被误判为可用。
    这里把 >120 的像素当文字, 只用于近白阈值一个数字都读不到的情况。
    """
    match_mask = cv2.inRange(cv_image, black, lower_dim_text)
    output_image = cv2.cvtColor(match_mask, cv2.COLOR_GRAY2BGR)

    return output_image


def convert_bw(cv_image):
    match_mask = cv2.inRange(cv_image, lower_white, upper_white)
    output_image = cv2.cvtColor(match_mask, cv2.COLOR_GRAY2BGR)
    return output_image


lower_icon_white = np.array([210, 210, 210], dtype=np.uint8)
upper_icon_white = np.array([255, 255, 255], dtype=np.uint8)


def convert_dialog_icon(cv_image):
    match_mask = cv2.inRange(cv_image, lower_icon_white, upper_icon_white)
    output_image = cv2.cvtColor(match_mask, cv2.COLOR_GRAY2BGR)
    return output_image


def isolate_gua_strokes(image):
    """
    Keeps the white strokes of Buling's hexagram glyphs (卦象 艮/震) and drops the colored halo behind them.

    A pixel's minimum channel is only high when the pixel is close to white, and the top-hat keeps thin
    bright strokes while removing the smooth glow, so plain and highlighted glyphs look the same.

    Args:
        image (np.array): The input BGR image from OpenCV.

    Returns:
        np.array: Single channel 8-bit stroke map.
    """
    gray = image.min(axis=2) if image.ndim == 3 else image
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    return cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, kernel)


def binarize_for_matching(image, threshold=244):
    """
    Converts a colored image to a binary image based on a brightness threshold.

    The rule is: pixels with a value of 240-255 become pure white (255),
    and all other pixels become pure black (0).

    Args:
        image (np.array): The input BGR image from OpenCV.

    Returns:
        np.array: The resulting binary image (single channel, 8-bit).
    """
    # Convert the image to grayscale for a single brightness value per pixel.
    # This is more robust than checking individual R, G, B channels.

    gray_image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

    # Apply the binary threshold.
    # Pixels > 239 will be set to 255 (white).
    # Pixels <= 239 will be set to 0 (black).
    # cv2.THRESH_BINARY is the type of thresholding we want.
    _, binary_image = cv2.threshold(gray_image, threshold, 255, cv2.THRESH_BINARY)
    return binary_image
