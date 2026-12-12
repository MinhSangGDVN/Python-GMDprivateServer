from __future__ import annotations


import ipaddress
import re
import time
from datetime import datetime
from urllib.parse import parse_qs

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from gdps.client_ip import get_client_ip
from .game_auth import authenticated_account
from .geometry_dash import clean_field, gen_multi, gen_solo2, number_field

router = APIRouter()
LIST_SECRET = "Wmfd2893gb7"
LISTS_RESPONSE_SECRET = "Sa1ntSosetHuiHelloFromGreenCatsServerLOL"
MAX_LIST_LEVELS_LENGTH = 2048


async def _form(request: Request) -> dict[str, list[str]]:
    return parse_qs(
        (await request.body()).decode("utf-8", errors="replace"),
        keep_blank_values=True,
    )


def _value(form: dict[str, list[str]], key: str, default: str = "") -> str:
    return form.get(key, [default])[0]


def _unix_timestamp(value: object) -> int:
    if value in (None, ""):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(datetime.fromisoformat(str(value)).timestamp())
        except ValueError:
            return 0


async def _list_friends(db: aiosqlite.Connection, account_id: int) -> list[int]:
    cursor = await db.execute(
        """SELECT person2 AS accountID FROM friendships WHERE person1=?
           UNION SELECT person1 AS accountID FROM friendships WHERE person2=?""",
        (account_id, account_id),
    )
    return [int(row["accountID"]) for row in await cursor.fetchall()]


async def get_map_packs(request: Request):
    form = await _form(request)
    page = min(number_field(_value(form, "page")), 214_748_364)
    offset = page * 10
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        """SELECT ID, name, levels, stars, coins, difficulty, rgbcolors, colors2
           FROM mappacks ORDER BY ID ASC LIMIT 10 OFFSET ?""",
        (offset,),
    )
    packs = await cursor.fetchall()
    cursor = await db.execute("SELECT COUNT(*) FROM mappacks")
    total = int((await cursor.fetchone())[0])
    records: list[str] = []
    hashed_packs: list[tuple[int, int, int]] = []
    for pack in packs:
        pack_id = int(pack["ID"])
        stars = int(pack["stars"])
        coins = int(pack["coins"])
        colors2 = str(pack["colors2"] or "")
        if colors2 in ("", "none"):
            colors2 = str(pack["rgbcolors"] or "")
        records.append(
            f"1:{pack_id}:2:{pack['name']}:3:{pack['levels']}:"
            f"4:{stars}:5:{coins}:6:{pack['difficulty']}:"
            f"7:{pack['rgbcolors']}:8:{colors2}"
        )
        hashed_packs.append((pack_id, stars, coins))
    body = "|".join(records)
    return PlainTextResponse(
        f"{body}#{total}:{offset}:10#{gen_multi(hashed_packs)}"
    )


async def get_gauntlets(request: Request):
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        """SELECT ID, level1, level2, level3, level4, level5
           FROM gauntlets WHERE level5 != 0 ORDER BY ID ASC"""
    )
    gauntlets = await cursor.fetchall()
    records: list[str] = []
    hash_input: list[str] = []
    for gauntlet in gauntlets:
        gauntlet_id = int(gauntlet["ID"])
        level_ids = [int(gauntlet[f"level{slot}"]) for slot in range(1, 6)]
        records.append(f"1:{gauntlet_id}:3:{','.join(map(str, level_ids))}")
        hash_input.append(f"{gauntlet_id}{''.join(map(str, level_ids))}")
    return PlainTextResponse("|".join(records) + "#" + gen_solo2("".join(hash_input)))


