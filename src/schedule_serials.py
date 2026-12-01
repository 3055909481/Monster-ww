"""Windows 计划任务的序列号映射（去标识，纯逻辑可测试）。

Windows 任务计划程序里只显示中性序列号（T0001、T0002…），不再出现真实
任务名或产品标识。真实任务通过两条线索关联：

1. 任务描述里的 ``[ok-original-name]"真实名"`` —— 框架原有机制，UI 查询
   时用它恢复显示名，因此应用界面看到的仍是用户起的任务名。
2. 本地映射文件 ``configs/ScheduleSerials.json`` —— serial -> 真实名，
   便于排查与在缓存丢失时回退删除。

本模块只依赖标准库；任何失败都允许调用方静默降级为框架原行为。
"""

import base64
import json
import os
import re
from pathlib import Path

SERIALS_NAME = 'ScheduleSerials.json'
SERIAL_TAG = '[ww-serial]'
_ENCODED_PREFIX = 'b64:'
_SERIAL_RE = re.compile(r'^T(\d+)$', re.I)


def encode_original_name(name):
    """把真实任务名编码后写入描述元数据，避免 Windows 任务属性里明文出现。"""
    raw = json.dumps(name or '', ensure_ascii=False)
    return _ENCODED_PREFIX + base64.b64encode(raw.encode('utf-8')).decode('ascii')


def decode_original_name(payload):
    """解码描述元数据；兼容旧版明文 JSON 与新版 b64 编码。"""
    text = str(payload or '').strip()
    if not text:
        return ''
    if text.startswith(_ENCODED_PREFIX):
        try:
            raw = base64.b64decode(text[len(_ENCODED_PREFIX):]).decode('utf-8')
            value = json.loads(raw)
            return value.strip() if isinstance(value, str) else ''
        except Exception:
            return ''
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        return ''
    return value.strip() if isinstance(value, str) else ''


def normalize_serial(value):
    """把输入规范化成 T####；不是序列号时返回空串。"""
    match = _SERIAL_RE.match(str(value or '').strip())
    if not match:
        return ''
    return f'T{int(match.group(1)):04d}'


def allocate_serial(name, folder, taken=()):
    """为一次任务创建分配新的序列号，并写入映射文件。

    不复用同名序列号：框架的 replace_task 依赖「新建路径 != 旧路径」，复用
    会让替换逻辑找不到新任务。返回 (serial, data)。
    """
    path = Path(folder) / SERIALS_NAME if folder else None
    data = {'serials': {}}
    if path is not None:
        try:
            with path.open(encoding='utf-8') as stream:
                loaded = json.load(stream)
            if isinstance(loaded, dict) and isinstance(loaded.get('serials'), dict):
                data = {'serials': loaded['serials']}
        except (OSError, ValueError):
            pass

    serials = data['serials']
    used = {normalize_serial(key) for key in serials}
    for candidate in taken or ():
        serial = normalize_serial(candidate)
        if serial:
            used.add(serial)

    number = 1
    while f'T{number:04d}' in used:
        number += 1
    serial = f'T{number:04d}'
    serials[serial] = {'name': str(name or '').strip()}

    if path is not None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + '.tmp')
            with tmp.open('w', encoding='utf-8') as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except OSError:
            pass
    return serial, data


def serial_from_path(path):
    """从缓存路径的末段取出序列号；不是序列号时返回空串。"""
    leaf = str(path or '').rsplit('\\', 1)[-1]
    return normalize_serial(leaf)
