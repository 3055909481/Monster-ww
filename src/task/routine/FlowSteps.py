"""Custom task-flow step registry, persistence and pure adapters.

A flow is an ordered list of steps that drives the whole client lifecycle, e.g.
start CN client -> login account A -> run routine -> switch to account B -> run
routine -> exit CN client -> start global client -> ...

    [{"id": "start_game", "enabled": true,
      "params": {"服务器": "国服"}}, ...]

Everything in this module is plain Python on purpose: the editor, the runtime
task and the unit tests all share it, and it must stay importable without Mon,
PySide6 or any compiled/native module.
"""

import json
import os
import tempfile
import uuid
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from src.task.routine.AKStep import (
    AK_SERVER_ANY, AK_SERVER_GLOBAL, AK_SERVER_KEY, AK_SERVER_OPTIONS,
)
from src.task.routine.RedeemCodes import (
    REDEEM_CLAIM_MAIL_KEY, REDEEM_CODES_KEY, REDEEM_SKIP_KEY, REDEEM_TASK_NAME,
    parse_redeem_codes,
)
from src.task.routine.RoutineCatalog import (
    AUTO_LATEST_OPTION, BOSS_LEVEL_FOLLOW_OPTION, BOSS_LEVEL_OPTIONS,
    BY_SERIAL_OPTION, FARM_ECHO_FOLLOW_OPTION,
    FARM_ECHO_PICKUP_OPTIONS,
    boss_challenge_icons, boss_challenge_labels, boss_challenges,
    echo_4c_boss_icons, echo_4c_boss_labels, echo_4c_bosses,
    forgery_region_names, forgery_weapon_icons, forgery_weapon_types,
    normalize_tacet_zone,
    simulation_material_icons, simulation_options, simulation_regions,
    tacet_zone_icons, tacet_zones, training_role_options_and_icons,
    weekly_boss_icons, weekly_boss_labels, weekly_display_names,
)
from src.task.routine.RoutinePlans import (
    AUTO_LATEST_STEP_KEY, BOSS_PORTRAIT_KEY, BOSS_SERIAL_KEY,
    CULTIVATION_ASCENSION_KEY, CULTIVATION_NIGHTMARE_KEY,
    CULTIVATION_SKILL_KEY, CULTIVATION_TACET_KEY, ENDGAME_SHOTS_KEY,
    FORGERY_SERIAL_KEY,
    MAIN_QUEST_AUTO_COMBAT_KEY, MAIN_QUEST_FAST_TRAVEL_KEY,
    MAIN_QUEST_NON_WORLD_TIMEOUT_KEY, MAIN_QUEST_SKIP_DIALOG_KEY,
    MAIN_QUEST_STUCK_TIMEOUT_KEY, MERGE_STANDARD_FUSION_KEY,
    NIGHTMARE_MODE_ALL, NIGHTMARE_MODES, NIGHTMARE_NEST_TARGETS_KEY,
    NIGHTMARE_TARGETS, TACET_SERIAL_KEY, USE_ECHO_BOX_KEY,
    WEEKLY_PORTRAIT_KEY, WEEKLY_SERIAL_KEY,
    _format_portrait_name, format_nest_targets_summary, format_option_value,
)

DEFAULT_FLOW_NAME = '默认流程'
FLOW_SELECTOR = 'Custom Flow'
EDIT_FLOWS = 'Configure Custom Flows'

FLOW_WAIT_STAMINA_KEY = '等待体力恢复'
FLOW_STAMINA_GAP_KEY = '体力等待缺口上限'
FLOW_BACKUP_CRYSTAL_KEY = '自动使用备用结晶'
FLOW_BACKUP_CRYSTAL_MAX_KEY = '备用结晶最大使用点数'
FLOW_EXIT_AFTER_KEY = 'Exit After Task'
STAMINA_POLICY_FOLLOW = '跟随全局'
STAMINA_STEP_POLICY_FOLLOW = '跟随工作流'
STAMINA_POLICY_ON = '开启'
STAMINA_POLICY_OFF = '关闭'
FLOW_STAMINA_POLICY_OPTIONS = (STAMINA_POLICY_FOLLOW, STAMINA_POLICY_ON, STAMINA_POLICY_OFF)
STEP_STAMINA_POLICY_OPTIONS = (STAMINA_STEP_POLICY_FOLLOW, STAMINA_POLICY_ON, STAMINA_POLICY_OFF)

# ------------------------------------------------------------------ servers
SERVER_CN = '国服'
SERVER_GLOBAL = '国际服'
SERVER_FOLLOW = '跟随全局'
SERVER_OPTIONS = (SERVER_FOLLOW, SERVER_CN, SERVER_GLOBAL)

# ------------------------------------------------------------------ devices
DEVICE_KEY = '运行设备'
DEVICE_FOLLOW = '跟随默认'
DEVICE_PC = 'PC 客户端'
DEVICE_CLOUD = '云鸣潮'
DEVICE_OPTIONS = (DEVICE_FOLLOW, DEVICE_PC, DEVICE_CLOUD)
SWITCH_BACK_DEVICE_KEY = '切回运行设备'
DEVICE_KEEP = '不切换'
SWITCH_BACK_DEVICE_OPTIONS = (DEVICE_FOLLOW, DEVICE_PC, DEVICE_CLOUD, DEVICE_KEEP)

# ------------------------------------------------------------------ accounts
ACCOUNT_SOURCE_SELECT = '从已配置账号选择'
ACCOUNT_SOURCE_MANUAL = '手动输入账号'
ACCOUNT_SOURCES = (ACCOUNT_SOURCE_SELECT, ACCOUNT_SOURCE_MANUAL)

# --------------------------------------------------------------------- tasks
# Display name -> (module, class). Keep this list in sync with config.py's
# onetime_tasks; it is intentionally static so the store stays pure Python.
TASK_REFERENCES = {
    '日常一条龙': ('src.task.RoutineTask', 'RoutineTask'),
    '领取活跃度与邮件': ('src.task.DailyTask', 'DailyTask'),
    '领取先约电台经验与等级奖励': ('src.task.DailyTask', 'DailyTask'),
    '梦魇巢穴': ('src.task.NightmareNestTask', 'NightmareNestTask'),
    '梦幻游园（周常乐园）': ('src.task.GardenTask', 'GardenTask'),
    '无音清剿': ('src.task.TacetTask', 'TacetTask'),
    '凝素领域': ('src.task.ForgeryTask', 'ForgeryTask'),
    '模拟领域': ('src.task.SimulationTask', 'SimulationTask'),
    '培养目标自动补齐': ('src.task.TrainingGuideTask', 'TrainingGuideTask'),
    '刷4C声骸': ('src.task.FarmEchoTask', 'FarmEchoTask'),
    '讨伐强敌': ('src.task.FarmEchoTask', 'FarmEchoTask'),
    '战歌重奏': ('src.task.FarmEchoTask', 'FarmEchoTask'),
    '刷取声骸': ('src.task.FarmEchoTask', 'FarmEchoTask'),
    '周度游历奖励': ('src.task.DailyTask', 'DailyTask'),
    REDEEM_TASK_NAME: ('src.task.DailyTask', 'DailyTask'),
    '自动深塔': ('src.task.TowerTask', 'TowerTask'),
    '自动矩阵': ('src.task.MatrixTask', 'MatrixTask'),
    '自动海墟': ('src.task.WastesTask', 'WastesTask'),
    '扫描角色库': ('src.task.ScanRosterTask', 'ScanRosterTask'),
    '合成弃置声骸': ('src.task.MergeEchoTask', 'MergeEchoTask'),
    '刷共鸣者材料': ('src.task.CultivationTask', 'CultivationTask'),
    '自动主线任务': ('src.task.MainQuestTask', 'MainQuestTask'),
}

