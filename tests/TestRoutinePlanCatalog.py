"""Guards the per-step metadata the routine editor renders."""

import re
import unittest
from pathlib import Path

from src.task.routine.RoutinePlans import (
    ENTRIES, ENTRIES_BY_ID, NIGHTMARE_MODE_ALL, NIGHTMARE_MODE_CAPTURE,
    NIGHTMARE_TARGETS, USE_ECHO_BOX_KEY, default_items, describe_params,
    nightmare_nest_runtime_config, normalize_items, stamina_text,
)


def kit_icon_names():
    """Read the framework's real icon whitelist.

    A hand-written copy once listed ``nightmare`` as valid; that let an invalid
    icon through and left the step's row blank in the editor. Always verify
    against the shipped source instead of a local duplicate.
    """
    candidates = []
    try:
        from Mon.ui.qt.kit import icons as kit_icons
        candidates.append(Path(kit_icons.__file__))
    except ImportError:
        pass
    vendored = Path('.mon-tmp/Mon/ui/qt/kit/icons.py')
    if vendored.is_file():
        candidates.append(vendored)
    if not candidates:
        raise AssertionError('Cannot locate Mon kit icons module')
    source = candidates[0].read_text(encoding='utf-8')
    whitelist = set(re.findall(r'"([a-z0-9-]+)"\s*:', source))
    if not whitelist:
        raise AssertionError('Could not parse kit icon whitelist')
    return whitelist


class RoutineCatalogMetadataTest(unittest.TestCase):
    def test_every_step_has_a_description(self):
        for entry in ENTRIES:
            with self.subTest(step=entry.task_id):
                self.assertTrue(entry.description, entry.task_id)
                self.assertTrue(entry.description.endswith('。'), entry.description)

    def test_every_step_uses_a_kit_icon(self):
        whitelist = kit_icon_names()
        for entry in ENTRIES:
            with self.subTest(step=entry.task_id):
                self.assertIn(entry.icon, whitelist)

    def test_stamina_matches_the_known_costs(self):
        for entry in ENTRIES:
            with self.subTest(step=entry.task_id):
                self.assertIn(entry.stamina, (0, 40, 60))
                # Reward pickups are free; farming and weekly bosses cost stamina.
                if entry.group == '奖励':
                    self.assertEqual(entry.stamina, 0)

    def test_id_lookup_covers_every_entry(self):
        self.assertEqual({entry.task_id for entry in ENTRIES}, set(ENTRIES_BY_ID))

    def test_stamina_text(self):
        self.assertEqual(stamina_text(ENTRIES_BY_ID['forgery']), '40 体力 / 次')
        self.assertEqual(stamina_text(ENTRIES_BY_ID['tacet']), '60 体力 / 次')
        self.assertEqual(stamina_text(ENTRIES_BY_ID['claim_daily']), '')


class DescribeParamsTest(unittest.TestCase):
    def test_lists_key_and_value_in_config_order(self):
        entry = ENTRIES_BY_ID['forgery']
        pairs = describe_params(entry, {'地区': '测试区', '武器类型': '长刃', '次数': 0})
        self.assertEqual(pairs, ['地区 测试区', '武器类型 长刃', '自动选择最新副本 未开启', '次数 0'])

    def test_booleans_read_as_enabled_state(self):
        entry = ENTRIES_BY_ID['training_guide']
        pairs = describe_params(entry, {'目标角色': '', '体力预算': 240,
                                        '补凝素领域': True, '补讨伐强敌': False,
                                        '补战歌重奏': True})
        self.assertEqual(pairs, ['体力预算 240', '补凝素领域 已开启',
                                 '补讨伐强敌 未开启', '补战歌重奏 已开启'])

    def test_empty_values_are_skipped(self):
        entry = ENTRIES_BY_ID['training_guide']
        pairs = describe_params(entry, {'目标角色': '', '体力预算': 0,
                                        '补凝素领域': False, '补讨伐强敌': False,
                                        '补战歌重奏': False})
        self.assertEqual(pairs, ['体力预算 0', '补凝素领域 未开启',
                                 '补讨伐强敌 未开启', '补战歌重奏 未开启'])

    def test_missing_params_fall_back_to_defaults(self):
        entry = ENTRIES_BY_ID['weekly_garden']
        pairs = describe_params(entry, None)
        self.assertTrue(pairs)
        self.assertTrue(all(pair.split(' ')[0] in entry.default_config for pair in pairs))

    def test_claim_daily_lists_echo_box_switch(self):
        entry = ENTRIES_BY_ID['claim_daily']
        pairs = describe_params(entry, {})
        self.assertEqual(pairs, [f'{USE_ECHO_BOX_KEY} 未开启'])
        self.assertEqual(describe_params(entry, {USE_ECHO_BOX_KEY: True}),
                         [f'{USE_ECHO_BOX_KEY} 已开启'])


