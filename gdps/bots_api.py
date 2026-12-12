from __future__ import annotations

import time
from urllib.parse import parse_qs

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

router = APIRouter()


def _text(value: object) -> str:
    return str(value or "").replace("\r", " ").replace("\n", " ").replace("`", "'")


def _number(value: str | None, default: int = 0, maximum: int = 1000) -> int:
    if value is None or not value.isascii() or not value.isdigit():
        return default
    return min(int(value), maximum)


async def _level(db: aiosqlite.Connection, query: str):
    cursor = await db.execute(
        """SELECT l.*, u.userName AS creatorName, s.name AS songName,
                  s.authorName AS songAuthor
           FROM levels l LEFT JOIN users u ON u.userID=l.userID
           LEFT JOIN songs s ON s.ID=l.songID
           WHERE l.unlisted=0 AND l.isDeleted=0 AND
             (CAST(l.levelID AS TEXT)=? OR l.levelName LIKE ?)
           ORDER BY CASE WHEN CAST(l.levelID AS TEXT)=? THEN 0 ELSE 1 END,
                    l.likes DESC LIMIT 1""",
        (query, f"%{query}%", query),
    )
    return await cursor.fetchone()


def _song(level) -> str:
    if int(level["songID"] or 0) and level["songName"]:
        return (
            f"{_text(level['songName'])} by {_text(level['songAuthor'])} "
            f"({int(level['songID'])})"
        )
    return f"Official track {int(level['audioTrack'] or 0)}"


def _level_summary(level, heading: str) -> str:
    return (
        f"{heading}\r\n"
        f"**NAME:** {_text(level['levelName'])}\r\n"
        f"**ID:** {int(level['levelID'])}\r\n"
        f"**Author:** {_text(level['creatorName']) or 'Unknown'}\r\n"
        f"**Song:** {_song(level)}\r\n"
        f"**Difficulty:** {int(level['starDifficulty'])}"
        f"{' Demon' if int(level['starDemon']) else ''}"
        f"{' Auto' if int(level['starAuto']) else ''} "
        f"{int(level['starStars'])} stars\r\n"
        f"**Likes:** {int(level['likes'])}\r\n"
        f"**Downloads:** {int(level['downloads'])}"
    )


@router.get("/tools/bot/dailyLevelBot.php", response_class=PlainTextResponse)
async def daily_level_bot(request: Request):
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        """SELECT levelID, timestamp FROM dailyfeatures
           WHERE timestamp<=? ORDER BY timestamp DESC LIMIT 1""",
        (int(time.time()),),
    )
    daily = await cursor.fetchone()
    if daily is None:
        return PlainTextResponse("No daily level is configured.")
    level = await _level(db, str(int(daily["levelID"])))
    if level is None:
        return PlainTextResponse("The daily level does not exist.")
    text = _level_summary(level, "***CURRENT DAILY LEVEL***")
    text += (
        f"\r\n**Daily Since:** "
        f"{time.strftime('%d-%m-%Y %H:%M', time.localtime(int(daily['timestamp'])))}"
        f"\r\nDo `!level {int(level['levelID'])}` for more info."
    )
    return PlainTextResponse(text)


@router.get("/tools/bot/latestSongBot.php", response_class=PlainTextResponse)
async def latest_song_bot(request: Request):
    cursor = await request.state.db.execute("SELECT COALESCE(MAX(ID), 0)+1 FROM songs")
    return PlainTextResponse(str(int((await cursor.fetchone())[0])))


@router.get("/tools/bot/leaderboardsBot.php", response_class=PlainTextResponse)
async def leaderboards_bot(request: Request, type: str = "", page: str = "1"):
    kind = type.lower()
    fields = {
        "stars": ("users", "stars", "userID", "extID"),
        "diamonds": ("users", "diamonds", "userID", "extID"),
        "usrcoins": ("users", "userCoins", "userID", "extID"),
        "coins": ("users", "coins", "userID", "extID"),
        "demons": ("users", "demons", "userID", "extID"),
        "cp": ("users", "creatorPoints", "userID", "extID"),
        "orbs": ("users", "orbs", "userID", "extID"),
        "levels": ("users", "completedLvls", "userID", "extID"),
    }
    offset = (_number(page, 1, 10000) - 1) * 10
    if kind == "friends":
        cursor = await request.state.db.execute(
            """SELECT userName, friendsCount AS score, accountID AS id
               FROM accounts ORDER BY friendsCount DESC LIMIT 10 OFFSET ?""",
            (offset,),
        )
    elif kind in fields:
        _, column, id_column, _ = fields[kind]
        cursor = await request.state.db.execute(
            f"""SELECT userName, {column} AS score, {id_column} AS id,
                       extID AS account_id
                FROM users WHERE isBanned=0 ORDER BY {column} DESC LIMIT 10 OFFSET ?""",
            (offset,),
        )
    else:
        return PlainTextResponse(
            "Valid types: Stars, Diamonds, Coins, Usrcoins, Demons, CP, Orbs, Levels, Friends"
        )
    rows = await cursor.fetchall()
    lines = [f"***{kind.upper()} LEADERBOARD - PAGE {offset // 10 + 1}***"]
    for rank, row in enumerate(rows, offset + 1):
        account_id = row["account_id"] if "account_id" in row.keys() else row["id"]
        linked = await request.state.db.execute(
            "SELECT discordID FROM accounts WHERE accountID=?",
            (_number(str(account_id), -1, 2**31 - 1),),
        )
        link = await linked.fetchone()
        linked_label = "N/A" if link is None else ("Yes" if int(link["discordID"]) else "No")
        lines.append(
            f"{rank:>4} | {_text(row['userName']):>15} | "
            f"{int(row['score'] or 0):>12} | {linked_label}"
        )
    return PlainTextResponse("\r\n".join(lines))


