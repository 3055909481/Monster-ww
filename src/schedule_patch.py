"""项目层补丁：给框架的「创建计划任务」弹窗增加“计划配置 / 执行账号”。

框架以 pip 包形式提供，不随本项目打包，因此不直接改框架源码；这里在
启动早期 monkeypatch 以下位置：

1. CreateScheduleTaskDialog.__init__ —— 追加任务流/计划、账号、服务器下拉框
2. CreateScheduleTaskDialog.on_create  —— 把下拉框选择暂存在实例上
3. ModifyScheduleTaskDialog           —— 修改任务时同样显示并回填这些参数；
   框架修改任务是「删旧建新」，不补这一步会让已选任务流静默丢失
4. ScheduleTaskTab.on_task_created/on_task_modified —— 把选择传给 create_task
5. WindowsScheduleManager.create_task  —— 把选择编码进命令行参数

运行时由 src.schedule_runtime 从 sys.argv 读回，RoutineTask 据此切计划/切账号。
任何一步出错都静默降级为框架原行为，不影响原本的定时任务功能。
"""

import base64
import json
import logging
import re

from src.schedule_serials import (
    SERIAL_TAG, allocate_serial, decode_original_name, encode_original_name,
    normalize_serial, serial_from_path,
)

logger = logging.getLogger(__name__)

# 创建计划任务时框架会给真实任务名加 8 位随机后缀；缓存丢失或旧版本遗留时，
# 用显示名直接删除会找不到真实任务。删除失败时按这些线索逐个回退。
_UUID_SUFFIX_RE = re.compile(r'_[0-9a-f]{8}$', re.I)
_ORIGINAL_NAME_TAG = '[' + base64.b64decode('b2stb3JpZ2luYWwtbmFtZQ==').decode('utf-8') + ']'
_NEUTRAL_NAME_TAG = '[appruntime-original-name]'

_INSTALLED = False

# on_create -> on_task_created 之间传递本次选择（框架 signal 不带这些值）
_LAST_EXTRAS = {
    'plan': '',
    'account': '',
    'server': '',
    'device': '',
    'start_when_available': False,
    'via_launcher': False,
    'wait_stamina': '',
    'use_backup_crystal': '',
}
_SCHEDULE_STAMINA_OPTIONS = ('跟随默认', '开启', '关闭')
_SCHEDULE_DEVICE_OPTIONS = ('跟随默认', 'PC 客户端', '云鸣潮')


def _device_to_cli(value):
    text = str(value or '').strip().lower()
    if text in ('pc 客户端', 'pc客户端', 'pc鸣潮', 'pc 鸣潮', 'pc', 'windows'):
        return 'pc'
    if text in ('云鸣潮', '云游戏', 'browser', 'cloud'):
        return 'browser'
    return None


def _cli_to_device(value):
    norm = str(value or '').strip().lower()
    if norm in ('pc', 'windows', 'pc 客户端', 'pc客户端', 'pc鸣潮', 'pc 鸣潮'):
        return 'PC 客户端'
    if norm in ('browser', 'cloud', '云鸣潮', '云游戏'):
        return '云鸣潮'
    return '跟随默认'


def _policy_to_cli(value):
    text = str(value or '').strip()
    if text == '开启':
        return 'on'
    if text == '关闭':
        return 'off'
    return None


def _cli_to_policy(value):
    norm = str(value or '').strip().lower()
    if norm in ('on', 'true', '1', 'yes', '开启'):
        return '开启'
    if norm in ('off', 'false', '0', 'no', '关闭'):
        return '关闭'
    return '跟随默认'


def _reset_extras():
    """清空跨弹窗暂存的选择，避免取消/关闭后污染下一次创建。"""
    _LAST_EXTRAS.update({
        'plan': '',
        'account': '',
        'server': '',
        'device': '',
        'start_when_available': False,
        'via_launcher': False,
        'wait_stamina': '',
        'use_backup_crystal': '',
    })


def _take_extras():
    """取出本次弹窗选择并立即清空暂存。"""
    extras = dict(_LAST_EXTRAS)
    _reset_extras()
    return extras


def _set_manager_extras(manager, extras):
    """把本次选择写到 manager；空值也要写，覆盖上一次残留。"""
    if manager is None:
        return
    manager._next_plan = extras.get('plan', '') or ''
    manager._next_account = extras.get('account', '') or ''
    manager._next_server = extras.get('server', '') or ''
    manager._next_device = extras.get('device', '') or ''
    manager._next_start_when_available = bool(extras.get('start_when_available', False))
    manager._next_via_launcher = bool(extras.get('via_launcher', False))
    manager._next_wait_stamina = extras.get('wait_stamina', '') or ''
    manager._next_use_backup_crystal = extras.get('use_backup_crystal', '') or ''


def _clear_manager_extras(manager):
    """生成 XML 后清掉 manager 上的残留，后续 create_task 不再继承旧参数。"""
    if manager is None:
        return
    manager._next_plan = ''
    manager._next_account = ''
    manager._next_server = ''
    manager._next_device = ''
    manager._next_start_when_available = None
    manager._next_via_launcher = False
    manager._next_wait_stamina = ''
    manager._next_use_backup_crystal = ''


def parse_start_when_available(xml_config, default=False):
    """Parse ``<StartWhenAvailable>`` from task XML, falling back to ``default``."""
    match = re.search(
        r'<StartWhenAvailable>\s*(true|false)\s*</StartWhenAvailable>',
        str(xml_config or ''),
        re.I,
    )
    return (match.group(1).lower() == 'true') if match else bool(default)


def apply_start_when_available(xml, enabled):
    """Set ``<StartWhenAvailable>`` in task XML to ``true`` or ``false``."""
    value = 'true' if enabled else 'false'
    text = str(xml or '')
    if re.search(r'<StartWhenAvailable>\s*(?:true|false)\s*</StartWhenAvailable>', text, re.I):
        return re.sub(
            r'<StartWhenAvailable>\s*(?:true|false)\s*</StartWhenAvailable>',
            f'<StartWhenAvailable>{value}</StartWhenAvailable>',
            text,
            count=1,
            flags=re.I,
        )
    if '</Settings>' in text:
        return text.replace(
            '</Settings>',
            f'    <StartWhenAvailable>{value}</StartWhenAvailable>\n  </Settings>',
            1,
        )
    return text