class ClaimDailyEchoBoxStepTest(unittest.TestCase):
    """领取活跃度奖励步骤的声骸箱开关元数据与旧计划兼容。"""

    def test_switch_defaults_off_with_description(self):
        entry = ENTRIES_BY_ID['claim_daily']
        self.assertIn(USE_ECHO_BOX_KEY, entry.default_config)
        self.assertIs(entry.default_config[USE_ECHO_BOX_KEY], False)
        self.assertIn(USE_ECHO_BOX_KEY, entry.config_description)
        self.assertIn(USE_ECHO_BOX_KEY, entry.config_type)

    def test_default_items_include_the_switch(self):
        claim_items = [item for item in default_items() if item['id'] == 'claim_daily']
        self.assertEqual(len(claim_items), 1)
        self.assertIs(claim_items[0]['params'][USE_ECHO_BOX_KEY], False)

    def test_legacy_plan_without_switch_is_normalized_to_off(self):
        items = normalize_items([{'id': 'claim_daily', 'enabled': True, 'params': {}}])
        self.assertIs(items[0]['params'][USE_ECHO_BOX_KEY], False)

    def test_enabled_switch_survives_normalize(self):
        items = normalize_items([{'id': 'claim_daily', 'enabled': True,
                                  'params': {USE_ECHO_BOX_KEY: True}}])
        self.assertIs(items[0]['params'][USE_ECHO_BOX_KEY], True)


class NightmareNestStepTest(unittest.TestCase):

    def test_entry_is_a_free_configurable_step(self):
        entry = ENTRIES_BY_ID['nightmare_nest']
        self.assertEqual(entry.stamina, 0)
        self.assertEqual(entry.icon, 'bug')
        self.assertEqual(entry.default_config['模式'], NIGHTMARE_MODE_ALL)
        self.assertEqual(entry.default_config['刷取目标'], list(NIGHTMARE_TARGETS))
        self.assertIn('运行日', entry.default_config)

    def test_runtime_config_keeps_selected_targets_and_mode(self):
        config, mode = nightmare_nest_runtime_config({
            '模式': NIGHTMARE_MODE_CAPTURE,
            '刷取目标': [NIGHTMARE_TARGETS[1]],
        })
        self.assertEqual(config, {'Which to Farm': [NIGHTMARE_TARGETS[1]], '_nest_targets': {}})
        self.assertEqual(mode, NIGHTMARE_MODE_CAPTURE)

    def test_runtime_config_falls_back_to_all_for_unknown_mode(self):
        config, mode = nightmare_nest_runtime_config({'模式': 'unknown'})
        self.assertEqual(config, {'Which to Farm': list(NIGHTMARE_TARGETS), '_nest_targets': {}})
        self.assertEqual(mode, NIGHTMARE_MODE_ALL)

    def test_runtime_config_rejects_empty_targets(self):
        with self.assertRaises(ValueError):
            nightmare_nest_runtime_config({'刷取目标': []})