ROUTINE_TASK_NAME = '日常一条龙'
ROUTINE_PLAN_KEY = '计划'
CLAIM_DAILY_TASK_NAME = '领取活跃度与邮件'
BATTLE_PASS_TASK_NAME = '领取先约电台经验与等级奖励'
MERGE_ECHO_TASK_NAME = '合成弃置声骸'
CULTIVATION_TASK_NAME = '刷共鸣者材料'
MAIN_QUEST_TASK_NAME = '自动主线任务'
ECHO_STEP_PICKUP_KEY = '声骸拾取'
SIMULATION_REGION_KEY = '模拟地区'
NIGHTMARE_TASK_NAME = '梦魇巢穴'
NIGHTMARE_MODE_KEY = '模式'
NIGHTMARE_TARGETS_KEY = '刷取目标'
TACET_TASK_NAME = '无音清剿'
TACET_ZONE_KEY = '无音区'
FORGERY_TASK_NAME = '凝素领域'
FORGERY_WEAPON_KEY = '武器类型'
SIMULATION_TASK_NAME = '模拟领域'
SIMULATION_MATERIAL_KEY = '材料'
DOMAIN_REGION_KEY = '地区'
STAMINA_COUNT_KEY = '刷取次数'
TRAINING_GUIDE_TASK_NAME = '培养目标自动补齐'
GUIDE_ROLE_PARAM = '目标角色'
GUIDE_BUDGET_PARAM = '体力预算'
GUIDE_FORGERY_PARAM = '补凝素领域'
GUIDE_BOSS_PARAM = '补讨伐强敌'
GUIDE_WEEKLY_PARAM = '补战歌重奏'
ECHO_4C_TASK_NAME = '刷4C声骸'
ECHO_4C_BOSS_KEY = 'BOSS'
ECHO_4C_COUNT_KEY = '次数'
BOSS_LEVEL_OVERRIDE_KEY = '副本等级'
BOSS_CHALLENGE_TASK_NAME = '讨伐强敌'
BOSS_CHALLENGE_NAME_KEY = '讨伐BOSS'
BOSS_CHALLENGE_COUNT_KEY = '讨伐次数'
WEEKLY_BOSS_TASK_NAME = '战歌重奏'
WEEKLY_BOSS_NAME_KEY = '周本'
WEEKLY_BOSS_COUNT_KEY = '周本次数'
FARM_ECHO_TASK_NAME = '刷取声骸'
FARM_ECHO_TELEPORT_KEY = '传送模式'
FARM_ECHO_TELEPORT_NONE = '不传送（当前位置）'
FARM_ECHO_TELEPORT_OPTIONS = (FARM_ECHO_TELEPORT_NONE, '讨伐强敌', '战歌重奏', '特殊梦魇')
FARM_ECHO_SERIAL_KEY = 'Boss序号'
FARM_ECHO_LEVEL_KEY = 'Boss等级'
FARM_ECHO_BOSS_PROFILE_KEY = 'Boss模板'
FARM_ECHO_BOSS_PROFILE_OPTIONS = (
    'Other', 'Hyvatia', 'Fallacy of No Return', 'Sentry Construct',
    'Lorelei', 'Lioness of Glory', 'Nightmare: Hecate', 'Fenrico', 'Nameless Explorer',
)
FARM_ECHO_COMBAT_WAIT_KEY = '战前等待(秒)'
FARM_ECHO_PICKUP_KEY = '声骸拾取方式'
FARM_ECHO_REPEAT_KEY = '重复次数'
FARM_ECHO_LIBERATION_KEY = '使用大招'
FARM_ECHO_HEALER_KEY = '战斗前后切换治疗'
FARM_ECHO_SKIP_ABSORB_KEY = '跳过吸收声骸'

# Endgame & roster scan step parameter keys (match task default_config keys).
TOWER_TASK_NAME = '自动深塔'
TOWER_RETRY_KEY = '失败重试次数'
TOWER_FULL_KEY = '满印记的层也打'
TOWER_ONLY_KEY = '只打这些层'

MATRIX_TASK_NAME = '自动矩阵'
MATRIX_SUB_KEY = '打哪个'
MATRIX_BUFF_KEY = '增幅回路选第几个'
MATRIX_MAX_KEY = '最多打几队'
MATRIX_TARGET_KEY = '总积分到多少就停'
MATRIX_RESIST_KEY = '避开怪抗的属性'
MATRIX_LEVEL_KEY = '低于几级算没练'
MATRIX_LOW_KEY = '没练的角色'
MATRIX_TEMPLATES_KEY = '这些角色也用模板'

WASTES_TASK_NAME = '自动海墟'
WASTES_SKIP_MAXED_KEY = '满分的层跳过'
WASTES_TOKENS_KEY = '自动换信物'

ENDGAME_REHEARSAL_KEY = '只编队不开打'

SCAN_ROSTER_TASK_NAME = '扫描角色库'
SCAN_READ_CHAINS_KEY = '同时识别共鸣链'
SCAN_REPLACE_OWNED_KEY = '覆盖未拥有状态'


@dataclass(frozen=True)
class FlowEntry:
    """One selectable flow step.

    ``default_config`` / ``config_description`` / ``config_type`` follow the
    same ConfigForm contract used by RoutineEntry, so the editor can reuse the
    exact same form renderer.
    """

    task_id: str
    name: str
    default_config: dict = field(default_factory=dict)
    config_description: dict = field(default_factory=dict)
    config_type: dict = field(default_factory=dict)
    description: str = ''
    icon: str = 'tasks'


