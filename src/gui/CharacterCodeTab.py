import difflib
import json
import re
import threading
from datetime import datetime
from functools import cmp_to_key
from pathlib import Path

from PySide6.QtCore import QCollator, QLocale, QPointF, QRect, Qt, QSize, QUrl, Signal
from PySide6.QtGui import (
    QColor, QDesktopServices, QFont, QFontMetrics, QPainter, QPalette, QPixmap, QTextCursor, QTextFormat,
)
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QAbstractItemView, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QSizePolicy, QSplitter, QStyle,
    QStyledItemDelegate, QStyleOptionViewItem, QTableWidget, QTableWidgetItem, QTextEdit,
    QVBoxLayout, QWidget,
)
from Mon.ui.qt.kit.buttons import Button
from Mon.ui.qt.kit.dialogs import Dialog
from Mon.ui.qt.kit.feedback import show_toast
from Mon.ui.qt.kit.icons import icon
from Mon.ui.qt.kit.inputs import ComboBox
from Mon.ui.qt.kit.theme import theme

from Mon import Logger, og
from Mon.ui.qt.tasks.EditTaskTab import CodeEditor
from Mon.ui.qt.tasks.PythonHighlighter import PythonHighlighter
from Mon.ui.qt.widget.CustomTab import CustomTab
from src.endgame.accounts import list_endgame_accounts
from src.endgame.paths import config_dir
from src.endgame.roster import load_roster
from src.endgame.team_recommendation import (
    RECOMMENDED_SUFFIX,
    format_recommended_label,
    pick_recommended_team_key,
    pick_recommended_workshop_entry,
)
from src.task.account.AccountProfileStore import AccountProfileStore
from src.gui import WorkshopSource
from src.char import TeamVariants
from src.char.TeamVariants import (
    activate_variant, add_variant_from_archive, delete_variant, forget_active,
    import_archive_as_active, list_variants,
)
from src.char.CharFactory import apply_team_char_classes, char_dict
from src.char.CustomCharLoader import (
    TEAM_CODE_MODE_BUILTIN, TEAM_CODE_MODE_IMPORT, TEAM_CODE_STATE_NONE,
    changed_import_members, create_custom_team, delete_custom_team, drifted_team_members,
    export_custom_team, get_custom_team_folder, get_english_char_name,
    import_custom_team, inspect_team_archive, keep_drifted_code_as_import, list_custom_teams, normalize_custom_teams,
    normalize_team, read_builtin_char_code, read_team_char_code, read_team_manifest,
    save_team_code_as_import, switch_all_teams_code_mode, switch_team_code_mode, team_code_state,
    team_runs_custom_code,
)

BASE_CHAR_URL = "https://raw.githubusercontent.com/3055909481/Monster-ww/refs/heads/master/src/char/BaseChar.py"
UPLOAD_TEAM_URL = "https://github.com/3055909481/Monster-ww"
WORKSHOP_BUNDLE_DIR = Path(__file__).resolve().parent.parent.parent / "workshop_bundle"
WORKSHOP_INDEX = WORKSHOP_BUNDLE_DIR / "teams.json"
WORKSHOP_CODES_DIR = WORKSHOP_BUNDLE_DIR / "codes"
WORKSHOP_USER_AGENT = "AppRuntime"
# Online-refresh cache. Kept under the working tree's configs folder so it
# survives app updates (updater preserves configs/) and needs no admin rights.
WORKSHOP_CACHE_DIR = Path("configs") / "workshop_cache"
WORKSHOP_CACHE_INDEX = WORKSHOP_CACHE_DIR / "teams.json"
logger = Logger.get_logger(__name__)

# The team list marks each team with a haloed dot, and both switch buttons wear the
# color of the state they switch to, so the buttons double as the legend for the
# dots. Switching always moves a whole team, so a team is blue exactly when its
# members run imported code; a never imported team runs built in code and looks alike.
TEAM_CODE_STATE_COLORS = {
    # state: (light theme, dark theme)
    TEAM_CODE_MODE_IMPORT: ("#0F6CBD", "#479EF5"),
    TEAM_CODE_MODE_BUILTIN: ("#D13438", "#F1707B"),
}
STATE_DOT_SIZE = 14
STATE_DOT_CORE_SIZE = 8
STATE_DOT_HALO_ALPHA = 60
TEAM_CODE_STATE_ROLE = Qt.UserRole + 1
TEAM_ORDER_ROLE = Qt.UserRole + 2  # 三个类名, 主C在最前
TEAM_NAMES_ROLE = Qt.UserRole + 3  # 和上面一一对应的界面语言名字
TEAM_GROUP_START_ROLE = Qt.UserRole + 4  # 这一行换了主C, 上面画一条分隔线
TEAM_RECOMMENDED_ROLE = Qt.UserRole + 5

# 队伍列表一行的尺寸: 圆点 | 主C头像(大一号) 队友头像 x2 | 主C名 / 队友名
TEAM_ROW_HEIGHT = 44
TEAM_DIVIDER_HEIGHT = 9
TEAM_MAIN_HEAD_SIZE = 38
TEAM_MATE_HEAD_SIZE = 32
TEAM_HEAD_GAP = 3


TEAM_DOT_CUSTOM = "custom"
TEAM_DOT_EDITED = "edited"


def _state_colors(state):
    custom = state in (TEAM_CODE_MODE_IMPORT, TEAM_DOT_CUSTOM, TEAM_DOT_EDITED)
    return TEAM_CODE_STATE_COLORS[TEAM_CODE_MODE_IMPORT if custom else TEAM_CODE_MODE_BUILTIN]


def team_state_color(state):
    """Return the color of `state` in the current theme."""
    light, dark = _state_colors(state)
    return QColor(dark if theme.is_dark() else light)


ROLE_RANK = {"MainDps": 0, "SubDps": 1, "Healer": 2}
ROLE_RANK_OVERRIDES = {
    "Rover": 1.5,
    **{name: 2.5 for name in (
        "ShoreKeeper", "Verina", "Mornye", "Suisui", "Baizhi", "Youhu", "Lily", "Jianxin", "Taoqi")},
}


def _char_roles():
    """{类名: 排序档位}, 同时认英文显示名(工坊索引里写的是显示名)。"""
    roles = {}
    for info in char_dict.values():
        class_name = info["cls"].__name__
        rank = ROLE_RANK_OVERRIDES.get(class_name)
        if rank is None:
            rank = ROLE_RANK.get(str(getattr(info.get("char_type"), "value", "")), 3)
        roles[class_name.casefold()] = rank
        roles[get_english_char_name(class_name).casefold()] = rank
    return roles


def team_display_order(names, team=None):
    """把三个角色排成 主C、副C、辅助。"""
    roles = _char_roles()
    sizes = {}
    if team is not None:
        try:
            folder = get_custom_team_folder(team)
            for name in names:
                path = folder / f"{name}.py"
                sizes[name] = path.stat().st_size if path.is_file() else 0
        except (OSError, ValueError):
            sizes = {}
    return sorted(names, key=lambda name: (
        roles.get(str(name).strip().casefold(), 3),
        -sizes.get(name, 0),
        get_english_char_name(str(name).strip()).casefold(),
    ))


def _pinyin_sort_name(name):
    # 系统的拼音排序把「长离」的长读成 zhang, 会排到最后去
    return name.replace("长", "常").replace("長", "常")


def team_list_rows(teams, name_of):
    """队伍列表的顺序: 同一个主C的队挨在一起, 主C按拼音(其他语言按字母)排, 组里再按队友排。"""
    collator = QCollator(QLocale(QLocale.Chinese, QLocale.China))
    collator.setCaseSensitivity(Qt.CaseInsensitive)

    def compare(left, right):
        for left_name, right_name in zip(left[2], right[2]):
            result = collator.compare(_pinyin_sort_name(left_name), _pinyin_sort_name(right_name))
            if result:
                return result
        return (left[1] > right[1]) - (left[1] < right[1])

    rows = []
    for team in teams:
        order = team_display_order(team, team)
        rows.append((team, order, [name_of(class_name) for class_name in order]))
    return sorted(rows, key=cmp_to_key(compare))


def team_matches_search(query, class_names, names):
    """搜索框: 空格或逗号隔开的几个词都要能在这队的角色名里找到, 中英文名都认。"""
    text = "\n".join([*names, *class_names, *(get_english_char_name(name) for name in class_names)]).casefold()
    return all(word in text for word in re.split(r"[\s,，、]+", query.casefold()) if word)


def team_head_pixmap(class_name, size, form=None, widget=None):
    """assets/char_heads 的头像(和自动打本页同一套); 漂泊者带形态角标。"""
    from src.gui.EndgameTab import head_pixmap, screen_ratio
    from src.char.TeamDetails import rover_form_element
    return head_pixmap(class_name, size, screen_ratio(widget), rover_form_element(form) if form else None)


class TeamListDelegate(QStyledItemDelegate):
    """队伍列表的一行: 代码状态圆点、三个头像、主C名(粗)和队友名(小灰字); 换主C的地方上面留一条分隔线。"""

    def sizeHint(self, option, index):
        divider = TEAM_DIVIDER_HEIGHT if index.data(TEAM_GROUP_START_ROLE) else 0
        return QSize(100, TEAM_ROW_HEIGHT + divider)

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        text_color = opt.palette.color(QPalette.Text)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        if index.data(TEAM_GROUP_START_ROLE):
            line = QColor(text_color)
            line.setAlpha(40)
            painter.fillRect(QRect(opt.rect.left() + 8, opt.rect.top() + TEAM_DIVIDER_HEIGHT // 2,
                                   opt.rect.width() - 16, 1), line)
            opt.rect.setTop(opt.rect.top() + TEAM_DIVIDER_HEIGHT)
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        rect = opt.rect
        if index.data(TEAM_RECOMMENDED_ROLE):
            rec_bg = QColor(46, 160, 67, 45) if theme.is_dark() else QColor(46, 160, 67, 36)
            painter.setPen(Qt.NoPen)
            painter.setBrush(rec_bg)
            painter.drawRoundedRect(rect.adjusted(2, 1, -2, -1), 6, 6)
        if opt.state & QStyle.State_Selected:
            selected = team_state_color(TEAM_CODE_MODE_IMPORT)
            selected.setAlpha(45)
            painter.setPen(Qt.NoPen)
            painter.setBrush(selected)
            painter.drawRoundedRect(rect.adjusted(2, 1, -2, -1), 6, 6)
        self._paint_dot(painter, rect, index.data(TEAM_CODE_STATE_ROLE))
        x = rect.left() + 13 + STATE_DOT_SIZE
        for position, class_name in enumerate(index.data(TEAM_ORDER_ROLE) or ()):
            size = TEAM_MATE_HEAD_SIZE if position else TEAM_MAIN_HEAD_SIZE
            painter.drawPixmap(QPointF(x, rect.top() + (rect.height() - size) / 2),
                               team_head_pixmap(class_name, size, widget=opt.widget))
            x += size + TEAM_HEAD_GAP
        self._paint_names(painter, opt, x + 6, text_color, index.data(TEAM_NAMES_ROLE) or (),
                          recommended=bool(index.data(TEAM_RECOMMENDED_ROLE)))
        painter.restore()

    @staticmethod
    def _paint_dot(painter, rect, state):
        if state is None:
            return
        ratio = painter.device().devicePixelRatioF()
        radius = STATE_DOT_CORE_SIZE / 2
        x = round((rect.left() + 7 + STATE_DOT_SIZE / 2 - radius) * ratio) / ratio + radius
        y = round((rect.top() + rect.height() / 2 - radius) * ratio) / ratio + radius
        color = team_state_color(state)
        halo = QColor(color)
        halo.setAlpha(STATE_DOT_HALO_ALPHA)
        painter.setPen(Qt.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(QPointF(x, y), STATE_DOT_SIZE / 2, STATE_DOT_SIZE / 2)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(x, y), radius, radius)

    @staticmethod
    def _paint_names(painter, opt, x, color, names, recommended=False):
        main_font = QFont(opt.font)
        main_font.setBold(True)
        mate_font = QFont(opt.font)
        if mate_font.pixelSize() > 0:
            mate_font.setPixelSize(max(10, mate_font.pixelSize() - 1))
        else:
            mate_font.setPointSizeF(max(7.0, mate_font.pointSizeF() - 0.75))
        mate_color = QColor(color)
        mate_color.setAlpha(160)
        main_text = names[0] if names else ""
        if recommended:
            main_text = format_recommended_label(main_text)
        lines = [(main_text, main_font, color), (" · ".join(names[1:]), mate_font, mate_color)]
        heights = [QFontMetrics(font).height() for _text, font, _color in lines]
        width = opt.rect.right() - x - 4
        y = opt.rect.top() + (opt.rect.height() - sum(heights)) // 2
        for (text, font, line_color), height in zip(lines, heights):
            painter.setFont(font)
            painter.setPen(line_color)
            painter.drawText(QRect(x, y, width, height), Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine,
                             QFontMetrics(font).elidedText(text, Qt.ElideRight, width))
            y += height


def team_dot_state(team, state):
    """圆点按实际在跑的代码画: 导入的、或者直接写在队伍目录里和内置不一样的, 都算自定义(蓝);
    只有真在跑内置代码才红。state 仍是 team_code_state 的结果, 切换按钮照旧只认它。

    内置模式下的内置代码副本比现在的内置代码旧了也跑现在的内置代码, 照样红; 副本被手改过、跑的是改过的代码才蓝。"""
    if state == TEAM_CODE_MODE_IMPORT:
        return state
    if state == TEAM_CODE_MODE_BUILTIN:
        return TEAM_DOT_EDITED if team_runs_custom_code(team) else state
    return TEAM_DOT_CUSTOM if team_runs_custom_code(team) else TEAM_CODE_MODE_BUILTIN


