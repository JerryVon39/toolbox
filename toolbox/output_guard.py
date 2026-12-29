"""Recheck a storage preview before removing a single output file."""

import os
import stat


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_ino != 0


if os.name == "nt":
    import ctypes as ct
    import msvcrt
    from contextlib import contextmanager
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPVOID

    _kernel = ct.WinDLL("kernel32", use_last_error=True)
    _open = _kernel.CreateFileW
    _open.argtypes = (LPCWSTR, DWORD, DWORD, LPVOID, DWORD, DWORD, HANDLE)
    _open.restype = HANDLE
    _close = _kernel.CloseHandle
    _close.argtypes = (HANDLE,)
    _close.restype = BOOL
    _read = _kernel.GetFileInformationByHandleEx
    _dispose = _kernel.SetFileInformationByHandle
    for _func in (_read, _dispose):
        _func.argtypes = (HANDLE, DWORD, LPVOID, DWORD)
        _func.restype = BOOL

    _READ_ATTRIBUTES = 0x80
    _DELETE = 0x10000
    _SHARE_ALL = 7
    _OPEN_EXISTING = 3
    _OPEN_REPARSE_POINT = 0x00200000
    _BASIC_INFO = 0
    _DISPOSITION_INFO = 4

    class _BasicInfo(ct.Structure):
        _fields_ = [
            ("creation", ct.c_int64), ("access", ct.c_int64), ("write", ct.c_int64),
            ("change", ct.c_int64), ("attributes", DWORD),
        ]

    @contextmanager
    def _checked_handle(path, *, deleting):
        # Preview never reserves a file. Deletion refuses contended handles and
        # uses the same open object for inspection and delete-on-close.
        access = _READ_ATTRIBUTES | (_DELETE if deleting else 0)
        handle = _open(os.fsdecode(path), access, 0 if deleting else _SHARE_ALL,
                       None, _OPEN_EXISTING, _OPEN_REPARSE_POINT, None)
        if handle == HANDLE(-1).value:
            raise ct.WinError(ct.get_last_error())
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
        except OSError:
            _close(handle)
            raise
        try:
            info = os.fstat(fd)
            basic = _BasicInfo()
            if not _read(handle, _BASIC_INFO, ct.byref(basic), ct.sizeof(basic)):
                raise ct.WinError(ct.get_last_error())
            reject = stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_READONLY
            change = basic.change if _regular(info) and not basic.attributes & reject and basic.change > 0 else None
            yield handle, (*_identity(info), change)
        finally:
            os.close(fd)  # open_osfhandle transferred ownership to the descriptor.


def fingerprint(path):
    """Keep unreadable/busy entries in the displayed totals, never guess a change time."""
    info = os.lstat(path)
    current = _identity(info)
    if _regular(info):
        if os.name != "nt":
            return (*current, info.st_ctime_ns)
        try:
            with _checked_handle(path, deleting=False) as (_, result):
                if current == result[:4]:
                    return result
        except OSError:
            pass
    return (*current, None)


def delete_confirmed(path, expected):
    """Skip changes, unsupported filesystems and sharing violations without retrying by path."""
    if not isinstance(expected, (tuple, list)) or len(expected) != 5 or expected[4] is None:
        return False
    try:
        if os.name == "nt":
            with _checked_handle(path, deleting=True) as (handle, current):
                if current != tuple(expected):
                    return False
                remove = ct.c_ubyte(1)  # FILE_DISPOSITION_INFO.DeleteFile
                return bool(_dispose(handle, _DISPOSITION_INFO, ct.byref(remove), ct.sizeof(remove)))
        if fingerprint(path) != tuple(expected):
            return False
        os.unlink(path)
        return True
    except OSError:
        return False
