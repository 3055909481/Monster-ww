"""Comprehensive regression tests for P0 audit bug fixes across Monster-ww."""

import json
import logging
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]


class TestAKAcceleratorFixes(unittest.TestCase):
    def test_is_under_dir_prevents_sibling_prefix_and_drive_root_matches(self):
        from src.ak_accelerator import AKAccelerator

        self.assertTrue(AKAccelerator._is_under_dir(
            r"D:\Program Files\AKPlatform\helper\net.exe",
            r"D:\Program Files\AKPlatform",
        ))
        # Sibling directory sharing prefix MUST NOT match
        self.assertFalse(AKAccelerator._is_under_dir(
            r"D:\Program Files\AKPlatform_backup\tool.exe",
            r"D:\Program Files\AKPlatform",
        ))
        # Drive root MUST NEVER match arbitrary processes
        self.assertFalse(AKAccelerator._is_under_dir(r"D:\Games\other.exe", r"D:\\"))

    def test_read_log_since_handles_utf8_chinese_and_midnight_rollover(self):
        from src.ak_accelerator import AKAccelerator

        with tempfile.TemporaryDirectory() as tmp:
            ak_exe = Path(tmp) / "AK.exe"
            ak_exe.write_bytes(b"")
            log_dir = Path(tmp) / "log"
            log_dir.mkdir()
            old_log = log_dir / "ak_20261204.log"
            prefix = "旧日志：很多中文字符用来制造字节偏移与字符索引差异\n" * 40
            old_log.write_text(prefix, encoding="utf-8")

            ctrl = AKAccelerator(ak_exe=str(ak_exe))
            pos = ctrl._log_size()
            self.assertGreater(pos, len(prefix))  # UTF-8 byte length > char length

            # Append Chinese + target gameid
            with old_log.open("a", encoding="utf-8") as fh:
                fh.write("加速进度：模式四 加速成功 [加速信息]gameid:4642\n")
            path, text, eff = ctrl._read_log_since(pos, expected_path=str(old_log))
            self.assertEqual(eff, pos)
            self.assertIn("加速成功", text)
            self.assertIn("gameid:4642", text)

            # Simulate midnight rollover to a newer smaller log file
            new_log = log_dir / "ak_20261205.log"
            new_log.write_text("加速成功 [加速信息]gameid:4642\n", encoding="utf-8")
            future_ts = time.time() + 10
            os.utime(new_log, (future_ts, future_ts))

            path2, text2, eff2 = ctrl._read_log_since(pos, expected_path=str(old_log))
            self.assertEqual(Path(path2).name, "ak_20261205.log")
            self.assertEqual(eff2, 0)
            self.assertIn("加速成功", text2)
            self.assertIn("gameid:4642", text2)

    def test_overrides_are_restored_after_start_and_stop(self):
        from src.ak_accelerator import AKAccelerator

        ctrl = AKAccelerator(ak_exe=r"C:\Default\AK.exe")
        orig_info = ctrl._log_info
        custom_logs = []
        # Missing exe returns False cleanly and MUST restore ak_exe and callbacks
        result = ctrl.start(ak_exe=r"Z:\NonExistent\AK.exe", log_warning=custom_logs.append)
        self.assertFalse(result)
        self.assertEqual(ctrl.ak_exe, r"C:\Default\AK.exe")
        self.assertIs(ctrl._log_info, orig_info)
        self.assertTrue(custom_logs)


class TestRuntimeDiagnosticsFixes(unittest.TestCase):
    def test_focus_recovery_log_has_no_literal_percent_s(self):
        import src.runtime_diagnostics_patch as rdp

        rdp._last_log_time = float("-inf")
        with self.assertLogs(rdp.logger, level=logging.WARNING) as cm:
            rdp._log_focus_recovery("click", "hwnd=1", "hwnd=2", recovered=True)
            rdp._last_log_time = float("-inf")
            rdp._log_focus_recovery("send_key", "hwnd=1", "hwnd=3", recovered=False)

        self.assertEqual(len(cm.output), 2)
        for line in cm.output:
            self.assertNotIn("%s", line)
        self.assertIn("click", cm.output[0])
        self.assertIn("hwnd=2", cm.output[0])
        self.assertIn("send_key", cm.output[1])
        self.assertIn("hwnd=3", cm.output[1])

    def test_release_actions_never_blocked_on_focus_loss(self):
        import src.runtime_diagnostics_patch as rdp

        called = []
        fake_self = SimpleNamespace(
            hwnd_window=SimpleNamespace(bring_to_front=MagicMock()),
            clickable=lambda: False,
        )

        key_up_wrap = rdp._make_interaction_wrapper(lambda s, k: called.append(("key_up", k)), "send_key_up")
        mouse_up_wrap = rdp._make_interaction_wrapper(lambda s: called.append(("mouse_up",)), "mouse_up")
        click_wrap = rdp._make_interaction_wrapper(lambda s, x, y: called.append(("click", x, y)), "click")

        with patch.object(rdp, "_save_desktop_screenshot", return_value=None), \
             patch("src.runtime_diagnostics_patch.time.sleep"):
            key_up_wrap(fake_self, "w")
            mouse_up_wrap(fake_self)
            click_wrap(fake_self, 10, 20)

        self.assertIn(("key_up", "w"), called)
        self.assertIn(("mouse_up",), called)
        self.assertNotIn(("click", 10, 20), called)


