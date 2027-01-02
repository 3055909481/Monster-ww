"""Routine plan registry, persistence and config adapters.

A plan is an ordered list of items::

    [{"id": "forgery", "enabled": true,
      "params": {"地区": "瑾珑·梦州", "武器类型": "长刃", "次数": 2}}, ...]

Plans live in ``configs/RoutinePlans.json`` so each multi-account entry can
select its own plan name and get an independent stamina workflow.
"""

import json
import os
import tempfile
import uuid
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from src.task.routine import RoutineCatalog as catalog
from src.task.routine.AKStep import (
    AK_SERVER_ANY, AK_SERVER_GLOBAL, AK_SERVER_OPTIONS, AK_SERVER_KEY,
)
from src.task.routine.RedeemCodes import (
    REDEEM_CLAIM_MAIL_KEY, REDEEM_CODES_KEY, REDEEM_SKIP_KEY, REDEEM_TASK_NAME,
    parse_redeem_codes,
)

DEFAULT_PLAN_NAME = '默认'
PLAN_SELECTOR = 'Routine Plan'
EDIT_PLANS = 'Configure Routine Plans'
AUTO_LATEST_STEP_KEY = '自动选择最新副本'

PLAN_WAIT_STAMINA_KEY = '等待体力恢复'
PLAN_STAMINA_GAP_KEY = '体力等待缺口上限'
PLAN_USE_BACKUP_CRYSTAL_KEY = '自动使用备用结晶'
PLAN_BACKUP_CRYSTAL_MAX_KEY = '备用结晶最大使用点数'
PLAN_EXIT_AFTER_KEY = 'Exit After Task'
BOSS_LEVEL_KEY = 'Boss等级'

NIGHTMARE_MODE_ALL = '全部'
NIGHTMARE_MODE_CAPTURE = '仅补日常声骸'
NIGHTMARE_MODES = (NIGHTMARE_MODE_ALL, NIGHTMARE_MODE_CAPTURE)
NIGHTMARE_TARGETS = ('Nightmare Purification', 'Tacet Discord Nest')
NIGHTMARE_NEST_TARGETS_KEY = '指定聚落'
NIGHTMARE_NEST_LIMITS = {'Tacet Discord Nest': 6, 'Nightmare Purification': 5}

TACET_SERIAL_KEY = '无音区编号'
FORGERY_SERIAL_KEY = '副本编号'
BOSS_SERIAL_KEY = '强敌编号'
BOSS_PORTRAIT_KEY = '强敌图鉴'
WEEKLY_SERIAL_KEY = '周本编号'
WEEKLY_PORTRAIT_KEY = '周本图鉴'

FARM_ECHO_COMBAT_WAIT_KEY = '战前等待(秒)'
FARM_ECHO_PICKUP_KEY = '声骸拾取方式'
FARM_ECHO_LIBERATION_KEY = '使用大招'
FARM_ECHO_HEALER_KEY = '战斗前后切换治疗'
FARM_ECHO_SKIP_ABSORB_KEY = '跳过吸收声骸'
FARM_ECHO_CLOUD_RESTARTS_KEY = '云游戏异常重启次数'

ENDGAME_SHOTS_KEY = '存过程截图'

MERGE_STANDARD_FUSION_KEY = '数据坞常规融合'

CULTIVATION_ASCENSION_KEY = '共鸣者突破材料'
CULTIVATION_SKILL_KEY = '技能升级材料'
CULTIVATION_TACET_KEY = '声骸套装无音区'
CULTIVATION_NIGHTMARE_KEY = '声骸套装梦魇巢穴'

MAIN_QUEST_SKIP_DIALOG_KEY = '自动跳过对话'
MAIN_QUEST_AUTO_COMBAT_KEY = '自动战斗'
MAIN_QUEST_FAST_TRAVEL_KEY = '自动快速旅行'
MAIN_QUEST_STUCK_TIMEOUT_KEY = '大世界卡住超时(秒)'
MAIN_QUEST_NON_WORLD_TIMEOUT_KEY = '非大世界卡住超时(秒)'

# claim_daily 步骤的开关：活跃度不足时先用声骸箱补齐再领取。
USE_ECHO_BOX_KEY = '活跃度不足时使用声骸箱'

WEEKDAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
ANY_DAY = '不限制'
RUN_DAYS_KEY = '运行日'
RUN_DAY_OPTIONS = WEEKDAYS + [ANY_DAY]


def is_scheduled_today(params, today=None, carry_over=False):
    """Whether a step is allowed to run on ``today``.

    ``运行日`` is a single choice: one of 周一..周日, or ``不限制`` (run daily).
    When ``carry_over`` is True (used by weekly-capped tasks such as
    ``weekly_boss`` / ``weekly_garden``), selecting e.g. ``周五`` permits
    Friday as well as Saturday/Sunday in the same game-week so any
    remaining weekly quota can continue until exhausted.
    """
    value = params.get(RUN_DAYS_KEY) if isinstance(params, dict) else None
    if value is None or value == '' or value == ANY_DAY:
        return True
    if isinstance(value, list):
        if not value or len(value) >= len(WEEKDAYS):
            return True
        days = value
    else:
        days = [value] if value in WEEKDAYS else []
    if not days:
        return True
    if today is None:
        # 游戏 04:00 重置; 未显式传日期时按游戏日判定运行日。
        from src.task.routine.StaminaBudget import reset_day
        today = reset_day()
    if carry_over:
        indices = [WEEKDAYS.index(d) for d in days if d in WEEKDAYS]
        if not indices:
            return True
        return today.weekday() >= min(indices)
    return WEEKDAYS[today.weekday()] in days


def _normalize_run_days(value):
    """Coerce a stored 运行日 value into a single valid option (drop-down)."""
    if isinstance(value, str):
        return value if value in RUN_DAY_OPTIONS else ANY_DAY
    if isinstance(value, list):
        valid = [day for day in value if day in WEEKDAYS]
        if not valid or len(valid) >= len(WEEKDAYS):
            return ANY_DAY
        return valid[0]
    return ANY_DAY


def _run_days_schema():
    return {RUN_DAYS_KEY: ANY_DAY}, {
        RUN_DAYS_KEY: '只在所选星期执行；选「不限制」则每天都跑。',
    }, {
        RUN_DAYS_KEY: {'type': 'drop_down', 'options': list(RUN_DAY_OPTIONS)},
    }


