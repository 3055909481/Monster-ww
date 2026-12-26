"""海墟/过图战斗中自动换队刷新 + CharFactory 跨队隔离测试(无头模式, 不起游戏)。"""
import os
import sys
import unittest
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.char import CharFactory
from src.char.BaseChar import BaseChar, CharType
from src.task.AutoCombatTask import AutoCombatTask
from src.task.BaseCombatTask import BaseCombatTask, TeamChangedException


class _DummyMatch:
    def __init__(self, name, confidence=0.95):
        self.name = name
        self.confidence = confidence


class _FakeScene:
    def __init__(self, in_team_val=True):
        self._in_team_val = in_team_val
        self.combat = None

    def in_team(self, _fun=None):
        return self._in_team_val

    def in_combat(self):
        return None

    def set_in_combat(self):
        self.combat = True
        return True

    def set_not_in_combat(self):
        self.combat = False
        return False

    def reset_abyss_start(self):
        pass


class _DummyChar(BaseChar):
    def do_perform(self):
        pass


def _make_char(task, idx, char_name, confidence=0.98, cls=_DummyChar):
    c = cls(task, idx, char_name=char_name, confidence=confidence, char_type=CharType.MAIN_DPS)
    c.logger = mock.MagicMock()
    c.is_current_char = (idx == 0)
    return c


class CharFactoryTest(unittest.TestCase):
    def test_get_char_by_pos_replaces_sticky_low_conf_char(self):
        task = mock.MagicMock()
        old_char = BaseChar(task, 0, char_name='char_denia', confidence=0.98)

        def fake_find_one(name, box=None, threshold=0.6):
            # 模拟旧逻辑 threshold=0.6 时误中 0.65, 提高到 0.85 后不命中
            if name == 'char_denia' and threshold <= 0.65:
                return _DummyMatch('char_denia', 0.65)
            return None

        task.find_one.side_effect = fake_find_one
        task.find_best_match_in_box.side_effect = (
            lambda box, names, threshold=0.6: _DummyMatch('char_hsin', 0.95)
            if 'char_hsin' in names else None
        )

        new_char = CharFactory.get_char_by_pos(task, box='box_char_1', index=0, old_char=old_char)
        self.assertEqual(new_char.char_name, 'char_hsin')
        self.assertEqual(type(new_char).__name__, 'Hsin')

    def test_apply_team_char_classes_does_not_leak_foreign_custom_state(self):
        class ForeignCustomMornye(BaseChar):
            pass

        class NewTeamMornye(BaseChar):
            pass

        task = mock.MagicMock()
        foreign = ForeignCustomMornye(task, 2, char_name='char_moning_new', confidence=0.95)
        foreign._stale_macro_flag = True

        # 验证 builtin -> custom 继承属性, 但 foreign custom -> new custom 不继承私有属性
        builtin_hsin_cls = CharFactory.char_dict['char_hsin']['cls']
        builtin_lily_cls = CharFactory.char_dict['char_lily']['cls']
        builtin_mornye_cls = CharFactory.char_dict['char_moning_new']['cls']

        builtin_c0 = builtin_hsin_cls(task, 0, char_name='char_hsin', confidence=0.96)
        builtin_c0._preserve_me = 123
        builtin_c1 = builtin_lily_cls(task, 1, char_name='char_lily', confidence=0.96)

        with mock.patch.object(
            CharFactory,
            'load_team_char_class',
            side_effect=lambda bcls, team, folder=None: NewTeamMornye if bcls is builtin_mornye_cls else bcls,
        ):
            out = CharFactory.apply_team_char_classes(task, [builtin_c0, builtin_c1, foreign])

        self.assertIs(type(out[2]), NewTeamMornye)
        self.assertFalse(hasattr(out[2], '_stale_macro_flag'))

    def test_apply_team_char_classes_preserves_state_on_same_team_hot_reload(self):
        from src.char.CustomCharLoader import get_team_key, normalize_team

        task = mock.MagicMock()
        builtin_hsin_cls = CharFactory.char_dict['char_hsin']['cls']
        builtin_lily_cls = CharFactory.char_dict['char_lily']['cls']
        builtin_mornye_cls = CharFactory.char_dict['char_moning_new']['cls']
        team = normalize_team([builtin_hsin_cls, builtin_lily_cls, builtin_mornye_cls])
        same_mod = f'appruntime_team_{get_team_key(team)}_Mornye_100'

        OldCustomMornye = type('Mornye', (BaseChar,), {'__module__': same_mod})
        NewCustomMornye = type('Mornye', (BaseChar,), {'__module__': f'appruntime_team_{get_team_key(team)}_Mornye_200'})

        old_c2 = OldCustomMornye(task, 2, char_name='char_moning_new', confidence=0.95)
        old_c2.is_current_char = True
        old_c2.last_switch_time = 123.5
        c0 = builtin_hsin_cls(task, 0, char_name='char_hsin', confidence=0.96)
        c1 = builtin_lily_cls(task, 1, char_name='char_lily', confidence=0.96)

        with mock.patch.object(
            CharFactory,
            'load_team_char_class',
            side_effect=lambda bcls, _t, folder=None: NewCustomMornye if bcls is builtin_mornye_cls else bcls,
        ):
            out = CharFactory.apply_team_char_classes(task, [c0, c1, old_c2])

        self.assertIs(type(out[2]), NewCustomMornye)
        self.assertTrue(out[2].is_current_char)
        self.assertEqual(out[2].last_switch_time, 123.5)

    def test_apply_team_char_classes_preserves_state_when_reverting_to_builtin(self):
        from src.char.CustomCharLoader import get_team_key, normalize_team

        task = mock.MagicMock()
        builtin_hsin_cls = CharFactory.char_dict['char_hsin']['cls']
        builtin_lily_cls = CharFactory.char_dict['char_lily']['cls']
        builtin_mornye_cls = CharFactory.char_dict['char_moning_new']['cls']
        team = normalize_team([builtin_hsin_cls, builtin_lily_cls, builtin_mornye_cls])
        same_mod = f'appruntime_team_{get_team_key(team)}_Mornye_100'

        OldCustomMornye = type('Mornye', (BaseChar,), {'__module__': same_mod})
        old_c2 = OldCustomMornye(task, 2, char_name='char_moning_new', confidence=0.95)
        old_c2.is_current_char = True
        c0 = builtin_hsin_cls(task, 0, char_name='char_hsin', confidence=0.96)
        c1 = builtin_lily_cls(task, 1, char_name='char_lily', confidence=0.96)

        with mock.patch.object(CharFactory, 'load_team_char_class', side_effect=lambda bcls, _t, folder=None: bcls):
            out = CharFactory.apply_team_char_classes(task, [c0, c1, old_c2])

        self.assertIs(type(out[2]), builtin_mornye_cls)
        self.assertTrue(out[2].is_current_char)


