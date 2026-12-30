"""战斗排轴（时间轴）引擎。

设计来源：ybpan34-prog/WWBS 的 ``combat_rotation.py`` / ``tasks/combat_4c.py``（MIT 社区项目，
思路参考，代码独立实现）。与本项目原有的「角色脚本 + 启发式切人」相比，排轴的区别在于：

1. 每个角色位是一列**有序模块表**，加一个独立**驻场秒数**；三列按 ``slot_order`` 轮转。
2. 每次驻场先跑一遍「有序通过」（每个非周期模块只跑一次），驻场到点前只按 ``interval``
   重复技能 / 大招 / 声骸，不再重复执行有限动作。
3. 切人**先确认到位**才开始计驻场时间；确认失败就跳过本轮模块换下一个角色，
   绝不拿错角色的轴继续打（这正是投屏端「拿错角色的连招轴打怪」的根。
4. 输入节奏 start-to-start：按起点算下一次，绝不因为帧慢而补点连点。
5. 待机普攻在自己的节奏上跑，每 N 下穿插一次长按重击。

本模块只做纯调度（不碰画面、不碰 Qt、不起线程），执行侧由 ``AxisRunner`` 的 driver 协议
注入，便于离线单测。
"""
from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import uuid

# kind -> (显示名, 说明, 最小值, 最大值)
ACTION_SPECS = {
    'idle_attack': ('空闲时持续普攻', '其他模块结束后普攻，每 N 下穿插重击', 1, 100),
    'attack_count': ('普攻 N 次', '每隔约 0.2 秒点一次左键，共 N 次', 1, 100),
    'attack_seconds': ('普攻 N 秒', '按节奏连续普攻指定秒数', 0.1, 30),
    'heavy_count': ('重击 N 次', '长按左键重击', 1, 20),
    'heavy_seconds': ('长按重击 N 秒', '持续按住左键指定秒数', 0.2, 30),
    'jump_attack': ('跳跃普攻', '跳跃后普攻 N 次', 1, 20),
    'jump': ('跳跃', '按一次任务设置的跳跃键', 1, 1),
    'dodge': ('闪避', '按一次任务设置的闪避键（点一下翻滚，不是按住）', 1, 1),
    'approach': ('向前靠近', '按住 W 靠近目标 N 秒', 0.05, 3),
    'wait': ('等待 N 秒', '按顺序等待，期间仍检查战斗结束', 0.1, 30),
    'execute': ('点击 F 处决', '按排轴顺序点一次 F', 1, 1),
    'skill': ('施放技能', '按任务设置的技能键，按间隔循环触发', 1, 1),
    'ultimate': ('施放大招', '按任务设置的大招键，按间隔循环触发', 1, 1),
    'echo': ('施放声骸', '按声骸键，按间隔循环触发', 1, 1),
    'skill_count': ('施放技能（按次数）', '每次驻场按顺序施放 N 次，不循环', 1, 20),
    'ultimate_count': ('施放大招（按次数）', '每次驻场按顺序施放 N 次，不循环', 1, 20),
    'echo_count': ('施放声骸（按次数）', '每次驻场按顺序施放 N 次，不循环', 1, 20),
    'switch_1': ('切换一号位', '立即切一号位并开始该角色排轴', 1, 1),
    'switch_2': ('切换二号位', '立即切二号位并开始该角色排轴', 1, 1),
    'switch_3': ('切换三号位', '立即切三号位并开始该角色排轴', 1, 1),
}

DEFAULT_VALUES = {
    'idle_attack': (20, 0.0), 'attack_count': (5, 0.0), 'attack_seconds': (3, 0.0),
    'heavy_count': (1, 0.0), 'heavy_seconds': (1, 0.0), 'jump_attack': (3, 0.0),
    'jump': (1, 0.0), 'dodge': (1, 0.0), 'approach': (0.6, 0.0), 'wait': (1, 0.0),
    'execute': (1, 0.0),
    'skill': (1, 5.0), 'ultimate': (1, 15.0), 'echo': (1, 20.0),
    'skill_count': (1, 0.0), 'ultimate_count': (1, 0.0), 'echo_count': (1, 0.0),
    'switch_1': (1, 0.0), 'switch_2': (1, 0.0), 'switch_3': (1, 0.0),
}

