from __future__ import annotations


import base64
import datetime as dt
import re
import time
from decimal import Decimal, ROUND_HALF_DOWN

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from gdps.client_ip import get_client_ip
from .game_auth import authenticated_account
from .config import settings
from .geometry_dash import clean_field, clean_name, number_field, xor_cipher
from .level_api import _form, _value

router = APIRouter()


def _integer_value(value: str, default: int = 0) -> int:
    if not re.fullmatch(r"-?[0-9]{1,10}", value or ""):
        return default
    try:
        result = int(value)
    except ValueError:
        return default
    return result if -(2**31) <= result <= 2**31 - 1 else default


async def _update_submitter(
    request: Request, form: dict[str, list[str]]
) -> str | None:
    game_version = number_field(_value(form, "gameVersion"), 1)
    udid = clean_field(_value(form, "udid"))
    if udid and game_version < 20 and settings.unregistered_submissions:
        return None if udid.isdigit() else udid
    if _value(form, "accountID") not in ("", "0"):
        account = await authenticated_account(
            request.state.db,
            form,
            get_client_ip(request),
        )
        return str(account["accountID"]) if account is not None else None
    return None


async def _user_id(
    db: aiosqlite.Connection, ext_id: str, username: str
) -> int:
    cursor = await db.execute("SELECT userID FROM users WHERE extID=?", (ext_id,))
    user = await cursor.fetchone()
    if user is not None:
        return int(user["userID"])
    cursor = await db.execute(
        """INSERT INTO users (isRegistered, extID, userName, lastPlayed)
           VALUES (?, ?, ?, ?)""",
        (int(ext_id.isdigit()), ext_id, username, int(time.time())),
    )
    return int(cursor.lastrowid)