def team_state_tooltip(state):
    if state == TEAM_DOT_CUSTOM:
        return "自定义代码生效中（直接写在队伍目录里，没有导入副本）"
    if state == TEAM_DOT_EDITED:
        return "内置模式下改过的代码生效中"
    if state == TEAM_CODE_MODE_IMPORT:
        return translate_ui("Imported code is in effect")
    if state == TEAM_CODE_MODE_BUILTIN:
        return translate_ui("Built in code is in effect")
    return translate_ui("Never imported code, skipped by Switch All")


def translate_ui(message):
    from Mon import og
    locale_str = ""
    if og.app:
        # Check current language/locale
        if hasattr(og.app, "locale") and og.app.locale:
            locale_str = og.app.locale.name() if hasattr(og.app.locale, "name") else str(og.app.locale)
        elif hasattr(og.app, "config") and og.app.config:
            locale_str = str(og.app.config.get("locale", "") or og.app.config.get("language", ""))

        translated = og.app.tr(message)
        if translated and translated != message:
            return translated

    # Fallback dictionaries for all officially supported locales in this app:
    # zh_CN (Simplified Chinese), zh_TW (Traditional Chinese), ja_JP (Japanese), ko_KR (Korean), es_ES (Spanish)
    _locale_fallbacks = {
        "zh_CN": {
            "Search by team, character, author or description...": "搜索队伍、角色、作者或描述...",
            "All Characters": "全部角色",
            "Character:": "角色:",
            "{count} configurations": "{count} 个配置",
            "No shared code matches the search criteria.": "未找到符合搜索条件的配置。",
            "The workshop bundle is unavailable.": "工坊数据不可用，请使用「导入队伍」导入本地 ZIP 文件。",
            "The workshop bundle is invalid.": "工坊数据格式无效。",
            "The workshop archive is missing from this build.": "此配置的内置压缩包缺失，请使用「导入队伍」导入本地 ZIP 文件。",
            "Team Workshop": "队伍创意工坊",
            "{team_name} - Team Workshop": "{team_name} - 队伍工坊",
            "Configuration Details": "配置详情",
            "Team": "队伍",
            "Description": "描述",
            "Author": "作者",
            "Version": "版本",
            "Modified": "修改时间",
            "Action": "操作",
            "Scene": "场景",
            "Difficulty": "难度",
            "Refresh": "刷新",
            "Fetch the newest shared codes from the upstream workshop": "从上游工坊拉取最新的共享配置",
            "Workshop updated: {count} configurations.": "工坊已更新：{count} 个配置。",
            "Workshop refresh failed: {error}": "工坊刷新失败：{error}",
            "Import": "导入",
            "Delete": "删除",
            "Delete Saved Variants": "删除存档",
            "Check the variants to delete (the active one is not listed; deletion is permanent):":
                "勾选要删掉的存档（生效中的那份不在这里，删了不能恢复）：",
            "Delete Checked": "删除勾选的",
            "Saved code variants for this team; pick one to switch instantly":
                "这支队伍存着的几份代码，选一份立刻换过去；现在这份会自动存起来",
            "Delete unused saved variants of this team": "删除这支队伍未生效的存档",
            "Fetch Team Codes": "拉取同队配置",
            "Saved": "存档",
            "Pull this team's builds from the offline workshop into saved variants":
                "从离线工坊把这支队伍的配置拉取为存档",
            "Archive is for a different team": "压缩包不是这支队伍的",
            "No workshop codes for this team.": "离线工坊里还没有这支队伍的配置。",
            "Saved variants": "存档",
            "Workshop has {total} build(s) for this team: {added} saved, {existing} already saved.":
                "工坊里这支队伍有 {total} 份配置：新存了 {added} 份，已有 {existing} 份。",
            "Failed: {names}": "失败：{names}",
            "Pick one from the saved-code dropdown to switch.": "在存档下拉里选一份就能换。",
            "Switched to saved variant {label}; the previous one was kept.": "已换成「{label}」，原来那份已存进存档。",
            "Current team reloaded.": "当前队伍已重新加载。",
            "Team imported as saved variant {variant}.": "已导入为存档「{variant}」。",
            "The previous code was kept in the variants.": "原来的代码已存入存档。",
            "Deleted {count} saved variant(s).": "已删除 {count} 份存档。",
            "Close": "关闭",
            "Switch to Built In Code": "切换为内置代码",
            "Switch to Imported Code": "切换为导入代码",
            "Switch Character Code": "切换角色代码",
            "Switch the whole team to built in code?": "将整个队伍切换为内置代码？",
            "Switch the whole team to imported code?": "将整个队伍切换为导入代码？",
            "Switch": "切换",
            "Switched to {target}.": "已切换为{target}。",
            "Switched to {target} and reloaded for the matching team.": "已切换为{target}，并已为匹配的队伍重新加载。",
            "built in code": "内置代码",
            "imported code": "导入代码",
            "Save and Switch": "保存并切换",
            "Discard and Switch": "不保存并切换",
            "Save the current character code changes before switching?": "切换前是否保存当前角色代码的更改？",
            "Switch All to Built In Code": "切换全部队伍角色为内置代码",
            "Switch All to Imported Code": "切换全部队伍角色为导入代码",
            "Switch All Team Code": "切换所有队伍代码",
            "Switch all teams to built in code?": "将所有队伍切换为内置代码？",
            "Switch all teams to imported code?": "将所有队伍切换为导入代码？",
            "No team has imported code to switch.": "没有已导入代码的队伍可切换。",
            "Switched {count} teams to {target}.": "已将 {count} 个队伍切换为{target}。",
            "Skipped {count} teams that never imported code.": "已跳过 {count} 个未导入代码的队伍。",
            "Failed {count} teams.": "{count} 个队伍切换失败。",
            "Switch every team between imported and built in code": "在所有队伍的导入代码与内置代码之间一键切换",
            "Imported code is in effect": "生效代码：导入代码",
            "Built in code is in effect": "生效代码：内置代码",
            "Never imported code, skipped by Switch All": "未导入过代码，切换全部时会跳过",
            "Reset this character to built in code for this team?": "将此角色在此队伍中重置为内置代码？",
            "The whole team's current code is now its imported code.": "整个队伍的当前代码已成为导入代码。",
            "Replace Imported Code": "替换导入代码",
            "This team runs built in code. Saving makes the whole team's current code its imported code and replaces the imported code of: {names}": "该队伍当前使用内置代码。保存后，整个队伍的当前代码将成为导入代码，并替换以下角色的导入代码：{names}",
            "The current code of {names} is neither the built in nor the imported code of this team and is lost when switching.": "{names} 的当前代码既不是该队伍的内置代码，也不是导入代码，切换后将丢失。",
            "Keep as Imported Code and Switch": "保存为导入代码并切换",
            "Skipped {count} teams whose current code is not kept as imported code, switch them one by one.": "已跳过 {count} 个当前代码未保存为导入代码的队伍，请逐个切换。",
            "Partially Completed": "部分完成",
            "Create Team": "新建队伍",
            "Select 3 different characters": "选择 3 个不同的角色",
            "Cancel": "取消",
            "Export Team": "导出队伍",
            "Name": "名称",
            "Missing Information": "信息不完整",
            "All fields are required.": "请填写所有字段。",
            "Import Team": "导入队伍",
            "Importing will override the local code for this team.":
                "导入会覆盖这支队伍的本地代码。",
            "Confirm Import": "确认导入",
            "Team Info": "队伍信息",
            "The archive is for a different team.": "压缩包不是这支队伍的。",
            "Error": "错误",
            "Success": "成功",
            "No current team detected.": "未检测到当前队伍。",
            "Save changes before exporting.": "导出前请先保存更改。",
            "Choose Export Folder": "选择导出文件夹",
            "Zip files (*.zip)": "ZIP 文件 (*.zip)",
            "Team exported to {path}": "队伍已导出到 {path}",
            "Workshop Error": "工坊错误",
            "Team created.": "队伍已创建。",
            "Permanently delete the team {team}?": "确定永久删除队伍「{team}」？",
            "Team deleted.": "队伍已删除。",
            "Saved and reloaded": "已保存并重新加载",
            "Team character code saved.": "队伍角色代码已保存。",
            "Team character code saved and reloaded for the matching team.":
                "队伍角色代码已保存，并为匹配的队伍重新加载。",
            "Unsaved changes": "有未保存的更改",
            "Unsaved Changes": "未保存的更改",
            "Discard unsaved character code changes?": "放弃未保存的角色代码更改？",
            "Save": "保存",
            "Export": "导出",
            "Export Selected": "导出所选",
            "Export Current": "导出当前",
            "Upload Team": "上传队伍",
            "Workshop": "创意工坊",
            "Ask AI": "询问 AI",
            "Create or import a team to edit character code.": "先新建或导入队伍，才能编辑角色代码。",
            "Reset to Built In": "重置为内置",
            "Teams": "队伍",
            "Ask AI template copied. Paste it into an AI chatbot.": "已复制询问 AI 模板，粘贴到 AI 聊天工具即可。",
            "Copied": "已复制",
            "Character Code": "角色代码",
            "I want to implement:": "我想实现：",
            "Keep the class name as {class_name}. Preserve imports that are still needed.":
                "保留类名 {class_name}，并保留仍需要的导入。",
            "Please modify the full {class_name} character automation code above.":
                "请修改上面完整的 {class_name} 角色自动化代码。",
            "Return only the complete modified Python code for the whole file, not a patch and not an explanation.":
                "只返回整个文件修改后的完整 Python 代码，不要补丁，也不要解释。",
            "Use this BaseChar reference while reasoning about helper methods, task APIs, state, switching, cooldowns, and combat flow:":
                "推理辅助方法、任务接口、状态、切换、冷却与战斗流程时，请参考这份 BaseChar：",
        },
        "zh_TW": {
            "Search by team, character, author or description...": "搜尋隊伍、角色、作者或說明...",
            "All Characters": "全部角色",
            "Character:": "角色:",
            "{count} configurations": "{count} 個設定",
            "No shared code matches the search criteria.": "未找到符合搜尋條件的設定。",
            "The workshop bundle is unavailable.": "工坊資料無法使用，請使用「匯入隊伍」匯入本機 ZIP 檔案。",
            "The workshop bundle is invalid.": "工坊資料格式無效。",
            "The workshop archive is missing from this build.": "此設定的內建壓縮檔缺失，請使用「匯入隊伍」匯入本機 ZIP 檔案。",
            "Team Workshop": "隊伍工作坊",
            "{team_name} - Team Workshop": "{team_name} - 隊伍工作坊",
            "Configuration Details": "設定詳情",
            "Team": "隊伍",
            "Description": "說明",
            "Author": "作者",
            "Version": "版本",
            "Modified": "修改時間",
            "Action": "操作",
            "Scene": "場景",
            "Difficulty": "難度",
            "Refresh": "重新整理",
            "Fetch the newest shared codes from the upstream workshop": "從上游工坊拉取最新的共享設定",
            "Workshop updated: {count} configurations.": "工坊已更新：{count} 個設定。",
            "Workshop refresh failed: {error}": "工坊重新整理失敗：{error}",
            "Import": "匯入",
            "Close": "關閉",
            "Switch to Built In Code": "切換為內建程式碼",
            "Switch to Imported Code": "切換為匯入程式碼",
            "Switch Character Code": "切換角色程式碼",
            "Switch the whole team to built in code?": "將整個隊伍切換為內建程式碼？",
            "Switch the whole team to imported code?": "將整個隊伍切換為匯入程式碼？",
            "Switch": "切換",
            "Switched to {target}.": "已切換為{target}。",
            "Switched to {target} and reloaded for the matching team.": "已切換為{target}，並已為相符的隊伍重新載入。",
            "built in code": "內建程式碼",
            "imported code": "匯入程式碼",
            "Save and Switch": "儲存並切換",
            "Discard and Switch": "不儲存並切換",
            "Save the current character code changes before switching?": "切換前是否儲存目前角色程式碼的變更？",
            "Switch All to Built In Code": "切換全部隊伍角色為內建程式碼",
            "Switch All to Imported Code": "切換全部隊伍角色為匯入程式碼",
            "Switch All Team Code": "切換所有隊伍程式碼",
            "Switch all teams to built in code?": "將所有隊伍切換為內建程式碼？",
            "Switch all teams to imported code?": "將所有隊伍切換為匯入程式碼？",
            "No team has imported code to switch.": "沒有已匯入程式碼的隊伍可切換。",
            "Switched {count} teams to {target}.": "已將 {count} 個隊伍切換為{target}。",
            "Skipped {count} teams that never imported code.": "已跳過 {count} 個未匯入程式碼的隊伍。",
            "Failed {count} teams.": "{count} 個隊伍切換失敗。",
            "Switch every team between imported and built in code": "在所有隊伍的匯入程式碼與內建程式碼之間一鍵切換",
            "Imported code is in effect": "生效程式碼：匯入程式碼",
            "Built in code is in effect": "生效程式碼：內建程式碼",
            "Never imported code, skipped by Switch All": "未匯入過程式碼，切換全部時會跳過",
            "Reset this character to built in code for this team?": "將此角色在此隊伍中重設為內建程式碼？",
            "The whole team's current code is now its imported code.": "整個隊伍的目前程式碼已成為匯入程式碼。",
            "Replace Imported Code": "取代匯入程式碼",
            "This team runs built in code. Saving makes the whole team's current code its imported code and replaces the imported code of: {names}": "該隊伍目前使用內建程式碼。儲存後，整個隊伍的目前程式碼將成為匯入程式碼，並取代以下角色的匯入程式碼：{names}",
            "The current code of {names} is neither the built in nor the imported code of this team and is lost when switching.": "{names} 的目前程式碼既不是該隊伍的內建程式碼，也不是匯入程式碼，切換後將遺失。",
            "Keep as Imported Code and Switch": "儲存為匯入程式碼並切換",
            "Skipped {count} teams whose current code is not kept as imported code, switch them one by one.": "已跳過 {count} 個目前程式碼未儲存為匯入程式碼的隊伍，請逐一切換。",
            "Partially Completed": "部分完成",
        },
        "ja_JP": {
            "Search by team, character, author or description...": "チーム、キャラクター、作者、説明を検索...",
            "All Characters": "すべてのキャラクター",
            "Character:": "キャラクター:",
            "{count} configurations": "{count} 件の構成",
            "No shared code matches the search criteria.": "検索条件に一致する共有コードが見つかりません。",
            "The workshop bundle is unavailable.": "工坊データを読み込めません。ローカルのチーム ZIP をインポートしてください。",
            "The workshop bundle is invalid.": "工坊データの形式が無効です。",
            "The workshop archive is missing from this build.": "この構成の同梱 ZIP が見つかりません。ローカルのチーム ZIP をインポートしてください。",
            "Team Workshop": "チームワークショップ",
            "{team_name} - Team Workshop": "{team_name} - チームワークショップ",
            "Configuration Details": "構成の詳細",
            "Team": "チーム",
            "Description": "説明",
            "Author": "作者",
            "Version": "バージョン",
            "Modified": "更新日時",
            "Action": "操作",
            "Scene": "シナリオ",
            "Difficulty": "難易度",
            "Refresh": "更新",
            "Fetch the newest shared codes from the upstream workshop": "上流ワークショップから最新の共有コードを取得",
            "Workshop updated: {count} configurations.": "ワークショップを更新しました：{count} 件。",
            "Workshop refresh failed: {error}": "ワークショップの更新に失敗：{error}",
            "Import": "インポート",
            "Close": "閉じる",
            "Switch to Built In Code": "組み込みコードに切り替え",
            "Switch to Imported Code": "インポートしたコードに切り替え",
            "Switch Character Code": "キャラクターコードの切り替え",
            "Switch the whole team to built in code?": "チーム全体を組み込みコードに切り替えますか？",
            "Switch the whole team to imported code?": "チーム全体をインポートしたコードに切り替えますか？",
            "Switch": "切り替え",
            "Switched to {target}.": "{target}に切り替えました。",
            "Switched to {target} and reloaded for the matching team.": "{target}に切り替え、該当チーム向けに再読み込みしました。",
            "built in code": "組み込みコード",
            "imported code": "インポートしたコード",
            "Save and Switch": "保存して切り替え",
            "Discard and Switch": "保存せずに切り替え",
            "Save the current character code changes before switching?": "切り替える前に現在のキャラクターコードの変更を保存しますか？",
            "Switch All to Built In Code": "すべてを組み込みコードに切り替え",
            "Switch All to Imported Code": "すべてをインポートしたコードに切り替え",
            "Switch All Team Code": "すべてのチームのコードを切り替え",
            "Switch all teams to built in code?": "すべてのチームを組み込みコードに切り替えますか？",
            "Switch all teams to imported code?": "すべてのチームをインポートしたコードに切り替えますか？",
            "No team has imported code to switch.": "インポートしたコードを持つチームがありません。",
            "Switched {count} teams to {target}.": "{count} 個のチームを{target}に切り替えました。",
            "Skipped {count} teams that never imported code.": "コードをインポートしていない {count} 個のチームをスキップしました。",
            "Failed {count} teams.": "{count} 個のチームの切り替えに失敗しました。",
            "Switch every team between imported and built in code": "すべてのチームのインポートコードと組み込みコードを一括で切り替えます",
            "Imported code is in effect": "有効なコード：インポートしたコード",
            "Built in code is in effect": "有効なコード：組み込みコード",
            "Never imported code, skipped by Switch All": "コードをインポートしていないため、一括切り替えではスキップされます",
            "Reset this character to built in code for this team?": "このキャラクターをこのチームの内蔵コードにリセットしますか？",
            "The whole team's current code is now its imported code.": "チーム全体の現在のコードがインポートしたコードになりました。",
            "Replace Imported Code": "インポートしたコードを置き換え",
            "This team runs built in code. Saving makes the whole team's current code its imported code and replaces the imported code of: {names}": "このチームは組み込みコードで動作しています。保存すると、チーム全体の現在のコードがインポートしたコードになり、次のキャラクターのインポートしたコードが置き換えられます：{names}",
            "The current code of {names} is neither the built in nor the imported code of this team and is lost when switching.": "{names} の現在のコードは、このチームの組み込みコードでもインポートしたコードでもないため、切り替えると失われます。",
            "Keep as Imported Code and Switch": "インポートしたコードとして保存して切り替え",
            "Skipped {count} teams whose current code is not kept as imported code, switch them one by one.": "現在のコードがインポートしたコードとして保存されていない {count} 個のチームをスキップしました。個別に切り替えてください。",
            "Partially Completed": "一部完了",
        },
        "ko_KR": {
            "Search by team, character, author or description...": "파티, 캐릭터, 제작자 또는 설명 검색...",
            "All Characters": "모든 캐릭터",
            "Character:": "캐릭터:",
            "{count} configurations": "{count}개 구성",
            "No shared code matches the search criteria.": "검색 조건과 일치하는 공유 코드가 없습니다.",
            "The workshop bundle is unavailable.": "워크숍 데이터를 불러올 수 없습니다. 로컬 팀 ZIP을 가져오세요.",
            "The workshop bundle is invalid.": "워크숍 데이터 형식이 잘못되었습니다.",
            "The workshop archive is missing from this build.": "이 구성의 번들 ZIP을 찾을 수 없습니다. 로컬 팀 ZIP을 가져오세요.",
            "Team Workshop": "파티 창작마당",
            "{team_name} - Team Workshop": "{team_name} - 파티 창작마당",
            "Configuration Details": "구성 상세 정보",
            "Team": "파티",
            "Description": "설명",
            "Author": "제작자",
            "Version": "버전",
            "Modified": "수정일",
            "Action": "동작",
            "Scene": "장면",
            "Difficulty": "난이도",
            "Refresh": "새로고침",
            "Fetch the newest shared codes from the upstream workshop": "상위 워크숍에서 최신 공유 코드 가져오기",
            "Workshop updated: {count} configurations.": "워크숍 업데이트됨: {count}개 구성.",
            "Workshop refresh failed: {error}": "워크숍 새로고침 실패: {error}",
            "Import": "가져오기",
            "Close": "닫기",
            "Switch to Built In Code": "내장 코드로 전환",
            "Switch to Imported Code": "가져온 코드로 전환",
            "Switch Character Code": "캐릭터 코드 전환",
            "Switch the whole team to built in code?": "파티 전체를 내장 코드로 전환하시겠습니까?",
            "Switch the whole team to imported code?": "파티 전체를 가져온 코드로 전환하시겠습니까?",
            "Switch": "전환",
            "Switched to {target}.": "{target}(으)로 전환했습니다.",
            "Switched to {target} and reloaded for the matching team.": "{target}(으)로 전환하고 해당 파티에 다시 불러왔습니다.",
            "built in code": "내장 코드",
            "imported code": "가져온 코드",
            "Save and Switch": "저장 후 전환",
            "Discard and Switch": "저장하지 않고 전환",
            "Save the current character code changes before switching?": "전환하기 전에 현재 캐릭터 코드 변경 사항을 저장하시겠습니까?",
            "Switch All to Built In Code": "모두 내장 코드로 전환",
            "Switch All to Imported Code": "모두 가져온 코드로 전환",
            "Switch All Team Code": "모든 팀 코드 전환",
            "Switch all teams to built in code?": "모든 팀을 내장 코드로 전환하시겠습니까?",
            "Switch all teams to imported code?": "모든 팀을 가져온 코드로 전환하시겠습니까?",
            "No team has imported code to switch.": "가져온 코드가 있는 팀이 없습니다.",
            "Switched {count} teams to {target}.": "{count}개 팀을 {target}(으)로 전환했습니다.",
            "Skipped {count} teams that never imported code.": "코드를 가져오지 않은 {count}개 팀을 건너뛰었습니다.",
            "Failed {count} teams.": "{count}개 팀 전환에 실패했습니다.",
            "Switch every team between imported and built in code": "모든 팀의 가져온 코드와 내장 코드를 한 번에 전환합니다",
            "Imported code is in effect": "적용 중인 코드: 가져온 코드",
            "Built in code is in effect": "적용 중인 코드: 내장 코드",
            "Never imported code, skipped by Switch All": "코드를 가져온 적이 없어 전체 전환에서 건너뜁니다",
            "Reset this character to built in code for this team?": "이 캐릭터를 이 파티의 내장 코드로 초기화할까요?",
            "The whole team's current code is now its imported code.": "팀 전체의 현재 코드가 가져온 코드가 되었습니다.",
            "Replace Imported Code": "가져온 코드 교체",
            "This team runs built in code. Saving makes the whole team's current code its imported code and replaces the imported code of: {names}": "이 팀은 내장 코드를 사용 중입니다. 저장하면 팀 전체의 현재 코드가 가져온 코드가 되며, 다음 캐릭터의 가져온 코드를 교체합니다: {names}",
            "The current code of {names} is neither the built in nor the imported code of this team and is lost when switching.": "{names}의 현재 코드는 이 팀의 내장 코드도 가져온 코드도 아니므로 전환하면 사라집니다.",
            "Keep as Imported Code and Switch": "가져온 코드로 저장 후 전환",
            "Skipped {count} teams whose current code is not kept as imported code, switch them one by one.": "현재 코드가 가져온 코드로 저장되지 않은 {count}개 팀을 건너뛰었습니다. 하나씩 전환하세요.",
            "Partially Completed": "일부 완료",
        },
        "es_ES": {
            "Search by team, character, author or description...": "Buscar por equipo, personaje, autor o descripción...",
            "All Characters": "Todos los personajes",
            "Character:": "Personaje:",
            "{count} configurations": "{count} configuraciones",
            "No shared code matches the search criteria.": "No se encontraron códigos compartidos que coincidan.",
            "The workshop bundle is unavailable.": "Los datos del taller no están disponibles. Importa un ZIP de equipo local.",
            "The workshop bundle is invalid.": "Los datos del taller no son válidos.",
            "The workshop archive is missing from this build.": "Falta el ZIP incluido para esta configuración. Importa un ZIP de equipo local.",
            "Team Workshop": "Taller de equipos",
            "{team_name} - Team Workshop": "{team_name} - Taller de equipos",
            "Configuration Details": "Detalles de configuración",
            "Team": "Equipo",
            "Description": "Descripción",
            "Author": "Autor",
            "Version": "Versión",
            "Modified": "Modificado",
            "Action": "Acción",
            "Scene": "Escenario",
            "Difficulty": "Dificultad",
            "Refresh": "Actualizar",
            "Fetch the newest shared codes from the upstream workshop": "Obtener los códigos compartidos más recientes del taller superior",
            "Workshop updated: {count} configurations.": "Taller actualizado: {count} configuraciones.",
            "Workshop refresh failed: {error}": "Error al actualizar el taller: {error}",
            "Import": "Importar",
            "Close": "Cerrar",
            "Switch to Built In Code": "Cambiar a código integrado",
            "Switch to Imported Code": "Cambiar a código importado",
            "Switch Character Code": "Cambiar código del personaje",
            "Switch the whole team to built in code?": "¿Cambiar todo el equipo al código integrado?",
            "Switch the whole team to imported code?": "¿Cambiar todo el equipo al código importado?",
            "Switch": "Cambiar",
            "Switched to {target}.": "Cambiado a {target}.",
            "Switched to {target} and reloaded for the matching team.": "Cambiado a {target} y recargado para el equipo correspondiente.",
            "built in code": "código integrado",
            "imported code": "código importado",
            "Save and Switch": "Guardar y cambiar",
            "Discard and Switch": "Descartar y cambiar",
            "Save the current character code changes before switching?": "¿Guardar los cambios del código del personaje actual antes de cambiar?",
            "Switch All to Built In Code": "Cambiar todo a código integrado",
            "Switch All to Imported Code": "Cambiar todo a código importado",
            "Switch All Team Code": "Cambiar el código de todos los equipos",
            "Switch all teams to built in code?": "¿Cambiar todos los equipos a código integrado?",
            "Switch all teams to imported code?": "¿Cambiar todos los equipos a código importado?",
            "No team has imported code to switch.": "No hay equipos con código importado para cambiar.",
            "Switched {count} teams to {target}.": "Se cambiaron {count} equipos a {target}.",
            "Skipped {count} teams that never imported code.": "Se omitieron {count} equipos que nunca importaron código.",
            "Failed {count} teams.": "{count} equipos no se pudieron cambiar.",
            "Switch every team between imported and built in code": "Cambia todos los equipos entre código importado y código integrado",
            "Imported code is in effect": "Código en vigor: importado",
            "Built in code is in effect": "Código en vigor: integrado",
            "Never imported code, skipped by Switch All": "Nunca importó código; el cambio global lo omitirá",
            "Reset this character to built in code for this team?": "¿Restablecer este personaje al código integrado en este equipo?",
            "The whole team's current code is now its imported code.": "El código actual de todo el equipo es ahora su código importado.",
            "Replace Imported Code": "Reemplazar código importado",
            "This team runs built in code. Saving makes the whole team's current code its imported code and replaces the imported code of: {names}": "Este equipo usa el código integrado. Al guardar, el código actual de todo el equipo pasa a ser su código importado y reemplaza el código importado de: {names}",
            "The current code of {names} is neither the built in nor the imported code of this team and is lost when switching.": "El código actual de {names} no es ni el código integrado ni el importado de este equipo y se perderá al cambiar.",
            "Keep as Imported Code and Switch": "Guardar como código importado y cambiar",
            "Skipped {count} teams whose current code is not kept as imported code, switch them one by one.": "Se omitieron {count} equipos cuyo código actual no está guardado como código importado; cámbialos uno por uno.",
            "Partially Completed": "Completado parcialmente",
        },
    }

    # Prefer exact locale match before falling back to 2-letter language prefix
    # so zh_TW does not get shadowed by zh_CN.
    from src.gui.team_details_i18n import TEAM_DETAILS_TRANSLATIONS
    for table in (_locale_fallbacks, TEAM_DETAILS_TRANSLATIONS):
        if locale_str in table and message in table[locale_str]:
            return table[locale_str][message]
    for table in (_locale_fallbacks, TEAM_DETAILS_TRANSLATIONS):
        for loc_key, d in table.items():
            if locale_str and loc_key.startswith(locale_str[:2]) and message in d:
                return d[message]

    # Default to English (source text)
    return message


