"""Neutralise the synthetic self-test frame drawn by onnxocr.

``onnxocr.onnx_paddleocr.ONNXPaddleOcr._npu_test_frame`` renders a fixed word
into a synthetic image and OCRs it while probing NPU support. That word
identifies the upstream automation stack, and when NPU probing succeeds it
ends up in the OCR init log. The backend is imported lazily on its own
initialisation thread, so the class is patched right before
``TaskExecutor`` constructs it.
"""

from __future__ import annotations

import logging
import sys

logger = logging.getLogger(__name__)

NEUTRAL_TEST_WORD = 'apptest'


def _patch_module(module) -> bool:
    """Replace ``_npu_test_frame`` on a loaded onnxocr module (idempotent)."""
    cls = getattr(module, 'ONNXPaddleOcr', None)
    if cls is None:
        return False
    if getattr(cls, '_appruntime_frame_patched', False):
        return True

    def _neutral_test_frame():
        import cv2
        import numpy as np

        frame = np.full((160, 640, 3), 255, dtype=np.uint8)
        cv2.putText(
            frame,
            NEUTRAL_TEST_WORD,
            (24, 110),
            cv2.FONT_HERSHEY_SIMPLEX,
            2.5,
            (0, 0, 0),
            5,
            cv2.LINE_AA,
        )
        return frame

    cls._npu_test_frame = staticmethod(_neutral_test_frame)
    cls._appruntime_frame_patched = True
    return True


def _ensure_patched() -> bool:
    module = sys.modules.get('onnxocr.onnx_paddleocr')
    if module is None:
        try:
            import onnxocr.onnx_paddleocr as module
        except Exception as exc:
            logger.debug('onnxocr frame patch skipped: %s', exc)
            return False
    return _patch_module(module)


def _wrap_create_ocr() -> bool:
    try:
        from Mon.task.TaskExecutor import TaskExecutor
    except Exception as exc:
        logger.debug('ocr frame patch: TaskExecutor unavailable: %s', exc)
        return False
    original = getattr(TaskExecutor, '_create_ocr_lib', None)
    if original is None:
        return False
    if getattr(original, '_appruntime_frame_wrapped', False):
        return True

    def _create_ocr_lib(self, name):
        try:
            ocr = self.config.get('ocr') or {}
            entry = ocr.get(name) or {}
            lib = entry.get('lib')
        except Exception:
            lib = None
        if lib == 'onnxocr':
            _ensure_patched()
        return original(self, name)

    _create_ocr_lib._appruntime_frame_wrapped = True
    TaskExecutor._create_ocr_lib = _create_ocr_lib
    return True


def install():
    """Hook OCR creation so the onnxocr class is patched before use."""
    wrapped = _wrap_create_ocr()
    if wrapped and 'onnxocr.onnx_paddleocr' in sys.modules:
        _ensure_patched()
    return wrapped