@dataclass(frozen=True)
class RoutineEntry:
    """One selectable step.

    ``description`` is the one-line "what does this step do" text shown under
    the step title in the plan editor; ``icon`` is a bundled kit icon name and
    ``stamina`` the per-run stamina cost (0 when the step costs none).
    """

    task_id: str
    name: str
    group: str
    default_config: dict
    config_description: dict
    config_type: dict
    description: str = ''
    icon: str = 'tasks'
    stamina: int = 0


_TRUE_TEXT = '已开启'
_FALSE_TEXT = '未开启'

OPTION_DISPLAY_LABELS = {
    'Nightmare Purification': '梦魇聚落',
    'Tacet Discord Nest': '残象聚落',
    'Shell Credit': '贝币',
    'Resonator EXP': '共鸣者经验',
    'Weapon EXP': '武器经验',
    'Walk': '后退再前进',
    'Yolo': 'Yolo模型',
    'Run in Circle': '转圈奔跑',
    'Boss Challenge': '讨伐强敌',
    'Weekly Challenge': '战歌重奏',
    'Special Nightmare': '特异梦魇',
}


def format_option_value(value):
    text = str(value)
    return OPTION_DISPLAY_LABELS.get(text, text)


def _format_portrait_name(mode_name, portrait_id):
    """Best-effort display name for a F2 portrait id without requiring Qt."""
    try:
        code = int(portrait_id or 0)
    except (TypeError, ValueError):
        return ''
    if code <= 0:
        return ''
    try:
        from src.task import boss_picker
        mode = boss_picker.WEEKLY if mode_name == 'weekly' else boss_picker.FIELD
        names = boss_picker.NAMES.get(mode, ())
        if 1 <= code <= len(names):
            raw = names[code - 1]
            return boss_picker.DISPLAY.get(raw, raw)
        entry = boss_picker.catalog(mode).get(code)
        if entry:
            raw = entry[0]
            return boss_picker.DISPLAY.get(raw, raw)
    except Exception:
        pass
    return f'图鉴#{code}'


def visible_param_keys(entry, params):
    """Return parameter keys visible for ``entry`` under current ``params``."""
    values = params if isinstance(params, dict) else {}
    rules = {}
    controlled = set()
    for parent_key, cfg_type in entry.config_type.items():
        if isinstance(cfg_type, dict) and isinstance(cfg_type.get('sub_configs'), dict):
            sub_map = cfg_type['sub_configs']
            rules[parent_key] = sub_map
            for sub_keys in sub_map.values():
                controlled.update(sub_keys or ())

    def _is_hidden(key):
        spec = entry.config_type.get(key)
        return isinstance(spec, dict) and bool(spec.get('hidden', False))

    def _is_visible(key, visiting):
        if key in visiting or _is_hidden(key):
            return False
        checking = visiting | {key}
        for parent_key, sub_map in rules.items():
            if not any(key in (sub_keys or ()) for sub_keys in sub_map.values()):
                continue
            if not _is_visible(parent_key, checking):
                return False
            parent_val = values.get(parent_key, entry.default_config.get(parent_key))
            allowed = sub_map.get(parent_val, []) if not isinstance(parent_val, list) else []
            if key not in allowed:
                return False
        return True

    if not rules:
        return [key for key in entry.default_config if not _is_hidden(key)]

    ordered = []
    seen = set()

    def _collect(key):
        if key in seen or key not in entry.default_config or not _is_visible(key, set()):
            return
        seen.add(key)
        ordered.append(key)
        if key in rules:
            val = values.get(key, entry.default_config.get(key))
            for sub_key in (rules[key].get(val, []) if not isinstance(val, list) else []):
                _collect(sub_key)

    for key in entry.default_config:
        if key not in controlled:
            _collect(key)
    return ordered


def format_nest_targets_summary(raw_targets):
    if not isinstance(raw_targets, dict) or not raw_targets:
        return ''
    parts = []
    for group in ('Tacet Discord Nest', 'Nightmare Purification'):
        nums = raw_targets.get(group)
        if isinstance(nums, (list, tuple)) and nums:
            parts.append(f'{format_option_value(group)} {len(nums)} 项')
    return '、'.join(parts)


def describe_params(entry, params):
    """Readable ``key value`` pairs for a step's current settings.

    Used by the editor's step list and the routine page preview; values are
    resolved against the entry defaults so a partially written params dict
    still reads correctly.
    """
    pairs = []
    values = params if isinstance(params, dict) else {}
    boss_portrait_id = values.get(BOSS_PORTRAIT_KEY, 0) if BOSS_PORTRAIT_KEY in entry.default_config else 0
    weekly_portrait_id = values.get(WEEKLY_PORTRAIT_KEY, 0) if WEEKLY_PORTRAIT_KEY in entry.default_config else 0
    for key in visible_param_keys(entry, values):
        default = entry.default_config[key]
        value = values.get(key, default)
        if key == BOSS_SERIAL_KEY and int(boss_portrait_id or 0) > 0:
            name = _format_portrait_name('field', boss_portrait_id)
            if name:
                pairs.append(f'强敌目标 {name}')
                continue
        if key == WEEKLY_SERIAL_KEY and int(weekly_portrait_id or 0) > 0:
            name = _format_portrait_name('weekly', weekly_portrait_id)
            if name:
                pairs.append(f'周本目标 {name}')
                continue
        if key == REDEEM_CODES_KEY:
            codes = parse_redeem_codes(value)
            if not codes:
                continue
            text = f'{len(codes)} 个'
        elif isinstance(value, bool):
            text = _TRUE_TEXT if value else _FALSE_TEXT
        elif isinstance(value, dict):
            if not value:
                continue
            text = ', '.join(f'{k}:{v}' for k, v in value.items())
        elif isinstance(value, (list, tuple)):
            text = '、'.join(format_option_value(item) for item in value if str(item))
            if not text:
                continue
        elif (
            value is None
            or value == ''
            or value == catalog.BOSS_LEVEL_FOLLOW_OPTION
            or value == catalog.FARM_ECHO_FOLLOW_OPTION
        ):
            continue
        else:
            text = format_option_value(value)
        pairs.append(f'{key} {text}')
    nest_summary = format_nest_targets_summary(values.get(NIGHTMARE_NEST_TARGETS_KEY))
    if nest_summary and NIGHTMARE_NEST_TARGETS_KEY in entry.default_config:
        pairs.append(f'{NIGHTMARE_NEST_TARGETS_KEY} {nest_summary}')
    return pairs


def stamina_text(entry):
    """``40 体力 / 次`` style caption, or an empty string for free steps."""
    return f'{entry.stamina} 体力 / 次' if entry.stamina else ''


