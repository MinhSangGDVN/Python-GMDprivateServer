from __future__ import annotations


import datetime as dt
from decimal import Decimal, ROUND_HALF_DOWN
import re

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from gdps.client_ip import get_client_ip
from .game_auth import authenticated_account
from .geometry_dash import clean_field, number_field
from .level_api import _form, _value

router = APIRouter()


def _out(value: object) -> str:
    return clean_field("" if value is None else value)


def _int(row: aiosqlite.Row | None, key: str, default: int = 0) -> int:
    if row is None:
        return default
    try:
        return int(row[key] or 0)
    except (KeyError, TypeError, ValueError):
        return default


def _date(value: int) -> str:
    stamp = dt.datetime.fromtimestamp(value)
    return f"{stamp.day:02}/{stamp.month:02}/{stamp.year} {stamp.hour}.{stamp.minute:02}"


def _account_id(value: str) -> int | None:
    if not re.fullmatch(r"[0-9]{1,10}", value):
        return None
    account_id = int(value)
    return account_id if 0 < account_id <= 2_147_483_647 else None


async def _auth(request: Request, form: dict[str, list[str]]) -> aiosqlite.Row | None:
    return await authenticated_account(
        request.state.db, form, get_client_ip(request)
    )


@router.post("/getGJUsers.php")
@router.post("/getGJUsers20.php")
@router.post("/incl/profiles/getGJUsers.php")
async def get_users(request: Request):
    form = await _form(request)
    search = clean_field(_value(form, "str"))[:255]
    page = number_field(_value(form, "page"), 0)
    offset = min(page * 10, 2_147_483_647)
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        """SELECT userName, userID, coins, userCoins, icon, color1, color2, color3,
                  iconType, special, extID, stars, creatorPoints, demons, diamonds, moons
           FROM users
           WHERE userID = ? OR userName LIKE ?
           ORDER BY stars DESC LIMIT 10 OFFSET ?""",
        (search, f"%{search}%", offset),
    )
    users = await cursor.fetchall()
    if not users:
        return PlainTextResponse("-1")
    cursor = await db.execute(
        "SELECT count(*) FROM users WHERE userName LIKE ?", (f"%{search}%",)
    )
    count = int((await cursor.fetchone())[0])
    records: list[str] = []
    for user in users:
        ext_id = _out(user["extID"])
        if not ext_id.isdigit():
            ext_id = "0"
        creator_points = Decimal(str(user["creatorPoints"] or 0)).quantize(
            Decimal("1"), rounding=ROUND_HALF_DOWN
        )
        values = (
            ("1", user["userName"]), ("2", user["userID"]), ("13", user["coins"]),
            ("17", user["userCoins"]), ("9", user["icon"]), ("10", user["color1"]),
            ("11", user["color2"]), ("51", user["color3"]), ("14", user["iconType"]),
            ("15", user["special"]), ("16", ext_id), ("3", user["stars"]),
            ("8", creator_points), ("4", user["demons"]), ("46", user["diamonds"]),
            ("52", user["moons"]),
        )
        records.append(":".join(f"{key}:{_out(value)}" for key, value in values))
    return PlainTextResponse("|".join(records) + f"#{count}:{offset}:10")