def _accounts():
    try:
        from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore
        from Mon import og
        folder = og.config.get('config_folder', 'configs') if og.config else 'configs'
        return [a.get('account_key') for a in MultiAccountConfigStore(folder).load()
                if a.get('account_key')]
    except Exception:
        return []


def _plans():
    try:
        from src.task.routine.RoutinePlans import RoutinePlanStore
        from Mon import og
        folder = og.config.get('config_folder', 'configs') if og.config else 'configs'
        return list(RoutinePlanStore(folder).load())
    except Exception:
        return []


def _flows():
    try:
        from src.task.routine.FlowSteps import FlowStepStore
        from Mon import og
        folder = og.config.get('config_folder', 'configs') if og.config else 'configs'
        return list(FlowStepStore(folder).load())
    except Exception:
        return []


def _is_routine_task(task):
    return type(task).__name__ in ('RoutineTask', 'CustomFlowTask')


def _task_at_index(index):
    """按 -t 索引取当前应用的一键任务；取不到返回 None。"""
    try:
        from Mon import og

        tasks = getattr(og.executor, 'onetime_tasks', None) or []
        if isinstance(index, int) and 1 <= index <= len(tasks):
            return tasks[index - 1]
    except Exception:
        pass
    return None


def _tr(text):
    try:
        from Mon import og
        return og.app.tr(text) if og.app else text
    except Exception:
        return text


def _sanitize_task_name(name):
    text = str(name or '').strip()
    text = re.sub(r'[\\/:*?"<>|]+', '_', text)
    return re.sub(r'\s+', ' ', text).strip() or 'AutoTask'


def _display_name_from_description(description):
    text = str(description or '')
    marker = text.find(_NEUTRAL_NAME_TAG)
    tag = _NEUTRAL_NAME_TAG
    if marker < 0:
        marker = text.find(_ORIGINAL_NAME_TAG)
        tag = _ORIGINAL_NAME_TAG
    if marker < 0:
        return ''
    payload = text[marker + len(tag):].strip()
    tag_pos = payload.rfind(SERIAL_TAG)
    if tag_pos >= 0:
        payload = payload[:tag_pos].strip()
    return decode_original_name(payload)


def _config_folder():
    try:
        from Mon import og
        return og.config.get('config_folder', 'configs') if og.config else 'configs'
    except Exception:
        return 'configs'


def _cached_serials(manager):
    """从缓存路径里收集本应用已占用的序列号，避免复用或撞号。"""
    serials = []
    try:
        for info in manager.cache.get_all() or ():
            serial = serial_from_path(getattr(info, 'path', ''))
            if serial:
                serials.append(serial)
    except Exception:
        pass
    return serials


def _serials_for_display_name(name):
    """按真实显示名查回全部关联序列号（映射文件，倒序优先最新）；找不到返回空列表。"""
    target = str(name or '').strip()
    if not target:
        return []
    found = []
    try:
        from pathlib import Path
        from src.schedule_serials import SERIALS_NAME
        folder = _config_folder()
        path = Path(folder) / SERIALS_NAME
        with path.open(encoding='utf-8') as stream:
            data = json.load(stream)
        for serial, info in (data.get('serials') or {}).items():
            if str((info or {}).get('name', '')).strip() == target:
                norm = normalize_serial(serial)
                if norm and norm not in found:
                    found.append(norm)
    except Exception:
        pass
    found.reverse()
    return found


def _serial_for_display_name(name):
    """兼容旧调用：返回最新的关联序列号或空串。"""
    serials = _serials_for_display_name(name)
    return serials[0] if serials else ''


def schedule_delete_candidates(task_name, cached=None, entries=(), root='',
                               serials=()):
    """生成删除候选路径：缓存路径 → 序列号 → 描述显示名 → 根目录拼接。

    只做纯数据推导，便于本地测试；真正的 COM / schtasks 调用在补丁里完成。
    ``serials`` 是映射文件里与该显示名关联的序列号（支持单个字符串或序列），供缓存失效时回退。
    """
    targets = []

    def add_target(value):
        text = str(value or '').strip()
        if text and text.lower() not in {item.lower() for item in targets}:
            targets.append(text)

    add_target(task_name)
    if isinstance(serials, str):
        serial_items = (serials,)
    else:
        serial_items = serials or ()
    for serial in serial_items:
        add_target(normalize_serial(serial))
    if cached is not None:
        add_target(getattr(cached, 'name', ''))
        cached_path = str(getattr(cached, 'path', '') or '')
        if cached_path:
            add_target(cached_path)
            add_target(cached_path.rsplit('\\', 1)[-1])

    wanted = {item.lower() for item in targets}
    for entry in entries or ():
        if not isinstance(entry, dict):
            continue
        path = str(entry.get('path', '') or '')
        name = str(entry.get('name', '') or '')
        display = _display_name_from_description(entry.get('description')) or name
        leaf = path.rsplit('\\', 1)[-1] if path else ''
        keys = {key.lower() for key in (path, name, display, leaf) if key}
        if keys & wanted:
            add_target(path)
            add_target(name)
            add_target(display)

    candidates = []
    root_text = str(root or '').rstrip('\\')

    def add_path(value):
        text = str(value or '').strip()
        if not text:
            return
        if '\\' not in text and root_text:
            text = f'{root_text}\\{text}'
        if text and text.lower() not in {item.lower() for item in candidates}:
            candidates.append(text)

    for target in list(targets):
        add_path(target)
        add_path(_sanitize_task_name(target))
        stripped = _UUID_SUFFIX_RE.sub('', target)
        if stripped != target:
            add_path(stripped)
            add_path(_sanitize_task_name(stripped))
    return candidates


def _enumerate_schedule_entries(manager):
    """从 Windows 任务计划读取真实任务名与原始显示名。"""
    entries = []
    pythoncom = None
    initialized = False
    try:
        try:
            import pythoncom as com
            com.CoInitialize()
            pythoncom, initialized = com, True
        except Exception:
            pass
        import win32com.client
        service = win32com.client.Dispatch('Schedule.Service')
        service.Connect()
        folder = service.GetFolder(manager.SCHEDULE_ROOT_PATH)
        collection = folder.GetTasks(0)
        for index in range(collection.Count):
            com_task = collection.Item(index + 1)
            try:
                description = str(com_task.Definition.RegistrationInfo.Description or '')
            except Exception:
                description = ''
            entries.append({
                'name': str(com_task.Name or ''),
                'path': f'{manager.SCHEDULE_ROOT_PATH}\\{com_task.Name}',
                'description': description,
            })
    except Exception as exc:
        logger.debug('schedule delete fallback enumeration failed: %s', exc)
    finally:
        if initialized and pythoncom is not None:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
    return entries


