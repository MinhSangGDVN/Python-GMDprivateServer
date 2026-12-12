from __future__ import annotations

import base64
import hashlib
import re
import zlib


def decode_urlsafe_base64(value: str) -> bytes:
    normalized = value.replace("-", "+").replace("_", "/")
    normalized += "=" * (-len(normalized) % 4)
    return base64.b64decode(normalized)


def encode_urlsafe_base64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii").replace("/", "_").replace("+", "-")


def xor_cipher(value: bytes, key: str | int) -> bytes:
    key_bytes = str(key).encode("ascii")
    if not key_bytes:
        raise ValueError("XOR key cannot be empty")
    return bytes(byte ^ key_bytes[index % len(key_bytes)] for index, byte in enumerate(value))


def gen_solo(level_string: str) -> str:
    encoded = level_string.encode("utf-8")
    if len(encoded) < 41:
        payload = encoded + b"xI25fpAapCQg"
    else:
        stride = len(encoded) // 40
        payload = bytes(encoded[index * stride] for index in range(40))
    return hashlib.sha1(payload).hexdigest()


def gen_solo2(value: str) -> str:
    return hashlib.sha1((value + "xI25fpAapCQg").encode("utf-8")).hexdigest()


def gen_solo3(value: str) -> str:
    return hashlib.sha1((value + "oC36fpYaPtdg").encode("utf-8")).hexdigest()


def gen_solo4(value: str) -> str:
    return hashlib.sha1((value + "pC26fpYaQCtg").encode("utf-8")).hexdigest()


def gen_multi(levels: list[tuple[int, int, int]]) -> str:
    pieces: list[str] = []
    for level_id, stars, coins in levels:
        identity = str(level_id)
        if not identity:
            continue
        pieces.append(f"{identity[0]}{identity[-1]}{stars}{coins}")
    return hashlib.sha1(("".join(pieces) + "xI25fpAapCQg").encode("utf-8")).hexdigest()


def clean_field(value: object) -> str:
    text = str(value).strip().replace("\x00", "")
    escaped = (
        text.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("'", "&#039;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    return re.split(r"[:|~#)]", escaped, maxsplit=1)[0].strip()


def clean_name(value: object) -> str:
    return re.sub(r"[^A-Za-z0-9 ]", "", str(value))


def number_field(value: object, default: int = 0) -> int:
    digits = re.sub(r"[^0-9]", "", str(value))
    if not digits or len(digits) > 10:
        return default
    number = int(digits)
    return number if number <= 2_147_483_647 else default


def number_list(value: object) -> str:
    return re.sub(r"[^0-9,-]", "", str(value))


def compress_kS1(value: str) -> str:
    return encode_urlsafe_base64(zlib.compress(value.encode("utf-8")))
