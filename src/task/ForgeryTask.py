import cv2

from Mon import Logger, find_color_rectangles
from src.task.DomainTask import AUTO_LATEST_DOMAIN_KEY, DomainTask
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)


class ForgeryTask(DomainTask):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '⚒️ Forgery Challenge'
        self.icon = task_icon('forgery')
        self.group_name = 'Daily Activities'
        self.group_icon = task_icon('category-daily')
        self.description = 'Farms the selected Forgery Challenge. Must be able to teleport (F2).'
        self.support_schedule_task = True
        from src.task.routine import RoutineCatalog as catalog
        regions = catalog.forgery_region_names()
        weapons = catalog.forgery_weapon_types()
        region_options = [catalog.BY_SERIAL_OPTION, catalog.AUTO_LATEST_OPTION, *regions]
        self.default_config = {
            'Region Selection': catalog.BY_SERIAL_OPTION,
            'Which Forgery Challenge to Farm': 1,  # starts with 1
            'Weapon Type': weapons[0],
            AUTO_LATEST_DOMAIN_KEY: False,
        }
        sub_configs = {catalog.BY_SERIAL_OPTION: ['Which Forgery Challenge to Farm']}
        for opt in (catalog.AUTO_LATEST_OPTION, *regions):
            sub_configs[opt] = ['Weapon Type']
        self.config_type['Region Selection'] = {
            'type': 'drop_down',
            'options': region_options,
            'sub_configs': sub_configs,
        }
        self.config_type['Weapon Type'] = {
            'type': 'drop_down',
            'options': weapons,
            'option_icons': catalog.forgery_weapon_icons(),
        }
        self.config_description = {
            'Region Selection': '按编号 / 自动 / 指定地区；选「自动」将选择对应武器最新可直接挑战的副本。',
            'Which Forgery Challenge to Farm': 'The Forgery Challenge number in the F2 list.',
            'Weapon Type': '长刃 / 迅刃 / 佩枪 / 臂铠 / 音感仪。',
            AUTO_LATEST_DOMAIN_KEY: '即使未将地区设为「自动」，开启后也会自动选择对应武器类型最新可直接挑战的副本（跳过未开图区域），适配多账号开图差异。',
        }
        self.stamina_once = 40
        from src.task.routine import RoutineCatalog as catalog
        self.structure = [len(catalog.forgery_weapon_types())] * len(catalog.forgery_regions())
        self.total_number = sum(self.structure)
        self.material_mat = None

    def run(self):
        super().run()
        self.make_sure_in_world()
        self.farm_forgery()

    def _resolve_serial_info(self, serial, regions):
        per_region = self.total_number // len(regions) if regions else 0
        primary_index = (serial - 1) // per_region if per_region else 0
        weapon_order = regions[primary_index].get('weapon_order', []) if (
            0 <= primary_index < len(regions)) else []
        weapon_index = (serial - 1) % per_region if per_region else 0
        weapon = weapon_order[weapon_index] if 0 <= weapon_index < len(weapon_order) else ''
        region_name = regions[primary_index]['name'] if 0 <= primary_index < len(regions) else ''
        return region_name, weapon

    def farm_forgery(self, daily=False, used_stamina=0, config=None, max_runs=0):
        if daily:
            must_use = 180 - used_stamina
        else:
            must_use = 0
        if config is None:
            config = self.config
        from src.task.routine import RoutineCatalog as catalog

        regions = catalog.forgery_regions()
        region_names = [region['name'] for region in regions]
        region_sel = config.get('Forgery Region') or config.get('Region Selection', catalog.BY_SERIAL_OPTION)
        auto_latest = catalog.is_auto_latest(region_sel) or self._is_auto_latest_enabled(
            config, extra_keys=('Auto Select Latest Forgery',))

        if region_sel == catalog.BY_SERIAL_OPTION or (not catalog.is_auto_latest(region_sel) and region_sel not in region_names):
            serial = config.get('Which Forgery Challenge to Farm', 1)
            primary_region, weapon = self._resolve_serial_info(serial, regions)
        else:
            weapon = config.get('Weapon Type') or catalog.forgery_weapon_types()[0]
            primary_region = region_names[0] if catalog.is_auto_latest(region_sel) else region_sel
            serial = catalog.forgery_serial(primary_region, weapon)

        def teleport_once():
            if auto_latest:
                candidates = []
                for name in region_names:
                    candidate_serial = catalog.forgery_serial(name, weapon) if weapon else serial
                    candidates.append((
                        f'{name} · {weapon}'.strip(),
                        lambda number=candidate_serial: self.teleport_into_domain(number, daily),
                    ))
                primary_label = f'{catalog.AUTO_LATEST_OPTION} · {weapon}'.strip()
            else:
                candidates = [(f'#{serial} {weapon}'.strip(),
                               lambda: self.teleport_into_domain(serial, daily))]
                # 其它地区按目录里的武器顺序取同类型副本。
                for name in region_names:
                    if name == primary_region:
                        continue
                    candidate_serial = catalog.forgery_serial(name, weapon) if weapon else None
                    if candidate_serial:
                        candidates.append((
                            f'{name} · {weapon}',
                            lambda number=candidate_serial: self.teleport_into_domain(number, daily),
                        ))
                primary_label = f'#{serial} {weapon}'.strip()
            self.teleport_into_domain_with_fallback(
                candidates, primary_label, force_fallback=auto_latest)

        self.farm_domain_with_recovery_loop(must_use, teleport_once, max_runs=max_runs)

    def purification_material(self):
        self.send_key("esc")
        self.sleep(1)
        self.click_relative(0.62, 0.7)
        self.sleep(1)
        box = self.box_of_screen(243 / 2560, 162 / 1440, 928 / 2560, 559 / 1440, name='ascension_materials')
        self.draw_boxes(box.name, box)
        self.wait_book()
        if self.material_mat is not None and \
            (target := self.wait_until(lambda: self.find_one(template=self.material_mat, box=box, threshold=0.7), time_out=1)):
            self.click_box(target, after_sleep=1)
        self.click_relative(0.75, 0.90, after_sleep=1)
        self.ensure_main()

    def teleport_into_domain(self, serial_number, daily=False):
        from src.task.routine import RoutineCatalog as catalog

        self.open_boss_book('ningsu')
        self.info_set('Teleport to Forgery Challenge', serial_number - 1)
        if serial_number > self.total_number:
            raise IndexError(self.tr('Index out of range, max is {total_number}').format(total_number=self.total_number))
        regions = catalog.forgery_regions()
        region_name, weapon = self._resolve_serial_info(serial_number, regions)
        dungeon_name = catalog.forgery_dungeon_name(region_name, weapon) if region_name and weapon else ''
        target_names = (dungeon_name,) if dungeon_name else ()
        self.click_region_domain_in_book(
            'ningsu', region_name, serial_number, self.total_number, self.structure,
            child_offset=(serial_number - 1) % 5,
            target_names=target_names,
            region_names=[region['name'] for region in regions],
        )
        self.click(0.891, 0.910, after_sleep=1)
        self.click_team_challenge()
        self.wait_in_team_and_world(time_out=self.teleport_timeout)

    def get_material_mat(self):
        min_width = self.width_of_screen(80 / 2560)
        min_height = self.height_of_screen(80 / 1440)
        box = self.box_of_screen(2205 / 2560, 566 / 1440, 2357 / 2560, 984 / 1440)
        self.draw_boxes(box.name, box)
        material_boxes = find_color_rectangles(self.frame, material_box_color, min_width, min_height,
                                               box=box, threshold=0.6)
        if material_boxes:
            box_start = self.width_of_screen(20 / 2560)
            box_len = self.width_of_screen(90 / 2560)
            target = min(material_boxes, key=lambda box: box.y)
            logger.info(f"Found {len(material_boxes)} material boxes, selected target at y={target.y}")
            mat_box = target.copy(box_start, box_start, box_len - target.width, box_len - target.height, 'material_mat')
            self.draw_boxes(mat_box.name, mat_box)
            self.material_mat = cv2.resize(mat_box.crop_frame(self.frame), None,
                                           fx=1.1, fy=1.1, interpolation=cv2.INTER_LINEAR)


material_box_color = {
    'r': (45, 75),  # Red range
    'g': (45, 75),  # Green range
    'b': (45, 75)  # Blue range
}