def install():
    """安装所有补丁；可重复调用，失败不影响主流程。"""
    global _INSTALLED
    if _INSTALLED:
        return
    _INSTALLED = True
    # 每个补丁独立兜底：一个 UI 补丁失败不能连带禁用 COM 容错/删除回退。
    for patch in (_patch_schedule_root_path, _sync_legacy_schedule_tasks,
                  _repair_stale_schedule_tasks,
                  _patch_create_dialog, _patch_modify_dialog, _patch_task_created,
                  _patch_task_modified, _patch_create_task,
                  _patch_serialized_task_name, _patch_description,
                  _patch_com_parse, _patch_query_all_tasks, _patch_delete_task,
                  _patch_schedule_tab_auto_refresh):
        try:
            patch()
        except Exception:
            logger.exception('schedule patch %s failed; falling back', patch.__name__)


def _patch_schedule_root_path():
    """固定计划任务根目录，避免启动级随机 gui_title 让旧任务不可见。"""
    try:
        from src.runtime_hardening import apply_schedule_index_root_patch
        apply_schedule_index_root_patch()
    except Exception:
        logger.debug('schedule root patch skipped', exc_info=True)


def _sync_legacy_schedule_tasks():
    """把旧产品名文件夹下的计划任务迁移到新的中性文件夹。"""
    try:
        from src.runtime_hardening import sync_legacy_schedule_tasks
        sync_legacy_schedule_tasks()
    except Exception:
        logger.debug('legacy schedule sync skipped', exc_info=True)


def _repair_stale_schedule_tasks():
    """修复失效的计划任务路径（例如从离线版切换到便携版或移动安装目录）。"""
    try:
        from src.runtime_hardening import repair_stale_schedule_tasks
        repair_stale_schedule_tasks()
    except Exception:
        logger.debug('stale schedule repair skipped', exc_info=True)


