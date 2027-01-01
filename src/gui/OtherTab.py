"""「其他」页: 零散功能的大类, 每个功能是里面的一个子页签。

加新功能: 写一个 QWidget, 在 SECTIONS 里加一行。
"""
from Mon.ui.qt.kit.icons import icon
from Mon.ui.qt.kit.tabs import TabStrip
from Mon.ui.qt.widget.CustomTab import CustomTab
from src.gui.GachaPanel import GachaPanel
from src.gui.MapPanel import MapPanel

# (键, 子页签名, 内容)
SECTIONS = (('gacha', '抽卡记录', GachaPanel),
            ('map', '悬浮大地图', MapPanel))


class OtherTab(CustomTab):
    nav_section = 'game'

    def __init__(self):
        super().__init__()
        self.sections = TabStrip(look='underline')
        self.add_widget(self.sections)
        self.panels = {}
        for key, title, panel_class in SECTIONS:
            panel = self.panels[key] = panel_class()
            self.sections.add_tab(key, title)
            self.add_widget(panel)
            panel.setVisible(key == self.sections.current_key())
        self.sections.current_changed.connect(self._show_section)

    @property
    def name(self):
        return '其他'

    @property
    def icon(self):
        return icon('grid')

    def _show_section(self, current):
        for key, panel in self.panels.items():
            panel.setVisible(key == current)