class _TestAutoCombatTask(AutoCombatTask):
    executor = None
    frame = None


class TeamChangeDetectionTest(unittest.TestCase):
    def _make_auto_task(self, old_names=('char_denia', 'char_moning_new', 'char_qingxiao')):
        task = object.__new__(_TestAutoCombatTask)
        task.__dict__.update(
            config={
                'Auto Target': False,
                'Use Liberation': True,
                'Switch to Healer before and after Combat': False,
            },
            scene=_FakeScene(in_team_val=True),
            _in_combat=True,
            _in_liberation=False,
            _in_combat_state=True,
            _abyss_force_combat_until=0.0,
            _abyss_combat_active=False,
            _abyss_timer_checked_at=0.0,
            _abyss_timer_value=None,
            _f_consumed=100.0,
            _f_grace_since=-1.0,
            _f_grace_log=0.0,
            _reset_combat_on_run=False,
            _end_seen_since=0.0,
            _team_check_at=0.0,
            _team_change_streak=0,
            _team_change_sig=None,
            _team_check_in_progress=False,
            skip_combat_check=False,
            in_sleep_check=False,
            freeze_durations=[],
            perform_watch=None,
            precise_perform=None,
            cds={},
            esc_count=0,
            can_break=False,
            boss_lv_template=None,
            boss_lv_mask=None,
            boss_lv_box=None,
            boss_health_box=None,
            boss_health=None,
            has_count_down=False,
            last_out_of_combat_time=0,
            last_in_realm_not_combat=0,
            has_lavitator=False,
            combat_start=0.0,
            out_of_combat_reason='',
            char_features_warmed_up=True,
            _app=None,
            frame=object(),
        )
        task.executor = mock.MagicMock()
        task.executor.interaction = mock.MagicMock()
        task.executor.next_frame = lambda: True
        task.chars = [_make_char(task, i, n) for i, n in enumerate(old_names)]
        task.get_box_by_name = lambda name: name
        task.in_team = lambda: (True, 0, len(task.chars))
        task.in_world = lambda: False
        task.in_team_and_world = lambda: True
        task.check_f_break = lambda: None
        task.on_combat_check = lambda: True
        task.has_target = lambda double_check=False: True
        task.load_hotkey = lambda force=False: {}
        task.load_chars = lambda: True
        task.switch_healer_enabled = lambda: False
        task.switch_healer = lambda: None
        task.log_info = lambda *a, **k: None
        return task

    def test_same_team_and_gate_guards(self):
        task = self._make_auto_task()
        # 同队 3 格都认得出旧角色 -> False
        task.find_one = lambda name, box=None, threshold=0.6: _DummyMatch(name, 0.90)
        task.find_best_match_in_box = lambda box, names, threshold=0.6: None
        self.assertFalse(task.detect_team_changed(force=True))

        # in_liberation=True 不检也不消费限频
        task._team_check_at = 0.0
        task._in_liberation = True
        self.assertFalse(task.detect_team_changed(force=False))
        self.assertEqual(task._team_check_at, 0.0)
        task._in_liberation = False

        # HUD 不在(过图中)不检也不消费限频
        task.in_team = lambda: (False, -1, 0)
        self.assertFalse(task.detect_team_changed(force=False))
        self.assertEqual(task._team_check_at, 0.0)

    def test_multi_slot_swap_penetrates_except_exception_and_resets_auto_combat(self):
        task = self._make_auto_task()
        cleanup_ran = {'ok': False}
        screen_state = {'boxes': {
            'box_char_1': 'char_denia',
            'box_char_2': 'char_moning_new',
            'box_char_3': 'char_qingxiao',
        }}
        new_team_boxes = {
            'box_char_1': 'char_hsin',
            'box_char_2': 'char_lily',
            'box_char_3': 'char_suoming',
        }

        class SwallowingMacroChar(BaseChar):
            def do_perform(self):
                prev = self.task.skip_combat_check
                self.task.skip_combat_check = True
                try:
                    try:
                        # 模拟跑宏期间过完海墟上半切到下半新队, 且冷却已到
                        screen_state['boxes'] = new_team_boxes
                        self.task._team_check_at = 0.0
                        # 即使 skip_combat_check=True 且包了 except Exception 也必须被打断
                        self.task.next_frame()
                    except Exception:
                        self.fail('TeamChangedException must not be caught by except Exception')
                finally:
                    cleanup_ran['ok'] = True
                    self.task.skip_combat_check = prev

        macro_char = _make_char(task, 0, 'char_denia', cls=SwallowingMacroChar)
        task.chars[0] = macro_char

        task.find_one = lambda name, box=None, threshold=0.6: (
            _DummyMatch(name, 0.90) if screen_state['boxes'].get(box) == name else None
        )
        task.find_best_match_in_box = lambda box, names, threshold=0.6: (
            _DummyMatch(screen_state['boxes'][box], 0.92) if box in screen_state['boxes'] else None
        )

        # 模拟下半刚开始玩家已经按了 F, 验证不会被错误的 drop_pending_f_press 吞掉
        task._f_consumed = 50.0
        task._f_pressed_at = 200.0

        with mock.patch('src.task.BaseWWTask.BaseWWTask.next_frame', lambda self: True), \
                mock.patch('src.task.BaseWWTask.BaseWWTask.send_key_up', lambda self, *a, **k: None), \
                mock.patch('src.task.BaseWWTask.BaseWWTask.mouse_up', lambda self, *a, **k: None):
            ran = task.run_auto_combat()

        self.assertTrue(ran)
        self.assertTrue(cleanup_ran['ok'])
        self.assertFalse(task._in_combat)
        self.assertFalse(task.skip_combat_check)
        self.assertEqual(task.out_of_combat_reason, 'team changed')
        self.assertEqual(task.chars, [None, None, None])
        self.assertLess(task._f_consumed, 200.0)

    def test_single_slot_swap_requires_two_confirmations(self):
        task = self._make_auto_task()
        # 仅 1 号位变成 Hsin(0.90), 2/3 号位仍是 Mornye & Qingxiao
        boxes = {
            'box_char_1': 'char_hsin',
            'box_char_2': 'char_moning_new',
            'box_char_3': 'char_qingxiao',
        }
        task.find_one = lambda name, box=None, threshold=0.6: (
            _DummyMatch(name, 0.92) if boxes.get(box) == name else None
        )
        task.find_best_match_in_box = lambda box, names, threshold=0.6: (
            _DummyMatch(boxes[box], 0.90) if box in boxes else None
        )

        with mock.patch('src.task.BaseCombatTask.time.monotonic', side_effect=[10.0, 10.30]):
            self.assertFalse(task.detect_team_changed())
            self.assertEqual(task._team_change_streak, 1)
            self.assertTrue(task.detect_team_changed())
            self.assertEqual(task._team_change_streak, 0)

    def test_unknown_slot_recovers_when_char_appears(self):
        task = self._make_auto_task(old_names=('char_hsin', 'char_suoming', 'unknown'))
        boxes = {
            'box_char_1': 'char_hsin',
            'box_char_2': 'char_suoming',
            'box_char_3': 'char_lily',
        }
        task.find_one = lambda name, box=None, threshold=0.6: (
            _DummyMatch(name, 0.95) if boxes.get(box) == name else None
        )
        task.find_best_match_in_box = lambda box, names, threshold=0.6: (
            _DummyMatch(boxes[box], 0.95) if box in boxes else None
        )
        with mock.patch('src.task.BaseWWTask.BaseWWTask.next_frame', lambda self: True), \
                mock.patch('src.task.BaseWWTask.BaseWWTask.send_key_up', lambda self, *a, **k: None), \
                mock.patch('src.task.BaseWWTask.BaseWWTask.mouse_up', lambda self, *a, **k: None):
            self.assertTrue(task.detect_team_changed(force=True))
            ran = task.run_auto_combat()
        self.assertTrue(ran)
        self.assertEqual(task.out_of_combat_reason, 'team changed')
        self.assertEqual(task.chars, [None, None, None])

    def test_current_char_none_resets_auto_combat_instead_of_spinning(self):
        task = self._make_auto_task()
        task.detect_team_changed = lambda force=False: False
        task.get_current_char = lambda *a, **kw: None
        task._f_consumed = 50.0
        task._f_pressed_at = 200.0

        ran = task.run_auto_combat()

        self.assertTrue(ran)
        self.assertFalse(task._in_combat)
        self.assertEqual(task.out_of_combat_reason, 'current char none')
        self.assertEqual(task.chars, [None, None, None])
        self.assertLess(task._f_consumed, 200.0)


