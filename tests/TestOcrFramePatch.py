"""Tests for the onnxocr self-test frame patch."""

import sys
import types
import unittest
from unittest.mock import patch

from src import ocr_frame_patch


class FakeOcr:
    @staticmethod
    def _npu_test_frame():
        return 'original'


class TestPatchModule(unittest.TestCase):
    def test_patch_replaces_frame(self):
        module = types.SimpleNamespace(ONNXPaddleOcr=FakeOcr)
        self.assertTrue(ocr_frame_patch._patch_module(module))
        self.assertTrue(getattr(FakeOcr, '_appruntime_frame_patched', False))
        self.assertEqual(FakeOcr._npu_test_frame.__name__, '_neutral_test_frame')
        # idempotent
        self.assertTrue(ocr_frame_patch._patch_module(module))

    def test_neutral_frame_draws_inside_canvas(self):
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.skipTest('numpy not installed')
        calls = []
        fake_cv2 = types.SimpleNamespace(
            FONT_HERSHEY_SIMPLEX=0,
            LINE_AA=16,
            putText=lambda frame, text, *rest: calls.append(text) or frame,
        )
        module = types.SimpleNamespace(ONNXPaddleOcr=type('O', (), {}))
        with patch.dict(sys.modules, {'cv2': fake_cv2}):
            self.assertTrue(ocr_frame_patch._patch_module(module))
            frame = module.ONNXPaddleOcr._npu_test_frame()
        self.assertEqual(tuple(frame.shape), (160, 640, 3))
        self.assertEqual(calls, [ocr_frame_patch.NEUTRAL_TEST_WORD])
        self.assertNotIn('okscript', calls[0].lower())

    def test_patch_requires_class(self):
        self.assertFalse(ocr_frame_patch._patch_module(types.SimpleNamespace()))


class TestEnsurePatched(unittest.TestCase):
    def test_uses_loaded_module(self):
        class Other:
            @staticmethod
            def _npu_test_frame():
                return 'x'

        module = types.SimpleNamespace(ONNXPaddleOcr=Other)
        with patch.dict(sys.modules, {'onnxocr.onnx_paddleocr': module}):
            self.assertTrue(ocr_frame_patch._ensure_patched())
        self.assertTrue(getattr(Other, '_appruntime_frame_patched', False))

    def test_missing_module_returns_false(self):
        with patch.dict(sys.modules, {'onnxocr.onnx_paddleocr': None}):
            with patch('builtins.__import__', side_effect=ImportError('blocked')):
                self.assertFalse(ocr_frame_patch._ensure_patched())


class TestCreateOcrWrapper(unittest.TestCase):
    def _install_fake_task_executor(self, lib):
        class FakeExecutor:
            def __init__(self):
                self.config = {'ocr': {'default': {'lib': lib}}}

            def _create_ocr_lib(self, name):
                return ('created', name)

        fake_mon = types.ModuleType('Mon')
        fake_task = types.ModuleType('Mon.task')
        fake_exec = types.ModuleType('Mon.task.TaskExecutor')
        fake_mon.task = fake_task
        fake_task.TaskExecutor = fake_exec
        fake_exec.TaskExecutor = FakeExecutor
        return FakeExecutor, {'Mon': fake_mon, 'Mon.task': fake_task,
                              'Mon.task.TaskExecutor': fake_exec}

    def test_wrapper_patches_before_onnxocr_creation(self):
        executor_cls, modules = self._install_fake_task_executor('onnxocr')
        with patch.dict(sys.modules, modules), \
                patch.object(ocr_frame_patch, '_ensure_patched', return_value=True) as ensure:
            self.assertTrue(ocr_frame_patch._wrap_create_ocr())
            ex = executor_cls()
            self.assertEqual(ex._create_ocr_lib('default'), ('created', 'default'))
            ensure.assert_called_once()

    def test_wrapper_skips_other_backends(self):
        executor_cls, modules = self._install_fake_task_executor('paddleocr')
        with patch.dict(sys.modules, modules), \
                patch.object(ocr_frame_patch, '_ensure_patched', return_value=True) as ensure:
            self.assertTrue(ocr_frame_patch._wrap_create_ocr())
            ex = executor_cls()
            self.assertEqual(ex._create_ocr_lib('default'), ('created', 'default'))
            ensure.assert_not_called()


if __name__ == '__main__':
    unittest.main()