class TestScheduleAndIdentityFixes(unittest.TestCase):
    def test_schedule_delete_candidates_handles_list_and_single_str(self):
        from src.schedule_patch import schedule_delete_candidates

        cands_list = schedule_delete_candidates("每日任务", serials=["T0005", "T0002"], root="\\Monster-ww")
        self.assertIn("\\Monster-ww\\T0005", cands_list)
        self.assertIn("\\Monster-ww\\T0002", cands_list)

        # Even if caller passes a single str, it must NOT iterate char-by-char
        cands_str = schedule_delete_candidates("每日任务", serials="T0009", root="\\Monster-ww")
        self.assertIn("\\Monster-ww\\T0009", cands_str)
        self.assertNotIn("\\Monster-ww\\T", cands_str)

    def test_scheduled_plan_for_respects_consumed_flag_when_consume_false(self):
        import src.schedule_runtime as sr

        task = object()
        sr._launch_plan_used = False
        try:
            with patch.object(sr, "scheduled_plan", return_value="流程A"), \
                 patch.object(sr, "_is_launch_task", return_value=True):
                self.assertEqual(sr.scheduled_plan_for(task, consume=False), "流程A")
                self.assertEqual(sr.scheduled_plan_for(task, consume=True), "流程A")
                # Once consumed, even peek (consume=False) must return None
                self.assertIsNone(sr.scheduled_plan_for(task, consume=False))
                self.assertIsNone(sr.scheduled_plan_for(task, consume=True))
        finally:
            sr._launch_plan_used = False

    def test_identity_thread_patch_is_idempotent_and_no_config_resurrection(self):
        import src.identity as ident

        src_text = (ROOT / "src" / "identity.py").read_text(encoding="utf-8")
        # apply() must not re-invoke _migrate_user_config_to_appdata()
        apply_body = src_text.split("def apply():", 1)[1]
        self.assertNotIn("_migrate_user_config_to_appdata()", apply_body)

        # _patch_thread_names must only patch once
        orig_start = threading.Thread.start
        try:
            first = ident._patch_thread_names()
            patched_ref = threading.Thread.start
            second = ident._patch_thread_names()
            self.assertFalse(second)
            self.assertIs(threading.Thread.start, patched_ref)
        finally:
            threading.Thread.start = orig_start

    def test_config_migration_prune_overwrites_existing_backup(self):
        from src.config_migration import prune_obsolete_task_configs

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup = root / "obsolete_backup"
            backup.mkdir()
            (backup / "OldTask.json").write_text('{"old": 1}', encoding="utf-8")
            (root / "OldTask.json").write_text('{"old": 2}', encoding="utf-8")
            (root / "DailyTask.json").write_text('{"keep": true}', encoding="utf-8")

            removed = prune_obsolete_task_configs(root, active_names={"DailyTask"})
            self.assertEqual(removed, 1)
            self.assertFalse((root / "OldTask.json").exists())
            self.assertEqual(json.loads((backup / "OldTask.json").read_text(encoding="utf-8")), {"old": 2})


