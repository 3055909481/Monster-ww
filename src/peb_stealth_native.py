"""Windows low-level primitives: PEB scrubbing, module unlinking, syscall stubs.

Ported from the community shadow-runtime implementation (AGPL-3.0); the
upstream structure was originally derived from the ``OKWW-GB`` stealthfw
work (``luisy686/OKWW-GB``, ``Moore-king/OKWW-GB``). Used here only for the
opt-in ``PEB Scrubbing And Module Unlinking`` layer; every call is wrapped so
a failure degrades to a sentinel instead of raising.

Design rules:
* every Windows API call sits inside ``try``; failures return empty/False;
* PEB rewrites touch only this process; module unlinking records the
  original links so :func:`restore` can put them back;
* syscall stubs are x64 only; on other architectures the callers fall back
  to the normal export.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import struct
import sys

IS_WINDOWS = sys.platform == 'win32'

if IS_WINDOWS:
    _k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _ntdll = ctypes.WinDLL('ntdll', use_last_error=True)
else:  # pragma: no cover - importable on non-Windows for tests
    _k32 = None
    _ntdll = None

_ULONG_PTR = ctypes.c_size_t
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_BASIC_INFORMATION = 0


# ---------------------------------------------------------------------------
# Structures (x64 layout; ctypes handles alignment)
# ---------------------------------------------------------------------------
class UNICODE_STRING(ctypes.Structure):
    _fields_ = [('Length', wt.USHORT), ('MaximumLength', wt.USHORT),
                ('Buffer', ctypes.c_void_p)]


class CURDIR(ctypes.Structure):
    _fields_ = [('DosPath', UNICODE_STRING), ('Handle', ctypes.c_void_p)]


class RTL_USER_PROCESS_PARAMETERS(ctypes.Structure):
    _fields_ = [
        ('MaximumLength', wt.ULONG), ('Length', wt.ULONG),
        ('Flags', wt.ULONG), ('DebugFlags', wt.ULONG),
        ('ConsoleHandle', ctypes.c_void_p), ('ConsoleFlags', wt.ULONG),
        ('_pad0', wt.ULONG),
        ('StandardInput', ctypes.c_void_p), ('StandardOutput', ctypes.c_void_p),
        ('StandardError', ctypes.c_void_p),
        ('CurrentDirectory', CURDIR),
        ('DllPath', UNICODE_STRING), ('ImagePathName', UNICODE_STRING),
        ('CommandLine', UNICODE_STRING), ('Environment', ctypes.c_void_p),
    ]


class LIST_ENTRY(ctypes.Structure):
    _fields_ = [('Flink', ctypes.c_void_p), ('Blink', ctypes.c_void_p)]


class PEB_LDR_DATA(ctypes.Structure):
    _fields_ = [
        ('Length', wt.ULONG), ('Initialized', ctypes.c_ubyte),
        ('_pad', ctypes.c_ubyte * 3), ('SsHandle', ctypes.c_void_p),
        ('InLoadOrderModuleList', LIST_ENTRY),
        ('InMemoryOrderModuleList', LIST_ENTRY),
        ('InInitializationOrderModuleList', LIST_ENTRY),
    ]


class LDR_DATA_TABLE_ENTRY(ctypes.Structure):
    _fields_ = [
        ('InLoadOrderLinks', LIST_ENTRY),
        ('InMemoryOrderLinks', LIST_ENTRY),
        ('InInitializationOrderLinks', LIST_ENTRY),
        ('DllBase', ctypes.c_void_p), ('EntryPoint', ctypes.c_void_p),
        ('SizeOfImage', wt.ULONG), ('_pad', wt.ULONG),
        ('FullDllName', UNICODE_STRING), ('BaseDllName', UNICODE_STRING),
    ]


class PEB(ctypes.Structure):
    """x64 PEB head (fields past ProcessParameters are not needed)."""
    _fields_ = [
        ('InheritedAddressSpace', ctypes.c_ubyte),
        ('ReadImageFileExecOptions', ctypes.c_ubyte),
        ('BeingDebugged', ctypes.c_ubyte),
        ('BitField', ctypes.c_ubyte),
        ('Mutant', ctypes.c_void_p),
        ('ImageBaseAddress', ctypes.c_void_p),
        ('Ldr', ctypes.c_void_p),
        ('ProcessParameters', ctypes.c_void_p),
    ]


class PROCESS_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ('ExitStatus', ctypes.c_long), ('PebBaseAddress', ctypes.c_void_p),
        ('AffinityMask', ctypes.c_void_p), ('BasePriority', ctypes.c_long),
        ('UniqueProcessId', ctypes.c_void_p),
        ('InheritedFromUniqueProcessId', ctypes.c_void_p),
    ]


# ---------------------------------------------------------------------------
# PEB access
# ---------------------------------------------------------------------------
def _bind_nt():
    if not IS_WINDOWS:
        return
    _ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    _ntdll.NtQueryInformationProcess.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]


_bind_nt()


def peb_address() -> int:
    if not IS_WINDOWS:
        return 0
    info = PROCESS_BASIC_INFORMATION()
    status = _ntdll.NtQueryInformationProcess(
        ctypes.c_void_p(-1), _PROCESS_BASIC_INFORMATION,
        ctypes.byref(info), ctypes.sizeof(info), None)
    if status != 0 or not info.PebBaseAddress:
        return 0
    return int(info.PebBaseAddress)


def process_parameters():
    address = peb_address()
    if not address:
        raise OSError('PEB unavailable')
    params = PEB.from_address(address).ProcessParameters
    if not params:
        raise OSError('ProcessParameters is null')
    return RTL_USER_PROCESS_PARAMETERS.from_address(int(params))


def _read_unicode(value: UNICODE_STRING) -> str:
    if not value.Buffer or not value.Length:
        return ''
    try:
        return ctypes.wstring_at(ctypes.c_void_p(value.Buffer), value.Length // 2)
    except Exception:
        return ''


def _write_unicode(value: UNICODE_STRING, text: str) -> bool:
    """Overwrite the UNICODE_STRING buffer in place, never growing it."""
    if not value.Buffer or not value.MaximumLength:
        return False
    encoded = (text or '').encode('utf-16-le', 'ignore') + b'\x00\x00'
    capacity = int(value.MaximumLength)
    if len(encoded) > capacity:
        encoded = encoded[:capacity & ~1]
    if len(encoded) < 2:
        return False
    ctypes.memmove(ctypes.c_void_p(value.Buffer), encoded, len(encoded))
    value.Length = len(encoded) - 2
    return True


def command_line() -> str:
    try:
        return _read_unicode(process_parameters().CommandLine)
    except Exception:
        return ''


def set_command_line(text: str) -> bool:
    try:
        return _write_unicode(process_parameters().CommandLine, text)
    except Exception:
        return False


def current_directory() -> str:
    try:
        return _read_unicode(process_parameters().CurrentDirectory.DosPath)
    except Exception:
        return ''


def set_current_directory(path: str) -> bool:
    try:
        return _write_unicode(process_parameters().CurrentDirectory.DosPath, path)
    except Exception:
        return False


def environment_entries() -> list[tuple[int, str, str]]:
    """Read the PEB environment block as [(byte_offset, name, value)]."""
    if not IS_WINDOWS:
        return []
    try:
        base = int(process_parameters().Environment or 0)
    except Exception:
        return []
    if not base:
        return []
    raw = bytearray()
    for offset in range(0, 0x20000, 0x100):
        try:
            chunk = ctypes.string_at(ctypes.c_void_p(base + offset), 0x100)
        except OSError:
            break
        raw.extend(chunk)
        if raw.endswith(b'\x00\x00\x00\x00'):
            break
    total = len(raw) // 2
    entries: list[tuple[int, str, str]] = []
    cursor = 0
    while cursor < total:
        end = cursor
        while end < total and raw[end * 2:end * 2 + 2] != b'\x00\x00':
            end += 1
        if end == cursor:
            break
        chunk = bytes(raw[cursor * 2:end * 2]).decode('utf-16-le', 'ignore')
        name, sep, value = chunk.partition('=')
        if sep:
            entries.append((cursor * 2, name, value))
        cursor = end + 1
    return entries


def _heap_alloc(size: int) -> int:
    if not IS_WINDOWS:
        return 0
    try:
        _k32.GetProcessHeap.restype = ctypes.c_void_p
        _ntdll.RtlAllocateHeap.restype = ctypes.c_void_p
        _ntdll.RtlAllocateHeap.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_size_t]
        heap = _k32.GetProcessHeap()
        return int(_ntdll.RtlAllocateHeap(ctypes.c_void_p(heap), 0, size) or 0)
    except Exception:
        return 0


def rebuild_environment(entries: list[tuple[int, str, str]]) -> bool:
    """Point PEB Environment at a freshly allocated heap copy.

    The old block is deliberately leaked: msvcrt._environ and C extensions
    still hold a pointer to it.
    """
    if not IS_WINDOWS or not entries:
        return False
    payload = bytearray()
    for _offset, name, value in entries:
        payload += f'{name}={value}'.encode('utf-16-le') + b'\x00\x00'
    payload += b'\x00\x00'
    address = _heap_alloc(len(payload) + 0x10)
    if not address:
        return False
    try:
        ctypes.memmove(ctypes.c_void_p(address), bytes(payload), len(payload))
        params = process_parameters()
        params.Environment = ctypes.c_void_p(address)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Module-list unlink / restore
# ---------------------------------------------------------------------------
def iter_modules():
    try:
        address = peb_address()
        if not address:
            return
        header = PEB.from_address(address).Ldr
        if not header:
            return
        data = PEB_LDR_DATA.from_address(int(header))
        head = int(header) + PEB_LDR_DATA.InLoadOrderModuleList.offset
        current = int(data.InLoadOrderModuleList.Flink or 0)
        seen = set()
        while current and current != head and current not in seen:
            seen.add(current)
            entry = LDR_DATA_TABLE_ENTRY.from_address(current)
            try:
                yield (_read_unicode(entry.BaseDllName),
                       _read_unicode(entry.FullDllName), current)
            except Exception:
                pass
            current = int(entry.InLoadOrderLinks.Flink or 0)
    except Exception:
        return


def _unlink(entry_address: int):
    forward = ctypes.c_void_p.from_address(entry_address).value
    backward = ctypes.c_void_p.from_address(
        entry_address + ctypes.sizeof(ctypes.c_void_p)).value
    ctypes.c_void_p.from_address(
        forward + ctypes.sizeof(ctypes.c_void_p)).value = backward
    ctypes.c_void_p.from_address(backward).value = forward
    return forward, backward


def _relink(entry_address: int, forward: int, backward: int) -> None:
    ctypes.c_void_p.from_address(
        forward + ctypes.sizeof(ctypes.c_void_p)).value = entry_address
    ctypes.c_void_p.from_address(backward).value = entry_address
    ctypes.c_void_p.from_address(entry_address).value = forward
    ctypes.c_void_p.from_address(
        entry_address + ctypes.sizeof(ctypes.c_void_p)).value = backward


_unlinked: list[tuple[str, list[tuple[int, int, int]]]] = []


def unlink_module(name: str) -> bool:
    """Remove a module from the three PEB Ldr lists; the DLL stays mapped."""
    target = (name or '').lower()
    if not target:
        return False
    for base_name, full_name, entry_address in iter_modules():
        lowered = (full_name or '').lower()
        if (base_name or '').lower() != target and not lowered.endswith('\\' + target):
            continue
        try:
            entry = LDR_DATA_TABLE_ENTRY.from_address(entry_address)
            saved = []
            for links in (entry.InLoadOrderLinks, entry.InMemoryOrderLinks,
                          entry.InInitializationOrderLinks):
                address = ctypes.addressof(links)
                saved.append((address, *_unlink(address)))
            _unlinked.append((target, saved))
            return True
        except Exception:
            return False
    return False


def relink_modules() -> int:
    restored = 0
    for _target, saved in reversed(_unlinked):
        for address, forward, backward in saved:
            try:
                _relink(address, forward, backward)
            except Exception:
                pass
        restored += 1
    _unlinked.clear()
    return restored


# ---------------------------------------------------------------------------
# Direct syscalls (x64)
# ---------------------------------------------------------------------------
_MOV_R10_RCX = b'\x4c\x8b\xd1'
_MOV_EAX_IMM = b'\xb8'
_stubs: dict[int, int] = {}
_ssn_cache: dict[tuple[str, str], int] = {}


def _ssn_from_prologue(data: bytes) -> int:
    if len(data) >= 8 and data[:3] == _MOV_R10_RCX and data[3:4] == _MOV_EAX_IMM:
        return struct.unpack_from('<I', data, 4)[0]
    return 0


def syscall_id(module: str, func: str) -> int:
    """Read the SSN from the live stub; fall back to the on-disk PE export."""
    key = (module.lower(), func)
    if key in _ssn_cache:
        return _ssn_cache[key]
    ident = 0
    try:
        _k32.GetModuleHandleW.restype = ctypes.c_void_p
        _k32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        _k32.GetProcAddress.restype = ctypes.c_void_p
        _k32.GetProcAddress.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        base = _k32.GetModuleHandleW(module)
        if base:
            addr = _k32.GetProcAddress(ctypes.c_void_p(base), func.encode())
            if addr:
                ident = _ssn_from_prologue(ctypes.string_at(addr, 8))
    except Exception:
        pass
    if not ident:
        ident = _ssn_from_file(module, func)
    if ident:
        _ssn_cache[key] = ident
    return ident


def _ssn_from_file(module: str, func: str) -> int:
    """Resolve an export from the System32 DLL image (bypasses hooks)."""
    if not IS_WINDOWS or ctypes.sizeof(ctypes.c_void_p) != 8:
        return 0
    try:
        path = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'),
                            'System32', module)
        with open(path, 'rb') as handle:
            data = handle.read()
        if data[:2] != b'MZ':
            return 0
        pe = struct.unpack_from('<I', data, 0x3C)[0]
        if data[pe:pe + 4] != b'PE\x00\x00':
            return 0
        coff = pe + 4
        sections = struct.unpack_from('<H', data, coff + 2)[0]
        optional_size = struct.unpack_from('<H', data, coff + 16)[0]
        optional = coff + 20
        magic = struct.unpack_from('<H', data, optional)[0]
        if magic != 0x20B:  # PE32+ only
            return 0
        export_rva = struct.unpack_from('<I', data, optional + 112)[0]
        if not export_rva:
            return 0
        section_base = optional + optional_size
        sections_info = []
        for index in range(sections):
            offset = section_base + index * 40
            virtual_size, virtual_address, raw_size, raw_pointer = struct.unpack_from(
                '<IIII', data, offset + 8)
            sections_info.append((virtual_address, max(virtual_size, raw_size), raw_pointer))

        def rva_to_offset(rva: int) -> int:
            for virtual_address, size, raw_pointer in sections_info:
                if virtual_address <= rva < virtual_address + size:
                    return raw_pointer + (rva - virtual_address)
            return rva

        export_offset = rva_to_offset(export_rva)
        name_count = struct.unpack_from('<I', data, export_offset + 24)[0]
        functions = struct.unpack_from('<I', data, export_offset + 28)[0]
        names = struct.unpack_from('<I', data, export_offset + 32)[0]
        ordinals = struct.unpack_from('<I', data, export_offset + 36)[0]
        for index in range(name_count):
            name_rva = struct.unpack_from(
                '<I', data, rva_to_offset(names) + index * 4)[0]
            name_offset = rva_to_offset(name_rva)
            end = data.find(b'\x00', name_offset)
            if data[name_offset:end].decode('ascii', 'ignore') != func:
                continue
            ordinal = struct.unpack_from(
                '<H', data, rva_to_offset(ordinals) + index * 2)[0]
            function_rva = struct.unpack_from(
                '<I', data, rva_to_offset(functions) + ordinal * 4)[0]
            offset = rva_to_offset(function_rva)
            return _ssn_from_prologue(data[offset:offset + 8])
    except Exception:
        pass
    return 0


def syscall_stub(ident: int) -> int:
    if not IS_WINDOWS or ctypes.sizeof(ctypes.c_void_p) != 8 or not ident:
        return 0
    if ident in _stubs:
        return _stubs[ident]
    try:
        _k32.VirtualAlloc.restype = ctypes.c_void_p
        page = _k32.VirtualAlloc(None, 0x1000, 0x3000, 0x40)  # RWX
        if not page:
            return 0
        code = _MOV_R10_RCX + _MOV_EAX_IMM + struct.pack('<I', ident) + b'\x0f\x05\xc3'
        ctypes.memmove(ctypes.c_void_p(page), code, len(code))
        _stubs[ident] = int(page)
        return _stubs[ident]
    except Exception:
        return 0


def gui_call(name: str, restype=ctypes.c_int, argtypes=None):
    """Return a callable for win32u!name, preferring the private syscall stub."""
    if not IS_WINDOWS:
        raise AttributeError(name)
    ident = syscall_id('win32u.dll', name)
    address = syscall_stub(ident) if ident else 0
    if not address:
        try:
            _k32.GetModuleHandleW.restype = ctypes.c_void_p
            _k32.GetProcAddress.restype = ctypes.c_void_p
            base = _k32.GetModuleHandleW('win32u.dll')
            address = int(_k32.GetProcAddress(ctypes.c_void_p(base), name.encode()) or 0)
        except Exception:
            address = 0
    if not address:
        raise AttributeError(f'win32u.dll!{name} unavailable')
    return ctypes.WINFUNCTYPE(restype, *(argtypes or ()))(address)


def post_message(hwnd: int, message: int, wparam=0, lparam=0) -> bool:
    try:
        call = gui_call('NtUserPostMessage', ctypes.c_int,
                        [ctypes.c_void_p, ctypes.c_uint,
                         ctypes.c_size_t, ctypes.c_ssize_t])
        return bool(call(ctypes.c_void_p(int(hwnd)), int(message),
                         int(wparam), int(lparam)))
    except Exception:
        return False


def send_input_parts(count: int, pointer, size: int) -> int:
    try:
        call = gui_call('NtUserSendInput', ctypes.c_int,
                        [ctypes.c_uint, ctypes.c_void_p, ctypes.c_int])
        return int(call(int(count), ctypes.cast(pointer, ctypes.c_void_p), int(size)))
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# Low-privilege process queries (no PROCESS_VM_READ)
# ---------------------------------------------------------------------------
def _open_query(pid: int):
    if not IS_WINDOWS or not pid:
        return None
    try:
        _k32.OpenProcess.restype = ctypes.c_void_p
        _k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        handle = _k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        return handle or None
    except Exception:
        return None


def process_path(pid: int) -> str:
    handle = _open_query(pid)
    if not handle:
        return ''
    try:
        _k32.QueryFullProcessImageNameW.restype = wt.BOOL
        _k32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
        size = wt.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if _k32.QueryFullProcessImageNameW(ctypes.c_void_p(handle), 0, buffer,
                                            ctypes.byref(size)):
            return buffer.value
        return ''
    except Exception:
        return ''
    finally:
        try:
            _k32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:
            pass


def process_name(pid: int) -> str:
    return os.path.basename(process_path(pid)) or ''


def process_command_line(pid: int) -> str:
    """NtQueryInformationProcess(ProcessCommandLineInformation=60)."""
    handle = _open_query(pid)
    if not handle:
        return ''
    try:
        buffer = ctypes.create_string_buffer(0x4000)
        returned = ctypes.c_ulong(0)
        status = _ntdll.NtQueryInformationProcess(
            ctypes.c_void_p(handle), 60, buffer, 0x4000, ctypes.byref(returned))
        if status != 0:
            return ''
        value = UNICODE_STRING.from_buffer_copy(
            buffer.raw[:ctypes.sizeof(UNICODE_STRING)])
        if not value.Length:
            return ''
        base = ctypes.addressof(buffer)
        offset = int(value.Buffer or 0) - base
        if 0 <= offset and offset + value.Length <= 0x4000:
            return ctypes.wstring_at(base + offset, value.Length // 2)
        return buffer.raw[ctypes.sizeof(UNICODE_STRING):
                          ctypes.sizeof(UNICODE_STRING) + value.Length].decode(
            'utf-16-le', 'ignore')
    except Exception:
        return ''
    finally:
        try:
            _k32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:
            pass


def restore() -> int:
    """Undo the PEB-layer changes (module lists); returns restored count."""
    return relink_modules()


def capabilities() -> dict:
    """Read-only probe of what works on this platform (for logs/self-check)."""
    return {
        'windows': IS_WINDOWS,
        'x64': IS_WINDOWS and ctypes.sizeof(ctypes.c_void_p) == 8,
        'peb': bool(peb_address()),
        'syscall_post_message': bool(syscall_id('win32u.dll', 'NtUserPostMessage')),
    }