def _count_schema():
    return {
        '次数': 0,
    }, {
        '次数': '刷取次数；0 表示刷到体力耗尽（战歌重奏请填 1~3）。',
    }, {
        '次数': {'min': 0, 'max': 99},
    }


def nightmare_nest_runtime_config(params):
    """Translate a routine step's params into NightmareNestTask settings.

    Kept here as a pure helper so the mapping can be tested without touching
    the compiled RoutineTask module or a live executor.
    """
    values = params if isinstance(params, dict) else {}
    raw_targets = values.get('刷取目标', list(NIGHTMARE_TARGETS))
    if not isinstance(raw_targets, (list, tuple)):
        raw_targets = [raw_targets]
    targets = [target for target in raw_targets if target in NIGHTMARE_TARGETS]
    if not targets:
        raise ValueError('请至少选择一个梦魇巢穴刷取目标。')
    mode = values.get('模式', NIGHTMARE_MODE_ALL)
    if mode not in NIGHTMARE_MODES:
        mode = NIGHTMARE_MODE_ALL
    cfg = {'Which to Farm': targets}
    filtered = {}
    raw_nested = values.get(NIGHTMARE_NEST_TARGETS_KEY)
    if isinstance(raw_nested, dict) and raw_nested:
        for group in targets:
            nums = raw_nested.get(group)
            if not isinstance(nums, (list, tuple)):
                continue
            limit = NIGHTMARE_NEST_LIMITS.get(group, 99)
            valid = sorted({int(n) for n in nums if isinstance(n, int) and 1 <= int(n) <= limit})
            if valid:
                filtered[group] = valid
    # Always pass _nest_targets (even {}) so standalone NightmareNestTask filters cannot leak.
    cfg['_nest_targets'] = filtered
    return cfg, mode


def _farm_echo_advanced_schema(include_skip_absorb=True):
    defaults = {
        FARM_ECHO_COMBAT_WAIT_KEY: 0,
        FARM_ECHO_PICKUP_KEY: catalog.FARM_ECHO_FOLLOW_OPTION,
        FARM_ECHO_LIBERATION_KEY: True,
        FARM_ECHO_HEALER_KEY: True,
    }
    descs = {
        FARM_ECHO_COMBAT_WAIT_KEY: '每次开战前等待秒数（0 表示跟随 BOSS 模板）。',
        FARM_ECHO_PICKUP_KEY: '击败 BOSS 后拾取声骸的方式；选「跟随任务」则沿用「刷取声骸」任务设置。',
        FARM_ECHO_LIBERATION_KEY: '关闭可节省部分简单 BOSS 的技能动画时间。',
        FARM_ECHO_HEALER_KEY: '战斗前后切治疗角色以提升生存能力。',
    }
    types = {
        FARM_ECHO_COMBAT_WAIT_KEY: {'min': 0, 'max': 30},
        FARM_ECHO_PICKUP_KEY: {
            'type': 'drop_down',
            'options': list(catalog.FARM_ECHO_PICKUP_OPTIONS),
            'option_labels': {opt: format_option_value(opt) for opt in catalog.FARM_ECHO_PICKUP_OPTIONS},
        },
        FARM_ECHO_LIBERATION_KEY: {},
        FARM_ECHO_HEALER_KEY: {},
    }
    if include_skip_absorb:
        defaults[FARM_ECHO_SKIP_ABSORB_KEY] = False
        descs[FARM_ECHO_SKIP_ABSORB_KEY] = '击败 BOSS 后跳过自动吸收声骸（仅不领奖的刷声骸流程生效）。'
        types[FARM_ECHO_SKIP_ABSORB_KEY] = {}
    return defaults, descs, types


