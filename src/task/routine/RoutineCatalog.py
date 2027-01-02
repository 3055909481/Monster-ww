"""Read-only access to the domain catalog shipped with the app.

The catalog maps game UI names (regions, weapon types, bosses, zones) to the
1-based serial numbers used by the F2 book navigation. Keeping the
mapping in JSON means new bosses/zones can be added without touching code.
"""

import json
from functools import lru_cache
from pathlib import Path

CATALOG_PATH = Path(__file__).resolve().parents[3] / 'assets' / 'data' / 'domain_catalog.json'
DOMAIN_ICONS_DIR = Path(__file__).resolve().parents[3] / 'assets' / 'domain_icons'
CHAR_HEADS_DIR = Path(__file__).resolve().parents[3] / 'assets' / 'char_heads'
AUTO_LATEST_OPTION = '自动'
BY_SERIAL_OPTION = '按编号'
BOSS_LEVEL_FOLLOW_OPTION = '跟随任务'
BOSS_LEVEL_OPTIONS = (BOSS_LEVEL_FOLLOW_OPTION, '50', '60', '70', '80', '90')
FARM_ECHO_FOLLOW_OPTION = '跟随任务'
FARM_ECHO_PICKUP_OPTIONS = (FARM_ECHO_FOLLOW_OPTION, 'Walk', 'Yolo', 'Run in Circle')
FARM_ECHO_CLOUD_RESTART_OPTIONS = (FARM_ECHO_FOLLOW_OPTION, '0', '1', '3', '5')

_TACET_ZONE_ALIASES = {
    '加拉尔冠无音区': '加拉尔冠阶无音区',
}


def normalize_tacet_zone(zone_name):
    text = str(zone_name or '').strip()
    return _TACET_ZONE_ALIASES.get(text, text)


def apply_farm_echo_advanced_config(cfg, params):
    """Overlay optional FarmEchoTask combat/pickup/cloud options from step params."""
    values = params if isinstance(params, dict) else {}
    if '战前等待(秒)' in values:
        try:
            cfg['Combat Wait Time'] = max(0, int(values.get('战前等待(秒)') or 0))
        except (TypeError, ValueError):
            pass
    pickup = values.get('声骸拾取方式')
    if pickup in ('Walk', 'Yolo', 'Run in Circle'):
        cfg['Echo Pickup Method'] = pickup
    if '使用大招' in values:
        cfg['Use Liberation'] = bool(values.get('使用大招', True))
    if '战斗前后切换治疗' in values:
        cfg['Switch to Healer before and after Combat'] = bool(values.get('战斗前后切换治疗', True))
    if '跳过吸收声骸' in values:
        cfg['Skip Echo Absorb'] = bool(values.get('跳过吸收声骸', False))
    cloud_restarts = values.get('云游戏异常重启次数')
    if cloud_restarts is not None and str(cloud_restarts).strip() in ('0', '1', '3', '5'):
        cfg['Cloud Error Restarts'] = str(cloud_restarts).strip()
    return cfg


def _resolve_icon_paths(rel_icons):
    """Resolve relative icon path(s) under ``assets/domain_icons`` to existing absolute strings."""
    if not rel_icons:
        return []
    items = rel_icons if isinstance(rel_icons, (list, tuple)) else [rel_icons]
    resolved = []
    for rel in items:
        if not rel:
            continue
        p = DOMAIN_ICONS_DIR / str(rel)
        if p.is_file():
            resolved.append(str(p))
    return resolved


def simulation_material_icons():
    raw = load_catalog().get('simulation', {}).get('material_icons', {})
    return {k: paths for k, v in raw.items() if (paths := _resolve_icon_paths(v))}


def forgery_weapon_icons():
    raw = load_catalog().get('forgery', {}).get('weapon_icons', {})
    return {k: paths for k, v in raw.items() if (paths := _resolve_icon_paths(v))}


def tacet_zone_icons():
    raw = load_catalog().get('tacet', {}).get('zone_icons', {})
    return {k: paths for k, v in raw.items() if (paths := _resolve_icon_paths(v))}


def boss_challenge_icons():
    out = {}
    for entry in load_catalog().get('boss_challenge', {}).get('bosses', []):
        paths = _resolve_icon_paths(entry.get('icons'))
        if paths:
            out[entry['name']] = paths
    return out


def boss_challenge_labels():
    out = {}
    for entry in load_catalog().get('boss_challenge', {}).get('bosses', []):
        name = entry['name']
        drop = entry.get('drop')
        out[name] = f'{name} · {drop}' if drop else name
    return out


