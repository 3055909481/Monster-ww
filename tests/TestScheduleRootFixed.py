"""计划任务根目录固定为中性 \\AppRuntime，并一次性迁移旧 \\Monster-ww 任务。

配置文件目录（%APPDATA%/AppRuntime/configs）与计划任务目录都不使用产品名，
且跨版本/启动保持固定，否则每次启动窗口标题随机后旧计划任务在 UI 里全部
消失，用户不得不重新配置。
"""

import json
import os
import tempfile
import time
import types
import unittest
from pathlib import Path

from Mon.util.windows_schedule import WindowsScheduleManager

from src import runtime_hardening as rh


class _FakeTask:
    def __init__(self, name, xml="<Task/>", enabled=True):
        self.Name = name
        self.Definition = types.SimpleNamespace(XmlText=xml)
        self.Enabled = enabled


class _FakeCollection:
    def __init__(self, tasks):
        self._tasks = list(tasks)

    @property
    def Count(self):
        return len(self._tasks)

    def Item(self, index):
        return self._tasks[index - 1]


class _FakeFolder:
    def __init__(self, name, tasks=None):
        self.name = name
        self.tasks = {task.Name: task for task in (tasks or [])}

    def GetTasks(self, _flags):
        return _FakeCollection(list(self.tasks.values()))

    def GetTask(self, name):
        if name not in self.tasks:
            raise KeyError(name)
        return self.tasks[name]

    def DeleteTask(self, name, _flags):
        self.tasks.pop(name, None)

    def RegisterTaskDefinition(self, name, definition, *_args, **_kwargs):
        self.tasks[name] = _FakeTask(name, definition.XmlText)


class _FakeRoot:
    def __init__(self, service):
        self.service = service

    def CreateFolder(self, path):
        self.service.folders[path] = _FakeFolder(path)

    def DeleteFolder(self, path, _flags):
        self.service.folders.pop(path, None)


class _FakeService:
    def __init__(self, folders):
        self.folders = folders

    def Connect(self):
        pass

    def GetFolder(self, path):
        if path == "\\":
            return _FakeRoot(self)
        if path not in self.folders:
            raise KeyError(path)
        return self.folders[path]

    def NewTask(self, _flags):
        return types.SimpleNamespace(XmlText="")


class TestScheduleRootFixed(unittest.TestCase):
    def test_schedule_root_constant(self):
        self.assertEqual(rh.SCHEDULE_ROOT_PATH, "\\AppRuntime")
        self.assertEqual(rh.LEGACY_SCHEDULE_ROOT_PATH, "\\Monster-ww")

    def test_manager_root_ignores_random_gui_title(self):
        rh._patch_schedule_root()
        with tempfile.TemporaryDirectory() as td:
            mgr = WindowsScheduleManager(
                config={"gui_title": "Random-Title-Ab3x", "config_folder": td}
            )
            self.assertEqual(mgr.SCHEDULE_ROOT_PATH, "\\AppRuntime")

    def test_index_sync_root_ignores_random_gui_title(self):
        rh.apply_schedule_index_root_patch()
        from Mon.ui.qt.tasks import schedule_index_sync
        import Mon

        had_og = hasattr(Mon, "og")
        old_og = getattr(Mon, "og", None)

        class _FakeOg:
            config = {"gui_title": "Random-Title-Ab3x"}

        Mon.og = _FakeOg()
        try:
            self.assertEqual(schedule_index_sync._schedule_root_path(), "\\AppRuntime")
        finally:
            if had_og:
                Mon.og = old_og
            else:
                delattr(Mon, "og")

    def test_schedule_patch_installs_root_patch(self):
        source = (
            Path(__file__).resolve().parents[1] / "src" / "schedule_patch.py"
        ).read_text(encoding="utf-8")
        self.assertIn("_patch_schedule_root_path", source)
        self.assertIn("apply_schedule_index_root_patch", source)
        self.assertIn("_sync_legacy_schedule_tasks", source)
        self.assertIn("sync_legacy_schedule_tasks", source)

    def test_window_title_identity_still_dynamic(self):
        source = (
            Path(__file__).resolve().parents[1] / "src" / "identity.py"
        ).read_text(encoding="utf-8")
        self.assertIn('cfg["gui_title"] = WINDOW_TITLE', source)
        self.assertIn("OVERLAY_WINDOW_CLASS = f\"{title}.Overlay.", source)


