from __future__ import annotations


import re
import time
from urllib.parse import quote_plus

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from gdps.client_ip import get_client_ip
from .game_auth import authenticated_account
from .geometry_dash import clean_field, gen_multi, number_field, number_list
from .level_api import _form, _number, _text, _value

router = APIRouter()


def _id_list(value: str) -> list[int] | None:
    if len(value) > 12000 or not re.fullmatch(r"-?[0-9]+(?:,-?[0-9]+)*", value):
        return None
    try:
        values = [int(item) for item in value.split(",")]
    except ValueError:
        return None
    if len(values) > 500 or any(abs(item) > 2_147_483_647 for item in values):
        return None
    return values


def _append_in(where: list[str], parameters: list[object], expression: str, values: list[int]):
    where.append(f"{expression} IN ({','.join('?' for _ in values)})")
    parameters.extend(values)


async def _friends(db: aiosqlite.Connection, account_id: int) -> list[int]:
    cursor = await db.execute(
        """SELECT person2 AS accountID FROM friendships WHERE person1 = ?
           UNION SELECT person1 AS accountID FROM friendships WHERE person2 = ?""",
        (account_id, account_id),
    )
    return [int(row["accountID"]) for row in await cursor.fetchall()]


def _song_string(row: aiosqlite.Row) -> str:
    song_id = row["songTableID"]
    if song_id is None or int(song_id) == 0 or int(row["songDisabled"] or 0) == 1:
        return ""
    download = str(row["songDownload"] or "")
    if ":" in download:
        download = quote_plus(download, safe="")
    name = str(row["songName"] or "").replace("#", "")
    return (
        f"1~|~{song_id}~|~2~|~{name}~|~3~|~{row['songAuthorID'] or 0}~|~"
        f"4~|~{row['songAuthorName'] or ''}~|~5~|~{row['songSize'] or ''}~|~6~|~~|~"
        f"10~|~{download}~|~7~|~~|~8~|~1"
    )