class Farm4CEchoStepTest(unittest.TestCase):

    def test_farm_4c_echo_step_exists_and_includes_boss_and_weekly(self):
        from src.task.routine import RoutineCatalog as catalog
        entry = ENTRIES_BY_ID['farm_4c_echo']
        self.assertEqual(entry.name, '刷4C声骸')
        self.assertEqual(entry.stamina, 0)
        self.assertEqual(entry.group, '声骸')
        options = entry.config_type['BOSS']['options']
        self.assertIn('讨伐强敌 · 天傀劫煞', options)
        self.assertIn('讨伐强敌 · 无冠者', options)
        self.assertIn('战歌重奏 · 赫卡忒', options)
        self.assertIn('战歌重奏 · 无冠者', options)
        self.assertEqual(
            len(options),
            len(catalog.boss_challenges()) + len(catalog.weekly_display_names()),
        )
        self.assertEqual(entry.default_config['次数'], 1)
        self.assertIn('farm_4c_echo', [item['id'] for item in default_items()])

    def test_echo_4c_target_and_runtime_config(self):
        from src.task.routine import RoutineCatalog as catalog
        boss_cfg = catalog.echo_4c_runtime_config('讨伐强敌 · 罗蕾莱', 5)
        self.assertEqual(boss_cfg['Teleport to Boss'], 'Boss Challenge')
        self.assertEqual(boss_cfg['Boss'], 'Lorelei')
        self.assertEqual(boss_cfg['Repeat Farm Count'], 5)

        weekly_cfg = catalog.echo_4c_runtime_config('战歌重奏 · 无冠者', 0)
        self.assertEqual(weekly_cfg['Teleport to Boss'], 'Weekly Challenge')
        self.assertEqual(weekly_cfg['Which Weekly Boss to Teleport'], catalog.weekly_serial('无冠者'))
        self.assertEqual(weekly_cfg['Repeat Farm Count'], 10000)


class RedeemCodeStepTest(unittest.TestCase):

    def test_redeem_code_step_metadata_and_summary(self):
        from src.task.routine.RedeemCodes import (
            REDEEM_CLAIM_MAIL_KEY, REDEEM_CODES_KEY, REDEEM_SKIP_KEY, REDEEM_TASK_NAME,
        )
        entry = ENTRIES_BY_ID['redeem_code']
        self.assertEqual(entry.name, REDEEM_TASK_NAME)
        self.assertEqual(entry.stamina, 0)
        self.assertEqual(entry.icon, 'code')
        self.assertEqual(entry.config_type[REDEEM_CODES_KEY]['type'], 'text_edit')
        defaults = [item for item in default_items() if item['id'] == 'redeem_code']
        self.assertEqual(len(defaults), 1)
        self.assertFalse(defaults[0]['enabled'])
        self.assertEqual(
            describe_params(entry, {
                REDEEM_CODES_KEY: 'WUTHERINGGIFT\nWW2026',
                REDEEM_SKIP_KEY: True,
                REDEEM_CLAIM_MAIL_KEY: False,
            }),
            ['兑换码列表 2 个', '跳过已记录兑换码 已开启', '兑换后领取邮件 未开启'],
        )

    def test_describe_params_formats_chinese_option_labels(self):
        from src.task.routine.RoutinePlans import ENTRIES_BY_ID, describe_params
        nightmare_entry = ENTRIES_BY_ID['nightmare_nest']
        self.assertEqual(
            describe_params(nightmare_entry, {
                '模式': '全部',
                '刷取目标': ['Nightmare Purification', 'Tacet Discord Nest'],
                '运行日': '不限制',
            }),
            ['模式 全部', '刷取目标 梦魇聚落、残象聚落', '运行日 不限制'],
        )
        sim_entry = ENTRIES_BY_ID['simulation']
        for raw, label in (('Shell Credit', '贝币'), ('Resonator EXP', '共鸣者经验'), ('Weapon EXP', '武器经验')):
            self.assertIn(f'材料 {label}', describe_params(sim_entry, {'材料': raw}))


class TestPlanOptionsForFolder(unittest.TestCase):

    def test_reads_plans_from_given_config_folder(self):
        import json
        import tempfile
        from pathlib import Path
        from src.task.RoutineTask import plan_options_for

        with tempfile.TemporaryDirectory() as folder:
            Path(folder, 'RoutinePlans.json').write_text(
                json.dumps({'默认': [], '国际默认': []}, ensure_ascii=False), encoding='utf-8')
            options = plan_options_for(folder)
        self.assertEqual(['默认', '国际默认'], options)

    def test_source_uses_config_folder_not_hardcoded(self):
        # 防止回退到硬编码 'configs'：源码里必须引用 Config.config_folder。
        from pathlib import Path
        source = Path('src/task/RoutineTask.py').read_text(encoding='utf-8')
        self.assertIn('plan_options_for(_Config.config_folder)', source)
        self.assertNotIn("RoutinePlanStore('configs').load()", source)


