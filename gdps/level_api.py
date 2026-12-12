from __future__ import annotations


import asyncio
import base64
import datetime as dt
import gzip
import io
import ipaddress
import logging
import os
import re
import tempfile
import time
import zlib
from pathlib import Path
from urllib.parse import parse_qs

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from gdps.client_ip import get_client_ip
from .config import ROOT, settings
from .geometry_dash import (
    clean_field,
    clean_name,
    compress_kS1,
    decode_urlsafe_base64,
    encode_urlsafe_base64,
    gen_solo,
    gen_solo2,
    number_field,
    number_list,
    xor_cipher,
)
from .game_auth import authenticated_account
from .permissions import has_ip_permission

router = APIRouter()
LEVELS_PATH = ROOT / "data" / "levels"
MAX_LEVEL_BYTES = 10 * 1024 * 1024
logger = logging.getLogger(__name__)


async def _form(request: Request) -> dict[str, list[str]]:
    return parse_qs((await request.body()).decode("utf-8", errors="replace"), keep_blank_values=True)


def _value(form: dict[str, list[str]], key: str, default: str = "") -> str:
    return form.get(key, [default])[0]


async def _current_daily(db: aiosqlite.Connection, feature_type: int):
    cursor = await db.execute(
        """SELECT feaID, levelID FROM dailyfeatures
           WHERE type = ? AND timestamp < ?
           ORDER BY timestamp DESC LIMIT 1""",
        (feature_type, int(time.time())),
    )
    return await cursor.fetchone()


