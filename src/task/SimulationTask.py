import re

from Mon import Logger
from src.task.DomainTask import AUTO_LATEST_DOMAIN_KEY, DomainTask
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)


class SimulationTask(DomainTask):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '🧪 Simulation Challenge'
        self.icon = task_icon('simulation')
        self.group_name = 'Daily Activities'
        self.group_icon = task_icon('category-daily')
        self.description = 'Farms the selected Simulation Challenge. Must be able to teleport (F2).'
        self.support_schedule_task = True
        from src.task.routine import RoutineCatalog as catalog
        default_region = catalog.simulation_regions()[0]
        self.default_config = {
            'Region Selection': default_region,
            'Material Selection': 'Shell Credit',
            AUTO_LATEST_DOMAIN_KEY: False,
        }
        material_option_list = catalog.simulation_options()
        region_option_list = [catalog.AUTO_LATEST_OPTION, *catalog.simulation_regions()]
        self.config_type['Material Selection'] = {
            'type': 'drop_down',
            'options': material_option_list,
            'option_icons': catalog.simulation_material_icons(),
        }
        self.config_type['Region Selection'] = {'type': 'drop_down', 'options': region_option_list}
        self.config_description = {
            'Region Selection': ' / '.join(region_option_list) + '（自动将选择对应材料最新可直接挑战的副本）',
            'Material Selection': 'Resonator EXP / Weapon EXP / Shell Credit',
            AUTO_LATEST_DOMAIN_KEY: '即使未将地区设为「自动」，开启后也会自动选择对应材料最新可直接挑战的副本（跳过未开图区域），适配多账号开图差异。',
        }
        self.stamina_once = 40
        self.structure = [len(material_option_list)] * len(catalog.simulation_regions())
        self.total_number = sum(self.structure)

    def run(self):
        super().run()
        self.make_sure_in_world()
        self.farm_simulation()

    def farm_simulation(self, daily=False, used_stamina=0, config=None, max_runs=0):
        if daily:
            must_use = 180 - used_stamina
        else:
            must_use = 0
        if config is None:
            config = self.config
        from src.task.routine import RoutineCatalog as catalog

        regions = catalog.simulation_regions()
        selection = config.get('Material Selection', 'Shell Credit')
        region = config.get('Region Selection') or regions[0]
        auto_latest = catalog.is_auto_latest(region) or self._is_auto_latest_enabled(
            config, extra_keys=('Auto Select Latest Simulation',))

        def teleport_once():
            if auto_latest:
                candidates = [
                    (f'{r} / {selection}', lambda selected=r: self.teleport_into_domain(selection, selected))
                    for r in regions
                ]
                primary_label = f'{catalog.AUTO_LATEST_OPTION} / {selection}'
            else:
                primary = region if region in regions else regions[0]
                candidates = [(f'{primary} / {selection}',
                               lambda selected=primary: self.teleport_into_domain(selection, selected))]
                for r in regions:
                    if r == primary:
                        continue
                    candidates.append((
                        f'{r} / {selection}',
                        lambda selected=r: self.teleport_into_domain(selection, selected),
                    ))
                primary_label = f'{primary} / {selection}'
            self.teleport_into_domain_with_fallback(
                candidates, primary_label, force_fallback=auto_latest)

        self.farm_domain_with_recovery_loop(must_use, teleport_once, max_runs=max_runs)

    def teleport_into_domain(self, selection, region=None):
        from src.task.routine import RoutineCatalog as catalog

        region = region or catalog.simulation_regions()[0]

        serial = catalog.simulation_serial(region, selection)
        child_offset = catalog.MATERIAL_SERIAL.get(selection, 3) - 1
        self.open_boss_book('moni')
        self.info_set('Target Simulation Challenge', f'{region} / {selection} #{serial - 1}')
        if serial > self.total_number:
            raise IndexError(self.tr('Index out of range, max is {total_number}').format(total_number=self.total_number))
        self.click_region_domain_in_book(
            'moni', region, serial, self.total_number, self.structure,
            child_offset=child_offset, region_names=catalog.simulation_regions(),
        )
        self.click(0.891, 0.910, after_sleep=1)
        self.click_team_challenge()
        self.wait_in_team_and_world(time_out=self.teleport_timeout)