@router.post("/getGJUserInfo.php")
@router.post("/getGJUserInfo20.php")
@router.post("/incl/profiles/getGJUserInfo.php")
async def get_user_info(request: Request):
    form = await _form(request)
    target_id = _account_id(_value(form, "targetAccountID"))
    if target_id is None:
        return PlainTextResponse("-1")
    me = 0
    if _value(form, "accountID") not in ("", "0"):
        account = await _auth(request, form)
        if account is None:
            return PlainTextResponse("-1")
        me = int(account["accountID"])

    db: aiosqlite.Connection = request.state.db
    blocked = await db.execute(
        """SELECT 1 FROM blocks
           WHERE (person1 = ? AND person2 = ?) OR (person1 = ? AND person2 = ?)
           LIMIT 1""",
        (target_id, me, me, target_id),
    )
    if await blocked.fetchone():
        return PlainTextResponse("-1")
    cursor = await db.execute("SELECT * FROM users WHERE extID = ?", (str(target_id),))
    user = await cursor.fetchone()
    if user is None:
        return PlainTextResponse("-1")
    cursor = await db.execute("SELECT * FROM accounts WHERE accountID = ?", (target_id,))
    account_info = await cursor.fetchone()

    cursor = await db.execute(
        "SELECT count(*) FROM users WHERE stars > ? AND isBanned = 0", (_int(user, "stars"),)
    )
    rank = int((await cursor.fetchone())[0]) + 1
    if _int(user, "isBanned"):
        rank = 0
    cursor = await db.execute(
        """SELECT COALESCE(MAX(r.modBadgeLevel), 0)
           FROM roleassign a JOIN roles r ON r.roleID = a.roleID
           WHERE a.accountID = ?""",
        (target_id,),
    )
    badge = int((await cursor.fetchone())[0])

    appendix = ""
    friend_state = 0
    incoming = None
    if me == target_id:
        cursor = await db.execute(
            "SELECT count(*) FROM messages WHERE toAccountID = ? AND isNew = 0", (me,)
        )
        messages = int((await cursor.fetchone())[0])
        cursor = await db.execute(
            "SELECT count(*) FROM friendreqs WHERE toAccountID = ?", (me,)
        )
        requests = int((await cursor.fetchone())[0])
        cursor = await db.execute(
            """SELECT count(*) FROM friendships
               WHERE (person1 = ? AND isNew2 = 1) OR (person2 = ? AND isNew1 = 1)""",
            (me, me),
        )
        new_friends = int((await cursor.fetchone())[0])
        appendix = f":38:{messages}:39:{requests}:40:{new_friends}"
    else:
        cursor = await db.execute(
            """SELECT ID, comment, uploadDate FROM friendreqs
               WHERE accountID = ? AND toAccountID = ? LIMIT 1""",
            (target_id, me),
        )
        incoming = await cursor.fetchone()
        if incoming:
            friend_state = 3
        cursor = await db.execute(
            "SELECT 1 FROM friendreqs WHERE toAccountID = ? AND accountID = ? LIMIT 1",
            (target_id, me),
        )
        if await cursor.fetchone():
            friend_state = 4
        cursor = await db.execute(
            """SELECT 1 FROM friendships
               WHERE (person1 = ? AND person2 = ?) OR (person2 = ? AND person1 = ?)
               LIMIT 1""",
            (me, target_id, me, target_id),
        )
        if await cursor.fetchone():
            friend_state = 1
        if incoming:
            appendix = (
                f":32:{incoming['ID']}:35:{_out(incoming['comment'])}"
                f":37:{_date(int(incoming['uploadDate']))}"
            )

    ext_id = _out(user["extID"])
    if not ext_id.isdigit():
        ext_id = "0"
    creator_points = Decimal(str(user["creatorPoints"] or 0)).quantize(
        Decimal("1"), rounding=ROUND_HALF_DOWN
    )
    profile_fields = (
        ("1", user["userName"]), ("2", user["userID"]), ("13", user["coins"]),
        ("17", user["userCoins"]), ("10", user["color1"]), ("11", user["color2"]),
        ("51", user["color3"]), ("3", user["stars"]), ("46", user["diamonds"]),
        ("52", user["moons"]), ("4", user["demons"]), ("8", creator_points),
        ("18", _int(account_info, "mS")), ("19", _int(account_info, "frS")),
        ("50", _int(account_info, "cS")), ("20", _out(account_info["youtubeurl"]) if account_info else ""),
        ("21", user["accIcon"]), ("22", user["accShip"]), ("23", user["accBall"]),
        ("24", user["accBird"]), ("25", user["accDart"]), ("26", user["accRobot"]),
        ("28", user["accGlow"]), ("43", user["accSpider"]), ("48", user["accExplosion"]),
        ("53", user["accSwing"]), ("54", user["accJetpack"]), ("30", rank), ("16", ext_id),
        ("31", friend_state), ("44", _out(account_info["twitter"]) if account_info else ""),
        ("45", _out(account_info["twitch"]) if account_info else ""), ("49", badge),
        ("55", _out(user["dinfo"])), ("56", _out(user["sinfo"])), ("57", _out(user["pinfo"])),
        ("58", _out(account_info["discord"]) if account_info else ""),
        ("59", _out(account_info["instagram"]) if account_info else ""),
        ("60", _out(account_info["tiktok"]) if account_info else ""),
        ("61", _out(account_info["custom"]) if account_info else ""),
    )
    return PlainTextResponse(
        ":".join(f"{key}:{_out(value)}" for key, value in profile_fields) + appendix + ":29:1"
    )