class DomainIconsAndNewFederationTest(unittest.TestCase):

    def test_new_federation_forgery_and_echo_nest(self):
        from src.task.routine import RoutineCatalog as catalog
        nf = next(r for r in catalog.forgery_regions() if r['name'] == '新联邦')
        self.assertTrue(nf.get('names_verified'))
        self.assertEqual(nf['dungeons'], {
            '迅刃': '午夜的追忆',
            '音感仪': '午夜的暴雨',
            '长刃': '午夜的污羽',
            '臂铠': '午夜的轰燃',
            '佩枪': '午夜的低鸣',
        })
        echo_nest = catalog.load_catalog()['echo_nest']
        self.assertIn('新联邦', echo_nest['regions'])
        self.assertEqual(echo_nest['nests']['新联邦'], ['荒弃平原残象聚落'])

    def test_all_domain_options_have_existing_icon_files(self):
        from pathlib import Path
        from src.task.routine import RoutineCatalog as catalog
        sim_icons = catalog.simulation_material_icons()
        for opt in catalog.simulation_options():
            self.assertTrue(sim_icons.get(opt), f'missing simulation icon for {opt}')
            self.assertTrue(all(Path(p).is_file() for p in sim_icons[opt]))

        wp_icons = catalog.forgery_weapon_icons()
        for wp in catalog.forgery_weapon_types():
            self.assertTrue(wp_icons.get(wp), f'missing forgery icon for {wp}')
            self.assertTrue(all(Path(p).is_file() for p in wp_icons[wp]))

        tacet_icons = catalog.tacet_zone_icons()
        for zone in catalog.tacet_zones():
            self.assertEqual(len(tacet_icons.get(zone, [])), 2, f'expected 2 icons for {zone}')
            self.assertTrue(all(Path(p).is_file() for p in tacet_icons[zone]))

        boss_icons = catalog.boss_challenge_icons()
        for boss in catalog.boss_challenges():
            self.assertTrue(boss_icons.get(boss), f'missing boss icon for {boss}')
            self.assertTrue(all(Path(p).is_file() for p in boss_icons[boss]))

        weekly_icons = catalog.weekly_boss_icons()
        for boss in catalog.weekly_display_names():
            self.assertEqual(len(weekly_icons.get(boss, [])), 2, f'expected 2 icons for weekly {boss}')
            self.assertTrue(all(Path(p).is_file() for p in weekly_icons[boss]))

        echo_4c_icons = catalog.echo_4c_boss_icons()
        for boss in catalog.echo_4c_bosses():
            self.assertTrue(echo_4c_icons.get(boss), f'missing 4c echo icon for {boss}')
            self.assertTrue(all(Path(p).is_file() for p in echo_4c_icons[boss]))

    def test_dropdown_editor_renders_icons_and_preserves_keys(self):
        import os
        import sys
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import QSize
        from PySide6.QtWidgets import QApplication
        from Mon.ui.qt.tasks.config_editors import DropDownEditor

        QApplication.instance() or QApplication(sys.argv[:1])

        class _Cfg(dict):
            def get_default(self, key):
                return self.get(key)

        tacet_type = ENTRIES_BY_ID['tacet'].config_type['无音区']
        tacet_editor = DropDownEditor(
            {'无音区': ''},
            tacet_type['options'],
            _Cfg({'无音区': '无法地带无音区'}),
            '无音区',
            option_icons=tacet_type['option_icons'],
        )
        self.assertEqual(tacet_editor.combo_box.iconSize(), QSize(48, 22))
        self.assertFalse(tacet_editor.combo_box.itemIcon(2).isNull())

        sim_type = ENTRIES_BY_ID['simulation'].config_type['材料']
        sim_cfg = _Cfg({'材料': 'Shell Credit'})
        sim_editor = DropDownEditor(
            {'材料': ''},
            sim_type['options'],
            sim_cfg,
            '材料',
            option_icons=sim_type['option_icons'],
            option_labels=sim_type['option_labels'],
        )
        self.assertEqual(sim_editor.combo_box.iconSize(), QSize(22, 22))
        self.assertFalse(sim_editor.combo_box.itemIcon(0).isNull())
        self.assertIn('共鸣者经验', [sim_editor.combo_box.itemText(i) for i in range(sim_editor.combo_box.count())])
        idx = next(i for i in range(sim_editor.combo_box.count()) if sim_editor.combo_box.itemText(i) == '武器经验')
        sim_editor.combo_box.setCurrentIndex(idx)
        self.assertEqual(sim_cfg['材料'], 'Weapon EXP')


