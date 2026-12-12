from __future__ import annotations

import bcrypt


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, stored_hash: str | None) -> bool:
    if not stored_hash:
        return False
    # PHP's password_hash() emits $2y$ hashes, while bcrypt accepts the same
    # format under its $2b$ identifier.
    normalized_hash = stored_hash.replace("$2y$", "$2b$", 1)
    try:
        return bcrypt.checkpw(password.encode("utf-8"), normalized_hash.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return False


def hash_gjp2(password: str) -> str:
    import hashlib

    return hash_password(hashlib.sha1((password + "mI29fmAnxgTs").encode()).hexdigest())