def _patch_create_dialog():
    from PySide6.QtWidgets import QCheckBox, QLabel
    from Mon.ui.qt.kit.inputs import ComboBox
    from Mon.ui.qt.tasks import ScheduleTaskTab as mod

    original_init = mod.CreateScheduleTaskDialog.__init__

    def patched_init(self, parent=None):
        # 上一次弹窗取消时 on_create 不会触发；不清空会让旧选择写进新任务。
        _reset_extras()
        original_init(self, parent)
        grid = self.form.grid
        row = getattr(self.form, '_row', 0)
        try:
            # 计划配置只对「日常一条龙」生效；执行账号与客户端服务器对所有
            # 任务生效（任何任务都可在启动时登录指定账号、选择国服/国际服）。
            self.schedule_plan_label = QLabel(_tr('计划配置'), self.panel)
            self.schedule_plan_combo = ComboBox(parent=self.panel)
            self.schedule_plan_combo.addItems([_tr('不限制（沿用计划默认）')] + _plans())
            grid.addWidget(self.schedule_plan_label, row, 0)
            grid.addWidget(self.schedule_plan_combo, row, 1)
            row += 1

            self.schedule_account_label = QLabel(_tr('执行账号'), self.panel)
            self.schedule_account_combo = ComboBox(parent=self.panel)
            self.schedule_account_combo.addItems([_tr('当前账号')] + _accounts())
            grid.addWidget(self.schedule_account_label, row, 0)
            grid.addWidget(self.schedule_account_combo, row, 1)
            row += 1

            self.schedule_server_label = QLabel(_tr('客户端服务器'), self.panel)
            self.schedule_server_combo = ComboBox(parent=self.panel)
            self.schedule_server_combo.addItems([_tr('跟随全局'), '国服', '国际服'])
            grid.addWidget(self.schedule_server_label, row, 0)
            grid.addWidget(self.schedule_server_combo, row, 1)
            row += 1

            device_options = [_tr(opt) for opt in _SCHEDULE_DEVICE_OPTIONS]
            self.schedule_device_label = QLabel(_tr('运行设备'), self.panel)
            self.schedule_device_combo = ComboBox(parent=self.panel)
            self.schedule_device_combo.addItems(device_options)
            grid.addWidget(self.schedule_device_label, row, 0)
            grid.addWidget(self.schedule_device_combo, row, 1)
            row += 1

            stamina_options = [_tr(opt) for opt in _SCHEDULE_STAMINA_OPTIONS]
            self.schedule_wait_label = QLabel(_tr('等待体力恢复'), self.panel)
            self.schedule_wait_combo = ComboBox(parent=self.panel)
            self.schedule_wait_combo.addItems(stamina_options)
            grid.addWidget(self.schedule_wait_label, row, 0)
            grid.addWidget(self.schedule_wait_combo, row, 1)
            row += 1

            self.schedule_backup_label = QLabel(_tr('自动使用备用结晶'), self.panel)
            self.schedule_backup_combo = ComboBox(parent=self.panel)
            self.schedule_backup_combo.addItems(stamina_options)
            grid.addWidget(self.schedule_backup_label, row, 0)
            grid.addWidget(self.schedule_backup_combo, row, 1)
            row += 1

            self.schedule_missed_label = QLabel(_tr('错过补跑'), self.panel)
            self.schedule_missed_check = QCheckBox(_tr('错过计划时间后尽快补跑'), self.panel)
            self.schedule_missed_check.setChecked(False)
            self.schedule_missed_check.setToolTip(_tr(
                '开启后，若关机/休眠错过定时，开机后会尽快补跑；默认关闭，避免开机补跑与当前任务冲突。'
            ))
            grid.addWidget(self.schedule_missed_label, row, 0)
            grid.addWidget(self.schedule_missed_check, row, 1)
            row += 1

            self.schedule_launcher_label = QLabel(_tr('启动方式'), self.panel)
            self.schedule_launcher_check = QCheckBox(
                _tr('通过启动器启动（启动前自动检测更新）'), self.panel
            )
            self.schedule_launcher_check.setChecked(False)
            self.schedule_launcher_check.setToolTip(_tr(
                '开启后，定时触发时先拉起启动器检查并应用更新，再自动启动并执行本次任务；需在启动器中保持「自动启动」开启。离线包或已有实例运行时自动回退为直接启动。'
            ))
            grid.addWidget(self.schedule_launcher_label, row, 0)
            grid.addWidget(self.schedule_launcher_check, row, 1)
            row += 1
            self.form._row = row

            def _sync_extras_visibility(index=None):
                selected = self.tasks[index] if (index is not None
                                                 and 0 <= index < len(self.tasks)) else None
                # Keep using the helper as the single source of truth: tests and
                # callers patch _is_routine_task to recognise stub task objects.
                is_routine = _is_routine_task(selected) if selected is not None else False
                kind = type(selected).__name__ if selected is not None else ''
                # 计划/流程配置及体力覆盖仅一条龙与自定义任务流可见；账号、服务器对所有任务可见。
                for widget in (self.schedule_plan_label, self.schedule_plan_combo,
                               self.schedule_wait_label, self.schedule_wait_combo,
                               self.schedule_backup_label, self.schedule_backup_combo):
                    widget.setVisible(is_routine)
                if is_routine:
                    # 一条龙显示「计划配置」，任务流显示「任务流」；复用同一
                    # --routine-plan 参数通道，运行时各自按名字读取。
                    options = _flows() if kind == 'CustomFlowTask' else _plans()
                    label = _tr('任务流') if kind == 'CustomFlowTask' else _tr('计划配置')
                    current = self.schedule_plan_combo.currentText()
                    self.schedule_plan_label.setText(label)
                    self.schedule_plan_combo.blockSignals(True)
                    self.schedule_plan_combo.clear()
                    self.schedule_plan_combo.addItems(
                        [_tr('不限制（沿用计划默认）')] + options)
                    if current in options:
                        self.schedule_plan_combo.setCurrentText(current)
                    self.schedule_plan_combo.blockSignals(False)
                else:
                    # 切走时清空配置，防止残留值被写进定时任务参数
                    self.schedule_plan_combo.setCurrentIndex(0)
                    self.schedule_wait_combo.setCurrentIndex(0)
                    self.schedule_backup_combo.setCurrentIndex(0)
                try:
                    # 与框架 _on_trigger_type_changed 保持一致：只在窗口可见时
                    # 用 _fit() 重新居中面板。dialog 本身铺满父窗口且没有 layout，
                    # 直接 adjustSize() 会把它收缩到极小的 sizeHint，令 panel 错位、
                    # 内容看起来被挤压（这正是动态显示隐藏引入拥挤感的原因）。
                    if self.form.dialog.isVisible():
                        self.form.dialog._fit()
                except Exception:
                    pass

            self._sync_schedule_extras = _sync_extras_visibility
            try:
                self.task_combo.currentIndexChanged.connect(_sync_extras_visibility)
                _sync_extras_visibility(self.task_combo.currentIndex())
            except Exception:
                pass
        except Exception:
            logger.exception('failed to add schedule extras to dialog')

    mod.CreateScheduleTaskDialog.__init__ = patched_init

    original_create = mod.CreateScheduleTaskDialog.on_create

    def patched_on_create(self):
        try:
            index = self.task_combo.currentIndex()
            is_routine = 0 <= index < len(self.tasks) and _is_routine_task(self.tasks[index])
            # 计划配置仅一条龙；账号/服务器对所有任务都读取。
            _LAST_EXTRAS['plan'] = (self.schedule_plan_combo.currentText()
                                    if is_routine and hasattr(self, 'schedule_plan_combo') else '')
            _LAST_EXTRAS['account'] = (self.schedule_account_combo.currentText()
                                       if hasattr(self, 'schedule_account_combo') else '')
            _LAST_EXTRAS['server'] = (self.schedule_server_combo.currentText()
                                      if hasattr(self, 'schedule_server_combo') else '')
            _LAST_EXTRAS['device'] = (self.schedule_device_combo.currentText()
                                      if hasattr(self, 'schedule_device_combo') else '')
            _LAST_EXTRAS['start_when_available'] = (
                bool(self.schedule_missed_check.isChecked())
                if hasattr(self, 'schedule_missed_check') else False
            )
            _LAST_EXTRAS['via_launcher'] = (
                bool(self.schedule_launcher_check.isChecked())
                if hasattr(self, 'schedule_launcher_check') else False
            )
            _LAST_EXTRAS['wait_stamina'] = (
                self.schedule_wait_combo.currentText()
                if is_routine and hasattr(self, 'schedule_wait_combo') else ''
            )
            _LAST_EXTRAS['use_backup_crystal'] = (
                self.schedule_backup_combo.currentText()
                if is_routine and hasattr(self, 'schedule_backup_combo') else ''
            )
        except Exception:
            _reset_extras()
        return original_create(self)

    mod.CreateScheduleTaskDialog.on_create = patched_on_create


