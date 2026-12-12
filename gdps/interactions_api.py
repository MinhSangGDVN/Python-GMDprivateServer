from __future__ import annotations


import ipaddress
import time
from urllib.parse import parse_qs

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from gdps.client_ip import get_client_ip
from .game_auth import authenticated_account
from .geometry_dash import number_field
from .permissions import has_permission

router = APIRouter()

_LIKE_TARGETS = {
    1: ("levels", "levelID"),
    2: ("comments", "commentID"),
    3: ("acccomments", "commentID"),
    4: ("lists", "listID"),
}
_STAR_RATINGS = {
    1: ("Auto", 50, 1, 0),
    2: ("Easy", 10, 0, 0),
    3: ("Normal", 20, 0, 0),
    4: ("Hard", 30, 0, 0),
    5: ("Hard", 30, 0, 0),
    6: ("Harder", 40, 0, 0),
    7: ("Harder", 40, 0, 0),
    8: ("Insane", 50, 0, 0),
    9: ("Insane", 50, 0, 0),
    10: ("Demon", 50, 0, 1),
}
_DEMON_RATINGS = {
    1: (3, "Easy"),
    2: (4, "Medium"),
    3: (0, "Hard"),
    4: (5, "Insane"),
    5: (6, "Extreme"),
}


async def _form(request: Request) -> dict[str, list[str]]:
    return parse_qs(
        (await request.body()).decode("utf-8", errors="replace"),
        keep_blank_values=True,
    )


def _value(form: dict[str, list[str]], key: str, default: str = "") -> str:
    return form.get(key, [default])[0]


async def like_item(request: Request):
    form = await _form(request)
    if "itemID" not in form and "levelID" not in form:
        return PlainTextResponse("-1")
    item_id = number_field(_value(form, "itemID"))
    item_type = number_field(_value(form, "type"), 1)
    is_like = number_field(_value(form, "like"), 1)
    if "levelID" in form:
        item_id = number_field(_value(form, "levelID"))
        item_type = 1
        is_like = 1
    target = _LIKE_TARGETS.get(item_type)
    if item_id <= 0 or target is None:
        return PlainTextResponse("-1")

    client_ip = get_client_ip(request) or ""
    try:
        packed_ip = ipaddress.ip_address(client_ip).packed
    except ValueError:
        return PlainTextResponse("-1")

    db: aiosqlite.Connection = request.state.db
    target_table, target_column = target
    await db.execute("BEGIN IMMEDIATE")
    cursor = await db.execute(
        """SELECT COUNT(*) FROM actions_likes
           WHERE itemID=? AND type=? AND ip=?""",
        (item_id, item_type, packed_ip),
    )
    if int((await cursor.fetchone())[0]) > 2:
        await db.rollback()
        return PlainTextResponse("-1")
    await db.execute(
        "INSERT INTO actions_likes (itemID, type, isLike, ip) VALUES (?, ?, ?, ?)",
        (item_id, item_type, is_like, packed_ip),
    )
    delta = 1 if is_like == 1 else -1
    await db.execute(
        f"UPDATE {target_table} SET likes=likes+? WHERE {target_column}=?",
        (delta, item_id),
    )
    await db.commit()
    return PlainTextResponse("1")


def _difficulty(stars: int) -> tuple[str, int, int, int]:
    return _STAR_RATINGS.get(stars, (f"N/A: {stars}", 0, 0, 0))


async def _rate_level(
    db: aiosqlite.Connection,
    account_id: int,
    level_id: int,
    stars: int,
) -> None:
    name, difficulty, auto, demon = _difficulty(stars)
    now = int(time.time())
    await db.execute(
        """UPDATE levels SET starDemon=?, starAuto=?, starDifficulty=?,
           starStars=?, rateDate=? WHERE levelID=?""",
        (demon, auto, difficulty, stars, now, level_id),
    )
    await db.execute(
        """INSERT INTO modactions (type, value, value2, value3, timestamp, account)
           VALUES (1, ?, ?, ?, ?, ?)""",
        (name, str(stars), level_id, now, account_id),
    )


async def _feature_level(
    db: aiosqlite.Connection, account_id: int, level_id: int, feature: int
) -> bool:
    feature_values = {0: (0, 0), 1: (1, 0), 2: (1, 1), 3: (1, 2), 4: (1, 3)}
    if feature not in feature_values:
        return False
    featured, epic = feature_values[feature]
    now = int(time.time())
    await db.execute(
        """UPDATE levels SET starFeatured=?, starEpic=?, rateDate=?
           WHERE levelID=?""",
        (featured, epic, now, level_id),
    )
    await db.execute(
        """INSERT INTO modactions (type, value, value3, timestamp, account)
           VALUES (2, ?, ?, ?, ?)""",
        (str(feature), level_id, now, account_id),
    )
    return True


