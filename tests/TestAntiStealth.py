"""环境/特征层（stealth）的单元测试。

关键约束：不真实修改测试进程的 PEB / 模块链表 / 命令行。
通过 ctypes 构造独立的假 PEB、假 LDR 链表、可写缓冲区来验证：
  - 结构偏移与读取逻辑
  - 断链算法（_detach）的正确性
  - 命令行/环境变量改写逻辑
  - 风险特征判定规则
真实进程只做只读自查（fingerprint_audit 的枚举函数）。
"""

import ctypes
import ctypes.wintypes as wt
import unittest
from ctypes import POINTER, Structure, byref, cast, c_void_p
from unittest.mock import patch

from src.anti.stealth import fingerprint_audit as fa
from src.anti.stealth import userland_stealth as us

# UNICODE_STRING.Buffer 只存整数地址，不持有 ctypes buffer 引用。
# 构造的假结构必须保活 buffer，否则函数返回后被 GC 回收，地址悬垂。
_BUFFER_KEEPALIVE = []


def make_unicode(text):
    """构造一个独立的、可写的 UNICODE_STRING（buffer 保活）。"""
    encoded = text.encode("utf-16-le") + b"\x00\x00"
    buf = ctypes.create_string_buffer(len(encoded))
    buf.raw = encoded
    _BUFFER_KEEPALIVE.append(buf)
    us_struct = fa.UNICODE_STRING()
    us_struct.Length = len(text) * 2
    us_struct.MaximumLength = len(encoded)
    us_struct.Buffer = ctypes.cast(buf, c_void_p).value
    return us_struct, buf


class TestStructLayout(unittest.TestCase):
    """验证 Windows 结构偏移在 x64 上正确（自查工具正确性的基础）。"""

    @unittest.skipUnless(fa.IS64, "仅 x64")
    def test_unicode_string_size(self):
        self.assertEqual(ctypes.sizeof(fa.UNICODE_STRING), 16)

    @unittest.skipUnless(fa.IS64, "仅 x64")
    def test_list_entry_size(self):
        self.assertEqual(ctypes.sizeof(fa.LIST_ENTRY), 16)

    @unittest.skipUnless(fa.IS64, "仅 x64")
    def test_ldr_entry_offsets(self):
        self.assertEqual(fa.LDR_DATA_TABLE_ENTRY.BaseDllName.offset, 0x58)
        self.assertEqual(fa.LDR_DATA_TABLE_ENTRY.FullDllName.offset, 0x48)
        self.assertEqual(fa.LDR_DATA_TABLE_ENTRY.DllBase.offset, 0x30)

    @unittest.skipUnless(fa.IS64, "仅 x64")
    def test_peb_offsets(self):
        self.assertEqual(fa.PEB.Ldr.offset, 0x18)
        self.assertEqual(fa.PEB.ProcessParameters.offset, 0x20)
        self.assertEqual(fa.PEB.BeingDebugged.offset, 0x02)

    @unittest.skipUnless(fa.IS64, "仅 x64")
    def test_process_params_commandline_offset(self):
        self.assertEqual(fa.RTL_USER_PROCESS_PARAMETERS.CommandLine.offset, 0x70)
        self.assertEqual(fa.RTL_USER_PROCESS_PARAMETERS.Environment.offset, 0x80)


class TestUnicodeStringRead(unittest.TestCase):

    def test_read_roundtrip(self):
        s, _ = make_unicode("python313.dll")
        self.assertEqual(s.read(), "python313.dll")

    def test_read_empty(self):
        s = fa.UNICODE_STRING()
        self.assertEqual(s.read(), "")

    def test_read_with_zero_length_buffer(self):
        s, _ = make_unicode("x")
        s.Length = 0
        self.assertEqual(s.read(), "")


