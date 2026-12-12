from __future__ import annotations


import base64
import datetime as dt
import re
import time
from urllib.parse import parse_qs

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from gdps.client_ip import get_client_ip
from .commands import execute_comment_command, execute_profile_command
from .config import settings
from .game_auth import authenticated_account
from .geometry_dash import clean_field, number_field
from .permissions import has_permission

router = APIRouter()


async def _form(request: Request) -> dict[str, list[str]]:
    return parse_qs(
        (await request.body()).decode("utf-8", errors="replace"),
        keep_blank_values=True,
    )


def _value(form: dict[str, list[str]], key: str, default: str = "") -> str:
    return form.get(key, [default])[0]


def _decode_command(comment: str) -> str:
    try:
        decoded = base64.b64decode(comment, validate=False).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return comment
    return decoded if decoded.startswith("!") else comment


async def _get_user_id(
    db: aiosqlite.Connection, ext_id: str, username: str = "Undefined"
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


async def _submitter(
    db: aiosqlite.Connection,
    form: dict[str, list[str]],
    request: Request,
) -> tuple[str, bool] | None:
    game_version = number_field(_value(form, "gameVersion"), 0)
    udid = clean_field(_value(form, "udid"))
    if udid and game_version < 20 and settings.unregistered_submissions:
        if not udid.isdigit():
            return udid, False
        return None
    if _value(form, "accountID") not in ("", "0"):
        account = await authenticated_account(
            db, form, get_client_ip(request)
        )
        if account is not None:
            return str(account["accountID"]), True
    return None


@router.post("/uploadGJComment.php")
@router.post("/uploadGJComment19.php")
@router.post("/uploadGJComment20.php")
@router.post("/uploadGJComment21.php")
@router.post("/dashboard/uploadGJComment21.php")
@router.post("/incl/comments/uploadGJComment.php")
async def upload_level_comment(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    submitter = await _submitter(db, form, request)
    if submitter is None:
        return PlainTextResponse("-1")
    ext_id, registered = submitter
    username = clean_field(_value(form, "userName"))
    game_version = number_field(_value(form, "gameVersion"), 0)
    level_text = _value(form, "levelID")
    if not re.fullmatch(r"-?[0-9]{1,10}", level_text):
        return PlainTextResponse("-1")
    level_id = int(level_text)
    if not -(2**31) <= level_id <= 2**31 - 1:
        return PlainTextResponse("-1")
    percent = number_field(_value(form, "percent"), 0)
    comment = clean_field(_value(form, "comment"))
    stored_comment = (
        base64.b64encode(comment.encode("utf-8")).decode("ascii")
        if game_version < 20
        else comment
    )
    user_id = await _get_user_id(db, ext_id, username)

    if ext_id.isdigit() and await execute_comment_command(
        db, int(ext_id), _decode_command(stored_comment), level_id
    ):
        await db.commit()
        return PlainTextResponse(
            "temp_0_Command executed successfully!" if game_version > 20 else "-1"
        )

    if not ext_id or not stored_comment:
        return PlainTextResponse("-1")
    await db.execute(
        """INSERT INTO comments
           (userName, comment, levelID, userID, timestamp, percent)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (username, stored_comment, level_id, user_id, int(time.time()), percent),
    )
    if registered and percent:
        score = await db.execute(
            """SELECT percent FROM levelscores
               WHERE accountID=? AND levelID=? AND dailyID=0 LIMIT 1""",
            (int(ext_id), level_id),
        )
        previous = await score.fetchone()
        if previous is None:
            await db.execute(
                """INSERT INTO levelscores (accountID, levelID, percent, uploadDate)
                   VALUES (?, ?, ?, ?)""",
                (int(ext_id), level_id, percent, int(time.time())),
            )
        elif percent > int(previous["percent"]):
            await db.execute(
                """UPDATE levelscores SET percent=?, uploadDate=?
                   WHERE accountID=? AND levelID=? AND dailyID=0""",
                (percent, int(time.time()), int(ext_id), level_id),
            )
    await db.commit()
    return PlainTextResponse("1")


@router.post("/getGJComments.php")
@router.post("/getGJComments19.php")
@router.post("/getGJComments20.php")
@router.post("/getGJComments21.php")
@router.post("/getGJCommentHistory.php")
@router.post("/incl/comments/getGJComments.php")
async def get_level_comments(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    game_version = number_field(_value(form, "gameVersion"), 0)
    binary_version = number_field(_value(form, "binaryVersion"), 0)
    mode = number_field(_value(form, "mode"), 0)
    count = min(max(number_field(_value(form, "count"), 10), 1), 100)
    page = max(number_field(_value(form, "page"), 0), 0)
    offset = page * count
    is_user = "userID" in form
    if "levelID" in form:
        filter_column, filter_id = "levelID", clean_field(_value(form, "levelID"))
        user_join = ""
        user_filter = ""
        display_level = False
    elif is_user:
        filter_column, filter_id = "userID", clean_field(_value(form, "userID"))
        user_join = "INNER JOIN levels ON comments.levelID=levels.levelID"
        user_filter = "AND levels.unlisted=0"
        display_level = True
    else:
        return PlainTextResponse("-1")
    if not filter_id.isdigit():
        return PlainTextResponse("-1")
    cursor = await db.execute(
        f"""SELECT COUNT(*) AS count FROM comments {user_join}
            WHERE comments.{filter_column}=? {user_filter}""",
        (int(filter_id),),
    )
    total = int((await cursor.fetchone())["count"])
    if total == 0:
        return PlainTextResponse("-2")
    order = "likes" if mode else "commentID"
    cursor = await db.execute(
        f"""SELECT comments.levelID, comments.commentID, comments.timestamp,
                   comments.comment, comments.userID, comments.likes, comments.isSpam,
                   comments.percent, users.userName, users.icon, users.color1,
                   users.color2, users.iconType, users.special, users.extID
            FROM comments LEFT JOIN users ON comments.userID=users.userID
            {user_join} WHERE comments.{filter_column}=? {user_filter}
            ORDER BY comments.{order} DESC LIMIT ? OFFSET ?""",
        (int(filter_id), count, offset),
    )
    comments = await cursor.fetchall()
    pieces: list[str] = []
    user_rows: list[str] = []
    seen_users: set[int] = set()
    for comment in comments:
        if display_level:
            pieces.append(f"1~{comment['levelID']}~")
        text = str(comment["comment"] or "")
        if game_version < 20:
            try:
                text = base64.b64decode(text).decode("utf-8", errors="replace")
            except ValueError:
                text = ""
        stamp = dt.datetime.fromtimestamp(int(comment["timestamp"]))
        date_text = f"{stamp.day:02}/{stamp.month:02}/{stamp.year} {stamp.hour}.{stamp.minute:02}"
        pieces.append(
            f"2~{text}~3~{comment['userID']}~4~{comment['likes']}~5~0"
            f"~7~{comment['isSpam']}~9~{date_text}~6~{comment['commentID']}"
            f"~10~{comment['percent']}"
        )
        if comment["userName"]:
            user_id = int(comment["userID"])
            ext_id = str(comment["extID"] or "0")
            ext_id = ext_id if ext_id.isdigit() else "0"
            if binary_version > 31:
                badge_cursor = await db.execute(
                    """SELECT COALESCE(MAX(r.modBadgeLevel), 0) AS badge
                       FROM roleassign a JOIN roles r ON r.roleID=a.roleID
                       WHERE a.accountID=?""",
                    (int(ext_id),),
                )
                badge = int((await badge_cursor.fetchone())["badge"])
                color = ""
                if badge:
                    color_cursor = await db.execute(
                        """SELECT r.commentColor FROM roleassign a
                           JOIN roles r ON r.roleID=a.roleID WHERE a.accountID=?
                           ORDER BY r.modBadgeLevel DESC, r.priority DESC LIMIT 1""",
                        (int(ext_id),),
                    )
                    color_row = await color_cursor.fetchone()
                    color = f"~12~{color_row['commentColor']}" if color_row else ""
                pieces.append(
                    f"~11~{badge}{color}:1~{comment['userName']}~7~1"
                    f"~9~{comment['icon']}~10~{comment['color1']}"
                    f"~11~{comment['color2']}~14~{comment['iconType']}"
                    f"~15~{comment['special']}~16~{ext_id}"
                )
            elif user_id not in seen_users:
                seen_users.add(user_id)
                user_rows.append(f"{user_id}:{comment['userName']}:{ext_id}")
        pieces.append("|")
    body = "".join(pieces).removesuffix("|")
    if binary_version < 32:
        body += "#" + "|".join(user_rows)
    body += f"#{total}:{offset}:{len(comments)}"
    return PlainTextResponse(body)


@router.post("/deleteGJComment.php")
@router.post("/deleteGJComment20.php")
@router.post("/incl/comments/deleteGJComment.php")
async def delete_level_comment(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await authenticated_account(
        db, form, get_client_ip(request)
    )
    if account is None:
        return PlainTextResponse("-1")
    comment_id = number_field(_value(form, "commentID"), 0)
    account_id = int(account["accountID"])
    user_id = await _get_user_id(db, str(account_id), str(account["userName"]))
    deleted = await db.execute(
        "DELETE FROM comments WHERE commentID=? AND userID=?",
        (comment_id, user_id),
    )
    if deleted.rowcount == 0:
        cursor = await db.execute(
            """SELECT users.extID FROM comments
               JOIN levels ON levels.levelID=comments.levelID
               JOIN users ON levels.userID=users.userID
               WHERE comments.commentID=?""",
            (comment_id,),
        )
        creator = await cursor.fetchone()
        if creator is not None and (
            str(creator["extID"]) == str(account_id)
            or await has_permission(db, account_id, "actionDeleteComment")
        ):
            await db.execute("DELETE FROM comments WHERE commentID=?", (comment_id,))
    await db.commit()
    return PlainTextResponse("1")


@router.post("/uploadGJAccComment.php")
@router.post("/uploadGJAccComment20.php")
@router.post("/incl/comments/uploadGJAccComment.php")
async def upload_account_comment(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await authenticated_account(
        db, form, get_client_ip(request)
    )
    if account is None:
        return PlainTextResponse("-1")
    account_id = int(account["accountID"])
    username = clean_field(_value(form, "userName"))
    comment = clean_field(_value(form, "comment"))
    if not comment:
        return PlainTextResponse("-1")
    if await execute_profile_command(db, account_id, _decode_command(comment)):
        await db.commit()
        return PlainTextResponse("-1")
    user_id = await _get_user_id(db, str(account_id), username)
    await db.execute(
        """INSERT INTO acccomments (userName, comment, userID, timestamp)
           VALUES (?, ?, ?, ?)""",
        (username, comment, user_id, int(time.time())),
    )
    await db.commit()
    return PlainTextResponse("1")


@router.post("/getGJAccountComments.php")
@router.post("/getGJAccountComments20.php")
@router.post("/incl/comments/getGJAccountComments.php")
async def get_account_comments(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    ext_id = clean_field(_value(form, "accountID"))
    if not ext_id:
        return PlainTextResponse("#0:0:0")
    user_id = await _get_user_id(db, ext_id)
    page = max(number_field(_value(form, "page"), 0), 0)
    offset = page * 10
    cursor = await db.execute(
        """SELECT comment, userID, likes, isSpam, commentID, timestamp
           FROM acccomments WHERE userID=? ORDER BY timestamp DESC LIMIT 10 OFFSET ?""",
        (user_id, offset),
    )
    comments = await cursor.fetchall()
    if not comments:
        return PlainTextResponse("#0:0:0")
    cursor = await db.execute("SELECT COUNT(*) FROM acccomments WHERE userID=?", (user_id,))
    total = int((await cursor.fetchone())[0])
    pieces = []
    for comment in comments:
        stamp = dt.datetime.fromtimestamp(int(comment["timestamp"]))
        date_text = (
            f"{stamp.day:02}/{stamp.month:02}/{stamp.year} "
            f"{stamp.hour}:{stamp.minute:02}"
        )
        pieces.append(
            f"2~{comment['comment']}~3~{comment['userID']}~4~{comment['likes']}"
            f"~5~0~7~{comment['isSpam']}~9~{date_text}~6~{comment['commentID']}"
        )
    return PlainTextResponse(
        f"{'|'.join(pieces)}#{total}:{offset}:10"
    )


@router.post("/deleteGJAccComment.php")
@router.post("/deleteGJAccComment20.php")
@router.post("/incl/comments/deleteGJAccComment.php")
async def delete_account_comment(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await authenticated_account(
        db, form, get_client_ip(request)
    )
    if account is None:
        return PlainTextResponse("-1")
    account_id = int(account["accountID"])
    comment_id = number_field(_value(form, "commentID"), 0)
    if await has_permission(db, account_id, "actionDeleteComment"):
        await db.execute("DELETE FROM acccomments WHERE commentID=?", (comment_id,))
    else:
        user_id = await _get_user_id(db, str(account_id), str(account["userName"]))
        await db.execute(
            "DELETE FROM acccomments WHERE commentID=? AND userID=?",
            (comment_id, user_id),
        )
    await db.commit()
    return PlainTextResponse("1")