def _patch_modify_dialog():
    """修改已有计划任务时保留任务流/账号/服务器选择。

    框架的 on_task_modified 会先 delete_task 再 create_task；修改弹窗没有
    我们的扩展控件，旧参数不会写回 XML，于是定时任务回退到配置默认流程。
    """
    from PySide6.QtWidgets import QCheckBox, QLabel
    from Mon.ui.qt.kit.inputs import ComboBox
    from Mon.ui.qt.tasks import ScheduleTaskTab as mod

    original_init = mod.ModifyScheduleTaskDialog.__init__

    def patched_init(self, task_info, parent=None):
        # 同上：打开修改弹窗即作废上一次未提交的选择。
        _reset_extras()
        original_init(self, task_info, parent)
        try:
            from src.schedule_runtime import parse_task_args

            old = parse_task_args(getattr(task_info, 'actions', ''))
            if not old:
                old = parse_task_args(getattr(task_info, 'xml_config', ''))
            grid = self.form.grid
            row = getattr(self.form, '_row', 0)
            any_plan = _tr('不限制（沿用计划默认）')
            current_account = _tr('当前账号')
            follow_server = _tr('跟随全局')

            selected = _task_at_index(getattr(self, 'task_index', 0))
            is_routine = _is_routine_task(selected)
            kind = type(selected).__name__ if selected is not None else ''
            plan_options = _flows() if kind == 'CustomFlowTask' else _plans()
            plan_label = _tr('任务流') if kind == 'CustomFlowTask' else _tr('计划配置')
            plan_value = old.get('plan') or any_plan
            if plan_value not in [any_plan] + plan_options:
                plan_value = any_plan
            account_value = old.get('account') or current_account
            server_value = old.get('server') or follow_server

            self.schedule_plan_label = QLabel(plan_label, self.panel)
            self.schedule_plan_combo = ComboBox(parent=self.panel)
            self.schedule_plan_combo.addItems([any_plan] + plan_options)
            self.schedule_plan_combo.setCurrentText(plan_value)
            self.schedule_plan_label.setVisible(is_routine)
            self.schedule_plan_combo.setVisible(is_routine)
            grid.addWidget(self.schedule_plan_label, row, 0)
            grid.addWidget(self.schedule_plan_combo, row, 1)
            row += 1

            self.schedule_account_label = QLabel(_tr('执行账号'), self.panel)
            self.schedule_account_combo = ComboBox(parent=self.panel)
            self.schedule_account_combo.addItems([current_account] + _accounts())
            self.schedule_account_combo.setCurrentText(account_value)
            grid.addWidget(self.schedule_account_label, row, 0)
            grid.addWidget(self.schedule_account_combo, row, 1)
            row += 1

            self.schedule_server_label = QLabel(_tr('客户端服务器'), self.panel)
            self.schedule_server_combo = ComboBox(parent=self.panel)
            self.schedule_server_combo.addItems([follow_server, '国服', '国际服'])
            self.schedule_server_combo.setCurrentText(server_value)
            grid.addWidget(self.schedule_server_label, row, 0)
            grid.addWidget(self.schedule_server_combo, row, 1)
            row += 1

            device_options = [_tr(opt) for opt in _SCHEDULE_DEVICE_OPTIONS]
            self.schedule_device_label = QLabel(_tr('运行设备'), self.panel)
            self.schedule_device_combo = ComboBox(parent=self.panel)
            self.schedule_device_combo.addItems(device_options)
            self.schedule_device_combo.setCurrentText(_tr(_cli_to_device(old.get('device'))))
            grid.addWidget(self.schedule_device_label, row, 0)
            grid.addWidget(self.schedule_device_combo, row, 1)
            row += 1

            stamina_options = [_tr(opt) for opt in _SCHEDULE_STAMINA_OPTIONS]
            self.schedule_wait_label = QLabel(_tr('等待体力恢复'), self.panel)
            self.schedule_wait_combo = ComboBox(parent=self.panel)
            self.schedule_wait_combo.addItems(stamina_options)
            self.schedule_wait_combo.setCurrentText(_tr(_cli_to_policy(old.get('wait_stamina'))))
            self.schedule_wait_label.setVisible(is_routine)
            self.schedule_wait_combo.setVisible(is_routine)
            grid.addWidget(self.schedule_wait_label, row, 0)
            grid.addWidget(self.schedule_wait_combo, row, 1)
            row += 1

            self.schedule_backup_label = QLabel(_tr('自动使用备用结晶'), self.panel)
            self.schedule_backup_combo = ComboBox(parent=self.panel)
            self.schedule_backup_combo.addItems(stamina_options)
            self.schedule_backup_combo.setCurrentText(_tr(_cli_to_policy(old.get('use_backup_crystal'))))
            self.schedule_backup_label.setVisible(is_routine)
            self.schedule_backup_combo.setVisible(is_routine)
            grid.addWidget(self.schedule_backup_label, row, 0)
            grid.addWidget(self.schedule_backup_combo, row, 1)
            row += 1

            missed_value = parse_start_when_available(
                getattr(task_info, 'xml_config', ''), default=False
            )
            self.schedule_missed_label = QLabel(_tr('错过补跑'), self.panel)
            self.schedule_missed_check = QCheckBox(_tr('错过计划时间后尽快补跑'), self.panel)
            self.schedule_missed_check.setChecked(missed_value)
            self.schedule_missed_check.setToolTip(_tr(
                '开启后，若关机/休眠错过定时，开机后会尽快补跑；默认关闭，避免开机补跑与当前任务冲突。'
            ))
            grid.addWidget(self.schedule_missed_label, row, 0)
            grid.addWidget(self.schedule_missed_check, row, 1)
            row += 1

            via_launcher_value = bool(old.get('via_launcher', False))
            self.schedule_launcher_label = QLabel(_tr('启动方式'), self.panel)
            self.schedule_launcher_check = QCheckBox(
                _tr('通过启动器启动（启动前自动检测更新）'), self.panel
            )
            self.schedule_launcher_check.setChecked(via_launcher_value)
            self.schedule_launcher_check.setToolTip(_tr(
                '开启后，定时触发时先拉起启动器检查并应用更新，再自动启动并执行本次任务；需在启动器中保持「自动启动」开启。离线包或已有实例运行时自动回退为直接启动。'
            ))
            grid.addWidget(self.schedule_launcher_label, row, 0)
            grid.addWidget(self.schedule_launcher_check, row, 1)
            row += 1
            self.form._row = row
        except Exception:
            logger.exception('failed to add schedule extras to modify dialog')

    mod.ModifyScheduleTaskDialog.__init__ = patched_init

    original_modify = mod.ModifyScheduleTaskDialog.on_modify

    def patched_modify(self):
        try:
            selected = _task_at_index(getattr(self, 'task_index', 0))
            is_routine = _is_routine_task(selected)
            _LAST_EXTRAS['plan'] = (self.schedule_plan_combo.currentText()
                                    if is_routine and hasattr(self, 'schedule_plan_combo') else '')
            _LAST_EXTRAS['account'] = (self.schedule_account_combo.currentText()
                                       if hasattr(self, 'schedule_account_combo') else '')
            _LAST_EXTRAS['server'] = (self.schedule_server_combo.currentText()
                                      if hasattr(self, 'schedule_server_combo') else '')
            _LAST_EXTRAS['device'] = (self.schedule_device_combo.currentText()
                                      if hasattr(self, 'schedule_device_combo') else '')
            _LAST_EXTRAS['start_when_available'] = (
                bool(self.schedule_missed_check.isChecked())
                if hasattr(self, 'schedule_missed_check') else False
            )
            _LAST_EXTRAS['via_launcher'] = (
                bool(self.schedule_launcher_check.isChecked())
                if hasattr(self, 'schedule_launcher_check') else False
            )
            _LAST_EXTRAS['wait_stamina'] = (
                self.schedule_wait_combo.currentText()
                if is_routine and hasattr(self, 'schedule_wait_combo') else ''
            )
            _LAST_EXTRAS['use_backup_crystal'] = (
                self.schedule_backup_combo.currentText()
                if is_routine and hasattr(self, 'schedule_backup_combo') else ''
            )
        except Exception:
            _reset_extras()
        return original_modify(self)

    mod.ModifyScheduleTaskDialog.on_modify = patched_modify


