"""守卫：日志「文件加密、软件内明文」。

覆盖：机器码派生密钥、行级加解密往返、跨机器密文不可解、
明文/损坏行降级、写入端与三个读取端 patch 都在、打包名单保留源码。
"""

import ast
import base64
import hashlib
import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import src.log_crypto as crypto  # noqa: E402

IDENTITY_SRC = (ROOT / 'src' / 'identity.py').read_text(encoding='utf-8')
FEEDBACK_SRC = (ROOT / 'src' / 'recorder' / 'feedback.py').read_text(encoding='utf-8')
SETUP_SRC = (ROOT / 'setup.py').read_text(encoding='utf-8')
SPEC_SRC = (ROOT / 'Monster-ww.spec').read_text(encoding='utf-8')


def _method(src, name):
    tree = ast.parse(src)
    return next(n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == name)


class TestLogCryptoRoundtrip(unittest.TestCase):

    def test_plaintext_and_corrupt_fall_back(self):
        self.assertEqual(crypto.decrypt_line('2026-11-28 明文旧日志'),
                         '2026-11-28 明文旧日志')
        self.assertEqual(crypto.decrypt_line('not-a-token'), 'not-a-token')
        self.assertEqual(crypto.decrypt_line(''), '')

    def test_key_is_machine_bound(self):
        """密钥必须由 MachineGuid 派生，不是固定字符串。"""
        src = (ROOT / 'src' / 'log_crypto.py').read_text(encoding='utf-8')
        self.assertIn('MachineGuid', src)
        self.assertIn('_machine_seed', src)
        self.assertIn('winreg', src)
        self.assertNotIn('_KEY_SEED', src)  # 固定的旧种子已移除

    def test_no_machine_guid_falls_back_to_fixed_key(self):
        """拿不到机器码时用固定密钥：仍加密，不降级明文。"""
        original = crypto._machine_seed
        original_cipher = crypto._CIPHER
        try:
            crypto._machine_seed = lambda: None
            crypto._CIPHER = None
            token = crypto.encrypt_line('plain line')
            self.assertNotEqual(token, 'plain line')
            self.assertEqual(crypto.decrypt_line(token), 'plain line')
        finally:
            crypto._machine_seed = original
            crypto._CIPHER = original_cipher

    def test_fallback_seed_present(self):
        src = (ROOT / 'src' / 'log_crypto.py').read_text(encoding='utf-8')
        self.assertIn('_FALLBACK_SEED', src)
        self.assertIn('_machine_seed() or _FALLBACK_SEED', src)


@unittest.skipUnless(importlib.util.find_spec('cryptography'),
                     'cryptography 未安装（CI 环境有）')
class TestLogCryptoWithFernet(unittest.TestCase):

    def setUp(self):
        # 用固定种子验证行为，与本机 MachineGuid 无关
        from cryptography.fernet import Fernet
        self.original_cipher = crypto._CIPHER
        crypto._CIPHER = Fernet(base64.urlsafe_b64encode(
            hashlib.sha256(b'test-seed').digest()))

    def tearDown(self):
        crypto._CIPHER = self.original_cipher

    def test_encrypt_decrypt_roundtrip(self):
        line = '2026-11-28 22:00:00,123 INFO monster-ww: 登录成功 账号 123****4567'
        token = crypto.encrypt_line(line)
        self.assertNotEqual(token, line)
        self.assertEqual(crypto.decrypt_line(token), line)

    def test_token_is_single_line_ascii(self):
        token = crypto.encrypt_line('INFO 一行日志')
        self.assertNotIn('\n', token)
        self.assertNotIn('\r', token)
        token.encode('ascii')  # 不抛异常

    def test_other_machine_token_not_decrypted(self):
        """用另一台机器的 key 加密的行，本机解密应原样返回（不泄露明文）。"""
        from cryptography.fernet import Fernet
        other = Fernet(base64.urlsafe_b64encode(
            hashlib.sha256(b'another-machine-guid').digest()))
        token = other.encrypt(b'foreign secret').decode('ascii')
        self.assertEqual(crypto.decrypt_line(token), token)


class TestLogCryptoPatches(unittest.TestCase):

    def test_write_handler_encrypted(self):
        src = ast.get_source_segment(IDENTITY_SRC, _method(IDENTITY_SRC, '_patch_logger_file'))
        self.assertIn('EncryptedFormatter', src)
        self.assertIn("logger_module, '_file_handler'", src)
        self.assertIn('handler.setFormatter', src)

    def test_gui_read_decrypts(self):
        src = ast.get_source_segment(IDENTITY_SRC, _method(IDENTITY_SRC, '_patch_log_page'))
        self.assertIn('decrypt_line', src)
        self.assertIn('page.LogBuffer.append', src)

    def test_feedback_read_decrypts(self):
        src = ast.get_source_segment(FEEDBACK_SRC, _method(FEEDBACK_SRC, 'log_excerpt'))
        self.assertIn('decrypt_line', src)
        # 必须在时间戳筛选之前解密，否则密文行没有时间戳会被全部丢弃
        self.assertLess(src.index('decrypt_line'), src.index('LOG_STAMP.match'))

    def test_packaging_keeps_log_crypto_as_source(self):
        self.assertIn('log_crypto.py', SETUP_SRC)
        self.assertIn('log_crypto.py', SPEC_SRC)
        self.assertIn("'src.log_crypto'", SPEC_SRC)


if __name__ == '__main__':
    unittest.main()
