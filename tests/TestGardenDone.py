"""P4 周常完成判定：分数>=6000 才算完成，缺失不误判。"""
import unittest
from src.task.GardenTask import GardenTask


class FakeTask:
    pass


class TestIsGardenDone(unittest.TestCase):

    def done(self, *names):
        return GardenTask.is_garden_done(FakeTask(), names)

    def test_score_reaches_cap(self):
        self.assertTrue(self.done('本周积分 6000/6000'))
        self.assertTrue(self.done('积分 6200／6000'))

    def test_score_below_cap(self):
        self.assertFalse(self.done('本周积分 3000/6000'))
        self.assertFalse(self.done('积分 100/6000'))

    def test_missing_score_is_not_done(self):
        # 只有一个 6000（分数缺失）不能判定完成
        self.assertFalse(self.done('6000'))
        self.assertFalse(self.done('未知/6000'))

    def test_split_boxes_done(self):
        # OCR 把当前与上限拆成两个框
        self.assertTrue(self.done('6000', '6000'))

    def test_no_numbers(self):
        self.assertFalse(self.done(''))
        self.assertFalse(self.done('积分'))

    def test_settlement_cap_reached_text(self):
        # 实机满上限后结算页不再显示 6000/6000，而是显示“本周游历值 已达到上限”
        self.assertTrue(self.done(
            '总天数', '21', '累计达到最高收益', '32676',
            '最大日收益', '翻316', '本周游历值', '已达到上限',
        ))
        self.assertTrue(self.done('本週遊歷值', '已達到上限'))
        self.assertTrue(self.done('Weekly Points', 'Limit Reached'))
        self.assertTrue(self.done('Reached weekly limit'))

    def test_settlement_highest_profit_not_false_positive(self):
        # “累计达到最高收益”在未满 6000 时也会出现，不能误判为已达上限
        self.assertFalse(self.done(
            '总天数', '26', '累计达到最高收益', '34884',
            '最大日收益', '477', '本周游历值', '1600/6000',
        ))
        self.assertFalse(self.done(
            '总天数', '31', '累计达到最高收益', '38037',
            '最大日收益', '702', '本周游历值', '4800/6000',
        ))

    def progress_done(self, *names):
        return GardenTask.is_weekly_garden_progress_done(GardenTask.__new__(GardenTask), names)

    def test_entry_page_progress(self):
        self.assertFalse(self.progress_done('0', '游历值'))
        self.assertFalse(self.progress_done('2800', '游历值'))
        self.assertTrue(self.progress_done('6000', '游历值'))
        self.assertTrue(self.progress_done('6000'))
        self.assertTrue(self.progress_done('已达到上限'))
        self.assertFalse(self.progress_done('未知/6000'))
        self.assertFalse(self.progress_done('3000/6000'))
        self.assertTrue(self.progress_done('6000/6000'))
        self.assertFalse(self.progress_done(''))
        self.assertFalse(self.progress_done('游历值'))


if __name__ == '__main__':
    unittest.main()