ENTRIES = [
    FlowEntry(
        'start_game', '启动游戏',
        {'服务器': SERVER_CN, DEVICE_KEY: DEVICE_FOLLOW},
        {'服务器': '要启动的客户端服务器。若当前运行的是另一个服务器，会先关闭再启动；云鸣潮当前仅支持国服。',
         DEVICE_KEY: '本步骤使用的运行设备：跟随默认（使用当前设备或计划任务指定设备）、PC 客户端或云鸣潮。'},
        {'服务器': {'type': 'drop_down', 'options': [SERVER_CN, SERVER_GLOBAL]},
         DEVICE_KEY: {'type': 'drop_down', 'options': list(DEVICE_OPTIONS)}},
        description='按指定服务器与运行设备启动鸣潮客户端或云鸣潮，并等待进入可登录状态。',
        icon='play',
    ),
    FlowEntry(
        'login', '登录账号',
        {'账号来源': ACCOUNT_SOURCE_SELECT, '选择账号': '', '手动账号': '',
         '服务器': SERVER_FOLLOW},
        {'账号来源': '从多账号配置里选，或手动填写账号 key。',
         '选择账号': '从「多账号配置」已添加的账号中选择。',
         '手动账号': '账号 key：手机号去掉所有 *，或邮箱原文（如 abc@outlook.com）。',
         '服务器': '登录前要确认的服务器；一般跟随「启动游戏」步骤即可。'},
        {'账号来源': {'type': 'drop_down', 'options': list(ACCOUNT_SOURCES)},
         '选择账号': {'type': 'line_edit'},
         '手动账号': {'type': 'line_edit'},
         '服务器': {'type': 'drop_down', 'options': list(SERVER_OPTIONS)}},
        description='在游戏登录页选中账号并登录，进入大世界。',
        icon='link',
    ),
    FlowEntry(
        'switch_account', '切换账号',
        {'账号来源': ACCOUNT_SOURCE_SELECT, '选择账号': '', '手动账号': '',
         '服务器': SERVER_FOLLOW},
        {'账号来源': '从多账号配置里选，或手动填写账号 key。',
         '选择账号': '从「多账号配置」已添加的账号中选择。',
         '手动账号': '账号 key：手机号去掉所有 *，或邮箱原文（如 abc@outlook.com）。',
         '服务器': '登录前要确认的服务器；一般跟随「启动游戏」步骤即可。'},
        {'账号来源': {'type': 'drop_down', 'options': list(ACCOUNT_SOURCES)},
         '选择账号': {'type': 'line_edit'},
         '手动账号': {'type': 'line_edit'},
         '服务器': {'type': 'drop_down', 'options': list(SERVER_OPTIONS)}},
        description='从游戏内退回登录页，切换到指定账号并登录。',
        icon='users',
    ),
    FlowEntry(
        'run_task', '执行任务',
        {'任务': ROUTINE_TASK_NAME,
         ROUTINE_PLAN_KEY: '',
         FLOW_WAIT_STAMINA_KEY: STAMINA_STEP_POLICY_FOLLOW,
         FLOW_STAMINA_GAP_KEY: 10,
         FLOW_BACKUP_CRYSTAL_KEY: STAMINA_STEP_POLICY_FOLLOW,
         FLOW_BACKUP_CRYSTAL_MAX_KEY: 5,
         USE_ECHO_BOX_KEY: False,
         NIGHTMARE_MODE_KEY: NIGHTMARE_MODE_ALL,
         NIGHTMARE_TARGETS_KEY: list(NIGHTMARE_TARGETS),
         NIGHTMARE_NEST_TARGETS_KEY: {},
         TACET_ZONE_KEY: tacet_zones()[0],
         TACET_SERIAL_KEY: 1,
         DOMAIN_REGION_KEY: forgery_region_names()[0],
         SIMULATION_REGION_KEY: simulation_regions()[0],
         FORGERY_SERIAL_KEY: 1,
         FORGERY_WEAPON_KEY: forgery_weapon_types()[0],
         SIMULATION_MATERIAL_KEY: 'Shell Credit',
         AUTO_LATEST_STEP_KEY: False,
         STAMINA_COUNT_KEY: 0,
         GUIDE_ROLE_PARAM: '',
         GUIDE_BUDGET_PARAM: 240,
         GUIDE_FORGERY_PARAM: True,
         GUIDE_BOSS_PARAM: True,
         GUIDE_WEEKLY_PARAM: False,
         ECHO_4C_BOSS_KEY: echo_4c_bosses()[0],
         BOSS_LEVEL_OVERRIDE_KEY: BOSS_LEVEL_FOLLOW_OPTION,
         ECHO_4C_COUNT_KEY: 1,
         BOSS_CHALLENGE_NAME_KEY: boss_challenges()[0],
         BOSS_SERIAL_KEY: 1,
         BOSS_PORTRAIT_KEY: 0,
         BOSS_CHALLENGE_COUNT_KEY: 1,
         WEEKLY_BOSS_NAME_KEY: weekly_display_names()[0],
         WEEKLY_SERIAL_KEY: 1,
         WEEKLY_PORTRAIT_KEY: 0,
         WEEKLY_BOSS_COUNT_KEY: 3,
         FARM_ECHO_TELEPORT_KEY: FARM_ECHO_TELEPORT_NONE,
         FARM_ECHO_SERIAL_KEY: 1,
         FARM_ECHO_LEVEL_KEY: '80',
         FARM_ECHO_BOSS_PROFILE_KEY: 'Other',
         FARM_ECHO_COMBAT_WAIT_KEY: 0,
         FARM_ECHO_PICKUP_KEY: 'Walk',
         ECHO_STEP_PICKUP_KEY: FARM_ECHO_FOLLOW_OPTION,
         FARM_ECHO_REPEAT_KEY: 10000,
         FARM_ECHO_LIBERATION_KEY: True,
         FARM_ECHO_HEALER_KEY: True,
         FARM_ECHO_SKIP_ABSORB_KEY: False,
         TOWER_RETRY_KEY: 1,
         ENDGAME_REHEARSAL_KEY: False,
         TOWER_FULL_KEY: False,
         TOWER_ONLY_KEY: '',
         MATRIX_SUB_KEY: '奇点扩张',
         MATRIX_BUFF_KEY: 1,
         MATRIX_MAX_KEY: 0,
         MATRIX_TARGET_KEY: 0,
         MATRIX_RESIST_KEY: True,
         MATRIX_LEVEL_KEY: 90,
         MATRIX_LOW_KEY: '用模板角色',
         MATRIX_TEMPLATES_KEY: '',
         WASTES_SKIP_MAXED_KEY: True,
         WASTES_TOKENS_KEY: True,
         ENDGAME_SHOTS_KEY: False,
         SCAN_READ_CHAINS_KEY: True,
         SCAN_REPLACE_OWNED_KEY: True,
         MERGE_STANDARD_FUSION_KEY: False,
         CULTIVATION_ASCENSION_KEY: True,
         CULTIVATION_SKILL_KEY: True,
         CULTIVATION_TACET_KEY: True,
         CULTIVATION_NIGHTMARE_KEY: True,
         MAIN_QUEST_SKIP_DIALOG_KEY: True,
         MAIN_QUEST_AUTO_COMBAT_KEY: True,
         MAIN_QUEST_FAST_TRAVEL_KEY: True,
         MAIN_QUEST_STUCK_TIMEOUT_KEY: 20,
         MAIN_QUEST_NON_WORLD_TIMEOUT_KEY: 30,
         REDEEM_CODES_KEY: '',
         REDEEM_SKIP_KEY: True,
         REDEEM_CLAIM_MAIL_KEY: True},
        {'任务': '选择要执行的已有任务；不同任务会展开对应的配置选项。',
         ROUTINE_PLAN_KEY: '仅对「日常一条龙」有效；留空使用该任务当前设定的计划。',
         FLOW_WAIT_STAMINA_KEY: '当自定义任务流和计划任务未指定时，为当前步骤设置等待体力恢复策略（优先级：计划任务 > 自定义任务流 > 本步骤 > 日常一条龙）。',
         FLOW_STAMINA_GAP_KEY: '仅当体力差额不超过此值时才等待恢复。',
         FLOW_BACKUP_CRYSTAL_KEY: '当自定义任务流和计划任务未指定时，为当前步骤设置备用结晶策略（需同时开启等待体力恢复；优先级：计划任务 > 自定义任务流 > 本步骤 > 日常一条龙）。',
         FLOW_BACKUP_CRYSTAL_MAX_KEY: '单次最多消耗的备用结晶点数；超过此点数先等待自然体力恢复。',
         USE_ECHO_BOX_KEY: '仅在「累计消耗180点结晶波片」任务已完成且活跃度仍不足 100 时，用一个声骸箱补齐活跃度后重新尝试领取。',
         NIGHTMARE_MODE_KEY: '全部刷取所有可用巢穴；仅补日常声骸则拿到 1 个声骸即停。',
         NIGHTMARE_TARGETS_KEY: '梦魇聚落 / 残象聚落；可多选，至少保留一项（简中 16:9 支持细分聚落目标）。',
         NIGHTMARE_NEST_TARGETS_KEY: '细分的聚落编号映射（由聚落目标选择器维护）。',
         TACET_ZONE_KEY: '按编号 / 自动 / 从 F2 手册从上往下选择无音区；一次 60 体力。',
         TACET_SERIAL_KEY: 'F2 列表中第几个无音区（简中 16:9 支持头像与名称核对）。',
         DOMAIN_REGION_KEY: '按编号 / 自动 / 按地区选择凝素领域（一次 40 体力）。',
         SIMULATION_REGION_KEY: '自动 / 按地区选择模拟领域（一次 40 体力）。',
         FORGERY_SERIAL_KEY: 'F2 列表中第几个凝素领域（从 1 开始）。',
         FORGERY_WEAPON_KEY: '长刃 / 迅刃 / 佩枪 / 臂铠 / 音感仪。',
         SIMULATION_MATERIAL_KEY: '共鸣者经验 / 武器经验 / 贝币；一次 40 体力。',
         AUTO_LATEST_STEP_KEY: '即使未设为「自动」，开启后也会自动选择最新可直接挑战的副本（跳过未开图区域），适配不同账号开图差异。',
         STAMINA_COUNT_KEY: '刷取次数；0 表示刷到体力耗尽。',
         GUIDE_ROLE_PARAM: '选择目标角色；留空沿用游戏当前培养目标。',
         GUIDE_BUDGET_PARAM: '本次运行总预算；0 表示不限。凝素 40 / 讨伐·战歌 60。',
         GUIDE_FORGERY_PARAM: '自动补齐武器与技能素材缺口。',
         GUIDE_BOSS_PARAM: '自动补齐共鸣者突破材料缺口。',
         GUIDE_WEEKLY_PARAM: '自动补齐技能升级材料缺口。',
         ECHO_4C_BOSS_KEY: '仅对「刷4C声骸」有效；可选讨伐强敌或战歌重奏副本 BOSS（只刷声骸不领奖励）。',
         BOSS_LEVEL_OVERRIDE_KEY: '副本等级；选「跟随任务」则沿用「刷取声骸」任务中的 Boss Level 设置。',
         ECHO_4C_COUNT_KEY: '仅对「刷4C声骸」有效；填 0 表示持续刷取（不限次数）。',
         BOSS_CHALLENGE_NAME_KEY: '按编号 / 选择要讨伐的强敌 BOSS（领取奖励，一次 60 体力）。',
         BOSS_SERIAL_KEY: 'F2 列表中第几个讨伐强敌（简中 16:9 支持头像与名称核对及补录）。',
         BOSS_PORTRAIT_KEY: '图鉴头像编号（由强敌选择器维护）。',
         BOSS_CHALLENGE_COUNT_KEY: '重复挑战并领奖次数；填 0 表示刷到体力耗尽。',
         WEEKLY_BOSS_NAME_KEY: '按编号 / 自动 / 按 BOSS 名称展示，实际按副本名称查找；一次 60 体力。',
         WEEKLY_SERIAL_KEY: 'F2 列表中第几个战歌重奏（简中 16:9 支持头像与名称核对及补录）。',
         WEEKLY_PORTRAIT_KEY: '图鉴头像编号（由周本选择器维护）。',
         WEEKLY_BOSS_COUNT_KEY: '每周最多 3 次；填 0 表示按周上限与体力刷取。',
         FARM_ECHO_TELEPORT_KEY: '从 F2 手册传送至对应副本或原地刷取当前位置 BOSS。',
         FARM_ECHO_SERIAL_KEY: 'F2 列表从上往下第几个 BOSS（从 1 开始）。',
         FARM_ECHO_LEVEL_KEY: '选择会掉落声骸的最低副本等级。',
         FARM_ECHO_BOSS_PROFILE_KEY: '选择 BOSS 战斗模板（含战前等待等特性）。',
         FARM_ECHO_COMBAT_WAIT_KEY: '每次开战前等待秒数（0 表示跟随 BOSS 模板）。',
         FARM_ECHO_PICKUP_KEY: '击败 BOSS 后拾取声骸的寻路方式。',
         ECHO_STEP_PICKUP_KEY: '击败 BOSS 后拾取声骸的方式；选「跟随任务」沿用「刷取声骸」任务设置。',
         FARM_ECHO_REPEAT_KEY: '重复击杀并拾取声骸的次数上限。',
         FARM_ECHO_LIBERATION_KEY: '关闭可节省部分简单 BOSS 的技能动画时间。',
         FARM_ECHO_HEALER_KEY: '战斗前后切治疗角色以提升生存能力。',
         FARM_ECHO_SKIP_ABSORB_KEY: '击败 BOSS 后跳过自动吸收声骸。',
         TOWER_RETRY_KEY: '一层打输了再打几次，用完跳过这层。',
         ENDGAME_REHEARSAL_KEY: '只编好队就退回，不点开启挑战（先看编得对不对）。',
         TOWER_FULL_KEY: '三个印记都拿了的层默认跳过；开启则重打。',
         TOWER_ONLY_KEY: '留空表示配队里的层都打；例如填「深境3, 残响4」。',
         MATRIX_SUB_KEY: '选择要挑战的终焉矩阵子模式。',
         MATRIX_BUFF_KEY: '配队表未单独选增幅时按从左到右位置选择 (1~4)。',
         MATRIX_MAX_KEY: '0 表示打到疲劳用完。',
         MATRIX_TARGET_KEY: '奇点扩张总积分达到此值即停止（0 表示不限）。',
         MATRIX_RESIST_KEY: '怪抗某个属性时，优先上主C不是该属性的队。',
         MATRIX_LEVEL_KEY: '编队时读卡上自己练到几级，低于此值视为未练。',
         MATRIX_LOW_KEY: '未练角色从「模板角色」里选（90级），或不上场。',
         MATRIX_TEMPLATES_KEY: '额外点名使用模板角色的名字，如：秧秧, 桃祈。',
         WASTES_SKIP_MAXED_KEY: '总分已达 S 的层自动跳过。',
         WASTES_TOKENS_KEY: '按配队表自动切换信物；关闭则保留当前所带信物。',
         ENDGAME_SHOTS_KEY: '保存调试过程截图（用于排查识别问题）。',
         SCAN_READ_CHAINS_KEY: '切换到共鸣链页签自动识别 0~6 链（会多花约 1 秒/角色）。',
         SCAN_REPLACE_OWNED_KEY: '按本次扫描结果覆盖当前账号已勾选的可用角色。',
         MERGE_STANDARD_FUSION_KEY: '开启后使用数据坞常规融合（仅简中；请提前锁定所有需要保留的声骸）。',
         CULTIVATION_ASCENSION_KEY: '按当前培养目标刷取共鸣者突破材料。',
         CULTIVATION_SKILL_KEY: '按当前培养目标刷取技能升级材料（周本）。',
         CULTIVATION_TACET_KEY: '材料刷满后用剩余体力刷对应声骸套装的无音区。',
         CULTIVATION_NIGHTMARE_KEY: '清理对应声骸套装的梦魇巢穴（不消耗体力）。',
         MAIN_QUEST_SKIP_DIALOG_KEY: '自动跳过或推进主线对话、选项与飞讯消息。',
         MAIN_QUEST_AUTO_COMBAT_KEY: '自动处理主线任务中的战斗。',
         MAIN_QUEST_FAST_TRAVEL_KEY: '目标较远时自动传送至附近信标。',
         MAIN_QUEST_STUCK_TIMEOUT_KEY: '大世界导航无进度多少秒后请求协助。',
         MAIN_QUEST_NON_WORLD_TIMEOUT_KEY: '非大世界界面无进度多少秒后请求协助。',
         REDEEM_CODES_KEY: '仅对「使用兑换码」有效；每行或用逗号/空格分隔填写多个兑换码。',
         REDEEM_SKIP_KEY: '仅对「使用兑换码」有效；自动跳过同一账号已兑换或已失效的兑换码。',
         REDEEM_CLAIM_MAIL_KEY: '仅对「使用兑换码」有效；成功兑换后自动打开邮箱领奖。'},
        {'任务': {'type': 'drop_down',
                  'options': list(TASK_REFERENCES),
                  'sub_configs': {
                      ROUTINE_TASK_NAME: [ROUTINE_PLAN_KEY, FLOW_WAIT_STAMINA_KEY, FLOW_BACKUP_CRYSTAL_KEY],
                      CLAIM_DAILY_TASK_NAME: [USE_ECHO_BOX_KEY],
                      BATTLE_PASS_TASK_NAME: [],
                      NIGHTMARE_TASK_NAME: [NIGHTMARE_MODE_KEY, NIGHTMARE_TARGETS_KEY],
                      '梦幻游园（周常乐园）': [],
                      TACET_TASK_NAME: [TACET_ZONE_KEY, TACET_SERIAL_KEY, AUTO_LATEST_STEP_KEY, STAMINA_COUNT_KEY],
                      FORGERY_TASK_NAME: [DOMAIN_REGION_KEY, FORGERY_SERIAL_KEY, FORGERY_WEAPON_KEY, AUTO_LATEST_STEP_KEY, STAMINA_COUNT_KEY],
                      SIMULATION_TASK_NAME: [SIMULATION_REGION_KEY, SIMULATION_MATERIAL_KEY, AUTO_LATEST_STEP_KEY, STAMINA_COUNT_KEY],
                      TRAINING_GUIDE_TASK_NAME: [
                          GUIDE_ROLE_PARAM, GUIDE_BUDGET_PARAM,
                          GUIDE_FORGERY_PARAM, GUIDE_BOSS_PARAM, GUIDE_WEEKLY_PARAM,
                      ],
                      ECHO_4C_TASK_NAME: [
                          ECHO_4C_BOSS_KEY, BOSS_LEVEL_OVERRIDE_KEY, ECHO_4C_COUNT_KEY,
                          FARM_ECHO_COMBAT_WAIT_KEY, ECHO_STEP_PICKUP_KEY,
                          FARM_ECHO_LIBERATION_KEY, FARM_ECHO_HEALER_KEY,
                          FARM_ECHO_SKIP_ABSORB_KEY,
                      ],
                      BOSS_CHALLENGE_TASK_NAME: [
                          BOSS_CHALLENGE_NAME_KEY, BOSS_SERIAL_KEY, BOSS_LEVEL_OVERRIDE_KEY,
                          BOSS_CHALLENGE_COUNT_KEY,
                          FARM_ECHO_COMBAT_WAIT_KEY, ECHO_STEP_PICKUP_KEY,
                          FARM_ECHO_LIBERATION_KEY, FARM_ECHO_HEALER_KEY,
                      ],
                      WEEKLY_BOSS_TASK_NAME: [
                          WEEKLY_BOSS_NAME_KEY, WEEKLY_SERIAL_KEY, AUTO_LATEST_STEP_KEY,
                          BOSS_LEVEL_OVERRIDE_KEY, WEEKLY_BOSS_COUNT_KEY,
                          FARM_ECHO_COMBAT_WAIT_KEY, ECHO_STEP_PICKUP_KEY,
                          FARM_ECHO_LIBERATION_KEY, FARM_ECHO_HEALER_KEY,
                      ],
                      FARM_ECHO_TASK_NAME: [
                          FARM_ECHO_TELEPORT_KEY, FARM_ECHO_SERIAL_KEY, FARM_ECHO_LEVEL_KEY,
                          FARM_ECHO_BOSS_PROFILE_KEY, FARM_ECHO_COMBAT_WAIT_KEY,
                          FARM_ECHO_PICKUP_KEY, FARM_ECHO_REPEAT_KEY,
                          FARM_ECHO_LIBERATION_KEY, FARM_ECHO_HEALER_KEY, FARM_ECHO_SKIP_ABSORB_KEY,
                      ],
                      '周度游历奖励': [],
                      REDEEM_TASK_NAME: [REDEEM_CODES_KEY, REDEEM_SKIP_KEY, REDEEM_CLAIM_MAIL_KEY],
                      TOWER_TASK_NAME: [TOWER_RETRY_KEY, ENDGAME_REHEARSAL_KEY, TOWER_FULL_KEY, TOWER_ONLY_KEY, ENDGAME_SHOTS_KEY],
                      MATRIX_TASK_NAME: [
                          MATRIX_SUB_KEY, MATRIX_BUFF_KEY, MATRIX_MAX_KEY, MATRIX_TARGET_KEY, MATRIX_RESIST_KEY,
                          ENDGAME_REHEARSAL_KEY, MATRIX_LEVEL_KEY, MATRIX_LOW_KEY, MATRIX_TEMPLATES_KEY, ENDGAME_SHOTS_KEY,
                      ],
                      WASTES_TASK_NAME: [ENDGAME_REHEARSAL_KEY, WASTES_SKIP_MAXED_KEY, WASTES_TOKENS_KEY, ENDGAME_SHOTS_KEY],
                      SCAN_ROSTER_TASK_NAME: [SCAN_READ_CHAINS_KEY, SCAN_REPLACE_OWNED_KEY],
                      MERGE_ECHO_TASK_NAME: [MERGE_STANDARD_FUSION_KEY],
                      CULTIVATION_TASK_NAME: [
                          CULTIVATION_ASCENSION_KEY, CULTIVATION_SKILL_KEY,
                          CULTIVATION_TACET_KEY, CULTIVATION_NIGHTMARE_KEY,
                      ],
                      MAIN_QUEST_TASK_NAME: [
                          MAIN_QUEST_SKIP_DIALOG_KEY, MAIN_QUEST_AUTO_COMBAT_KEY,
                          MAIN_QUEST_FAST_TRAVEL_KEY, MAIN_QUEST_STUCK_TIMEOUT_KEY,
                          MAIN_QUEST_NON_WORLD_TIMEOUT_KEY,
                      ],
                  }},
         ROUTINE_PLAN_KEY: {'type': 'line_edit'},
         FLOW_WAIT_STAMINA_KEY: {
             'type': 'drop_down',
             'options': list(STEP_STAMINA_POLICY_OPTIONS),
             'sub_configs': {
                 STAMINA_STEP_POLICY_FOLLOW: [],
                 STAMINA_POLICY_OFF: [],
                 STAMINA_POLICY_ON: [FLOW_STAMINA_GAP_KEY],
             },
         },
         FLOW_STAMINA_GAP_KEY: {'min': 0, 'max': 240},
         FLOW_BACKUP_CRYSTAL_KEY: {
             'type': 'drop_down',
             'options': list(STEP_STAMINA_POLICY_OPTIONS),
             'sub_configs': {
                 STAMINA_STEP_POLICY_FOLLOW: [],
                 STAMINA_POLICY_OFF: [],
                 STAMINA_POLICY_ON: [FLOW_BACKUP_CRYSTAL_MAX_KEY],
             },
         },
         FLOW_BACKUP_CRYSTAL_MAX_KEY: {'min': 0, 'max': 480},
         USE_ECHO_BOX_KEY: {},
         NIGHTMARE_MODE_KEY: {'type': 'drop_down', 'options': list(NIGHTMARE_MODES)},
         NIGHTMARE_TARGETS_KEY: {'type': 'multi_selection', 'options': list(NIGHTMARE_TARGETS)},
         NIGHTMARE_NEST_TARGETS_KEY: {'hidden': True},
         TACET_ZONE_KEY: {
             'type': 'drop_down',
             'options': [BY_SERIAL_OPTION, AUTO_LATEST_OPTION, *tacet_zones()],
             'option_icons': tacet_zone_icons(),
             'sub_configs': {
                 BY_SERIAL_OPTION: [TACET_SERIAL_KEY],
                 **{opt: [] for opt in (AUTO_LATEST_OPTION, *tacet_zones())},
             },
         },
         TACET_SERIAL_KEY: {'min': 1, 'max': max(1, len(tacet_zones()))},
         DOMAIN_REGION_KEY: {
             'type': 'drop_down',
             'options': [BY_SERIAL_OPTION, AUTO_LATEST_OPTION, *forgery_region_names()],
             'sub_configs': {
                 BY_SERIAL_OPTION: [FORGERY_SERIAL_KEY],
                 **{opt: [] for opt in (AUTO_LATEST_OPTION, *forgery_region_names())},
             },
         },
         SIMULATION_REGION_KEY: {
             'type': 'drop_down',
             'options': [AUTO_LATEST_OPTION, *simulation_regions()],
         },
         FORGERY_SERIAL_KEY: {'min': 1, 'max': max(1, len(forgery_region_names()) * len(forgery_weapon_types()))},
         FORGERY_WEAPON_KEY: {
             'type': 'drop_down',
             'options': forgery_weapon_types(),
             'option_icons': forgery_weapon_icons(),
         },
         SIMULATION_MATERIAL_KEY: {
             'type': 'drop_down',
             'options': simulation_options(),
             'option_icons': simulation_material_icons(),
             'option_labels': {opt: format_option_value(opt) for opt in simulation_options()},
         },
         AUTO_LATEST_STEP_KEY: {},
         STAMINA_COUNT_KEY: {'min': 0, 'max': 99},
         GUIDE_ROLE_PARAM: {
             'type': 'drop_down',
             'options': training_role_options_and_icons()[0],
             'option_labels': training_role_options_and_icons()[1],
             'option_icons': training_role_options_and_icons()[2],
         },
         GUIDE_BUDGET_PARAM: {'min': 0, 'max': 100000},
         GUIDE_FORGERY_PARAM: {},
         GUIDE_BOSS_PARAM: {},
         GUIDE_WEEKLY_PARAM: {},
         ECHO_4C_BOSS_KEY: {
             'type': 'drop_down',
             'options': echo_4c_bosses(),
             'option_icons': echo_4c_boss_icons(),
             'option_labels': echo_4c_boss_labels(),
         },
         BOSS_LEVEL_OVERRIDE_KEY: {'type': 'drop_down', 'options': list(BOSS_LEVEL_OPTIONS)},
         ECHO_4C_COUNT_KEY: {'min': 0, 'max': 9999},
         BOSS_CHALLENGE_NAME_KEY: {
             'type': 'drop_down',
             'options': [BY_SERIAL_OPTION, *boss_challenges()],
             'option_icons': boss_challenge_icons(),
             'option_labels': boss_challenge_labels(),
             'sub_configs': {
                 BY_SERIAL_OPTION: [BOSS_SERIAL_KEY],
                 **{opt: [] for opt in boss_challenges()},
             },
         },
         BOSS_SERIAL_KEY: {'min': 1, 'max': max(1, len(boss_challenges()))},
         BOSS_PORTRAIT_KEY: {'hidden': True},
         BOSS_CHALLENGE_COUNT_KEY: {'min': 0, 'max': 99},
         WEEKLY_BOSS_NAME_KEY: {
             'type': 'drop_down',
             'options': [BY_SERIAL_OPTION, AUTO_LATEST_OPTION, *weekly_display_names()],
             'option_icons': weekly_boss_icons(),
             'option_labels': weekly_boss_labels(),
             'sub_configs': {
                 BY_SERIAL_OPTION: [WEEKLY_SERIAL_KEY],
                 **{opt: [] for opt in (AUTO_LATEST_OPTION, *weekly_display_names())},
             },
         },
         WEEKLY_SERIAL_KEY: {'min': 1, 'max': max(1, len(weekly_display_names()))},
         WEEKLY_PORTRAIT_KEY: {'hidden': True},
         WEEKLY_BOSS_COUNT_KEY: {'min': 0, 'max': 3},
         FARM_ECHO_TELEPORT_KEY: {
             'type': 'drop_down',
             'options': list(FARM_ECHO_TELEPORT_OPTIONS),
             'sub_configs': {
                 FARM_ECHO_TELEPORT_NONE: [],
                 '讨伐强敌': [FARM_ECHO_SERIAL_KEY, FARM_ECHO_LEVEL_KEY],
                 '战歌重奏': [FARM_ECHO_SERIAL_KEY, FARM_ECHO_LEVEL_KEY],
                 '特殊梦魇': [FARM_ECHO_SERIAL_KEY, FARM_ECHO_LEVEL_KEY],
             },
         },
         FARM_ECHO_SERIAL_KEY: {'min': 1, 'max': 99},
         FARM_ECHO_LEVEL_KEY: {'type': 'drop_down', 'options': ['50', '60', '70', '80', '90']},
         FARM_ECHO_BOSS_PROFILE_KEY: {'type': 'drop_down', 'options': list(FARM_ECHO_BOSS_PROFILE_OPTIONS)},
         FARM_ECHO_COMBAT_WAIT_KEY: {'min': 0, 'max': 30},
         FARM_ECHO_PICKUP_KEY: {
             'type': 'drop_down',
             'options': ['Walk', 'Yolo', 'Run in Circle'],
             'option_labels': {opt: format_option_value(opt) for opt in ('Walk', 'Yolo', 'Run in Circle')},
         },
         ECHO_STEP_PICKUP_KEY: {
             'type': 'drop_down',
             'options': list(FARM_ECHO_PICKUP_OPTIONS),
             'option_labels': {opt: format_option_value(opt) for opt in FARM_ECHO_PICKUP_OPTIONS},
         },
         FARM_ECHO_REPEAT_KEY: {'min': 1, 'max': 10000},
         FARM_ECHO_LIBERATION_KEY: {},
         FARM_ECHO_HEALER_KEY: {},
         FARM_ECHO_SKIP_ABSORB_KEY: {},
         TOWER_RETRY_KEY: {'min': 0, 'max': 5},
         ENDGAME_REHEARSAL_KEY: {},
         TOWER_FULL_KEY: {},
         TOWER_ONLY_KEY: {'type': 'line_edit'},
         MATRIX_SUB_KEY: {'type': 'drop_down', 'options': ['奇点扩张', '稳态协议']},
         MATRIX_BUFF_KEY: {'min': 1, 'max': 4},
         MATRIX_MAX_KEY: {'min': 0, 'max': 99},
         MATRIX_TARGET_KEY: {'min': 0, 'max': 1000000},
         MATRIX_RESIST_KEY: {},
         MATRIX_LEVEL_KEY: {'min': 1, 'max': 120},
         MATRIX_LOW_KEY: {'type': 'drop_down', 'options': ['用模板角色', '不上场']},
         MATRIX_TEMPLATES_KEY: {'type': 'line_edit'},
         WASTES_SKIP_MAXED_KEY: {},
         WASTES_TOKENS_KEY: {},
         ENDGAME_SHOTS_KEY: {},
         SCAN_READ_CHAINS_KEY: {},
         SCAN_REPLACE_OWNED_KEY: {},
         MERGE_STANDARD_FUSION_KEY: {},
         CULTIVATION_ASCENSION_KEY: {},
         CULTIVATION_SKILL_KEY: {},
         CULTIVATION_TACET_KEY: {},
         CULTIVATION_NIGHTMARE_KEY: {},
         MAIN_QUEST_SKIP_DIALOG_KEY: {},
         MAIN_QUEST_AUTO_COMBAT_KEY: {},
         MAIN_QUEST_FAST_TRAVEL_KEY: {},
         MAIN_QUEST_STUCK_TIMEOUT_KEY: {'min': 5, 'max': 300},
         MAIN_QUEST_NON_WORLD_TIMEOUT_KEY: {'min': 5, 'max': 300},
         REDEEM_CODES_KEY: {'type': 'text_edit'},
         REDEEM_SKIP_KEY: {},
         REDEEM_CLAIM_MAIL_KEY: {}},
        description='在已登录账号上执行一次所选任务，失败会被隔离，后续步骤照常运行。',
        icon='tasks',
    ),
    FlowEntry(
        'redeem_code', REDEEM_TASK_NAME,
        {REDEEM_CODES_KEY: '', REDEEM_SKIP_KEY: True, REDEEM_CLAIM_MAIL_KEY: True},
        {REDEEM_CODES_KEY: '支持填写多个兑换码（每行一个，或用逗号、分号、空格分隔）；留空时跳过。',
         REDEEM_SKIP_KEY: '同一账号已兑换成功或已失效/过期的兑换码自动跳过，避免多号或每日重跑。',
         REDEEM_CLAIM_MAIL_KEY: '成功兑换至少 1 个兑换码后，自动打开邮箱领取奖励。'},
        {REDEEM_CODES_KEY: {'type': 'text_edit'},
         REDEEM_SKIP_KEY: {},
         REDEEM_CLAIM_MAIL_KEY: {}},
        description='在当前已登录账号中打开设置-其他设置-兑换码，自动输入并兑换多个兑换码。',
        icon='code',
    ),
    FlowEntry(
        'wait_stamina', '等待体力恢复',
        {'目标体力': 160, '单次消耗': 60},
        {'目标体力': '等到当前自然体力达到该值再继续；每天最多等 240 点，超过当天额度会自动跳过。',
         '单次消耗': '一次副本消耗的体力；剩余不足一次消耗时不等待。'},
        {'目标体力': {'min': 0, 'max': 240},
         '单次消耗': {'min': 0, 'max': 240}},
        description='等到体力恢复到目标值再继续；按凌晨 4 点结算，每天最多等待 240 点自然恢复。',
        icon='timer',
    ),
    FlowEntry(
        'ak_start', '启动 AK 加速器',
        {AK_SERVER_KEY: AK_SERVER_GLOBAL},
        {AK_SERVER_KEY: '仅在该服务器执行加速；选「不限服务器」时总是启动。'},
        {AK_SERVER_KEY: {'type': 'drop_down', 'options': list(AK_SERVER_OPTIONS)}},
        description='用 AK 一键协议加速鸣潮国际服（gameid 4642）；失败只记日志，不影响后续步骤。',
        icon='bolt',
    ),
    FlowEntry(
        'ak_stop', '停止 AK 加速器',
        {AK_SERVER_KEY: AK_SERVER_GLOBAL},
        {AK_SERVER_KEY: '仅在该服务器执行停止；选「不限服务器」时总是停止。'},
        {AK_SERVER_KEY: {'type': 'drop_down', 'options': list(AK_SERVER_OPTIONS)}},
        description='停止 AK 加速与计时并退出 AK 客户端；可放在任务流末尾，失败只记日志。',
        icon='stop',
    ),
    FlowEntry(
        'exit_game', '退出游戏',
        {SWITCH_BACK_DEVICE_KEY: DEVICE_FOLLOW},
        {SWITCH_BACK_DEVICE_KEY: '退出游戏后切回的运行设备：跟随默认（按全局「默认运行设备」切回，默认 PC）、PC 客户端、云鸣潮或不切换。'},
        {SWITCH_BACK_DEVICE_KEY: {'type': 'drop_down', 'options': list(SWITCH_BACK_DEVICE_OPTIONS)}},
        description='关闭当前鸣潮客户端或云鸣潮会话，并按配置切回默认运行设备。',
        icon='power',
    ),
    FlowEntry(
        'exit_app', '退出程序',
        {}, {}, {},
        description='任务流结束后关闭鸣潮客户端并退出程序（无需再配置「任务完成后退出」）。',
        icon='stop',
    ),
]