@router.post("/updateGJAccSettings.php")
@router.post("/updateGJAccSettings20.php")
@router.post("/incl/profiles/updateGJAccSettings.php")
async def update_account_settings(request: Request):
    form = await _form(request)
    account = await _auth(request, form)
    if account is None:
        return PlainTextResponse("-1")
    values = tuple(
        clean_field(_value(form, key))
        for key in ("mS", "frS", "cS", "yt", "twitter", "twitch", "instagram", "discord", "tiktok", "custom")
    )
    await request.state.db.execute(
        """UPDATE accounts SET mS=?, frS=?, cS=?, youtubeurl=?, twitter=?, twitch=?,
           instagram=?, discord=?, tiktok=?, custom=? WHERE accountID=?""",
        (*values, int(account["accountID"])),
    )
    await request.state.db.commit()
    return PlainTextResponse("1")


@router.post("/getGJUserList.php")
@router.post("/getGJUserList20.php")
@router.post("/incl/relationships/getGJUserList.php")
async def get_user_list(request: Request):
    form = await _form(request)
    account = await _auth(request, form)
    if account is None:
        return PlainTextResponse("-1")
    user_id = int(account["accountID"])
    try:
        list_type = int(_value(form, "type"))
    except ValueError:
        return PlainTextResponse("-1")
    if list_type == 0:
        cursor = await request.state.db.execute(
            """SELECT person1, isNew1, person2, isNew2 FROM friendships
               WHERE person1 = ? OR person2 = ?""",
            (user_id, user_id),
        )
        entries = await cursor.fetchall()
        targets = [
            (int(row["person2"] if int(row["person1"]) == user_id else row["person1"]),
             int(row["isNew2"] if int(row["person1"]) == user_id else row["isNew1"]))
            for row in entries
        ]
    elif list_type == 1:
        cursor = await request.state.db.execute(
            "SELECT person2 FROM blocks WHERE person1 = ?", (user_id,)
        )
        entries = await cursor.fetchall()
        targets = [(int(row["person2"]), 0) for row in entries]
    else:
        return PlainTextResponse("-1")
    if not targets:
        return PlainTextResponse("-2")
    target_states = {str(target): state for target, state in targets}
    placeholders = ",".join("?" for _ in target_states)
    cursor = await request.state.db.execute(
        f"""SELECT userName, userID, icon, color1, color2, iconType, special, extID
            FROM users WHERE extID IN ({placeholders}) ORDER BY userName ASC""",
        tuple(target_states),
    )
    users = await cursor.fetchall()
    if list_type == 0:
        await request.state.db.execute(
            "UPDATE friendships SET isNew1=0 WHERE person2=?", (user_id,)
        )
        await request.state.db.execute(
            "UPDATE friendships SET isNew2=0 WHERE person1=?", (user_id,)
        )
        await request.state.db.commit()
    if not users:
        return PlainTextResponse("-1")
    records = []
    for user in users:
        ext_id = _out(user["extID"])
        if not ext_id.isdigit():
            ext_id = "0"
        records.append(
            ":".join(
                f"{key}:{value}"
                for key, value in (
                    ("1", _out(user["userName"])), ("2", _int(user, "userID")),
                    ("9", _int(user, "icon")), ("10", _int(user, "color1")),
                    ("11", _int(user, "color2")), ("14", _int(user, "iconType")),
                    ("15", _int(user, "special")), ("16", ext_id), ("18", 0),
                    ("41", target_states.get(ext_id, 0)),
                )
            )
        )
    return PlainTextResponse("|".join(records))


@router.post("/blockGJUser.php")
@router.post("/blockGJUser20.php")
@router.post("/incl/relationships/blockGJUser.php")
async def block_user(request: Request):
    form = await _form(request)
    account = await _auth(request, form)
    target = _account_id(_value(form, "targetAccountID"))
    if account is None or target is None or target == int(account["accountID"]):
        return PlainTextResponse("-1")
    user_id = int(account["accountID"])
    await request.state.db.execute(
        "INSERT INTO blocks (person1, person2) SELECT ?, ? WHERE NOT EXISTS "
        "(SELECT 1 FROM blocks WHERE person1=? AND person2=?)",
        (user_id, target, user_id, target),
    )
    await request.state.db.commit()
    return PlainTextResponse("1")