def _build_entries():
    count_default, count_desc, count_type = _count_schema()
    days_default, days_desc, days_type = _run_days_schema()
    echo_adv_default, echo_adv_desc, echo_adv_type = _farm_echo_advanced_schema(include_skip_absorb=True)
    echo_claim_adv_default, echo_claim_adv_desc, echo_claim_adv_type = _farm_echo_advanced_schema(include_skip_absorb=False)
    forgery_regions = catalog.forgery_region_names()
    forgery_total = len(forgery_regions) * len(catalog.forgery_weapon_types())
    tacet_zones = catalog.tacet_zones()
    boss_names = catalog.boss_challenges()
    weekly_names = catalog.weekly_display_names()
    weekly_days_desc = {
        RUN_DAYS_KEY: '从所选星期开始执行；本周后续日期若仍有剩余次数/未完成会自动继续刷取，直到刷完或周一 04:00 重置；选「不限制」则每天可跑。',
    }
    entries = [
        RoutineEntry('claim_daily', '领取活跃度奖励 / 邮件', '奖励',
                     {USE_ECHO_BOX_KEY: False},
                     {USE_ECHO_BOX_KEY:
                      '仅在「累计消耗180点结晶波片」任务已完成且活跃度仍不足 100 时，用一个声骸箱补齐活跃度后重新尝试领取。'},
                     {USE_ECHO_BOX_KEY: {}},
                     description='领取每日活跃度宝箱，并清空邮箱奖励；不消耗体力。',
                     icon='bell'),
        RoutineEntry('battle_pass', '领取先约电台经验与等级奖励', '奖励',
                     {}, {}, {},
                     description='收取先约电台的每日经验，并领取已解锁的等级奖励。',
                     icon='pulse'),
        RoutineEntry('weekly_garden', '周度游历奖励（梦幻游园）', '奖励',
                     deepcopy(days_default), deepcopy(weekly_days_desc), deepcopy(days_type),
                     description='梦幻游园的周度游历奖励，从设定运行日起执行，未完成时本周后续日期继续补完。',
                     icon='calendar'),
        RoutineEntry('redeem_code', REDEEM_TASK_NAME, '奖励',
                     {REDEEM_CODES_KEY: '', REDEEM_SKIP_KEY: True, REDEEM_CLAIM_MAIL_KEY: True},
                     {REDEEM_CODES_KEY: '支持填写多个兑换码（每行一个，或用逗号、分号、空格分隔）；留空时跳过。',
                      REDEEM_SKIP_KEY: '同一账号已兑换成功或已失效/过期的兑换码自动跳过，避免每天重复操作。',
                      REDEEM_CLAIM_MAIL_KEY: '成功兑换至少 1 个兑换码后，自动打开邮箱领取奖励。'},
                     {REDEEM_CODES_KEY: {'type': 'text_edit'},
                      REDEEM_SKIP_KEY: {},
                      REDEEM_CLAIM_MAIL_KEY: {}},
                     description='自动打开设置内的兑换码窗口依次填入多个兑换码并确认领取，不消耗体力。',
                     icon='code'),
        RoutineEntry('simulation', '模拟领域', '清体力',
                     {'地区': catalog.simulation_regions()[0],
                      '材料': 'Shell Credit',
                      AUTO_LATEST_STEP_KEY: False,
                      **count_default},
                     {'地区': '自动 / 按地区选择；一次 40 体力。',
                      '材料': '共鸣者经验 / 武器经验 / 贝币；一次 40 体力。',
                      AUTO_LATEST_STEP_KEY: '即使未将地区设为「自动」，开启后也会自动选择对应材料最新可直接挑战的副本（跳过未开图区域）。',
                      **count_desc},
                     {'地区': {'type': 'drop_down',
                               'options': [catalog.AUTO_LATEST_OPTION, *catalog.simulation_regions()]},
                      '材料': {'type': 'drop_down',
                               'options': catalog.simulation_options(),
                               'option_icons': catalog.simulation_material_icons(),
                               'option_labels': {opt: format_option_value(opt) for opt in catalog.simulation_options()}},
                      AUTO_LATEST_STEP_KEY: {},
                      **count_type},
                     description='在模拟领域消耗体力，换取共鸣者经验、武器经验或贝币。',
                     icon='bolt', stamina=40),
        RoutineEntry('forgery', '凝素领域', '清体力',
                     {'地区': forgery_regions[0],
                      FORGERY_SERIAL_KEY: 1,
                      '武器类型': catalog.forgery_weapon_types()[0],
                      AUTO_LATEST_STEP_KEY: False,
                      **count_default},
                     {'地区': '按编号 / 自动 / 按地区选择；一次 40 体力。',
                      FORGERY_SERIAL_KEY: 'F2 列表中第几个凝素领域（从 1 开始）。',
                      '武器类型': '长刃 / 迅刃 / 佩枪 / 臂铠 / 音感仪。',
                      AUTO_LATEST_STEP_KEY: '即使未将地区设为「自动」，开启后也会自动选择对应武器最新可直接挑战的副本（跳过未开图区域）。',
                      **count_desc},
                     {'地区': {'type': 'drop_down',
                               'options': [catalog.BY_SERIAL_OPTION, catalog.AUTO_LATEST_OPTION, *forgery_regions],
                               'sub_configs': {
                                   catalog.BY_SERIAL_OPTION: [FORGERY_SERIAL_KEY],
                                   **{opt: [] for opt in (catalog.AUTO_LATEST_OPTION, *forgery_regions)},
                               }},
                      FORGERY_SERIAL_KEY: {'min': 1, 'max': max(1, forgery_total)},
                      '武器类型': {'type': 'drop_down',
                                 'options': catalog.forgery_weapon_types(),
                                 'option_icons': catalog.forgery_weapon_icons()},
                      AUTO_LATEST_STEP_KEY: {},
                      **count_type},
                     description='凝素领域产出武器与技能素材，按地区与武器类型选择副本。',
                     icon='layers', stamina=40),
        RoutineEntry('tacet', '无音清剿', '清体力',
                     {'无音区': tacet_zones[0],
                      TACET_SERIAL_KEY: 1,
                      AUTO_LATEST_STEP_KEY: False,
                      **count_default},
                     {'无音区': '按编号 / 自动 / 从 F2 手册从上往下选择；一次 60 体力。',
                      TACET_SERIAL_KEY: 'F2 列表中第几个无音区（简中 16:9 支持头像与名称核对）。',
                      AUTO_LATEST_STEP_KEY: '即使未将无音区设为「自动」，开启后也会从上往下选择最新可直接挑战的无音区（跳过未开图区域）。',
                      **count_desc},
                     {'无音区': {'type': 'drop_down',
                                'options': [catalog.BY_SERIAL_OPTION, catalog.AUTO_LATEST_OPTION, *tacet_zones],
                                'option_icons': catalog.tacet_zone_icons(),
                                'sub_configs': {
                                    catalog.BY_SERIAL_OPTION: [TACET_SERIAL_KEY],
                                    **{opt: [] for opt in (catalog.AUTO_LATEST_OPTION, *tacet_zones)},
                                }},
                      TACET_SERIAL_KEY: {'min': 1, 'max': max(1, len(tacet_zones))},
                      AUTO_LATEST_STEP_KEY: {},
                      **count_type},
                     description='无音清剿产出声骸与调谐素材，无音区按 F2 手册顺序选择。',
                     icon='grid', stamina=60),
        RoutineEntry('nightmare_nest', '梦魇巢穴', '声骸',
                     {'模式': NIGHTMARE_MODE_ALL,
                      '刷取目标': list(NIGHTMARE_TARGETS),
                      NIGHTMARE_NEST_TARGETS_KEY: {},
                      **days_default},
                     {'模式': '全部刷取所有可用巢穴；仅补日常声骸则拿到 1 个声骸即停。',
                      '刷取目标': '梦魇聚落 / 残象聚落；可多选，至少保留一项（简中 16:9 支持细分聚落目标）。',
                      NIGHTMARE_NEST_TARGETS_KEY: '细分的聚落编号映射（由聚落目标选择器维护）。',
                      **days_desc},
                     {'模式': {'type': 'drop_down', 'options': list(NIGHTMARE_MODES)},
                      '刷取目标': {'type': 'multi_selection', 'options': list(NIGHTMARE_TARGETS)},
                      NIGHTMARE_NEST_TARGETS_KEY: {'hidden': True},
                      **days_type},
                     description='自动清梦魇巢穴或仅补一个日常声骸，不消耗体力。',
                     icon='bug', stamina=0),
        RoutineEntry('farm_4c_echo', '刷4C声骸', '声骸',
                     {'BOSS': catalog.echo_4c_bosses()[0],
                      BOSS_LEVEL_KEY: catalog.BOSS_LEVEL_FOLLOW_OPTION,
                      '次数': 1,
                      **deepcopy(echo_adv_default)},
                     {'BOSS': '选择讨伐强敌或战歌重奏副本 BOSS，只刷 4C 声骸，不领取体力奖励。',
                      BOSS_LEVEL_KEY: '副本等级；选「跟随任务」则沿用「刷取声骸」任务中的 Boss Level 设置。',
                      '次数': '刷取 4C 声骸次数；填 0 表示持续刷取（不限次数）。',
                      **deepcopy(echo_adv_desc)},
                     {'BOSS': {'type': 'drop_down',
                               'options': catalog.echo_4c_bosses(),
                               'option_icons': catalog.echo_4c_boss_icons(),
                               'option_labels': catalog.echo_4c_boss_labels()},
                      BOSS_LEVEL_KEY: {'type': 'drop_down',
                                       'options': list(catalog.BOSS_LEVEL_OPTIONS)},
                      '次数': {'min': 0, 'max': 9999},
                      **deepcopy(echo_adv_type)},
                     description='击败所选讨伐强敌或战歌重奏 BOSS 仅拾取 4C 声骸，不领取副本奖励、不消耗体力。',
                     icon='refresh', stamina=0),
        RoutineEntry('boss_challenge', '讨伐强敌', '清体力',
                     {'BOSS': boss_names[0],
                      BOSS_SERIAL_KEY: 1,
                      BOSS_PORTRAIT_KEY: 0,
                      BOSS_LEVEL_KEY: catalog.BOSS_LEVEL_FOLLOW_OPTION,
                      '次数': 1,
                      **deepcopy(echo_claim_adv_default)},
                     {'BOSS': '按编号 / 指定强敌获取共鸣者突破材料（领取奖励，一次 60 体力）。',
                      BOSS_SERIAL_KEY: 'F2 列表中第几个讨伐强敌（简中 16:9 支持头像与名称核对及补录）。',
                      BOSS_PORTRAIT_KEY: '图鉴头像编号（由强敌选择器维护）。',
                      BOSS_LEVEL_KEY: '副本等级；选「跟随任务」则沿用「刷取声骸」任务中的 Boss Level 设置。',
                      '次数': '重复挑战并领奖次数；填 0 表示刷到体力耗尽。',
                      **deepcopy(echo_claim_adv_desc)},
                     {'BOSS': {'type': 'drop_down',
                               'options': [catalog.BY_SERIAL_OPTION, *boss_names],
                               'option_icons': catalog.boss_challenge_icons(),
                               'option_labels': catalog.boss_challenge_labels(),
                               'sub_configs': {
                                   catalog.BY_SERIAL_OPTION: [BOSS_SERIAL_KEY],
                                   **{opt: [] for opt in boss_names},
                               }},
                      BOSS_SERIAL_KEY: {'min': 1, 'max': max(1, len(boss_names))},
                      BOSS_PORTRAIT_KEY: {'hidden': True},
                      BOSS_LEVEL_KEY: {'type': 'drop_down',
                                       'options': list(catalog.BOSS_LEVEL_OPTIONS)},
                      '次数': count_type['次数'],
                      **deepcopy(echo_claim_adv_type)},
                     description='反复讨伐强敌并领取奖励（计入体力消耗），获取共鸣者突破材料。',
                     icon='scan', stamina=60),
        RoutineEntry('weekly_boss', '战歌重奏', '周常',
                     {'周本': weekly_names[0],
                      WEEKLY_SERIAL_KEY: 1,
                      WEEKLY_PORTRAIT_KEY: 0,
                      AUTO_LATEST_STEP_KEY: False,
                      BOSS_LEVEL_KEY: catalog.BOSS_LEVEL_FOLLOW_OPTION,
                      '次数': 3,
                      **deepcopy(echo_claim_adv_default),
                      **days_default},
                     {'周本': '按编号 / 自动 / 按 BOSS 名称展示，实际按副本名称查找；一次 60 体力。',
                      WEEKLY_SERIAL_KEY: 'F2 列表中第几个战歌重奏（简中 16:9 支持头像与名称核对及补录）。',
                      WEEKLY_PORTRAIT_KEY: '图鉴头像编号（由周本选择器维护）。',
                      AUTO_LATEST_STEP_KEY: '即使未将周本设为「自动」，开启后也会从上往下选择最新可直接挑战的战歌重奏副本（跳过未开图区域）。',
                      BOSS_LEVEL_KEY: '副本等级；选「跟随任务」则沿用「刷取声骸」任务中的 Boss Level 设置。',
                      '次数': '单日最多刷取次数（每周上限 3 次）；例如填 1 可每天打 1 次直到本周 0/3 清完；填 0 表示按周上限与体力刷取。',
                      **deepcopy(echo_claim_adv_desc),
                      **weekly_days_desc},
                     {'周本': {'type': 'drop_down',
                               'options': [catalog.BY_SERIAL_OPTION, catalog.AUTO_LATEST_OPTION, *weekly_names],
                               'option_icons': catalog.weekly_boss_icons(),
                               'option_labels': catalog.weekly_boss_labels(),
                               'sub_configs': {
                                   catalog.BY_SERIAL_OPTION: [WEEKLY_SERIAL_KEY],
                                   catalog.AUTO_LATEST_OPTION: [],
                                   **{opt: [AUTO_LATEST_STEP_KEY] for opt in weekly_names},
                               }},
                      WEEKLY_SERIAL_KEY: {'min': 1, 'max': max(1, len(weekly_names))},
                      WEEKLY_PORTRAIT_KEY: {'hidden': True},
                      AUTO_LATEST_STEP_KEY: {},
                      BOSS_LEVEL_KEY: {'type': 'drop_down',
                                       'options': list(catalog.BOSS_LEVEL_OPTIONS)},
                      '次数': {'min': 0, 'max': 3},
                      **deepcopy(echo_claim_adv_type),
                      **days_type},
                     description='战歌重奏为周常副本，领取奖励计入体力消耗，每周最多三次；设定的运行日起若本周仍有剩余次数会自动继续刷取直到清完。',
                     icon='history', stamina=60),
        RoutineEntry('training_guide', '培养目标自动补齐', '清体力',
                     {'目标角色': '', '体力预算': 240,
                      '补凝素领域': True, '补讨伐强敌': True, '补战歌重奏': False},
                     {'目标角色': '角色中文名；留空用游戏当前培养目标。',
                      '体力预算': '本次运行总预算；0 表示不限。凝素 40 / 讨伐·战歌 60。',
                      '补凝素领域': '自动补齐武器与技能素材缺口。',
                      '补讨伐强敌': '自动补齐共鸣者突破材料缺口。',
                      '补战歌重奏': '自动补齐技能升级材料缺口。'},
                     {'目标角色': {'type': 'drop_down',
                                 'options': catalog.training_role_options_and_icons()[0],
                                 'option_labels': catalog.training_role_options_and_icons()[1],
                                 'option_icons': catalog.training_role_options_and_icons()[2]},
                      '体力预算': {'min': 0, 'max': 100000},
                      '补凝素领域': {}, '补讨伐强敌': {}, '补战歌重奏': {}},
                     description='读成长目标与材料缺口，自动安排要刷的副本。',
                     icon='tasks'),
        RoutineEntry('ak_start', '启动 AK 加速器', '工具',
                     {AK_SERVER_KEY: AK_SERVER_GLOBAL},
                     {AK_SERVER_KEY: '仅在该服务器执行加速；选「不限服务器」时总是启动。'},
                     {AK_SERVER_KEY: {'type': 'drop_down', 'options': list(AK_SERVER_OPTIONS)}},
                     description='用 AK 一键协议加速鸣潮国际服（gameid 4642）；失败只记日志，不影响后续步骤。',
                     icon='bolt'),
        RoutineEntry('ak_stop', '停止 AK 加速器', '工具',
                     {AK_SERVER_KEY: AK_SERVER_GLOBAL},
                     {AK_SERVER_KEY: '仅在该服务器执行停止；选「不限服务器」时总是停止。'},
                     {AK_SERVER_KEY: {'type': 'drop_down', 'options': list(AK_SERVER_OPTIONS)}},
                     description='停止 AK 加速与计时并退出 AK 客户端；可放在计划末尾，失败只记日志。',
                     icon='stop'),
        RoutineEntry('endgame_tower', '自动深塔', '周期活动',
                     {**days_default, '失败重试次数': 1, '只编队不开打': False, '满印记的层也打': False, '只打这些层': '',
                      ENDGAME_SHOTS_KEY: False},
                     {**days_desc,
                      '失败重试次数': '一层打输了再打几次，用完跳过这层。',
                      '只编队不开打': '只进塔编好队就退回，不点开启挑战。',
                      '满印记的层也打': '三个印记都拿了的层默认跳过；开启则重打。',
                      '只打这些层': '留空表示配队里的层都打；例如填「深境3, 残响4」。',
                      ENDGAME_SHOTS_KEY: '每层保存调试过程截图（用于排查识别问题）。'},
                     {**days_type,
                      '失败重试次数': {'min': 0, 'max': 5},
                      '只编队不开打': {},
                      '满印记的层也打': {},
                      '只打这些层': {'type': 'line_edit'},
                      ENDGAME_SHOTS_KEY: {}},
                     description='按「自动打本」页的配队自动挑战逆境深塔，满印记自动跳过。',
                     icon='layers'),
        RoutineEntry('endgame_matrix', '自动矩阵', '周期活动',
                     {**days_default,
                      '打哪个': '奇点扩张',
                      '增幅回路选第几个': 1,
                      '最多打几队': 0,
                      '总积分到多少就停': 0,
                      '避开怪抗的属性': True,
                      '只编队不开打': False,
                      '低于几级算没练': 90,
                      '没练的角色': '用模板角色',
                      '这些角色也用模板': '',
                      ENDGAME_SHOTS_KEY: False},
                     {**days_desc,
                      '打哪个': '选择要挑战的终焉矩阵子模式。',
                      '增幅回路选第几个': '配队表未单独选增幅时按从左到右位置选择 (1~4)。',
                      '最多打几队': '0 表示打到疲劳用完。',
                      '总积分到多少就停': '奇点扩张总积分达到此值即停止（0 表示不限）。',
                      '避开怪抗的属性': '怪抗某个属性时，优先上主C不是该属性的队。',
                      '只编队不开打': '只编好队、选好增幅就退回，不点前往。',
                      '低于几级算没练': '编队时读卡上自己练到几级，低于此值视为未练。',
                      '没练的角色': '未练角色从「模板角色」里选（90级），或不上场。',
                      '这些角色也用模板': '额外点名使用模板角色的名字，如：秧秧, 桃祈。',
                      ENDGAME_SHOTS_KEY: '每队保存调试过程截图（用于排查识别问题）。'},
                     {**days_type,
                      '打哪个': {'type': 'drop_down', 'options': ['奇点扩张', '稳态协议']},
                      '增幅回路选第几个': {'min': 1, 'max': 4},
                      '最多打几队': {'min': 0, 'max': 99},
                      '总积分到多少就停': {'min': 0, 'max': 1000000},
                      '避开怪抗的属性': {},
                      '只编队不开打': {},
                      '低于几级算没练': {'min': 1, 'max': 120},
                      '没练的角色': {'type': 'drop_down', 'options': ['用模板角色', '不上场']},
                      '这些角色也用模板': {'type': 'line_edit'},
                      ENDGAME_SHOTS_KEY: {}},
                     description='按「自动打本」页的配队自动挑战终焉矩阵。',
                     icon='grid'),
        RoutineEntry('endgame_wastes', '自动海墟', '周期活动',
                     {**days_default, '只编队不开打': False, '满分的层跳过': True, '自动换信物': True,
                      ENDGAME_SHOTS_KEY: False},
                     {**days_desc,
                      '只编队不开打': '只编好每层两队与信物就退回，不点开始挑战。',
                      '满分的层跳过': '总分已达 S 的层自动跳过。',
                      '自动换信物': '按配队表自动切换信物；关闭则保留当前所带信物。',
                      ENDGAME_SHOTS_KEY: '每层保存调试过程截图（用于排查识别问题）。'},
                     {**days_type,
                      '只编队不开打': {},
                      '满分的层跳过': {},
                      '自动换信物': {},
                      ENDGAME_SHOTS_KEY: {}},
                     description='按「自动打本」页的配队自动挑战冥歌海墟。',
                     icon='pulse'),
        RoutineEntry('scan_roster', '扫描角色库', '周期活动',
                     {**days_default, '同时识别共鸣链': True, '覆盖未拥有状态': True},
                     {**days_desc,
                      '同时识别共鸣链': '切换到共鸣链页签自动识别 0~6 链（会多花约 1 秒/角色）。',
                      '覆盖未拥有状态': '按本次扫描结果覆盖当前账号已勾选的可用角色。'},
                     {**days_type,
                      '同时识别共鸣链': {},
                      '覆盖未拥有状态': {}},
                     description='打开游戏共鸣者界面自动识别已拥有角色与共鸣链，保存到当前账号角色库。',
                     icon='users'),
        RoutineEntry('merge_echo', '合成弃置声骸', '声骸',
                     {**days_default, MERGE_STANDARD_FUSION_KEY: False},
                     {**days_desc,
                      MERGE_STANDARD_FUSION_KEY: '开启后使用数据坞常规融合（仅简中；请提前锁定所有需要保留的声骸）。'},
                     {**days_type, MERGE_STANDARD_FUSION_KEY: {}},
                     description='自动合成背包中已弃置的声骸，默认需满 1000 个按 100 个/批处理。',
                     icon='refresh'),
        RoutineEntry('cultivation', '刷共鸣者材料', '清体力',
                     {CULTIVATION_ASCENSION_KEY: True,
                      CULTIVATION_SKILL_KEY: True,
                      CULTIVATION_TACET_KEY: True,
                      CULTIVATION_NIGHTMARE_KEY: True},
                     {CULTIVATION_ASCENSION_KEY: '按当前培养目标刷取共鸣者突破材料。',
                      CULTIVATION_SKILL_KEY: '按当前培养目标刷取技能升级材料（周本）。',
                      CULTIVATION_TACET_KEY: '材料刷满后用剩余体力刷对应声骸套装的无音区。',
                      CULTIVATION_NIGHTMARE_KEY: '清理对应声骸套装的梦魇巢穴（不消耗体力）。'},
                     {CULTIVATION_ASCENSION_KEY: {},
                      CULTIVATION_SKILL_KEY: {},
                      CULTIVATION_TACET_KEY: {},
                      CULTIVATION_NIGHTMARE_KEY: {}},
                     description='按索拉指南培养目标自动刷取突破材料、技能材料、套装无音区与梦魇巢穴（简中 16:9）。',
                     icon='layers', stamina=60),
        RoutineEntry('main_quest', '自动主线任务', '探索',
                     {**days_default,
                      MAIN_QUEST_SKIP_DIALOG_KEY: True,
                      MAIN_QUEST_AUTO_COMBAT_KEY: True,
                      MAIN_QUEST_FAST_TRAVEL_KEY: True,
                      MAIN_QUEST_STUCK_TIMEOUT_KEY: 20,
                      MAIN_QUEST_NON_WORLD_TIMEOUT_KEY: 30},
                     {**days_desc,
                      MAIN_QUEST_SKIP_DIALOG_KEY: '自动跳过或推进主线对话、选项与飞讯消息。',
                      MAIN_QUEST_AUTO_COMBAT_KEY: '自动处理主线任务中的战斗。',
                      MAIN_QUEST_FAST_TRAVEL_KEY: '目标较远时自动传送至附近信标。',
                      MAIN_QUEST_STUCK_TIMEOUT_KEY: '大世界导航无进度多少秒后请求协助。',
                      MAIN_QUEST_NON_WORLD_TIMEOUT_KEY: '非大世界界面无进度多少秒后请求协助。'},
                     {**days_type,
                      MAIN_QUEST_SKIP_DIALOG_KEY: {},
                      MAIN_QUEST_AUTO_COMBAT_KEY: {},
                      MAIN_QUEST_FAST_TRAVEL_KEY: {},
                      MAIN_QUEST_STUCK_TIMEOUT_KEY: {'min': 5, 'max': 300},
                      MAIN_QUEST_NON_WORLD_TIMEOUT_KEY: {'min': 5, 'max': 300}},
                     description='自动推进主线潮汐任务，含对话、战斗、跑图与交互（无人值守模式下卡住超时自动中止本步骤）。',
                     icon='globe'),
    ]
    return entries


