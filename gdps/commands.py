from __future__ import annotations

import base64
import datetime as dt
import html
import logging
import time

import aiosqlite

from .config import ROOT, settings
from .discord import send_discord_message
from .permissions import has_permission

logger = logging.getLogger(__name__)


def _integer(value: str, default: int | None = None) -> int | None:
    if not value or not value.isascii() or not value.isdigit():
        return default
    try:
        parsed = int(value)
    except ValueError:
        return default
    return parsed if parsed <= 2**31 - 1 else default


def _clean(value: str) -> str:
    value = html.escape(value.replace("\x00", ""), quote=True).strip()
    for delimiter in ("~", "|", ":", "#", ")"):
        value = value.split(delimiter, 1)[0]
    return value.strip()


async def _log(
    db: aiosqlite.Connection,
    action_type: int,
    account_id: int,
    target_id: int,
    value: str = "0",
    value2: str = "0",
    value4: str = "0",
) -> None:
    await db.execute(
        """INSERT INTO modactions (type, value, value2, value3, value4, timestamp, account)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (action_type, value, value2, target_id, value4, int(time.time()), account_id),
    )


async def _level_permission(
    db: aiosqlite.Connection, account_id: int, level_owner: str, command: str
) -> bool:
    command_name = command.capitalize()
    if await has_permission(db, account_id, f"command{command_name}All"):
        return True
    return (
        str(level_owner) == str(account_id)
        and await has_permission(db, account_id, f"command{command_name}Own")
    )


async def _level_command(
    db: aiosqlite.Connection, account_id: int, comment: str, level_id: int
) -> bool:
    cursor = await db.execute(
        "SELECT extID, levelName FROM levels WHERE levelID = ?", (level_id,)
    )
    level = await cursor.fetchone()
    if level is None:
        return False
    owner = str(level["extID"] or "")
    parts = comment.split()
    command = parts[0].lower() if parts else ""
    args = parts[1:]
    now = int(time.time())

    if command == "!rate" and await has_permission(db, account_id, "commandRate"):
        if len(args) < 1:
            return False
        difficulty = args[0].lower()
        difficulty_map = {
            "easy": (10, 0, 0), "normal": (20, 0, 0), "hard": (30, 0, 0),
            "harder": (40, 0, 0), "insane": (50, 0, 0), "auto": (50, 0, 1),
            "demon": (50, 1, 0),
        }
        star_difficulty, demon, auto = difficulty_map.get(difficulty, (0, 0, 0))
        stars = _integer(args[1], 0) if len(args) > 1 else 0
        coins = args[2] if len(args) > 2 else ""
        featured = args[3] if len(args) > 3 else ""
        await db.execute(
            """UPDATE levels SET starStars=?, starDifficulty=?, starDemon=?,
               starAuto=?, rateDate=? WHERE levelID=?""",
            (stars, star_difficulty, demon, auto, now, level_id),
        )
        await _log(db, 1, account_id, level_id, difficulty, str(stars))
        if featured:
            featured_value = _integer(featured, 0)
            await db.execute(
                "UPDATE levels SET starFeatured=? WHERE levelID=?",
                (featured_value, level_id),
            )
            await _log(db, 2, account_id, level_id, str(featured_value))
        if coins:
            coin_value = _integer(coins, 0)
            await db.execute(
                "UPDATE levels SET starCoins=? WHERE levelID=?",
                (coin_value, level_id),
            )
            await _log(db, 3, account_id, level_id, str(coin_value))
        return True

    admin_commands = {
        "!feature": ("Feature", 2, "starFeatured", "1"),
        "!epic": ("Epic", 4, "starEpic", "1"),
        "!unepic": ("Unepic", 4, "starEpic", "0"),
        "!verifycoins": ("Verifycoins", 2, "starCoins", "1"),
    }
    if command in admin_commands:
        permission, action, column, value = admin_commands[command]
        if await has_permission(db, account_id, f"command{permission}"):
            await db.execute(
                f"UPDATE levels SET {column}=? WHERE levelID=?",
                (int(value), level_id),
            )
            await _log(db, action, account_id, level_id, value)
            return True

    if command in ("!daily", "!weekly"):
        permission = "commandDaily" if command == "!daily" else "commandWeekly"
        feature_type = 0 if command == "!daily" else 1
        if not await has_permission(db, account_id, permission):
            return False
        existing = await db.execute(
            "SELECT 1 FROM dailyfeatures WHERE levelID=? AND type=? LIMIT 1",
            (level_id, feature_type),
        )
        if await existing.fetchone():
            return False
        current = dt.datetime.now().astimezone()
        if feature_type == 0:
            next_slot = int(
                (current + dt.timedelta(days=1))
                .replace(hour=0, minute=0, second=0, microsecond=0)
                .timestamp()
            )
            interval = 86400
        else:
            days_until_monday = 7 - current.weekday()
            next_slot = int(
                (current + dt.timedelta(days=days_until_monday))
                .replace(hour=0, minute=0, second=0, microsecond=0)
                .timestamp()
            )
            interval = 604800
        cursor = await db.execute(
            """SELECT timestamp FROM dailyfeatures
               WHERE timestamp >= ? AND type = ? ORDER BY timestamp DESC LIMIT 1""",
            (next_slot, feature_type),
        )
        latest = await cursor.fetchone()
        timestamp = int(latest["timestamp"]) + interval if latest else next_slot
        await db.execute(
            "INSERT INTO dailyfeatures (levelID, timestamp, type) VALUES (?, ?, ?)",
            (level_id, timestamp, feature_type),
        )
        await _log(
            db, 5, account_id, level_id, "1", value2=str(timestamp),
            value4=str(feature_type),
        )
        return True

    if command in ("!delet", "!delete"):
        if not await has_permission(db, account_id, "commandDelete"):
            return False
        await db.execute("DELETE FROM levels WHERE levelID=?", (level_id,))
        await _log(db, 6, account_id, level_id, "1")
        level_file = ROOT / "data" / "levels" / str(level_id)
        deleted_dir = level_file.parent / "deleted"
        if level_file.is_file():
            deleted_dir.mkdir(parents=True, exist_ok=True)
            destination = deleted_dir / str(level_id)
            if destination.exists():
                destination = deleted_dir / f"{level_id}.{now}"
            level_file.rename(destination)
        return True

    if command == "!setacc" and await has_permission(db, account_id, "commandSetacc"):
        if not args:
            return False
        target = await db.execute(
            "SELECT accountID, userName FROM accounts WHERE userName=? COLLATE NOCASE OR accountID=? LIMIT 1",
            (args[0], _integer(args[0], -1)),
        )
        account = await target.fetchone()
        if account is None:
            return False
        target_id = int(account["accountID"])
        user = await db.execute("SELECT userID FROM users WHERE extID=?", (str(target_id),))
        target_user = await user.fetchone()
        user_id = int(target_user["userID"]) if target_user else 0
        await db.execute(
            "UPDATE levels SET extID=?, userID=?, userName=? WHERE levelID=?",
            (str(target_id), user_id, str(account["userName"]), level_id),
        )
        await _log(db, 7, account_id, level_id, str(account["userName"]))
        return True

    own_commands = {
        "!rename": ("Rename", 8),
        "!pass": ("Pass", 9),
        "!song": ("Song", 16),
        "!description": ("Description", 13),
        "!public": ("Public", 12),
        "!unlist": ("Unlist", 12),
        "!sharecp": ("Sharecp", 11),
        "!ldm": ("Ldm", 14),
        "!unldm": ("Ldm", 14),
    }
    if command not in own_commands or not await _level_permission(
        db, account_id, owner, own_commands[command][0]
    ):
        return False

    action_type = own_commands[command][1]
    tail = comment.partition(" ")[2]
    if command == "!rename":
        name = _clean(tail)
        if not name:
            return False
        await db.execute("UPDATE levels SET levelName=? WHERE levelID=?", (name, level_id))
        await _log(db, action_type, account_id, level_id, name)
    elif command == "!pass":
        password = _integer(_clean(tail))
        if password is None:
            return False
        formatted = f"{password:06d}"
        value = "1" + ("" if formatted == "000000" else formatted)
        await db.execute("UPDATE levels SET password=? WHERE levelID=?", (value, level_id))
        await _log(db, action_type, account_id, level_id, value)
    elif command == "!song":
        song_id = _integer(_clean(tail))
        if song_id is None:
            return False
        await db.execute("UPDATE levels SET songID=? WHERE levelID=?", (song_id, level_id))
        await _log(db, action_type, account_id, level_id, str(song_id))
    elif command == "!description":
        description = base64.b64encode(_clean(tail).encode("utf-8")).decode("ascii")
        await db.execute(
            "UPDATE levels SET levelDesc=? WHERE levelID=?", (description, level_id)
        )
        await _log(db, action_type, account_id, level_id, description)
    elif command in ("!public", "!unlist"):
        unlisted = int(command == "!unlist")
        await db.execute("UPDATE levels SET unlisted=? WHERE levelID=?", (unlisted, level_id))
        await _log(db, action_type, account_id, level_id, str(unlisted))
    elif command == "!sharecp":
        if not args:
            return False
        user = await db.execute(
            "SELECT userID FROM users WHERE userName=? ORDER BY isRegistered DESC LIMIT 1",
            (args[0],),
        )
        target = await user.fetchone()
        if target is None:
            return False
        await db.execute(
            "INSERT INTO cpshares (levelID, userID) VALUES (?, ?)",
            (level_id, int(target["userID"])),
        )
        await db.execute("UPDATE levels SET isCPShared=1 WHERE levelID=?", (level_id,))
        await _log(db, action_type, account_id, level_id, args[0])
    else:
        value = int(command == "!ldm")
        await db.execute("UPDATE levels SET isLDM=? WHERE levelID=?", (value, level_id))
        await _log(db, action_type, account_id, level_id, str(value))
    return True


async def _list_command(
    db: aiosqlite.Connection, account_id: int, comment: str, list_id: int
) -> bool:
    list_id = abs(list_id)
    cursor = await db.execute(
        "SELECT * FROM lists WHERE listID = ?", (list_id,)
    )
    target = await cursor.fetchone()
    if target is None:
        return False
    parts = comment.split()
    command = parts[0].lower()
    args = parts[1:]
    now = int(time.time())

    if command in ("!r", "!rate"):
        stars = _integer(args[0], 0) if args else 0
        difficulty = _integer(args[1], None) if len(args) > 1 else None
        demon_class = len(args) > 2 and args[2].lower() == "demon"
        if difficulty is None:
            difficulty_name = args[1].lower() if len(args) > 1 else ""
            if demon_class:
                difficulty = {
                    "easy": 6, "medium": 7, "hard": 8, "insane": 9,
                    "extreme": 10,
                }.get(difficulty_name)
            else:
                difficulty = {
                    "na": -1, "auto": 0, "easy": 1, "normal": 2,
                    "hard": 3, "harder": 4, "demon": 5,
                }.get(difficulty_name)
        if difficulty is None:
            difficulty = int(target["starDifficulty"])
        optional = 3 if demon_class else 2
        featured = _integer(args[optional], 0) if len(args) > optional else 0
        count = (
            _integer(args[optional + 1], 0)
            if len(args) > optional + 1
            else 0
        )
        if not count:
            count = len(str(target["listlevels"]).split(","))
        if await has_permission(db, account_id, "commandRate"):
            await db.execute(
                """UPDATE lists SET starStars=?, starDifficulty=?, starFeatured=?,
                   countForReward=? WHERE listID=?""",
                (stars, difficulty, featured, count, list_id),
            )
            await _log(db, 30, account_id, list_id, str(stars), str(difficulty))
        elif await has_permission(db, account_id, "actionSuggestRating"):
            suggested_auto = int(difficulty == 0 and not demon_class)
            suggested_demon = int(demon_class or difficulty == 5)
            await db.execute(
                """INSERT INTO suggest
                   (suggestBy, suggestLevelId, suggestDifficulty, suggestStars,
                    suggestFeatured, suggestAuto, suggestDemon, timestamp)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    account_id, -list_id, difficulty, stars, featured,
                    suggested_auto, suggested_demon, now,
                ),
            )
            await _log(db, 31, account_id, list_id, str(stars), str(difficulty))
        else:
            return False
        return True

    if command in ("!f", "!feature"):
        if not await has_permission(db, account_id, "commandFeature"):
            return False
        value = _integer(args[0], 1) if args else 1
        await db.execute("UPDATE lists SET starFeatured=? WHERE listID=?", (value, list_id))
        await _log(db, 32, account_id, list_id, str(value))
        return True

    if command in ("!un", "!unlist"):
        if int(target["accountID"]) != account_id and not await has_permission(
            db, account_id, "commandUnlistAll"
        ):
            return False
        value = _integer(args[0], 1) if args else 1
        await db.execute("UPDATE lists SET unlisted=? WHERE listID=?", (value, list_id))
        await _log(db, 33, account_id, list_id, str(value))
        return True

    if command in ("!d", "!delete"):
        if not await has_permission(db, account_id, "commandDelete"):
            return False
        await db.execute("DELETE FROM lists WHERE listID=?", (list_id,))
        await _log(db, 34, account_id, list_id)
        return True

    if command in ("!acc", "!setacc"):
        if not args or not await has_permission(db, account_id, "commandSetacc"):
            return False
        account = await db.execute(
            "SELECT accountID FROM accounts WHERE accountID=? OR userName=? COLLATE NOCASE LIMIT 1",
            (_integer(args[0], -1), args[0]),
        )
        assigned = await account.fetchone()
        if assigned is None:
            return False
        await db.execute(
            "UPDATE lists SET accountID=? WHERE listID=?",
            (int(assigned["accountID"]), list_id),
        )
        await _log(db, 35, account_id, list_id, str(assigned["accountID"]))
        return True

    if command in ("!re", "!rename"):
        if int(target["accountID"]) != account_id and not await has_permission(
            db, account_id, "commandRenameAll"
        ):
            return False
        name = _clean(comment.partition(" ")[2])
        if not name:
            return False
        await db.execute("UPDATE lists SET listName=? WHERE listID=?", (name, list_id))
        await _log(db, 36, account_id, list_id, name, str(target["listName"]))
        return True

    if command in ("!desc", "!description"):
        if int(target["accountID"]) != account_id and not await has_permission(
            db, account_id, "commandDescriptionAll"
        ):
            return False
        description = base64.b64encode(
            _clean(comment.partition(" ")[2]).encode("utf-8")
        ).decode("ascii")
        await db.execute(
            "UPDATE lists SET listDesc=? WHERE listID=?", (description, list_id)
        )
        await _log(db, 37, account_id, list_id, description)
        return True
    return False