ENTRIES_BY_ID = {entry.task_id: entry for entry in ENTRIES}


def visible_param_keys(entry, params):
    """Return parameter keys active for ``entry`` under current ``params``."""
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


def describe_params(entry, params):
    """Readable ``key value`` pairs for a step's current settings."""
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
            pairs.append(f'{key} {len(codes)} 个')
            continue
        if isinstance(value, bool):
            pairs.append(f"{key} {'已开启' if value else '未开启'}")
            continue
        if isinstance(value, (list, tuple)):
            text = '、'.join(format_option_value(item) for item in value if str(item))
            if not text:
                continue
            pairs.append(f'{key} {text}')
            continue
        if (
            value is None
            or value == ''
            or value == SERVER_FOLLOW
            or value == DEVICE_FOLLOW
            or value == STAMINA_STEP_POLICY_FOLLOW
            or value == BOSS_LEVEL_FOLLOW_OPTION
            or value == FARM_ECHO_FOLLOW_OPTION
        ):
            continue
        pairs.append(f'{key} {format_option_value(value)}')
    if values.get('任务') == NIGHTMARE_TASK_NAME and NIGHTMARE_NEST_TARGETS_KEY in entry.default_config:
        nest_summary = format_nest_targets_summary(values.get(NIGHTMARE_NEST_TARGETS_KEY))
        if nest_summary:
            pairs.append(f'{NIGHTMARE_NEST_TARGETS_KEY} {nest_summary}')
    return pairs