ENTRIES = _build_entries()
ENTRIES_BY_ID = {entry.task_id: entry for entry in ENTRIES}


def default_items():
    """A reasonable first-run plan: rewards first, then stamina until empty."""
    return [
        {'id': 'claim_daily', 'enabled': True,
         'params': deepcopy(ENTRIES_BY_ID['claim_daily'].default_config)},
        {'id': 'battle_pass', 'enabled': True, 'params': {}},
        {'id': 'weekly_garden', 'enabled': True, 'params': {}},
        {'id': 'weekly_boss', 'enabled': False,
         'params': deepcopy(ENTRIES_BY_ID['weekly_boss'].default_config)},
        {'id': 'simulation', 'enabled': False,
         'params': deepcopy(ENTRIES_BY_ID['simulation'].default_config)},
        {'id': 'forgery', 'enabled': True,
         'params': deepcopy(ENTRIES_BY_ID['forgery'].default_config)},
        {'id': 'tacet', 'enabled': False,
         'params': deepcopy(ENTRIES_BY_ID['tacet'].default_config)},
        {'id': 'boss_challenge', 'enabled': False,
         'params': deepcopy(ENTRIES_BY_ID['boss_challenge'].default_config)},
        {'id': 'farm_4c_echo', 'enabled': False,
         'params': deepcopy(ENTRIES_BY_ID['farm_4c_echo'].default_config)},
        {'id': 'redeem_code', 'enabled': False,
         'params': deepcopy(ENTRIES_BY_ID['redeem_code'].default_config)},
    ]