async def get_level_lists(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    list_type = number_field(_value(form, "type"))
    raw_diff = _value(form, "diff") or "-"
    demon_filter = number_field(_value(form, "demonFilter"))
    search = clean_field(_value(form, "str"))
    where = ["lists.unlisted=0"]
    parameters: list[object] = []
    joins = ["LEFT JOIN users ON CAST(lists.accountID AS TEXT)=users.extID"]
    order_by = "lists.uploadDate DESC"

    if _value(form, "star") or _value(form, "featured") == "1":
        where.append("lists.starStars != 0")

    if raw_diff != "-":
        if raw_diff == "-1":
            where.append("lists.starDifficulty=-1")
        elif raw_diff == "-3":
            where.append("lists.starDifficulty=0")
        elif raw_diff == "-2":
            where.append("lists.starDifficulty=?")
            parameters.append(5 + demon_filter)
        elif re.fullmatch(r"-?[0-9]+(?:,-?[0-9]+)*", raw_diff):
            difficulties = [int(value) for value in raw_diff.split(",")]
            if any(abs(value) > 2_147_483_647 for value in difficulties):
                return PlainTextResponse("-1")
            where.append(
                "lists.starDifficulty IN (" + ",".join("?" for _ in difficulties) + ")"
            )
            parameters.extend(difficulties)

    if list_type == 0:
        order_by = "lists.likes DESC"
        if search:
            if search.isdigit():
                if len(search) > 10 or int(search) > 2_147_483_647:
                    return PlainTextResponse("-1")
                where = ["lists.listID=?"]
                parameters = [int(search)]
            else:
                where.append("lists.listName LIKE ?")
                parameters.append(f"%{search}%")
    elif list_type == 1:
        order_by = "lists.downloads DESC"
    elif list_type == 2:
        order_by = "lists.likes DESC"
    elif list_type == 3:
        order_by = "lists.downloads DESC"
        where.append("lists.uploadDate > ?")
        parameters.append(int(time.time()) - 7 * 24 * 60 * 60)
    elif list_type == 4:
        order_by = "lists.uploadDate DESC"
    elif list_type == 5:
        if not search.isdigit() or len(search) > 10 or int(search) > 2_147_483_647:
            return PlainTextResponse("-1")
        where.append("lists.accountID=?")
        parameters.append(int(search))
    elif list_type == 6:
        where.extend(("lists.starStars > 0", "lists.starFeatured > 0"))
        order_by = "lists.downloads DESC"
    elif list_type in (7, 27):
        joins.append(
            "LEFT JOIN suggest ON lists.listID * -1 = suggest.suggestLevelId"
        )
        where.append("suggest.suggestLevelId < 0")
        order_by = "suggest.timestamp DESC"
    elif list_type == 11:
        where.append("lists.starStars > 0")
        order_by = "lists.downloads DESC"
    elif list_type == 12:
        followed_text = _value(form, "followed")
        if not re.fullmatch(r"-?[0-9]+(?:,-?[0-9]+)*", followed_text):
            return PlainTextResponse("-1")
        followed_ids = [int(value) for value in followed_text.split(",")]
        if any(abs(value) > 2_147_483_647 for value in followed_ids):
            return PlainTextResponse("-1")
        where.append(
            "lists.accountID IN (" + ",".join("?" for _ in followed_ids) + ")"
        )
        parameters.extend(followed_ids)
    elif list_type == 13:
        account = await authenticated_account(
            db, form, get_client_ip(request)
        )
        if account is None:
            return PlainTextResponse("-1")
        friends = await _list_friends(db, int(account["accountID"]))
        if not friends:
            return PlainTextResponse("-1")
        where.append(
            "lists.accountID IN (" + ",".join("?" for _ in friends) + ")"
        )
        parameters.extend(friends)

    query_from = " FROM lists " + " ".join(joins)
    query_where = " WHERE " + " AND ".join(f"({condition})" for condition in where)
    cursor = await db.execute(
        "SELECT COUNT(*)" + query_from + query_where, parameters
    )
    total = int((await cursor.fetchone())[0])
    page = min(number_field(_value(form, "page")), 214_748_364)
    offset = page * 10
    cursor = await db.execute(
        """SELECT lists.*, users.userID, users.userName, users.extID"""
        + query_from
        + query_where
        + f" ORDER BY {order_by} LIMIT 10 OFFSET ?",
        [*parameters, offset],
    )
    lists = await cursor.fetchall()
    if not lists:
        return PlainTextResponse("-1")

    level_records: list[str] = []
    user_records: list[str] = []
    for level_list in lists:
        owner_id = str(level_list["accountID"])
        owner_name = str(level_list["userName"] or "")
        user_id = int(level_list["userID"] or 0)
        ext_id = str(level_list["extID"] or "")
        if not ext_id.isdigit():
            ext_id = "0"
        level_records.append(
            f"1:{level_list['listID']}:2:{level_list['listName']}:"
            f"3:{level_list['listDesc']}:5:{level_list['listVersion']}:"
            f"49:{owner_id}:50:{owner_name}:10:{level_list['downloads']}:"
            f"7:{level_list['starDifficulty']}:14:{level_list['likes']}:"
            f"19:{level_list['starFeatured']}:51:{level_list['listlevels']}:"
            f"55:{level_list['starStars']}:56:{level_list['countForReward']}:"
            f"28:{_unix_timestamp(level_list['uploadDate'])}:"
            f"29:{_unix_timestamp(level_list['updateDate'])}"
        )
        user_records.append(f"{user_id}:{owner_name}:{ext_id}")

    if search.isdigit() and len(lists) == 1:
        client_ip = get_client_ip(request) or ""
        try:
            packed_ip = ipaddress.ip_address(client_ip).packed
        except ValueError:
            packed_ip = None
        if packed_ip is not None:
            requested_list_id = int(lists[0]["listID"])
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "SELECT COUNT(*) FROM actions_downloads WHERE levelID=? AND ip=?",
                (-requested_list_id, packed_ip),
            )
            if int((await cursor.fetchone())[0]) < 2:
                await db.execute(
                    "UPDATE lists SET downloads=downloads+1 WHERE listID=?",
                    (requested_list_id,),
                )
                await db.execute(
                    "INSERT INTO actions_downloads (levelID, ip) VALUES (?, ?)",
                    (-requested_list_id, packed_ip),
                )
            await db.commit()

    return PlainTextResponse(
        "|".join(level_records)
        + "#"
        + "|".join(user_records)
        + f"#{total}:{offset}:10#{LISTS_RESPONSE_SECRET}"
    )