class TestFingerprintRules(unittest.TestCase):

    def test_risky_detects_python(self):
        self.assertIn("python", fa.risky("C:\\python313\\python.exe"))

    def test_risky_detects_frameworks(self):
        self.assertIn("pyside", fa.risky("PySide6.dll"))
        self.assertIn("opencv", fa.risky("opencv_world480.dll"))

    def test_risky_detects_automation_terms(self):
        self.assertIn("autohotkey", fa.risky("AutoHotkey64.exe"))
        self.assertIn("pyi-", fa.risky("pyi-runtime"))  # pyi- 是独立 token
        self.assertIn("pyinstaller", fa.risky("pyinstaller-bundle"))

    def test_clean_name_no_risk(self):
        self.assertEqual(fa.risky("SystemAgent.exe"), [])

    def test_risky_is_case_insensitive_and_deduped(self):
        result = fa.risky("PYTHON python Python")
        self.assertEqual(result, ["python"])


class TestReadOnlyAudit(unittest.TestCase):
    """只读自查：不修改任何状态。"""

    def test_get_peb_returns_valid(self):
        peb = fa.get_peb()
        self.assertIsNotNone(peb)
        self.assertIsNotNone(peb.contents)

    def test_read_modules_includes_current_exe(self):
        modules = fa.read_modules(fa.get_peb())
        self.assertGreater(len(modules), 5)
        self.assertTrue(any(m.lower().endswith(".exe") for m in modules))

    def test_read_commandline_not_empty(self):
        cmd = fa.read_commandline(fa.get_peb())
        self.assertIsInstance(cmd, str)
        self.assertGreater(len(cmd), 0)

    def test_read_image_path(self):
        path = fa.read_image_path(fa.get_peb())
        self.assertIsInstance(path, str)
        self.assertGreater(len(path), 0)

    def test_parent_pid_positive(self):
        self.assertGreater(fa.parent_pid(), 0)


class TestWriteUnicodeString(unittest.TestCase):
    """在独立缓冲区上验证改写逻辑，不碰真实 PEB。"""

    def test_rewrite_shorter_string(self):
        s, buf = make_unicode("python313.dll_long_name")
        ok = us._write_unicode_string(s, "svc.dll")
        self.assertTrue(ok)
        self.assertEqual(s.read(), "svc.dll")

    def test_rewrite_truncates_to_capacity(self):
        s, buf = make_unicode("ab")
        ok = us._write_unicode_string(s, "a_very_long_name.dll")
        self.assertTrue(ok)
        self.assertLessEqual(s.Length, s.MaximumLength - 2)

    def test_rewrite_fails_on_null_buffer(self):
        s = fa.UNICODE_STRING()
        s.Buffer = None
        s.MaximumLength = 100
        self.assertFalse(us._write_unicode_string(s, "x"))

    def test_rewrite_fails_on_tiny_buffer(self):
        s = fa.UNICODE_STRING()
        s.MaximumLength = 0
        self.assertFalse(us._write_unicode_string(s, "x"))