@router.post("/getGJLevels.php")
@router.post("/getGJLevels19.php")
@router.post("/getGJLevels20.php")
@router.post("/getGJLevels21.php")
@router.post("/incl/levels/getGJLevels.php")
async def get_levels(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    client_ip = get_client_ip(request)
    where = ["levels.unlisted = 0"]
    parameters: list[object] = []
    joins = ["LEFT JOIN songs ON levels.songID = songs.ID", "LEFT JOIN users ON levels.userID = users.userID"]
    order_by = "levels.uploadDate DESC"
    order_enabled = True
    limit = 10
    gauntlet_id = 0
    type_text = _value(form, "type")
    selected_type = number_field(type_text, -1) if type_text else 0

    game_version_text = _value(form, "gameVersion")
    if game_version_text and not re.search(r"[0-9]", game_version_text):
        return PlainTextResponse("-1")
    game_version = number_field(game_version_text, 0)
    if game_version == 20 and number_field(_value(form, "binaryVersion"), 0) > 27:
        game_version = 21
    where.append("levels.gameVersion <= ?")
    parameters.append(game_version if game_version else 18)

    if _value(form, "original") == "1":
        where.append("levels.original = 0")
    if _value(form, "coins") == "1":
        where.extend(("levels.starCoins = 1", "levels.coins != 0"))
    if _value(form, "twoPlayer") == "1":
        where.append("levels.twoPlayer = 1")
    if _value(form, "star") not in ("", "0"):
        where.append("levels.starStars != 0")
    if _value(form, "noStar") not in ("", "0"):
        where.append("levels.starStars = 0")

    completed = _id_list(_value(form, "completedLevels"))
    if _value(form, "uncompleted") == "1" and completed:
        _append_in(where, parameters, "levels.levelID NOT", completed)
    if _value(form, "onlyCompleted") == "1":
        if not completed:
            return PlainTextResponse("-1")
        _append_in(where, parameters, "levels.levelID", completed)

    song = _value(form, "song")
    if song:
        song_id = number_field(song)
        if _value(form, "customSong") in ("", "0"):
            where.extend(("levels.audioTrack = ?", "levels.songID = 0"))
            parameters.append(song_id - 1)
        else:
            where.append("levels.songID = ?")
            parameters.append(song_id)

    length_value = number_list(_value(form, "len"))
    if length_value and length_value != "-":
        if re.fullmatch(r"[0-9]+(?:,[0-9]+)*", length_value):
            lengths = _id_list(length_value)
        else:
            lengths = None
        if lengths:
            _append_in(where, parameters, "levels.levelLength", lengths)

    difficulty = number_list(_value(form, "diff", "-"))
    if difficulty == "-1":
        where.append("levels.starDifficulty = 0")
    elif difficulty == "-3":
        where.append("levels.starAuto = 1")
    elif difficulty == "-2":
        where.append("levels.starDemon = 1")
        demon_filter = number_field(_value(form, "demonFilter"), 0)
        demon_difficulties = {1: 3, 2: 4, 3: 0, 4: 5, 5: 6}
        if demon_filter in demon_difficulties:
            where.append("levels.starDemonDiff = ?")
            parameters.append(demon_difficulties[demon_filter])
    elif difficulty != "-":
        difficulty_values = _id_list(difficulty)
        if difficulty_values:
            _append_in(
                where,
                parameters,
                "levels.starDifficulty",
                [value * 10 for value in difficulty_values],
            )
            where.extend(("levels.starAuto = 0", "levels.starDemon = 0"))

    epic_filters: list[str] = []
    if _value(form, "featured") not in ("", "0"):
        epic_filters.append("levels.starFeatured = 1")
    if _value(form, "epic") not in ("", "0"):
        epic_filters.append("levels.starEpic = 1")
    if _value(form, "mythic") not in ("", "0"):
        epic_filters.append("levels.starEpic = 2")
    if _value(form, "legendary") not in ("", "0"):
        epic_filters.append("levels.starEpic = 3")
    if epic_filters:
        where.append("(" + " OR ".join(epic_filters) + ")")

    search_text = clean_field(_value(form, "str"))
    if selected_type in (0, 15):
        order_by = "levels.likes DESC"
        if search_text:
            if re.fullmatch(r"-?[0-9]+", search_text):
                if len(search_text.lstrip("-")) > 10:
                    return PlainTextResponse("-1")
                search_id = int(search_text)
                if not -(2**31) <= search_id <= 2**31 - 1:
                    return PlainTextResponse("-1")
                where = ["levels.levelID = ?"]
                parameters = [search_id]
            else:
                where.append("levels.levelName LIKE ?")
                parameters.append(f"%{search_text}%")
    elif selected_type == 1:
        order_by = "levels.downloads DESC"
    elif selected_type == 2:
        order_by = "levels.likes DESC"
    elif selected_type == 3:
        where.append("levels.uploadDate > ?")
        parameters.append(int(time.time()) - 7 * 24 * 60 * 60)
        order_by = "levels.likes DESC"
    elif selected_type == 5:
        if not re.fullmatch(r"-?[0-9]+", search_text):
            return PlainTextResponse("-1")
        if (
            len(search_text.lstrip("-")) > 10
            or not -(2**31) <= int(search_text) <= 2**31 - 1
        ):
            return PlainTextResponse("-1")
        where.append("users.extID = ?")
        parameters.append(search_text)
    elif selected_type in (6, 17):
        if game_version > 21:
            where.append("(levels.starFeatured != 0 OR levels.starEpic != 0)")
        else:
            where.append("levels.starFeatured != 0")
        order_by = "levels.rateDate DESC, levels.uploadDate DESC"
    elif selected_type == 16:
        where.append("levels.starEpic != 0")
        order_by = "levels.rateDate DESC, levels.uploadDate DESC"
    elif selected_type == 7:
        where.append("levels.objects > 9999")
    elif selected_type in (10, 19, 26):
        ids = _id_list(search_text)
        if not ids:
            return PlainTextResponse("-1")
        _append_in(where, parameters, "levels.levelID", ids)
        if selected_type == 26:
            order_enabled = False
            limit = 100
        else:
            order_enabled = False
    elif selected_type == 11:
        where.append("levels.starStars != 0")
        order_by = "levels.rateDate DESC, levels.uploadDate DESC"
    elif selected_type == 12:
        followed = _id_list(_value(form, "followed"))
        if not followed:
            return PlainTextResponse("-1")
        _append_in(where, parameters, "users.extID", followed)
    elif selected_type == 13:
        account = await authenticated_account(db, form, client_ip)
        if account is None:
            return PlainTextResponse("-1")
        friends = await _friends(db, int(account["accountID"]))
        if not friends:
            return PlainTextResponse("-1")
        _append_in(where, parameters, "users.extID", friends)
    elif selected_type in (21, 22, 23):
        joins.append("INNER JOIN dailyfeatures ON levels.levelID = dailyfeatures.levelID")
        where.append("dailyfeatures.type = ?")
        parameters.append({21: 0, 22: 1, 23: 2}[selected_type])
        order_by = "dailyfeatures.feaID DESC"
    elif selected_type == 25:
        list_id = number_field(search_text)
        if list_id > 2_147_483_647:
            return PlainTextResponse("-1")
        list_cursor = await db.execute("SELECT listlevels FROM lists WHERE listID = ?", (list_id,))
        level_list = await list_cursor.fetchone()
        ids = _id_list(str(level_list["listlevels"])) if level_list else None
        if not ids:
            return PlainTextResponse("-1")
        where = ["levels.levelID IN (" + ",".join("?" for _ in ids) + ")"]
        parameters = ids
    elif selected_type == 27:
        joins.append("LEFT JOIN suggest ON levels.levelID = suggest.suggestLevelId")
        where.append("suggest.suggestLevelId > 0")
        order_by = "suggest.timestamp DESC"

    gauntlet = _value(form, "gauntlet")
    if gauntlet:
        gauntlet_id = number_field(gauntlet)
        cursor = await db.execute(
            "SELECT level1, level2, level3, level4, level5 FROM gauntlets WHERE ID = ?",
            (gauntlet_id,),
        )
        selected = await cursor.fetchone()
        if selected is None:
            return PlainTextResponse("-1")
        level_ids = [int(selected[f"level{i}"]) for i in range(1, 6)]
        where.append(
            "levels.levelID IN (" + ",".join("?" for _ in level_ids) + ")"
        )
        parameters.extend(level_ids)
        order_by = "levels.starStars ASC"
        selected_type = -1

    query_suffix = " FROM levels " + " ".join(joins)
    if where:
        query_suffix += " WHERE " + " AND ".join(f"({condition})" for condition in where)
    count_cursor = await db.execute("SELECT count(*)" + query_suffix, parameters)
    total = int((await count_cursor.fetchone())[0])
    offset = min(number_field(_value(form, "page")) * 10, 2_147_483_647)
    selection = (
        "SELECT levels.*, users.userName AS joinedUserName, users.extID AS joinedExtID, "
        "songs.ID AS songTableID, songs.name AS songName, songs.authorID AS songAuthorID, "
        "songs.authorName AS songAuthorName, songs.size AS songSize, "
        "songs.download AS songDownload, songs.isDisabled AS songDisabled" + query_suffix
    )
    if order_enabled and order_by:
        selection += " ORDER BY " + order_by
    selection += " LIMIT ? OFFSET ?"
    cursor = await db.execute(selection, [*parameters, limit, offset])
    rows = await cursor.fetchall()

    level_records: list[str] = []
    user_records: list[str] = []
    song_records: list[str] = []
    hash_rows: list[tuple[int, int, int]] = []
    for row in rows:
        if _number(row, "unlisted2") != 0 or _number(row, "unlisted") > 1:
            account = await authenticated_account(db, form, client_ip)
            if account is None:
                return PlainTextResponse("-1")
            account_id = int(account["accountID"])
            try:
                creator_id = int(_text(row, "extID"))
            except ValueError:
                creator_id = 0
            if account_id != creator_id:
                friendship_cursor = await db.execute(
                    """SELECT 1 FROM friendships
                       WHERE (person1 = ? AND person2 = ?) OR (person1 = ? AND person2 = ?)
                       LIMIT 1""",
                    (account_id, creator_id, creator_id, account_id),
                )
                if await friendship_cursor.fetchone() is None:
                    continue

        level_id = _number(row, "levelID")
        if gauntlet_id:
            prefix = f"44:{gauntlet_id}:"
        else:
            prefix = ""
        level_records.append(
            prefix
            + ":".join(
                f"{key}:{value}"
                for key, value in (
                    ("1", level_id), ("2", _text(row, "levelName")),
                    ("5", _number(row, "levelVersion")), ("6", _number(row, "userID")),
                    ("8", "10"), ("9", _number(row, "starDifficulty")),
                    ("10", _number(row, "downloads")), ("12", _number(row, "audioTrack")),
                    ("13", _number(row, "gameVersion")), ("14", _number(row, "likes")),
                    ("17", _number(row, "starDemon")), ("43", _number(row, "starDemonDiff")),
                    ("25", _number(row, "starAuto")), ("18", _number(row, "starStars")),
                    ("19", _number(row, "starFeatured")), ("42", _number(row, "starEpic")),
                    ("45", _number(row, "objects")), ("3", _text(row, "levelDesc")),
                    ("15", _number(row, "levelLength")), ("30", _number(row, "original")),
                    ("31", _number(row, "twoPlayer")), ("37", _number(row, "coins")),
                    ("38", _number(row, "starCoins")), ("39", _number(row, "requestedStars")),
                    ("46", 1), ("47", 2), ("40", _number(row, "isLDM")),
                    ("35", _number(row, "songID")),
                )
            )
        )
        joined_name = _text(row, "joinedUserName", _text(row, "userName", "undefined"))
        joined_ext_id = _text(row, "joinedExtID")
        if not joined_ext_id.isdigit():
            joined_ext_id = "0"
        user_records.append(f"{_number(row, 'userID')}:{joined_name}:{joined_ext_id}")
        if game_version > 18:
            song_record = _song_string(row)
            if song_record:
                song_records.append(song_record)
        hash_rows.append((level_id, _number(row, "starStars"), _number(row, "starCoins")))

    parts = ["|".join(level_records), "|".join(user_records)]
    if game_version > 18:
        parts.append("~:~".join(song_records))
    parts.extend((f"{total}:{offset}:{limit}", gen_multi(hash_rows)))
    return PlainTextResponse("#".join(parts))
