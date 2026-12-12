from __future__ import annotations


import datetime as dt
import re
import time

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from gdps.client_ip import get_client_ip
from .game_auth import authenticated_account
from .geometry_dash import clean_field, number_field
from .level_api import _form, _value

router = APIRouter()


def _date(value: int) -> str:
    stamp = dt.datetime.fromtimestamp(value)
    return f"{stamp.day:02}/{stamp.month:02}/{stamp.year} {stamp.hour}.{stamp.minute:02}"


async def _auth(request: Request, form: dict[str, list[str]]):
    return await authenticated_account(
        request.state.db, form, get_client_ip(request)
    )


async def _peer_user(db: aiosqlite.Connection, account_id: int):
    cursor = await db.execute(
        "SELECT userName, userID, extID FROM users WHERE extID=? LIMIT 1",
        (str(account_id),),
    )
    return await cursor.fetchone()


@router.post("/uploadGJMessage.php")
@router.post("/uploadGJMessage20.php")
@router.post("/incl/messages/uploadGJMessage.php")
async def upload_message(request: Request):
    form = await _form(request)
    account = await _auth(request, form)
    target_text = _value(form, "toAccountID")
    target = number_field(target_text)
    if account is None or not target or target_text != str(target):
        return PlainTextResponse("-1")
    sender = int(account["accountID"])
    if sender == target:
        return PlainTextResponse("-1")
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        "SELECT 1 FROM blocks WHERE person1=? AND person2=? LIMIT 1", (target, sender)
    )
    if await cursor.fetchone():
        return PlainTextResponse("-1")
    cursor = await db.execute("SELECT mS FROM accounts WHERE accountID=?", (target,))
    settings_row = await cursor.fetchone()
    if settings_row is None:
        return PlainTextResponse("-1")
    message_setting = int(settings_row["mS"] or 0)
    cursor = await db.execute(
        """SELECT 1 FROM friendships
           WHERE (person1=? AND person2=?) OR (person1=? AND person2=?) LIMIT 1""",
        (sender, target, target, sender),
    )
    is_friend = await cursor.fetchone() is not None
    if message_setting == 2 or (message_setting != 0 and not is_friend):
        return PlainTextResponse("-1")

    user = await _peer_user(db, sender)
    if user is None:
        cursor = await db.execute(
            "INSERT INTO users (isRegistered, extID, userName) VALUES (1, ?, ?)",
            (str(sender), str(account["userName"])),
        )
        user_id = int(cursor.lastrowid)
        username = str(account["userName"])
    else:
        user_id = int(user["userID"])
        username = str(user["userName"])
    await db.execute(
        """INSERT INTO messages
           (subject, body, accID, userID, userName, toAccountID, secret, timestamp, isNew)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)""",
        (
            clean_field(_value(form, "subject")),
            clean_field(_value(form, "body")),
            sender,
            user_id,
            clean_field(username),
            target,
            clean_field(_value(form, "secret")),
            int(time.time()),
        ),
    )
    await db.commit()
    return PlainTextResponse("1")


@router.post("/getGJMessages.php")
@router.post("/getGJMessages20.php")
@router.post("/incl/messages/getGJMessages.php")
async def get_messages(request: Request):
    form = await _form(request)
    account = await _auth(request, form)
    if account is None:
        return PlainTextResponse("-1")
    account_id = int(account["accountID"])
    get_sent = _value(form, "getSent") == "1"
    page = number_field(_value(form, "page"))
    offset = min(page * 10, 2_147_483_647)
    owner_column = "accID" if get_sent else "toAccountID"
    peer_column = "toAccountID" if get_sent else "accID"
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        f"""SELECT messageID, {peer_column} AS peerID, subject, isNew, timestamp
            FROM messages WHERE {owner_column}=?
            ORDER BY messageID DESC LIMIT 10 OFFSET ?""",
        (account_id, offset),
    )
    messages = await cursor.fetchall()
    cursor = await db.execute(
        f"SELECT count(*) FROM messages WHERE {owner_column}=?", (account_id,)
    )
    total = int((await cursor.fetchone())[0])
    if total == 0:
        return PlainTextResponse("-2")
    records: list[str] = []
    for message in messages:
        peer = await _peer_user(db, int(message["peerID"]))
        if peer is None:
            continue
        ext_id = str(peer["extID"])
        if not ext_id.isdigit():
            ext_id = "0"
        records.append(
            ":".join(
                f"{key}:{value}"
                for key, value in (
                    ("6", clean_field(peer["userName"])), ("3", peer["userID"]),
                    ("2", ext_id), ("1", message["messageID"]),
                    ("4", clean_field(message["subject"])), ("8", message["isNew"]),
                    ("9", int(get_sent)), ("7", _date(int(message["timestamp"]))),
                )
            )
        )
    return PlainTextResponse("|".join(records) + f"#{total}:{offset}:10")


