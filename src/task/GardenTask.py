import re
import time

import numpy as np

from Mon import Logger, run_task
from config import config
from src.Labels import Labels
from src.task.BaseWWTask import BaseWWTask
from src.task.WWOneTimeTask import WWOneTimeTask
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)


def _is_frame_changed(prev_thumb, curr_thumb, pixel_threshold=12, ratio_threshold=0.005):
    """比较两帧缩略图中显著变化像素占比，避免局部棋盘动画被全屏均值摊薄导致误判。"""
    if prev_thumb is None or curr_thumb is None:
        return True
    if prev_thumb.shape != curr_thumb.shape:
        return True
    diff = np.abs(curr_thumb.astype(np.int16) - prev_thumb.astype(np.int16))
    pixel_diff = np.max(diff, axis=2) if diff.ndim == 3 else diff
    changed_ratio = float(np.mean(pixel_diff > pixel_threshold))
    return changed_ratio >= ratio_threshold


class GardenTask(WWOneTimeTask, BaseWWTask):
    GARDEN_TARGET_POINTS = 6000
    GARDEN_LABEL = re.compile(r'(?:本[周週])?[游遊][历歷]值|Weekly\s*(?:Points|Progress)', re.I)
    GARDEN_CAP = re.compile(r'已[达達]到?上限|Limit\s*Reached', re.I)
    OVERALL_TIMEOUT_SECONDS = 4500
    NO_UI_TIMEOUT_SECONDS = 90
    SCREEN_STAGNANT_TIMEOUT_SECONDS = 90
    SCREEN_PIXEL_DIFF_THRESHOLD = 12
    SCREEN_CHANGED_RATIO_THRESHOLD = 0.005
    MAX_STALL_RECOVERIES = 3
    MAX_SPEED_CLICK_ATTEMPTS = 3
    _GARDEN_CAP_REACHED_RE = re.compile(
        r'(?:已\s*达\s*到?\s*上\s*限|已\s*達\s*到?\s*上\s*限|达\s*到\s*上\s*限|達\s*到\s*上\s*限'
        r'|limit\s*reached|reached\s*(?:the\s*)?(?:weekly\s*)?limit|max\s*limit'
        r'|上限に達|上限到達|상한\s*도달|최대\s*도달)',
        re.IGNORECASE,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "🎡 自动周常乐园"
        self.icon = task_icon('garden')
        self.group_name = 'Daily Activities'
        self.group_icon = task_icon('category-daily')
        self.description = "Detect and click garden actions until the task is stopped."
        self.garden_features = [
            label.value for label in Labels
            if label.value.startswith("garden_")
        ]
        self.garden_priority_features = [
            "garden_get_skip",
            "garden_not_interested_confirm",
        ]

    def run(self):
        WWOneTimeTask.run(self)
        self.ensure_main()
        self.open_garden_weekly_page()
        if self.is_weekly_garden_completed():
            self.log_info(self.tr('Garden task completed; limit reached'), notify=True)
            self._record_profile_weekly_garden(True)
            return
        self.click(0.246, 0.486, after_sleep=1)
        last_activity = time.monotonic()
        last_screen_change = last_activity
        anchor_frame = self._sample_frame_thumb()
        stall_recoveries = 0
        self._max_speed_failed = False
        overall_deadline = last_activity + self.OVERALL_TIMEOUT_SECONDS  # 最多运行 75 分钟，防止异常界面永久死循环
        while True:
            now = time.monotonic()
            if now > overall_deadline:
                done = self._try_exit_garden_on_abort()
                self.ensure_main(time_out=60)
                if done:
                    break
                raise RuntimeError(self.tr('Garden task timed out after 75 minutes'))
            curr_thumb = self._sample_frame_thumb()
            if anchor_frame is None:
                anchor_frame = curr_thumb
                last_screen_change = now
            elif _is_frame_changed(
                anchor_frame,
                curr_thumb,
                self.SCREEN_PIXEL_DIFF_THRESHOLD,
                self.SCREEN_CHANGED_RATIO_THRESHOLD,
            ):
                anchor_frame = curr_thumb
                last_screen_change = now
            self.sleep(0.1)
            target = self.find_best_garden_feature()
            self.sleep(0.2)
            if target:
                last_activity = time.monotonic()
                self.info_set("current task", target.name)
                if target.name == 'garden_get_skip':
                    self.sleep(1)
                    self.log_info(self.tr('click garden_get_confirm'))
                    if gold := self.find_one('garden_get_gold', horizontal_variance=0.9):
                        self.click(gold, after_sleep=1)
                    elif purple := self.find_one('garden_get_purple', horizontal_variance=0.9):
                        self.click(purple, after_sleep=1)
                    else:
                        self.click(0.5, 0.2, after_sleep=1)
                    self.click(self.get_box_by_name('garden_get_confirm_gray'), after_sleep=1)
                elif target.name == 'garden_not_interested':
                    not_interested = self.find_feature('garden_not_interested', vertical_variance=0.4)
                    self.click(not_interested[-1], after_sleep=1)
                    self.click(self.get_box_by_name('garden_not_interested_confirm'), after_sleep=1)
                else:
                    if target.name == 'garden_start_game':
                        # At Garden Entrance, choose blessing1
                        self._choose_first_blessing()
                        self._max_speed_failed = False
                    elif target.name == 'garden_next_day':
                        self._ensure_garden_max_speed()
                    self.log_info(self.tr('click {name} {confidence:.3f}').format(name=target.name, confidence=target.confidence))
                    self.click(target, after_sleep=1)
                stall_reason = None
                if time.monotonic() - last_screen_change > self.SCREEN_STAGNANT_TIMEOUT_SECONDS:
                    stall_reason = self.tr('Garden screen unchanged for 90s')
            else:
                garden_restart = self.find_one('a_garden_restart')
                garden_back = self.find_one('a_garden_back')
                if garden_restart and garden_back:
                    last_activity = time.monotonic()
                    # 避免因点击太快，导致[挑战失败]页面中点击[返回主页]失败
                    self.sleep(2)
                    texts = self.ocr(0.373, 0.346, 0.859, 0.615)
                    self.log_info(self.tr('Garden finished: {texts}').format(texts=texts))
                    if self.is_garden_done(texts):
                        self.click(garden_back, after_sleep=1)
                        if self.wait_feature('garden_start_game', settle_time=1, time_out=5):
                            self.back(after_sleep=1)
                        if self.wait_book('gray_book_quest', time_out=30):
                            self.click(0.927, 0.893, after_sleep=2)
                            self.click(0.927, 0.893, after_sleep=1)
                        self._record_profile_weekly_garden(True)
                        break
                    else:
                        self.click(garden_restart, after_sleep=1)
                        self._max_speed_failed = False
                    stall_reason = None
                else:
                    now = time.monotonic()
                    if now - last_screen_change > self.SCREEN_STAGNANT_TIMEOUT_SECONDS:
                        stall_reason = self.tr('Garden screen unchanged for 90s')
                    elif now - last_activity > self.NO_UI_TIMEOUT_SECONDS:
                        stall_reason = self.tr('Garden task stalled with no recognizable UI for 90s')
                    else:
                        stall_reason = None
            if stall_reason:
                if hasattr(self, '_handle_disconnect_popup') and self._handle_disconnect_popup():
                    last_activity = time.monotonic()
                    last_screen_change = last_activity
                    anchor_frame = None
                    continue
                outcome = self._recover_from_stall(stall_reason, stall_recoveries, overall_deadline)
                if outcome == 'completed':
                    break
                if outcome == 'resumed':
                    stall_recoveries += 1
                    self._max_speed_failed = False
                    last_activity = time.monotonic()
                    last_screen_change = last_activity
                    anchor_frame = None
                    continue
                raise RuntimeError(stall_reason)
            self.sleep(0.2)
        self.log_info(self.tr('Garden task completed; limit reached'), notify=True)

    def open_garden_weekly_page(self):
        self.openF2Book('gray_book_quest')
        self.sleep(1)
        self.click(0.343, 0.129, after_sleep=1)
        self.click(0.927, 0.893, after_sleep=3)
        self.click(0.927, 0.893, after_sleep=2)

    def is_weekly_garden_completed(self):
        current = self.ocr(0.102, 0.793, 0.284, 0.956)
        self.log_info(self.tr('Garden current: {current}').format(current=current))
        return self.is_garden_done(current, guide=True)

    def is_garden_done(self, texts, *, guide=False):
        done = self._garden_status(texts, guide=guide)
        if done is None:
            raise RuntimeError(self.tr('Failed to read {label}. Stopped. Check the game screen and retry.').format(
                label=self.tr('Check Weekly Garden')))
        return done

    @staticmethod
    def _garden_pair_matches(a, b, *, stacked, wide):
        if not hasattr(a, 'x') or not hasattr(b, 'x'):
            return True  # Text-only observations have no layout.
        height = max(a.height, b.height)
        overlap = min(a.y + a.height, b.y + b.height) - max(a.y, b.y)
        if overlap >= min(a.height, b.height) / 2:
            return a.x < b.x and (wide or b.x <= a.x + a.width + height)
        # Only the guide puts a label below its value. The two must share a column.
        return (stacked and a.y < b.y <= a.y + a.height + height
                and max(a.x, b.x) < min(a.x + a.width, b.x + b.width))

    @classmethod
    def _garden_status(cls, texts, *, guide=False):
        """Only a confirmed score can authorize a run or restart. This says nothing about claimed rewards."""
        boxes = list(texts or ())
        parts = [str(getattr(box, 'name', box)).strip().replace('／', '/') for box in boxes]
        # OCR may split the fraction at the slash. Never join numbers across rows.
        for i in range(1, len(parts)):
            split = parts[i - 1].endswith('/') or parts[i].startswith('/')
            if guide or split or cls.GARDEN_LABEL.fullmatch(parts[i - 1].rstrip(' :：')):
                if not cls._garden_pair_matches(boxes[i - 1], boxes[i],
                                                stacked=guide and not split, wide=not guide and not split):
                    return None

        text = re.sub(r'\s*/\s*', '/', ' '.join(parts)).strip()
        fields = cls.GARDEN_LABEL.split(text)
        if len(fields) > 2 or text.count('/') > 1:
            return None
        if len(fields) == 2:
            before, after = (field.strip(' :：') for field in fields)
            # The results screen has other statistics before the weekly points row.
            if before and after and (guide or '/' in before or cls.GARDEN_CAP.search(before)
                                     or re.fullmatch(r'[\d., +\-]+', before)):
                return None
            text = after or before
            if cls.GARDEN_CAP.fullmatch(text):
                return True

        # The guide shows a score above its label. A bare 6000 can be the last reward threshold.
        suffix = rf'/{cls.GARDEN_TARGET_POINTS}'
        if guide and len(fields) == 2:
            suffix = rf'(?:{suffix})?'
        score = re.fullmatch(rf'(0|[1-9][0-9]{{0,3}}){suffix}', text)
        if not score or int(score[1]) > cls.GARDEN_TARGET_POINTS:
            return None
        return int(score[1]) == cls.GARDEN_TARGET_POINTS

    def is_weekly_garden_progress_done(self, texts):
        if self.is_garden_done(texts):
            return True
        text = " ".join(str(getattr(box, "name", box)) for box in texts)
        # 入口页左下角仅显示当前游历值（如 [0, 游历值]、[2800, 游历值]、[6000, 游历值]），
        # 不带 "/6000" 分母；仅当文本不含分数斜杠时，才将独立的 >=6000 视为已满，
        # 避免把 "未知/6000" 中的分母误判为已完成。
        if re.search(r'[/／]', text):
            return False
        nums = re.findall(r'(?<!\d)(\d+)(?!\d)', text)
        return any(int(n) >= 6000 for n in nums)

    def _sample_frame_thumb(self):
        """采样当前帧为小尺寸缩略图，用于检测画面是否长时间静止。"""
        frame = getattr(self, 'frame', None)
        if frame is None:
            executor = getattr(self, 'executor', None)
            frame = getattr(executor, 'frame', None) if executor is not None else None
        if frame is None or not hasattr(frame, 'shape') or len(frame.shape) < 2:
            return None
        h, w = frame.shape[:2]
        if h <= 0 or w <= 0:
            return None
        step_y = max(1, h // 36)
        step_x = max(1, w // 64)
        return frame[::step_y, ::step_x].copy()

    def _exit_to_garden_entrance(self):
        """从暂停页、结算页或局内棋盘页结算并退回到游园入口页。"""
        if self.find_one('garden_start_game'):
            return True
        if not self._exit_garden_pause_screen():
            # 处于局内棋盘页时，先按 ESC 唤出暂停页，再点「结算并离开」
            self.back(after_sleep=1.5)
            if not self._exit_garden_pause_screen():
                # 若被提示框/遮罩拦截，先点击空白处再重试一次 ESC
                self.click(0.5, 0.2, after_sleep=1)
                self.back(after_sleep=1.5)
                self._exit_garden_pause_screen()
        # 点击「结算并离开」后会进入结算页，等待并点击返回按钮
        if garden_back := self.wait_feature('a_garden_back', time_out=8):
            self.click(garden_back, after_sleep=1.5)
        return bool(self.wait_feature('garden_start_game', time_out=5))

    def _claim_weekly_garden_rewards_and_check(self):
        """退出副本回到 F2 周常乐园页后，再次检查完成情况并领取奖励。"""
        if not self.wait_book('gray_book_quest', time_out=15):
            return False
        done = self.is_weekly_garden_completed()
        self.click(0.927, 0.893, after_sleep=2)
        self.click(0.927, 0.893, after_sleep=1)
        if done:
            self._record_profile_weekly_garden(True)
        return done

    def _try_exit_garden_on_abort(self):
        """异常/超时退出前结算并离开游园，退回 F2 页再次检查完成情况并领取奖励。"""
        try:
            if self._exit_to_garden_entrance():
                self.back(after_sleep=1)
            return self._claim_weekly_garden_rewards_and_check()
        except Exception:
            return False

    def _recover_from_stall(self, reason, stall_recoveries, overall_deadline):
        """卡死恢复：结算离开并确保回到大世界，未满 6000 时重新进入继续刷。"""
        self.log_warning(f'Garden stall detected ({reason}); recovering to open world')
        done = self._try_exit_garden_on_abort()
        self.ensure_main(time_out=60)
        if done:
            return 'completed'
        if stall_recoveries >= self.MAX_STALL_RECOVERIES or time.monotonic() > overall_deadline:
            return 'exhausted'
        self.open_garden_weekly_page()
        if self.is_weekly_garden_completed():
            self._record_profile_weekly_garden(True)
            return 'completed'
        self.click(0.246, 0.486, after_sleep=1)
        return 'resumed'

    def find_best_garden_feature(self):
        matches = []
        for feature_name in self.garden_features:
            if not self.feature_exists(feature_name):
                continue
            if feature_name == 'garden_get_confirm_gray' or feature_name == 'garden_not_interested_confirm':
                continue
            if feature_name == 'garden_not_interested':
                matches.extend(self.find_feature(feature_name, vertical_variance=0.4))
            else:
                matches.extend(self.find_feature(feature_name))
        for priority_feature in self.garden_priority_features:
            priority_matches = [
                match for match in matches
                if match.name == priority_feature
            ]
            if priority_matches:
                return max(priority_matches, key=lambda box: box.confidence)
        return max(matches, key=lambda box: box.confidence, default=None)

    def _choose_first_blessing(self):
        """At Garden Entrance, choose first blessing"""
        # click blessing botton
        self.click(965 / 1920, 860 / 1080, after_sleep=2)
        # choose blessing1(Add-on)
        self.click(700 / 1920, 666 / 1080, after_sleep=2)
        # confirm
        self.click(1600 / 1920, 900 / 1080, after_sleep=2)

    def _ensure_garden_max_speed(self):
        """确保游园棋盘已切换到 MAX 倍速；若已为 MAX 则不点击，最多尝试 3 次防死循环。"""
        if getattr(self, '_max_speed_failed', False):
            return False
        if self.find_one('the_garden_max'):
            return True
        box = None
        if hasattr(self, 'get_box_by_name'):
            try:
                box = self.get_box_by_name('the_garden_max')
            except Exception:
                box = None
        for _ in range(self.MAX_SPEED_CLICK_ATTEMPTS):
            if box is not None:
                self.click(box, after_sleep=0.4)
            else:
                self.click(1280 / 1920, 62 / 1080, after_sleep=0.4)
            if self.find_one('the_garden_max'):
                self.log_info(self.tr('Garden speed set to MAX'))
                return True
        self._max_speed_failed = True
        logger.warning(f'Garden MAX speed button not confirmed after {self.MAX_SPEED_CLICK_ATTEMPTS} clicks; skipping further speed clicks this run')
        return False


if __name__ == "__main__":
    run_task(config, task=GardenTask, debug=True)
