from __future__ import annotations

import base64
import logging
import secrets
import time
from urllib.parse import parse_qs

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from .config import settings
from .discord import get_discord_username, send_discord_message
from .geometry_dash import xor_cipher
from .security import hash_gjp2, hash_password

router = APIRouter()
logger = logging.getLogger(__name__)


async def _query(request: Request) -> dict[str, list[str]]:
    return parse_qs(request.url.query, keep_blank_values=True)


def _param(query: dict[str, list[str]], name: str) -> str:
    return query.get(name, [""])[0]


def _discord_id(value: str) -> bool:
    return value.isascii() and value.isdigit() and value != "0" and len(value) <= 20


def _authorized(query: dict[str, list[str]]) -> bool:
    supplied = _param(query, "secret")
    return (
        settings.discord_enabled
        and bool(settings.discord_secret)
        and secrets.compare_digest(settings.discord_secret, supplied)
    )


def _disabled() -> PlainTextResponse:
    return PlainTextResponse("Discord integration is disabled.")


@router.get("/tools/bot/discordLinkReq.php")
async def request_discord_link(request: Request):
    query = await _query(request)
    if not settings.discord_enabled:
        return _disabled()
    if not _authorized(query):
        return PlainTextResponse("-1")
    discord_id = _param(query, "discordID")
    username = _param(query, "account")
    if not _discord_id(discord_id) or not username or len(username) > 255:
        return PlainTextResponse("-1")

    db: aiosqlite.Connection = request.state.db
    account_cursor = await db.execute(
        "SELECT accountID, discordLinkReq FROM accounts WHERE userName = ? COLLATE NOCASE",
        (username,),
    )
    account = await account_cursor.fetchone()
    if account is None:
        return PlainTextResponse("This account doesn't exist.")
    if int(account["discordLinkReq"] or 0) != 0:
        return PlainTextResponse("This user has an ongoing link request already")

    try:
        discord_name = await get_discord_username(settings, discord_id)
    except RuntimeError:
        logger.exception("Could not retrieve Discord user for account link request")
        return PlainTextResponse("Discord user lookup failed.", status_code=502)

    try:
        await db.execute("BEGIN IMMEDIATE")
        account_cursor = await db.execute(
            "SELECT accountID, discordLinkReq FROM accounts WHERE accountID = ?",
            (int(account["accountID"]),),
        )
        account = await account_cursor.fetchone()
        if account is None:
            await db.rollback()
            return PlainTextResponse("This account doesn't exist.")
        if int(account["discordLinkReq"] or 0) != 0:
            await db.rollback()
            return PlainTextResponse("This user has an ongoing link request already")
        linked_cursor = await db.execute(
            "SELECT 1 FROM accounts WHERE discordID = ? OR discordLinkReq = ? LIMIT 1",
            (discord_id, discord_id),
        )
        if await linked_cursor.fetchone():
            await db.rollback()
            return PlainTextResponse(
                "You're linked or have sent a link request to a different account already"
            )
        await db.execute(
            "UPDATE accounts SET discordLinkReq = ? WHERE accountID = ?",
            (discord_id, int(account["accountID"])),
        )
        message = (
            f"The Discord account '{discord_name}' has attempted to link to this GDPS account. "
            "If that was you, please comment '!discord accept' on your profile. "
            "If it wasn't you, please comment '!discord deny'. "
            "If you ever wish to unlink, please comment '!discord unlink'."
        )
        encrypted = base64.b64encode(xor_cipher(message.encode("utf-8"), 14251)).decode("ascii")
        await db.execute(
            """INSERT INTO messages
               (subject, body, accID, userID, userName, toAccountID, secret, timestamp)
               VALUES (?, ?, 263, 388, 'GDPS Bot', ?, 'Automatic Message', ?)""",
            (
                "TmV3IEFjY291bnQgTGluayBSZXF1ZXN0",
                encrypted,
                int(account["accountID"]),
                int(time.time()),
            ),
        )
        await db.commit()
    except aiosqlite.Error:
        await db.rollback()
        logger.exception("Could not store Discord link request")
        return PlainTextResponse("Discord link request failed.", status_code=500)
    return PlainTextResponse(
        "Link request has been succesfully sent, please check your in-game messages"
    )