def new_item(task_id):
    """Create a fresh step with a unique id so the same task can appear twice."""
    entry = ENTRIES_BY_ID.get(task_id)
    if entry is None:
        raise ValueError(f'Unknown routine item: {task_id}')
    return {
        'id': task_id,
        'uid': uuid.uuid4().hex,
        'enabled': True,
        'params': deepcopy(entry.default_config),
    }


def normalize_items(items):
    """Validate items, fill params, assign uids. Keeps duplicates on purpose."""
    raw = items if isinstance(items, list) else []
    normalized = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        task_id = item.get('id')
        entry = ENTRIES_BY_ID.get(task_id)
        if entry is None:
            continue
        params = deepcopy(entry.default_config)
        if isinstance(item.get('params'), dict):
            params.update({key: value for key, value in item['params'].items()
                           if key in entry.default_config})
        if RUN_DAYS_KEY in params:
            params[RUN_DAYS_KEY] = _normalize_run_days(params[RUN_DAYS_KEY])
        if task_id == 'tacet' and '无音区' in params:
            params['无音区'] = catalog.normalize_tacet_zone(params['无音区'])
        uid = item.get('uid')
        if not isinstance(uid, str) or not uid:
            uid = uuid.uuid4().hex
        normalized.append({'id': task_id, 'uid': uid,
                           'enabled': bool(item.get('enabled', False)),
                           'params': params})
    return normalized


