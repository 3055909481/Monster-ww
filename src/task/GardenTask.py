import re
import time


from Mon import Logger, run_task
from config import config
from src.Labels import Labels
from src.task.BaseWWTask import BaseWWTask
from src.task.WWOneTimeTask import WWOneTimeTask
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)


class GardenTask(WWOneTimeTask, BaseWWTask):
    GARDEN_TARGET_POINTS = re.compile('6000')
    OVERALL_TIMEOUT_SECONDS = 4500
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
        overall_deadline = last_activity + self.OVERALL_TIMEOUT_SECONDS  # 最多运行 75 分钟，防止异常界面永久死循环
        while True:
            now = time.monotonic()
            if now > overall_deadline:
                if self._try_exit_garden_on_abort():
                    break
                raise RuntimeError(self.tr('Garden task timed out after 75 minutes'))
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
                    continue
                elif target.name == 'garden_not_interested':
                    not_interested = self.find_feature('garden_not_interested', vertical_variance=0.4)
                    self.click(not_interested[-1], after_sleep=1)
                    self.click(self.get_box_by_name('garden_not_interested_confirm'), after_sleep=1)
                    continue
                elif target.name == 'garden_start_game':
                    # At Garden Entrance, choose blessing1
                    self._choose_first_blessing()
                self.log_info(self.tr('click {name} {confidence:.3f}').format(name=target.name, confidence=target.confidence))
                self.click(target, after_sleep=1)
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
                else:
                    if time.monotonic() - last_activity > 90:
                        if hasattr(self, '_handle_disconnect_popup') and self._handle_disconnect_popup():
                            last_activity = time.monotonic()
                            continue
                        if self._try_exit_garden_on_abort():
                            break
                        raise RuntimeError(self.tr('Garden task stalled with no recognizable UI for 90s'))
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
        return self.is_weekly_garden_progress_done(current)

    def is_garden_done(self, texts):
        text = " ".join(str(getattr(box, "name", box)) for box in texts)
        if GardenTask._GARDEN_CAP_REACHED_RE.search(text):
            return True
        # 分数缺失是未知，不是"已达上限"：旧逻辑用出现次数!=1 判定会在
        # OCR 漏读分数时误判已完成而漏做周常（xjtu 1.2.0 review fix）。
        scores = re.findall(r'(?<!\d)(\d+)\s*[/／]\s*6000(?!\d)', text)
        if scores:
            return any(int(score) >= 6000 for score in scores)
        # OCR 可能把当前分数与上限拆到不同框里
        return len(re.findall(r'(?<!\d)6000(?!\d)', text)) >= 2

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

    def _exit_to_garden_entrance(self):
        """从暂停页、结算页或局内棋盘页结算并退回到游园入口页。"""
        if self.find_one('garden_start_game'):
            return True
        if not self._exit_garden_pause_screen():
            # 处于局内棋盘页时，先按 ESC 唤出暂停页，再点「结算并离开」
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


if __name__ == "__main__":
    run_task(config, task=GardenTask, debug=True)