def _is_admin():
    """Return True when the current process runs elevated."""
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _cache_task_paths(tab, task_name):
    """Return the cached scheduler paths registered for ``task_name``."""
    paths = set()
    try:
        manager = getattr(tab, 'schedule_manager', None)
        cache = getattr(manager, 'cache', None)
        entries = cache.get_all() if cache is not None else None
        for info in entries or ():
            if getattr(info, 'name', '') == task_name:
                paths.add(str(getattr(info, 'path', '') or ''))
    except Exception:
        pass
    return paths


def _hint_admin_required(tab, task_name, before_paths):
    """Show an actionable hint when a non-elevated create_task call failed.

    Registering a task with ``<RunLevel>HighestAvailable</RunLevel>`` requires
    an elevated caller; Task Scheduler rejects it with access denied and the
    stock UI only reports a generic "Failed to create task".
    """
    if _is_admin():
        return
    if _cache_task_paths(tab, task_name) - set(before_paths or ()):
        return
    try:
        tab.show_error(_tr('创建计划任务需要管理员权限，请关闭后右键以管理员身份运行'))
    except Exception:
        pass


def _patch_task_created():
    from Mon.ui.qt.tasks import ScheduleTaskTab as mod

    original = mod.ScheduleTaskTab.on_task_created

    def patched(self, name, task_index, trigger_type, timeout_hours, start_hour, start_minute,
                auto_exit, interval_days=0, interval_hours=0):
        # on_create 已把本次选择写入模块变量（signal 不带这两个值）
        manager = getattr(self, 'schedule_manager', None)
        _set_manager_extras(manager, _take_extras())
        display_name = name or f"AutoTask_{task_index}"
        before_paths = _cache_task_paths(self, display_name)
        try:
            result = original(self, name, task_index, trigger_type, timeout_hours, start_hour,
                              start_minute, auto_exit, interval_days, interval_hours)
            _hint_admin_required(self, display_name, before_paths)
            return result
        finally:
            _clear_manager_extras(manager)

    mod.ScheduleTaskTab.on_task_created = patched


def _patch_task_modified():
    """修改任务走 delete+create，同样要把弹窗里的参数传给 create_task。"""
    from Mon.ui.qt.tasks import ScheduleTaskTab as mod

    original = mod.ScheduleTaskTab.on_task_modified

    def patched(self, name, task_index, trigger_type, timeout_hours, start_hour,
                start_minute, auto_exit, interval_days=0, interval_hours=0):
        manager = getattr(self, 'schedule_manager', None)
        _set_manager_extras(manager, _take_extras())
        try:
            return original(self, name, task_index, trigger_type, timeout_hours, start_hour,
                            start_minute, auto_exit, interval_days, interval_hours)
        finally:
            _clear_manager_extras(manager)

    mod.ScheduleTaskTab.on_task_modified = patched


def _patch_create_task():
    import re
    from src.schedule_runtime import build_task_args
    from Mon.util import windows_schedule as mod

    original_generate = mod.WindowsScheduleManager._generate_task_xml
    if getattr(original_generate, '_extras_patched', False):
        return

    def patched_generate(self, *args, **kwargs):
        xml = original_generate(self, *args, **kwargs)
        # 一次性消费：即使原流程后面再次生成 XML，也不会继承本次参数。
        plan = getattr(self, '_next_plan', '') or ''
        account = getattr(self, '_next_account', '') or ''
        server = getattr(self, '_next_server', '') or ''
        device = getattr(self, '_next_device', '') or ''
        start_when_available = getattr(self, '_next_start_when_available', None)
        via_launcher = bool(getattr(self, '_next_via_launcher', False))
        wait_stamina = getattr(self, '_next_wait_stamina', '') or ''
        use_backup_crystal = getattr(self, '_next_use_backup_crystal', '') or ''
        _clear_manager_extras(self)
        xml = apply_start_when_available(
            xml, False if start_when_available is None else bool(start_when_available)
        )
        effective_plan = None if plan.startswith(('不限制', '当前账号')) or not plan else plan
        effective_account = None if account.startswith(('不限制', '当前账号')) or not account else account
        effective_server = None if server.startswith(('跟随全局', '不限制')) or server not in ('国服', '国际服') else server
        effective_device = _device_to_cli(device)
        extra = build_task_args(
            effective_plan,
            effective_account,
            effective_server,
            wait_stamina=_policy_to_cli(wait_stamina),
            use_backup_crystal=_policy_to_cli(use_backup_crystal),
            device=effective_device,
            via_launcher=via_launcher,
        )
        if not extra:
            return xml
        logger.info('schedule task args encoded: plan_set=%s, server=%s, device=%s',
                    bool(effective_plan), effective_server or '-', effective_device or '-')
        from xml.sax.saxutils import escape as xml_escape
        escaped_extra = xml_escape(extra)
        # 把自定义参数追加进 <Arguments>main.py -t ...</Arguments>
        def append(match):
            inner = match.group(1).rstrip()
            return f'<Arguments>{inner} {escaped_extra}</Arguments>'

        try:
            xml = re.sub(r'<Arguments>(.*?)</Arguments>', append, xml, count=1, flags=re.S)
        except Exception:
            logger.exception('failed to append schedule args to XML')
        return xml

    patched_generate._extras_patched = True
    mod.WindowsScheduleManager._generate_task_xml = patched_generate


def _patch_serialized_task_name():
    """Windows 任务计划里只显示中性序列号，真实名写入应用侧映射文件。

    框架原本用「真实任务名_随机后缀」注册系统任务，任务计划程序里能直接
    看到用户起的任务名。这里改为分配 T0001 这类序列号；每次创建新任务都
    分配新号（replace_task 依赖新旧路径不同）。UI 显示名由描述元数据恢复，
    因此应用界面看到的仍是原任务名，功能不受影响。
    """
    from Mon.util import windows_schedule as mod

    if getattr(mod.WindowsScheduleManager._compose_unique_scheduler_task_name,
               '_serialized_patched', False):
        return
    original = mod.WindowsScheduleManager._compose_unique_scheduler_task_name

    def patched(self, original_task_name):
        try:
            serial, _ = allocate_serial(
                original_task_name, _config_folder(),
                taken=_cached_serials(self))
            self._last_serial = serial
            return serial
        except Exception:
            logger.exception('serial allocation failed; falling back to stock name')
            self._last_serial = ''
            return original(self, original_task_name)

    patched._serialized_patched = True
    mod.WindowsScheduleManager._compose_unique_scheduler_task_name = patched


