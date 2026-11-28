"""日志文件加密：写入端加密落盘，读取端解密后交给 GUI / 反馈包。

设计要点
--------
* 机器绑定密钥：Fernet key 由本机 MachineGuid 派生。本机软件内明文可读，
  日志文件拷到别的电脑打不开；反馈包在本机解密后导出明文给开发者排查。
* 拿不到 MachineGuid（非 Windows / 权限受限）时回退到固定密钥，保证任何
  环境下日志文件都是密文，绝不降级为明文落盘。
* 行级 Fernet：一条日志一行密文，因此框架的按字节 offset 增量 tail、
  跨午夜轮转、备份清理都不用改。
* 兼容明文：解密失败就当明文返回，旧日志 / 外部写入的行仍可读。
"""

import base64
import hashlib
import logging
import os

_KEY_DOMAIN = b'Monster-ww/log-file/machine-bound/v1'
# 拿不到机器码时的兜底种子：仍加密，不降级明文。
_FALLBACK_SEED = b'Monster-ww/log-file/fallback/v1'
_CIPHER = None
_UNAVAILABLE = object()


def _machine_seed():
    """本机 MachineGuid（Windows 注册表），拿不到返回 None。"""
    if os.name != 'nt':
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r'SOFTWARE\Microsoft\Cryptography') as key:
            guid, _ = winreg.QueryValueEx(key, 'MachineGuid')
            return guid.encode('utf-8') if guid else None
    except Exception:
        return None


def _cipher():
    """惰性构造 Fernet；机器码拿不到时回退固定种子，缺依赖才降级明文。"""
    global _CIPHER
    if _CIPHER is _UNAVAILABLE:
        return None
    if _CIPHER is not None:
        return _CIPHER
    try:
        seed = _machine_seed() or _FALLBACK_SEED
        from cryptography.fernet import Fernet
        digest = hashlib.sha256(_KEY_DOMAIN + seed).digest()
        _CIPHER = Fernet(base64.urlsafe_b64encode(digest))
        return _CIPHER
    except Exception:
        _CIPHER = _UNAVAILABLE
        return None


def encrypt_line(plain: str) -> str:
    """把一行明文加密成单行 token；失败时原样返回明文。"""
    cipher = _cipher()
    if cipher is None:
        return plain
    try:
        token = cipher.encrypt(plain.encode('utf-8'))
        return token.decode('ascii')
    except Exception:
        return plain


def decrypt_line(line: str) -> str:
    """解密一行；非密文（旧日志/明文/跨机器拷贝/损坏）原样返回。"""
    cipher = _cipher()
    if cipher is None:
        return line
    stripped = line.strip()
    if not stripped or ' ' in stripped:
        return line
    try:
        return cipher.decrypt(stripped.encode('ascii')).decode('utf-8', errors='replace')
    except Exception:
        return line


class EncryptedFormatter(logging.Formatter):
    """只在写入文件时把整行格式化结果加密；其他 handler 不受影响。"""

    def format(self, record):
        return encrypt_line(super().format(record))
