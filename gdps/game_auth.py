from __future__ import annotations

import base64
import hashlib
import re
import time

import aiosqlite

from .config import settings
from .geometry_dash import xor_cipher
from .security import verify_password


async def too_many_login_attempts(
    db: aiosqlite.Connection, client_ip: str | None
) -> bool:
    if not client_ip:
        return False
    cursor = await db.execute(
        "SELECT count(*) FROM actions WHERE type = 6 AND timestamp > ? AND value2 = ?",
        (int(time.time()) - 3600, client_ip),
    )
    row = await cursor.fetchone()
    return int(row[0]) > 7


async def log_invalid_login_attempt(
    db: aiosqlite.Connection, account_id: int, client_ip: str | None
) -> None:
    if not client_ip:
        return
    await db.execute(
        "INSERT INTO actions (type, value, timestamp, value2) VALUES (6, ?, ?, ?)",
        (str(account_id), int(time.time()), client_ip),
    )
    await db.commit()


async def authenticated_account(
    db: aiosqlite.Connection,
    form: dict[str, list[str]],
    client_ip: str | None = None,
) -> aiosqlite.Row | None:
    account_text = form.get("accountID", [""])[0]
    if not re.fullmatch(r"[0-9]{1,10}", account_text):
        return None
    account_id = int(account_text)
    if account_id <= 0:
        return None
    cursor = await db.execute(
        "SELECT accountID, userName, password, gjp2, isActive FROM accounts WHERE accountID = ?",
        (account_id,),
    )
    account = await cursor.fetchone()
    if account is None:
        return None

    gjp = form.get("gjp", [""])[0]
    gjp2 = form.get("gjp2", [""])[0]
    grant_key = ""
    if gjp:
        grant_key = hashlib.sha256(f"{client_ip or ''}|{gjp}".encode()).hexdigest()
    elif gjp2:
        grant_key = hashlib.sha256(f"{client_ip or ''}|gjp2|{gjp2}".encode()).hexdigest()
    if settings.session_grants and client_ip and grant_key:
        cursor = await db.execute(
            """SELECT 1 FROM actions
               WHERE type = 16 AND value = ? AND value2 = ? AND timestamp > ?
               LIMIT 1""",
            (str(account_id), grant_key, int(time.time()) - 3600),
        )
        if await cursor.fetchone():
            return account

    if await too_many_login_attempts(db, client_ip):
        return None

    valid = False
    if gjp:
        try:
            encoded = gjp.replace("_", "/").replace("-", "+")
            encoded += "=" * (-len(encoded) % 4)
            password_bytes = xor_cipher(base64.b64decode(encoded), 37526)
            valid = verify_password(password_bytes.decode("utf-8"), account["password"])
        except (ValueError, UnicodeDecodeError):
            valid = False
    elif gjp2:
        valid = verify_password(gjp2, account["gjp2"])
    if not valid:
        await log_invalid_login_attempt(db, account_id, client_ip)
        return None
    if not account["isActive"]:
        return None
    if settings.session_grants and client_ip and grant_key:
        await db.execute(
            "INSERT INTO actions (type, value, value2, timestamp) VALUES (16, ?, ?, ?)",
            (str(account_id), grant_key, int(time.time())),
        )
        await db.commit()
    return account