@router.get("/tools/bot/levelSearchBot.php", response_class=PlainTextResponse)
async def level_search_bot(request: Request, str: str = ""):
    query = str.strip()[:100]
    if not query:
        return PlainTextResponse("Please supply a level ID or name.")
    level = await _level(request.state.db, query)
    if level is None:
        return PlainTextResponse("The level you are searching for doesn't exist.")
    return PlainTextResponse(_level_summary(level, f"***SHOWING RESULT FOR {_text(query)}***"))


@router.get("/tools/bot/modActionsBot.php", response_class=PlainTextResponse)
async def mod_actions_bot(request: Request):
    cursor = await request.state.db.execute(
        """SELECT DISTINCT a.accountID, a.userName, a.discordID,
                  COALESCE(u.lastPlayed, 0) AS lastPlayed,
                  (SELECT COUNT(*) FROM modactions m WHERE m.account=a.accountID) AS actions,
                  (SELECT COUNT(*) FROM modactions m
                   WHERE m.account=a.accountID AND m.type=1) AS rated
           FROM roles r JOIN roleassign ra ON ra.roleID=r.roleID
           JOIN accounts a ON a.accountID=ra.accountID
           LEFT JOIN users u ON u.extID=CAST(a.accountID AS TEXT)
           WHERE r.toolModactions=1 ORDER BY r.priority DESC, a.userName"""
    )
    rows = await cursor.fetchall()
    output = [
        "Mod actions:",
        "`| Name | Actions count | Levels count | Last online | Linked? |`",
    ]
    for row in rows:
        last_played = int(row["lastPlayed"] or 0)
        last_online = time.strftime("%d/%m/%Y %H:%M", time.localtime(last_played)) if last_played else "Never"
        output.append(
            f"| {_text(row['userName'])} | {int(row['actions'])} | "
            f"{int(row['rated'])} | {last_online} | "
            f"{'Yes' if int(row['discordID'] or 0) else 'No'} |"
        )
    return PlainTextResponse("\r\n".join(output))


@router.get("/tools/bot/playerStatsBot.php", response_class=PlainTextResponse)
async def player_stats_bot(request: Request, player: str = ""):
    value = player.strip()[:100]
    if not value:
        return PlainTextResponse("Please supply a player name or user ID.")
    cursor = await request.state.db.execute(
        """SELECT * FROM users WHERE userName=? COLLATE NOCASE OR userID=?
           ORDER BY stars DESC LIMIT 1""",
        (value, _number(value, -1, 2**31 - 1)),
    )
    user = await cursor.fetchone()
    if user is None:
        cursor = await request.state.db.execute(
            "SELECT * FROM users WHERE userName LIKE ? ORDER BY stars DESC LIMIT 1",
            (value + "%",),
        )
        user = await cursor.fetchone()
    if user is None:
        return PlainTextResponse("No account with this or a similar name has been found.")
    account_id = str(user["extID"])
    cursor = await request.state.db.execute(
        "SELECT * FROM accounts WHERE accountID=?", (_number(account_id, -1),)
    )
    account = await cursor.fetchone()
    cursor = await request.state.db.execute(
        "SELECT COUNT(*)+1 FROM users WHERE isBanned=0 AND gameVersion>19 AND stars>?",
        (user["stars"],),
    )
    rank = int((await cursor.fetchone())[0])
    cursor = await request.state.db.execute(
        "SELECT COUNT(*)+1 FROM users WHERE isCreatorBanned=0 AND creatorPoints>?",
        (user["creatorPoints"],),
    )
    cp_rank = int((await cursor.fetchone())[0])
    output = [
        f"**Name:** {_text(user['userName'])}",
        f"**User ID:** {int(user['userID'])}",
    ]
    if account:
        output.append(f"**Account ID:** {int(account['accountID'])}")
    output += [
        f"**Stars:** {int(user['stars'])}",
        f"**Coins:** {int(user['coins'])}",
        f"**User Coins:** {int(user['userCoins'])}",
        f"**Diamonds:** {int(user['diamonds'])}",
        f"**Demons:** {int(user['demons'])}",
        f"**Orbs:** {int(user['orbs'])}",
        f"**Completed Levels:** {int(user['completedLvls'])}",
        f"**Creator points:** {user['creatorPoints']}",
        f"**Leaderboards rank:** {rank}",
        f"**Creator leaderboard rank:** {cp_rank}",
    ]
    if account:
        for label, field, base in (
            ("YouTube", "youtubeurl", "https://youtube.com/channel/"),
            ("Twitter", "twitter", "https://twitter.com/"),
            ("Twitch", "twitch", "https://twitch.tv/"),
        ):
            if account[field]:
                output.append(f"**{label}:** {base}{_text(account[field])}")
        output.append(
            f"**Discord:** {'Linked' if int(account['discordID'] or 0) else 'None'}"
        )
    return PlainTextResponse("\r\n".join(output))


