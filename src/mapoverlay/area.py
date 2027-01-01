"""读大地图左上角的地区名。写的是角色所在的地区, 切到别的地图上看的时候也不变, 所以能认出角色在哪张图。"""
import logging

from . import maps

# (左, 上, 宽, 高)。下面有一行探索度; 没有的话名字可能居中
LINES = (120, 88, 500, 46), (120, 111, 500, 46)


class AreaReader:
    """文字识别用主程序的那一份, 占约 100 MB, 用到才加载。"""

    def __init__(self):
        self._recognizer = None

    def _load(self):
        from onnxocr.predict_rec import TextRecognizer
        from onnxocr.utils import infer_args
        options = infer_args().parse_args([])
        options.rec_image_shape, options.use_openvino, options.use_npu = '3, 48, 320', True, False
        options.logger = logging.getLogger('map-overlay-ocr')
        options.logger.setLevel(logging.ERROR)
        return TextRecognizer(options)

    def read(self, image):
        """image: 1440p 的大地图整页。角色在哪张图, 认不出是 maps.UNKNOWN。"""
        if self._recognizer is None:
            self._recognizer = lambda _images: [('', 0.0)]  # 加载不了只报一次错, 以后都当认不出
            self._recognizer = self._load()
        for left, top, width, height in LINES:
            text, _score = self._recognizer([image[top:top + height, left:left + width]])[0]
            found = maps.of_area(text)
            if found:
                return found
        return maps.UNKNOWN
