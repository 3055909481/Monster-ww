import os.path
import threading

from Mon import Logger, get_path_relative_to_exe, og

logger = Logger.get_logger(__name__)


class Globals:

    def __init__(self, exit_event):
        self._yolo_model = None
        self._yolo_lock = threading.Lock()
        self.mini_map_arrow = None
        self.logged_in = False
        self.key_bar = None
        self.map_overlay = None
        # DeviceManager shares this browser config and reads it when creating capture.
        if og.config.get('browser'):
            from src.cloud_compat import apply_browser_settings
            apply_browser_settings(og.config['browser'])
            if og.config['browser']:
                from src.cloud_window import monitor_cloud_window
                monitor_cloud_window(exit_event)
                from src.cloud_input import monitor_cloud_cursor
                monitor_cloud_cursor(exit_event)

    def on_show_main_window(self, window):
        """Strip upstream project cards from the About page and initialize opt-in overlays."""
        self.create_key_bar()
        self.create_map_overlay()
        try:
            from Mon.ui.qt.about.AboutTab import ProjectCard

            about = getattr(window, 'about_tab', None)
            if about is None:
                return
            for section in list(about.sections):
                if section.findChildren(ProjectCard):
                    about.vBoxLayout.removeWidget(section)
                    about.sections.remove(section)
                    section.deleteLater()
        except Exception as e:
            logger.warning(f'could not strip upstream about cards: {e}')

    def create_key_bar(self):
        if self.key_bar is not None:
            return
        try:
            from PySide6.QtWidgets import QApplication
            from src.keybar.bar import KeyBar
            self.key_bar = KeyBar(og.executor.global_config.get_config('Basic Options'))
            app = QApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self.key_bar.dispose)
        except Exception as e:
            logger.error('悬浮按键框初始化失败', e)

    def create_map_overlay(self):
        if self.map_overlay is not None:
            return
        try:
            from PySide6.QtWidgets import QApplication
            from src.mapoverlay.host import MapOverlay
            self.map_overlay = MapOverlay()
            app = QApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self.map_overlay.dispose)
        except Exception as e:
            logger.error('悬浮大地图初始化失败', e)

    @property
    def yolo_model(self):
        if self._yolo_model is None:
            with self._yolo_lock:
                if self._yolo_model is None:
                    weights = get_path_relative_to_exe(os.path.join("assets", "echo_model", "echo.onnx"))
                    ocr_cfg = (og.config or {}).get("ocr") or {}
                    ocr_params = ocr_cfg.get("params") or {}
                    if not ocr_params.get("use_openvino"):
                        try:
                            from src.OnnxYolo8Detect import OnnxYolo8Detect
                        except ImportError as e:
                            # onnxruntime is not in requirements.txt; fall back to OpenVINO.
                            logger.warning(f"yolo_model onnxruntime unavailable ({e}), using OpenVINO")
                        else:
                            logger.info("yolo_model Using OnnxYolo8Detect")
                            self._yolo_model = OnnxYolo8Detect(weights=weights)
                    if self._yolo_model is None:
                        logger.info("yolo_model Using OpenVinoYolo8Detect")
                        from src.OpenVinoYolo8Detect import OpenVinoYolo8Detect
                        self._yolo_model = OpenVinoYolo8Detect(weights=weights)
        return self._yolo_model

    def yolo_detect(self, image, threshold=0.6, label=-1):
        return self.yolo_model.detect(image, threshold=threshold, label=label)


if __name__ == "__main__":
    glbs = Globals(exit_event=None)