class SimulationAndBossLevelParityTest(unittest.TestCase):
    def test_simulation_default_region_matches_catalog(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from src.task.SimulationTask import SimulationTask
        from src.task.routine import RoutineCatalog as catalog

        dummy_exec = MagicMock()
        dummy_exec.config_folder = 'configs'
        dummy_exec.scene = None
        dummy_exec.global_config.get_config.return_value = {}
        sim = SimulationTask(executor=dummy_exec, app=SimpleNamespace(tr=lambda s: s))
        self.assertEqual(sim.default_config['Region Selection'], catalog.simulation_regions()[0])

    def test_boss_level_defaults_and_summary_omission(self):
        from src.task.routine import RoutineCatalog as catalog
        from src.task.routine.RoutinePlans import BOSS_LEVEL_KEY

        for entry_id in ('farm_4c_echo', 'boss_challenge', 'weekly_boss'):
            entry = ENTRIES_BY_ID[entry_id]
            self.assertEqual(entry.default_config[BOSS_LEVEL_KEY], catalog.BOSS_LEVEL_FOLLOW_OPTION)
            pairs_default = describe_params(entry, {BOSS_LEVEL_KEY: catalog.BOSS_LEVEL_FOLLOW_OPTION})
            self.assertFalse(any(BOSS_LEVEL_KEY in p for p in pairs_default))
            pairs_explicit = describe_params(entry, {BOSS_LEVEL_KEY: '50'})
            self.assertIn(f'{BOSS_LEVEL_KEY} 50', pairs_explicit)

        # Runtime config omits Boss Level when following task default
        self.assertNotIn('Boss Level', catalog.echo_4c_runtime_config('讨伐强敌 · 罗蕾莱', 1, boss_level='跟随任务'))
        self.assertEqual(catalog.echo_4c_runtime_config('讨伐强敌 · 罗蕾莱', 1, boss_level='50')['Boss Level'], '50')
        self.assertNotIn('Boss Level', catalog.weekly_runtime_config('赫卡忒', boss_level='跟随任务'))
        self.assertEqual(catalog.weekly_runtime_config('赫卡忒', boss_level='70')['Boss Level'], '70')


class OrchestrationFullSyncTest(unittest.TestCase):
    def test_catalog_naming_fixes_and_legacy_alias(self):
        from src.task.routine import RoutineCatalog as catalog
        from src.task import guide_targets as guide
        from src.task import boss_picker

        self.assertIn('加拉尔冠阶无音区', catalog.tacet_zones())
        self.assertNotIn('加拉尔冠无音区', catalog.tacet_zones())
        self.assertIn('加拉尔冠阶无音区', guide.NAMES[guide.TACET])
        self.assertEqual(
            catalog.tacet_serial('加拉尔冠无音区'),
            catalog.tacet_serial('加拉尔冠阶无音区'),
        )
        cfg = catalog.tacet_runtime_config('加拉尔冠无音区')
        self.assertEqual(cfg['Tacet Suppression Selection'], '加拉尔冠阶无音区')
        items = normalize_items([{'id': 'tacet', 'enabled': True, 'params': {'无音区': '加拉尔冠无音区'}}])
        self.assertEqual(items[0]['params']['无音区'], '加拉尔冠阶无音区')

        self.assertIn('梦魇亚当·重锤', catalog.boss_challenges())
        self.assertIn('梦魇亚当·重锤', boss_picker.NAMES[boss_picker.FIELD])
        self.assertNotIn('梦魔亚当·重锤', boss_picker.NAMES[boss_picker.FIELD])

    def test_nightmare_nest_fine_grained_targets(self):
        from src.task.routine.RoutinePlans import NIGHTMARE_NEST_TARGETS_KEY

        cfg, mode = nightmare_nest_runtime_config({
            '模式': NIGHTMARE_MODE_ALL,
            '刷取目标': ['Nightmare Purification', 'Tacet Discord Nest'],
            NIGHTMARE_NEST_TARGETS_KEY: {
                'Tacet Discord Nest': [1, 3, 99],
                'Nightmare Purification': [2, 5],
            },
        })
        self.assertEqual(mode, NIGHTMARE_MODE_ALL)
        self.assertEqual(cfg['_nest_targets'], {
            'Tacet Discord Nest': [1, 3],
            'Nightmare Purification': [2, 5],
        })
        summary = describe_params(ENTRIES_BY_ID['nightmare_nest'], {
            NIGHTMARE_NEST_TARGETS_KEY: {'Tacet Discord Nest': [1, 3]},
        })
        self.assertIn(f'{NIGHTMARE_NEST_TARGETS_KEY} 残象聚落 2 项', summary)

    def test_by_serial_and_portrait_runtime_configs(self):
        from src.task.routine import RoutineCatalog as catalog

        tacet_cfg = catalog.tacet_runtime_config(catalog.BY_SERIAL_OPTION, serial=5)
        self.assertEqual(tacet_cfg['Tacet Suppression Selection'], catalog.BY_SERIAL_OPTION)
        self.assertEqual(tacet_cfg['Which Tacet Suppression to Farm'], 5)

        forgery_cfg = catalog.forgery_runtime_config(catalog.BY_SERIAL_OPTION, '长刃', serial=9)
        self.assertEqual(forgery_cfg['Region Selection'], catalog.BY_SERIAL_OPTION)
        self.assertEqual(forgery_cfg['Which Forgery Challenge to Farm'], 9)

        boss_cfg = catalog.boss_challenge_runtime_config(
            catalog.BY_SERIAL_OPTION, boss_level='80', serial=4, portrait_id=12)
        self.assertEqual(boss_cfg['Teleport to Boss'], 'Boss Challenge')
        self.assertEqual(boss_cfg['Which Boss Challenge to Teleport'], 4)
        self.assertEqual(boss_cfg['_field_portrait'], 12)
        self.assertEqual(boss_cfg['Boss Level'], '80')

        weekly_cfg = catalog.weekly_runtime_config(
            catalog.BY_SERIAL_OPTION, boss_level='90', serial=2, portrait_id=7)
        self.assertEqual(weekly_cfg['Weekly Boss Selection'], catalog.BY_SERIAL_OPTION)
        self.assertEqual(weekly_cfg['Which Weekly Boss to Teleport'], 2)
        self.assertEqual(weekly_cfg['_weekly_portrait'], 7)
        self.assertEqual(weekly_cfg['Boss Level'], '90')

    def test_boss_profiles_fixed(self):
        from src.task.routine import RoutineCatalog as catalog
        from src.task import boss_picker

        self.assertEqual(catalog.boss_challenge_profile('无归的谬误'), 'Fallacy of No Return')
        self.assertEqual(catalog.boss_challenge_profile('伪作的神王'), 'Other')
        self.assertEqual(boss_picker.PROFILES.get('海之女'), 'Lady of the Sea')

    def test_advanced_farm_echo_config_and_new_entries(self):
        from src.task.routine import RoutineCatalog as catalog
        from src.task.routine.RoutinePlans import (
            ENDGAME_SHOTS_KEY, FARM_ECHO_CLOUD_RESTARTS_KEY, FARM_ECHO_PICKUP_KEY,
            FARM_ECHO_SKIP_ABSORB_KEY,
        )

        cfg = catalog.apply_farm_echo_advanced_config({}, {
            '战前等待(秒)': 3,
            FARM_ECHO_PICKUP_KEY: 'Yolo',
            '使用大招': False,
            '战斗前后切换治疗': False,
            FARM_ECHO_SKIP_ABSORB_KEY: True,
            FARM_ECHO_CLOUD_RESTARTS_KEY: '3',
        })
        self.assertEqual(cfg, {
            'Combat Wait Time': 3,
            'Echo Pickup Method': 'Yolo',
            'Use Liberation': False,
            'Switch to Healer before and after Combat': False,
            'Skip Echo Absorb': True,
            'Cloud Error Restarts': '3',
        })

        for new_id in ('merge_echo', 'cultivation', 'main_quest'):
            self.assertIn(new_id, ENTRIES_BY_ID)
        self.assertNotIn('tacet_elimination', ENTRIES_BY_ID)
        for endgame_id in ('endgame_tower', 'endgame_matrix', 'endgame_wastes'):
            self.assertIn(ENDGAME_SHOTS_KEY, ENTRIES_BY_ID[endgame_id].default_config)


if __name__ == '__main__':
    unittest.main()
