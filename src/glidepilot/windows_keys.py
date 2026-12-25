"""Current-user Windows DPAPI protection for provider credentials."""

import base64
import ctypes as ct
from ctypes import wintypes


class Blob(ct.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ct.c_void_p)]


def transform(data: bytes, encrypt: bool) -> bytes:
    buffer = ct.create_string_buffer(data)
    source = Blob(len(data), ct.addressof(buffer))
    result = Blob()
    api = ct.windll.crypt32  # type: ignore[attr-defined]
    operation = api.CryptProtectData if encrypt else api.CryptUnprotectData
    if not operation(ct.byref(source), None, None, None, None, 1, ct.byref(result)):
        raise ct.WinError()  # type: ignore[attr-defined]
    try:
        return ct.string_at(result.data, result.size)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(result.data))  # type: ignore[attr-defined]


def protect(key: str) -> str:
    return "dpapi:" + base64.b64encode(transform(key.encode(), True)).decode("ascii")


def reveal(key: str) -> str:
    return transform(base64.b64decode(key[6:], validate=True), False).decode()
