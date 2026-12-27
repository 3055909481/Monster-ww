"""游戏内特征码与账号的关联存储。

the game客户端右下角显示一个"特征码: 123456789"（账号唯一标识）。登录后自动
记录该特征码对应的账号 key，之后在游戏内读特征码即可反查当前账号，无需
切到登录界面查看。

数据单独存 configs/FeatureCodes.json，不写进 MultiAccountConfig.json：
账号编辑弹窗会重建后者的账号字典，新字段会被抹掉。本文件只由本模块维护。
"""

import json
import os
import re
import tempfile
from pathlib import Path

# "特征码: 109506193" / "特徵碼: 109506193" / "UID: 109506193"
FEATURE_CODE_RE = re.compile(r'(?:特征码?|特徵碼?|UID)\s*[:：]?\s*(\d{6,15})', re.IGNORECASE)


def extract_feature_code(text):
    """从 OCR 文本里提取特征码；找不到返回 None。"""
    if not text:
        return None
    match = FEATURE_CODE_RE.search(str(text))
    return match.group(1) if match else None


def read_feature_code(task):
    """从游戏画面读取特征码；优先右下角常驻区域，失败再全屏兜底。

    ``task`` 只需提供 ``ocr()``（项目里所有任务都具备）。整段逻辑静默降级，
    OCR/截图异常不会打断自动化流程。
    """
    regions = ((0.55, 0.88, 1.0, 1.0), None)
    for region in regions:
        try:
            texts = task.ocr(*region) if region else task.ocr()
            for box in reversed(texts):  # 特征码通常在最下面一行
                code = extract_feature_code(box.name)
                if code:
                    return code
        except Exception as error:  # pragma: no cover - OCR backend varies
            if region is None:
                import logging
                logging.getLogger(__name__).debug('read feature code failed: %s', error)
    return None


def resolve_account(task, folder='configs'):
    """读取特征码并反查账号 key；返回 ``(account_key, code)``。"""
    code = read_feature_code(task)
    if not code:
        return None, None
    try:
        return FeatureCodeStore(folder).account_for(code), code
    except Exception:
        return None, code


def learn_account(task, account_key, folder='configs'):
    """登录成功后把当前特征码关联到账号；返回读到的特征码或 None。"""
    code = read_feature_code(task)
    if not code:
        return None
    try:
        FeatureCodeStore(folder).learn(account_key, code)
        return code
    except Exception:
        return None


class FeatureCodeStore:
    def __init__(self, folder='configs'):
        self.path = Path(folder) / 'FeatureCodes.json'

    def load(self):
        if not self.path.exists():
            return {}
        try:
            with self.path.open(encoding='utf-8') as stream:
                document = json.load(stream)
        except (OSError, ValueError):
            return {}
        # 结构：{"codes": {"109506193": "account_key"}}
        codes = document.get('codes') if isinstance(document, dict) else None
        if not isinstance(codes, dict):
            return {}
        return {str(code): str(key) for code, key in codes.items()
                if str(code).isdigit() and isinstance(key, str) and key}

    def save(self, codes):
        payload = {'codes': {str(c): str(k) for c, k in codes.items()}}
        self._write_json(self.path, payload)

    def learn(self, account_key, feature_code):
        """记录 特征码 -> 账号 的映射。返回是否发生变化。"""
        code = str(feature_code) if feature_code else None
        if not code or not code.isdigit() or not account_key:
            return False
        codes = self.load()
        if codes.get(code) == account_key:
            return False
        codes[code] = account_key
        self.save(codes)
        return True

    def account_for(self, feature_code):
        """按特征码反查账号 key；未记录返回 None。"""
        code = str(feature_code) if feature_code else None
        return self.load().get(code) if code else None

    def remove_account(self, account_key):
        """删除所有映射到 ``account_key`` 的特征码记录，返回删除条数。"""
        target = str(account_key or '').strip()
        if not target:
            return 0
        codes = self.load()
        to_delete = [code for code, key in codes.items() if key == target]
        if not to_delete:
            return 0
        for code in to_delete:
            codes.pop(code, None)
        self.save(codes)
        return len(to_delete)

    @staticmethod
    def _write_json(path, document):
        content = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                             prefix='.FeatureCodes-', suffix='.tmp',
                                             delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(content + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