async def _verify_coins(
    db: aiosqlite.Connection, account_id: int, level_id: int, coins: int
) -> None:
    now = int(time.time())
    await db.execute("UPDATE levels SET starCoins=? WHERE levelID=?", (coins, level_id))
    await db.execute(
        """INSERT INTO modactions (type, value, value3, timestamp, account)
           VALUES (3, ?, ?, ?, ?)""",
        (str(coins), level_id, now, account_id),
    )


async def rate_stars(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await authenticated_account(
        db, form, get_client_ip(request)
    )
    if account is None:
        return PlainTextResponse("-1")
    account_id = int(account["accountID"])
    level_id = number_field(_value(form, "levelID"))
    if level_id <= 0:
        return PlainTextResponse("-1")
    if await has_permission(db, account_id, "actionRateStars"):
        await _rate_level(db, account_id, level_id, 0)
        await db.commit()
    return PlainTextResponse("1")


async def rate_or_suggest_stars(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await authenticated_account(
        db, form, get_client_ip(request)
    )
    level_id = number_field(_value(form, "levelID"))
    if account is None or level_id <= 0:
        return PlainTextResponse("-1")
    account_id = int(account["accountID"])
    stars = number_field(_value(form, "stars"))
    feature = number_field(_value(form, "feature"))
    name, difficulty, auto, demon = _difficulty(stars)

    if await has_permission(db, account_id, "actionRateStars"):
        if feature not in (0, 1, 2, 3, 4):
            return PlainTextResponse("-1")
        await _rate_level(db, account_id, level_id, stars)
        await _feature_level(db, account_id, level_id, feature)
        await _verify_coins(db, account_id, level_id, 1)
        await db.commit()
        return PlainTextResponse("1")
    if await has_permission(db, account_id, "actionSuggestRating"):
        await db.execute(
            """INSERT INTO suggest (
                   suggestBy, suggestLevelId, suggestDifficulty, suggestStars,
                   suggestFeatured, suggestAuto, suggestDemon, timestamp
               ) VALUES (?, ?, ?, ?, ?, ?, ?, strftime('%s','now'))""",
            (
                account_id,
                level_id,
                difficulty,
                stars,
                feature,
                auto,
                demon,
            ),
        )
        await db.commit()
        return PlainTextResponse("1")
    return PlainTextResponse("-2")


async def rate_demon(request: Request):
    form = await _form(request)
    if any(key not in form for key in ("rating", "levelID", "accountID")):
        return PlainTextResponse("-1")
    db: aiosqlite.Connection = request.state.db
    account = await authenticated_account(
        db, form, get_client_ip(request)
    )
    if account is None:
        return PlainTextResponse("-1")
    account_id = int(account["accountID"])
    if not await has_permission(db, account_id, "actionRateDemon"):
        return PlainTextResponse("-1")
    level_id = number_field(_value(form, "levelID"))
    rating = number_field(_value(form, "rating"))
    if level_id <= 0 or rating not in _DEMON_RATINGS:
        return PlainTextResponse("-1")
    difficulty, name = _DEMON_RATINGS[rating]
    now = int(time.time())
    await db.execute(
        "UPDATE levels SET starDemonDiff=? WHERE levelID=?",
        (difficulty, level_id),
    )
    await db.execute(
        """INSERT INTO modactions (type, value, value3, timestamp, account)
           VALUES (10, ?, ?, ?, ?)""",
        (name, level_id, now, account_id),
    )
    await db.commit()
    return PlainTextResponse(str(level_id))


for path in (
    "/likeGJItem.php",
    "/likeGJItem19.php",
    "/likeGJItem20.php",
    "/likeGJItem21.php",
    "/likeGJItem211.php",
    "/likeGJLevel.php",
    "/incl/misc/likeGJItem.php",
):
    router.add_api_route(path, like_item, methods=["POST"])

for path in (
    "/rateGJStars20.php",
    "/incl/levels/rateGJStars.php",
):
    router.add_api_route(path, rate_stars, methods=["POST"])

for path in (
    "/rateGJStars211.php",
    "/suggestGJStars20.php",
    "/incl/levels/suggestGJStars.php",
):
    router.add_api_route(path, rate_or_suggest_stars, methods=["POST"])

for path in (
    "/rateGJDemon21.php",
    "/incl/levels/rateGJDemon.php",
):
    router.add_api_route(path, rate_demon, methods=["POST"])
