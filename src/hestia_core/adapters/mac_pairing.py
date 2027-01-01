"""Isolated M5B identity in the login Keychain. No CLI secrets or plaintext key files."""

import ctypes as c
import fcntl
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

SERVICE = b"local.hestia.m5b.dev"
ACCOUNT = b"lan-identity-v1"


def new_key() -> bytes:
    return ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


@contextmanager
def exclusive() -> Iterator[None]:
    root = Path.home() / "Library/Application Support/Hestia-M5B"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / "listener.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class MacIdentity:
    """Store Mac key and currently approved phone SPKI digest as one Keychain item."""

    service = SERVICE

    def __init__(self) -> None:
        if __import__("sys").platform != "darwin":
            raise RuntimeError("mac_keychain_required")
        self.api = c.CDLL("/System/Library/Frameworks/Security.framework/Security", use_errno=True)
        self.cf = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        ptr = c.c_void_p
        u32 = c.c_uint32
        self.api.SecKeychainFindGenericPassword.argtypes = [
            ptr,
            u32,
            c.c_char_p,
            u32,
            c.c_char_p,
            c.POINTER(u32),
            c.POINTER(ptr),
            c.POINTER(ptr),
        ]
        self.api.SecKeychainFindGenericPassword.restype = c.c_int32
        self.api.SecKeychainAddGenericPassword.argtypes = [
            ptr,
            u32,
            c.c_char_p,
            u32,
            c.c_char_p,
            u32,
            c.c_char_p,
            c.POINTER(ptr),
        ]
        self.api.SecKeychainAddGenericPassword.restype = c.c_int32
        self.api.SecKeychainItemFreeContent.argtypes = [ptr, ptr]
        self.api.SecKeychainItemFreeContent.restype = c.c_int32
        self.api.SecKeychainItemModifyAttributesAndData.argtypes = [ptr, ptr, u32, c.c_char_p]
        self.api.SecKeychainItemModifyAttributesAndData.restype = c.c_int32
        self.cf.CFRelease.argtypes = [ptr]
        self.cf.CFRelease.restype = None

        self.item = ptr()
        size, data = u32(), ptr()
        code = self.api.SecKeychainFindGenericPassword(
            None,
            len(self.service),
            self.service,
            len(ACCOUNT),
            ACCOUNT,
            c.byref(size),
            c.byref(data),
            c.byref(self.item),
        )
        self.peer: str | None = None
        if code == -25300:  # errSecItemNotFound only; locked/denied is not a new identity.
            self.key = new_key()
            record = self._record(None)
            if self.api.SecKeychainAddGenericPassword(
                None,
                len(self.service),
                self.service,
                len(ACCOUNT),
                ACCOUNT,
                len(record),
                record,
                c.byref(self.item),
            ):
                raise OSError("keychain_create")
        elif code:
            raise OSError(f"keychain_read:{code}")
        else:
            try:
                raw = c.string_at(data, size.value)
            finally:
                self.api.SecKeychainItemFreeContent(None, data)
            if (
                len(raw) < 65
                or raw[64:65] != b":"
                or not re.fullmatch(rb"[-]{64}|[0-9a-f]{64}", raw[:64])
            ):
                self.close()
                raise ValueError("invalid_record")
            self.key = raw[65:]
            self.peer = None if raw[:64] == b"-" * 64 else raw[:64].decode()

    def _record(self, peer: str | None) -> bytes:
        return (peer or "-" * 64).encode() + b":" + self.key

    def save(self, peer: str | None) -> None:
        record = self._record(peer)
        if self.api.SecKeychainItemModifyAttributesAndData(self.item, None, len(record), record):
            raise OSError("keychain_write")
        self.peer = peer

    def close(self) -> None:
        if self.item.value:
            self.cf.CFRelease(self.item)
            self.item = c.c_void_p()