def team_head_uri(class_name):
    """富文本(悬停卡片)里用的头像地址; 没有图返回 None。"""
    path = (Path("assets") / "char_heads" / f"{class_name}.png").resolve()
    return QUrl.fromLocalFile(str(path)).toString() if path.is_file() else None


def details_member_name(member):
    """界面语言里的名字, 漂泊者写形态(暗主 / Havoc Rover)。"""
    from src.char.TeamDetails import ROVER_FORMS, ROVER_FORM_TEXT
    if member.get("char") == "Rover" and member.get("form") in ROVER_FORMS:
        return translate_ui(ROVER_FORM_TEXT[member["form"]])
    return translate_ui(get_english_char_name(member.get("char")))


def details_card_text(details, notes_limit=None):
    from src.char.TeamDetails import card_html
    return card_html(details, translate_ui, details_member_name, team_head_uri, notes_limit=notes_limit)


def self_named(name, team):
    """包名不是默认队伍名(英文名逗号/下划线拼接)时返回原名, 否则返回空字符串。"""
    text = str(name or "").strip()
    if not text:
        return ""
    english = sorted((get_english_char_name(c) for c in team), key=str.casefold)
    defaults = {", ".join(english).casefold(), "_".join(english).casefold()}
    return "" if text.casefold() in defaults else text