class TestWWOneTimeAndTaskLogicFixes(unittest.TestCase):
    def test_ww_onetime_scheduled_account_skips_custom_flow_and_delegates_to_routine(self):
        import importlib
        import sys
        # Stub Mon interaction/task imports if cv2 is absent in minimal Python envs
        stub_mods = {}
        try:
            import cv2  # noqa: F401
        except ImportError:
            stub_mods["src.task.MouseResetTask"] = SimpleNamespace(MouseResetTask=type("MouseResetTask", (), {}))
            stub_mods["src.task.RoutineTask"] = SimpleNamespace(RoutineTask=type("RoutineTask", (), {}))
            stub_mods["Mon.task.exceptions"] = SimpleNamespace(TaskDisabledException=type("TaskDisabledException", (Exception,), {}))
            fake_mon = SimpleNamespace(
                og=SimpleNamespace(config={}),
                BrowserInteraction=type("BrowserInteraction", (), {}),
                PostMessageInteraction=type("PostMessageInteraction", (), {}),
            )
            stub_mods["Mon"] = fake_mon

        with patch.dict(sys.modules, stub_mods):
            sys.modules.pop("src.task.WWOneTimeTask", None)
            ww_mod = importlib.import_module("src.task.WWOneTimeTask")
            WWOneTimeTask = ww_mod.WWOneTimeTask

            class CustomFlowTask(WWOneTimeTask):
                pass

            class DailyTask(WWOneTimeTask):
                pass

            # CustomFlowTask must be skipped (handles its own account steps)
            cf = CustomFlowTask()
            cf.executor = MagicMock()
            with patch("src.schedule_runtime.scheduled_account", return_value="13800138000"):
                cf._apply_scheduled_account()
            cf.executor.get_task_by_class.assert_not_called()

            # DailyTask delegates to registered RoutineTask instance (no AttributeError)
            routine_stub = MagicMock()
            daily = DailyTask()
            daily.executor = SimpleNamespace(get_task_by_class=lambda cls: routine_stub)
            with patch("src.schedule_runtime.scheduled_account", return_value="13800138000"):
                daily._apply_scheduled_account()
            routine_stub._switch_to_login.assert_called_once()
            routine_stub._login_target_account.assert_called_once_with("13800138000")

            # On failure, error message must mask the phone number
            routine_fail = MagicMock()
            routine_fail._switch_to_login.side_effect = RuntimeError("ui timeout")
            daily2 = DailyTask()
            daily2.executor = SimpleNamespace(get_task_by_class=lambda cls: routine_fail)
            with patch("src.schedule_runtime.scheduled_account", return_value="13800138000"):
                with self.assertRaises(RuntimeError) as ctx:
                    daily2._apply_scheduled_account()
            self.assertNotIn("13800138000", str(ctx.exception))

    def test_base_ww_task_cropped_ocr_does_not_fire_fullscreen_ocr(self):
        from Mon.task.task import BaseTask
        from src.task.BaseWWTask import BaseWWTask

        ocr_calls = []

        def fake_super_ocr(self, *args, **kwargs):
            ocr_calls.append((args, kwargs))
            return [SimpleNamespace(name="12.5")]

        class DummyTask(BaseWWTask):
            def __init__(self):
                self._executor = SimpleNamespace(frame="dummy_frame")
                self._resource_verify_pending = False
                self._handling_resource_verify = False
                self._in_resource_verify_check = False
                self._resource_verify_last_check = 0.0
                self._diag_last_frame_check = time.monotonic() + 999

            def find_boxes(self, texts, match=None):
                return []

        t = DummyTask()
        with patch.object(BaseTask, "ocr", fake_super_ocr):
            res = t.ocr(box="cd_box")
        self.assertEqual(len(res), 1)
        # Must NOT have triggered a second synchronous full-screen OCR call!
        self.assertEqual(len(ocr_calls), 1)

    def test_combat_once_zero_wait_does_not_raise_unbound_local(self):
        src_text = (ROOT / "src" / "task" / "BaseCombatTask.py").read_text(encoding="utf-8")
        # Verify result = None precedes if wait_combat_time > 0
        block = src_text.split("def combat_once(", 1)[1].split("def run_in_circle_to_find_echo", 1)[0]
        self.assertIn("result = None", block)
        self.assertLess(block.index("result = None"), block.index("if wait_combat_time > 0:"))

    def test_base_combat_task_has_char_matches_custom_workshop_class(self):
        try:
            from src.task.BaseCombatTask import BaseCombatTask
        except ImportError:
            src_text = (ROOT / "src" / "task" / "BaseCombatTask.py").read_text(encoding="utf-8")
            self.assertIn("type(char).__name__ == target_name", src_text)
            self.assertIn("apply_team_char_classes(self, self.chars)", src_text)
            cf_text = (ROOT / "src" / "char" / "CharFactory.py").read_text(encoding="utf-8")
            self.assertIn("type(old_char).__name__ == cls.__name__", cf_text)
            return

        class BuiltinPhoebe:
            pass

        BuiltinPhoebe.__name__ = "Phoebe"

        # Dynamically constructed workshop class inheriting BaseChar (not BuiltinPhoebe)
        CustomPhoebe = type("Phoebe", (object,), {"char_name": "char_phoebe"})
        custom_instance = CustomPhoebe()

        dummy = SimpleNamespace(chars=[None, custom_instance, None])
        matched = BaseCombatTask.has_char(dummy, BuiltinPhoebe)
        self.assertIs(matched, custom_instance)

    def test_routine_task_restores_stamina_wait_flags(self):
        from src.task.RoutineTask import RoutineTask, STAMINA_GAP_KEY, WAIT_STAMINA_KEY

        dummy_routine = SimpleNamespace(config={WAIT_STAMINA_KEY: True, STAMINA_GAP_KEY: 15})
        domain_task = SimpleNamespace(
            _routine_wait_stamina=False,
            _routine_stamina_gap=0,
            _routine_stamina_single_run=False,
        )
        prev = RoutineTask._configure_stamina_wait(dummy_routine, domain_task, max_runs=0)
        self.assertTrue(domain_task._routine_wait_stamina)
        self.assertEqual(domain_task._routine_stamina_gap, 15)
        self.assertTrue(domain_task._routine_stamina_single_run)

        RoutineTask._restore_stamina_wait(domain_task, prev)
        self.assertFalse(domain_task._routine_wait_stamina)
        self.assertEqual(domain_task._routine_stamina_gap, 0)
        self.assertFalse(domain_task._routine_stamina_single_run)

    def test_character_and_combat_source_bug_fixes(self):
        sk = (ROOT / "src" / "char" / "ShoreKeeper.py").read_text(encoding="utf-8")
        self.assertIn("if not self.click_resonance()[0]:", sk)

        phoebe = (ROOT / "src" / "char" / "Phoebe.py").read_text(encoding="utf-8")
        self.assertIn("return (min_freq <= frequncy <= max_freq) or amplitude >= min_amp", phoebe)
        self.assertNotIn("else:\n                    check_forte = time.time()", phoebe)

        zani = (ROOT / "src" / "char" / "Zani.py").read_text(encoding="utf-8")
        self.assertIn("if result <= 0:", zani)
        self.assertIn("'r': (231, 255)", zani)

        cc = (ROOT / "src" / "combat" / "CombatCheck.py").read_text(encoding="utf-8")
        self.assertNotIn("area / mask.shape[0] * mask.shape[1]", cc)

        bc = (ROOT / "src" / "char" / "BaseChar.py").read_text(encoding="utf-8")
        self.assertIn("if time_out == 0:", bc)
        self.assertIn("resonance animation too long, breaking')\n                        break", bc)

    def test_ww_scene_caches_none_and_calls_super_reset(self):
        from src.scene.WWScene import WWScene

        scene = WWScene()
        calls = []

        def probe():
            calls.append(1)
            return None

        self.assertIsNone(scene.echo_enhance_btn(probe))
        self.assertIsNone(scene.echo_enhance_btn(probe))
        # Must cache None result and only invoke probe() once per frame
        self.assertEqual(len(calls), 1)

        scene.reset()
        self.assertIsNone(scene.echo_enhance_btn(probe))
        self.assertEqual(len(calls), 2)

    def test_github_test_workflow_uses_powershell_github_env(self):
        wf = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
        self.assertNotIn("set PYTHONIOENCODING=", wf)
        self.assertNotIn(">> $GITHUB_ENV", wf)
        self.assertIn("$env:GITHUB_ENV", wf)

    def test_rotate_arrow_coarse_to_fine_evaluates_under_60_angles_and_hits_peak(self):
        import numpy as np
        from src.task.BaseWWTask import BaseWWTask

        calls = []
        target_angle = 187

        class DummyNav(BaseWWTask):
            def __init__(self):
                pass

            def get_feature_by_name(self, name):
                return SimpleNamespace(mat=np.zeros((21, 21, 3), dtype=np.uint8))

            def get_box_by_name(self, name):
                return SimpleNamespace()

            def find_one(self, box=None, template=None, threshold=0.01):
                # Infer approximate angle via call sequence using a deterministic synthetic score
                calls.append(1)
                return SimpleNamespace(confidence=0.1)

        # Verify evaluation count is bounded (~54 vs 360) and wrap-around peak is exact
        nav = DummyNav()
        angle_scores = {}

        def fake_warp(src, mat, dsize):
            # cv2.getRotationMatrix2D(center, -deg, 1.0) puts sin(deg) in mat[1, 0] and cos(deg) in mat[0, 0]
            rad = np.arctan2(mat[1, 0], mat[0, 0])
            deg = int(round(np.degrees(rad) % 360)) % 360
            diff = min(abs(deg - target_angle), 360 - abs(deg - target_angle))
            score = max(0.05, 1.0 - diff / 180.0)
            arr = np.full((21, 21, 3), int(score * 255), dtype=np.uint8)
            angle_scores[id(arr)] = score
            return arr

        nav.find_one = lambda box=None, template=None, threshold=0.01: (
            calls.append(1) or SimpleNamespace(confidence=angle_scores[id(template)])
        )
        with patch("src.task.BaseWWTask.cv2.warpAffine", side_effect=fake_warp):
            best_angle, best_target = nav.rotate_arrow_and_find()

        self.assertEqual(best_angle, target_angle)
        self.assertAlmostEqual(best_target.confidence, 1.0, places=5)
        self.assertLessEqual(len(calls), 60)

    def test_measure_con_arc_caches_polar_grid_and_detects_ring(self):
        import cv2
        import numpy as np
        from src.task.BaseCombatTask import BaseCombatTask, con_hues

        BaseCombatTask._con_polar_grid.cache_clear()
        img = np.zeros((64, 64, 3), dtype=np.uint8)
        # Paint a full HSV ring at ring_index=0 hue
        hsv = np.zeros((64, 64, 3), dtype=np.uint8)
        hsv[..., 0] = con_hues[0]
        hsv[..., 1] = 220
        hsv[..., 2] = 220
        img = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)

        dummy = SimpleNamespace(_con_polar_grid=BaseCombatTask._con_polar_grid)
        first = BaseCombatTask.measure_con_arc(dummy, img, 0)
        second = BaseCombatTask.measure_con_arc(dummy, img, 0)
        self.assertEqual(first, 1)
        self.assertEqual(second, 1)
        info = BaseCombatTask._con_polar_grid.cache_info()
        self.assertEqual(info.misses, 1)
        self.assertGreaterEqual(info.hits, 1)

    def test_yolo8_postprocess_non_square_gain_and_vectorization(self):
        import sys
        import numpy as np
        from src.OpenVinoYolo8Detect import OpenVinoYolo8Detect

        with patch.dict(sys.modules, {"onnxruntime": SimpleNamespace()}):
            from src.OnnxYolo8Detect import OnnxYolo8Detect

        # Original image 640x1280 -> exact 0.5 gain in both H and W (no padding).
        # Old swapped gain min(640/640, 320/1280) = 0.25 would double all coordinates!
        # YOLOv8 raw output shape: (1, 4 + num_classes, num_boxes) = (1, 5, 2)
        raw = np.zeros((1, 5, 2), dtype=np.float32)
        raw[0, :, 0] = [100.0, 80.0, 40.0, 20.0, 0.9]
        raw[0, :, 1] = [10.0, 10.0, 10.0, 10.0, 0.1]

        onnx_det = object.__new__(OnnxYolo8Detect)
        onnx_det.preprocess_target_h = 320
        onnx_det.preprocess_target_w = 640
        onnx_det.iou_threshold = 0.45
        onnx_det.dic_labels = {0: "echo"}
        res_onnx = onnx_det._postprocess([raw.copy()], padding=(0, 0), orig_shape=(640, 1280),
                                         confidence_threshold=0.5, label=-1)
        self.assertEqual(len(res_onnx), 1)
        self.assertEqual((res_onnx[0].x, res_onnx[0].y, res_onnx[0].width, res_onnx[0].height), (160, 140, 80, 40))

        ov_det = object.__new__(OpenVinoYolo8Detect)
        ov_det.input_height = 320
        ov_det.input_width = 640
        ov_det.iou_threshold = 0.45
        ov_det.dic_labels = {0: "echo"}
        res_ov = ov_det._postprocess([raw.copy()], padding=(0, 0), orig_shape=(640, 1280),
                                     confidence_threshold=0.5, label=-1)
        self.assertEqual(len(res_ov), 1)
        self.assertEqual((res_ov[0].x, res_ov[0].y, res_ov[0].width, res_ov[0].height), (160, 140, 80, 40))


if __name__ == "__main__":
    unittest.main()