def _patch_description():
    """描述里的真实任务名编码存储，UI 读取时解码恢复显示名。

    Windows 任务属性里能看到描述，明文写真实名会泄露任务标识。编码只影响
    系统侧可见文本；应用查询走 patch 后的 _extract_original_name_from_description
    解码，显示与删除均不受影响。旧版明文描述也保持兼容。
    """
    from Mon.util import windows_schedule as mod

    cls = mod.WindowsScheduleManager
    # New tasks use a neutral description marker; extraction below still reads
    # the legacy marker so tasks created by older builds stay editable.
    if not getattr(cls, '_appruntime_tag_patched', False):
        cls.ORIGINAL_NAME_TAG = _NEUTRAL_NAME_TAG
        cls._appruntime_tag_patched = True
    compose = cls._compose_description_with_original_name
    if not getattr(compose, '_serialized_patched', False):

        def patched_compose(self, description, original_name):
            desc = (description or '').strip()
            meta = f'{self.ORIGINAL_NAME_TAG}{encode_original_name(original_name)}'
            # 在系统任务属性里只暴露序列号，方便人工核对而不泄露真实任务名。
            serial = getattr(self, '_last_serial', '') or ''
            if serial:
                meta = f'{meta}\n{SERIAL_TAG}{serial}'
            return f'{desc}\n{meta}' if desc else meta

        patched_compose._serialized_patched = True
        cls._compose_description_with_original_name = patched_compose

    extract = cls._extract_original_name_from_description
    if not getattr(extract, '_serialized_patched', False):

        def patched_extract(self, description):
            text = str(description or '')
            marker = text.rfind(self.ORIGINAL_NAME_TAG)
            tag = self.ORIGINAL_NAME_TAG
            if marker < 0:
                marker = text.rfind(_ORIGINAL_NAME_TAG)
                tag = _ORIGINAL_NAME_TAG
            if marker < 0:
                return None
            payload = text[marker + len(tag):].strip()
            if not payload:
                return None
            # 描述尾部可能追加了 [ww-serial]，按标记截断后再解码。
            tag_pos = payload.rfind(SERIAL_TAG)
            if tag_pos >= 0:
                payload = payload[:tag_pos].strip()
            value = decode_original_name(payload)
            return value or None

        patched_extract._serialized_patched = True
        cls._extract_original_name_from_description = patched_extract


def _safe_com_datetime(value):
    """把 COM 的 PyTime 转成字符串；缺 win32timezone 时不能让整条任务解析失败。

    pywin32 的 PyTime.__str__ 内部会 import win32timezone；精简/离线包若漏收
    这个纯 Python 模块，访问 NextRunTime/LastRunTime 会抛 ImportError。框架的
    _parse_task_from_com 用一个大 try 包住全部字段，于是返回一个 name="" 的空
    任务——界面显示「未知/下次运行 -」，删除时又因空名被判只读而拒绝。
    这里把时间字段单独降级为空串，保证名称/状态/路径仍能正确解析。
    """
    if value in (None, ''):
        return ''
    try:
        return str(value)
    except Exception:
        try:
            # PyTime 也提供 strftime，作为不依赖 win32timezone 的兜底
            return value.strftime('%Y/%m/%d %H:%M:%S')
        except Exception:
            return ''


def _is_app_idle_for_schedule():
    """Return True when the app executor/start controller has no active or queued onetime task."""
    try:
        from Mon import og
        executor = getattr(og, 'executor', None)
        if executor is None:
            return False
        current = getattr(executor, 'current_task', None)
        if current is not None and getattr(current, 'running', False):
            trigger_tasks = getattr(executor, 'trigger_tasks', None) or ()
            if current not in trigger_tasks:
                return False
        for task in getattr(executor, 'onetime_tasks', None) or ():
            if getattr(task, 'running', False) or getattr(task, 'enabled', False):
                return False
        controller = getattr(getattr(og, 'app', None), 'start_controller', None)
        if controller is not None:
            if getattr(controller, 'starting', False):
                return False
            pending_pair = getattr(controller, '__dict__', {}).get('_pending')
            if isinstance(pending_pair, tuple) and len(pending_pair) == 2:
                lock, pending_items = pending_pair
                try:
                    with lock:
                        if pending_items:
                            return False
                except Exception:
                    if pending_items:
                        return False
        return True
    except Exception:
        return False


def _matches_launch_task_info(task_info):
    """Return True when ``task_info`` corresponds to this process's ``-t`` launch task."""
    try:
        from Mon.util.windows_schedule import extract_task_target
        from src.schedule_runtime import launch_task_signature, parse_task_args

        launch_target, launch_plan = launch_task_signature()
        if not launch_target:
            return False
        target_low = str(launch_target).strip().lower()
        candidates = set()
        ident = str(getattr(task_info, 'task_identifier', '') or '').strip().lower()
        if ident:
            candidates.add(ident)
            candidates.add(ident.rsplit('.', 1)[-1])
        idx = getattr(task_info, 'task_index', -1)
        if isinstance(idx, int) and idx >= 0:
            candidates.add(str(idx))
        actions = str(getattr(task_info, 'actions', '') or '')
        xml = str(getattr(task_info, 'xml_config', '') or '')
        extracted = extract_task_target(actions, xml)
        if extracted:
            ext_low = str(extracted).strip().lower()
            candidates.add(ext_low)
            candidates.add(ext_low.rsplit('.', 1)[-1])
        if target_low not in candidates and target_low.rsplit('.', 1)[-1] not in candidates:
            return False
        if launch_plan:
            parsed = parse_task_args(actions or xml)
            if parsed.get('plan') != launch_plan:
                return False
        return True
    except Exception:
        return False