@router.post("/updateGJUserScore.php")
@router.post("/updateGJUserScore19.php")
@router.post("/updateGJUserScore20.php")
@router.post("/updateGJUserScore21.php")
@router.post("/updateGJUserScore22.php")
@router.post("/incl/scores/updateGJUserScore.php")
async def update_user_score(request: Request):
    form = await _form(request)
    required = {"userName", "secret", "stars", "demons", "icon", "color1", "color2"}
    if not required.issubset(form):
        return PlainTextResponse("-1")
    ext_id = await _update_submitter(request, form)
    if ext_id is None:
        return PlainTextResponse("-1")

    username = clean_name(_value(form, "userName"))
    game_version = number_field(_value(form, "gameVersion"), 1)
    values = {
        "stars": _integer_value(_value(form, "stars")),
        "demons": _integer_value(_value(form, "demons")),
        "icon": _integer_value(_value(form, "icon")),
        "color1": _integer_value(_value(form, "color1")),
        "color2": _integer_value(_value(form, "color2")),
        "coins": _integer_value(_value(form, "coins")),
        "iconType": _integer_value(_value(form, "iconType")),
        "userCoins": _integer_value(_value(form, "userCoins")),
        "special": _integer_value(_value(form, "special")),
        "accIcon": _integer_value(_value(form, "accIcon")),
        "accShip": _integer_value(_value(form, "accShip")),
        "accBall": _integer_value(_value(form, "accBall")),
        "accBird": _integer_value(_value(form, "accBird")),
        "accDart": _integer_value(_value(form, "accDart")),
        "accRobot": _integer_value(_value(form, "accRobot")),
        "accGlow": _integer_value(_value(form, "accGlow")),
        "accSpider": _integer_value(_value(form, "accSpider")),
        "accExplosion": _integer_value(_value(form, "accExplosion")),
        "diamonds": _integer_value(_value(form, "diamonds")),
        "moons": _integer_value(_value(form, "moons")),
        "color3": _integer_value(_value(form, "color3")),
        "accSwing": _integer_value(_value(form, "accSwing")),
        "accJetpack": _integer_value(_value(form, "accJetpack")),
    }
    dinfo = re.sub(r"[^0-9,-]", "", _value(form, "dinfo"))
    dinfo_extra_normal = number_field(_value(form, "dinfow"), 0)
    dinfo_extra_platformer = number_field(_value(form, "dinfog"), 0)
    sinfo = re.sub(r"[^0-9,-]", "", _value(form, "sinfo"))
    sinfo_extra_demons = number_field(_value(form, "sinfod"), 0)
    sinfo_extra_gauntlets = number_field(_value(form, "sinfog"), 0)
    pinfo = re.sub(r"[^0-9,-]", "", _value(form, "pinfo"))
    now = int(time.time())
    client_ip = get_client_ip(request) or "127.0.0.1"
    db: aiosqlite.Connection = request.state.db
    user_id = await _user_id(db, ext_id, username)
    cursor = await db.execute(
        """SELECT stars, coins, demons, userCoins, diamonds, moons
           FROM users WHERE userID=? LIMIT 1""",
        (user_id,),
    )
    previous = await cursor.fetchone()
    old = {key: int(previous[key] or 0) for key in (
        "stars", "coins", "demons", "userCoins", "diamonds", "moons"
    )}

    if dinfo and re.fullmatch(r"[0-9]+(?:,[0-9]+)*", dinfo):
        level_ids = list(dict.fromkeys(
            parsed for item in dinfo.split(",")
            if (parsed := _integer_value(item, -1)) >= 0
        ))
        categories = (
            (3, False), (4, False), (0, False), (5, False), (6, False),
            (3, True), (4, True), (0, True), (5, True), (6, True),
        )
        counts: list[int] = []
        for demon_difficulty, platformer in categories:
            count = 0
            length_filter = "levelLength=5" if platformer else "levelLength<>5"
            for start in range(0, len(level_ids), 500):
                batch = level_ids[start : start + 500]
                placeholders = ",".join("?" for _ in batch)
                cursor = await db.execute(
                    f"""SELECT COUNT(*) FROM levels WHERE starDemonDiff=?
                        AND {length_filter} AND levelID IN ({placeholders})
                        AND starDemon<>0""",
                    (demon_difficulty, *batch),
                )
                count += int((await cursor.fetchone())[0])
            counts.append(count)
        all_demons = sum(counts) + dinfo_extra_normal + dinfo_extra_platformer
        difference = min(values["demons"] - all_demons, 3)
        counts[0] += difference
        dinfo = ",".join(
            str(value)
            for value in (*counts, dinfo_extra_normal, dinfo_extra_platformer)
        )

    formatted_sinfo = ""
    formatted_pinfo = pinfo
    if sinfo:
        counts = [
            int(value) if re.fullmatch(r"-?[0-9]+", value) else 0
            for value in sinfo.split(",")
        ]
        counts = (counts + [0] * 12)[:12]
        formatted_sinfo = ",".join(
            str(value)
            for value in (*counts[:6], sinfo_extra_demons, sinfo_extra_gauntlets)
        )
        formatted_pinfo = ",".join(str(value) for value in (*counts[6:12], 0))

    await db.execute(
        """UPDATE users SET gameVersion=?, userName=?, coins=?, secret=?, stars=?,
           demons=?, icon=?, color1=?, color2=?, iconType=?, userCoins=?, special=?,
           accIcon=?, accShip=?, accBall=?, accBird=?, accDart=?, accRobot=?, accGlow=?,
           IP=?, lastPlayed=?, accSpider=?, accExplosion=?, diamonds=?, moons=?,
           color3=?, accSwing=?, accJetpack=?, dinfo=?, sinfo=?, pinfo=?
           WHERE userID=?""",
        (
            game_version, username, values["coins"], clean_field(_value(form, "secret")),
            values["stars"], values["demons"], values["icon"], values["color1"],
            values["color2"], values["iconType"], values["userCoins"], values["special"],
            values["accIcon"], values["accShip"], values["accBall"], values["accBird"],
            values["accDart"], values["accRobot"], values["accGlow"], client_ip, now,
            values["accSpider"], values["accExplosion"], values["diamonds"],
            values["moons"], values["color3"], values["accSwing"], values["accJetpack"],
            dinfo, formatted_sinfo, formatted_pinfo, user_id,
        ),
    )
    deltas = (
        values["stars"] - old["stars"],
        values["coins"] - old["coins"],
        values["demons"] - old["demons"],
        values["userCoins"] - old["userCoins"],
        values["diamonds"] - old["diamonds"],
        values["moons"] - old["moons"],
    )
    await db.execute(
        """INSERT INTO actions
           (type, value, timestamp, account, value2, value3, value4, value5, value6)
           VALUES (9, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (str(deltas[0]), now, user_id, deltas[1], deltas[2], deltas[3], deltas[4], deltas[5]),
    )
    await db.commit()
    return PlainTextResponse(str(user_id))


async def _friend_account_ids(db: aiosqlite.Connection, account_id: int) -> list[int]:
    cursor = await db.execute(
        """SELECT person2 AS accountID FROM friendships WHERE person1=?
           UNION SELECT person1 AS accountID FROM friendships WHERE person2=?""",
        (account_id, account_id),
    )
    return [int(row["accountID"]) for row in await cursor.fetchall()]


async def _score_account(
    request: Request, form: dict[str, list[str]]
) -> int | None:
    account = await authenticated_account(
        request.state.db,
        form,
        get_client_ip(request),
    )
    return int(account["accountID"]) if account is not None else None


def _client_encoded_int(value: str, subtract: int = 0) -> int:
    parsed = _integer_value(value)
    return parsed - subtract if parsed else 0


def _requested_score_type(form: dict[str, list[str]]) -> int:
    if "type" not in form:
        return 1
    value = _value(form, "type")
    if not re.fullmatch(r"[0-9]{1,2}", value):
        return -1
    return int(value)


@router.post("/getGJLevelScores.php")
@router.post("/getGJLevelScores211.php")
@router.post("/incl/scores/getGJLevelScores.php")
async def get_level_scores(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account_id = await _score_account(request, form)
    if account_id is None:
        return PlainTextResponse("-1")
    level_id = _integer_value(_value(form, "levelID"), -1)
    if level_id < 0:
        return PlainTextResponse("-1")

    percent = _integer_value(_value(form, "percent"))
    daily_id = number_field(_value(form, "s10"), 0)
    now = int(time.time())
    attempts = _client_encoded_int(_value(form, "s1"), 8354)
    clicks = _client_encoded_int(_value(form, "s2"), 3991)
    completion_time = _client_encoded_int(_value(form, "s3"), 4085)
    coins = _client_encoded_int(_value(form, "s9"), 5819)
    progresses = ""
    encoded_progress = _value(form, "s6")
    if encoded_progress:
        try:
            encoded = encoded_progress.replace("_", "/").replace("-", "+")
            encoded += "=" * (-len(encoded) % 4)
            progresses = xor_cipher(base64.b64decode(encoded), 41274).decode(
                "utf-8", errors="replace"
            )
        except (ValueError, TypeError):
            return PlainTextResponse("-1")

    user_id = await _user_id(db, str(account_id), "Undefined")
    daily_condition = ">" if daily_id > 0 else "="
    cursor = await db.execute(
        f"""SELECT percent FROM levelscores WHERE accountID=? AND levelID=?
            AND dailyID {daily_condition} 0 LIMIT 1""",
        (account_id, level_id),
    )
    existing = await cursor.fetchone()
    if existing is None:
        await db.execute(
            """INSERT INTO levelscores
               (accountID, levelID, percent, uploadDate, coins, attempts, clicks,
                time, progresses, dailyID)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                account_id, level_id, percent, now, coins, attempts, clicks,
                completion_time, progresses, daily_id,
            ),
        )
    elif int(existing["percent"]) <= percent:
        await db.execute(
            f"""UPDATE levelscores SET percent=?, uploadDate=?, coins=?, attempts=?,
                clicks=?, time=?, progresses=?, dailyID=?
                WHERE accountID=? AND levelID=? AND dailyID {daily_condition} 0""",
            (
                percent, now, coins, attempts, clicks, completion_time, progresses,
                daily_id, account_id, level_id,
            ),
        )
    if percent > 100:
        await db.execute("UPDATE users SET isBanned=1 WHERE extID=?", (str(account_id),))

    score_type = _requested_score_type(form)
    params: list[object] = [level_id]
    query = (
        """SELECT accountID, uploadDate, percent, coins FROM levelscores
           WHERE dailyID {daily_condition} 0 AND levelID=?"""
    )
    if score_type == 0:
        friends = sorted(set(await _friend_account_ids(db, account_id)) | {account_id})
        placeholders = ",".join("?" for _ in friends)
        query += f" AND accountID IN ({placeholders})"
        params.extend(friends)
    elif score_type == 2:
        query += " AND uploadDate > ?"
        params.append(now - 604800)
    elif score_type != 1:
        await db.commit()
        return PlainTextResponse("-1")
    query += " ORDER BY percent DESC"
    cursor = await db.execute(query.format(daily_condition=daily_condition), params)
    rows = await cursor.fetchall()
    output: list[str] = []
    for score in rows:
        user_cursor = await db.execute(
            """SELECT userName, userID, icon, color1, color2, color3, iconType,
                      special, extID, isBanned FROM users WHERE extID=? LIMIT 1""",
            (str(score["accountID"]),),
        )
        user = await user_cursor.fetchone()
        if user is None or int(user["isBanned"] or 0) != 0:
            continue
        score_percent = int(score["percent"])
        place = 1 if score_percent == 100 else (2 if score_percent > 75 else 3)
        stamp = dt.datetime.fromtimestamp(int(score["uploadDate"]))
        date_text = f"{stamp.day:02}/{stamp.month:02}/{stamp.year} {stamp.hour}.{stamp.minute:02}"
        output.append(
            f"1:{user['userName']}:2:{user['userID']}:9:{user['icon']}"
            f":10:{user['color1']}:11:{user['color2']}:51:{user['color3']}"
            f":14:{user['iconType']}:15:{user['special']}:16:{user['extID']}"
            f":3:{score_percent}:6:{place}:13:{score['coins']}:42:{date_text}"
        )
    await db.commit()
    return PlainTextResponse("|".join(output))