async def execute_comment_command(
    db: aiosqlite.Connection, account_id: int, comment: str, target_id: int
) -> bool:
    if not str(account_id).isdigit() or account_id <= 0 or not comment.startswith("!"):
        return False
    if target_id < 0:
        return await _list_command(db, account_id, comment, target_id)
    return await _level_command(db, account_id, comment, target_id)


async def execute_profile_command(
    db: aiosqlite.Connection, account_id: int, comment: str
) -> bool:
    if not comment.lower().startswith("!discord"):
        return False
    command = comment[9:].strip().lower()
    if command not in {"accept", "deny", "unlink"}:
        return False
    cursor = await db.execute(
        "SELECT userName, discordID, discordLinkReq FROM accounts WHERE accountID=?",
        (account_id,),
    )
    account = await cursor.fetchone()
    if account is None:
        return False
    username = str(account["userName"])
    if command == "accept":
        discord_id = int(account["discordLinkReq"] or 0)
        if discord_id <= 0:
            return False
        await db.execute(
            "UPDATE accounts SET discordID=discordLinkReq, discordLinkReq=0 WHERE accountID=?",
            (account_id,),
        )
        message = f"Your link request to {username} has been accepted!"
    elif command == "deny":
        discord_id = int(account["discordLinkReq"] or 0)
        if discord_id <= 0:
            return False
        await db.execute("UPDATE accounts SET discordLinkReq=0 WHERE accountID=?", (account_id,))
        message = f"Your link request to {username} has been denied!"
    else:
        discord_id = int(account["discordID"] or 0)
        if discord_id <= 0:
            return False
        await db.execute("UPDATE accounts SET discordID=0 WHERE accountID=?", (account_id,))
        message = f"Your Discord account has been unlinked from {username}!"
    if settings.discord_enabled:
        try:
            await send_discord_message(settings, str(discord_id), message)
        except RuntimeError:
            logger.exception("Could not send Discord account-link command notification")
            raise
    return True