def resolve_flow_account(params):
    """Return the account key a login/switch step should use.

    Manual input wins when selected; otherwise the picked account is used.
    A legacy plain ``账号`` key is accepted for old/imported flows.
    """
    values = params if isinstance(params, dict) else {}
    if values.get('账号来源', ACCOUNT_SOURCE_SELECT) == ACCOUNT_SOURCE_MANUAL:
        return str(values.get('手动账号', '') or '').strip()
    picked = values.get('选择账号', '')
    if picked:
        return str(picked).strip()
    # Backward compatibility with hand-written flows using a single key.
    return str(values.get('账号', '') or '').strip()


def task_reference(task_name):
    """Resolve a display name from the step registry to (module, class)."""
    return TASK_REFERENCES.get(str(task_name).strip())


def entry_config_type(entry_id, *, accounts=(), plans=()):
    """Return a ConfigForm config_type with dynamic drop-down options filled.

    ``accounts`` are account keys from MultiAccountConfig.json and ``plans``
    are routine plan names from RoutinePlans.json. Both are optional so the
    base registry stays dependency-free.
    """
    entry = ENTRIES_BY_ID.get(entry_id)
    if entry is None:
        return {}
    config_type = deepcopy(entry.config_type)
    if entry_id in ('login', 'switch_account'):
        picked = config_type.get('选择账号', {})
        if isinstance(picked, dict):
            picked['options'] = list(accounts)
            if accounts:
                picked['type'] = 'drop_down'
            else:
                # No configured accounts yet: keep a free-text box so manual
                # input still works.
                picked['type'] = 'line_edit'
    if entry_id == 'run_task':
        plan = config_type.get(ROUTINE_PLAN_KEY, {})
        if isinstance(plan, dict):
            plan['options'] = list(plans)
            if plans:
                plan['type'] = 'drop_down'
            else:
                plan['type'] = 'line_edit'
    return config_type