def _next_reset(feature_type: int) -> int:
    now = dt.datetime.now().astimezone()
    if feature_type == 1:
        days = 7 - now.weekday()
        reset = (now + dt.timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        reset = (now + dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(reset.timestamp())


@router.post("/getGJDailyLevel.php")
@router.post("/incl/levels/getGJDailyLevel.php")
async def get_daily_level(request: Request):
    form = await _form(request)
    feature_type = number_field(_value(form, "type") or _value(form, "weekly"), 0)
    if feature_type not in (0, 1, 2):
        return PlainTextResponse("-1")
    daily = await _current_daily(request.state.db, feature_type)
    if daily is None:
        return PlainTextResponse("-1")
    daily_id = int(daily["feaID"])
    if feature_type == 1:
        daily_id += 100001
    elif feature_type == 2:
        daily_id += 200001
    return PlainTextResponse(f"{daily_id}|{_next_reset(feature_type) - int(time.time())}")


async def _may_view_private_level(
    db: aiosqlite.Connection,
    form: dict[str, list[str]],
    level: aiosqlite.Row,
    client_ip: str | None,
) -> bool:
    account = await authenticated_account(db, form, client_ip)
    if account is None:
        return False
    account_id = int(account["accountID"])
    owner_id = str(level["extID"] or "")
    if owner_id == str(account_id):
        return True
    try:
        owner_account = int(owner_id)
    except ValueError:
        return False
    cursor = await db.execute(
        """SELECT 1 FROM friendships
           WHERE (person1 = ? AND person2 = ?) OR (person1 = ? AND person2 = ?)
           LIMIT 1""",
        (account_id, owner_account, owner_account, account_id),
    )
    return await cursor.fetchone() is not None


def _number(row: aiosqlite.Row, key: str, default: int = 0) -> int:
    value = row[key] if key in row.keys() else default
    return default if value is None else int(value)


def _text(row: aiosqlite.Row, key: str, default: str = "") -> str:
    value = row[key] if key in row.keys() else default
    return default if value is None else str(value)


def _format_timestamp(value: int) -> str:
    stamp = dt.datetime.fromtimestamp(value)
    return f"{stamp.day:02}-{stamp.month:02}-{stamp.year} {stamp.hour}-{stamp.minute:02}"


def _read_level_file(path: Path) -> bytes:
    with path.open("rb") as source:
        return source.read(MAX_LEVEL_BYTES * 2 + 1)


def _decode_level_data(data: bytes) -> str:
    if len(data) > MAX_LEVEL_BYTES * 2:
        raise ValueError("stored level data exceeds size limit")

    if data.startswith(b"H4sI"):
        data = decode_urlsafe_base64(data.decode("ascii").strip())

    if data.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stored_level:
            data = stored_level.read(MAX_LEVEL_BYTES + 1)
        if len(data) > MAX_LEVEL_BYTES:
            raise ValueError("decompressed level data exceeds size limit")

    if len(data) > MAX_LEVEL_BYTES:
        raise ValueError("level data exceeds size limit")
    return data.decode("utf-8")


@router.post("/downloadGJLevel.php")
@router.post("/downloadGJLevel19.php")
@router.post("/downloadGJLevel20.php")
@router.post("/downloadGJLevel21.php")
@router.post("/downloadGJLevel22.php")
@router.post("/incl/levels/downloadGJLevel.php")
async def download_level(request: Request):
    form = await _form(request)
    raw_level_id = _value(form, "levelID")
    if not re.fullmatch(r"-?[0-9]{1,10}", raw_level_id):
        return PlainTextResponse("-1")
    requested_id = int(raw_level_id)
    if requested_id == 0:
        return PlainTextResponse("-1")

    db: aiosqlite.Connection = request.state.db
    feature_id = 0
    is_daily = requested_id in (-1, -2, -3)
    level_id = requested_id
    if is_daily:
        feature_type = {-1: 0, -2: 1, -3: 2}[requested_id]
        daily = await _current_daily(db, feature_type)
        if daily is None:
            return PlainTextResponse("-1")
        level_id = int(daily["levelID"])
        feature_id = int(daily["feaID"])
        if feature_type == 1:
            feature_id += 100001
        elif feature_type == 2:
            feature_id += 200001

    cursor = await db.execute("SELECT * FROM levels WHERE levelID = ?", (level_id,))
    level = await cursor.fetchone()
    if level is None:
        level_path = LEVELS_PATH / str(level_id)
        if level_path.is_file():
            logger.error(
                "Level %s has a payload file at %s but no matching levels database row",
                level_id,
                level_path,
            )
        return PlainTextResponse("-1")
    client_ip = get_client_ip(request)
    if _number(level, "unlisted2") != 0 and not await _may_view_private_level(
        db, form, level, client_ip
    ):
        return PlainTextResponse("-1")

    game_version = number_field(_value(form, "gameVersion"), 1)
    binary_version = number_field(_value(form, "binaryVersion"), 0)
    if form.get("inc", [""])[0] not in ("", "0"):
        try:
            download_ip = ipaddress.ip_address(client_ip or "").packed
        except ValueError:
            download_ip = b""
        count_cursor = await db.execute(
            "SELECT count(*) FROM actions_downloads WHERE levelID = ? AND ip = ?",
            (level_id, download_ip),
        )
        if int((await count_cursor.fetchone())[0]) < 2:
            await db.execute(
                "UPDATE levels SET downloads = downloads + 1 WHERE levelID = ?", (level_id,)
            )
            await db.execute(
                "INSERT INTO actions_downloads (levelID, ip) VALUES (?, ?)",
                (level_id, download_ip),
            )
            await db.commit()
            level = await (await db.execute(
                "SELECT * FROM levels WHERE levelID = ?", (level_id,)
            )).fetchone()

    password = str(_number(level, "password"))
    if await has_ip_permission(db, client_ip, "actionFreeCopy"):
        password = "1"
    xor_password = password
    description = _text(level, "levelDesc")
    if game_version > 19:
        if password != "0":
            xor_password = base64.b64encode(xor_cipher(password.encode(), 26364)).decode("ascii")
    else:
        try:
            description = clean_field(decode_urlsafe_base64(description).decode("utf-8", "replace"))
        except (ValueError, base64.binascii.Error):
            description = ""

    level_path = LEVELS_PATH / str(level_id)
    level_source = "database"
    try:
        level_bytes = await asyncio.to_thread(_read_level_file, level_path)
        level_string = _decode_level_data(level_bytes)
        level_source = "file"
    except FileNotFoundError:
        level_string = ""
    except (
        OSError,
        EOFError,
        UnicodeDecodeError,
        ValueError,
        base64.binascii.Error,
        zlib.error,
    ):
        logger.exception(
            "Could not read level data from %s; trying the database copy", level_path
        )
        level_string = ""

    if not level_string:
        level_source = "database"
        level_string = _text(level, "levelString")
        try:
            level_string = _decode_level_data(level_string.encode("utf-8"))
        except (
            OSError,
            EOFError,
            UnicodeDecodeError,
            ValueError,
            base64.binascii.Error,
            zlib.error,
        ):
            logger.exception("Could not decode database level data for level %s", level_id)
            return PlainTextResponse("-1")
    if not level_string:
        logger.error(
            "Level %s has no stored level data; restore data/levels or levels.levelString",
            level_id,
        )
        return PlainTextResponse("-1")
    if game_version > 18 and level_string.startswith("kS1"):
        level_string = compress_kS1(level_string)
    if game_version >= 22 and binary_version >= 51:
        logger.info(
            "GD 2.209 level download id=%s source=%s wire_bytes=%s",
            level_id,
            level_source,
            len(level_string.encode("utf-8")),
        )

    fields = [
        ("1", level_id), ("2", _text(level, "levelName")), ("3", description),
        ("4", level_string), ("5", _number(level, "levelVersion")),
        ("6", _number(level, "userID")), ("8", "10"), ("9", _number(level, "starDifficulty")),
        ("10", _number(level, "downloads")), ("11", "1"), ("12", _number(level, "audioTrack")),
        ("13", _number(level, "gameVersion")), ("14", _number(level, "likes")),
        ("17", _number(level, "starDemon")), ("43", _number(level, "starDemonDiff")),
        ("25", _number(level, "starAuto")), ("18", _number(level, "starStars")),
        ("19", _number(level, "starFeatured")), ("42", _number(level, "starEpic")),
        ("45", _number(level, "objects")), ("15", _number(level, "levelLength")),
        ("30", _number(level, "original")), ("31", _number(level, "twoPlayer")),
        ("28", _format_timestamp(_number(level, "uploadDate"))),
        ("29", _format_timestamp(_number(level, "updateDate"))),
        ("35", _number(level, "songID")), ("36", _text(level, "extraString")),
        ("37", _number(level, "coins")), ("38", _number(level, "starCoins")),
        ("39", _number(level, "requestedStars")), ("46", _number(level, "wt")),
        ("47", _number(level, "wt2")), ("48", _text(level, "settingsString")),
        ("40", _number(level, "isLDM")), ("27", xor_password),
        ("52", _text(level, "songIDs")), ("53", _text(level, "sfxIDs")),
        ("57", _number(level, "ts")),
    ]
    if game_version >= 22 and binary_version >= 51:
        fields.extend((
            ("62", _number(level, "uploadDate")),
            ("63", _number(level, "updateDate")),
        ))
    response = ":".join(f"{key}:{value}" for key, value in fields)
    if is_daily:
        response += f":41:{feature_id}"
    if form.get("extras", [""])[0] not in ("", "0"):
        response += ":26:" + _text(level, "levelInfo")

    hash_string = gen_solo(level_string)
    check_string = ",".join(
        str(value) for value in (
            _number(level, "userID"), _number(level, "starStars"), _number(level, "starDemon"),
            level_id, _number(level, "starCoins"), _number(level, "starFeatured"),
            int(password), feature_id,
        )
    )
    response += f"#{hash_string}#{gen_solo2(check_string)}"
    if is_daily:
        account_cursor = await db.execute(
            "SELECT userName, extID FROM users WHERE userID = ?", (_number(level, "userID"),)
        )
        user = await account_cursor.fetchone()
        if user:
            ext_id = user["extID"] if str(user["extID"]).isdigit() else 0
            response += f"#{_number(level, 'userID')}:{user['userName']}:{ext_id}"
    elif binary_version == 30:
        response += "#" + check_string
    return PlainTextResponse(response)


LEVEL_FIELDS = (
    "levelName", "gameVersion", "binaryVersion", "userName", "levelDesc",
    "levelVersion", "levelLength", "audioTrack", "auto", "password", "original",
    "twoPlayer", "songID", "objects", "coins", "requestedStars", "extraString",
    "levelString", "levelInfo", "secret", "uploadDate", "userID", "extID", "updateDate",
    "unlisted", "hostname", "isLDM", "wt", "wt2", "unlisted2", "settingsString",
    "songIDs", "sfxIDs", "ts",
)


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=".level-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as target:
            target.write(content)
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


@router.post("/uploadGJLevel.php")
@router.post("/uploadGJLevel19.php")
@router.post("/uploadGJLevel20.php")
@router.post("/uploadGJLevel21.php")
@router.post("/incl/levels/uploadGJLevel.php")
async def upload_level(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    game_version = number_field(_value(form, "gameVersion"), 0)
    client_ip = get_client_ip(request) or ""
    account = await authenticated_account(db, form, client_ip or None)
    if account is not None:
        ext_id = str(account["accountID"])
    elif settings.unregistered_submissions and game_version < 20:
        ext_id = clean_field(_value(form, "udid"))
        if not ext_id or ext_id.isdigit() or len(ext_id) > 128:
            return PlainTextResponse("-1")
    else:
        return PlainTextResponse("-1")

    level_name = clean_name(_value(form, "levelName"))
    if not level_name:
        return PlainTextResponse("-1")
    raw_level = _value(form, "levelString")
    level_bytes = raw_level.encode("utf-8")
    if not level_bytes or len(level_bytes) > 10 * 1024 * 1024:
        return PlainTextResponse("-1")

    supplied_desc = clean_field(_value(form, "levelDesc"))
    if game_version < 20:
        raw_desc = supplied_desc
        encoded_desc = encode_urlsafe_base64(raw_desc.encode("utf-8"))
    else:
        encoded_desc = supplied_desc
        try:
            raw_desc = decode_urlsafe_base64(encoded_desc).decode("utf-8", "replace")
        except (ValueError, base64.binascii.Error):
            return PlainTextResponse("-1")
    if "<c" in raw_desc:
        open_tags = raw_desc.count("<c") - raw_desc.count("</c>")
        if open_tags > 0:
            raw_desc += "</c>" * open_tags
            encoded_desc = encode_urlsafe_base64(raw_desc.encode("utf-8"))

    now = int(time.time())
    user_name = clean_name(_value(form, "userName")) or (
        str(account["userName"]) if account is not None else "Undefined"
    )
    cursor = await db.execute("SELECT userID FROM users WHERE extID = ?", (ext_id,))
    user = await cursor.fetchone()
    if user is None:
        cursor = await db.execute(
            "INSERT INTO users (isRegistered, extID, userName) VALUES (?, ?, ?)",
            (int(account is not None), ext_id, user_name),
        )
        user_id = int(cursor.lastrowid)
        await db.commit()
    else:
        user_id = int(user["userID"])

    recent = await db.execute(
        """SELECT 1 FROM levels
           WHERE uploadDate > ? AND (userID = ? OR hostname = ?) LIMIT 1""",
        (now - 60, user_id, client_ip),
    )
    if await recent.fetchone():
        return PlainTextResponse("-1")

    unlisted1 = _value(form, "unlisted1")
    unlisted = number_field(
        unlisted1 if unlisted1 not in ("", "0") else _value(form, "unlisted"), 0
    )
    unlisted2 = number_field(_value(form, "unlisted2"), unlisted)
    values = {
        "levelName": level_name,
        "gameVersion": game_version,
        "binaryVersion": number_field(_value(form, "binaryVersion")),
        "userName": user_name,
        "levelDesc": encoded_desc,
        "levelVersion": number_field(_value(form, "levelVersion"), 1),
        "levelLength": number_field(_value(form, "levelLength")),
        "audioTrack": number_field(_value(form, "audioTrack")),
        "auto": number_field(_value(form, "auto")),
        "password": (
            number_field(_value(form, "password"))
            if "password" in form
            else (1 if game_version < 18 else 0)
        ),
        "original": number_field(_value(form, "original")),
        "twoPlayer": number_field(_value(form, "twoPlayer")),
        "songID": number_field(_value(form, "songID")),
        "objects": number_field(_value(form, "objects")),
        "coins": number_field(_value(form, "coins")),
        "requestedStars": number_field(_value(form, "requestedStars")),
        "extraString": clean_field(
            _value(form, "extraString")
            or "29_29_29_40_29_29_29_29_29_29_29_29_29_29_29_29"
        ),
        "levelString": "",
        "levelInfo": clean_field(_value(form, "levelInfo")),
        "secret": clean_field(_value(form, "secret")),
        "uploadDate": now,
        "userID": user_id,
        "extID": ext_id,
        "updateDate": now,
        "unlisted": unlisted,
        "hostname": client_ip,
        "isLDM": number_field(_value(form, "ldm")),
        "wt": number_field(_value(form, "wt")),
        "wt2": number_field(_value(form, "wt2")),
        "unlisted2": unlisted2,
        "settingsString": clean_field(_value(form, "settingsString")),
        "songIDs": number_list(_value(form, "songIDs")),
        "sfxIDs": number_list(_value(form, "sfxIDs")),
        "ts": number_field(_value(form, "ts")),
    }

    existing = await db.execute(
        "SELECT levelID, uploadDate FROM levels WHERE levelName = ? AND userID = ? LIMIT 1",
        (level_name, user_id),
    )
    previous = await existing.fetchone()
    level_path: Path | None = None
    previous_file: bytes | None = None
    try:
        await db.execute("BEGIN IMMEDIATE")
        if previous:
            level_id = int(previous["levelID"])
            values["uploadDate"] = int(previous["uploadDate"])
            level_path = LEVELS_PATH / str(level_id)
            if level_path.is_file():
                previous_file = await asyncio.to_thread(level_path.read_bytes)
            assignments = ", ".join(f"{column} = ?" for column in LEVEL_FIELDS)
            await db.execute(
                f"UPDATE levels SET {assignments} WHERE levelID = ?",
                [values[column] for column in LEVEL_FIELDS] + [level_id],
            )
        else:
            columns = ", ".join(LEVEL_FIELDS)
            placeholders = ", ".join("?" for _ in LEVEL_FIELDS)
            cursor = await db.execute(
                f"INSERT INTO levels ({columns}) VALUES ({placeholders})",
                [values[column] for column in LEVEL_FIELDS],
            )
            level_id = int(cursor.lastrowid)
            level_path = LEVELS_PATH / str(level_id)

        await asyncio.to_thread(_atomic_write, level_path, level_bytes)
        await db.commit()
        return PlainTextResponse(str(level_id))
    except (OSError, aiosqlite.Error, OverflowError, ValueError):
        logger.exception("Level upload failed for submitter %s", ext_id)
        await db.rollback()
        if level_path is not None:
            if previous_file is None:
                await asyncio.to_thread(level_path.unlink, missing_ok=True)
            else:
                await asyncio.to_thread(_atomic_write, level_path, previous_file)
        return PlainTextResponse("-1")