def normalize_plans(plans):
    if not isinstance(plans, dict) or not plans:
        return {DEFAULT_PLAN_NAME: default_items()}
    normalized = {}
    for name, items in plans.items():
        if isinstance(name, str) and name.strip():
            normalized[name.strip()] = normalize_items(items)
    return normalized or {DEFAULT_PLAN_NAME: default_items()}


def _safe_nonneg_int(value, default):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def default_plan_settings(fallback=None):
    fb = fallback if isinstance(fallback, dict) else {}
    return {
        PLAN_WAIT_STAMINA_KEY: bool(fb.get(PLAN_WAIT_STAMINA_KEY, False)),
        PLAN_STAMINA_GAP_KEY: _safe_nonneg_int(fb.get(PLAN_STAMINA_GAP_KEY, 10), 10),
        PLAN_USE_BACKUP_CRYSTAL_KEY: bool(fb.get(PLAN_USE_BACKUP_CRYSTAL_KEY, False)),
        PLAN_BACKUP_CRYSTAL_MAX_KEY: _safe_nonneg_int(fb.get(PLAN_BACKUP_CRYSTAL_MAX_KEY, 5), 5),
        PLAN_EXIT_AFTER_KEY: bool(fb.get(PLAN_EXIT_AFTER_KEY, False)),
    }