@router.post("/unblockGJUser.php")
@router.post("/unblockGJUser20.php")
@router.post("/incl/relationships/unblockGJUser.php")
async def unblock_user(request: Request):
    form = await _form(request)
    account = await _auth(request, form)
    target = _account_id(_value(form, "targetAccountID"))
    if account is None or target is None:
        return PlainTextResponse("-1")
    await request.state.db.execute(
        "DELETE FROM blocks WHERE person1=? AND person2=?",
        (int(account["accountID"]), target),
    )
    await request.state.db.commit()
    return PlainTextResponse("1")


@router.post("/uploadFriendRequest.php")
@router.post("/uploadFriendRequest20.php")
@router.post("/incl/relationships/uploadFriendRequest.php")
async def upload_friend_request(request: Request):
    form = await _form(request)
    account = await _auth(request, form)
    target = _account_id(_value(form, "toAccountID"))
    if account is None or target is None or target == int(account["accountID"]):
        return PlainTextResponse("-1")
    user_id = int(account["accountID"])
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        "SELECT 1 FROM blocks WHERE person1=? AND person2=? LIMIT 1", (target, user_id)
    )
    if await cursor.fetchone():
        return PlainTextResponse("-1")
    cursor = await db.execute(
        "SELECT 1 FROM accounts WHERE accountID=? AND frS=1 LIMIT 1", (target,)
    )
    if await cursor.fetchone():
        return PlainTextResponse("-1")
    cursor = await db.execute(
        """SELECT 1 FROM friendreqs
           WHERE (accountID=? AND toAccountID=?) OR (accountID=? AND toAccountID=?)
           LIMIT 1""",
        (user_id, target, target, user_id),
    )
    if await cursor.fetchone():
        return PlainTextResponse("-1")
    comment = clean_field(_value(form, "comment"))[:1000]
    await db.execute(
        """INSERT INTO friendreqs (accountID, toAccountID, comment, uploadDate)
           VALUES (?, ?, ?, strftime('%s','now'))""",
        (user_id, target, comment),
    )
    await db.commit()
    return PlainTextResponse("1")


@router.post("/getGJFriendRequests.php")
@router.post("/getGJFriendRequests20.php")
@router.post("/incl/relationships/getGJFriendRequests.php")
async def get_friend_requests(request: Request):
    form = await _form(request)
    game_version = number_field(_value(form, "gameVersion"))
    expected_credential = "gjp2" if game_version > 21 else "gjp"
    if (
        _value(form, "accountID") in ("", "0")
        or not re.fullmatch(r"[0-9]+", _value(form, "page"))
        or not _value(form, expected_credential)
    ):
        return PlainTextResponse("-1")
    account = await _auth(request, form)
    if account is None:
        return PlainTextResponse("-1")
    try:
        get_sent = int(_value(form, "getSent") or "0")
    except ValueError:
        return PlainTextResponse("-1")
    if get_sent not in (0, 1):
        return PlainTextResponse("-1")
    account_id = int(account["accountID"])
    page = min(int(_value(form, "page")), 214_748_364)
    offset = page * 10
    column = "accountID" if get_sent else "toAccountID"
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        f"SELECT * FROM friendreqs WHERE {column}=? LIMIT 10 OFFSET ?",
        (account_id, offset),
    )
    requests = await cursor.fetchall()
    cursor = await db.execute(
        f"SELECT count(*) FROM friendreqs WHERE {column}=?", (account_id,)
    )
    total = int((await cursor.fetchone())[0])
    if total == 0:
        return PlainTextResponse("-2")
    records = []
    for friend_request in requests:
        requester = (
            int(friend_request["toAccountID"])
            if get_sent
            else int(friend_request["accountID"])
        )
        cursor = await db.execute(
            """SELECT userName, userID, icon, color1, color2, iconType, special, extID
               FROM users WHERE extID=? LIMIT 1""",
            (str(requester),),
        )
        user = await cursor.fetchone()
        if user is None:
            continue
        ext_id = _out(user["extID"])
        if not ext_id.isdigit():
            ext_id = "0"
        fields = (
            ("1", user["userName"]), ("2", user["userID"]), ("9", user["icon"]),
            ("10", user["color1"]), ("11", user["color2"]), ("14", user["iconType"]),
            ("15", user["special"]), ("16", ext_id), ("32", friend_request["ID"]),
            ("35", friend_request["comment"]), ("41", friend_request["isNew"]),
            ("37", _date(int(friend_request["uploadDate"]))),
        )
        records.append(":".join(f"{key}:{_out(value)}" for key, value in fields))
    return PlainTextResponse("|".join(records) + f"#{total}:{offset}:10")


