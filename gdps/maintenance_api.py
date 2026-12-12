from __future__ import annotations

import hmac
import time
from collections import defaultdict

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from gdps.config import settings

router = APIRouter()


async def _authorized(request: Request) -> bool:
    expected = settings.gdps_cron_token
    supplied = request.headers.get("x-cron-token", "")
    return bool(expected) and hmac.compare_digest(expected, supplied)


def _denied() -> PlainTextResponse:
    return PlainTextResponse("Maintenance endpoint disabled or unauthorized.", status_code=404)


async def _fix_creator_points(db: aiosqlite.Connection) -> str:
    credits: defaultdict[int, float] = defaultdict(float)
    cursor = await db.execute(
        "SELECT levelID, userID, starStars, starFeatured, starEpic, isCPShared FROM levels"
    )
    for level in await cursor.fetchall():
        creator_id = int(level["userID"])
        points = (
            int(int(level["starStars"]) != 0)
            + int(int(level["starFeatured"]) != 0)
            + int(level["starEpic"] or 0)
        )
        if not points:
            continue
        if int(level["isCPShared"]):
            shares = await db.execute(
                "SELECT userID FROM cpshares WHERE levelID=?",
                (int(level["levelID"]),),
            )
            recipients = [creator_id] + [int(row["userID"]) for row in await shares.fetchall()]
            each = points / len(recipients)
            for user_id in recipients:
                credits[user_id] += each
        else:
            credits[creator_id] += points

    cursor = await db.execute("SELECT level1,level2,level3,level4,level5 FROM gauntlets")
    for gauntlet in await cursor.fetchall():
        for column in ("level1", "level2", "level3", "level4", "level5"):
            level_id = int(gauntlet[column])
            if not level_id:
                continue
            owner = await db.execute(
                "SELECT userID FROM levels WHERE levelID=?", (level_id,)
            )
            row = await owner.fetchone()
            if row is not None:
                credits[int(row["userID"])] += 1

    cursor = await db.execute(
        "SELECT levelID FROM dailyfeatures WHERE timestamp<?",
        (int(time.time()),),
    )
    for daily in await cursor.fetchall():
        owner = await db.execute(
            "SELECT userID FROM levels WHERE levelID=?",
            (int(daily["levelID"]),),
        )
        row = await owner.fetchone()
        if row is not None:
            credits[int(row["userID"])] += 1

    await db.execute("UPDATE users SET creatorPoints=0")
    await db.executemany(
        "UPDATE users SET creatorPoints=? WHERE userID=?",
        [(points, user_id) for user_id, points in credits.items()],
    )
    return f"Recalculated creator points for {len(credits)} users."


async def _autoban(db: aiosqlite.Connection) -> str:
    cursor = await db.execute(
        """SELECT
           (SELECT SUM(coins) FROM levels WHERE starCoins<>0) AS rated_coins,
           COALESCE((SELECT SUM(l.starCoins) FROM dailyfeatures d
                     JOIN levels l ON l.levelID=d.levelID),0) AS daily_coins,
           (SELECT SUM(starDemon) FROM levels) AS level_demons,
           COALESCE((SELECT SUM(l.starDemon) FROM dailyfeatures d
                     JOIN levels l ON l.levelID=d.levelID),0) AS daily_demons,
           COALESCE((SELECT SUM(starStars) FROM levels),0)
             +COALESCE((SELECT SUM(stars) FROM mappacks),0)
             +COALESCE((SELECT SUM(l.starStars) FROM (
                 SELECT level1 AS levelID FROM gauntlets UNION ALL
                 SELECT level2 FROM gauntlets UNION ALL
                 SELECT level3 FROM gauntlets UNION ALL
                 SELECT level4 FROM gauntlets UNION ALL
                 SELECT level5 FROM gauntlets
               ) g JOIN levels l ON l.levelID=g.levelID),0) AS star_sum,
           COALESCE((SELECT SUM(l.starStars) FROM dailyfeatures d
                     JOIN levels l ON l.levelID=d.levelID),0) AS daily_stars,
           COALESCE((SELECT SUM(starStars) FROM levels WHERE levelLength=5),0)
             AS moon_sum"""
    )
    sums = await cursor.fetchone()
    rated_coins = sums["rated_coins"]
    coin_limit = 10
    if rated_coins is not None:
        coin_limit += int(float(rated_coins) * 1.25) + int(sums["daily_coins"])
    level_demons = sums["level_demons"]
    demon_limit = 3
    if level_demons is not None:
        demon_limit += int(float(level_demons) * 1.0625)
    demon_limit += int(sums["daily_demons"])
    limits = {
        "maxCoins": coin_limit,
        "maxDemons": demon_limit,
        "maxStars": 212 + int(float(sums["star_sum"]) + float(sums["daily_stars"]) * 1.25),
        "maxMoons": 25 + int(sums["moon_sum"]),
    }
    cursor = await db.execute(
        """UPDATE users SET isBanned=1
           WHERE stars>? OR demons>? OR userCoins>? OR moons>?
              OR stars<0 OR demons<0 OR coins<0 OR userCoins<0
              OR diamonds<0 OR moons<0""",
        (
            limits["maxStars"],
            limits["maxDemons"],
            limits["maxCoins"],
            limits["maxMoons"],
        ),
    )
    banned = cursor.rowcount
    table = await db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bannedips'"
    )
    if await table.fetchone() is not None:
        ips = await db.execute("SELECT IP FROM bannedips")
        for row in await ips.fetchall():
            await db.execute(
                "UPDATE users SET isBanned=1 WHERE IP LIKE ?",
                (str(row["IP"]) + "%",),
            )
    return f"Autoban complete; banned {banned} account(s) by progression limits."