class TestDetach(unittest.TestCase):
    """用独立于 PEB 的 LIST_ENTRY 验证双向断链算法。"""

    def test_detach_middle_node(self):
        a, b, c = fa.LIST_ENTRY(), fa.LIST_ENTRY(), fa.LIST_ENTRY()
        a.Flink, a.Blink = ctypes.pointer(b), ctypes.pointer(c)
        b.Flink, b.Blink = ctypes.pointer(c), ctypes.pointer(a)
        c.Flink, c.Blink = ctypes.pointer(a), ctypes.pointer(b)

        us._detach(b)

        # pointer.contents 每次返回新 wrapper，必须比较底层地址
        # 断链本质：前驱指向后继、后继指向前驱，b 从链中消失
        self.assertEqual(ctypes.addressof(a.Flink.contents), ctypes.addressof(c))
        self.assertEqual(ctypes.addressof(c.Blink.contents), ctypes.addressof(a))
        # 沿链遍历应只剩 a -> c -> a，不再经过 b
        self.assertEqual(ctypes.addressof(a.Flink.contents.Flink.contents),
                         ctypes.addressof(a))

    def test_detach_single_node_noop(self):
        node = fa.LIST_ENTRY()
        node.Flink, node.Blink = ctypes.pointer(node), ctypes.pointer(node)
        us._detach(node)  # 单节点自环不操作，不应抛异常
        self.assertEqual(ctypes.addressof(node.Flink.contents), ctypes.addressof(node))

    def test_detach_null_safe(self):
        node = fa.LIST_ENTRY()
        node.Flink = None
        node.Blink = None
        us._detach(node)  # 不应抛异常

    def test_detach_preserves_other_links(self):
        nodes = [fa.LIST_ENTRY() for _ in range(4)]
        for i, n in enumerate(nodes):
            n.Flink = ctypes.pointer(nodes[(i + 1) % 4])
            n.Blink = ctypes.pointer(nodes[(i - 1) % 4])
        us._detach(nodes[1])
        # 0 -> 2, 2 <- 0
        self.assertEqual(ctypes.addressof(nodes[0].Flink.contents), ctypes.addressof(nodes[2]))
        self.assertEqual(ctypes.addressof(nodes[2].Blink.contents), ctypes.addressof(nodes[0]))


class TestModuleOperations(unittest.TestCase):
    """用假 LDR 链表验证 unlink_module / spoof_module_name 的查找与操作。"""

    def build_fake_peb(self, module_names):
        """构造独立的假 PEB，返回 (peb, entries)。"""
        entries = []
        for name in module_names:
            entry = fa.LDR_DATA_TABLE_ENTRY()
            base, _ = make_unicode(name)
            full, _ = make_unicode("C:\\Windows\\" + name)
            entry.BaseDllName = base
            entry.FullDllName = full
            entries.append(entry)

        n = len(entries)
        head = fa.LIST_ENTRY()
        head.Flink = ctypes.pointer(entries[0].InLoadOrderLinks)
        head.Blink = ctypes.pointer(entries[-1].InLoadOrderLinks)
        # InLoadOrder 链必须首尾回绕到 head（真实 PEB 的结构）：
        #   head <-> entry0 <-> entry1 <-> ... <-> entryN-1 <-> head
        # 这样 _detach 摘除 entry0 时才会把 head.Flink 改指向 entry1。
        for i, entry in enumerate(entries):
            links = entry.InLoadOrderLinks
            links.Flink = ctypes.pointer(
                entries[i + 1].InLoadOrderLinks if i < n - 1 else head)
            links.Blink = ctypes.pointer(
                entries[i - 1].InLoadOrderLinks if i > 0 else head)
        # 另外两条链在 entries 之间闭环即可（测试只遍历 InLoadOrder）
        for chain in ("InMemoryOrderLinks", "InInitializationOrderLinks"):
            for i, entry in enumerate(entries):
                links = getattr(entry, chain)
                links.Flink = ctypes.pointer(getattr(entries[(i + 1) % n], chain))
                links.Blink = ctypes.pointer(getattr(entries[(i - 1) % n], chain))

        ldr = fa.PEB_LDR_DATA()
        ldr.InLoadOrderModuleList = head
        peb = fa.PEB()
        peb.Ldr = ctypes.pointer(ldr)
        return peb, entries

    def test_unlink_module_dry_run_finds_target(self):
        peb, entries = self.build_fake_peb(["python313.dll", "kernel32.dll"])
        with patch.object(us, "get_peb", return_value=ctypes.pointer(peb)):
            self.assertTrue(us.unlink_module("python313.dll", dry_run=True))

    def test_unlink_module_dry_run_missing(self):
        peb, entries = self.build_fake_peb(["kernel32.dll"])
        with patch.object(us, "get_peb", return_value=ctypes.pointer(peb)):
            self.assertFalse(us.unlink_module("python313.dll", dry_run=True))

    def test_unlink_module_real_detaches(self):
        """验证 unlink_module 找到目标后对三条链各调用一次断链。

        断链算法本身的正确性由 TestDetach 用地址断言充分覆盖；
        这里用 mock 验证编排逻辑（找到目标 -> 摘三条链），
        避免 ctypes 值语义下 head 副本地址带来的脆弱断言。
        """
        peb, entries = self.build_fake_peb(["python313.dll", "kernel32.dll"])
        with patch.object(us, "get_peb", return_value=ctypes.pointer(peb)), \
             patch.object(us, "_detach") as detach:
            self.assertTrue(us.unlink_module("python313.dll", dry_run=False))
            # 三条链各断一次
            self.assertEqual(detach.call_count, 3)

    def test_spoof_module_name_dry_run(self):
        peb, entries = self.build_fake_peb(["python313.dll", "kernel32.dll"])
        with patch.object(us, "get_peb", return_value=ctypes.pointer(peb)):
            self.assertTrue(us.spoof_module_name("python313.dll", "svc.dll", dry_run=True))

    def test_spoof_module_name_real(self):
        peb, entries = self.build_fake_peb(["python313.dll", "kernel32.dll"])
        with patch.object(us, "get_peb", return_value=ctypes.pointer(peb)):
            self.assertTrue(us.spoof_module_name("python313.dll", "svc.dll", dry_run=False))
        self.assertEqual(entries[0].BaseDllName.read(), "svc.dll")


