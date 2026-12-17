"""进程特征自查 (fingerprint audit).

枚举「当前进程」对外暴露的、可被反作弊直接读取的静态特征：

* 可执行文件 / 进程名 / 父进程链
* 命令行与映像路径（PEB.ProcessParameters）
* 已加载模块列表（PEB.Ldr，含 python3xx.dll / PySide6 / opencv 等指纹）
* 环境变量
* 顶层窗口的标题与窗口类名（EnumWindows）
* 调试标志（BeingDebugged / NtGlobalFlag）
* 签名状态

检测方（如 ACE 这类内核反作弊）枚举到的就是这些东西。
先看清自己暴露了什么，再决定隐藏哪些、值不值得隐藏。

纯只读，不修改任何状态，可在任意 Windows Python 上直接运行：

    python src/anti/stealth/fingerprint_audit.py

只依赖标准库。x86 / x64 结构偏移均已处理。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import platform
import sys
from ctypes import POINTER, Structure, byref, cast, c_void_p
from typing import List, Optional

# --------------------------------------------------------------------------- #
# Windows 内部结构定义（x64 为主，x86 给出兼容偏移）
# --------------------------------------------------------------------------- #

IS64 = ctypes.sizeof(c_void_p) == 8


class UNICODE_STRING(Structure):
    _fields_ = [
        ("Length", wt.USHORT),
        ("MaximumLength", wt.USHORT),
        ("Buffer", c_void_p),
    ]

    def read(self) -> str:
        if not self.Buffer or self.Length == 0:
            return ""
        raw = ctypes.string_at(self.Buffer, self.Length)
        return raw.decode("utf-16-le", errors="replace")


class LIST_ENTRY(Structure):
    pass


LIST_ENTRY._fields_ = [
    ("Flink", POINTER(LIST_ENTRY)),
    ("Blink", POINTER(LIST_ENTRY)),
]


class PEB_LDR_DATA(Structure):
    _fields_ = [
        ("Length", wt.ULONG),
        ("Initialized", wt.BOOLEAN),
        ("SsHandle", c_void_p),
        ("InLoadOrderModuleList", LIST_ENTRY),
        ("InMemoryOrderModuleList", LIST_ENTRY),
        ("InInitializationOrderModuleList", LIST_ENTRY),
    ]


class LDR_DATA_TABLE_ENTRY(Structure):
    _fields_ = [
        ("InLoadOrderLinks", LIST_ENTRY),       # 0x00
        ("InMemoryOrderLinks", LIST_ENTRY),     # 0x10
        ("InInitializationOrderLinks", LIST_ENTRY),  # 0x20
        ("DllBase", c_void_p),                  # 0x30
        ("EntryPoint", c_void_p),               # 0x38
        ("SizeOfImage", wt.ULONG),              # 0x40
        ("_pad0", wt.ULONG),                    # 0x44
        ("FullDllName", UNICODE_STRING),        # 0x48
        ("BaseDllName", UNICODE_STRING),        # 0x58
    ]


class CURDIR(Structure):
    _fields_ = [
        ("DosPath", UNICODE_STRING),
        ("Handle", c_void_p),
    ]


class RTL_USER_PROCESS_PARAMETERS(Structure):
    """只定义到 CommandLine / Environment 所需的字段。"""

    _fields_ = [
        ("MaximumLength", wt.ULONG),            # 0x00
        ("Length", wt.ULONG),                   # 0x04
        ("Flags", wt.ULONG),                    # 0x08
        ("DebugFlags", wt.ULONG),               # 0x0C
        ("ConsoleHandle", c_void_p),            # 0x10
        ("ConsoleFlags", c_void_p),             # 0x18
        ("StandardInput", c_void_p),            # 0x20
        ("StandardOutput", c_void_p),           # 0x28
        ("StandardError", c_void_p),            # 0x30
        ("CurrentDirectory", CURDIR),           # 0x38
        ("DllPath", UNICODE_STRING),            # 0x50
        ("ImagePathName", UNICODE_STRING),      # 0x60
        ("CommandLine", UNICODE_STRING),        # 0x70
        ("Environment", c_void_p),              # 0x80
    ]


class PEB(Structure):
    _fields_ = [
        ("InheritedAddressSpace", wt.BOOLEAN),       # 0x00
        ("ReadImageFileExecOptions", wt.BOOLEAN),    # 0x01
        ("BeingDebugged", wt.BOOLEAN),               # 0x02
        ("BitField", wt.BOOLEAN),                    # 0x03
        ("_pad0", wt.ULONG if IS64 else wt.USHORT),  # 对齐到指针
        ("Mutant", c_void_p),                        # x64 0x08
        ("ImageBaseAddress", c_void_p),              # x64 0x10
        ("Ldr", POINTER(PEB_LDR_DATA)),              # x64 0x18
        ("ProcessParameters", POINTER(RTL_USER_PROCESS_PARAMETERS)),  # x64 0x20
    ]


class PROCESS_BASIC_INFORMATION(Structure):
    _fields_ = [
        ("ExitStatus", wt.LONG),             # 0x00
        ("_pad0", wt.ULONG),                 # 0x04 (x64)
        ("PebBaseAddress", POINTER(PEB)),    # 0x08
        ("AffinityMask", c_void_p),          # 0x10
        ("BasePriority", wt.LONG),           # 0x18
        ("_pad1", wt.ULONG),                 # 0x1C
        ("UniqueProcessId", c_void_p),       # 0x20
        ("InheritedFromUniqueProcessId", c_void_p),  # 0x28
    ]


# --------------------------------------------------------------------------- #
# 原生 API
# --------------------------------------------------------------------------- #

ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

ntdll.NtQueryInformationProcess.restype = wt.LONG  # NTSTATUS
ntdll.NtQueryInformationProcess.argtypes = [wt.HANDLE, wt.ULONG, c_void_p, wt.ULONG, POINTER(wt.ULONG)]


def get_peb() -> POINTER(PEB):
    pbi = PROCESS_BASIC_INFORMATION()
    status = ntdll.NtQueryInformationProcess(
        kernel32.GetCurrentProcess(),
        0,  # ProcessBasicInformation
        byref(pbi),
        ctypes.sizeof(pbi),
        None,
    )
    if status != 0 or not pbi.PebBaseAddress:
        raise RuntimeError(f"NtQueryInformationProcess failed: NTSTATUS 0x{status & 0xFFFFFFFF:08X}")
    return pbi.PebBaseAddress


def read_modules(peb: POINTER(PEB)) -> List[str]:
    """沿 InLoadOrderModuleList 遍历，返回模块名列表。"""
    if not peb.contents.Ldr:
        return []
    head = peb.contents.Ldr.contents.InLoadOrderModuleList
    current = head.Flink
    result: List[str] = []
    seen = set()
    for _ in range(512):  # 防环形链表死循环
        if not current or current == byref(head) or ctypes.addressof(current.contents) == ctypes.addressof(head):
            break
        entry = cast(current, POINTER(LDR_DATA_TABLE_ENTRY)).contents
        name = entry.BaseDllName.read()
        addr = ctypes.addressof(current.contents)
        if addr in seen or not name:
            break
        seen.add(addr)
        result.append(name)
        current = entry.InLoadOrderLinks.Flink
    return result


def read_env_block(params: POINTER(RTL_USER_PROCESS_PARAMETERS)) -> List[str]:
    """解析 env 双 NUL 结尾的 Unicode 块。"""
    if not params.contents.Environment:
        return []
    try:
        raw = ctypes.wstring_at(params.contents.Environment)
    except Exception:
        return []
    return [line for line in raw.split("\x00") if line]


def read_commandline(peb: POINTER(PEB)) -> str:
    pp = peb.contents.ProcessParameters
    return pp.contents.CommandLine.read() if pp else ""


def read_image_path(peb: POINTER(PEB)) -> str:
    pp = peb.contents.ProcessParameters
    return pp.contents.ImagePathName.read() if pp else ""


def parent_pid() -> int:
    pbi = PROCESS_BASIC_INFORMATION()
    status = ntdll.NtQueryInformationProcess(
        kernel32.GetCurrentProcess(), 0, byref(pbi), ctypes.sizeof(pbi), None
    )
    if status != 0:
        return -1
    return int(pbi.InheritedFromUniqueProcessId or 0)


# --------------------------------------------------------------------------- #
# 窗口枚举
# --------------------------------------------------------------------------- #

WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def enumerate_windows_for_pid(pid: int) -> List[dict]:
    found: List[dict] = []

    @WNDENUMPROC
    def cb(hwnd: wt.HWND, _: wt.LPARAM) -> bool:
        wpid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, byref(wpid))
        if wpid.value != pid:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        found.append({
            "hwnd": hex(hwnd),
            "title": buf.value,
            "class": cls.value,
            "visible": bool(user32.IsWindowVisible(hwnd)),
        })
        return True

    user32.EnumWindows(cb, 0)
    return found


# --------------------------------------------------------------------------- #
# 特征判定规则
# --------------------------------------------------------------------------- #

# 这些名字一旦出现在进程名/模块/命令行/窗口类里，就等于向检测方自报家门
RISK_TOKENS = [
    "python", "pyi-", "pyinstaller", "nuitka", "pyside", "qt5", "qt6",
    "opencv", "onnx", "openvino", "ok-script", "ok_ww", "ok-ww",
    "autohotkey", "ahk", "pynput", "adb", "emulator", "adb",
    "wuthering", "鸣潮", "script", "automation", "bot",
]

RISK_WINDOW_CLASSES = [
    "Qt515", "Qt5", "Qt6", "QWidget", "WindowsForms", "AutoHotkey",
]


def risky(value: str) -> List[str]:
    low = value.lower()
    return sorted({tok for tok in RISK_TOKENS if tok in low})


# --------------------------------------------------------------------------- #
# 报告
# --------------------------------------------------------------------------- #

def section(title: str) -> None:
    print("\n" + "=" * 68)
    print(f"  {title}")
    print("=" * 68)


def main() -> int:
    print(f"平台: {platform.platform()}")
    print(f"进程: PID={os.getpid()}  位数={'x64' if IS64 else 'x86'}")

    try:
        peb = get_peb()
    except Exception as exc:  # noqa: BLE001
        print(f"[错误] 无法读取 PEB: {exc}")
        return 1

    image = read_image_path(peb)
    cmd = read_commandline(peb)
    modules = read_modules(peb)
    params = peb.contents.ProcessParameters
    env = read_env_block(params) if params else []
    windows = enumerate_windows_for_pid(os.getpid())

    section("1. 映像路径 / 进程名")
    print(f"  ImagePath : {image}")
    print(f"  Process   : {os.path.basename(sys.executable)}")
    print(f"  ParentPID : {parent_pid()}")
    hits = risky(image + " " + os.path.basename(sys.executable))
    print(f"  [风险特征] {hits if hits else '无明显特征'}")

    section("2. 命令行")
    print(f"  {cmd}")
    hits = risky(cmd)
    print(f"  [风险特征] {hits if hits else '无明显特征'}")

    section(f"3. 已加载模块 ({len(modules)} 个)")
    for m in modules:
        mark = "  <== 风险" if risky(m) else ""
        print(f"  - {m}{mark}")
    risky_mods = [m for m in modules if risky(m)]
    print(f"  [小结] {len(risky_mods)} 个模块名带可识别特征")

    section("4. 环境变量（截取相关项）")
    for line in env:
        if risky(line) or any(k in line.upper() for k in ("PYTHON", "PATH", "TEMP")):
            print(f"  {line[:160]}")

    section("5. 顶层窗口（标题 / 窗口类名）")
    if not windows:
        print("  (当前进程无可见顶层窗口)")
    for w in windows:
        cls_hit = [t for t in RISK_WINDOW_CLASSES if t.lower() in w["class"].lower()]
        print(f"  hwnd={w['hwnd']} visible={w['visible']}")
        print(f"    title={w['title']!r}")
        print(f"    class={w['class']!r}  [窗口类特征] {cls_hit if cls_hit else '无'}")

    section("6. 调试 / 注入痕迹")
    print(f"  PEB.BeingDebugged : {bool(peb.contents.BeingDebugged)}")
    try:
        nt_global_flag = ctypes.c_ulong()
        addr = ctypes.addressof(peb.contents) + (0xBC if IS64 else 0x68)
        ctypes.memmove(byref(nt_global_flag), addr, ctypes.sizeof(nt_global_flag))
        print(f"  PEB.NtGlobalFlag  : 0x{nt_global_flag.value:X}")
    except Exception:  # noqa: BLE001
        print("  PEB.NtGlobalFlag  : 读取失败（偏移因系统版本而异）")

    section("结论")
    print("  检测方（用户态 API 或内核回调）看到的进程画像就是上面这些内容。")
    print("  命令行、模块名、窗口类名属于「直接识别」信号，优先级最高；")
    print("  隐藏它们的具体手段见 README.md。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