SLOT_NAMES = {1: '一号位', 2: '二号位', 3: '三号位'}
COMBAT_MODES = {'combat_4c': '4C 刷取', 'daily': '一键日常', 'tower': '自动战斗'}
PERIODIC_ACTIONS = frozenset({'skill', 'ultimate', 'echo'})
COUNTED_CASTS = {'skill_count': 'skill', 'ultimate_count': 'ultimate', 'echo_count': 'echo'}
SWITCH_ACTIONS = {'switch_1': 1, 'switch_2': 2, 'switch_3': 3}
MAX_PRESET_NAME = 64
MAX_MODULES = 100
STORE_VERSION = 1


def new_module(kind: str, slot: int = 1, value=None, interval=None) -> dict:
    if kind not in ACTION_SPECS:
        raise ValueError(f'未知战斗模块：{kind}')
    if slot not in SLOT_NAMES:
        raise ValueError('角色位须为一号位、二号位或三号位')
    default_value, default_interval = DEFAULT_VALUES[kind]
    return {
        'id': uuid.uuid4().hex[:12],
        'kind': kind,
        'value': default_value if value is None else value,
        'interval': default_interval if interval is None else interval,
        'slot': slot,
    }


def default_store() -> dict:
    """云通道（1200×636 投屏）默认轴。

    投屏端切人一次要 1.5~3 秒、截帧 0.3~0.8 秒，所以驻场比 PC 的 10/5/10 拉长到 12/6/8，
    并在主 C 列里把「处决 F」和重击放在大招前后，避免帧慢时整段输出空转。
    """
    modules = []
    for slot, kind, value, interval in (
        # 一号位（主 C）：先铺技能，再点 F 处决，普攻 5 秒，重击补刀，大招，再普攻续航
        (1, 'wait', 0.4, 0.0),
        (1, 'skill', 1, 6.0),
        (1, 'execute', 1, 0.0),
        (1, 'attack_seconds', 5, 0.0),
        (1, 'heavy_count', 2, 0.0),
        (1, 'execute', 1, 0.0),
        (1, 'ultimate', 1, 15.0),
        (1, 'attack_count', 6, 0.0),
        (1, 'idle_attack', 20, 0.0),
        # 二号位（副 C）：技能/大招/声骸开路，短驻场就交回主 C
        (2, 'wait', 0.4, 0.0),
        (2, 'skill', 1, 5.0),
        (2, 'ultimate', 1, 12.0),
        (2, 'echo', 1, 10.0),
        (2, 'attack_seconds', 1.5, 0.0),
        (2, 'wait', 2.5, 0.0),
        (2, 'switch_1', 1, 0.0),
        # 三号位（辅助/奶）：上 buff 并回血，再交回副 C
        (3, 'wait', 0.4, 0.0),
        (3, 'skill', 1, 8.0),
        (3, 'echo', 1, 8.0),
        (3, 'attack_count', 4, 0.0),
        (3, 'wait', 4.0, 0.0),
        (3, 'switch_2', 1, 0.0),
    ):
        module = new_module(kind, slot)
        module.update(value=value, interval=interval)
        modules.append(module)
    preset = {
        'id': 'default',
        'name': '云·4C 默认轴',
        'slot_times': {'1': 12.0, '2': 6.0, '3': 8.0},
        'slot_order': [3, 2, 1],
        'modules': modules,
    }
    return {
        'version': STORE_VERSION,
        'active': 'default',
        'modes': dict.fromkeys(COMBAT_MODES, 'default'),
        'presets': [preset],
    }