@router.post("/deleteGJFriendRequests.php")
@router.post("/deleteGJFriendRequests20.php")
@router.post("/incl/relationships/deleteGJFriendRequests.php")
async def delete_friend_request(request: Request):
    form = await _form(request)
    account = await _auth(request, form)
    target = _account_id(_value(form, "targetAccountID"))
    if account is None or target is None:
        return PlainTextResponse("-1")
    user_id = int(account["accountID"])
    is_sender = _value(form, "isSender") == "1"
    if is_sender:
        query = "DELETE FROM friendreqs WHERE accountID=? AND toAccountID=?"
        params = (user_id, target)
    else:
        query = "DELETE FROM friendreqs WHERE toAccountID=? AND accountID=?"
        params = (user_id, target)
    await request.state.db.execute(query, params)
    await request.state.db.commit()
    return PlainTextResponse("1")


@router.post("/readGJFriendRequest.php")
@router.post("/readGJFriendRequest20.php")
@router.post("/incl/relationships/readGJFriendRequest.php")
async def read_friend_request(request: Request):
    form = await _form(request)
    account = await _auth(request, form)
    request_id = _account_id(_value(form, "requestID"))
    if account is None or request_id is None:
        return PlainTextResponse("-1")
    await request.state.db.execute(
        "UPDATE friendreqs SET isNew=0 WHERE ID=? AND toAccountID=?",
        (request_id, int(account["accountID"])),
    )
    await request.state.db.commit()
    return PlainTextResponse("1")


@router.post("/acceptGJFriendRequest.php")
@router.post("/acceptGJFriendRequest20.php")
@router.post("/incl/relationships/acceptGJFriendRequest.php")
async def accept_friend_request(request: Request):
    form = await _form(request)
    account = await _auth(request, form)
    request_id = _account_id(_value(form, "requestID"))
    if account is None or request_id is None:
        return PlainTextResponse("-1")
    account_id = int(account["accountID"])
    db: aiosqlite.Connection = request.state.db
    await db.execute("BEGIN IMMEDIATE")
    cursor = await db.execute(
        "SELECT accountID, toAccountID FROM friendreqs WHERE ID=?", (request_id,)
    )
    friend_request = await cursor.fetchone()
    if (
        friend_request is None
        or int(friend_request["toAccountID"]) != account_id
        or int(friend_request["accountID"]) == account_id
    ):
        await db.rollback()
        return PlainTextResponse("-1")
    sender_id = int(friend_request["accountID"])
    await db.execute(
        """INSERT INTO friendships (person1, person2, isNew1, isNew2)
           VALUES (?, ?, 1, 1)""",
        (sender_id, account_id),
    )
    await db.execute("DELETE FROM friendreqs WHERE ID=?", (request_id,))
    await db.commit()
    return PlainTextResponse("1")


@router.post("/removeGJFriend.php")
@router.post("/removeGJFriend20.php")
@router.post("/incl/relationships/removeGJFriend.php")
async def remove_friend(request: Request):
    form = await _form(request)
    account = await _auth(request, form)
    target = _account_id(_value(form, "targetAccountID"))
    if account is None or target is None:
        return PlainTextResponse("-1")
    user_id = int(account["accountID"])
    await request.state.db.execute(
        "DELETE FROM friendships WHERE (person1=? AND person2=?) OR (person1=? AND person2=?)",
        (user_id, target, target, user_id),
    )
    await request.state.db.commit()
    return PlainTextResponse("1")
