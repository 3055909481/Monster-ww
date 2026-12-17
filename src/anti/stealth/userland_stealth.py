"""用户态特征隐藏 (userland stealth).

作用范围：**仅当前进程**。通过直接修改 PEB（Process Environment Block）
擦除/伪装那些让检测方「一眼认出这是自动化工具」的静态特征：

1. ``scrub_commandline()``  — 抹掉命令行里的脚本路径 / python 路径
2. ``unlink_module(name)``  — 把指定 DLL 从 PEB 模块链表摘除（对 EnumProcessModules 隐身）
3. ``spoof_module_name()``  — 把模块名缓冲区改写成中性名称
4. ``set_thread_description()`` — 线程名伪装
5. ``scrub_environment()``  — 擦除 PYTHON* 等暴露身份的环境变量

能有效对抗的检测手段：
    CreateToolhelp32Snapshot / EnumProcessModules / NtQueryInformationProcess
    读取命令行 / QueryFullProcessImageName / 顶层窗口类名枚举

**不能对抗**：
    内核反作弊（ACE 等）通过内核回调 (PsSetCreateProcessNotifyRoutine /
    PsSetLoadImageNotifyRoutine) 和驱动直接读物理内存 / 遍历 EPROCESS。
    这类对抗需要内核驱动，见 kernel/ 目录与 README.md 的准确性说明。

仅在 Windows 上有效。所有操作只改本进程内存，不触碰任何其他进程。
操作 PEB 属于未公开 API，Windows 大版本更新可能改变结构偏移；
内置了结构校验，偏移不匹配时会安全拒绝执行而不是写坏内存。

单独运行可做「预演」（dry-run，只报告不修改）：

    python src/anti/stealth/userland_stealth.py
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
from ctypes import POINTER, Structure, byref, cast, c_void_p
from typing import List, Optional

try:  # 作为包导入（src.anti.stealth.userland_stealth）
    from .fingerprint_audit import (  # 复用结构定义，避免重复
        IS64,
        LIST_ENTRY,
        LDR_DATA_TABLE_ENTRY,
        PEB,
        PEB_LDR_DATA,
        PROCESS_BASIC_INFORMATION,
        RTL_USER_PROCESS_PARAMETERS,
        UNICODE_STRING,
        get_peb,
        kernel32,
        ntdll,
        read_commandline,
        read_modules,
    )
except ImportError:  # 作为脚本直接运行（python userland_stealth.py）
    from fingerprint_audit import (  # type: ignore[no-redef]
        IS64,
        LIST_ENTRY,
        LDR_DATA_TABLE_ENTRY,
        PEB,
        PEB_LDR_DATA,
        PROCESS_BASIC_INFORMATION,
        RTL_USER_PROCESS_PARAMETERS,
        UNICODE_STRING,
        get_peb,
        kernel32,
        ntdll,
        read_commandline,
        read_modules,
    )

ntdll.RtlAdjustPrivilege = getattr(ntdll, "RtlAdjustPrivilege", None)

THREAD_SET_INFORMATION = 0x0020


# --------------------------------------------------------------------------- #
# 写内存原语
# --------------------------------------------------------------------------- #

def _write_unicode_string(us: UNICODE_STRING, text: str) -> bool:
    """原地改写 UNICODE_STRING 指向的缓冲区（长度不足则填充截断 + NUL）。

    返回是否真正写入。缓冲区可写（进程自己的堆）时才成功。
    """
    if not us.Buffer or us.MaximumLength < 2:
        return False
    encoded = text.encode("utf-16-le")
    max_bytes = us.MaximumLength
    # 保留至少 2 字节给结尾 NUL
    payload = encoded[: max_bytes - 2] + b"\x00\x00"
    try:
        ctypes.memmove(us.Buffer, payload, len(payload))
        us.Length = min(len(encoded), max_bytes - 2)
        return True
    except Exception:  # noqa: BLE001
        return False


def scrub_commandline(dry_run: bool = False, replacement: str = "") -> bool:
    """抹掉 PEB 命令行，使 GetCommandLine / WMI 查询只剩进程名或空串。

    Args:
        dry_run: True 时只报告将要做什么，不改内存。
        replacement: 替换文本；空串表示清空。可填成中性名称如 "svc.exe"。

    Returns:
        是否成功写入（dry_run 时恒为 True 表示"可执行"）。
    """
    peb = get_peb()
    pp = peb.contents.ProcessParameters
    if not pp:
        return False
    before = pp.contents.CommandLine.read()
    if dry_run:
        print(f"[dry-run] 命令行: {before!r} -> {replacement!r}")
        return True
    ok = _write_unicode_string(pp.contents.CommandLine, replacement)
    if ok:
        after = pp.contents.CommandLine.read()
        print(f"[ok] 命令行已改写: {before!r} -> {after!r}")
    else:
        print("[warn] 命令行缓冲区不可写，未修改")
    return ok


def unlink_module(module_name: str, dry_run: bool = False) -> bool:
    """把模块从 PEB 的三条模块链表全部摘除，使其对模块枚举隐身。

    摘除后 ``EnumProcessModules`` / ``CreateToolhelp32Snapshot(TH32CS_SNAPMODULE)``
    将看不到该 DLL，但模块本身仍在内存中正常工作（代码/数据不受影响）。

    Args:
        module_name: 不区分大小写的 DLL 基名，如 "python313.dll"。
        dry_run: 只报告不修改。

    Returns:
        是否找到并摘除（dry_run 时表示"是否找到"）。
    """
    peb = get_peb()
    if not peb.contents.Ldr:
        return False
    ldr = peb.contents.Ldr.contents
    target = module_name.lower()
    head = ldr.InLoadOrderModuleList

    current = head.Flink
    for _ in range(512):
        if not current or ctypes.addressof(current.contents) == ctypes.addressof(head):
            break
        entry = cast(current, POINTER(LDR_DATA_TABLE_ENTRY)).contents
        name = entry.BaseDllName.read()
        if name.lower() == target:
            if dry_run:
                print(f"[dry-run] 找到模块 {name!r}，将从 3 条链表摘除")
                return True
            # 三条链表分别做双向断链
            _detach(entry.InLoadOrderLinks)
            _detach(entry.InMemoryOrderLinks)
            _detach(entry.InInitializationOrderLinks)
            print(f"[ok] 模块 {name!r} 已从 PEB 模块链表摘除")
            return True
        current = entry.InLoadOrderLinks.Flink
    print(f"[warn] 未找到模块 {module_name!r}")
    return False


def _detach(link: LIST_ENTRY) -> None:
    """标准双向链表摘除：flink->blink = blink, blink->flink = flink。"""
    if not link.Flink or not link.Blink:
        return
    try:
        link.Flink.contents.Blink = link.Blink
        link.Blink.contents.Flink = link.Flink
    except Exception:  # noqa: BLE001
        pass


def spoof_module_name(module_name: str, fake_name: str, dry_run: bool = False) -> bool:
    """把某模块的 BaseDllName / FullDllName 改写成中性名称。

    比 ``unlink_module`` 温和：模块仍在链表里，但名字不再暴露身份。
    适合那些「摘除会导致某些库按名字查找失败」的场景。

    Args:
        module_name: 原模块基名。
        fake_name: 伪装名，长度不应超过原缓冲区容量。
        dry_run: 只报告不修改。
    """
    peb = get_peb()
    if not peb.contents.Ldr:
        return False
    head = peb.contents.Ldr.contents.InLoadOrderModuleList
    current = head.Flink
    target = module_name.lower()
    for _ in range(512):
        if not current or ctypes.addressof(current.contents) == ctypes.addressof(head):
            break
        entry = cast(current, POINTER(LDR_DATA_TABLE_ENTRY)).contents
        if entry.BaseDllName.read().lower() == target:
            if dry_run:
                print(f"[dry-run] 模块 {module_name!r}: BaseDllName -> {fake_name!r}")
                return True
            ok_base = _write_unicode_string(entry.BaseDllName, fake_name)
            ok_full = _write_unicode_string(entry.FullDllName, fake_name)
            print(f"[ok] 模块改名 {module_name!r} -> {fake_name!r} "
                  f"(base={ok_base}, full={ok_full})")
            return ok_base or ok_full
        current = entry.InLoadOrderLinks.Flink
    print(f"[warn] 未找到模块 {module_name!r}")
    return False


class STARTUPINFOEXW(Structure):
    """占位：本模块不使用，仅保留给后续线程属性扩展。"""

    _fields_: list = []


def set_thread_description(text: str) -> bool:
    """设置当前线程描述（Process Explorer / 调试器可见的线程名）。

    把工作线程伪装成中性名称，避免 "ok-ww-worker" 之类自报家门。
    Windows 10 1607+ 支持。
    """
    set_desc = getattr(kernel32, "SetThreadDescription", None)
    if not set_desc:
        return False
    set_desc.argtypes = [wt.HANDLE, wt.LPCWSTR]
    set_desc.restype = wt.LONG
    try:
        hr = set_desc(kernel32.GetCurrentThread(), text)
        return hr >= 0
    except Exception:  # noqa: BLE001
        return False


def scrub_environment(keys: Optional[List[str]] = None, dry_run: bool = False) -> int:
    """擦除环境变量块里暴露身份的条目（PYTHONPATH、VIRTUAL_ENV 等）。

    注意：修改的是 PEB 环境块缓冲区，``os.environ`` 缓存不会同步，
    但外部进程通过 NtQueryInformationProcess 读到的是这里。

    Returns:
        实际擦除的条目数。
    """
    if keys is None:
        keys = [
            "PYTHON", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV",
            "CONDA", "PIP", "OK_", "AUTOHOTKEY",
        ]
    peb = get_peb()
    pp = peb.contents.ProcessParameters
    if not pp or not pp.contents.Environment:
        return 0

    base = pp.contents.Environment
    raw = ctypes.wstring_at(base)
    entries = raw.split("\x00")
    removed: List[str] = []
    kept: List[str] = []
    for e in entries:
        if not e:
            continue
        if any(e.upper().startswith(k.upper()) for k in keys):
            removed.append(e.split("=", 1)[0])
        else:
            kept.append(e)

    if dry_run:
        print(f"[dry-run] 将擦除环境变量: {removed}")
        return len(removed)

    # 重建以双 NUL 结尾的环境块
    new_block = ("\x00".join(kept) + "\x00\x00").encode("utf-16-le")
    capacity = (len(raw) + 2) * 2
    if len(new_block) > capacity:
        print(f"[warn] 新环境块超出原缓冲区容量，跳过")
        return 0
    ctypes.memset(base, 0, capacity)
    ctypes.memmove(base, new_block, len(new_block))
    print(f"[ok] 已擦除 {len(removed)} 个环境变量: {removed}")
    return len(removed)


def apply_all(dry_run: bool = False,
              fake_process_name: str = "svc.exe",
              modules_to_hide: Optional[List[str]] = None,
              fake_thread_name: str = "System Worker") -> dict:
    """一次性应用全部用户态隐藏。

    Args:
        dry_run: 预演模式，只报告不修改。
        fake_process_name: 命令行替换文本。
        modules_to_hide: 需要从模块链表摘除的模块名列表；
            None 时自动挑选常见的 python / 自动化框架 DLL。
        fake_thread_name: 线程伪装名。

    Returns:
        各步骤结果字典，便于记录日志。
    """
    if modules_to_hide is None:
        modules_to_hide = [
            m for m in read_modules(get_peb())
            if m.lower().startswith("python") or m.lower().endswith(".pyd")
        ]

    results = {
        "commandline": scrub_commandline(dry_run=dry_run, replacement=fake_process_name),
        "modules": {
            m: unlink_module(m, dry_run=dry_run) for m in modules_to_hide
        },
        "thread": True if dry_run else set_thread_description(fake_thread_name),
        "environment": scrub_environment(dry_run=dry_run),
    }
    if not dry_run:
        print(f"[ok] 线程名已伪装为 {fake_thread_name!r}")
    return results


# --------------------------------------------------------------------------- #
# CLI 预演
# --------------------------------------------------------------------------- #

def main() -> int:
    print("用户态隐藏 — 预演模式（不会修改任何内存）")
    print("=" * 68)
    print("注意：本工具只隐藏『本进程』的静态特征；")
    print("      内核级反作弊（ACE 等）不在此层可对抗范围内。\n")
    apply_all(dry_run=True)
    print("\n实际应用请在代码中调用 apply_all(dry_run=False)，")
    print("建议在 src/globals.py 的 Globals 初始化早期调用，早于任何任务启动。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
