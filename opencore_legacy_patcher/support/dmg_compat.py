"""
dmg_compat.py: Re-wrap encrcdsa v2 DMG password keyblobs from AES-192-CBC to 3DES-EDE-CBC.

macOS 15+ (Sequoia/Tahoe) hdiutil creates encrypted DMGs whose PasswordHeader wraps
the master keyblob with CSSM_ALGID_AES (0x80000001). macOS 12 Monterey and older only
accept CSSM_ALGID_3DES_3KEY_EDE (0x00000011) and fail to attach with Error 80
(Authentication error). Re-wrapping only the 48-byte PasswordHeader keyblob keeps
the AES-128 DMG encryption, checksums, and notarization compatibility intact across
macOS 10.10 through macOS 26.
"""

import ctypes
import hashlib
import struct
import sys

from pathlib import Path
from typing import Optional

_ENCRCDSA_MAGIC = b"encrcdsa"
_ENCRCDSA_VERSION_2 = 2
_AUTH_TABLE_OFFSET = 72
_AUTH_ENTRY_SIZE = 20
_AUTH_MECH_PASSWORD = 1

_KDF_PBKDF2_HMAC_SHA1 = 103
_BLOB_ALGO_AES = 0x80000001
_BLOB_ALGO_3DES = 0x00000011
_BLOB_PAD_PKCS7 = 7
_BLOB_MODE_CBC = 6
_PW_HEADER_BLOB_OFFSET = 0x68

_CC_ENCRYPT = 0
_CC_DECRYPT = 1
_CC_ALG_AES = 0
_CC_ALG_3DES = 2
_CC_OPT_PKCS7 = 1

_COMMON_CRYPTO: Optional[ctypes.CDLL] = None


def _load_common_crypto() -> ctypes.CDLL:
    global _COMMON_CRYPTO
    if _COMMON_CRYPTO is None:
        if sys.platform != "darwin":
            raise RuntimeError("Re-wrapping encrcdsa DMGs requires macOS CommonCrypto")
        lib = ctypes.CDLL("/usr/lib/system/libcommonCrypto.dylib")
        lib.CCCrypt.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        lib.CCCrypt.restype = ctypes.c_int32
        _COMMON_CRYPTO = lib
    return _COMMON_CRYPTO


def _cccrypt(op: int, alg: int, key: bytes, iv: bytes, data: bytes) -> bytes:
    cc = _load_common_crypto()
    out_buf = ctypes.create_string_buffer(len(data) + 32)
    out_len = ctypes.c_size_t(0)
    rc = cc.CCCrypt(
        op,
        alg,
        _CC_OPT_PKCS7,
        key,
        len(key),
        iv,
        data,
        len(data),
        out_buf,
        len(out_buf),
        ctypes.byref(out_len),
    )
    if rc != 0:
        raise RuntimeError(f"CCCrypt(op={op}, alg={alg}) failed with status {rc}")
    return out_buf.raw[:out_len.value]


def ensure_legacy_dmg_keyblob(dmg_path: Path, passphrase: str = "password") -> bool:
    """
    Re-wrap encrcdsa v2 AES-192 password keyblob(s) to 3DES-EDE-CBC in place.

    Returns True if the DMG header was modified, or False if it is not an
    encrcdsa v2 image or already uses a legacy-compatible keyblob algorithm.
    """
    path = Path(dmg_path)
    if not path.is_file():
        return False

    updates: list[tuple[int, bytes]] = []
    passphrase_bytes = passphrase.encode("utf-8")

    with path.open("rb") as f:
        head = f.read(4096)
        if len(head) < _AUTH_TABLE_OFFSET + 4 or head[:8] != _ENCRCDSA_MAGIC:
            return False
        if struct.unpack_from(">I", head, 8)[0] != _ENCRCDSA_VERSION_2:
            return False

        num_keys = struct.unpack_from(">I", head, _AUTH_TABLE_OFFSET)[0]
        if not (1 <= num_keys <= 16):
            return False
        if _AUTH_TABLE_OFFSET + 4 + num_keys * _AUTH_ENTRY_SIZE > len(head):
            return False

        for i in range(num_keys):
            entry_off = _AUTH_TABLE_OFFSET + 4 + i * _AUTH_ENTRY_SIZE
            mech, slot_off, slot_size = struct.unpack_from(">IQQ", head, entry_off)
            if mech != _AUTH_MECH_PASSWORD or slot_size < _PW_HEADER_BLOB_OFFSET:
                continue

            f.seek(slot_off)
            slot_raw = f.read(slot_size)
            if len(slot_raw) < slot_size:
                continue

            pw_hdr = bytearray(slot_raw)
            kdf_algo, _kdf_prng, kdf_iter, kdf_salt_len = struct.unpack_from(">4I", pw_hdr, 0)
            iv_len = struct.unpack_from(">I", pw_hdr, 0x30)[0]
            key_bits, blob_algo, blob_pad, blob_mode, blob_sz = struct.unpack_from(">5I", pw_hdr, 0x54)

            if blob_algo != _BLOB_ALGO_AES:
                continue

            if (
                kdf_algo != _KDF_PBKDF2_HMAC_SHA1
                or kdf_iter == 0
                or not (1 <= kdf_salt_len <= 32)
                or not (1 <= iv_len <= 32)
                or key_bits != 192
                or blob_pad != _BLOB_PAD_PKCS7
                or blob_mode != _BLOB_MODE_CBC
                or _PW_HEADER_BLOB_OFFSET + blob_sz > slot_size
            ):
                raise ValueError(
                    f"Unsupported encrcdsa v2 PasswordHeader parameters in {path} "
                    f"(kdf={kdf_algo}, iter={kdf_iter}, key_bits={key_bits}, pad={blob_pad}, mode={blob_mode})"
                )

            salt = bytes(pw_hdr[0x10:0x10 + kdf_salt_len])
            iv_raw = bytes(pw_hdr[0x34:0x54])
            enc_blob = bytes(pw_hdr[_PW_HEADER_BLOB_OFFSET:_PW_HEADER_BLOB_OFFSET + blob_sz])

            derived_key = hashlib.pbkdf2_hmac("sha1", passphrase_bytes, salt, kdf_iter, dklen=24)
            plaintext = _cccrypt(_CC_DECRYPT, _CC_ALG_AES, derived_key, iv_raw[:16], enc_blob)
            new_blob = _cccrypt(_CC_ENCRYPT, _CC_ALG_3DES, derived_key, iv_raw[:8], plaintext)

            if _PW_HEADER_BLOB_OFFSET + len(new_blob) > slot_size:
                raise ValueError(f"Re-wrapped keyblob ({len(new_blob)}B) exceeds slot size ({slot_size}B)")

            struct.pack_into(">I", pw_hdr, 0x58, _BLOB_ALGO_3DES)
            struct.pack_into(">I", pw_hdr, 0x64, len(new_blob))
            clear_len = max(blob_sz, len(new_blob))
            pw_hdr[_PW_HEADER_BLOB_OFFSET:_PW_HEADER_BLOB_OFFSET + clear_len] = b"\x00" * clear_len
            pw_hdr[_PW_HEADER_BLOB_OFFSET:_PW_HEADER_BLOB_OFFSET + len(new_blob)] = new_blob
            updates.append((slot_off, bytes(pw_hdr)))

    if not updates:
        return False

    with path.open("r+b") as f:
        for slot_off, pw_bytes in updates:
            f.seek(slot_off)
            f.write(pw_bytes)
        f.flush()

    return True