def validate_store(raw) -> dict:
    if not isinstance(raw, dict) or not isinstance(raw.get('presets'), list):
        raise ValueError('战斗排轴配置格式错误')
    presets = []
    seen_preset_ids, seen_names = set(), set()
    for source in raw['presets']:
        if not isinstance(source, dict):
            raise ValueError('战斗预设格式错误')
        preset_id = str(source.get('id', ''))
        name = str(source.get('name', '')).strip()
        if (not preset_id or preset_id in seen_preset_ids
                or not name or name in seen_names or len(name) > MAX_PRESET_NAME):
            raise ValueError('战斗预设名称或标识无效')
        seen_preset_ids.add(preset_id)
        seen_names.add(name)
        modules, seen_modules = [], set()
        for entry in source.get('modules', []):
            if not isinstance(entry, dict):
                raise ValueError('战斗模块格式错误')
            kind = entry.get('kind')
            if kind not in ACTION_SPECS:
                raise ValueError(f'未知战斗模块：{kind}')
            module_id = str(entry.get('id', ''))
            if not module_id or module_id in seen_modules:
                raise ValueError('战斗模块标识重复')
            seen_modules.add(module_id)
            value = 1.0 if kind in PERIODIC_ACTIONS else float(entry.get('value', 0))
            low, high = ACTION_SPECS[kind][2:]
            interval = float(entry.get('interval', 0))
            if (not math.isfinite(value) or not math.isfinite(interval)
                    or not low <= value <= high or not 0 <= interval <= 120):
                raise ValueError(f'{ACTION_SPECS[kind][0]}参数超出范围')
            if kind in {'skill', 'ultimate', 'echo', 'approach'} and 0 < interval < 0.2:
                raise ValueError(f'{ACTION_SPECS[kind][0]}的执行间隔至少为 0.2 秒')
            if (kind in {'idle_attack', 'attack_count', 'jump_attack', 'heavy_count', 'skill',
                         'ultimate', 'echo', 'execute', *COUNTED_CASTS}
                    and not float(value).is_integer()):
                raise ValueError(f'{ACTION_SPECS[kind][0]}次数必须为整数')
            slot = entry.get('slot', 1)
            if isinstance(slot, bool) or slot not in SLOT_NAMES:
                raise ValueError('角色位须为一号位、二号位或三号位')
            modules.append({
                'id': module_id, 'kind': kind,
                'value': int(value) if float(value).is_integer() else value,
                'interval': interval, 'slot': int(slot),
            })
        for slot in SLOT_NAMES:
            if sum(m['kind'] == 'idle_attack' and m['slot'] == slot for m in modules) > 1:
                raise ValueError('每个角色位只能添加一个空闲普攻模块')
        if not modules or len(modules) > MAX_MODULES:
            raise ValueError(f'每个预设须有 1 到 {MAX_MODULES} 个模块')
        times = source.get('slot_times', {})
        if not isinstance(times, dict):
            raise ValueError('驻场时间格式错误')
        checked_times = {}
        for slot in SLOT_NAMES:
            duration = float(times.get(str(slot), 5))
            if not math.isfinite(duration) or not 0.2 <= duration <= 120:
                raise ValueError('驻场时间须在 0.2 到 120 秒之间')
            checked_times[str(slot)] = duration
        order = source.get('slot_order', [1, 2, 3])
        if (not isinstance(order, list) or len(order) != 3
                or any(type(slot) is not int for slot in order) or set(order) != {1, 2, 3}):
            raise ValueError('角色顺序须包含一、二、三号位各一次')
        presets.append({
            'id': preset_id, 'name': name, 'slot_times': checked_times,
            'slot_order': list(order),
            'modules': sorted(modules, key=lambda m: m['slot']),
        })
    if not 1 <= len(presets) <= 30:
        raise ValueError('预设数量须为 1 到 30')
    active = str(raw.get('active', ''))
    if active not in seen_preset_ids:
        raise ValueError('当前战斗预设不存在')
    mode_source = raw.get('modes') or {mode: active for mode in COMBAT_MODES}
    if not isinstance(mode_source, dict):
        raise ValueError('模式预设配置格式错误')
    modes = {}
    for mode in COMBAT_MODES:
        selected = str(mode_source.get(mode, active))
        if selected not in seen_preset_ids:
            raise ValueError(f'{COMBAT_MODES[mode]}的战斗预设不存在')
        modes[mode] = selected
    return {'version': STORE_VERSION, 'active': active, 'modes': modes, 'presets': presets}


def load_store(path) -> dict:
    path = Path(path)
    if not path.exists():
        return default_store()
    try:
        return validate_store(json.loads(path.read_text(encoding='utf-8')))
    except (OSError, ValueError):
        # 配置坏了不能拖死战斗：退回默认轴，下一次保存会覆盖成合法结构。
        return default_store()