def new_item(task_id):
    """Create a fresh step with a unique uid so the same step can repeat."""
    entry = ENTRIES_BY_ID.get(task_id)
    if entry is None:
        raise ValueError(f'Unknown flow step: {task_id}')
    return {
        'id': task_id,
        'uid': uuid.uuid4().hex,
        'enabled': True,
        'params': deepcopy(entry.default_config),
    }


def normalize_items(items):
    """Validate steps, fill params, assign uids. Keeps duplicates on purpose."""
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
        if task_id == 'run_task' and TACET_ZONE_KEY in params:
            params[TACET_ZONE_KEY] = normalize_tacet_zone(params[TACET_ZONE_KEY])
        uid = item.get('uid')
        if not isinstance(uid, str) or not uid:
            uid = uuid.uuid4().hex
        normalized.append({'id': task_id, 'uid': uid,
                           'enabled': bool(item.get('enabled', True)),
                           'params': params})
    return normalized


def default_items():
    """A starter flow covering one CN and one global account."""
    flow = [
        ('start_game', {'服务器': SERVER_CN}),
        ('login', {'账号来源': ACCOUNT_SOURCE_SELECT, '选择账号': '', '手动账号': '',
                   '服务器': SERVER_FOLLOW}),
        ('run_task', {'任务': ROUTINE_TASK_NAME, ROUTINE_PLAN_KEY: ''}),
        ('exit_game', {}),
        ('start_game', {'服务器': SERVER_GLOBAL}),
        ('login', {'账号来源': ACCOUNT_SOURCE_SELECT, '选择账号': '', '手动账号': '',
                   '服务器': SERVER_FOLLOW}),
        ('run_task', {'任务': ROUTINE_TASK_NAME, ROUTINE_PLAN_KEY: ''}),
        ('exit_game', {}),
    ]
    result = []
    for task_id, params in flow:
        item = new_item(task_id)
        item['params'].update(params)
        result.append(item)
    return result


