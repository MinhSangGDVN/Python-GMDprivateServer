from __future__ import annotations


import asyncio
import logging
import os
import time
from pathlib import Path

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from gdps.client_ip import get_client_ip
from .config import ROOT, settings
from .game_auth import authenticated_account
from .geometry_dash import (
    clean_field,
    decode_urlsafe_base64,
    encode_urlsafe_base64,
    number_field,
)
from .level_api import _form, _value

router = APIRouter()
LEVELS_PATH = ROOT / "data" / "levels"
logger = logging.getLogger(__name__)


async def update_level_description(request: Request):
    form = await _form(request)
    level_id = number_field(_value(form, "levelID"))
    if not level_id:
        return PlainTextResponse("-1")
    game_version = number_field(_value(form, "gameVersion"))
    ext_id: str | None = None
    if settings.unregistered_submissions and game_version < 20:
        udid = clean_field(_value(form, "udid"))
        if udid:
            if udid.isdigit() or len(udid) > 128:
                return PlainTextResponse("-1")
            ext_id = udid
    if ext_id is None:
        account = await authenticated_account(
            request.state.db,
            form,
            get_client_ip(request),
        )
        if account is None:
            return PlainTextResponse("-1")
        ext_id = str(account["accountID"])

    encoded_description = clean_field(_value(form, "levelDesc"))
    try:
        raw_description = decode_urlsafe_base64(encoded_description).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return PlainTextResponse("-1")
    if "<c" in raw_description:
        unclosed_tags = raw_description.count("<c") - raw_description.count("</c>")
        if unclosed_tags > 0:
            raw_description += "</c>" * unclosed_tags
            encoded_description = encode_urlsafe_base64(raw_description.encode("utf-8"))
    await request.state.db.execute(
        "UPDATE levels SET levelDesc=? WHERE levelID=? AND extID=?",
        (encoded_description, level_id, ext_id),
    )
    await request.state.db.commit()
    return PlainTextResponse("1")


async def delete_user_level(request: Request):
    form = await _form(request)
    account = await authenticated_account(
        request.state.db,
        form,
        get_client_ip(request),
    )
    level_id = number_field(_value(form, "levelID"))
    if account is None or level_id <= 0:
        return PlainTextResponse("-1")
    db: aiosqlite.Connection = request.state.db
    account_id = int(account["accountID"])
    cursor = await db.execute("SELECT userID FROM users WHERE extID=?", (str(account_id),))
    user = await cursor.fetchone()
    if user is None:
        cursor = await db.execute(
            "INSERT INTO users (isRegistered, extID, userName) VALUES (1, ?, ?)",
            (str(account_id), str(account["userName"])),
        )
        user_id = int(cursor.lastrowid)
        await db.commit()
    else:
        user_id = int(user["userID"])

    source = LEVELS_PATH / str(level_id)
    deleted_dir = LEVELS_PATH / "deleted"
    destination = deleted_dir / str(level_id)
    moved = False
    try:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute(
            "DELETE FROM levels WHERE levelID=? AND userID=? AND starStars=0",
            (level_id, user_id),
        )
        await db.execute(
            "INSERT INTO actions (type, value, timestamp, value2) VALUES (8, ?, ?, ?)",
            (str(level_id), int(time.time()), str(user_id)),
        )
        if cursor.rowcount and source.is_file():
            if destination.exists():
                raise FileExistsError(f"Deleted level file already exists: {destination}")
            await asyncio.to_thread(deleted_dir.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(os.replace, source, destination)
            moved = True
        await db.commit()
    except (OSError, aiosqlite.Error):
        logger.exception("Could not delete level %s for account %s", level_id, account_id)
        await db.rollback()
        if moved:
            await asyncio.to_thread(os.replace, destination, source)
        return PlainTextResponse("-1")
    return PlainTextResponse("1")


async def report_level(request: Request):
    form = await _form(request)
    level_id = number_field(_value(form, "levelID"))
    client_ip = get_client_ip(request) or ""
    if level_id <= 0 or not client_ip:
        return PlainTextResponse("-1")
    db: aiosqlite.Connection = request.state.db
    try:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute(
            "SELECT ID FROM reports WHERE levelID=? AND hostname=? LIMIT 1",
            (level_id, client_ip),
        )
        if await cursor.fetchone():
            await db.rollback()
            return PlainTextResponse("-1")
        cursor = await db.execute(
            "INSERT INTO reports (levelID, hostname) VALUES (?, ?)",
            (level_id, client_ip),
        )
        report_id = int(cursor.lastrowid)
        await db.commit()
    except aiosqlite.Error:
        logger.exception("Could not record report for level %s", level_id)
        await db.rollback()
        return PlainTextResponse("-1")
    return PlainTextResponse(str(report_id))


router.add_api_route(
    "/updateGJDesc.php", update_level_description, methods=["POST"]
)
router.add_api_route("/updateGJDesc20.php", update_level_description, methods=["POST"])
router.add_api_route(
    "/incl/levels/updateGJDesc.php", update_level_description, methods=["POST"]
)
router.add_api_route("/deleteGJLevelUser.php", delete_user_level, methods=["POST"])
router.add_api_route("/deleteGJLevelUser20.php", delete_user_level, methods=["POST"])
router.add_api_route(
    "/incl/levels/deleteGJLevelUser.php", delete_user_level, methods=["POST"]
)
router.add_api_route("/reportGJLevel.php", report_level, methods=["POST"])
router.add_api_route("/incl/levels/reportGJLevel.php", report_level, methods=["POST"])