@router.post("/downloadGJMessage.php")
@router.post("/downloadGJMessage20.php")
@router.post("/incl/messages/downloadGJMessage.php")
async def download_message(request: Request):
    form = await _form(request)
    account = await _auth(request, form)
    message_id = number_field(_value(form, "messageID"))
    if account is None or not message_id:
        return PlainTextResponse("-1")
    account_id = int(account["accountID"])
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        """SELECT accID, toAccountID, timestamp, messageID, subject, isNew, body
           FROM messages WHERE messageID=? AND (accID=? OR toAccountID=?) LIMIT 1""",
        (message_id, account_id, account_id),
    )
    message = await cursor.fetchone()
    if message is None:
        return PlainTextResponse("-1")
    is_sender = _value(form, "isSender") not in ("", "0")
    if is_sender:
        peer_id = int(message["toAccountID"])
    else:
        peer_id = int(message["accID"])
        await db.execute(
            "UPDATE messages SET isNew=1 WHERE messageID=? AND toAccountID=?",
            (message_id, account_id),
        )
        await db.commit()
    peer = await _peer_user(db, peer_id)
    if peer is None:
        return PlainTextResponse("-1")
    ext_id = str(peer["extID"])
    if not ext_id.isdigit():
        ext_id = "0"
    fields = (
        ("6", clean_field(peer["userName"])), ("3", peer["userID"]), ("2", ext_id),
        ("1", message["messageID"]), ("4", clean_field(message["subject"])),
        ("8", message["isNew"]), ("9", int(is_sender)), ("5", clean_field(message["body"])),
        ("7", _date(int(message["timestamp"]))),
    )
    return PlainTextResponse(":".join(f"{key}:{value}" for key, value in fields))


@router.post("/deleteGJMessages.php")
@router.post("/deleteGJMessages20.php")
@router.post("/incl/messages/deleteGJMessages.php")
async def delete_messages(request: Request):
    form = await _form(request)
    account = await _auth(request, form)
    if account is None:
        return PlainTextResponse("-1")
    account_id = int(account["accountID"])
    messages = _value(form, "messages")
    db: aiosqlite.Connection = request.state.db
    if messages:
        if len(messages) > 400 or not re.fullmatch(r"[0-9]+(?:,[0-9]+)*", messages):
            return PlainTextResponse("-1")
        identifiers = list(dict.fromkeys(int(item) for item in messages.split(",")))
        if len(identifiers) > 10 or any(item <= 0 for item in identifiers):
            return PlainTextResponse("-1")
        placeholders = ",".join("?" for _ in identifiers)
        for column in ("accID", "toAccountID"):
            await db.execute(
                f"DELETE FROM messages WHERE messageID IN ({placeholders}) AND {column}=?",
                (*identifiers, account_id),
            )
    else:
        message_id = number_field(_value(form, "messageID"))
        if not message_id:
            return PlainTextResponse("-1")
        await db.execute(
            "DELETE FROM messages WHERE messageID=? AND (accID=? OR toAccountID=?)",
            (message_id, account_id, account_id),
        )
    await db.commit()
    return PlainTextResponse("1")