def normalize_flows(flows):
    if not isinstance(flows, dict) or not flows:
        return {DEFAULT_FLOW_NAME: default_items()}
    normalized = {}
    for name, items in flows.items():
        if isinstance(name, str) and name.strip():
            normalized[name.strip()] = normalize_items(items)
    return normalized or {DEFAULT_FLOW_NAME: default_items()}


def _safe_nonneg_int(value, default):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def default_flow_settings(fallback_exit_after=False):
    return {
        FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_FOLLOW,
        FLOW_STAMINA_GAP_KEY: 10,
        FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_FOLLOW,
        FLOW_BACKUP_CRYSTAL_MAX_KEY: 5,
        FLOW_EXIT_AFTER_KEY: bool(fallback_exit_after),
    }


def normalize_flow_settings(raw, flow_names=None, fallback_exit_after=False):
    allowed_names = {str(n).strip() for n in flow_names if isinstance(n, str) and n.strip()} if flow_names is not None else None
    result = {}
    if isinstance(raw, dict):
        for name, cfg in raw.items():
            if not isinstance(name, str) or not name.strip():
                continue
            key = name.strip()
            if allowed_names is not None and key not in allowed_names:
                continue
            item = default_flow_settings(fallback_exit_after=fallback_exit_after)
            if isinstance(cfg, dict):
                for field_key in (FLOW_WAIT_STAMINA_KEY, FLOW_BACKUP_CRYSTAL_KEY):
                    val = cfg.get(field_key)
                    if val in FLOW_STAMINA_POLICY_OPTIONS:
                        item[field_key] = val
                if FLOW_STAMINA_GAP_KEY in cfg:
                    item[FLOW_STAMINA_GAP_KEY] = _safe_nonneg_int(
                        cfg.get(FLOW_STAMINA_GAP_KEY), item[FLOW_STAMINA_GAP_KEY]
                    )
                if FLOW_BACKUP_CRYSTAL_MAX_KEY in cfg:
                    item[FLOW_BACKUP_CRYSTAL_MAX_KEY] = _safe_nonneg_int(
                        cfg.get(FLOW_BACKUP_CRYSTAL_MAX_KEY), item[FLOW_BACKUP_CRYSTAL_MAX_KEY]
                    )
                if FLOW_EXIT_AFTER_KEY in cfg:
                    item[FLOW_EXIT_AFTER_KEY] = bool(cfg.get(FLOW_EXIT_AFTER_KEY))
            result[key] = item
    if allowed_names is not None:
        for key in allowed_names:
            result.setdefault(key, default_flow_settings(fallback_exit_after=fallback_exit_after))
    return result


