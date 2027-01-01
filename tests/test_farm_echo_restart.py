"""刷4C 打完一只以后怎么重开(不起游戏、不起界面)。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 tests\\test_farm_echo_restart.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.task.FarmEchoTask import FarmEchoTask

WORLD_FLOW_BOSSES = ('Fallacy of No Return', 'Fenrico', 'Nameless Explorer')


class FakeFarmTask(FarmEchoTask):
    """不走 __init__ (那要执行器和截图); 刷两只, 记下中间按了什么、走了哪条路。"""

    def in_realm(self):
        return self.realm

    def in_world(self):
        return not self.realm

    def in_combat(self, target=False):
        return False

    def find_treasure_icon(self):
        return True

    def find_f_with_text(self, target_text=None):
        return None

    def pick_echo(self):
        return True

    def tr(self, message):
        return message

    def send_key(self, key, *args, **kwargs):
        self.calls.append(f'key {key}')

    def wait_click_feature(self, feature, *args, **kwargs):
        self.calls.append(f'click {feature}')
        return True

    def combat_once(self, *args, **kwargs):
        self.calls.append('fight')

    def teleport_to_nearest_boss(self):
        self.calls.append('map')

    def go_to_boss_minimap(self, *args, **kwargs):
        self.calls.append('minimap')

    def walk_to_treasure_and_restart(self):
        self.calls.append('treasure')
        return True

    def scroll_and_click_buttons(self):
        self.calls.append('press f')

    def run_until(self, *args, **kwargs):
        self.calls.append('run')

    def walk_until_f(self, *args, **kwargs):
        self.calls.append('walk to f')
        return True


def _nothing(self, *args, **kwargs):
    return None


for _name in ('log_info', 'log_debug', 'sleep', 'wait_until', 'wait_in_team_and_world', 'incr_drop',
              'check_boss_name', 'middle_click'):
    setattr(FakeFarmTask, _name, _nothing)


def farm_two(boss, realm):
    task = object.__new__(FakeFarmTask)
    task.__dict__.update(
        config={'Boss': boss, 'Teleport to Boss': 'No', 'Repeat Farm Count': 2, 'Combat Wait Time': 0},
        realm=realm, calls=[], last_night_change=0, _just_entered_boss_realm=True,
        boss_list=('Other',) + WORLD_FLOW_BOSSES)
    task.do_run()
    first, second = (i for i, call in enumerate(task.calls) if call == 'fight')
    return task.calls[first + 1:second]


class RestartTest(unittest.TestCase):
    def test_realm_restarts_by_esc(self):
        for boss in ('Other',) + WORLD_FLOW_BOSSES:
            with self.subTest(boss=boss):
                self.assertEqual(farm_two(boss, realm=True),
                                 ['key esc', 'click claim_cancel_button_hcenter_vcenter'])

    def test_world_keeps_own_flow(self):
        expected = {
            'Fallacy of No Return': ['map', 'key d', 'key w', 'walk to f', 'press f'],
            'Fenrico': ['map', 'run', 'treasure', 'press f'],
            'Nameless Explorer': ['treasure', 'press f', 'run', 'minimap', 'treasure', 'press f'],
        }
        for boss in WORLD_FLOW_BOSSES:
            with self.subTest(boss=boss):
                calls = farm_two(boss, realm=False)
                self.assertEqual(calls[:len(expected[boss])], expected[boss])
                self.assertNotIn('key esc', calls)


if __name__ == '__main__':
    unittest.main()