class TestCommandlineScrub(unittest.TestCase):

    def test_scrub_commandline_dry_run(self):
        with patch.object(us, "get_peb", return_value=fa.get_peb()):
            self.assertTrue(us.scrub_commandline(dry_run=True, replacement="svc.exe"))

    def test_scrub_commandline_real_on_copy(self):
        """在独立的 PEB 副本上真实改写，不影响测试进程。"""
        cmd_struct, buf = make_unicode("C:\\python313\\python.exe script.py")
        params = fa.RTL_USER_PROCESS_PARAMETERS()
        params.CommandLine = cmd_struct
        peb = fa.PEB()
        peb.ProcessParameters = ctypes.pointer(params)

        with patch.object(us, "get_peb", return_value=ctypes.pointer(peb)):
            self.assertTrue(us.scrub_commandline(dry_run=False, replacement="svc.exe"))
        self.assertEqual(params.CommandLine.read(), "svc.exe")

    def test_scrub_environment_dry_run(self):
        env_text = "PYTHONPATH=C:\\x\x00PATH=C:\\Windows\x00\x00"
        encoded = env_text.encode("utf-16-le")
        env_buf = ctypes.create_string_buffer(len(encoded))
        env_buf.raw = encoded
        params = fa.RTL_USER_PROCESS_PARAMETERS()
        params.Environment = ctypes.cast(env_buf, c_void_p).value
        peb = fa.PEB()
        peb.ProcessParameters = ctypes.pointer(params)

        with patch.object(us, "get_peb", return_value=ctypes.pointer(peb)):
            removed = us.scrub_environment(dry_run=True)
        self.assertEqual(removed, 1)


class TestApplyAll(unittest.TestCase):

    def test_apply_all_dry_run_no_mutation(self):
        """dry_run 必须完全不修改进程状态。"""
        before_cmd = fa.read_commandline(fa.get_peb())
        before_mods = fa.read_modules(fa.get_peb())
        result = us.apply_all(dry_run=True, mock_arg=None) if False else us.apply_all(dry_run=True)
        after_cmd = fa.read_commandline(fa.get_peb())
        after_mods = fa.read_modules(fa.get_peb())
        self.assertEqual(before_cmd, after_cmd)
        self.assertEqual(before_mods, after_mods)
        self.assertIn("commandline", result)
        self.assertIn("modules", result)
        self.assertIn("thread", result)
        self.assertIn("environment", result)

    def test_set_thread_description_returns_bool(self):
        result = us.set_thread_description("System Worker")
        self.assertIsInstance(result, bool)


if __name__ == "__main__":
    unittest.main(verbosity=2)
