from __future__ import annotations

import hashlib
import hmac

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_KEY_HEADER = bytes.fromhex("def00000")
_PROTECTED_KEY_HEADER = bytes.fromhex("def10000")
_CIPHERTEXT_HEADER = bytes.fromhex("def50200")
_AUTH_INFO = b"DefusePHP|V2|KeyForAuthentication"
_ENCRYPTION_INFO = b"DefusePHP|V2|KeyForEncryption"
_PASSWORD_ITERATIONS = 100_000
_MAX_CIPHERTEXT_SIZE = 50 * 1024 * 1024


def _decode_checksummed_ascii(value: str, expected_header: bytes) -> bytes:
    if not value or len(value) % 2 or any(
        character not in "0123456789abcdefABCDEF" for character in value
    ):
        raise ValueError("Invalid encrypted-save key encoding")
    try:
        encoded = bytes.fromhex(value)
    except ValueError as exc:
        raise ValueError("Invalid encrypted-save key encoding") from exc
    if len(encoded) < len(expected_header) + 32:
        raise ValueError("Encrypted-save key is too short")
    checked, checksum = encoded[:-32], encoded[-32:]
    if checked[:4] != expected_header or not hmac.compare_digest(
        hashlib.sha256(checked).digest(), checksum
    ):
        raise ValueError("Encrypted-save key checksum or header is invalid")
    return checked[4:]


def _hkdf_sha256(key_material: bytes, salt: bytes, info: bytes) -> bytes:
    pseudorandom_key = hmac.new(salt, key_material, hashlib.sha256).digest()
    return hmac.new(pseudorandom_key, info + b"\x01", hashlib.sha256).digest()


def _decrypt_v2(ciphertext: bytes, secret: bytes, password_secret: bool) -> bytes:
    if len(ciphertext) < 84 or ciphertext[:4] != _CIPHERTEXT_HEADER:
        raise ValueError("Encrypted save has an unsupported format")
    if len(ciphertext) > _MAX_CIPHERTEXT_SIZE:
        raise ValueError("Encrypted save exceeds the size limit")
    salt = ciphertext[4:36]
    iv = ciphertext[36:52]
    encrypted = ciphertext[52:-32]
    supplied_mac = ciphertext[-32:]

    if password_secret:
        password_hash = hashlib.sha256(secret).digest()
        key_material = hashlib.pbkdf2_hmac(
            "sha256", password_hash, salt, _PASSWORD_ITERATIONS, dklen=32
        )
    else:
        if len(secret) != 32:
            raise ValueError("Encrypted-save key has an invalid length")
        key_material = secret

    authentication_key = _hkdf_sha256(key_material, salt, _AUTH_INFO)
    encryption_key = _hkdf_sha256(key_material, salt, _ENCRYPTION_INFO)
    expected_mac = hmac.new(
        authentication_key, ciphertext[:-32], hashlib.sha256
    ).digest()
    if not hmac.compare_digest(supplied_mac, expected_mac):
        raise ValueError("Encrypted save authentication failed")

    decryptor = Cipher(algorithms.AES(encryption_key), modes.CTR(iv)).decryptor()
    return decryptor.update(encrypted) + decryptor.finalize()


def decrypt_defuse_save(
    ciphertext_hex: str, protected_key: str, password: str
) -> bytes:
    if len(ciphertext_hex) > _MAX_CIPHERTEXT_SIZE * 2:
        raise ValueError("Encrypted save exceeds the size limit")
    if not ciphertext_hex or len(ciphertext_hex) % 2 or any(
        character not in "0123456789abcdefABCDEF" for character in ciphertext_hex
    ):
        raise ValueError("Invalid encrypted save encoding")
    encrypted_key = _decode_checksummed_ascii(
        protected_key, _PROTECTED_KEY_HEADER
    )
    password_bytes = password.encode("utf-8")
    key_ascii = _decrypt_v2(
        encrypted_key, hashlib.sha256(password_bytes).digest(), True
    )
    key = _decode_checksummed_ascii(
        key_ascii.decode("ascii"), _KEY_HEADER
    )
    ciphertext = bytes.fromhex(ciphertext_hex)
    return _decrypt_v2(ciphertext, key, False)