class TestLegacyScheduleSync(unittest.TestCase):
    def test_migrates_legacy_tasks_and_rewrites_cache(self):
        old = _FakeFolder("\\Monster-ww", [
            _FakeTask("T0001", "<Task>one</Task>"),
            _FakeTask("T0002", "<Task>old-two</Task>"),
        ])
        new = _FakeFolder("\\AppRuntime", [
            _FakeTask("T0002", "<Task>new-two</Task>"),
        ])
        service = _FakeService({"\\Monster-ww": old, "\\AppRuntime": new})
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "schedule_tasks_cache.json"
            cache.write_text(json.dumps({
                "\\Monster-ww\\T0001": {"name": "每日任务", "path": "\\Monster-ww\\T0001"},
                "\\Monster-ww\\T0002": {"name": "旧任务", "path": "\\Monster-ww\\T0002"},
            }, ensure_ascii=False), encoding="utf-8")

            migrated = rh.sync_legacy_schedule_tasks(config_folder=td, service=service)

            self.assertEqual(1, migrated)
            self.assertIn("T0001", new.tasks)
            self.assertEqual("<Task>one</Task>", new.tasks["T0001"].Definition.XmlText)
            # Existing new-folder task is never overwritten.
            self.assertEqual("<Task>new-two</Task>", new.tasks["T0002"].Definition.XmlText)
            self.assertEqual(0, old.GetTasks(0).Count)
            self.assertNotIn("\\Monster-ww", service.folders)

            data = json.loads(cache.read_text(encoding="utf-8"))
            self.assertIn("\\AppRuntime\\T0001", data)
            self.assertEqual("\\AppRuntime\\T0001", data["\\AppRuntime\\T0001"]["path"])
            self.assertIn("\\AppRuntime\\T0002", data)
            self.assertTrue((Path(td) / rh.SCHEDULE_SYNC_MARKER).exists())

            # Marker prevents a second migration pass.
            self.assertEqual(0, rh.sync_legacy_schedule_tasks(config_folder=td, service=service))

    def test_no_legacy_folder_marks_done(self):
        service = _FakeService({"\\AppRuntime": _FakeFolder("\\AppRuntime")})
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(0, rh.sync_legacy_schedule_tasks(config_folder=td, service=service))
            self.assertTrue((Path(td) / rh.SCHEDULE_SYNC_MARKER).exists())

    def test_migrated_task_xml_author_is_neutral(self):
        old = _FakeFolder("\\Monster-ww", [
            _FakeTask("T0001", "<Task><RegistrationInfo><Author>Monster-ww</Author>"
                               "</RegistrationInfo><Principal id=\"Author\">u</Principal></Task>"),
        ])
        service = _FakeService({"\\Monster-ww": old, "\\AppRuntime": _FakeFolder("\\AppRuntime")})
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(1, rh.sync_legacy_schedule_tasks(config_folder=td, service=service))
            xml = service.folders["\\AppRuntime"].tasks["T0001"].Definition.XmlText
            self.assertIn("<Author>AppRuntime</Author>", xml)
            self.assertNotIn("Monster-ww", xml)
            self.assertIn('<Principal id="Author">', xml)

    def test_migrated_task_xml_paths_and_marker_rewritten(self):
        old_xml = (
            "<Task><RegistrationInfo><Author>Monster-ww</Author>"
            "<Description>x\n[ok-original-name]abc</Description></RegistrationInfo>"
            "<Actions><Exec><Command>C:////Old////python.exe</Command>"
            "<Arguments>main.py -t 1</Arguments>"
            "<WorkingDirectory>C:////Old////working</WorkingDirectory></Exec></Actions></Task>"
        )
        old = _FakeFolder("\\Monster-ww", [_FakeTask("T0001", old_xml)])
        service = _FakeService({"\\Monster-ww": old, "\\AppRuntime": _FakeFolder("\\AppRuntime")})
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(1, rh.sync_legacy_schedule_tasks(config_folder=td, service=service))
            xml = service.folders["\\AppRuntime"].tasks["T0001"].Definition.XmlText
        import sys
        self.assertIn("<Command>" + str(Path(sys.executable).resolve()) + "</Command>", xml)
        self.assertIn("<WorkingDirectory>" + os.getcwd() + "</WorkingDirectory>", xml)
        self.assertIn("[appruntime-original-name]", xml)
        self.assertNotIn("[ok-original-name]", xml)

    def test_rewrite_task_xml_strips_main_py_when_frozen(self):
        from unittest import mock
        xml = "<Task><Actions><Exec><Command>old.exe</Command><Arguments>main.py -t DailyTask -e</Arguments><WorkingDirectory>C:\\old</WorkingDirectory></Exec></Actions></Task>"
        with mock.patch("sys.frozen", True, create=True):
            rewritten = rh._rewrite_task_xml_paths(xml)
        self.assertIn("<Arguments>-t DailyTask -e</Arguments>", rewritten)
        with mock.patch("sys.frozen", False, create=True):
            non_frozen = rh._rewrite_task_xml_paths(xml)
        self.assertIn("<Arguments>main.py -t DailyTask -e</Arguments>", non_frozen)

    def test_generate_task_xml_omits_main_py_when_frozen(self):
        from unittest import mock
        from Mon.util import windows_schedule as ws
        manager = ws.WindowsScheduleManager({"gui_title": "AppRuntime"})
        with mock.patch("sys.frozen", True, create=True):
            frozen_xml = manager._generate_task_xml("test", 1, ws.TriggerType.DAILY, auto_exit=True)
        self.assertIn("<Arguments>-t 1 -e</Arguments>", frozen_xml)
        with mock.patch("sys.frozen", False, create=True):
            source_xml = manager._generate_task_xml("test", 1, ws.TriggerType.DAILY, auto_exit=True)
        self.assertIn("<Arguments>main.py -t 1 -e</Arguments>", source_xml)

    def test_rewrite_task_xml_adds_main_py_when_not_frozen(self):
        from unittest import mock
        xml = "<Task><Actions><Exec><Command>old.exe</Command><Arguments>-t DailyTask -e</Arguments><WorkingDirectory>C:\\old</WorkingDirectory></Exec></Actions></Task>"
        with mock.patch("sys.frozen", False, create=True):
            rewritten = rh._rewrite_task_xml_paths(xml)
        self.assertIn("<Arguments>main.py -t DailyTask -e</Arguments>", rewritten)

    def test_repair_stale_schedule_tasks_fixes_missing_and_skips_valid(self):
        import sys
        from unittest import mock
        exe_path = str(Path(sys.executable).resolve())
        cwd = os.getcwd()
        stale_xml = (
            "<Task><RegistrationInfo><Author>Monster-ww</Author></RegistrationInfo>"
            "<Actions><Exec>"
            "<Command>Z:\\nonexistent\\AppRuntime-offline\\AppRuntime.exe</Command>"
            "<Arguments>-t src.task.CustomFlowTask.CustomFlowTask -e</Arguments>"
            "<WorkingDirectory>Z:\\nonexistent\\AppRuntime-offline</WorkingDirectory>"
            "</Exec></Actions></Task>"
        )
        valid_xml = (
            "<Task><RegistrationInfo><Author>AppRuntime</Author></RegistrationInfo>"
            "<Actions><Exec>"
            f"<Command>{exe_path}</Command>"
            "<Arguments>main.py -t src.task.CustomFlowTask.CustomFlowTask -e</Arguments>"
            f"<WorkingDirectory>{cwd}</WorkingDirectory>"
            "</Exec></Actions></Task>"
        )
        folder = _FakeFolder("\\AppRuntime", [
            _FakeTask("T0021", stale_xml),
            _FakeTask("T0024", valid_xml),
        ])
        service = _FakeService({"\\AppRuntime": folder})
        with mock.patch("sys.frozen", False, create=True):
            repaired = rh.repair_stale_schedule_tasks(service=service)
        self.assertEqual(1, repaired)
        fixed_xml = folder.tasks["T0021"].Definition.XmlText
        self.assertIn(f"<Command>{exe_path}</Command>", fixed_xml)
        self.assertIn(f"<WorkingDirectory>{cwd}</WorkingDirectory>", fixed_xml)
        self.assertIn("<Arguments>main.py -t src.task.CustomFlowTask.CustomFlowTask -e</Arguments>", fixed_xml)
        self.assertIn("<Author>AppRuntime</Author>", fixed_xml)
        self.assertEqual(valid_xml, folder.tasks["T0024"].Definition.XmlText)


class TestLegacyLogCleanup(unittest.TestCase):
    def test_removes_legacy_and_old_launcher_logs_only(self):
        with tempfile.TemporaryDirectory() as td:
            logs = Path(td) / "logs"
            logs.mkdir()
            legacy = logs / "Monster-ww-runtime.2026-12-01.log"
            old_app = logs / "app.2020-01-01"
            keep_today = logs / ("app." + time.strftime("%Y-%m-%d"))
            keep_other = logs / "custom.log"
            for path in (legacy, old_app, keep_today, keep_other):
                path.write_text("x", encoding="utf-8")
            cwd = os.getcwd()
            try:
                os.chdir(td)
                removed = rh.cleanup_legacy_logs()
            finally:
                os.chdir(cwd)
            self.assertEqual(2, removed)
            self.assertFalse(legacy.exists())
            self.assertFalse(old_app.exists())
            self.assertTrue(keep_today.exists())
            self.assertTrue(keep_other.exists())


if __name__ == "__main__":
    unittest.main()
