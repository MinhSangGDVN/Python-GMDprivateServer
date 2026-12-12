from __future__ import annotations

import asyncio
import base64
import gzip
import logging
import os
import re
import tempfile
import zlib
from pathlib import Path
from urllib.parse import parse_qs

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from .config import ROOT
from .defuse_crypto import decrypt_defuse_save
from .geometry_dash import clean_field, number_field
from .security import verify_password

router = APIRouter()
logger = logging.getLogger(__name__)
ACCOUNT_DATA_PATH = ROOT / "data" / "accounts"
MAX_SAVE_DATA_SIZE = 50 * 1024 * 1024
MAX_DECOMPRESSED_SAVE_SIZE = 100 * 1024 * 1024


async def _form(request: Request) -> dict[str, list[str]]:
    return parse_qs(
        (await request.body()).decode("utf-8", errors="replace"),
        keep_blank_values=True,
    )


def _value(form: dict[str, list[str]], key: str, default: str = "") -> str:
    return form.get(key, [default])[0]


async def _account(
    db: aiosqlite.Connection, form: dict[str, list[str]]
) -> aiosqlite.Row | None:
    account_text = _value(form, "accountID")
    if account_text:
        if not re.fullmatch(r"[0-9]{1,10}", account_text):
            return None
        account_id = number_field(account_text)
        if account_id <= 0:
            return None
        cursor = await db.execute(
            "SELECT accountID, userName, password, gjp2 FROM accounts WHERE accountID=?",
            (account_id,),
        )
    else:
        username = clean_field(_value(form, "userName"))
        if not username:
            return None
        cursor = await db.execute(
            """SELECT accountID, userName, password, gjp2 FROM accounts
               WHERE userName=? COLLATE NOCASE""",
            (username,),
        )
    return await cursor.fetchone()


def _valid_password(form: dict[str, list[str]], account: aiosqlite.Row) -> bool:
    password = _value(form, "password")
    if password:
        return verify_password(password, account["password"])
    gjp2 = _value(form, "gjp2")
    return bool(gjp2 and verify_password(gjp2, account["gjp2"]))


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=".save-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as target:
            target.write(content)
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def _decode_save_component(value: str) -> bytes:
    normalized = value.replace("-", "+").replace("_", "/")
    normalized += "=" * (-len(normalized) % 4)
    compressed = base64.b64decode(normalized, validate=True)
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    content = decompressor.decompress(compressed, MAX_DECOMPRESSED_SAVE_SIZE + 1)
    if (
        len(content) > MAX_DECOMPRESSED_SAVE_SIZE
        or decompressor.unconsumed_tail
        or not decompressor.eof
    ):
        raise ValueError("Invalid or oversized save payload")
    return content


async def backup_account(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await _account(db, form)
    if account is None or not _valid_password(form, account):
        return PlainTextResponse("-1")
    account_id = int(account["accountID"])
    save_data = _value(form, "saveData")
    if not save_data or len(save_data.encode("utf-8")) > MAX_SAVE_DATA_SIZE:
        return PlainTextResponse("-1")
    save_component, separator, local_levels = save_data.partition(";")
    if not separator:
        local_levels = ""
    try:
        decoded = _decode_save_component(save_component)
    except (ValueError, zlib.error):
        return PlainTextResponse("-1")

    orbs_match = re.search(rb"<k>14</k><s>([0-9]+)</s>", decoded)
    levels_match = re.search(
        rb"<k>GS_value</k>.*?</s><k>4</k><s>([0-9]+)</s>", decoded, re.DOTALL
    )
    if orbs_match is None or levels_match is None:
        return PlainTextResponse("-1")
    password = _value(form, "password")
    if password:
        decoded = decoded.replace(
            f"<k>GJA_002</k><s>{password}</s>".encode(),
            b"<k>GJA_002</k><s>password</s>",
        )
    stored = (
        base64.b64encode(gzip.compress(decoded)).decode("ascii")
        .replace("+", "-")
        .replace("/", "_")
        + ";"
        + local_levels
    ).encode("utf-8")
    try:
        await asyncio.to_thread(_atomic_write, ACCOUNT_DATA_PATH / str(account_id), stored)
        await asyncio.to_thread(
            _atomic_write, ACCOUNT_DATA_PATH / "keys" / str(account_id), b""
        )
        await db.execute(
            "UPDATE users SET orbs=?, completedLvls=? WHERE extID=?",
            (
                int(orbs_match.group(1)),
                int(levels_match.group(1)),
                str(account_id),
            ),
        )
        await db.commit()
    except (OSError, aiosqlite.Error, ValueError):
        logger.exception("Could not save account data for account %s", account_id)
        return PlainTextResponse("-1")
    return PlainTextResponse("1")


async def sync_account(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await _account(db, form)
    if account is None or not _valid_password(form, account):
        return PlainTextResponse("-2")
    account_id = int(account["accountID"])
    save_path = ACCOUNT_DATA_PATH / str(account_id)
    try:
        if (await asyncio.to_thread(save_path.stat)).st_size > MAX_SAVE_DATA_SIZE:
            return PlainTextResponse("-1")
        save_data = await asyncio.to_thread(save_path.read_text, encoding="utf-8")
    except FileNotFoundError:
        return PlainTextResponse("-1")
    except UnicodeDecodeError:
        logger.exception("Account save is not valid UTF-8 for account %s", account_id)
        return PlainTextResponse("-1")
    except OSError:
        logger.exception("Could not read account data for account %s", account_id)
        return PlainTextResponse("-1")
    if len(save_data.encode("utf-8")) > MAX_SAVE_DATA_SIZE:
        return PlainTextResponse("-1")
    key_path = ACCOUNT_DATA_PATH / "keys" / str(account_id)
    if key_path.is_file() and not save_data.startswith("H4s"):
        try:
            if (await asyncio.to_thread(key_path.stat)).st_size > 8192:
                logger.warning(
                    "Protected account-save key exceeds the size limit for account %s",
                    account_id,
                )
                return PlainTextResponse("-3")
            protected_key = await asyncio.to_thread(key_path.read_text, encoding="utf-8")
        except OSError:
            logger.exception("Could not read account encryption key for account %s", account_id)
            return PlainTextResponse("-1")
        try:
            plaintext = await asyncio.to_thread(
                decrypt_defuse_save,
                save_data,
                protected_key,
                _value(form, "password"),
            )
            save_data = plaintext.decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            logger.warning("Could not decrypt account save for account %s", account_id)
            return PlainTextResponse("-3")
        try:
            await asyncio.to_thread(_atomic_write, save_path, plaintext)
            await asyncio.to_thread(_atomic_write, key_path, b"")
        except OSError:
            logger.exception(
                "Could not persist decrypted account save for account %s", account_id
            )
            return PlainTextResponse("-1")
    return PlainTextResponse(save_data + ";21;30;a;a")


router.add_api_route("/accounts/backupGJAccount.php", backup_account, methods=["POST"])
router.add_api_route("/accounts/syncGJAccount.php", sync_account, methods=["POST"])
router.add_api_route("/accounts/syncGJAccount20.php", sync_account, methods=["POST"])
router.add_api_route(
    "/database/accounts/backupGJAccountNew.php", backup_account, methods=["POST"]
)
router.add_api_route(
    "/database/accounts/syncGJAccountNew.php", sync_account, methods=["POST"]
)


async def account_management_redirect():
    from fastapi.responses import RedirectResponse

    return RedirectResponse("/tools/", status_code=307)


router.add_api_route(
    "/accounts/accountManagement.php",
    account_management_redirect,
    methods=["GET", "POST"],
)