def weekly_boss_icons():
    out = {}
    for entry in load_catalog().get('weekly', {}).get('entries', []):
        paths = _resolve_icon_paths(entry.get('icons'))
        if paths:
            out[entry['boss']] = paths
    return out


def weekly_boss_labels():
    out = {}
    for entry in load_catalog().get('weekly', {}).get('entries', []):
        boss = entry['boss']
        dungeon = entry.get('dungeon')
        out[boss] = f'{boss} · {dungeon}' if dungeon else boss
    return out


def echo_4c_boss_icons():
    out = {}
    for name, paths in boss_challenge_icons().items():
        out[f'{ECHO_4C_PREFIX_BOSS}{name}'] = paths
    for name, paths in weekly_boss_icons().items():
        out[f'{ECHO_4C_PREFIX_WEEKLY}{name}'] = paths
    return out


def echo_4c_boss_labels():
    out = {}
    for name, label in boss_challenge_labels().items():
        out[f'{ECHO_4C_PREFIX_BOSS}{name}'] = f'{ECHO_4C_PREFIX_BOSS}{label}'
    for name, label in weekly_boss_labels().items():
        out[f'{ECHO_4C_PREFIX_WEEKLY}{name}'] = f'{ECHO_4C_PREFIX_WEEKLY}{label}'
    return out


def training_role_options_and_icons():
    """Return (options, labels, icons) for TrainingGuide role selector using ``assets/char_heads``."""
    from src.endgame.characters import ZH_NAMES
    options = ['']
    labels = {'': '沿用游戏当前目标'}
    icons = {}
    seen = set()
    for cls_name, zh_name in ZH_NAMES.items():
        if not zh_name or zh_name in seen:
            continue
        seen.add(zh_name)
        options.append(zh_name)
        labels[zh_name] = zh_name
        head = CHAR_HEADS_DIR / f'{cls_name}.png'
        if head.is_file():
            icons[zh_name] = [str(head)]
    return options, labels, icons


def is_auto_latest(value):
    return str(value or '').strip().lower() in (AUTO_LATEST_OPTION, 'auto')


@lru_cache(maxsize=1)
def load_catalog():
    with CATALOG_PATH.open(encoding='utf-8') as stream:
        return json.load(stream)


MATERIAL_SERIAL = {
    'Resonator EXP': 1,
    'Weapon EXP': 2,
    'Shell Credit': 3,
}


def simulation_options():
    return list(load_catalog()['simulation']['materials'])


def simulation_regions():
    return list(load_catalog()['simulation']['regions'])


def simulation_serial(region_name, material):
    """1-based serial in the F2 simulation list (4 regions x 3 materials)."""
    regions = simulation_regions()
    region_index = next(
        (index for index, region in enumerate(regions)
         if region_name == region or region_name in region),
        0,
    )
    material_index = MATERIAL_SERIAL.get(material, 3) - 1
    return region_index * len(MATERIAL_SERIAL) + material_index + 1


def forgery_regions():
    return load_catalog()['forgery']['regions']


def forgery_region_names():
    return [region['name'] for region in forgery_regions()]


def forgery_weapon_types():
    return list(load_catalog()['forgery']['weapon_types'])


def forgery_dungeon_name(region_name, weapon_type):
    """Return the in-game dungeon name when known, else a readable fallback."""
    for region in forgery_regions():
        if region_name in [region['name'], *region.get('aliases', [])]:
            name = region.get('dungeons', {}).get(weapon_type)
            if name:
                return name
            order = region.get('weapon_order', forgery_weapon_types())
            index = order.index(weapon_type) + 1 if weapon_type in order else 1
            return f"{region['name']} · {weapon_type} #{index}"
    return f"{region_name} · {weapon_type}"


def forgery_serial(region_name, weapon_type):
    """1-based serial in the F2 forgery list (4 regions x 5 weapon types)."""
    regions = forgery_regions()
    region_index = next(
        (index for index, region in enumerate(regions)
         if region_name in [region['name'], *region.get('aliases', [])]),
        0,
    )
    order = regions[region_index].get('weapon_order', forgery_weapon_types())
    weapon_index = order.index(weapon_type) if weapon_type in order else 0
    return region_index * len(forgery_weapon_types()) + weapon_index + 1


def tacet_zones():
    return list(load_catalog()['tacet']['zones'])


def tacet_region_groups():
    return list(load_catalog()['tacet'].get('region_groups', []))


def tacet_serial(zone_name):
    zones = tacet_zones()
    zone_name = normalize_tacet_zone(zone_name)
    return zones.index(zone_name) + 1 if zone_name in zones else 1


def boss_challenges():
    return [entry['name'] for entry in load_catalog()['boss_challenge']['bosses']]