class SlotDoubtTest(unittest.TestCase):
    """刚切下场的那 1 秒头像发灰、压着冷却数字, 被低分认成别人(长离 -> 忌炎): 先留着原来的人, 一直是同一个人才换。"""

    def setUp(self):
        self.now = 100.0
        patcher = mock.patch.object(CharFactory.time, 'monotonic', side_effect=lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.task = mock.MagicMock()
        self.changli = CharFactory.char_dict['chang_changli']['cls'](
            self.task, 0, char_name='chang_changli', confidence=0.96)

    def look(self, old, name, score, at=None):
        """这一刻这格最像 name(score 分)。"""
        if at is not None:
            self.now = 100.0 + at

        def find(names, threshold):
            return _DummyMatch(name, score) if name in names and score >= threshold else None

        self.task.find_one.side_effect = lambda n, box=None, threshold=0.6: find([n], threshold)
        self.task.find_best_match_in_box.side_effect = lambda box, names, threshold=0.6: find(names, threshold)
        return CharFactory.get_char_by_pos(self.task, box='box_char_1', index=0, old_char=old)

    def test_grey_head_keeps_the_char(self):
        for at, name, score in ((0, 'chang_changli', 0.66), (0.1, 'char_jiyan', 0.64), (0.5, 'char_yuanwu', 0.73),
                                (0.9, 'char_jiyan', 0.754), (1.0, 'chang_changli', 0.96)):
            with self.subTest(at=at):
                self.assertIs(self.look(self.changli, name, score, at), self.changli)
        self.assertEqual(self.changli.confidence, 0.96)  # 看不清的那几下不把原来的高分改低
        self.assertIsNone(self.changli.slot_doubt)

    def test_low_score_newcomer_after_a_while(self):
        for at in (0, 0.5, 1.0, 1.5):
            self.assertIs(self.look(self.changli, 'char_jiyan', 0.64, at), self.changli)
        self.assertEqual(self.look(self.changli, 'char_jiyan', 0.64, 1.6).char_name, 'char_jiyan')

    def test_two_switches_do_not_add_up(self):
        self.look(self.changli, 'char_jiyan', 0.64, 0)
        self.look(self.changli, 'char_jiyan', 0.64, 0.9)
        self.look(self.changli, 'chang_changli', 0.96, 1.0)  # 灰层退了
        self.assertIs(self.look(self.changli, 'char_jiyan', 0.64, 1.6), self.changli)
        self.assertIs(self.look(self.changli, 'char_jiyan', 0.64, 30), self.changli)  # 隔很久没看, 重新算

    def test_real_change_is_immediate(self):
        for name, score in (('char_hsin', 0.95), ('char_cantarella', 0.80)):
            with self.subTest(name=name):
                self.assertEqual(self.look(self.changli, name, score).char_name, name)

    def test_wrong_char_is_corrected_at_once(self):
        jiyan = CharFactory.char_dict['char_jiyan']['cls'](self.task, 0, char_name='char_jiyan', confidence=0.64)
        self.assertEqual(self.look(jiyan, 'chang_changli', 0.66).char_name, 'chang_changli')
        unknown = BaseChar(self.task, 0, char_name='unknown')
        self.assertEqual(self.look(unknown, 'char_jiyan', 0.64).char_name, 'char_jiyan')

    def test_new_team_does_not_keep_the_doubted_one(self):
        def load(seen):
            task = object.__new__(_TestAutoCombatTask)
            task.__dict__.update(chars=[self.changli] + [CharFactory.char_dict[name]['cls'](
                self.task, index, char_name=name, confidence=0.95)
                for index, name in ((1, 'char_linnai'), (2, 'char_moning'))], _app=None)

            def best(box, names, threshold=0.6):
                name, score = seen[int(box[-1]) - 1]
                return _DummyMatch(name, score) if name in names and score >= threshold else None

            with mock.patch.multiple(_TestAutoCombatTask, load_hotkey=mock.DEFAULT, info_set=mock.DEFAULT,
                                     log_info=mock.DEFAULT, tr=lambda _self, text: text,
                                     in_team=lambda _self: (True, 1, 3),
                                     get_box_by_name=lambda _self, name: name,
                                     find_one=lambda _self, name, box=None, threshold=0.6: best(box, [name], threshold),
                                     find_best_match_in_box=lambda _self, box, names, threshold=0.6: best(
                                         box, names, threshold)), \
                    mock.patch('src.task.BaseCombatTask.apply_team_char_classes'):
                self.assertTrue(task.load_chars())
            return [char.char_name for char in task.chars]

        self.assertEqual(load([('char_jiyan', 0.70), ('char_linnai', 0.95), ('char_moning', 0.95)]),
                         ['chang_changli', 'char_linnai', 'char_moning'])
        self.assertEqual(load([('char_hiyuki', 0.70), ('char_lucilla', 0.95), ('char_moning', 0.95)]),
                         ['char_hiyuki', 'char_lucilla', 'char_moning'])


if __name__ == '__main__':
    unittest.main()
