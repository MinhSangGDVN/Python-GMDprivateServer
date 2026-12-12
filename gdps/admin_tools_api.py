from __future__ import annotations

import asyncio
import html
import re
import time
from urllib.parse import parse_qs

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from .config import ROOT
from .dashboard_ui import dashboard_context, dashboard_page
from .geometry_dash import clean_field
from .permissions import has_permission
from .saves_api import _account, _valid_password
from .security import hash_gjp2, hash_password

router = APIRouter()


async def _form(request: Request) -> dict[str, list[str]]:
    return parse_qs(
        (await request.body()).decode("utf-8", errors="replace"),
        keep_blank_values=True,
    )


def _value(form: dict[str, list[str]], key: str) -> str:
    return form.get(key, [""])[0]


def _response_page(title: str, message: str, status_code: int = 200) -> HTMLResponse:
    return dashboard_page(
        title,
        f"<section class='panel notice'><p>{message}</p></section>"
        f"<p><a class='button' href='/tools/'>Back to tools</a></p>",
        status_code=status_code,
    )


async def change_password(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await _account(db, {"userName": [_value(form, "userName")]})
    old_password = _value(form, "oldpassword")
    new_password = _value(form, "newpassword")
    if account is None or not old_password or not new_password:
        return _response_page("Change password", "Username and both passwords are required.")
    if not _valid_password({"password": [old_password]}, account):
        return _response_page("Change password", "Invalid old password.")

    account_id = int(account["accountID"])
    save_path = ROOT / "data" / "accounts" / str(account_id)
    key_path = ROOT / "data" / "accounts" / "keys" / str(account_id)
    if save_path.is_file() and key_path.is_file():
        try:
            encrypted_key = await asyncio.to_thread(key_path.read_text, encoding="utf-8")
        except OSError:
            return _response_page("Change password", "Could not read save encryption metadata.")
        if encrypted_key:
            return _response_page(
                "Change password",
                "This account uses legacy encrypted save data; migrate that save before changing the password.",
            )

    await db.execute(
        "UPDATE accounts SET password=?, gjp2=? WHERE accountID=?",
        (hash_password(new_password), hash_gjp2(new_password), account_id),
    )
    await db.commit()
    return _response_page("Change password", "Password changed.")


async def change_username(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await _account(db, {"userName": [_value(form, "userName")]})
    new_name = clean_field(_value(form, "newusr"))
    if account is None or not new_name:
        return _response_page("Change username", "Username, new username and password are required.")
    if not _valid_password({"password": [_value(form, "password")]}, account):
        return _response_page("Change username", "Invalid password.")
    if len(new_name) > 20:
        return _response_page("Change username", "Username too long - 20 characters maximum.")
    cursor = await db.execute(
        "SELECT 1 FROM accounts WHERE userName=? COLLATE NOCASE AND accountID!=?",
        (new_name, int(account["accountID"])),
    )
    if await cursor.fetchone():
        return _response_page("Change username", "Account with this nickname already exists.")
    await db.execute(
        "UPDATE accounts SET userName=? WHERE accountID=?",
        (new_name, int(account["accountID"])),
    )
    await db.commit()
    return _response_page("Change username", "Username changed.")


async def _moderate_leaderboard(request: Request, banned: int):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await _account(db, {"userName": [_value(form, "userName")]})
    if account is None or not _valid_password({"password": [_value(form, "password")]}, account):
        return PlainTextResponse("Invalid password or nonexistent account.")
    account_id = int(account["accountID"])
    if not await has_permission(db, account_id, "toolLeaderboardsban"):
        return PlainTextResponse("You do not have permission to do this action.")
    user_text = _value(form, "userID")
    if not re.fullmatch(r"[0-9]{1,10}", user_text) or int(user_text) <= 0:
        return PlainTextResponse("Invalid userID")
    user_id = int(user_text)
    await db.execute("UPDATE users SET isBanned=? WHERE userID=?", (banned, user_id))
    await db.execute(
        """INSERT INTO modactions (type, value, value2, timestamp, account)
           VALUES (15, ?, ?, ?, ?)""",
        (str(user_id), str(banned), int(time.time()), account_id),
    )
    await db.commit()
    return PlainTextResponse("Banned successfully." if banned else "Unbanned successfully.")


async def ban_leaderboard_user(request: Request):
    return await _moderate_leaderboard(request, 1)


async def unban_leaderboard_user(request: Request):
    return await _moderate_leaderboard(request, 0)


async def create_map_pack(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await _account(db, {"userName": [_value(form, "userName")]})
    if account is None or not _valid_password({"password": [_value(form, "password")]}, account):
        return _response_page("Create map pack", "Invalid password or nonexistent account.")
    account_id = int(account["accountID"])
    if not await has_permission(db, account_id, "toolPackcreate"):
        return _response_page("Create map pack", "This account lacks permission to create packs.")

    name = _value(form, "packName").strip()
    levels_text = _value(form, "levels")
    color_text = re.sub(r"[^0-9A-Fa-f]", "", _value(form, "color"))
    try:
        stars = int(_value(form, "stars"))
        coins = int(_value(form, "coins"))
    except ValueError:
        return _response_page("Create map pack", "Invalid stars or coins value.")
    if not name or stars < 0 or stars > 10 or coins < 0 or coins > 2:
        return _response_page("Create map pack", "Invalid pack name, stars, or coins value.")
    if len(color_text) != 6:
        return _response_page("Create map pack", "Unknown color value.")
    if (
        not re.fullmatch(r"[0-9]+(?:,[0-9]+)*", levels_text)
        or len(levels_text) > 512
    ):
        return _response_page("Create map pack", "Level IDs must be a comma-separated list.")
    raw_ids = levels_text.split(",")
    if any(len(value) > 10 for value in raw_ids):
        return _response_page("Create map pack", "Invalid level IDs.")
    level_ids = [int(value) for value in raw_ids]
    if len(level_ids) > 100 or any(value <= 0 or value > 2_147_483_647 for value in level_ids):
        return _response_page("Create map pack", "Invalid level IDs.")
    placeholders = ",".join("?" for _ in level_ids)
    cursor = await db.execute(
        f"SELECT levelID, levelName FROM levels WHERE levelID IN ({placeholders})",
        level_ids,
    )
    found = {int(row["levelID"]): str(row["levelName"]) for row in await cursor.fetchall()}
    if len(found) != len(set(level_ids)):
        missing = next(value for value in level_ids if value not in found)
        return _response_page("Create map pack", f"Level #{missing} does not exist.")

    difficulty = {
        1: 0, 2: 1, 3: 2, 4: 3, 5: 3,
        6: 4, 7: 4, 8: 5, 9: 5, 10: 6,
    }.get(stars, 0)
    color = ",".join(str(int(color_text[index:index + 2], 16)) for index in (0, 2, 4))
    cursor = await db.execute(
        """INSERT INTO mappacks (name, levels, stars, coins, difficulty, rgbcolors)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (name, levels_text, stars, coins, difficulty, color),
    )
    await db.execute(
        """INSERT INTO modactions
           (type, value, timestamp, account, value2, value3, value4, value7)
           VALUES (11, ?, ?, ?, ?, ?, ?, ?)""",
        (name, int(time.time()), account_id, levels_text, stars, coins, color),
    )
    await db.commit()
    details = (
        f"Created map pack #{int(cursor.lastrowid)}: {html.escape(name)}; "
        f"levels {html.escape(', '.join(found[item] for item in level_ids))}; "
        f"{stars} stars, {coins} coins; RGB {html.escape(color)}."
    )
    return _response_page("Create map pack", details)


async def create_quest(request: Request):
    form = await _form(request)
    db: aiosqlite.Connection = request.state.db
    account = await _account(db, {"userName": [_value(form, "userName")]})
    if account is None or not _valid_password({"password": [_value(form, "password")]}, account):
        return _response_page("Create quest", "Invalid password or nonexistent account.")
    account_id = int(account["accountID"])
    if not await has_permission(db, account_id, "toolQuestsCreate"):
        return _response_page("Create quest", "This account lacks permission to create quests.")
    values = [_value(form, key) for key in ("type", "amount", "reward")]
    if any(not value.isascii() or not value.isdigit() for value in values):
        return _response_page("Create quest", "Type, amount, and reward must be integers.")
    quest_type, amount, reward = map(int, values)
    if quest_type not in (1, 2, 3) or amount < 0 or reward < 0:
        return _response_page("Create quest", "Type, amount, or reward is invalid.")
    name = clean_field(_value(form, "names"))
    if not name:
        return _response_page("Create quest", "Quest name is required.")
    if len(name) > 255:
        return _response_page("Create quest", "Quest name is too long.")
    cursor = await db.execute(
        "INSERT INTO quests (type, amount, reward, name) VALUES (?, ?, ?, ?)",
        (quest_type, amount, reward, name),
    )
    quest_id = int(cursor.lastrowid)
    await db.execute(
        """INSERT INTO modactions (type, value, timestamp, account, value2, value3, value4)
           VALUES (25, ?, ?, ?, ?, ?, ?)""",
        (str(quest_type), int(time.time()), account_id, str(amount), str(reward), name),
    )
    await db.commit()
    note = " It's recommended to add a few more quests." if quest_id < 3 else ""
    return _response_page("Create quest", f"Quest added successfully.{note}")


_FORMS = {
    "/tools/account/changePassword.php": (
        "Change password",
        (("Username", "userName", "text"), ("Old password", "oldpassword", "password"),
         ("New password", "newpassword", "password")),
    ),
    "/tools/account/changeUsername.php": (
        "Change username",
        (("Old username", "userName", "text"), ("New username", "newusr", "text"),
         ("Password", "password", "password")),
    ),
    "/tools/leaderboardsBan.php": (
        "Ban leaderboard user",
        (("Username", "userName", "text"), ("Password", "password", "password"),
         ("Target user ID", "userID", "number")),
    ),
    "/tools/leaderboardsUnban.php": (
        "Unban leaderboard user",
        (("Username", "userName", "text"), ("Password", "password", "password"),
         ("Target user ID", "userID", "number")),
    ),
    "/tools/packCreate.php": (
        "Create map pack",
        (("Username", "userName", "text"), ("Password", "password", "password"),
         ("Pack name", "packName", "text"), ("Level IDs", "levels", "text"),
         ("Stars", "stars", "number"), ("Coins", "coins", "number"),
         ("Color", "color", "color")),
    ),
    "/tools/addQuests.php": (
        "Create quest",
        (("Username", "userName", "text"), ("Password", "password", "password"),
         ("Type", "type", "number"), ("Amount", "amount", "number"),
         ("Reward", "reward", "number"), ("Quest name", "names", "text")),
    ),
}


async def _form_page(path: str) -> HTMLResponse:
    title, fields = _FORMS[path]
    inputs = "".join(
        f'<label for="field-{html.escape(name, quote=True)}">{html.escape(label)}'
        f'<input id="field-{html.escape(name, quote=True)}" name="{html.escape(name, quote=True)}" '
        f'type="{html.escape(kind, quote=True)}" required></label>'
        for label, name, kind in fields
    )
    return dashboard_page(
        title,
        f"<section class='panel'><form class='form-grid' method='post' "
        f"action='{html.escape(path, quote=True)}'>{inputs}"
        "<div class='form-actions'><button type='submit'>Submit</button>"
        "<a class='button' href='/tools/'>Cancel</a></div></form></section>",
    )


def _register_tool(path: str, handler):
    async def form_page():
        return await _form_page(path)

    router.add_api_route(path, handler, methods=["POST"])
    router.add_api_route(path, form_page, methods=["GET"], name=f"{path}-form")


@router.get("/tools/")
@router.get("/tools")
@router.get("/tools/index.php")
async def tools_index() -> HTMLResponse:
    context = dashboard_context()
    permitted = {
        "/tools/packCreate.php": context.get("can_create_packs", False),
        "/tools/addQuests.php": context.get("can_create_quests", False),
        "/tools/leaderboardsBan.php": context.get("can_ban_leaderboards", False),
        "/tools/leaderboardsUnban.php": context.get("can_ban_leaderboards", False),
    }
    cards = "".join(
        f"<a class='tool-card' href='{html.escape(path, quote=True)}'>"
        f"<strong>{html.escape(title)}</strong><span>{len(fields)} fields · Open tool</span></a>"
        for path, (title, fields) in _FORMS.items()
        if path not in permitted or permitted[path]
    )
    return dashboard_page(
        "Admin tools",
        (
            "<p>Account and authorized server management tools.</p>"
            f"<section class='tool-grid'>{cards}</section>"
            if cards
            else "<p>No tools are available to this account.</p>"
        ),
    )


_register_tool("/tools/account/changePassword.php", change_password)
_register_tool("/tools/account/changeUsername.php", change_username)
_register_tool("/tools/leaderboardsBan.php", ban_leaderboard_user)
_register_tool("/tools/leaderboardsUnban.php", unban_leaderboard_user)
_register_tool("/tools/packCreate.php", create_map_pack)
_register_tool("/tools/addQuests.php", create_quest)