@router.get("/tools/bot/songListBot.php", response_class=PlainTextResponse)
async def song_list_bot(request: Request, page: str = "1"):
    page_number = max(1, _number(page, 1, 100000))
    cursor = await request.state.db.execute(
        """SELECT ID, name FROM songs WHERE ID>=5000000
           ORDER BY ID DESC LIMIT 20 OFFSET ?""",
        ((page_number - 1) * 20,),
    )
    songs = await cursor.fetchall()
    lines = [f"***SHOWING PAGE {page_number}***"]
    lines.extend(
        f"**{int(song['ID'])} : **{_text(song['name']).replace('_', ' ')}"
        for song in songs
    )
    lines.append("***USE !songlist <page> TO SEE MORE SONGS***")
    return PlainTextResponse("\r\n".join(lines))


@router.get("/tools/bot/songSearchBot.php", response_class=PlainTextResponse)
async def song_search_bot(request: Request, str: str = ""):
    value = str.strip()[:100]
    cursor = await request.state.db.execute(
        """SELECT ID, name FROM songs WHERE CAST(ID AS TEXT)=? OR name LIKE ?
           ORDER BY ID DESC LIMIT 100""",
        (value, f"%{value}%"),
    )
    songs = await cursor.fetchall()
    lines = [f"***SHOWING RESULTS FOR {_text(value)}***"]
    lines.extend(
        f"**{int(song['ID'])} : **{_text(song['name']).replace('_', ' ')}"
        for song in songs
    )
    result = "\r\n".join(lines)
    return PlainTextResponse(
        "Too many results, please specify your search query."
        if len(result) > 1900
        else result if songs else result + "\r\nNothing found."
    )


@router.post("/tools/bot/userLevelSearchBot.php", response_class=PlainTextResponse)
async def user_level_search_bot(request: Request):
    form = parse_qs(
        (await request.body()).decode("utf-8", errors="replace"),
        keep_blank_values=True,
    )
    value = form.get("str", [""])[0].strip()[:100]
    cursor = await request.state.db.execute(
        "SELECT accountID FROM accounts WHERE userName=? COLLATE NOCASE",
        (value,),
    )
    account = await cursor.fetchone()
    if account is None:
        return PlainTextResponse("The user you are searching for doesn't exist")
    cursor = await request.state.db.execute(
        "SELECT userID FROM users WHERE extID=?", (str(account["accountID"]),)
    )
    user = await cursor.fetchone()
    if user is None:
        return PlainTextResponse("This user doesn't have any levels.")
    cursor = await request.state.db.execute(
        """SELECT levelName, levelID FROM levels
           WHERE userID=? AND unlisted=0 AND isDeleted=0 ORDER BY levelID""",
        (int(user["userID"]),),
    )
    levels = await cursor.fetchall()
    if not levels:
        return PlainTextResponse("This user doesn't have any levels.")
    lines = ["```", "        Level ID | Level Name", "--------------------------------------"]
    lines.extend(f"{int(row['levelID']):>16} | {_text(row['levelName'])}" for row in levels)
    lines.append("```")
    return PlainTextResponse("\r\n".join(lines))


@router.get("/tools/bot/whoRatedBot.php", response_class=PlainTextResponse)
async def who_rated_bot(request: Request, level: str = ""):
    if not level.isascii() or not level.isdigit():
        return PlainTextResponse("Please supply a valid level ID.")
    cursor = await request.state.db.execute(
        """SELECT a.userName FROM modactions m
           JOIN accounts a ON a.accountID=m.account
           WHERE m.value3=? AND m.type=1 ORDER BY m.timestamp""",
        (level,),
    )
    rows = await cursor.fetchall()
    return PlainTextResponse(
        "".join(f"{_text(row['userName'])} did!\r\n" for row in rows)
        if rows else "Nobody did!"
    )