def boss_challenges_by_region():
    """BOSS names grouped by in-game region, preserving F2 serial order."""
    grouped = {}
    for entry in load_catalog()['boss_challenge']['bosses']:
        grouped.setdefault(entry.get('region', '其他'), []).append(entry['name'])
    return grouped


def boss_challenge_profile(boss_name):
    """FarmEchoTask combat profile name, or 'Other' when unknown."""
    entry = next((entry for entry in load_catalog()['boss_challenge']['bosses']
                  if entry['name'] == boss_name), None)
    return entry.get('profile', 'Other') if entry else 'Other'


def boss_challenge_serial(boss_name):
    bosses = boss_challenges()
    return bosses.index(boss_name) + 1 if boss_name in bosses else 1


def weekly_entries():
    return load_catalog()['weekly']['entries']


def weekly_region_groups():
    return list(load_catalog()['weekly'].get('region_groups', []))


def weekly_display_names():
    return [entry['boss'] for entry in weekly_entries()]


def weekly_serial(boss_name):
    entries = weekly_entries()
    return next((index + 1 for index, entry in enumerate(entries)
                 if entry['boss'] == boss_name), 1)


def weekly_dungeon(boss_name):
    entry = next((entry for entry in weekly_entries() if entry['boss'] == boss_name), None)
    return entry['dungeon'] if entry else boss_name


def weekly_profile(boss_name):
    """FarmEchoTask combat profile name for a weekly boss, or 'Other'."""
    entry = next((entry for entry in weekly_entries() if entry['boss'] == boss_name), None)
    return entry.get('profile', 'Other') if entry else 'Other'


ECHO_4C_PREFIX_BOSS = '讨伐强敌 · '
ECHO_4C_PREFIX_WEEKLY = '战歌重奏 · '


def echo_4c_bosses():
    """Combined 4C echo boss selector: all 讨伐强敌 + all 战歌重奏 bosses.

    Prefixes disambiguate names that appear in both lists (e.g. 无冠者).
    """
    return (
        [f'{ECHO_4C_PREFIX_BOSS}{name}' for name in boss_challenges()]
        + [f'{ECHO_4C_PREFIX_WEEKLY}{name}' for name in weekly_display_names()]
    )


def echo_4c_target(boss_selection):
    """Resolve a 4C echo selection to (teleport_mode, serial_key, serial, profile)."""
    text = str(boss_selection or '').strip()
    if text.startswith(ECHO_4C_PREFIX_WEEKLY):
        name = text[len(ECHO_4C_PREFIX_WEEKLY):].strip()
        return ('Weekly Challenge', 'Which Weekly Boss to Teleport',
                weekly_serial(name), weekly_profile(name))
    if text.startswith(ECHO_4C_PREFIX_BOSS):
        name = text[len(ECHO_4C_PREFIX_BOSS):].strip()
        return ('Boss Challenge', 'Which Boss Challenge to Teleport',
                boss_challenge_serial(name), boss_challenge_profile(name))
    if text in boss_challenges():
        return ('Boss Challenge', 'Which Boss Challenge to Teleport',
                boss_challenge_serial(text), boss_challenge_profile(text))
    if text in weekly_display_names():
        return ('Weekly Challenge', 'Which Weekly Boss to Teleport',
                weekly_serial(text), weekly_profile(text))
    fallback = boss_challenges()[0]
    return ('Boss Challenge', 'Which Boss Challenge to Teleport',
            boss_challenge_serial(fallback), boss_challenge_profile(fallback))


def echo_4c_runtime_config(boss_selection, repeat_count=1, boss_level=None):
    """Build FarmEchoTask config dict for free 4C echo farming (no claim)."""
    mode, serial_key, serial, profile = echo_4c_target(boss_selection)
    count = int(repeat_count or 0)
    cfg = {
        'Teleport to Boss': mode,
        serial_key: serial,
        'Weekly Boss Selection': BY_SERIAL_OPTION,
        'Auto Select Latest Weekly Boss': False,
        'Auto Select Latest Domain': False,
        '_weekly_portrait': 0,
        '_field_portrait': 0,
        'Boss': profile,
        'Repeat Farm Count': 10000 if count <= 0 else count,
    }
    level = str(boss_level or '').strip()
    if level and level != BOSS_LEVEL_FOLLOW_OPTION:
        cfg['Boss Level'] = level
    return cfg