async def upload_level_list(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await authenticated_account(
        db, form, get_client_ip(request)
    )
    if account is None:
        return PlainTextResponse("-1")
    if _value(form, "secret") != LIST_SECRET:
        return PlainTextResponse("-100")

    raw_levels = _value(form, "listLevels")
    if (
        not raw_levels
        or len(raw_levels) > MAX_LIST_LEVELS_LENGTH
        or re.fullmatch(r"[0-9]+(?:,[0-9]+)*", raw_levels) is None
    ):
        return PlainTextResponse("-6")

    list_id = number_field(_value(form, "listID"))
    name = clean_field(_value(form, "listName")) or "Unnamed list"
    description = clean_field(_value(form, "listDesc"))
    difficulty = number_field(_value(form, "difficulty"))
    version = number_field(_value(form, "listVersion")) or 1
    original = number_field(_value(form, "original"))
    unlisted = number_field(_value(form, "unlisted"))
    account_id = int(account["accountID"])
    now = int(time.time())

    if list_id > 0:
        cursor = await db.execute(
            """UPDATE lists
               SET listDesc=?, listVersion=?, listlevels=?, starDifficulty=?,
                   original=?, unlisted=?, updateDate=?
               WHERE listID=? AND accountID=?""",
            (
                description,
                version,
                raw_levels,
                difficulty,
                original,
                unlisted,
                now,
                list_id,
                account_id,
            ),
        )
        if cursor.rowcount:
            await db.commit()
            return PlainTextResponse(str(list_id))

    cursor = await db.execute(
        """INSERT INTO lists (
               listName, listDesc, listVersion, accountID, listlevels,
               starDifficulty, original, unlisted, uploadDate
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            name,
            description,
            version,
            account_id,
            raw_levels,
            difficulty,
            original,
            unlisted,
            now,
        ),
    )
    await db.commit()
    return PlainTextResponse(str(cursor.lastrowid))


async def delete_level_list(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await authenticated_account(
        db, form, get_client_ip(request)
    )
    list_id = number_field(_value(form, "listID"))
    if account is None or list_id <= 0:
        return PlainTextResponse("-1")
    cursor = await db.execute(
        "DELETE FROM lists WHERE listID=? AND accountID=?",
        (list_id, int(account["accountID"])),
    )
    await db.commit()
    return PlainTextResponse("1" if cursor.rowcount else "-1")


for path in (
    "/getGJMapPacks.php",
    "/getGJMapPacks20.php",
    "/getGJMapPacks21.php",
    "/incl/levelpacks/getGJMapPacks.php",
):
    router.add_api_route(path, get_map_packs, methods=["POST"])

for path in (
    "/getGJGauntlets.php",
    "/getGJGauntlets21.php",
    "/incl/levelpacks/getGJGauntlets.php",
):
    router.add_api_route(path, get_gauntlets, methods=["POST"])

for path in (
    "/getGJLevelLists.php",
    "/incl/levelpacks/getGJLevelLists.php",
):
    router.add_api_route(path, get_level_lists, methods=["POST"])

for path in (
    "/uploadGJLevelList.php",
    "/incl/levelpacks/uploadGJLevelList.php",
):
    router.add_api_route(path, upload_level_list, methods=["POST"])

for path in (
    "/deleteGJLevelList.php",
    "/incl/levelpacks/deleteGJLevelList.php",
):
    router.add_api_route(path, delete_level_list, methods=["POST"])