@router.post("/getGJLevelScoresPlat.php")
@router.post("/incl/scores/getGJLevelScoresPlat.php")
async def get_level_platformer_scores(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account_id = await _score_account(request, form)
    if account_id is None:
        return PlainTextResponse("-1")
    level_id = _integer_value(_value(form, "levelID"), -1)
    if level_id < 0:
        return PlainTextResponse("-1")
    score_time = number_field(_value(form, "time"), 0)
    points = number_field(_value(form, "points"), 0)
    mode = "points" if number_field(_value(form, "mode"), 0) == 1 else "time"
    now = int(time.time())
    cursor = await db.execute(
        f"SELECT {mode} FROM platscores WHERE accountID=? AND levelID=? LIMIT 1",
        (account_id, level_id),
    )
    previous = await cursor.fetchone()
    if previous is None:
        if score_time > 0:
            await db.execute(
                """INSERT INTO platscores (accountID, levelID, time, points, timestamp)
                   VALUES (?, ?, ?, ?, ?)""",
                (account_id, level_id, score_time, points, now),
            )
    else:
        old_value = int(previous[0] or 0)
        new_value = points if mode == "points" else score_time
        improved = new_value > old_value if mode == "points" else new_value < old_value
        if improved and score_time > 0:
            await db.execute(
                f"""UPDATE platscores SET {mode}=?, time=?, points=?, timestamp=?
                    WHERE accountID=? AND levelID=?""",
                (new_value, score_time, points, now, account_id, level_id),
            )

    score_type = _requested_score_type(form)
    order = "DESC" if mode == "points" else "ASC"
    query = f"""SELECT * FROM platscores
                WHERE levelID=? AND time>0"""
    params: list[object] = [level_id]
    if score_type == 0:
        friends = sorted(set(await _friend_account_ids(db, account_id)) | {account_id})
        placeholders = ",".join("?" for _ in friends)
        query += f" AND accountID IN ({placeholders})"
        params.extend(friends)
    elif score_type == 2:
        query += " AND timestamp>?"
        params.append(now - 604800)
    elif score_type != 1:
        await db.commit()
        return PlainTextResponse("-1")
    query += f" ORDER BY {mode} {order}"
    cursor = await db.execute(query, params)
    rows = await cursor.fetchall()
    output: list[str] = []
    rank = 0
    for score in rows:
        user_cursor = await db.execute(
            """SELECT userName, userID, icon, color1, color2, color3, iconType,
                      special, extID, isBanned FROM users WHERE extID=? LIMIT 1""",
            (str(score["accountID"]),),
        )
        user = await user_cursor.fetchone()
        if user is None or int(user["isBanned"] or 0) != 0:
            continue
        rank += 1
        stamp = dt.datetime.fromtimestamp(int(score["timestamp"]))
        date_text = f"{stamp.day:02}/{stamp.month:02}/{stamp.year} {stamp.hour}.{stamp.minute:02}"
        output.append(
            f"1:{user['userName']}:2:{user['userID']}:9:{user['icon']}"
            f":10:{user['color1']}:11:{user['color2']}:14:{user['iconType']}"
            f":15:{user['color3']}:16:{user['extID']}:3:{score[mode]}:6:{rank}"
            f":42:{date_text}"
        )
    await db.commit()
    return PlainTextResponse("|".join(output))


def _rounded(value: object) -> str:
    return str(
        Decimal(str(value or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_DOWN)
    )


def _ext_id(value: object) -> str:
    text = str(value or "")
    return text if text.isdigit() else "0"


def _record(
    user: aiosqlite.Row,
    rank: int,
    *,
    include_color3: bool = True,
    include_moons: bool = True,
) -> str:
    fields = [
        ("1", clean_field(user["userName"])),
        ("2", user["userID"]),
        ("13", user["coins"]),
        ("17", user["userCoins"]),
        ("6", rank),
        ("9", user["icon"]),
        ("10", user["color1"]),
        ("11", user["color2"]),
    ]
    if include_color3:
        fields.append(("51", user["color3"]))
    fields.extend(
        [
            ("14", user["iconType"]),
            ("15", user["special"]),
            ("16", _ext_id(user["extID"])),
            ("3", user["stars"]),
            ("8", _rounded(user["creatorPoints"])),
            ("4", user["demons"]),
            ("7", _ext_id(user["extID"])),
            ("46", user["diamonds"]),
        ]
    )
    if include_moons:
        fields.append(("52", user["moons"]))
    return ":".join(f"{key}:{value}" for key, value in fields)


@router.post("/getGJCreators.php")
@router.post("/getGJCreators19.php")
@router.post("/incl/scores/getGJCreators.php")
async def get_creators(request: Request):
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        """SELECT userName, userID, coins, userCoins, icon, color1, color2, iconType,
                  special, extID, stars, creatorPoints, demons, diamonds
           FROM users WHERE isCreatorBanned=0
           ORDER BY creatorPoints DESC LIMIT 100"""
    )
    users = await cursor.fetchall()
    return PlainTextResponse(
        "|".join(
            _record(user, rank, include_color3=False, include_moons=False)
            for rank, user in enumerate(users, 1)
        )
    )


async def _score_user_id(request: Request, form: dict[str, list[str]]) -> str | None:
    account_text = _value(form, "accountID")
    if account_text not in ("", "0"):
        account = await authenticated_account(
            request.state.db,
            form,
            get_client_ip(request),
        )
        return str(account["accountID"]) if account is not None else None
    udid = clean_field(_value(form, "udid"))
    if not udid or udid.isdigit():
        return None
    return udid


@router.post("/getGJScores.php")
@router.post("/getGJScores19.php")
@router.post("/getGJScores20.php")
@router.post("/incl/scores/getGJScores.php")
async def get_scores(request: Request):
    form = await _form(request)
    ext_id = await _score_user_id(request, form)
    if ext_id is None:
        return PlainTextResponse("-1")
    score_type = _value(form, "type")
    db: aiosqlite.Connection = request.state.db

    requested_game_version = _value(form, "gameVersion")
    version_filter = (
        "gameVersion > 19"
        if requested_game_version not in ("", "0")
        else "gameVersion < 20 AND gameVersion <> 0"
    )
    start_rank = 0
    if score_type == "top":
        cursor = await db.execute(
            f"""SELECT * FROM users WHERE isBanned=0 AND {version_filter} AND stars>0
                ORDER BY stars DESC LIMIT 100"""
        )
        users = await cursor.fetchall()
    elif score_type == "creators":
        cursor = await db.execute(
            """SELECT * FROM users WHERE isCreatorBanned=0 AND creatorPoints>0
               ORDER BY creatorPoints DESC LIMIT 100"""
        )
        users = await cursor.fetchall()
    elif score_type == "relative":
        cursor = await db.execute("SELECT * FROM users WHERE extID=?", (ext_id,))
        target = await cursor.fetchone()
        if target is None:
            return PlainTextResponse("-1")
        requested = number_field(_value(form, "count"), 50) if _value(form, "count") else 50
        half = min(max(requested, 2), 100) // 2
        stars = int(target["stars"])
        cursor = await db.execute(
            f"""SELECT userID FROM users
                WHERE stars<=? AND isBanned=0 AND {version_filter}
                ORDER BY stars DESC LIMIT ?""",
            (stars, half),
        )
        ids = {int(row["userID"]) for row in await cursor.fetchall()}
        cursor = await db.execute(
            f"""SELECT userID FROM users
                WHERE stars>=? AND isBanned=0 AND {version_filter}
                ORDER BY stars ASC LIMIT ?""",
            (stars, half),
        )
        ids.update(int(row["userID"]) for row in await cursor.fetchall())
        if not ids:
            return PlainTextResponse("-1")
        placeholders = ",".join("?" for _ in ids)
        cursor = await db.execute(
            f"SELECT * FROM users WHERE userID IN ({placeholders}) ORDER BY stars DESC",
            tuple(ids),
        )
        users = await cursor.fetchall()
        cursor = await db.execute(
            f"""SELECT count(*) FROM users
                WHERE stars>? AND isBanned=0 AND {version_filter}""",
            (stars,),
        )
        start_rank = int((await cursor.fetchone())[0])
    elif score_type == "friends":
        account = await authenticated_account(
            request.state.db,
            form,
            get_client_ip(request),
        ) if _value(form, "accountID") not in ("", "0") else None
        if account is None and _value(form, "accountID") not in ("", "0"):
            return PlainTextResponse("-1")
        account_id = int(account["accountID"]) if account is not None else 0
        cursor = await db.execute(
            """SELECT person1, person2 FROM friendships
               WHERE person1=? OR person2=?""",
            (account_id, account_id),
        )
        ids = {str(account["accountID"])} if account is not None else {ext_id}
        for friendship in await cursor.fetchall():
            peer = (
                friendship["person2"]
                if int(friendship["person1"]) == account_id
                else friendship["person1"]
            )
            ids.add(str(peer))
        placeholders = ",".join("?" for _ in ids)
        cursor = await db.execute(
            f"SELECT * FROM users WHERE extID IN ({placeholders}) ORDER BY stars DESC",
            tuple(ids),
        )
        users = await cursor.fetchall()
    else:
        return PlainTextResponse("-1")

    if not users:
        return PlainTextResponse("-1")
    return PlainTextResponse(
        "|".join(
            _record(user, start_rank + rank)
            for rank, user in enumerate(users, 1)
        )
    )