def confirmation_dialog(title, content, parent):
    return Dialog(parent, title, content)


def run_dialog(dialog):
    """开着弹窗等它关, 返回点没点确定, 关了就销毁: kit 的 Dialog 关掉只是藏起来, 还挂在主窗口上。"""
    try:
        return dialog.exec()
    finally:
        dialog.deleteLater()


def show_info_bar(parent, message, title=None, error=False):
    show_toast(parent, message, title=title, tone="danger" if error else "success")


class TranslatedDialog(Dialog):
    def __init__(self, parent, width=440, min_width=None):
        super().__init__(parent, "", width=width, min_width=min_width)

    def tr(self, message):
        return translate_ui(message)

    def set_dialog_title(self, title):
        self.setWindowTitle(title)
        self.title_label.setText(title)

    def add_field(self, label, value):
        label_widget = QLabel(label, self.panel)
        value_widget = QLabel(str(value), self.panel)
        value_widget.setWordWrap(True)
        self.body.addWidget(label_widget)
        self.body.addWidget(value_widget)
        return value_widget


def workshop_team_slug(team):
    names = sorted((
        re.sub(r"[^A-Za-z0-9-]+", "_", get_english_char_name(name)).strip("_")
        for name in normalize_team(team)
    ), key=str.casefold)
    return "_".join(names)


def workshop_team_url(team):
    return WORKSHOP_CODES_DIR / f"{workshop_team_slug(team)}.zip"


def _workshop_archive_for(code):
    """Locate the archive for a workshop entry (bundled snapshot or online cache)."""
    filename = Path(str(code.get("filename") or "")).name
    for directory in (WORKSHOP_CODES_DIR, WORKSHOP_CACHE_DIR):
        candidate = directory / filename
        if filename and candidate.is_file():
            return candidate
    try:
        slug = workshop_team_slug(str(code.get("team") or ""))
    except ValueError:
        return None
    for directory in (WORKSHOP_CODES_DIR, WORKSHOP_CACHE_DIR):
        fallback = directory / f"{slug}.zip"
        if fallback.is_file():
            return fallback
    return None


def _load_workshop_index():
    """Read the workshop snapshot embedded in this build."""
    try:
        payload = json.loads(WORKSHOP_INDEX.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(translate_ui("The workshop bundle is unavailable.")) from error
    if not isinstance(payload, dict) or not isinstance(payload.get("teams"), list):
        raise ValueError(translate_ui("The workshop bundle is invalid."))
    return payload


def fetch_all_workshop_teams():
    """Offline: enumerate the teams embedded in workshop_bundle/."""
    payload = _load_workshop_index()
    all_codes = []
    for team_entry in payload["teams"]:
        if not isinstance(team_entry, dict):
            continue
        team_str = team_entry.get("team", "")
        members = team_entry.get("members", [])
        for code in team_entry.get("codes", []):
            if not isinstance(code, dict):
                continue
            item = dict(code)
            if "team" not in item or not item["team"]:
                item["team"] = team_str
            if "members" not in item or not item["members"]:
                item["members"] = members
            all_codes.append(item)
    return sorted(all_codes, key=lambda code: int(code.get("timestamp") or 0), reverse=True)


def fetch_workshop_codes(team):
    """Offline: list embedded codes for one team."""
    if isinstance(team, str):
        team = [name.strip() for name in team.split(',') if name.strip()]
    try:
        expected_members = sorted((get_english_char_name(name) for name in normalize_team(team)),
                                  key=str.casefold)
    except ValueError:
        return []

    def entry_members(code):
        raw = str(code.get("team") or "")
        names = [name.strip() for name in raw.split(',') if name.strip()]
        try:
            return sorted((get_english_char_name(name) for name in normalize_team(names)), key=str.casefold)
        except ValueError:
            return None

    return [code for code in fetch_all_workshop_teams() if entry_members(code) == expected_members]


def format_workshop_local_time(code, date_only=False):
    modified_at = code.get("modifiedAt")
    try:
        if modified_at:
            value = datetime.fromisoformat(str(modified_at).replace("Z", "+00:00")).astimezone()
        else:
            value = datetime.fromtimestamp(float(code.get("timestamp") or 0)).astimezone()
        return value.strftime("%Y-%m-%d") if date_only else value.strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return ""


class TeamSelectionDialog(TranslatedDialog):
    def __init__(self, characters, defaults, parent=None):
        super().__init__(parent, width=440)
        self.set_dialog_title(self.tr("Create Team"))
        self.body.addWidget(QLabel(self.tr("Select 3 different characters"), self.panel))
        self.combos = []
        for index in range(3):
            combo = ComboBox(parent=self.panel)
            for char_cls in characters:
                combo.addItem(self.tr(get_english_char_name(char_cls)), userData=char_cls.__name__)
            default_name = defaults[index].__name__ if index < len(defaults) else None
            default_index = combo.findData(default_name)
            combo.setCurrentIndex(default_index if default_index >= 0 else index)
            combo.currentIndexChanged.connect(self._update_create_enabled)
            self.combos.append(combo)
            self.body.addWidget(combo)
        self.ok_button.setText(self.tr("Create Team"))
        self.cancel_button.setText(self.tr("Cancel"))
        self._update_create_enabled()

    def _update_create_enabled(self):
        names = [combo.currentData() for combo in self.combos]
        self.ok_button.setEnabled(len(set(names)) == 3)

    def selected_names(self):
        return [combo.currentData() for combo in self.combos]


class ExportTeamDialog(TranslatedDialog):
    def __init__(self, default_name, parent=None):
        super().__init__(parent, width=520)
        self.set_dialog_title(self.tr("Export Team"))
        self.name_edit = QLineEdit(self.panel)
        self.name_edit.setText(default_name)
        self.description_edit = QTextEdit(self.panel)
        self.description_edit.setFixedHeight(90)
        self.author_edit = QLineEdit(self.panel)
        self.version_edit = QLineEdit(self.panel)
        self.version_edit.setText("1.0.0")
        for label, field in (
            (self.tr("Name"), self.name_edit), (self.tr("Description"), self.description_edit),
            (self.tr("Author"), self.author_edit), (self.tr("Version"), self.version_edit),
        ):
            self.body.addWidget(QLabel(label, self.panel))
            self.body.addWidget(field)
        self.ok_button.setText(self.tr("Export"))
        self.cancel_button.setText(self.tr("Cancel"))

    def validate(self):
        values = (self.name_edit.text(), self.description_edit.toPlainText(),
                  self.author_edit.text(), self.version_edit.text())
        if not all(value.strip() for value in values):
            show_info_bar(self.window(), self.tr("All fields are required."),
                          title=self.tr("Missing Information"), error=True)
            return False
        return True

    def values(self):
        return {
            "name": self.name_edit.text().strip(),
            "description": self.description_edit.toPlainText().strip(),
            "author": self.author_edit.text().strip(),
            "version": self.version_edit.text().strip(),
        }


class ImportTeamDialog(TranslatedDialog):
    def __init__(self, manifest, translated_team, parent=None):
        super().__init__(parent, width=560)
        self.set_dialog_title(self.tr("Import Team"))
        self.add_field(self.tr("Name"), manifest["name"])
        # Description: 固定高度的只读滚动区域，避免长说明撑开导入对话框。
        self.body.addWidget(QLabel(self.tr("Description"), self.panel))
        self.description_text = QTextEdit(self.panel)
        self.description_text.setPlainText(str(manifest["description"]))
        self.description_text.setReadOnly(True)
        self.description_text.setLineWrapMode(QTextEdit.WidgetWidth)
        self.description_text.setFixedHeight(220)
        self.description_text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.description_text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.body.addWidget(self.description_text)
        self.add_field(self.tr("Team"), translated_team)
        self.add_field(self.tr("Version"), manifest["version"])
        warning = QLabel(self.tr("Importing will override the local code for this team."), self.panel)
        warning.setWordWrap(True)
        warning.setStyleSheet("color: #d13438;")
        self.body.addWidget(warning)
        self.ok_button.setText(self.tr("Confirm Import"))
        self.cancel_button.setText(self.tr("Cancel"))


class TeamInfoDialog(TranslatedDialog):
    """The team.json an import keeps, so the author's notes stay readable after importing."""

    def __init__(self, manifest, translated_team, parent=None):
        super().__init__(parent, width=560)
        self.set_dialog_title(self.tr("Team Info"))
        self.add_field(self.tr("Name"), manifest.get("name", ""))
        self.add_field(self.tr("Author"), manifest.get("author", ""))
        self.add_field(self.tr("Version"), manifest.get("version", ""))
        self.add_field(self.tr("Team"), translated_team)
        self.body.addWidget(QLabel(self.tr("Description"), self.panel))
        self.description_text = QTextEdit(self.panel)
        self.description_text.setPlainText(str(manifest.get("description", "")))
        self.description_text.setReadOnly(True)
        self.description_text.setLineWrapMode(QTextEdit.WidgetWidth)
        self.description_text.setFixedHeight(260)
        self.description_text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.description_text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.body.addWidget(self.description_text)
        self.ok_button.setText(self.tr("Close"))
        self.set_cancel_visible(False)


class WorkshopDialog(TranslatedDialog):
    import_requested = Signal(object)
    refresh_requested = Signal()

    def __init__(self, codes, team_name=None, parent=None, current_team=None, roster=None):
        super().__init__(parent, width=1100)
        self.all_codes = list(codes)
        self.filtered_codes = list(codes)
        self.current_team = list(current_team) if current_team else []
        self.roster = roster
        self.recommended_id = None
        parent_height = self.parentWidget().height() if self.parentWidget() is not None else 0
        min_height = min(560, max(380, parent_height - 64)) if parent_height > 0 else 560
        self.panel.setMinimumHeight(min_height)
        if team_name:
            title = self.tr("{team_name} - Team Workshop").format(team_name=team_name)
        else:
            title = self.tr("Team Workshop")
        self.set_dialog_title(title)

        filter_layout = QHBoxLayout()
        filter_layout.setSpacing(10)
        self.search_edit = QLineEdit(self.panel)
        self.search_edit.setMinimumWidth(220)
        self.search_edit.setPlaceholderText(
            self.tr("Search by team, character, author or description...")
        )
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._apply_filter)

        self.char_filter_combo = ComboBox(parent=self.panel)
        self.char_filter_combo.setMinimumWidth(160)
        self.char_filter_combo.addItem(self.tr("All Characters"), userData="")

        all_chars = set()
        for code in self.all_codes:
            for member in code.get("members", []):
                if member:
                    all_chars.add(member)

        sorted_chars = sorted(
            all_chars,
            key=lambda c: self.tr(get_english_char_name(c)).casefold(),
        )
        for char_name in sorted_chars:
            display_name = self.tr(get_english_char_name(char_name))
            self.char_filter_combo.addItem(display_name, userData=char_name)
        self.char_filter_combo.currentIndexChanged.connect(self._apply_filter)

        self.count_label = QLabel("", self.panel)
        self.count_label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)

        char_label = QLabel(self.tr("Character:"), self.panel)
        char_label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)

        filter_layout.addWidget(self.search_edit, 1)
        filter_layout.addWidget(char_label)
        filter_layout.addWidget(self.char_filter_combo)
        filter_layout.addWidget(self.count_label)
        self.refresh_button = Button(self.tr("Refresh"), icon="refresh", parent=self.panel)
        self.refresh_button.setToolTip(
            self.tr("Fetch the newest shared codes from the upstream workshop"))
        self.refresh_button.clicked.connect(self.refresh_requested.emit)
        filter_layout.addWidget(self.refresh_button)
        self.body.addLayout(filter_layout)

        self.table = QTableWidget(self.panel)
        self.table.setMinimumHeight(max(300, min_height - 170))
        self.table.setColumnCount(8)
        self.table.setHorizontalHeaderLabels([
            self.tr("Team"), self.tr("Scene"), self.tr("Difficulty"),
            self.tr("Description"), self.tr("Author"),
            self.tr("Version"), self.tr("Modified"), self.tr("Action"),
        ])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.horizontalHeader().setMinimumSectionSize(60)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(7, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 175)
        self.table.setColumnWidth(1, 110)
        self.table.setColumnWidth(2, 80)
        self.table.setColumnWidth(4, 110)
        self.table.setColumnWidth(5, 75)
        self.table.setColumnWidth(6, 105)
        self.table.setColumnWidth(7, 80)
        self.table.setStyleSheet("QTableView::item { padding-left: 5px; padding-right: 5px; }")
        self.table.cellDoubleClicked.connect(self._on_row_double_clicked)

        self.body.addWidget(self.table, 1)

        self.empty_label = QLabel(self.tr("No shared code matches the search criteria."), self.panel)
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.body.addWidget(self.empty_label)
        self.empty_label.hide()

        self.ok_button.setText(self.tr("Close"))
        self.set_cancel_visible(False)
        self._apply_filter()

    def set_codes(self, codes):
        """Replace the displayed entries after an online refresh."""
        self.all_codes = list(codes)
        current_char = self.char_filter_combo.currentData()
        all_chars = set()
        for code in self.all_codes:
            for member in code.get("members", []):
                if member:
                    all_chars.add(member)
        sorted_chars = sorted(
            all_chars, key=lambda c: self.tr(get_english_char_name(c)).casefold())
        self.char_filter_combo.blockSignals(True)
        self.char_filter_combo.clear()
        self.char_filter_combo.addItem(self.tr("All Characters"), userData="")
        for char_name in sorted_chars:
            self.char_filter_combo.addItem(
                self.tr(get_english_char_name(char_name)), userData=char_name)
        index = self.char_filter_combo.findData(current_char)
        self.char_filter_combo.setCurrentIndex(index if index >= 0 else 0)
        self.char_filter_combo.blockSignals(False)
        self._apply_filter()

    def _team_display_text(self, code):
        members = code.get("members")
        if members and isinstance(members, list):
            names = [self.tr(get_english_char_name(m.strip())) for m in members if m.strip()]
            return ", ".join(names)
        raw_team = code.get("team", "")
        if raw_team:
            names = [self.tr(get_english_char_name(m.strip())) for m in raw_team.split(",") if m.strip()]
            return ", ".join(names)
        return ""

    def _apply_filter(self):
        query = self.search_edit.text().strip().lower()
        selected_char = self.char_filter_combo.currentData()

        matched = []
        for code in self.all_codes:
            if selected_char:
                members = [str(m).casefold() for m in code.get("members", [])]
                if selected_char.casefold() not in members:
                    continue

            if query:
                name = str(code.get("name", "")).lower()
                author = str(code.get("author", "")).lower()
                description = str(code.get("description", "")).lower()
                raw_team = str(code.get("team", "")).lower()
                display_team = self._team_display_text(code).lower()
                member_names = " ".join(str(m).lower() for m in code.get("members", []))
                
                search_target = f"{name} {author} {description} {raw_team} {display_team} {member_names}"
                if query not in search_target:
                    continue

            matched.append(code)

        self.filtered_codes = matched
        self.recommended_id = pick_recommended_workshop_entry(
            self.current_team, self.filtered_codes, roster=self.roster
        )
        if self.recommended_id is not None:
            rec_items = [c for c in self.filtered_codes if self._code_rec_id(c) == self.recommended_id]
            other_items = [c for c in self.filtered_codes if self._code_rec_id(c) != self.recommended_id]
            self.filtered_codes = rec_items + other_items
        self._update_table()

    @staticmethod
    def _code_rec_id(code):
        for k in ('filename', 'id', 'value', 'name'):
            val = code.get(k)
            if val:
                return val
        return None

    def _update_table(self):
        codes = self.filtered_codes
        count_text = self.tr("{count} configurations").format(count=len(codes))
        self.count_label.setText(count_text)

        if not codes:
            self.table.setRowCount(0)
            self.table.hide()
            self.empty_label.show()
            return

        self.empty_label.hide()
        self.table.show()
        self.table.setRowCount(len(codes))
        rec_bg = QColor(46, 160, 67, 45) if theme.is_dark() else QColor(46, 160, 67, 36)
        for row, code in enumerate(codes):
            is_recommended = (
                self.recommended_id is not None
                and self._code_rec_id(code) == self.recommended_id
            )
            display_team = self._team_display_text(code)
            if is_recommended:
                display_team = format_recommended_label(display_team)
            raw_desc = str(code.get("description", "") or "")
            # Take only the first non-empty line for a crisp single-line preview in table
            lines = [line.strip() for line in raw_desc.splitlines() if line.strip()]
            desc = lines[0] if lines else ""
            values = (
                display_team,
                WorkshopSource.extract_scene(code),
                WorkshopSource.extract_difficulty(code),
                desc,
                code.get("author", ""),
                code.get("version", ""),
                format_workshop_local_time(code, date_only=True),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                if is_recommended:
                    item.setBackground(rec_bg)
                    if column == 0:
                        font = item.font()
                        font.setBold(True)
                        item.setFont(font)
                if column == 3:
                    # Hovering shows the original full multi-line description without loss
                    item.setToolTip(raw_desc)
                self.table.setItem(row, column, item)

            # Cell widget with container and layout to ensure button is neatly centered
            container = QWidget(self.table)
            container_layout = QHBoxLayout(container)
            container_layout.setContentsMargins(0, 2, 0, 2)
            container_layout.setAlignment(Qt.AlignCenter)
            button = Button(self.tr("Import"), variant="primary", parent=container)
            button.setFixedSize(60, 28)
            button.clicked.connect(lambda _checked=False, item=code: self.import_requested.emit(item))
            container_layout.addWidget(button)
            self.table.setCellWidget(row, 7, container)

    def _on_row_double_clicked(self, row, _col):
        if 0 <= row < len(self.filtered_codes):
            code = self.filtered_codes[row]
            dialog = TranslatedDialog(self.window(), width=560)
            dialog.set_dialog_title(self.tr("Configuration Details"))
            dialog.add_field(self.tr("Team"), self._team_display_text(code))
            dialog.add_field(self.tr("Name"), code.get("name", ""))
            dialog.add_field(self.tr("Author"), code.get("author", ""))
            dialog.add_field(self.tr("Version"), code.get("version", ""))
            dialog.add_field(self.tr("Modified"), format_workshop_local_time(code))
            
            desc_label = QLabel(self.tr("Description"), dialog.panel)
            desc_edit = QTextEdit(dialog.panel)
            desc_edit.setPlainText(code.get("description", ""))
            desc_edit.setReadOnly(True)
            desc_edit.setFixedHeight(180)
            dialog.body.addWidget(desc_label)
            dialog.body.addWidget(desc_edit)

            dialog.ok_button.setText(self.tr("Import"))
            dialog.cancel_button.setText(self.tr("Close"))
            if run_dialog(dialog):
                self.import_requested.emit(code)


class VariantDeleteDialog(TranslatedDialog):
    """挑要删的存档，生效中的那份不在列表里。"""

    def __init__(self, variants, parent=None):
        super().__init__(parent, width=520)
        self.set_dialog_title(self.tr("Delete Saved Variants"))
        self.body.addWidget(QLabel(
            self.tr("Check the variants to delete (the active one is not listed; deletion is permanent):"),
            self.panel))
        self.list_widget = QListWidget(self.panel)
        self.list_widget.setMinimumHeight(220)
        for variant in variants:
            item = QListWidgetItem(variant["label"])
            item.setData(Qt.UserRole, variant["id"])
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked)
            item.setToolTip(str(variant["manifest"].get("description") or ""))
            self.list_widget.addItem(item)
        self.body.addWidget(self.list_widget)
        self.ok_button.setText(self.tr("Delete Checked"))

    def selected_ids(self):
        items = (self.list_widget.item(row) for row in range(self.list_widget.count()))
        return [item.data(Qt.UserRole) for item in items if item.checkState() == Qt.Checked]