def resolve_routine_stamina_overrides(step_params=None, flow_settings=None, schedule_overrides=None):
    """Resolve effective overrides with precedence:
    计划任务 > 自定义任务流 > 当前步骤 > 日常一条龙对应计划 / 具体任务 (omit).
    """
    step = step_params if isinstance(step_params, dict) else {}
    flow = flow_settings if isinstance(flow_settings, dict) else {}
    sched = schedule_overrides if isinstance(schedule_overrides, dict) else {}
    overrides = {}
    pairs = (
        (FLOW_WAIT_STAMINA_KEY, FLOW_STAMINA_GAP_KEY),
        (FLOW_BACKUP_CRYSTAL_KEY, FLOW_BACKUP_CRYSTAL_MAX_KEY),
    )
    for key, num_key in pairs:
        if key in sched and sched[key] is not None:
            overrides[key] = bool(sched[key])
            if num_key in sched and sched[num_key] is not None:
                overrides[num_key] = _safe_nonneg_int(sched[num_key], 0)
            continue
        flow_val = flow.get(key)
        if flow_val in (STAMINA_POLICY_ON, STAMINA_POLICY_OFF):
            enabled = (flow_val == STAMINA_POLICY_ON)
            overrides[key] = enabled
            if enabled and num_key in flow and flow[num_key] is not None:
                overrides[num_key] = _safe_nonneg_int(flow[num_key], 0)
            continue
        step_val = step.get(key)
        if step_val in (STAMINA_POLICY_ON, STAMINA_POLICY_OFF):
            enabled = (step_val == STAMINA_POLICY_ON)
            overrides[key] = enabled
            if enabled and num_key in step and step[num_key] is not None:
                overrides[num_key] = _safe_nonneg_int(step[num_key], 0)
    return overrides


class FlowStepStore:
    """Atomic JSON store, independent of the framework Config merge rules."""

    def __init__(self, folder='configs'):
        self.path = Path(folder) / 'CustomFlows.json'
        self.settings_path = Path(folder) / 'CustomFlowSettings.json'

    def load_settings(self, flow_names=None, fallback_exit_after=False):
        if not self.settings_path.exists():
            return normalize_flow_settings({}, flow_names=flow_names, fallback_exit_after=fallback_exit_after)
        try:
            with self.settings_path.open(encoding='utf-8') as stream:
                raw = json.load(stream)
        except (OSError, ValueError):
            return normalize_flow_settings({}, flow_names=flow_names, fallback_exit_after=fallback_exit_after)
        return normalize_flow_settings(raw, flow_names=flow_names, fallback_exit_after=fallback_exit_after)

    def settings_for(self, flow_name, fallback_exit_after=False):
        settings = self.load_settings(fallback_exit_after=fallback_exit_after)
        return settings.get(flow_name, default_flow_settings(fallback_exit_after=fallback_exit_after))

    def save_settings(self, settings, flow_names=None):
        normalized = normalize_flow_settings(settings, flow_names=flow_names)
        content = json.dumps(normalized, ensure_ascii=False, indent=2, allow_nan=False)
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                             dir=self.settings_path.parent,
                                             prefix='.CustomFlowSettings-', suffix='.tmp',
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
            return {DEFAULT_FLOW_NAME: default_items()}
        try:
            with self.path.open(encoding='utf-8') as stream:
                flows = json.load(stream)
        except (OSError, ValueError):
            return {DEFAULT_FLOW_NAME: default_items()}
        return normalize_flows(flows)

    def save(self, flows):
        normalized = normalize_flows(flows)
        content = json.dumps(normalized, ensure_ascii=False, indent=2, allow_nan=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                             dir=self.path.parent,
                                             prefix='.CustomFlows-', suffix='.tmp',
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


class FlowItemConfig(dict):
    """ConfigForm-compatible view over one flow step's params."""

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