async def _fix_friends(db: aiosqlite.Connection) -> str:
    cursor = await db.execute(
        """SELECT person, COUNT(*) AS amount FROM (
             SELECT person1 AS person FROM friendships
             UNION ALL
             SELECT person2 AS person FROM friendships
           ) GROUP BY person"""
    )
    counts = {int(row["person"]): int(row["amount"]) for row in await cursor.fetchall()}
    await db.execute("UPDATE accounts SET friendsCount=0")
    await db.executemany(
        "UPDATE accounts SET friendsCount=? WHERE accountID=?",
        [(count, account_id) for account_id, count in counts.items()],
    )
    return f"Recalculated friend counts for {len(counts)} accounts."


async def _remove_blank_records(db: aiosqlite.Connection) -> str:
    cursor = await db.execute("DELETE FROM users WHERE extID=''")
    users = cursor.rowcount
    cursor = await db.execute(
        "DELETE FROM songs WHERE download='' OR download='10' OR download LIKE 'file:%'"
    )
    songs = cursor.rowcount
    await db.execute("UPDATE levels SET password=0 WHERE password=2")
    return f"Removed {users} invalid user(s) and {songs} invalid song(s); fixed invalid level passwords."


async def _song_counts(db: aiosqlite.Connection) -> str:
    await db.execute(
        """UPDATE songs SET levelsCount=(
             SELECT COUNT(*) FROM levels WHERE levels.songID=songs.ID
           )"""
    )
    cursor = await db.execute("SELECT COUNT(*) FROM songs")
    return f"Recalculated song level counts for {int((await cursor.fetchone())[0])} songs."


async def _fix_names(db: aiosqlite.Connection) -> str:
    if time.strftime("%d-%m", time.localtime()) == "01-04":
        return "Username synchronization is skipped on April 1."
    await db.execute(
        """UPDATE users SET userName=(
             SELECT userName FROM accounts WHERE accountID=CAST(users.extID AS INTEGER)
           )
           WHERE extID GLOB '[0-9]*'
             AND extID NOT GLOB '*[^0-9]*'
             AND EXISTS (SELECT 1 FROM accounts
                         WHERE accountID=CAST(users.extID AS INTEGER)
                           AND length(userName)<=69)"""
    )
    await db.execute(
        """UPDATE users SET userName='Invalid Username'
           WHERE extID GLOB '[0-9]*'
             AND extID NOT GLOB '*[^0-9]*'
             AND EXISTS (SELECT 1 FROM accounts
                         WHERE accountID=CAST(users.extID AS INTEGER)
                           AND length(userName)>69)"""
    )
    return "Synchronized registered player names from account names."


async def _delete_unused(db: aiosqlite.Connection) -> str:
    cutoff = int(time.time()) - 7 * 86400
    cursor = await db.execute(
        """DELETE FROM users
           WHERE (extID NOT GLOB '[0-9]*' OR extID GLOB '*[^0-9]*')
             AND lastPlayed<?
             AND NOT EXISTS (SELECT 1 FROM levels WHERE levels.userID=users.userID)
             AND NOT EXISTS (SELECT 1 FROM comments WHERE comments.userID=users.userID)""",
        (cutoff,),
    )
    return f"Deleted {cursor.rowcount} unused unregistered account(s)."


async def _run(db: aiosqlite.Connection, job: str) -> str:
    actions = {
        "autoban": _autoban,
        "fixcps": _fix_creator_points,
        "friendsLeaderboard": _fix_friends,
        "removeBlankLevels": _remove_blank_records,
        "songsCount": _song_counts,
        "fixnames": _fix_names,
        "deleteUnused": _delete_unused,
    }
    if job not in actions:
        raise ValueError(f"Unknown maintenance job: {job}")
    await db.execute("BEGIN IMMEDIATE")
    try:
        message = await actions[job](db)
        await db.commit()
        return message
    except aiosqlite.Error:
        await db.rollback()
        raise


async def run_job(request: Request, job: str) -> PlainTextResponse:
    if not await _authorized(request):
        return _denied()
    result = await _run(request.state.db, job)
    return PlainTextResponse(result)


@router.post("/tools/cron/autoban.php")
async def autoban_job(request: Request):
    return await run_job(request, "autoban")


@router.post("/tools/cron/fixcps.php")
async def creator_points_job(request: Request):
    return await run_job(request, "fixcps")


@router.post("/tools/cron/fixnames.php")
async def fix_names_job(request: Request):
    return await run_job(request, "fixnames")


@router.post("/tools/cron/friendsLeaderboard.php")
async def friends_count_job(request: Request):
    return await run_job(request, "friendsLeaderboard")


@router.post("/tools/cron/removeBlankLevels.php")
async def remove_invalid_data_job(request: Request):
    return await run_job(request, "removeBlankLevels")


@router.post("/tools/cron/songsCount.php")
async def song_counts_job(request: Request):
    return await run_job(request, "songsCount")


@router.post("/tools/cleanup/deleteUnused.php")
async def unused_accounts_job(request: Request):
    return await run_job(request, "deleteUnused")


@router.post("/tools/cron/cron.php")
async def all_maintenance_jobs(request: Request):
    if not await _authorized(request):
        return _denied()
    messages = []
    for job in (
        "fixcps",
        "autoban",
        "friendsLeaderboard",
        "removeBlankLevels",
        "songsCount",
        "fixnames",
    ):
        messages.append(await _run(request.state.db, job))
    return PlainTextResponse("\n".join(messages) + "\nMaintenance complete.")