def save_store(path, store: dict) -> None:
    path = Path(path)
    checked = validate_store(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(checked, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def active_modules(store: dict, mode: str | None = None) -> list[dict]:
    checked = validate_store(store)
    selected = checked['active'] if mode is None else checked['modes'][mode]
    return deepcopy(next(p['modules'] for p in checked['presets'] if p['id'] == selected))


def active_slot_times(store: dict, mode: str | None = None) -> dict:
    checked = validate_store(store)
    selected = checked['active'] if mode is None else checked['modes'][mode]
    return dict(next(p['slot_times'] for p in checked['presets'] if p['id'] == selected))


def active_slot_order(store: dict, mode: str | None = None) -> list[int]:
    checked = validate_store(store)
    selected = checked['active'] if mode is None else checked['modes'][mode]
    return list(next(p['slot_order'] for p in checked['presets'] if p['id'] == selected))


class RotationClock:
    """有序驻场 + 周期施放的时间轴（纯函数式：只吃 ``now``，不读画面）。

    语义（与 WWBS 一致）：
    - ``in_ordered_pass`` 期间每个非周期模块只跑一次；跑完转入周期性阶段，
      同一次驻场里只按 ``interval`` 重复技能/大招/声骸。
    - 驻场到点时，如果本列里写了显式 ``switch_N``，先执行它（走到明确的下一站），
      否则按 ``slot_order`` 轮转。
    - 切人耗时不算驻场：真正选中角色后由执行层调用 ``start_visit(after_switch=True)`` 重计时。
    """

    MODULE_GAP = 0.3
    COUNTED_ATTACK_INTERVAL = 0.2

    def __init__(self, modules, started, attack_interval=0.2, slot_times=None,
                 slot_order=None, ordered_pass_deadline=None, background_idle=False,
                 start_slot=None):
        if not modules:
            raise ValueError('战斗轴不能为空')
        self.modules = deepcopy(modules)
        self.columns = {slot: [m for m in self.modules if m.get('slot', 1) == slot]
                        for slot in SLOT_NAMES}
        order = [1, 2, 3] if slot_order is None else list(slot_order)
        if len(order) != 3 or set(order) != {1, 2, 3}:
            raise ValueError('角色顺序须包含一、二、三号位各一次')
        targets = {SWITCH_ACTIONS[m['kind']] for m in self.modules if m['kind'] in SWITCH_ACTIONS}
        self.slots = [slot for slot in order if self.columns[slot] or slot in targets]
        if not self.slots:
            raise ValueError('战斗轴没有任何可用角色位')
        self.times = {str(slot): 5.0 for slot in SLOT_NAMES}
        if slot_times:
            self.times.update(slot_times)
        self.slot = next(slot for slot in self.slots if self.columns[slot])
        if start_slot in self.columns and self.columns[start_slot]:
            # 开场就站在某个位子上时直接用它那一列，不为「按顺序从第一个开始」白花一次切人(投屏 1.5~3s)
            self.slot = start_slot
        self.slot_index = self.slots.index(self.slot)
        self.visit_deadline = started + float(self.times[str(self.slot)])
        self.needs_select = not (start_slot in self.columns and self.columns[start_slot])
        self.cursor = 0
        self.active = None
        self.last_run = {m['id']: float('-inf') for m in self.modules}
        self.attack_interval = attack_interval
        self.next_attack = started
        self.remaining = 0
        self.idle_count = 0
        self.cast_ready_at = started
        self.module_ready_at = started
        self.in_ordered_pass = True
        self.ordered_pass_deadline = ordered_pass_deadline
        self.background_idle = background_idle
        self.module_gap = self.MODULE_GAP

    # ---------- 时间轴纠正 ----------
    def delay_visit(self, seconds):
        """复核/切人确认耗时冻结时间轴，绝不占用驻场时间预算。"""
        if seconds <= 0:
            return
        self.visit_deadline += seconds
        self.next_attack += seconds
        self.module_ready_at += seconds
        self.cast_ready_at += seconds
        if self.active is not None:
            item, until = self.active
            self.active = (item, min(self.action_deadline, until + seconds))

    def _next_slot(self, now):
        for distance in range(1, len(self.slots) + 1):
            slot = self.slots[(self.slot_index + distance) % len(self.slots)]
            if self.columns[slot]:
                self._enter_slot(slot, now)
                return

    def _enter_slot(self, slot, now):
        self.slot = slot
        if slot not in self.slots:
            # 显式 switch_N 可能指向一个没写模块的角色位：允许进入，但自动轮转不会选它
            self.slots.append(slot)
        self.slot_index = self.slots.index(slot)
        self.visit_deadline = now + float(self.times[str(self.slot)])
        self.needs_select = True
        self.cursor = 0
        self.active = None
        self.idle_count = 0
        self.next_attack = now
        self.cast_ready_at = now
        self.module_ready_at = now
        self.in_ordered_pass = True

    def switch_to(self, slot, now):
        """切到指定角色位；返回 True 表示位子变了（时间轴已重置）。"""
        if slot != self.slot:
            self._enter_slot(slot, now)
            self.needs_select = False
            self.start_visit(now, after_switch=True)
            return True
        return False

    def start_visit(self, now, *, after_switch=False):
        """确认上场后才开始计驻场（这是排轴比启发式切人稳的关键）。"""
        self.visit_deadline = now + float(self.times[str(self.slot)])
        if after_switch:
            self.module_ready_at = self.cast_ready_at = now
            self.in_ordered_pass = True
            self.cursor = 0
            self.active = None

    def skip_visit(self, now):
        """切人确认失败：跳过本轮模块，不假装已经上岗。"""
        self.in_ordered_pass = False
        self.visit_deadline = self.module_ready_at = now

    def defer_cast_followup(self, now, delay):
        """施放后的稳定窗：期间不插普攻，避免吞掉技能前摇。"""
        self.cast_ready_at = min(self.visit_deadline, now + max(0.0, delay))

    @property
    def action_deadline(self):
        if self.ordered_pass_deadline is None:
            return self.visit_deadline
        if self.in_ordered_pass:
            return self.ordered_pass_deadline
        return min(self.visit_deadline, self.ordered_pass_deadline)

    def finish_module_action(self, item, now):
        if item['kind'] in {'idle_attack', 'echo', 'echo_count'}:
            return
        if self.active and self.active[0] is item:
            _, deadline = self.active
            if item['kind'] in {'wait', 'attack_seconds'}:
                if item['kind'] == 'attack_seconds' and self.module_ready_at > deadline:
                    self.module_ready_at = max(self.module_ready_at, now + self.module_gap)
                    return
                now = max(now, deadline)
            elif self.remaining > 0:
                return
        self.module_ready_at = now + self.module_gap
        if self.in_ordered_pass:
            # 模块间隔不该吃掉本轮播放时间预算
            self.visit_deadline += self.module_gap

    def has_following_wait(self, now):
        if self.active and self.active[0]['kind'] in COUNTED_CASTS and self.remaining > 0:
            return False
        column = self.columns[self.slot]
        if self.cursor >= len(column):
            return False
        item = column[self.cursor]
        return item['kind'] == 'wait' and now - self.last_run[item['id']] >= float(item['interval'])

    def _schedule_counted_attack(self, item, now):
        self.remaining -= 1
        self.next_attack = now + self.COUNTED_ATTACK_INTERVAL
        # 整批攻击的时间预留住，别因为驻场快到点就半路截断
        self.visit_deadline = max(
            self.visit_deadline, self.next_attack + self.remaining * self.COUNTED_ATTACK_INTERVAL)
        return {'kind': 'left_click', 'module': item}

    # ---------- 主调度 ----------
    def next_action(self, now):
        if now < self.module_ready_at and now < self.action_deadline:
            active = self.active
            if not active or active[0]['kind'] != 'attack_seconds':
                return None
            if now >= active[1] or now >= self.action_deadline:
                return None
        counted_attack_pending = (self.active and self.active[0]['kind'] == 'attack_count'
                                  and self.remaining > 0)
        if now >= self.action_deadline and not counted_attack_pending:
            # 到点必须先服从本列写明的下一站，再谈自动轮转
            for item in self.columns[self.slot]:
                target = SWITCH_ACTIONS.get(item['kind'])
                if target is not None and target != self.slot:
                    return {'kind': item['kind'], 'module': item}
            self._next_slot(now)
        column = self.columns[self.slot]
        if self.needs_select:
            self.needs_select = False
            return {'kind': 'select_slot', 'module': column[0]}
        if now < self.cast_ready_at:
            idle = next((m for m in column if m['kind'] == 'idle_attack'), None)
            allow_idle = (self.ordered_pass_deadline is None or not self.in_ordered_pass)
            return {'kind': 'idle_attack', 'module': idle} if (idle and self.background_idle and allow_idle) else None
        if self.active:
            item, deadline = self.active
            kind = item['kind']
            if kind in COUNTED_CASTS and self.remaining > 0:
                if now < self.next_attack:
                    return None
                self.remaining -= 1
                self.next_attack = now if kind == 'echo_count' else now + max(0.15, self.attack_interval)
                return {'kind': COUNTED_CASTS[kind], 'module': item}
            if kind == 'wait' and now < deadline:
                return None
            if kind == 'attack_seconds' and now < deadline:
                if now < self.next_attack:
                    return None
                self.next_attack = now + self.attack_interval
                return {'kind': 'left_click', 'module': item}
            if kind == 'attack_count':
                if self.next_attack - now > 1e-9:
                    return None
                if self.remaining > 0:
                    return self._schedule_counted_attack(item, now)
            if kind in {'jump_attack', 'heavy_count'} and self.remaining > 0:
                if now < self.next_attack:
                    return None
                self.remaining -= 1
                self.next_attack = now + (max(0.15, self.attack_interval)
                                          if kind == 'heavy_count' else self.attack_interval)
                return {'kind': 'hold_left' if kind == 'heavy_count' else 'left_click', 'module': item}
            self.active = None
        while self.cursor < len(column):
            item = column[self.cursor]
            kind = item['kind']
            if kind == 'idle_attack':
                self.cursor += 1
                continue
            if now - self.last_run[item['id']] < float(item['interval']):
                self.cursor += 1
                continue
            self.cursor += 1
            self.last_run[item['id']] = now
            if kind in COUNTED_CASTS:
                self.active = (item, self.visit_deadline)
                self.remaining = int(item['value']) - 1
                self.next_attack = now if kind == 'echo_count' else now + max(0.15, self.attack_interval)
                return {'kind': COUNTED_CASTS[kind], 'module': item}
            if kind in {'attack_count', 'jump_attack', 'attack_seconds', 'heavy_count', 'wait'}:
                self.active = (item, min(self.action_deadline, now + float(item['value'])))
                self.remaining = int(item['value'])
                if kind == 'attack_count':
                    return self._schedule_counted_attack(item, now)
                self.next_attack = now + (max(0.15, self.attack_interval)
                                          if kind == 'heavy_count' else self.attack_interval)
                if kind == 'wait':
                    return {'kind': 'wait', 'module': item}
                if kind == 'jump_attack':
                    return {'kind': 'jump', 'module': item}
                self.remaining -= 1
                return {'kind': 'hold_left' if kind == 'heavy_count' else 'left_click', 'module': item}
            return {'kind': kind, 'module': item}
        # 有序通过结束：同一次驻场里只重复周期施放，不再跑有限动作
        self.in_ordered_pass = False
        if self.ordered_pass_deadline is not None and now >= self.action_deadline:
            return None
        for item in column:
            if (item['kind'] in PERIODIC_ACTIONS
                    and now - self.last_run[item['id']] >= float(item['interval'])):
                self.last_run[item['id']] = now
                return {'kind': item['kind'], 'module': item}
        idle = next((m for m in column if m['kind'] == 'idle_attack'), None)
        if idle is not None and now >= self.next_attack:
            self.next_attack = now + self.attack_interval
            if self.idle_count >= int(idle['value']):
                self.idle_count = 0
                return {'kind': 'hold_left', 'module': idle}
            self.idle_count += 1
            return {'kind': 'left_click', 'module': idle}
        return None


class AxisRunner:
    """把 RotationClock 的动作落到 driver 上。

    driver 需要提供（缺省的调用会被跳过并记日志，不会中断战斗）：
    ``current_slot() / select_slot(slot) / left_click() / hold_left(ms) /
    skill() / ultimate() / echo() / jump() / dodge() / approach(sec) /
    execute() / sleep(sec) / in_combat()``
    """

    TICK = 0.02
    SWITCH_CONFIRM_RETRY = 2

    def __init__(self, driver, clock, deadline=None, heavy_hold_ms=650,
                 skill_settle=0.25, ultimate_settle=0.7, on_event=None):
        self.driver = driver
        self.clock = clock
        self.deadline = deadline
        self.heavy_hold_ms = heavy_hold_ms
        self.skill_settle = skill_settle
        self.ultimate_settle = ultimate_settle
        self.on_event = on_event or (lambda *_: None)
        self.finished = False

    def _call(self, name, *args):
        method = getattr(self.driver, name, None)
        if method is None:
            self.on_event('driver-missing', name)
            return None
        return method(*args)

    def _expired(self, now):
        return self.deadline is not None and now >= self.deadline

    def _select(self, slot, now):
        """切人：确认到位才重计驻场；失败就跳过本轮，绝不拿错角色的轴硬打。"""
        for attempt in range(self.SWITCH_CONFIRM_RETRY + 1):
            if self._call('in_combat') is False:
                self.finished = True
                return False
            if self._call('select_slot', slot):
                # 切人本身是阻塞的（点头像 + 二次确认），驻场必须从"确认之后"开始计
                self.clock.start_visit(self.clock_now(), after_switch=True)
                self.on_event('switch-ok', slot, attempt)
                return True
            now = self.clock_now()
        self.on_event('switch-failed', slot)
        self.clock.skip_visit(now)
        # 跳过本轮后直接推进到下一个有模块的角色位，避免原地空转
        self.clock._next_slot(now)
        return False

    def clock_now(self):
        now_fn = getattr(self.driver, 'now', None)
        if callable(now_fn):
            return now_fn()
        import time as _time
        return _time.monotonic()

    def step(self, now=None):
        if self.finished:
            return False
        now = self.clock_now() if now is None else now
        if self._expired(now):
            self.finished = True
            return False
        action = self.clock.next_action(now)
        if action is None:
            return True
        kind, item = action['kind'], action['module']
        if kind == 'select_slot':
            self._select(item.get('slot', 1), now)
            return not self.finished
        if kind == 'idle_attack':
            self._call('left_click')
            return True
        if kind == 'left_click':
            self._call('left_click')
            self.clock.finish_module_action(item, now)
            return True
        if kind == 'hold_left':
            remaining_ms = max(1, round((self.clock.action_deadline - now) * 1000))
            self._call('hold_left', min(self.heavy_hold_ms, remaining_ms))
            self.clock.finish_module_action(item, now)
            return True
        if kind == 'heavy_seconds':
            remaining_ms = max(1, round((self.clock.action_deadline - now) * 1000))
            hold_ms = round(max(0.05, float(item.get('value') or 0.65)) * 1000)
            self._call('hold_left', min(hold_ms, remaining_ms))
            self.clock.finish_module_action(item, now)
            return True
        if kind in SWITCH_ACTIONS:
            target = SWITCH_ACTIONS[kind]
            switched = self._call('select_slot', target)
            after = self.clock_now()
            if not switched:
                self.clock.skip_visit(after)
                self.clock._next_slot(after)
                self.on_event('switch-module-failed', target)
                return True
            if not self.clock.switch_to(target, after):
                self.clock.start_visit(after, after_switch=True)
            self.on_event('switch-module', target)
            return True
        if kind == 'wait':
            self.clock.finish_module_action(item, now)
            return True
        if kind == 'skill':
            self._call('skill')
            self.clock.defer_cast_followup(now, self.skill_settle)
        elif kind == 'ultimate':
            self._call('ultimate')
            self.clock.defer_cast_followup(now, self.ultimate_settle)
        elif kind == 'echo':
            self._call('echo')
        elif kind == 'jump':
            self._call('jump')
        elif kind == 'dodge':
            self._call('dodge')
        elif kind == 'approach':
            self._call('approach', float(item['value']))
        elif kind == 'execute':
            self._call('execute')
        else:
            self.on_event('unknown-action', kind)
        self.clock.finish_module_action(item, now)
        return True


def axis_preview(store: dict, mode: str = 'combat_4c', seconds: float = 30.0) -> list[str]:
    """离线预演：不碰游戏，只把一段时间轴上要发的动作按顺序打出来，便于调轴。"""
    class _NullDriver:
        def __init__(self):
            self.t = 0.0

        def now(self):
            return self.t

        def in_combat(self):
            return True

        def select_slot(self, slot):
            return True

        def left_click(self):
            return None

        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    driver = _NullDriver()
    clock = RotationClock(active_modules(store, mode), driver.now(),
                          slot_times=active_slot_times(store, mode),
                          slot_order=active_slot_order(store, mode))
    lines = []

    def on_event(name, *args):
        lines.append(f'{driver.t:6.2f}s  {name} {" ".join(str(a) for a in args)}'.rstrip())

    runner = AxisRunner(driver, clock, deadline=seconds, on_event=on_event)
    while driver.t < seconds and not runner.finished:
        before = (clock.slot, clock.cursor, clock.in_ordered_pass)
        runner.step(driver.t)
        action_state = (clock.slot, clock.cursor, clock.in_ordered_pass)
        if action_state != before:
            lines.append(f'{driver.t:6.2f}s  slot={SLOT_NAMES[clock.slot]} cursor={clock.cursor}')
        driver.t += AxisRunner.TICK
    return lines