class CharacterCodeTab(CustomTab):
    icon = 'code'
    nav_section = 'combat'
    current_team_loaded = Signal(object)
    _workshop_refresh_done = Signal(object, object, str)
    _workshop_download_done = Signal(object, object, str)

    def tr(self, message):
        return translate_ui(message)

    def __init__(self):
        super().__init__()
        self.current_team_loaded.connect(self._on_current_team_loaded)
        self._workshop_refresh_done.connect(self._on_workshop_refresh_done)
        self._workshop_download_done.connect(self._on_workshop_download_done)
        self._workshop_busy = False
        self.characters = self._unique_characters()
        self.char_by_name = {char_cls.__name__: char_cls for char_cls in self.characters}
        self.current_team = None
        self.current_char_cls = None
        self.current_member_index = -1
        self.clean_code = ""
        self.loading_editor = False
        self.suppress_selection_guard = False
        self.current_code_state = TEAM_CODE_STATE_NONE
        self.char_label_by_cls = self._char_labels()
        self.char_feature_index = self._load_char_feature_index()
        self.char_feature_images = {}
        self.char_source_pixmaps = {}
        self.show_char_feature_image = False

        splitter = QSplitter(Qt.Horizontal, self.view)
        splitter.setChildrenCollapsible(False)
        left = QWidget(splitter)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.addWidget(QLabel(self.tr("Teams")))
        acc_row = QHBoxLayout()
        acc_row.setContentsMargins(0, 0, 0, 0)
        acc_row.setSpacing(4)
        self.account_combo = ComboBox(parent=left)
        self.account_combo.setToolTip("按所选账号当前识别到的 3 人配队自动推荐轴")
        self._populate_account_combo()
        self.account_combo.currentIndexChanged.connect(self._on_account_changed)
        acc_row.addWidget(self.account_combo, 1)
        left_layout.addLayout(acc_row)
        self.current_team_label = QLabel("当前配队：未识别", left)
        self.current_team_label.setWordWrap(True)
        self.current_team_label.setStyleSheet("color: gray; font-size: 11px;")
        left_layout.addWidget(self.current_team_label)
        self.team_search_edit = QLineEdit(left)
        self.team_search_edit.setPlaceholderText("搜索角色（中/英文）")
        self.team_search_edit.setClearButtonEnabled(True)
        self.team_search_edit.textChanged.connect(self._apply_team_filter)
        left_layout.addWidget(self.team_search_edit)
        self.team_list = QListWidget(left)
        self.team_list.setMinimumWidth(210)
        self.team_list.setMaximumWidth(300)
        self.team_list.setItemDelegate(TeamListDelegate(self.team_list))
        self.team_list.currentRowChanged.connect(self._team_selected)
        left_layout.addWidget(self.team_list, 1)
        self.switch_all_button = Button(translate_ui("Switch All to Built In Code"))
        self.switch_all_button.setToolTip(
            translate_ui("Switch every team between imported and built in code"))
        self.switch_all_button.clicked.connect(self._switch_all_code_mode)
        left_layout.addWidget(self.switch_all_button)
        # 六个按钮排成 3 行 2 列的等宽格子, 宽度跟着左栏走
        team_buttons = QGridLayout()
        team_buttons.setColumnStretch(0, 1)
        team_buttons.setColumnStretch(1, 1)
        self.create_team_button = Button(self.tr("Create Team"), icon="plus", variant="primary")
        self.create_team_button.clicked.connect(self._create_team)
        self.delete_team_button = Button(self.tr("Delete Team"), icon="trash")
        self.delete_team_button.clicked.connect(self._delete_team)
        self.workshop_button = Button(self.tr("Workshop"), icon="layers")
        self.workshop_button.clicked.connect(self._open_workshop)
        self.import_team_button = Button(self.tr("Import Team"), icon="download")
        self.import_team_button.clicked.connect(self._import_team)
        self.export_team_button = Button(self.tr("Export Selected"), icon="export")
        self.export_team_button.clicked.connect(self._export_team)
        self.upload_team_button = Button(self.tr("Upload Team"), icon="github")
        self.upload_team_button.clicked.connect(self._open_upload_team)
        grid_buttons = (
            self.create_team_button, self.delete_team_button,
            self.workshop_button, self.import_team_button,
            self.export_team_button, self.upload_team_button,
        )
        for index, button in enumerate(grid_buttons):
            # 宽度不看各自字数, 只按格子平分, 六个才一样大
            button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            team_buttons.addWidget(button, 1 + index // 2, index % 2)
        # 左栏至少留出两个最宽按钮的位置, 字不被截 (主题还没套上, 每个多留 12 余量)
        widest = max(button.sizeHint().width() for button in grid_buttons) + 12
        buttons_width = 2 * widest + max(team_buttons.horizontalSpacing(), 6)
        self.team_list.setMinimumWidth(max(210, buttons_width))
        self.team_list.setMaximumWidth(max(300, buttons_width))
        self.switch_all_button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.export_current_button = None
        if (getattr(og, "app", None) and getattr(og.app, "config", {}).get("debug", False)
                and (Path.cwd() / ".git").is_dir()):
            self.export_current_button = Button(self.tr("Export Current"), icon="export")
            self.export_current_button.clicked.connect(self._export_current_team)
            team_buttons.addWidget(self.export_current_button, 0, 0, 1, 2)
        left_layout.addLayout(team_buttons)

        right = QWidget(splitter)
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(8, 0, 0, 0)
        top = QHBoxLayout()
        self.char_image_label = QLabel()
        self.char_image_label.setFixedSize(52, 52)
        self.char_image_label.setAlignment(Qt.AlignCenter)
        self.member_combo = ComboBox(parent=right)
        # 窗口缩到最小时这一行也要放得下: 两个下拉都允许被压窄, 不按内容撑宽
        self.member_combo.setSizeAdjustPolicy(ComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.member_combo.setMinimumContentsLength(4)
        self.member_combo.setMinimumWidth(120)
        self.member_combo.setMaximumWidth(200)
        self.member_combo.currentIndexChanged.connect(self._member_selected)
        self.team_info_button = Button(self.tr("Team Info"), icon="info")
        self.team_info_button.clicked.connect(self._show_team_info)
        self.team_info_button.hide()
        top.addWidget(self.char_image_label)
        top.addWidget(self.member_combo)
        # 顶栏: 选角色 / 选存档(占剩余宽度) / 删存档 / 拉取同队 / 队伍说明 / Ask AI
        self.variant_combo = ComboBox(parent=right)
        self.variant_combo.setSizeAdjustPolicy(ComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.variant_combo.setMinimumContentsLength(4)
        self.variant_combo.setMinimumWidth(110)
        self.variant_combo.setToolTip(
            self.tr("Saved code variants for this team; pick one to switch instantly"))
        self.variant_combo.currentIndexChanged.connect(self._variant_selected)
        self.delete_variant_button = Button(self.tr("Delete"), icon="trash")
        self.delete_variant_button.setToolTip(self.tr("Delete unused saved variants of this team"))
        self.delete_variant_button.clicked.connect(self._delete_variants)
        self.fetch_variant_button = Button(self.tr("Fetch Team Codes"), icon="download")
        self.fetch_variant_button.setToolTip(
            self.tr("Pull this team's builds from the offline workshop into saved variants"))
        self.fetch_variant_button.clicked.connect(self._fetch_team_variants)
        self.ask_ai_button = Button(self.tr("Ask AI"), icon="chat")
        self.ask_ai_button.clicked.connect(self._copy_ask_ai_template)
        top.addWidget(QLabel(self.tr("Saved")))
        top.addWidget(self.variant_combo, 1)
        top.addWidget(self.delete_variant_button)
        top.addWidget(self.fetch_variant_button)
        top.addWidget(self.team_info_button)
        top.addWidget(self.ask_ai_button)
        right_layout.addLayout(top)

        self.editor = CodeEditor(right)
        self.editor.setMinimumHeight(520)
        self.editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        font = self.editor.font()
        font.setFamily("Consolas")
        font.setPointSize(10)
        self.editor.setFont(font)
        self.highlighter = PythonHighlighter(self.editor.document())
        self.editor.textChanged.connect(self._editor_text_changed)
        right_layout.addWidget(self.editor, 1)

        bottom = QHBoxLayout()
        self.status_label = QLabel("")
        # 状态文字再长也不能把保存按钮挤出窗口
        self.status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.reset_button = Button(self.tr("Reset to Built In"), icon="refresh")
        self.reset_button.clicked.connect(self._switch_code_mode)
        self.save_button = Button(self.tr("Save"), icon="check", variant="primary")
        self.save_button.clicked.connect(self._save_current)
        bottom.addWidget(self.status_label, 1)
        bottom.addWidget(self.reset_button)
        bottom.addWidget(self.save_button)
        right_layout.addLayout(bottom)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        self.add_widget(splitter, stretch=1)
        self._set_editor_enabled(False)
        normalize_custom_teams()
        self._refresh_team_list()
        theme.changed.connect(self._refresh_theme)

    def _refresh_theme(self):
        self.team_list.viewport().update()
        self._update_switch_all_button()
        self._update_code_mode_button()

    @property
    def name(self):
        return self.tr("Character Code")

    @property
    def icon(self):
        return icon("code")

    def _unique_characters(self):
        return sorted({info["cls"] for info in char_dict.values()},
                      key=lambda cls: get_english_char_name(cls).casefold())

    def _char_labels(self):
        result = {}
        for label, info in char_dict.items():
            result.setdefault(info["cls"], self._label_name(label))
        return result

    def _populate_account_combo(self):
        self.account_combo.blockSignals(True)
        self.account_combo.clear()
        try:
            accounts = list_endgame_accounts()
        except Exception:
            accounts = [("", "默认（全局）")]
        for key, label in accounts:
            self.account_combo.addItem(label, userData=key)
        self.account_combo.blockSignals(False)

    def _selected_account_key(self):
        if hasattr(self, "account_combo") and self.account_combo.count() > 0:
            return str(self.account_combo.currentData() or "").strip()
        return ""

    def _current_account_team(self):
        try:
            return AccountProfileStore(config_dir()).get_current_team(self._selected_account_key())
        except Exception:
            return []

    def _update_current_team_label(self, current_team):
        if not hasattr(self, "current_team_label"):
            return
        if current_team and len(current_team) == 3:
            names = [self.tr(get_english_char_name(name)) for name in current_team]
            self.current_team_label.setText(f"当前配队：{' / '.join(names)}")
        else:
            self.current_team_label.setText("当前配队：未识别")

    def _on_account_changed(self, _index):
        self._refresh_team_list()

    def _refresh_team_list(self, selected_team=None):
        if not self._guard_unsaved_changes():
            return
        selected_team = normalize_team(selected_team) if selected_team else self.current_team
        teams = list_custom_teams()
        states = {team: team_code_state(team) for team in teams}
        current_team = self._current_account_team()
        self._update_current_team_label(current_team)
        recommended_team = pick_recommended_team_key(current_team, teams)
        if recommended_team is not None and recommended_team in teams:
            teams = [recommended_team] + [t for t in teams if t != recommended_team]
        self.team_list.blockSignals(True)
        self.team_list.clear()
        rows = team_list_rows(teams, lambda name: self.tr(get_english_char_name(name)))
        if recommended_team is not None:
            rows = [r for r in rows if r[0] == recommended_team] + [r for r in rows if r[0] != recommended_team]
        for team, order, names in rows:
            is_recommended = recommended_team is not None and team == recommended_team
            label = ", ".join(names)
            if is_recommended:
                label = format_recommended_label(label)
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, list(team))
            item.setData(TEAM_ORDER_ROLE, order)
            item.setData(TEAM_NAMES_ROLE, names)
            item.setData(TEAM_RECOMMENDED_ROLE, is_recommended)
            self._mark_team_state(item, team_dot_state(team, states[team]))
            self.team_list.addItem(item)
        self._apply_team_filter()
        selected_row = self._team_row(selected_team)
        if selected_row >= 0:
            if selected_team != self.current_team and self.team_list.item(selected_row).isHidden():
                self.team_search_edit.clear()
        elif teams:
            visible = [row for row in range(self.team_list.count()) if not self.team_list.item(row).isHidden()]
            if not visible:
                self.team_search_edit.clear()
            selected_row = visible[0] if visible else 0
        self.team_list.blockSignals(False)
        if selected_row >= 0:
            self.team_list.setCurrentRow(selected_row)
        else:
            self.current_team = None
            self.current_char_cls = None
            self.member_combo.clear()
            self._set_editor_enabled(False)
            self._update_team_info_button()
        self._update_switch_all_button(states)
        self._update_code_mode_button()

    @staticmethod
    def _mark_team_state(item, state):
        """TeamListDelegate paints the dot of the state in front of the team name."""
        item.setData(TEAM_CODE_STATE_ROLE, state)
        item.setToolTip(f"{item.text()}\n{team_state_tooltip(state)}")

    def _team_row(self, team):
        """队伍在列表里的行号, 没有就是 -1。"""
        for row in range(self.team_list.count() if team else 0):
            if normalize_team(self.team_list.item(row).data(Qt.UserRole)) == team:
                return row
        return -1

    def _apply_team_filter(self, *_args):
        """按搜索框藏掉对不上的队, 分隔线按剩下的重画; 正在编辑的队伍不受影响。"""
        query = self.team_search_edit.text() if hasattr(self, "team_search_edit") else ""
        previous_main = None
        for row in range(self.team_list.count()):
            item = self.team_list.item(row)
            order = item.data(TEAM_ORDER_ROLE)
            matched = team_matches_search(query, order, item.data(TEAM_NAMES_ROLE))
            item.setHidden(not matched)
            if matched and order:
                item.setData(TEAM_GROUP_START_ROLE, previous_main not in (None, order[0]))
                previous_main = order[0]
        self.team_list.scheduleDelayedItemsLayout()
        current = self.team_list.currentItem()
        if current is not None and not current.isHidden():
            self.team_list.scrollToItem(current)
        else:
            self.team_list.scrollToTop()

    def _refresh_team_state_marker(self):
        """Patch the marker of the current row after a single team switch."""
        teams = list_custom_teams()
        states = {team: team_code_state(team) for team in teams}
        team = self.current_team
        row = self._team_row(team) if team in states else -1
        if row >= 0:
            self._mark_team_state(self.team_list.item(row), team_dot_state(team, states[team]))
        self._update_switch_all_button(states)

    def _team_selected(self, row):
        if self.suppress_selection_guard:
            return
        if not self._guard_unsaved_changes():
            self.suppress_selection_guard = True
            previous_row = next((index for index in range(self.team_list.count())
                                 if normalize_team(self.team_list.item(index).data(Qt.UserRole))
                                 == self.current_team), -1)
            self.team_list.setCurrentRow(previous_row)
            self.suppress_selection_guard = False
            return
        item = self.team_list.item(row)
        if item is None:
            return
        team = normalize_team(item.data(Qt.UserRole))
        # A list rebuild re-selects the same team, which must not jump back to the first member.
        member_index = max(self.current_member_index, 0) if team == self.current_team else 0
        self.current_team = team
        self.member_combo.blockSignals(True)
        self.member_combo.clear()
        for class_name in self.current_team:
            self.member_combo.addItem(self.tr(get_english_char_name(class_name)), userData=class_name)
        self.member_combo.setCurrentIndex(member_index)
        self.member_combo.blockSignals(False)
        self._set_editor_enabled(True)
        self._member_selected(member_index)
        self._refresh_variants()

    def _refresh_variants(self, team=None):
        """重填存档下拉；第一项永远是生效中的那份。"""
        team = self.current_team if team is None else team
        variants = []
        if team is not None:
            try:
                variants = list_variants(team)
            except Exception as e:
                self.logger.error(f"list team variants failed: {e}")
        self.variant_combo.blockSignals(True)
        self.variant_combo.clear()
        for variant in variants:
            self.variant_combo.addItem(variant["label"], userData=variant["id"])
        self.variant_combo.setCurrentIndex(0 if variants else -1)
        self.variant_combo.blockSignals(False)
        has_team = team is not None
        self.variant_combo.setEnabled(has_team and len(variants) > 1)
        self.delete_variant_button.setEnabled(len(variants) > 1)
        self.fetch_variant_button.setEnabled(has_team)

    def _variant_selected(self, index):
        if index <= 0 or self.current_team is None:
            return
        team = self.current_team
        variant_id = self.variant_combo.itemData(index)
        label = self.variant_combo.itemText(index)
        if not self._guard_unsaved_changes():
            self._refresh_variants()
            return
        try:
            activate_variant(team, variant_id)
        except Exception as e:
            self.logger.error(f"switch team variant failed: {e}")
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)
            self._refresh_variants()
            return
        self._refresh_team_list(team)
        reloaded = self._reload_live_team_code(team)
        message = self.tr("Switched to saved variant {label}; the previous one was kept.").format(label=label)
        if reloaded:
            message += " " + self.tr("Current team reloaded.")
        show_info_bar(self.window(), message, title=self.tr("Success"))

    def _delete_variants(self):
        if self.current_team is None:
            return
        team = self.current_team
        stored = [variant for variant in list_variants(team) if not variant["active"]]
        if not stored:
            return
        dialog = VariantDeleteDialog(stored, self.window())
        if not run_dialog(dialog):
            return
        deleted = 0
        try:
            for variant_id in dialog.selected_ids():
                delete_variant(team, variant_id)
                deleted += 1
        except Exception as e:
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)
        self._refresh_variants()
        if deleted:
            show_info_bar(self.window(), self.tr("Deleted {count} saved variant(s).").format(count=deleted),
                          title=self.tr("Success"))

    def _fetch_team_variants(self):
        """从离线工坊把当前队伍的所有配置存成存档（不覆盖生效代码）。

        复用 fetch_workshop_codes 的同队过滤（按 members 排序比对），
        每个配置从内置 zip 读出 info，校验队伍一致后 add_variant_from_archive 入库。
        """
        if self.current_team is None:
            return
        team = self.current_team
        codes = fetch_workshop_codes(team)
        added, existing, failed = 0, 0, []
        for code in codes:
            name = str(code.get("filename") or code.get("name") or "?")
            try:
                archive = _workshop_archive_for(code)
                if archive is None:
                    raise FileNotFoundError(name)
                info = inspect_team_archive(archive)
                if normalize_team(info["team"]) != tuple(team):
                    raise ValueError(self.tr("Archive is for a different team"))
                _, is_new = add_variant_from_archive(info)
                if is_new:
                    added += 1
                else:
                    existing += 1
            except Exception as e:
                self.logger.warning(f"fetch workshop variant {name} failed: {e}")
                failed.append(name)
        if team == self.current_team:
            self._refresh_variants(team)
        if not codes and not failed:
            show_info_bar(self.window(), self.tr("No workshop codes for this team."), title=self.tr("Saved variants"))
            return
        message = self.tr("Workshop has {total} build(s) for this team: {added} saved, {existing} already saved.").format(
            total=len(codes), added=added, existing=existing)
        if failed:
            message += " " + self.tr("Failed: {names}").format(names=", ".join(failed[:3]))
        else:
            message += " " + self.tr("Pick one from the saved-code dropdown to switch.")
        show_info_bar(self.window(), message, title=self.tr("Saved variants"), error=bool(failed) and not added)

    def _update_team_info_button(self):
        """The author's description belongs to the imported code, so it hides while built in code
        is in effect; a team created here has none. Teams imported before code modes existed
        never got imported copies and still show it."""
        visible = self.current_team is not None and self.current_code_state != TEAM_CODE_MODE_BUILTIN
        if visible:
            visible = bool(str(read_team_manifest(self.current_team).get("description") or "").strip())
        self.team_info_button.setVisible(visible)

    def _show_team_info(self):
        item = self.team_list.currentItem()
        if self.current_team is None or item is None:
            return
        run_dialog(TeamInfoDialog(read_team_manifest(self.current_team), item.text(), self.window()))

    def _member_selected(self, index):
        if index < 0 or self.current_team is None or self.suppress_selection_guard:
            return
        if not self._guard_unsaved_changes():
            self.suppress_selection_guard = True
            self.member_combo.setCurrentIndex(self.current_member_index)
            self.suppress_selection_guard = False
            return
        self.current_char_cls = self.char_by_name.get(self.member_combo.itemData(index))
        self.current_member_index = index
        self._load_editor_code()
        self._update_char_image()
        self._update_code_mode_button()

    def _set_editor_enabled(self, enabled):
        self.editor.setReadOnly(not enabled)
        for widget in (self.member_combo, self.delete_team_button,
                       self.export_team_button, self.ask_ai_button, self.reset_button, self.save_button):
            widget.setEnabled(enabled)
        # Workshop button should always remain enabled to allow browsing & importing any team
        self.workshop_button.setEnabled(True)
        if not enabled:
            self.loading_editor = True
            self.editor.clear()
            self.loading_editor = False
            self.status_label.setText(self.tr("Create or import a team to edit character code."))
            self.reset_button.setText(self.tr("Reset to Built In"))
            self._set_switch_icon(self.reset_button, TEAM_CODE_MODE_BUILTIN)

    def _load_editor_code(self):
        if self.current_team is None or self.current_char_cls is None:
            return
        code = read_team_char_code(self.current_team, self.current_char_cls)
        self.loading_editor = True
        self.editor.setPlainText(code)
        self.clean_code = code
        self.loading_editor = False
        self.status_label.setText("")
        self._highlight_changed_lines()

    def _editor_text_changed(self):
        if self.loading_editor:
            return
        self._highlight_changed_lines()
        self.status_label.setText(self.tr("Unsaved changes") if self._has_unsaved_changes() else "")
        self._update_reset_enabled()

    def _has_unsaved_changes(self):
        return self.current_team is not None and self.editor.toPlainText() != self.clean_code

    def _confirm_discard_changes(self):
        box = confirmation_dialog(self.tr("Unsaved Changes"), self.tr("Discard unsaved character code changes?"), self.window())
        return bool(run_dialog(box))

    def _guard_unsaved_changes(self):
        """Ask before unsaved code gets dropped and return whether to go on.

        Discarding puts the saved code back into the editor right away, so the
        reloads that follow do not ask a second time."""
        if not self._has_unsaved_changes():
            return True
        if not self._confirm_discard_changes():
            return False
        self._load_editor_code()
        return True

    def _create_team(self):
        defaults = self._detected_team()
        if len(defaults) != 3:
            defaults = self.characters[:3]
        dialog = TeamSelectionDialog(self.characters, defaults, self.window())
        if not run_dialog(dialog):
            return
        if not self._guard_unsaved_changes():
            return
        team = normalize_team(dialog.selected_names())
        try:
            create_custom_team(team)
            self._refresh_team_list(team)
            show_info_bar(self.window(), self.tr("Team created."), title=self.tr("Success"))
        except Exception as e:
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)

    def _delete_team(self):
        if self.current_team is None:
            return
        team = self.current_team
        display_team = sorted(team, key=lambda name: get_english_char_name(name).casefold())
        team_name = ", ".join(self.tr(get_english_char_name(name)) for name in display_team)
        box = confirmation_dialog(
            self.tr("Delete Team"),
            self.tr("Permanently delete the team {team}?").format(team=team_name),
            self.window(),
        )
        if not run_dialog(box):
            return
        if not self._guard_unsaved_changes():
            return
        try:
            delete_custom_team(team)
            forget_active(team)
            self._reload_live_team_code(team)
            self.current_team = None
            self.current_char_cls = None
            self._refresh_team_list()
            show_info_bar(self.window(), self.tr("Team deleted."), title=self.tr("Success"))
        except Exception as e:
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)

    def _detected_team(self):
        if self.executor is None:
            return []
        tasks = list(getattr(self.executor, "onetime_tasks", [])) + list(getattr(self.executor, "trigger_tasks", []))
        for task in tasks:
            chars = getattr(task, "chars", None)
            if not chars or len(chars) != 3 or any(char is None for char in chars):
                continue
            classes = []
            for char in chars:
                info = char_dict.get(getattr(char, "char_name", None))
                if info is None:
                    break
                classes.append(info["cls"])
            if len(classes) == 3 and len(set(classes)) == 3:
                return classes
        return []

    def _save_current(self):
        """Save the editor and return whether it was written.

        Saving always makes the whole team's current code its imported code: a
        never imported team gets its first imported code, and a team running
        built in code first confirms replacing the imported code it keeps."""
        if self.current_team is None or self.current_char_cls is None:
            return False
        team = self.current_team
        code = self.editor.toPlainText()
        codes = {self.current_char_cls.__name__: code}
        try:
            state = team_code_state(team)
            if state == TEAM_CODE_MODE_BUILTIN and not self._confirm_replace_import(team, codes):
                return False
            save_team_code_as_import(team, codes)
            reloaded = self._reload_live_team_code(team)
            self.clean_code = code
            self.status_label.setText(self.tr("Saved and reloaded"))
            message = self.tr("Team character code saved.")
            if reloaded:
                message = self.tr("Team character code saved and reloaded for the matching team.")
            if state == TEAM_CODE_STATE_NONE:
                message += " " + translate_ui("The whole team's current code is now its imported code.")
            show_info_bar(self.window(), message, title=self.tr("Success"))
            self.logger.info(f"saved team char code {self.current_char_cls.__name__} as imported code: {team}")
        except Exception as e:
            self.logger.error(f"save team char code failed: {e}")
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)
            return False
        self._update_code_mode_button()
        self._refresh_team_state_marker()
        return True

    def _confirm_replace_import(self, team, codes):
        changed = changed_import_members(team, codes)
        if not changed:
            return True
        names = ", ".join(self.tr(get_english_char_name(name)) for name in changed)
        box = confirmation_dialog(
            translate_ui("Replace Imported Code"),
            translate_ui("This team runs built in code. Saving makes the whole team's current code its imported code "
                         "and replaces the imported code of: {names}").format(names=names),
            self.window(),
        )
        box.ok_button.setText(self.tr("Save"))
        box.cancel_button.setText(translate_ui("Cancel"))
        return bool(run_dialog(box))

    @staticmethod
    def _switch_all_target(states):
        """Return (target, switchable teams). Only teams owning imported code can
        switch, and they decide which way the global button points."""
        switchable = [team for team, state in states.items() if state != TEAM_CODE_STATE_NONE]
        if switchable and all(states[team] == TEAM_CODE_MODE_IMPORT for team in switchable):
            return TEAM_CODE_MODE_BUILTIN, switchable
        return TEAM_CODE_MODE_IMPORT, switchable

    @staticmethod
    def _set_switch_icon(button, target_mode):
        """Color a switch button like the dot of the state it switches to, which
        turns the two buttons into the legend for the team list dots."""
        light, dark = _state_colors(target_mode)
        button.setIcon(icon("refresh", QColor(dark if theme.is_dark() else light)))

    def _update_switch_all_button(self, states=None):
        if states is None:
            states = {team: team_code_state(team) for team in list_custom_teams()}
        target, switchable = self._switch_all_target(states)
        self._set_switch_icon(self.switch_all_button, target)
        self.switch_all_button.setText(
            translate_ui("Switch All to Built In Code") if target == TEAM_CODE_MODE_BUILTIN
            else translate_ui("Switch All to Imported Code"))
        self.switch_all_button.setEnabled(bool(switchable))

    def _update_code_mode_button(self):
        if self.current_team is None or self.current_char_cls is None:
            return
        state = team_code_state(self.current_team)
        self.current_code_state = state
        if state == TEAM_CODE_MODE_IMPORT:
            target = TEAM_CODE_MODE_BUILTIN
            self.reset_button.setText(translate_ui("Switch to Built In Code"))
        elif state == TEAM_CODE_MODE_BUILTIN:
            target = TEAM_CODE_MODE_IMPORT
            self.reset_button.setText(translate_ui("Switch to Imported Code"))
        else:
            target = TEAM_CODE_MODE_BUILTIN
            self.reset_button.setText(translate_ui("Reset to Built In"))
        self._set_switch_icon(self.reset_button, target)
        self._update_reset_enabled()
        self._update_team_info_button()

    def _update_reset_enabled(self):
        """A never imported team has nothing to switch; its button only resets the
        editor, which is pointless while the editor already holds the built in code."""
        if self.current_team is None or self.current_char_cls is None:
            return
        enabled = True
        if self.current_code_state == TEAM_CODE_STATE_NONE:
            enabled = self.editor.toPlainText() != read_builtin_char_code(self.current_char_cls)
        self.reset_button.setEnabled(enabled)

    def _settle_unsaved_changes(self):
        """Let the user save or drop unsaved editor code before a switch rewrites it.
        Returns whether the switch may go on."""
        if not self._has_unsaved_changes():
            return True
        action = self._confirm_switch_changes()
        if action == "save":
            return self._save_current()
        if action == "discard":
            self._load_editor_code()
            return True
        return False

    def _switch_all_code_mode(self):
        if not self._settle_unsaved_changes():
            return
        states = {team: team_code_state(team) for team in list_custom_teams()}
        target, switchable = self._switch_all_target(states)
        if not switchable:
            show_info_bar(self.window(), translate_ui("No team has imported code to switch."),
                          title=self.tr("Team"))
            return
        content = (translate_ui("Switch all teams to built in code?")
                   if target == TEAM_CODE_MODE_BUILTIN
                   else translate_ui("Switch all teams to imported code?"))
        box = confirmation_dialog(translate_ui("Switch All Team Code"), content, self.window())
        box.ok_button.setText(translate_ui("Switch"))
        box.cancel_button.setText(translate_ui("Cancel"))
        if not run_dialog(box):
            return
        try:
            summary = switch_all_teams_code_mode(target)
        except Exception as e:
            self.logger.error(f"switch all teams code mode failed: {e}")
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)
            return
        target_text = translate_ui("built in code") if target == TEAM_CODE_MODE_BUILTIN else translate_ui("imported code")
        for team in summary["switched"]:
            self._reload_live_team_code(team)
        self._refresh_team_list()
        if self.current_team is not None and self.current_char_cls is not None:
            self._load_editor_code()
        self.logger.info(f"switched all teams char code to {target}: {len(summary['switched'])} switched, "
                         f"{len(summary['drifted'])} drifted, {len(summary['failed'])} failed")
        parts = [translate_ui("Switched {count} teams to {target}.").format(
            count=len(summary["switched"]), target=target_text)]
        skipped = len(states) - len(switchable)
        if skipped:
            parts.append(translate_ui("Skipped {count} teams that never imported code.").format(count=skipped))
        if summary["drifted"]:
            parts.append(translate_ui(
                "Skipped {count} teams whose current code is not kept as imported code, switch them one by one."
            ).format(count=len(summary["drifted"])))
        if summary["failed"]:
            parts.append(translate_ui("Failed {count} teams.").format(count=len(summary["failed"])))
            title = translate_ui("Partially Completed") if summary["switched"] else self.tr("Error")
        else:
            title = self.tr("Success")
        show_info_bar(self.window(), " ".join(parts), title=title, error=bool(summary["failed"]))

    def _switch_code_mode(self):
        if self.current_team is None or self.current_char_cls is None:
            return
        team = self.current_team
        state = team_code_state(team)
        if state == TEAM_CODE_STATE_NONE:
            self._reset_to_builtin_code()
            return
        target = TEAM_CODE_MODE_BUILTIN if state == TEAM_CODE_MODE_IMPORT else TEAM_CODE_MODE_IMPORT
        if not self._settle_unsaved_changes():
            return
        # saving from built in code lands the team on imported code already
        if team_code_state(team) == target:
            return
        target_text = translate_ui("built in code") if target == TEAM_CODE_MODE_BUILTIN else translate_ui("imported code")
        drifted = drifted_team_members(team)
        keep_drifted = False
        if drifted:
            names = ", ".join(self.tr(get_english_char_name(name)) for name in drifted)
            action = self._confirm_switch_changes(
                translate_ui("Switch Character Code"),
                translate_ui("The current code of {names} is neither the built in nor the imported code of this team "
                             "and is lost when switching.").format(names=names),
                translate_ui("Keep as Imported Code and Switch"),
            )
            if action == "cancel":
                return
            keep_drifted = action == "save"
        else:
            content = (translate_ui("Switch the whole team to built in code?")
                       if target == TEAM_CODE_MODE_BUILTIN
                       else translate_ui("Switch the whole team to imported code?"))
            box = confirmation_dialog(translate_ui("Switch Character Code"), content, self.window())
            box.ok_button.setText(translate_ui("Switch"))
            box.cancel_button.setText(translate_ui("Cancel"))
            if not run_dialog(box):
                return
        try:
            if keep_drifted:
                # 只把对不上的存成导入代码; 内置模式下别人现在跑的是内置代码, 不能拿它顶掉导入的轴
                keep_drifted_code_as_import(team)
            if team_code_state(team) != target:
                switch_team_code_mode(team, target)
            reloaded = self._reload_live_team_code(team)
            message = translate_ui("Switched to {target}.").format(target=target_text)
            if reloaded:
                message = translate_ui("Switched to {target} and reloaded for the matching team.").format(target=target_text)
            show_info_bar(self.window(), message, title=self.tr("Success"))
            self.logger.info(f"switched team char code to {target}: {team}")
        except Exception as e:
            self.logger.error(f"switch team char code failed: {e}")
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)
        self._load_editor_code()
        self._update_code_mode_button()
        self._refresh_team_state_marker()

    def _confirm_switch_changes(self, title=None, content=None, save_text=None):
        box = confirmation_dialog(
            title or translate_ui("Unsaved Changes"),
            content or translate_ui("Save the current character code changes before switching?"),
            self.window(),
        )
        box.ok_button.setText(save_text or translate_ui("Save and Switch"))
        box.cancel_button.setText(translate_ui("Cancel"))
        discard_button = box.add_button("discard", translate_ui("Discard and Switch"))
        buttons = [box.ok_button, discard_button, box.cancel_button]
        # Size the panel for all three translated action labels.
        text_width = max(box.title_label.sizeHint().width(), box.message_label.sizeHint().width()) + 48
        button_width = max(button.sizeHint().width() for button in buttons) * len(buttons) + 96
        box.set_width(max(text_width, button_width))
        try:
            if box.exec():
                return "save"
            return "discard" if box.choice == "discard" else "cancel"
        finally:
            box.deleteLater()

    def _reset_to_builtin_code(self):
        """Put the built in code of the current character into the editor. Nothing
        is written; saving it afterwards works like saving any other edit."""
        if self.current_char_cls is None:
            return
        box = confirmation_dialog(
            translate_ui("Reset Character Code"),
            translate_ui("Reset this character to built in code for this team?"),
            self.window())
        if not run_dialog(box):
            return
        self.editor.setPlainText(read_builtin_char_code(self.current_char_cls))

    def _export_team(self):
        if self.current_team is None:
            return
        self._export_team_codes(self.current_team)

    def _export_current_team(self):
        if self.executor is None:
            self._on_current_team_loaded(None)
            return
        tasks = list(getattr(self.executor, "onetime_tasks", [])) + list(getattr(self.executor, "trigger_tasks", []))
        task = next((item for item in tasks if callable(getattr(item, "load_chars", None))), None)
        if task is None:
            self._on_current_team_loaded(None)
            return
        self.export_current_button.setEnabled(False)
        try:
            job = self.executor.submit(lambda: self._load_current_team(task), name="detect current team")
            job.future.add_done_callback(self.current_team_loaded.emit)
        except Exception as e:
            self.export_current_button.setEnabled(True)
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)

    @staticmethod
    def _load_current_team(task):
        if task.next_frame() is None or not task.load_chars():
            return None
        chars = getattr(task, "chars", ())
        if len(chars) != 3 or any(char is None for char in chars):
            return None
        classes = [char_dict.get(getattr(char, "char_name", None), {}).get("cls") for char in chars]
        if None in classes or len(set(classes)) != 3:
            return None
        return normalize_team(classes)

    def _on_current_team_loaded(self, future):
        if self.export_current_button is not None:
            self.export_current_button.setEnabled(True)
        try:
            team = future.result() if future is not None else None
        except Exception as e:
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)
            return
        if not team:
            show_info_bar(self.window(), self.tr("No current team detected."), title=self.tr("Error"), error=True)
            return
        self._export_team_codes(team, allow_builtin=True)

    def _export_team_codes(self, team, allow_builtin=False):
        if team == self.current_team and self._has_unsaved_changes():
            show_info_bar(self.window(), self.tr("Save changes before exporting."), title=self.tr("Error"), error=True)
            return
        default_name = "_".join(get_english_char_name(name).replace(" ", "_") for name in team)
        dialog = ExportTeamDialog(default_name, self.window())
        if not run_dialog(dialog):
            return
        destination = QFileDialog.getExistingDirectory(self.window(), self.tr("Choose Export Folder"))
        if not destination:
            return
        try:
            path = export_custom_team(team, destination, **dialog.values(), allow_builtin=allow_builtin)
            show_info_bar(self.window(), self.tr("Team exported to {path}").format(path=path), title=self.tr("Success"))
        except Exception as e:
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)

    def _import_team(self):
        if not self._guard_unsaved_changes():
            return
        archive_path, _filter = QFileDialog.getOpenFileName(
            self.window(), self.tr("Import Team"), "", self.tr("Zip files (*.zip)"))
        if not archive_path:
            return
        self._preview_and_import_archive(archive_path)

    def _open_workshop(self):
        # An import selects the imported team, so ask before anything is downloaded.
        if not self._guard_unsaved_changes():
            return
        codes = self._load_workshop_codes()
        if codes is None:
            return
        current_team = self._current_account_team()
        try:
            roster = load_roster(account=self._selected_account_key())
        except Exception:
            roster = None
        dialog = WorkshopDialog(codes, parent=self.window(), current_team=current_team, roster=roster)
        dialog.import_requested.connect(lambda code: self._import_workshop_code(code, dialog))
        dialog.refresh_requested.connect(lambda *_: self._refresh_workshop(dialog))
        run_dialog(dialog)

    def _load_workshop_codes(self):
        """Merge cached and bundled indexes so refresh/upgrades never shrink the list.

        The cache survives app upgrades, so a stale cache would otherwise hide
        newer bundled codes; conversely an older upstream index would hide the
        richer bundle. Merging keeps the union of both.
        """
        bundled = None
        try:
            bundled = _load_workshop_index()
        except ValueError:
            pass
        cached = WorkshopSource.load_index_cache(WORKSHOP_CACHE_INDEX)
        if cached is not None:
            try:
                merged = WorkshopSource.merge_indexes(cached, bundled) if bundled else cached
                return WorkshopSource.parse_index(merged)
            except ValueError:
                pass
        try:
            return fetch_all_workshop_teams()
        except Exception as e:
            show_info_bar(self.window(), str(e), title=self.tr("Workshop Error"), error=True)
            return None

    def _refresh_workshop(self, dialog):
        if self._workshop_busy:
            return
        self._workshop_busy = True
        app = QApplication.instance()
        if app is not None:
            app.setOverrideCursor(Qt.WaitCursor)

        def worker():
            try:
                codes, payload, _source = WorkshopSource.fetch_latest_codes()
                self._workshop_refresh_done.emit(dialog, (codes, payload), '')
            except Exception as e:
                self._workshop_refresh_done.emit(dialog, None, str(e))

        threading.Thread(target=worker, daemon=True).start()

    def _on_workshop_refresh_done(self, dialog, result, err):
        self._workshop_busy = False
        app = QApplication.instance()
        if app is not None:
            app.restoreOverrideCursor()
        try:
            import shiboken6
            if not shiboken6.isValid(dialog) or not dialog.isVisible():
                return
        except Exception:
            return
        if err or result is None:
            show_info_bar(dialog, self.tr("Workshop refresh failed: {error}").format(error=err),
                          title=self.tr("Workshop Error"), error=True)
            return
        codes, payload = result
        # Merge with the bundled snapshot so an older upstream index can never
        # drop locally available codes; cache the merged result for next launch.
        try:
            bundled = _load_workshop_index()
            payload = WorkshopSource.merge_indexes(payload, bundled)
            codes = WorkshopSource.parse_index(payload)
        except ValueError:
            pass
        try:
            WorkshopSource.save_index_cache(payload, WORKSHOP_CACHE_INDEX)
        except OSError:
            pass
        try:
            from src.endgame.axis_catalog import save_workshop_codes
            save_workshop_codes(codes)
        except OSError:
            pass
        dialog.set_codes(codes)
        show_info_bar(dialog, self.tr("Workshop updated: {count} configurations.").format(
            count=len(codes)), title=self.tr("Success"))

    def _import_workshop_code(self, code, parent):
        archive = _workshop_archive_for(code)
        if archive is None and (code.get("rawUrl") or code.get("downloadUrl")):
            if self._workshop_busy:
                return
            self._workshop_busy = True
            app = QApplication.instance()
            if app is not None:
                app.setOverrideCursor(Qt.WaitCursor)

            def worker():
                try:
                    downloaded = WorkshopSource.download_archive(code, WORKSHOP_CACHE_DIR)
                    self._workshop_download_done.emit(parent, downloaded, '')
                except Exception as e:
                    self._workshop_download_done.emit(parent, None, str(e))

            threading.Thread(target=worker, daemon=True).start()
            return
        self._finish_import_workshop_archive(archive, parent)

    def _on_workshop_download_done(self, parent, archive, err):
        self._workshop_busy = False
        app = QApplication.instance()
        if app is not None:
            app.restoreOverrideCursor()
        try:
            import shiboken6
            if not shiboken6.isValid(parent) or not parent.isVisible():
                return
        except Exception:
            return
        if err:
            show_info_bar(parent, str(err), title=self.tr("Workshop Error"), error=True)
            return
        self._finish_import_workshop_archive(archive, parent)

    def _finish_import_workshop_archive(self, archive, parent):
        if archive is None:
            show_info_bar(parent, translate_ui("The workshop archive is missing from this build."),
                          title=self.tr("Error"), error=True)
            return
        try:
            self._preview_and_import_archive(archive, expected_team=None)
        except Exception as e:
            show_info_bar(parent, str(e), title=self.tr("Workshop Error"), error=True)

    def _preview_and_import_archive(self, archive_path, expected_team=None):
        try:
            info = inspect_team_archive(archive_path)
            if expected_team is not None and normalize_team(info["team"]) != normalize_team(expected_team):
                raise ValueError(self.tr("The archive is for a different team."))
        except Exception as e:
            box = confirmation_dialog(translate_ui("Invalid Team Archive"), str(e), self.window())
            box.ok_button.setText(translate_ui("Close"))
            box.cancel_button.hide()
            run_dialog(box)
            return False
        translated_team = ", ".join(
            self.tr(name.strip()) for name in info["manifest"]["team"].split(",")
        )
        dialog = ImportTeamDialog(info["manifest"], translated_team, self.window())
        if not run_dialog(dialog):
            return False
        if not self._guard_unsaved_changes():
            return False
        try:
            variant_id, stashed = import_archive_as_active(info)
            self._refresh_team_list(info["team"])
            reloaded = self._reload_live_team_code(info["team"])
            self._refresh_variants(normalize_team(info["team"]))
            message = self.tr("Team imported as saved variant {variant}.").format(variant=variant_id)
            if stashed:
                message += " " + self.tr("The previous code was kept in the variants.")
            if reloaded:
                message += " " + self.tr("Current team reloaded.")
            show_info_bar(self.window(), message, title=self.tr("Success"))
            return True
        except Exception as e:
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)
            return False

    def _reload_live_team_code(self, team):
        if self.executor is None:
            return 0
        reloaded = 0
        expected_team = normalize_team(team)
        tasks = list(getattr(self.executor, "onetime_tasks", [])) + list(getattr(self.executor, "trigger_tasks", []))
        for task in tasks:
            chars = getattr(task, "chars", None)
            if not chars or len(chars) != 3 or any(char is None for char in chars):
                continue
            infos = [char_dict.get(char.char_name) for char in chars]
            if any(info is None for info in infos):
                continue
            if normalize_team(info["cls"] for info in infos) != expected_team:
                continue
            old_types = tuple(type(char) for char in chars)
            apply_team_char_classes(task, chars)
            reloaded += sum(old is not type(char) for old, char in zip(old_types, chars))
        return reloaded

    def _highlight_changed_lines(self):
        if self.current_char_cls is None:
            self.editor.setExtraSelections([])
            return
        builtin_lines = read_builtin_char_code(self.current_char_cls).splitlines()
        current_lines = self.editor.toPlainText().splitlines()
        changed_lines = set()
        for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, builtin_lines, current_lines).get_opcodes():
            if tag != "equal":
                changed_lines.update(range(j1, max(j2, j1 + 1)))
        selections = []
        highlight = QColor(255, 230, 130, 80)
        for line in sorted(changed_lines):
            block = self.editor.document().findBlockByNumber(line)
            if block.isValid():
                selection = QTextEdit.ExtraSelection()
                selection.cursor = QTextCursor(block)
                selection.format.setBackground(highlight)
                selection.format.setProperty(QTextFormat.FullWidthSelection, True)
                selections.append(selection)
        self.editor.setExtraSelections(selections)

    def _copy_ask_ai_template(self):
        if self.current_char_cls is None:
            return
        class_name = self.current_char_cls.__name__
        template = f'''```python\n{self.editor.toPlainText()}\n```\n\n{self.tr("I want to implement:")}\n\n{self.tr("Please modify the full {class_name} character automation code above.").format(class_name=class_name)}\n\n{self.tr("Return only the complete modified Python code for the whole file, not a patch and not an explanation.")}\n{self.tr("Keep the class name as {class_name}. Preserve imports that are still needed.").format(class_name=class_name)}\n\n{self.tr("Use this BaseChar reference while reasoning about helper methods, task APIs, state, switching, cooldowns, and combat flow:")}\n{BASE_CHAR_URL}\n'''
        QApplication.clipboard().setText(template)
        show_info_bar(self.window(), self.tr("Ask AI template copied. Paste it into an AI chatbot."), title=self.tr("Copied"))

    def _open_upload_team(self):
        QDesktopServices.openUrl(QUrl(UPLOAD_TEAM_URL))

    def _update_char_image(self):
        self.char_image_label.clear()
        if not self.show_char_feature_image:
            return
        pixmap = self._get_char_feature_image(self.char_label_by_cls.get(self.current_char_cls))
        if pixmap is not None and not pixmap.isNull():
            self.char_image_label.setPixmap(pixmap)

    def _load_char_feature_index(self):
        feature_index = {}
        coco_path = Path("assets") / "coco_annotations.json"
        if not coco_path.exists():
            return feature_index
        try:
            data = json.loads(coco_path.read_text(encoding="utf-8"))
            image_by_id = {image["id"]: image["file_name"] for image in data.get("images", [])}
            category_by_id = {category["id"]: category["name"] for category in data.get("categories", [])}
            for annotation in data.get("annotations", []):
                name = category_by_id.get(annotation.get("category_id"))
                image_name = image_by_id.get(annotation.get("image_id"))
                bbox = annotation.get("bbox", [])
                if name and image_name and len(bbox) == 4:
                    feature_index[name] = (coco_path.parent / image_name, tuple(round(value) for value in bbox))
        except Exception as e:
            self.logger.error(f"load char feature image index failed: {e}")
        return feature_index

    def _get_char_feature_image(self, label_name):
        if not label_name:
            return None
        if label_name in self.char_feature_images:
            return self.char_feature_images[label_name]
        image_info = self.char_feature_index.get(label_name)
        if not image_info:
            return None
        image_path, (x, y, width, height) = image_info
        pixmap = self.char_source_pixmaps.get(image_path)
        if pixmap is None:
            pixmap = QPixmap(str(image_path))
            self.char_source_pixmaps[image_path] = pixmap
        if pixmap.isNull():
            return None
        image = pixmap.copy(x, y, width, height).scaled(48, 48, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.char_feature_images[label_name] = image
        return image

    @staticmethod
    def _label_name(label):
        if isinstance(label, tuple):
            label = label[0]
        return getattr(label, "value", label)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.show_char_feature_image:
            self.show_char_feature_image = True
        self._update_char_image()

    def hideEvent(self, event):
        super().hideEvent(event)