def normalize_schedule_task_status(task_info):
    """Normalize stale Windows Task Scheduler 'Running' status after the app task has finished.

    Windows Task Scheduler keeps State=4 (Running) for as long as the launched
    process stays alive even after the internal task finishes.
    """
    if task_info is None or getattr(task_info, 'read_only', False):
        return task_info
    status = str(getattr(task_info, 'status', '') or '').strip().lower()
    if status not in ('running', '正在运行'):
        return task_info
    try:
        from src.schedule_runtime import is_launch_task_finished
        launch_done = is_launch_task_finished()
    except Exception:
        launch_done = False
    if _is_app_idle_for_schedule() or (launch_done and _matches_launch_task_info(task_info)):
        task_info.status = 'Ready' if getattr(task_info, 'enabled', False) else 'Disabled'
    return task_info


def _patch_com_parse():
    """让 COM 任务解析对时间字段的缺失datetime模块免疫。"""
    from Mon.util import windows_schedule as mod

    original = mod.WindowsScheduleManager._parse_task_from_com

    # 部分 PyTime 实现连属性访问都会触发 win32timezone 导入，因此用代理对象
    # 在访问 NextRunTime/LastRunTime/LastTaskResult 时就地降级。
    class _SafeTask:
        """递归代理 COM 对象：任意层级的 PyTime 字段都安全字符串化。"""

        def __init__(self, wrapped):
            object.__setattr__(self, '_wrapped', wrapped)

        def __getattr__(self, name):
            value = getattr(object.__getattribute__(self, '_wrapped'), name)
            if name in ('NextRunTime', 'LastRunTime', 'Date'):
                return _safe_com_datetime(value)
            if name in ('Definition', 'RegistrationInfo', 'Triggers', 'Actions'):
                return _SafeTask(value)
            return value

        def __iter__(self):
            for item in object.__getattribute__(self, '_wrapped'):
                yield _SafeTask(item)

        def __len__(self):
            return len(object.__getattribute__(self, '_wrapped'))

        def __getitem__(self, index):
            return _SafeTask(object.__getattribute__(self, '_wrapped')[index])

    def patched(self, com_task, schedule_root_path=""):
        try:
            return normalize_schedule_task_status(
                original(self, _SafeTask(com_task), schedule_root_path)
            )
        except Exception:
            logger.exception('COM task parse failed even with safe time proxy')
            return mod.ScheduleTaskInfo(name="", status="Unknown")

    mod.WindowsScheduleManager._parse_task_from_com = patched


def _patch_query_all_tasks():
    """Normalize task status on both cached and freshly synced query_all_tasks results."""
    from Mon.util import windows_schedule as mod

    original = mod.WindowsScheduleManager.query_all_tasks
    if getattr(original, '_status_normalized', False):
        return

    def patched(self, force_sync=False):
        tasks = original(self, force_sync=force_sync)
        for info in tasks or ():
            normalize_schedule_task_status(info)
        return tasks

    patched._status_normalized = True
    mod.WindowsScheduleManager.query_all_tasks = patched


def _refresh_live_schedule_tabs():
    """Refresh any live ScheduleTaskTab instances on the Qt main thread."""
    try:
        from PySide6.QtWidgets import QApplication
        from shiboken6 import isValid
        from Mon.ui.qt.tasks import ScheduleTaskTab as mod
        tab_cls = getattr(mod, 'ScheduleTaskTab', None)
        if tab_cls is None:
            return
        for widget in QApplication.allWidgets():
            if isinstance(widget, tab_cls) and isValid(widget) and not getattr(widget, 'refreshing', False):
                widget.on_refresh(notify=False)
    except Exception:
        logger.debug('auto refresh live schedule tabs skipped', exc_info=True)


def _on_task_finish_refresh_schedule(executor, task, is_trigger_task):
    if is_trigger_task:
        return
    try:
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, _refresh_live_schedule_tabs)
    except Exception:
        logger.debug('schedule tab refresh timer failed', exc_info=True)


def _patch_schedule_tab_auto_refresh():
    """Refresh ScheduleTaskTab when shown or when a one-time task finishes."""
    import time
    from Mon.ui.qt.tasks import ScheduleTaskTab as mod

    tab_cls = getattr(mod, 'ScheduleTaskTab', None)
    if tab_cls is not None and not getattr(tab_cls, '_auto_refresh_patched', False):
        original_show = tab_cls.showEvent

        def patched_show(self, event):
            original_show(self, event)
            try:
                now = time.monotonic()
                last = float(getattr(self, '_last_auto_refresh_ts', 0.0) or 0.0)
                if not getattr(self, 'refreshing', False) and (now - last) >= 3.0:
                    self._last_auto_refresh_ts = now
                    self.on_refresh(notify=False)
            except Exception:
                logger.debug('schedule tab showEvent auto refresh skipped', exc_info=True)

        tab_cls.showEvent = patched_show
        tab_cls._auto_refresh_patched = True

    try:
        from Mon.hooks import hooks
        hooks.register_task_finish(
            _on_task_finish_refresh_schedule,
            name='appruntime.schedule_tab_refresh',
            order=95,
        )
    except Exception:
        logger.debug('schedule tab task_finish hook skipped', exc_info=True)


def _patch_delete_task():
    """缓存路径失效时按真实任务名/序列号回退删除，避免「删除失败」死循环。"""
    from Mon.util import windows_schedule as mod

    original = mod.WindowsScheduleManager.delete_task

    def patched(self, task_name):
        if original(self, task_name):
            return True
        try:
            cached = None
            try:
                cached = self.cache.get(task_name)
            except Exception:
                pass
            candidates = schedule_delete_candidates(
                task_name, cached, _enumerate_schedule_entries(self),
                getattr(self, 'SCHEDULE_ROOT_PATH', ''),
                serials=_serials_for_display_name(task_name))
            for path in candidates:
                try:
                    if not self._delete_task_by_path(path):
                        continue
                    # 清掉所有指向同一任务的缓存键，刷新后不会再出现幽灵行。
                    for info in list(self.cache.get_all()):
                        if info.path == path or info.name == task_name or (
                                cached is not None and info.name == cached.name):
                            self.cache.remove(info.path or info.name)
                    self.cache.remove(task_name)
                    logger.info('schedule task deleted via fallback path: %s', path)
                    return True
                except Exception as exc:
                    logger.debug('schedule delete fallback %s failed: %s', path, exc)
        except Exception:
            logger.exception('schedule delete fallback failed')
        return False

    mod.WindowsScheduleManager.delete_task = patched