def boss_challenge_runtime_config(boss=None, boss_level=None, serial=None, portrait_id=0):
    """Build FarmEchoTask boss challenge config dict for routine plans and custom flows."""
    selected_boss = boss or boss_challenges()[0]
    if selected_boss == BY_SERIAL_OPTION:
        cfg = {
            'Teleport to Boss': 'Boss Challenge',
            'Which Boss Challenge to Teleport': max(1, int(serial or 1)),
            '_field_portrait': max(0, int(portrait_id or 0)),
            'Boss': 'Other',
        }
    else:
        cfg = {
            'Teleport to Boss': 'Boss Challenge',
            'Which Boss Challenge to Teleport': boss_challenge_serial(selected_boss),
            '_field_portrait': 0,
            'Boss': boss_challenge_profile(selected_boss),
        }
    level = str(boss_level or '').strip()
    if level and level != BOSS_LEVEL_FOLLOW_OPTION:
        cfg['Boss Level'] = level
    return cfg


def simulation_runtime_config(region=None, material='Shell Credit', auto_latest=False):
    """Build SimulationTask config dict for routine plans and custom flows."""
    selected_region = region or simulation_regions()[0]
    auto = is_auto_latest(selected_region) or bool(auto_latest)
    return {
        'Region Selection': selected_region,
        'Material Selection': material or 'Shell Credit',
        'Auto Select Latest Domain': auto,
    }


def forgery_runtime_config(region=None, weapon=None, auto_latest=False, serial=None):
    """Build ForgeryTask config dict for routine plans and custom flows."""
    selected_region = region or forgery_region_names()[0]
    selected_weapon = weapon or forgery_weapon_types()[0]
    if selected_region == BY_SERIAL_OPTION:
        return {
            'Region Selection': BY_SERIAL_OPTION,
            'Weapon Type': selected_weapon,
            'Which Forgery Challenge to Farm': max(1, int(serial or 1)),
            'Auto Select Latest Domain': bool(auto_latest),
        }
    auto = is_auto_latest(selected_region) or bool(auto_latest)
    serial_region = forgery_region_names()[0] if is_auto_latest(selected_region) else selected_region
    return {
        'Region Selection': selected_region,
        'Weapon Type': selected_weapon,
        'Which Forgery Challenge to Farm': forgery_serial(serial_region, selected_weapon),
        'Auto Select Latest Domain': auto,
    }


def tacet_runtime_config(zone=None, auto_latest=False, serial=None):
    """Build TacetTask config dict for routine plans and custom flows."""
    selected_zone = zone or tacet_zones()[0]
    if selected_zone == BY_SERIAL_OPTION:
        return {
            'Tacet Suppression Selection': BY_SERIAL_OPTION,
            'Which Tacet Suppression to Farm': max(1, int(serial or 1)),
            'Auto Select Latest Domain': bool(auto_latest),
        }
    selected_zone = normalize_tacet_zone(selected_zone)
    auto = is_auto_latest(selected_zone) or bool(auto_latest)
    resolved_serial = 1 if is_auto_latest(selected_zone) else tacet_serial(selected_zone)
    return {
        'Tacet Suppression Selection': selected_zone,
        'Which Tacet Suppression to Farm': resolved_serial,
        'Auto Select Latest Domain': auto,
    }


def weekly_runtime_config(boss=None, auto_latest=False, boss_level=None, serial=None, portrait_id=0):
    """Build FarmEchoTask weekly challenge config dict for routine plans and custom flows."""
    selected_boss = boss or weekly_display_names()[0]
    if selected_boss == BY_SERIAL_OPTION:
        cfg = {
            'Teleport to Boss': 'Weekly Challenge',
            'Weekly Boss Selection': BY_SERIAL_OPTION,
            'Auto Select Latest Weekly Boss': bool(auto_latest),
            'Auto Select Latest Domain': bool(auto_latest),
            'Which Weekly Boss to Teleport': max(1, int(serial or 1)),
            '_weekly_portrait': max(0, int(portrait_id or 0)),
            'Boss': 'Other',
        }
    else:
        auto = is_auto_latest(selected_boss) or bool(auto_latest)
        resolved_serial = 1 if is_auto_latest(selected_boss) else weekly_serial(selected_boss)
        cfg = {
            'Teleport to Boss': 'Weekly Challenge',
            'Weekly Boss Selection': selected_boss,
            'Auto Select Latest Weekly Boss': bool(auto_latest),
            'Auto Select Latest Domain': auto,
            'Which Weekly Boss to Teleport': resolved_serial,
            '_weekly_portrait': 0,
            'Boss': 'Other' if auto else weekly_profile(selected_boss),
        }
    level = str(boss_level or '').strip()
    if level and level != BOSS_LEVEL_FOLLOW_OPTION:
        cfg['Boss Level'] = level
    return cfg