def normalize_plan_settings(raw, plan_names=None, fallback=None):
    allowed_names = (
        {str(n).strip() for n in plan_names if isinstance(n, str) and n.strip()}
        if plan_names is not None else None
    )
    result = {}
    if isinstance(raw, dict):
        for name, cfg in raw.items():
            if not isinstance(name, str) or not name.strip():
                continue
            key = name.strip()
            if allowed_names is not None and key not in allowed_names:
                continue
            item = default_plan_settings(fallback)
            if isinstance(cfg, dict):
                if PLAN_WAIT_STAMINA_KEY in cfg:
                    item[PLAN_WAIT_STAMINA_KEY] = bool(cfg[PLAN_WAIT_STAMINA_KEY])
                if PLAN_STAMINA_GAP_KEY in cfg:
                    item[PLAN_STAMINA_GAP_KEY] = _safe_nonneg_int(
                        cfg[PLAN_STAMINA_GAP_KEY], item[PLAN_STAMINA_GAP_KEY]
                    )
                if PLAN_USE_BACKUP_CRYSTAL_KEY in cfg:
                    item[PLAN_USE_BACKUP_CRYSTAL_KEY] = bool(cfg[PLAN_USE_BACKUP_CRYSTAL_KEY])
                if PLAN_BACKUP_CRYSTAL_MAX_KEY in cfg:
                    item[PLAN_BACKUP_CRYSTAL_MAX_KEY] = _safe_nonneg_int(
                        cfg[PLAN_BACKUP_CRYSTAL_MAX_KEY], item[PLAN_BACKUP_CRYSTAL_MAX_KEY]
                    )
                if PLAN_EXIT_AFTER_KEY in cfg:
                    item[PLAN_EXIT_AFTER_KEY] = bool(cfg[PLAN_EXIT_AFTER_KEY])
            result[key] = item
    if allowed_names is not None:
        for key in allowed_names:
            result.setdefault(key, default_plan_settings(fallback))
    return result


class RoutinePlanStore:
    """Atomic JSON store; independent of the framework Config merge rules."""

    def __init__(self, folder='configs'):
        self.path = Path(folder) / 'RoutinePlans.json'
        self.settings_path = Path(folder) / 'RoutinePlanSettings.json'

    def load_settings(self, plan_names=None, fallback=None):
        if not self.settings_path.exists():
            return normalize_plan_settings({}, plan_names=plan_names, fallback=fallback)
        try:
            with self.settings_path.open(encoding='utf-8') as stream:
                raw = json.load(stream)
        except (OSError, ValueError):
            return normalize_plan_settings({}, plan_names=plan_names, fallback=fallback)
        return normalize_plan_settings(raw, plan_names=plan_names, fallback=fallback)

    def settings_for(self, plan_name, fallback=None):
        settings = self.load_settings(fallback=fallback)
        return settings.get(plan_name, default_plan_settings(fallback))

    def save_settings(self, settings, plan_names=None):
        normalized = normalize_plan_settings(settings, plan_names=plan_names)
        content = json.dumps(normalized, ensure_ascii=False, indent=2, allow_nan=False)
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.settings_path.parent,
                                             prefix='.RoutinePlanSettings-', suffix='.tmp',
                                             delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(content + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.settings_path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
        return normalized

    def load(self):
        if not self.path.exists():
            return {DEFAULT_PLAN_NAME: default_items()}
        with self.path.open(encoding='utf-8') as stream:
            plans = json.load(stream)
        return normalize_plans(plans)

    def save(self, plans):
        normalized = normalize_plans(plans)
        content = json.dumps(normalized, ensure_ascii=False, indent=2, allow_nan=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                                             prefix='.RoutinePlans-', suffix='.tmp',
                                             delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(content + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
        return normalized


class PlanItemConfig(dict):
    """ConfigForm-compatible view over one plan item's params."""

    def __init__(self, values, defaults, on_change=None):
        self.default = deepcopy(defaults)
        self.on_change = on_change
        super().__init__(deepcopy(defaults))
        if isinstance(values, dict):
            self.update(deepcopy(values))

    def get_default(self, key):
        return deepcopy(self.default.get(key))

    def has_user_config(self):
        return bool(self.default)

    def reset_to_default(self):
        dict.clear(self)
        dict.update(deepcopy(self.default))
        self._notify()

    def save_file(self):
        pass

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self._notify()

    def _notify(self):
        if self.on_change is not None:
            self.on_change(dict(self))


class RoutinePlanAccountStore:
    """Optional per-plan account binding, kept separate from the plans file.

    Maps plan name -> multi-account ``account_key``. Storing this in its own
    JSON means older RoutinePlans.json files stay byte-for-byte valid and a
    plan with no entry here runs exactly as before (on the current account).
    """

    def __init__(self, folder='configs'):
        self.path = Path(folder) / 'RoutinePlanAccounts.json'

    def load(self):
        if not self.path.exists():
            return {}
        try:
            with self.path.open(encoding='utf-8') as stream:
                document = json.load(stream)
        except (OSError, ValueError):
            return {}
        if not isinstance(document, dict):
            return {}
        return {str(name): str(key) for name, key in document.items()
                if isinstance(name, str) and isinstance(key, str) and key.strip()}

    def get(self, plan_name):
        return self.load().get(str(plan_name))

    def set(self, plan_name, account_key):
        accounts = self.load()
        if account_key is None or not str(account_key).strip():
            accounts.pop(str(plan_name), None)
        else:
            accounts[str(plan_name)] = str(account_key).strip()
        return self.save(accounts)

    def save(self, accounts):
        normalized = {str(name): str(key).strip() for name, key in accounts.items()
                      if isinstance(name, str) and isinstance(key, str) and key.strip()}
        content = json.dumps(normalized, ensure_ascii=False, indent=2, allow_nan=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                                             prefix='.RoutinePlanAccounts-', suffix='.tmp',
                                             delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(content + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
        return normalized