@router.get("/tools/bot/discordLinkUnlink.php")
async def unlink_discord(request: Request):
    query = await _query(request)
    if not settings.discord_enabled:
        return _disabled()
    if not _authorized(query):
        return PlainTextResponse("-1")
    discord_id = _param(query, "discordID")
    if not _discord_id(discord_id):
        return PlainTextResponse("-1")

    db: aiosqlite.Connection = request.state.db
    message = "You're not linked to an account."
    try:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute("UPDATE accounts SET discordID = 0 WHERE discordID = ?", (discord_id,))
        if cursor.rowcount > 0:
            message = "Your GDPS account has been unlinked."
        cursor = await db.execute(
            "UPDATE accounts SET discordLinkReq = 0 WHERE discordLinkReq = ?", (discord_id,)
        )
        if cursor.rowcount > 0:
            message = "Your link request has been cancelled."
        await db.commit()
    except aiosqlite.Error:
        await db.rollback()
        logger.exception("Could not unlink Discord account")
        return PlainTextResponse("Discord unlink failed.", status_code=500)
    return PlainTextResponse(message)


@router.get("/tools/bot/discordLinkTransferRoles.php")
async def transfer_discord_roles(request: Request):
    query = await _query(request)
    if not settings.discord_enabled:
        return _disabled()
    if not _authorized(query):
        return PlainTextResponse("-1")
    discord_id = _param(query, "discordID")
    if not _discord_id(discord_id):
        return PlainTextResponse("-1")
    role_ids_text = _param(query, "roles")
    if role_ids_text:
        pieces = role_ids_text.split(",")
        if any(not piece.isascii() or not piece.isdigit() for piece in pieces):
            return PlainTextResponse("-1")
        role_ids = list(dict.fromkeys(int(piece) for piece in pieces))
    else:
        role_ids = []

    db: aiosqlite.Connection = request.state.db
    linked = await db.execute("SELECT accountID FROM accounts WHERE discordID = ?", (discord_id,))
    account = await linked.fetchone()
    if account is None:
        return PlainTextResponse(
            f"Your Discord account isn't linked to a GDPS account <@{discord_id}>"
        )
    try:
        if role_ids:
            placeholders = ",".join("?" for _ in role_ids)
            valid_cursor = await db.execute(
                f"SELECT roleID FROM roles WHERE roleID IN ({placeholders})", role_ids
            )
            valid_ids = {int(row["roleID"]) for row in await valid_cursor.fetchall()}
            if valid_ids != set(role_ids):
                return PlainTextResponse("-1")
        await db.execute("BEGIN IMMEDIATE")
        await db.execute("DELETE FROM roleassign WHERE accountID = ?", (int(account["accountID"]),))
        for role_id in role_ids:
            await db.execute(
                "INSERT INTO roleassign (roleID, accountID) VALUES (?, ?)",
                (role_id, int(account["accountID"])),
            )
        await db.commit()
    except aiosqlite.Error:
        await db.rollback()
        logger.exception("Could not transfer Discord roles")
        return PlainTextResponse("Role transfer failed.", status_code=500)
    return PlainTextResponse(f"Roles transferred! <@{discord_id}>")


@router.get("/tools/bot/discordLinkResetPass.php")
async def reset_discord_password(request: Request):
    query = await _query(request)
    if not settings.discord_enabled:
        return _disabled()
    if not _authorized(query):
        return PlainTextResponse("-1")
    discord_id = _param(query, "discordID")
    if not _discord_id(discord_id):
        return PlainTextResponse("-1")

    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        "SELECT accountID FROM accounts WHERE discordID = ? LIMIT 1", (discord_id,)
    )
    account = await cursor.fetchone()
    if account is None:
        return PlainTextResponse("Your Discord account isn't linked to a GDPS account.")
    new_password = secrets.token_urlsafe(15)
    try:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "UPDATE accounts SET password = ?, gjp2 = ? WHERE accountID = ?",
            (hash_password(new_password), hash_gjp2(new_password), int(account["accountID"])),
        )
        await send_discord_message(
            settings,
            discord_id,
            f"Your GDPS password was reset to: {new_password}. Change it after signing in.",
        )
        await db.commit()
    except (aiosqlite.Error, RuntimeError):
        await db.rollback()
        logger.exception("Discord password reset failed")
        return PlainTextResponse("Password reset failed; contact the server owner.", status_code=502)
    return PlainTextResponse("Please check your DMs")
