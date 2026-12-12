from __future__ import annotations

import html
import secrets
import time
import datetime as dt
from urllib.parse import parse_qs, urlencode

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from .config import settings
from .dashboard_ui import dashboard_context, dashboard_page, visible_dashboard_link
from .localization import localized
from .permissions import has_permission

router = APIRouter()

GAUNTLET_NAMES = (
    "Unknown", "Fire", "Ice", "Poison", "Shadow", "Lava", "Bonus", "Chaos",
    "Demon", "Time", "Crystal", "Magic", "Spike", "Monster", "Doom", "Death",
    "Forest", "Rune", "Force", "Spooky", "Dragon", "Water", "Haunted", "Acid",
    "Witch", "Power", "Potion", "Snake", "Toxic", "Halloween", "Treasure",
    "Ghost", "Spider", "Gem", "Inferno", "Portal", "Strange", "Fantasy",
    "Christmas", "Surprise", "Mystery", "Cursed", "Cyborg", "Castle", "Grave",
    "Temple", "World", "Galaxy", "Universe", "Discord", "Split",
)


async def _form(request: Request) -> dict[str, list[str]]:
    return parse_qs(
        (await request.body()).decode("utf-8", errors="replace"),
        keep_blank_values=True,
    )


def _value(form: dict[str, list[str]], name: str) -> str:
    return form.get(name, [""])[0]


def _label(key: str) -> str:
    return html.escape(localized(key))


def _page(title: str, body: str) -> HTMLResponse:
    title_key = {
        "Dashboard": "homeNavbar",
        "GDPS Dashboard": "homeNavbar",
        "Map Packs": "packTable",
        "Gauntlets": "gauntletTable",
        "Revert level likes": "modTools",
        "Log out": "logout",
        "Daily Level History": "dailyTable",
        "Moderator Action Log": "modActions",
        "Moderator Statistics": "modActions",
        "My Unlisted Levels": "unlistedLevels",
    }.get(title)
    if title_key:
        title = localized(title_key)
    return dashboard_page(
        title,
        body,
        navigation=(
            (localized("homeNavbar"), "/dashboard/"),
            (localized("levels"), "/dashboard/levels.php"),
            ("Downloads", "/dashboard/downloads"),
            (localized("accounts"), "/dashboard/accounts.php"),
            ("Register", "/dashboard/account/register.php"),
            (localized("dailyTable"), "/dashboard/stats/dailyTable.php"),
            (localized("packTable"), "/dashboard/stats/packTable.php"),
            (localized("gauntletTable"), "/dashboard/stats/gauntletTable.php"),
            ("Gauntlets manager", "/dashboard/gauntlets/manage"),
            (localized("modTools"), "/control/moderation"),
            (localized("accountManagement"), "/control/"),
            (localized("logout"), "/control/logout"),
        ),
    )


async def _panel_account(request: Request) -> tuple[int | None, bool]:
    account_id = request.session.get("account_id")
    if not isinstance(account_id, int):
        return None, False
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        "SELECT isActive FROM accounts WHERE accountID=?", (account_id,)
    )
    account = await cursor.fetchone()
    if account is None or not account["isActive"]:
        request.session.clear()
        return None, False
    role = await db.execute(
        """SELECT 1 FROM admin_role_assignments a JOIN admin_roles r
           ON r.role_id=a.role_id
           WHERE a.account_id=? AND r.role_name='moderator' LIMIT 1""",
        (account_id,),
    )
    is_owner = account_id == settings.owner_account_id and account_id > 0
    return account_id, is_owner or await role.fetchone() is not None


async def _valid_csrf(request: Request, form: dict[str, list[str]]) -> bool:
    expected = request.session.get("csrf_token")
    supplied = _value(form, "csrf_token")
    return isinstance(expected, str) and secrets.compare_digest(expected, supplied)


def _date(timestamp: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(timestamp))


def _page_number(page: int) -> tuple[int, int]:
    page = min(max(page, 1), 1_000_000)
    return page, (page - 1) * 10


def _directory_pagination(path: str, query: str, page: int, pages: int) -> str:
    links = []
    if page > 1:
        href = html.escape(f"{path}?{urlencode({'page': page - 1, 'q': query})}", quote=True)
        links.append(f"<a class='button' href='{href}'>Previous</a>")
    links.append(f"<span>Page {page} of {pages}</span>")
    if page < pages:
        href = html.escape(f"{path}?{urlencode({'page': page + 1, 'q': query})}", quote=True)
        links.append(f"<a class='button' href='{href}'>Next</a>")
    return f"<nav class='pagination' aria-label='Directory pages'>{''.join(links)}</nav>"


def _search_pattern(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@router.get("/dashboard/accounts.php", response_class=HTMLResponse)
@router.get("/dashboard/accounts", response_class=HTMLResponse)
async def dashboard_accounts(request: Request, q: str = "", page: int = 1):
    db: aiosqlite.Connection = request.state.db
    query = q.strip()[:100]
    where = ""
    parameters: tuple[object, ...] = ()
    if query:
        where = "WHERE a.userName LIKE ? ESCAPE '\\' OR CAST(a.accountID AS TEXT)=?"
        parameters = (_search_pattern(query), query)
    cursor = await db.execute(f"SELECT COUNT(*) FROM accounts a {where}", parameters)
    total = int((await cursor.fetchone())[0])
    page_size = 25
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(max(page, 1), pages)
    cursor = await db.execute(
        f"""SELECT a.accountID, a.userName, a.isActive, a.registerDate
            FROM accounts a {where}
            ORDER BY a.accountID DESC LIMIT ? OFFSET ?""",
        (*parameters, page_size, (page - 1) * page_size),
    )
    accounts = await cursor.fetchall()
    rows = "".join(
        "<tr>"
        f"<td>{int(account['accountID'])}</td>"
        f"<td>{html.escape(str(account['userName']))}</td>"
        f"<td><span class='status-pill {'active' if account['isActive'] else 'inactive'}'>"
        f"{'Active' if account['isActive'] else 'Inactive'}</span></td>"
        f"<td>{_date(int(account['registerDate'] or 0))}</td></tr>"
        for account in accounts
    )
    return _page(
        "Accounts",
        f"""<section class="panel">
        <form class="form-grid" method="get" action="/dashboard/accounts.php">
        <label for="account-search">Search by username or account ID
        <input id="account-search" name="q" value="{html.escape(query, quote=True)}"
        maxlength="100" placeholder="Username or ID"></label>
        <div class="form-actions"><button type="submit">Search</button>
        <a class="button" href="/dashboard/account/register.php">Register account</a></div>
        </form><p>{total:,} accounts</p>
        <table><thead><tr><th>Account ID</th><th>Username</th><th>Status</th>
        <th>Registered</th></tr></thead>
        <tbody>{rows or '<tr><td colspan="4">No accounts found.</td></tr>'}</tbody></table>
        {_directory_pagination('/dashboard/accounts.php', query, page, pages)}
        </section>""",
    )


@router.get("/dashboard/levels.php", response_class=HTMLResponse)
@router.get("/dashboard/levels", response_class=HTMLResponse)
async def dashboard_levels(request: Request, q: str = "", page: int = 1):
    db: aiosqlite.Connection = request.state.db
    query = q.strip()[:100]
    where = "WHERE l.unlisted=0 AND l.unlisted2=0 AND l.isDeleted=0"
    parameters: tuple[object, ...] = ()
    if query:
        where += " AND (l.levelName LIKE ? ESCAPE '\\' OR "
        where += "u.userName LIKE ? ESCAPE '\\' OR CAST(l.levelID AS TEXT)=?)"
        pattern = _search_pattern(query)
        parameters = (pattern, pattern, query)
    cursor = await db.execute(
        f"""SELECT COUNT(*) FROM levels l
            LEFT JOIN users u ON u.userID=l.userID {where}""",
        parameters,
    )
    total = int((await cursor.fetchone())[0])
    page_size = 25
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(max(page, 1), pages)
    cursor = await db.execute(
        f"""SELECT l.levelID, l.levelName, l.starStars, l.coins, l.uploadDate,
                   u.userName AS creator
            FROM levels l LEFT JOIN users u ON u.userID=l.userID {where}
            ORDER BY l.levelID DESC LIMIT ? OFFSET ?""",
        (*parameters, page_size, (page - 1) * page_size),
    )
    levels = await cursor.fetchall()
    rows = "".join(
        "<tr>"
        f"<td>{int(level['levelID'])}</td>"
        f"<td>{html.escape(str(level['levelName']))}</td>"
        f"<td>{html.escape(str(level['creator'] or 'Unknown'))}</td>"
        f"<td>{int(level['starStars'])}</td><td>{int(level['coins'])}</td>"
        f"<td>{_date(int(level['uploadDate'] or 0))}</td></tr>"
        for level in levels
    )
    return _page(
        "Levels",
        f"""<section class="panel">
        <form class="form-grid" method="get" action="/dashboard/levels.php">
        <label for="level-search">Search by level name, creator, or ID
        <input id="level-search" name="q" value="{html.escape(query, quote=True)}"
        maxlength="100" placeholder="Level, creator, or ID"></label>
        <div class="form-actions"><button type="submit">Search</button></div>
        </form><p>{total:,} public levels</p>
        <table><thead><tr><th>Level ID</th><th>Name</th><th>Creator</th>
        <th>Stars</th><th>Coins</th><th>Uploaded</th></tr></thead>
        <tbody>{rows or '<tr><td colspan="6">No public levels found.</td></tr>'}</tbody></table>
        {_directory_pagination('/dashboard/levels.php', query, page, pages)}
        </section>""",
    )


async def _level_rows(db: aiosqlite.Connection, level_ids: list[int]):
    valid_ids = list(dict.fromkeys(level_id for level_id in level_ids if level_id > 0))
    if not valid_ids:
        return {}
    placeholders = ",".join("?" for _ in valid_ids)
    cursor = await db.execute(
        f"""SELECT l.levelID, l.levelName, l.starStars, l.coins, l.userID,
                   u.userName AS creator
            FROM levels l LEFT JOIN users u ON u.userID=l.userID
            WHERE l.levelID IN ({placeholders})""",
        valid_ids,
    )
    return {int(row["levelID"]): row for row in await cursor.fetchall()}


def _embedded_levels(level_ids: list[int], levels: dict[int, aiosqlite.Row]) -> str:
    rows = []
    for level_id in level_ids:
        level = levels.get(level_id)
        if level is None:
            rows.append(
                f"<tr><td>{level_id}</td><td>{_label('deletedLevel')}</td>"
                "<td>Unknown</td><td>-1</td><td>-1</td></tr>"
            )
        else:
            rows.append(
                f"<tr><td>{level_id}</td>"
                f"<td>{html.escape(str(level['levelName']))}</td>"
                f"<td>{html.escape(str(level['creator'] or 'Unknown'))}</td>"
                f"<td>{int(level['starStars'])}</td><td>{int(level['coins'])}</td></tr>"
            )
    return (
        f"<details><summary>{_label('levels')}</summary><table><thead><tr>"
        f"<th>{_label('ID')}</th><th>{_label('name')}</th>"
        f"<th>{_label('author')}</th><th>{_label('stars')}</th><th>{_label('coins')}</th>"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></details>"
    )


@router.get("/dashboard/stats/packTable.php", response_class=HTMLResponse)
@router.get("/tools/stats/packTable.php", response_class=HTMLResponse)
async def dashboard_map_packs(request: Request, page: int = 1):
    page, offset = _page_number(page)
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        "SELECT ID, name, levels, stars, coins FROM mappacks ORDER BY ID LIMIT 10 OFFSET ?",
        (offset,),
    )
    packs = await cursor.fetchall()
    level_ids = [
        int(item)
        for pack in packs
        for item in str(pack["levels"]).split(",")
        if item.isascii() and item.isdigit()
    ]
    levels = await _level_rows(db, level_ids)
    rows = []
    for index, pack in enumerate(packs, offset + 1):
        ids = [
            int(item)
            for item in str(pack["levels"]).split(",")
            if item.isascii() and item.isdigit()
        ]
        rows.append(
            f"<tr><td>{index}</td><td>{html.escape(str(pack['name']))}</td>"
            f"<td>{int(pack['stars'])}</td><td>{int(pack['coins'])}</td>"
            f"<td>{_embedded_levels(ids, levels)}</td></tr>"
        )
    cursor = await db.execute("SELECT COUNT(*) FROM mappacks")
    total = int((await cursor.fetchone())[0])
    return _page(
        "Map Packs",
        f"""<table><thead><tr><th>#</th><th>{_label('name')}</th><th>{_label('stars')}</th>
        <th>{_label('coins')}</th><th>{_label('levels')}</th></tr></thead>
        <tbody>{''.join(rows) or '<tr><td colspan="5">No map packs.</td></tr>'}</tbody></table>
        <p>{html.escape(localized('pageInfo', page, max(1, (total + 9) // 10)))}</p>""",
    )


@router.get("/dashboard/stats/gauntletTable.php", response_class=HTMLResponse)
async def dashboard_gauntlets(request: Request, page: int = 1):
    page, offset = _page_number(page)
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        "SELECT * FROM gauntlets ORDER BY ID LIMIT 10 OFFSET ?", (offset,)
    )
    gauntlets = await cursor.fetchall()
    level_ids = [
        int(gauntlet[f"level{slot}"])
        for gauntlet in gauntlets
        for slot in range(1, 6)
    ]
    levels = await _level_rows(db, level_ids)
    rows = []
    for index, gauntlet in enumerate(gauntlets, offset + 1):
        gauntlet_id = int(gauntlet["ID"])
        name = (
            GAUNTLET_NAMES[gauntlet_id]
            if 0 <= gauntlet_id < len(GAUNTLET_NAMES)
            else "Unknown"
        )
        ids = [int(gauntlet[f"level{slot}"]) for slot in range(1, 6)]
        rows.append(
            f"<tr><td>{index}</td><td>{html.escape(name)}</td>"
            f"<td>{_embedded_levels(ids, levels)}</td></tr>"
        )
    cursor = await db.execute("SELECT COUNT(*) FROM gauntlets")
    total = int((await cursor.fetchone())[0])
    return _page(
        "Gauntlets",
        f"""<table><thead><tr><th>#</th><th>{_label('name')}</th><th>{_label('levels')}</th></tr></thead>
        <tbody>{''.join(rows) or '<tr><td colspan="3">No gauntlets.</td></tr>'}</tbody></table>
        <p>{html.escape(localized('pageInfo', page, max(1, (total + 9) // 10)))}</p>""",
    )


@router.get("/dashboard/downloads", response_class=HTMLResponse)
async def dashboard_downloads():
    rows = []
    missing = []
    for platform, url, env_name in settings.download_links:
        if url:
            target = (
                f"<a class='button' href='{html.escape(url, quote=True)}'>Download</a>"
            )
        else:
            target = "<span class='download-status'>Not configured</span>"
            missing.append(env_name)
        rows.append(
            f"<li class='download-row'><strong>{html.escape(platform)}</strong>{target}</li>"
        )

    notice = ""
    if missing and dashboard_context().get("is_admin", False):
        variables = ", ".join(html.escape(name) for name in missing)
        notice = (
            "<section class='panel notice'><p>Some downloads are not configured. "
            "As a GDPS admin, add the missing links to the server's <code>.env</code> "
            f"file: <code>{variables}</code>, then restart the server.</p></section>"
        )
    return _page(
        "Downloads",
        "<p>Official client and mod-loader downloads for this GDPS.</p>"
        f"<section class='panel'><ul class='download-list'>{''.join(rows)}</ul></section>"
        f"{notice}",
    )


async def _gauntlet_manager_access(request: Request) -> tuple[int | None, bool]:
    account_id = request.session.get("account_id")
    if not isinstance(account_id, int):
        return None, False
    cursor = await request.state.db.execute(
        "SELECT isActive FROM accounts WHERE accountID=?", (account_id,)
    )
    account = await cursor.fetchone()
    if account is None or not account["isActive"]:
        request.session.clear()
        return None, False
    allowed = account_id > 0 and (
        account_id == settings.owner_account_id
        or await has_permission(request.state.db, account_id, "toolGauntletManage")
    )
    return account_id, allowed


def _gauntlet_csrf(request: Request) -> str:
    token = request.session.get("csrf_token")
    if not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        request.session["csrf_token"] = token
    return token


@router.get("/dashboard/gauntlets/manage", response_class=HTMLResponse)
async def gauntlet_manager(request: Request):
    account_id, allowed = await _gauntlet_manager_access(request)
    if account_id is None:
        return RedirectResponse("/dashboard/login/login.php", status_code=303)
    if not allowed:
        return _page("Access denied", "<p>Gauntlet management requires admin access.</p>")

    cursor = await request.state.db.execute(
        "SELECT ID, level1, level2, level3, level4, level5 FROM gauntlets ORDER BY ID"
    )
    gauntlets = await cursor.fetchall()
    csrf = html.escape(_gauntlet_csrf(request), quote=True)
    listings = []
    for gauntlet in gauntlets:
        gauntlet_id = int(gauntlet["ID"])
        name = GAUNTLET_NAMES[gauntlet_id] if gauntlet_id < len(GAUNTLET_NAMES) else "Unknown"
        fields = "".join(
            f"<label for='gauntlet-{gauntlet_id}-level-{slot}'>Level {slot}"
            f"<input id='gauntlet-{gauntlet_id}-level-{slot}' name='level{slot}' "
            f"type='number' min='0' max='2147483647' value='{int(gauntlet[f'level{slot}'])}' required></label>"
            for slot in range(1, 6)
        )
        listings.append(
            f"<form class='panel' method='post' action='/dashboard/gauntlets/manage'>"
            f"<input type='hidden' name='csrf_token' value='{csrf}'>"
            f"<input type='hidden' name='gauntlet_id' value='{gauntlet_id}'>"
            f"<h2>{html.escape(name)} <span class='activity-label'>#{gauntlet_id}</span></h2>"
            f"<div class='form-grid'>{fields}</div><div class='form-actions'>"
            "<button name='operation' value='save'>Save changes</button>"
            "<button name='operation' value='delete' formnovalidate>Delete</button>"
            "</div></form>"
        )

    choices = "".join(
        f"<option value='{gauntlet_id}'>{html.escape(GAUNTLET_NAMES[gauntlet_id])} · {gauntlet_id}</option>"
        for gauntlet_id in range(1, len(GAUNTLET_NAMES))
    )
    new_fields = "".join(
        f"<label for='new-level-{slot}'>Level {slot}"
        f"<input id='new-level-{slot}' name='level{slot}' type='number' min='0' "
        "max='2147483647' value='0' required></label>"
        for slot in range(1, 6)
    )
    create_form = (
        "<section class='panel'><h2>Add or replace a gauntlet</h2>"
        "<form method='post' action='/dashboard/gauntlets/manage'>"
        f"<input type='hidden' name='csrf_token' value='{csrf}'>"
        "<input type='hidden' name='operation' value='save'>"
        f"<div class='form-grid'><label for='new-gauntlet-id'>Gauntlet"
        f"<select id='new-gauntlet-id' name='gauntlet_id' required>{choices}</select></label>"
        f"{new_fields}</div><button type='submit'>Save gauntlet</button></form></section>"
    )
    return _page(
        "Gauntlets manager",
        "<p>Manage the five level slots for each game gauntlet.</p>"
        f"{create_form}{''.join(listings) or '<p>No gauntlets configured.</p>'}",
    )


@router.post("/dashboard/gauntlets/manage", response_class=HTMLResponse)
async def update_gauntlet(request: Request):
    account_id, allowed = await _gauntlet_manager_access(request)
    if account_id is None:
        return RedirectResponse("/dashboard/login/login.php", status_code=303)
    if not allowed:
        return _page("Access denied", "<p>Gauntlet management requires admin access.</p>")

    form = await _form(request)
    if not await _valid_csrf(request, form):
        return _page("Request rejected", "<p>Invalid session token.</p>")
    raw_id = _value(form, "gauntlet_id")
    if not raw_id.isascii() or not raw_id.isdigit() or len(raw_id) > 2:
        return _page("Request rejected", "<p>Choose a gauntlet from the available list.</p>")
    gauntlet_id = int(raw_id)
    if not 1 <= gauntlet_id < len(GAUNTLET_NAMES):
        return _page("Request rejected", "<p>Gauntlet ID is out of range.</p>")
    operation = _value(form, "operation")
    db: aiosqlite.Connection = request.state.db
    if operation == "delete":
        await db.execute("DELETE FROM gauntlets WHERE ID=?", (gauntlet_id,))
        message = f"delete_gauntlet:{gauntlet_id}"
    elif operation == "save":
        values = [_value(form, f"level{slot}") for slot in range(1, 6)]
        if any(not value.isascii() or not value.isdigit() or len(value) > 10 for value in values):
            return _page("Request rejected", "<p>Level IDs must be positive integers or zero.</p>")
        level_ids = [int(value) for value in values]
        if any(value > 2_147_483_647 for value in level_ids) or not any(level_ids):
            return _page("Request rejected", "<p>Enter at least one valid level ID.</p>")
        used_ids = sorted(set(level_id for level_id in level_ids if level_id))
        placeholders = ",".join("?" for _ in used_ids)
        cursor = await db.execute(
            f"SELECT levelID FROM levels WHERE levelID IN ({placeholders})", used_ids
        )
        found_ids = {int(row["levelID"]) for row in await cursor.fetchall()}
        missing_ids = [level_id for level_id in used_ids if level_id not in found_ids]
        if missing_ids:
            return _page(
                "Request rejected",
                f"<p>Level ID(s) not found: {html.escape(', '.join(map(str, missing_ids)))}</p>",
            )
        await db.execute(
            """INSERT INTO gauntlets (ID, level1, level2, level3, level4, level5)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(ID) DO UPDATE SET level1=excluded.level1,
                 level2=excluded.level2, level3=excluded.level3,
                 level4=excluded.level4, level5=excluded.level5""",
            (gauntlet_id, *level_ids),
        )
        message = f"save_gauntlet:{gauntlet_id}"
    else:
        return _page("Request rejected", "<p>Unknown gauntlet operation.</p>")
    await db.execute(
        "INSERT INTO panel_audit (account_id, action, created_at) VALUES (?, ?, ?)",
        (account_id, message, int(time.time())),
    )
    await db.commit()
    return RedirectResponse("/dashboard/gauntlets/manage", status_code=303)


@router.get("/tools/stats/reportList.php", response_class=HTMLResponse)
async def level_report_statistics(request: Request):
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        """SELECT r.levelID, l.levelName, COUNT(*) AS reports_count
           FROM reports r LEFT JOIN levels l ON l.levelID=r.levelID
           GROUP BY r.levelID, l.levelName
           ORDER BY reports_count DESC, r.levelID"""
    )
    rows = await cursor.fetchall()
    listing = "".join(
        f"<tr><td>{int(row['levelID'])}</td>"
        f"<td>{html.escape(str(row['levelName'] or 'Deleted level'))}</td>"
        f"<td>{int(row['reports_count'])}</td></tr>"
        for row in rows
    )
    return _page(
        "Reported Levels",
        f"""<table><thead><tr><th>Level ID</th><th>Name</th>
        <th>Reports</th></tr></thead>
        <tbody>{listing or '<tr><td colspan="3">No reports.</td></tr>'}</tbody></table>""",
    )


@router.get("/tools/stats/suggestList.php", response_class=HTMLResponse)
async def level_rating_suggestions(request: Request):
    account_id = request.session.get("account_id")
    if not isinstance(account_id, int):
        return RedirectResponse("/control/login", status_code=303)
    db: aiosqlite.Connection = request.state.db
    active = await db.execute(
        "SELECT isActive FROM accounts WHERE accountID=?", (account_id,)
    )
    account = await active.fetchone()
    if account is None or not account["isActive"]:
        request.session.clear()
        return RedirectResponse("/control/login", status_code=303)
    if not await has_permission(db, account_id, "toolSuggestlist"):
        return _page(
            "Access denied",
            "<p>Missing rating-suggestion review permission.</p>",
        )
    cursor = await db.execute(
        """SELECT s.suggestBy, s.suggestLevelId, s.suggestDifficulty,
                  s.suggestStars, s.suggestFeatured, s.suggestAuto,
                  s.suggestDemon, s.timestamp, a.userName AS suggester
           FROM suggest s LEFT JOIN accounts a ON a.accountID=s.suggestBy
           ORDER BY s.timestamp DESC"""
    )
    rows = await cursor.fetchall()
    difficulty_names = {
        -1: "N/A", 0: "Auto", 1: "Easy", 2: "Normal", 3: "Hard",
        4: "Harder", 5: "Demon", 6: "Easy Demon", 7: "Medium Demon",
        8: "Hard Demon", 9: "Insane Demon", 10: "Extreme Demon",
    }
    listing = []
    for row in rows:
        difficulty_id = int(row["suggestDifficulty"])
        if int(row["suggestAuto"] or 0):
            difficulty = "Auto"
        elif int(row["suggestDemon"] or 0) and difficulty_id <= 5:
            difficulty = "Demon"
        else:
            difficulty = difficulty_names.get(difficulty_id, "Unknown")
        listing.append(
            "<tr>"
            f"<td>{_date(int(row['timestamp']))}</td>"
            f"<td>{html.escape(str(row['suggester'] or 'Unknown'))} "
            f"({int(row['suggestBy'])})</td>"
            f"<td>{int(row['suggestLevelId'])}</td>"
            f"<td>{difficulty}</td><td>{int(row['suggestStars'])}</td>"
            f"<td>{int(row['suggestFeatured'])}</td></tr>"
        )
    return _page(
        "Level Rating Suggestions",
        f"""<table><thead><tr><th>Time</th><th>Suggested by</th>
        <th>Level ID</th><th>Difficulty</th><th>Stars</th><th>Featured</th></tr></thead>
        <tbody>{''.join(listing) or '<tr><td colspan="6">No suggestions.</td></tr>'}</tbody></table>""",
    )


@router.get("/dashboard/account/unlisted.php", response_class=HTMLResponse)
@router.get("/tools/stats/unlisted.php", response_class=HTMLResponse)
async def dashboard_unlisted_levels(request: Request, page: int = 1):
    account_id = request.session.get("account_id")
    if not isinstance(account_id, int):
        return RedirectResponse("/control/login", status_code=303)
    db: aiosqlite.Connection = request.state.db
    active = await db.execute(
        "SELECT isActive FROM accounts WHERE accountID=?", (account_id,)
    )
    account = await active.fetchone()
    if account is None or not account["isActive"]:
        request.session.clear()
        return RedirectResponse("/control/login", status_code=303)

    page, offset = _page_number(page)
    cursor = await db.execute(
        """SELECT levelID, levelName, starStars, coins FROM levels
           WHERE extID=? AND unlisted=1 AND isDeleted=0
           ORDER BY levelID DESC LIMIT 10 OFFSET ?""",
        (str(account_id), offset),
    )
    rows = await cursor.fetchall()
    cursor = await db.execute(
        """SELECT COUNT(*) FROM levels
           WHERE extID=? AND unlisted=1 AND isDeleted=0""",
        (str(account_id),),
    )
    total = int((await cursor.fetchone())[0])
    listing = "".join(
        f"<tr><td>{int(row['levelID'])}</td>"
        f"<td>{html.escape(str(row['levelName']))}</td>"
        f"<td>{int(row['starStars'])}</td><td>{int(row['coins'])}</td></tr>"
        for row in rows
    )
    return _page(
        "My Unlisted Levels",
        f"""<table><thead><tr><th>ID</th><th>Name</th><th>Stars</th>
        <th>Coins</th></tr></thead>
        <tbody>{listing or '<tr><td colspan="4">No unlisted levels.</td></tr>'}</tbody></table>
        <p>Page {page} of {max(1, (total + 9) // 10)}</p>""",
    )


@router.get("/dashboard/", response_class=HTMLResponse)
@router.get("/dashboard", response_class=HTMLResponse)
@router.get("/dashboard/index.php", response_class=HTMLResponse)
async def legacy_dashboard_home(request: Request):
    db: aiosqlite.Connection = request.state.db
    now = int(time.time())
    daily_counts: list[tuple[str, int]] = []
    for days_ago in range(7, -1, -1):
        start = now - (days_ago + 1) * 86400
        end = now - days_ago * 86400
        cursor = await db.execute(
            "SELECT COUNT(*) FROM levels WHERE uploadDate>? AND uploadDate<=?",
            (start, end),
        )
        label = "Last 24 hours" if days_ago == 0 else f"{days_ago} days ago"
        daily_counts.append((label, int((await cursor.fetchone())[0])))

    today = dt.date.today()
    monthly_counts: list[tuple[str, int]] = []
    for month_delta in range(11, -1, -1):
        month_index = today.month - 1 - month_delta
        year = today.year + month_index // 12
        month = month_index % 12 + 1
        start = int(dt.datetime(year, month, 1).timestamp())
        if month == 12:
            next_start = int(dt.datetime(year + 1, 1, 1).timestamp())
        else:
            next_start = int(dt.datetime(year, month + 1, 1).timestamp())
        cursor = await db.execute(
            "SELECT COUNT(*) FROM levels WHERE uploadDate>=? AND uploadDate<?",
            (start, next_start),
        )
        monthly_counts.append(
            (dt.date(year, month, 1).strftime("%B %Y"), int((await cursor.fetchone())[0]))
        )

    metrics = []
    for label, table, condition in (
        ("Levels", "levels", "WHERE isDeleted=0"),
        ("Players", "users", ""),
        ("Accounts", "accounts", ""),
    ):
        cursor = await db.execute(f"SELECT COUNT(*) FROM {table} {condition}")
        metrics.append((label, int((await cursor.fetchone())[0])))
    metrics.append(("Uploads · 7 days", sum(count for _, count in daily_counts[1:])))
    metric_cards = "".join(
        f"<article class='metric-card'><span class='metric-label'>{html.escape(label)}</span>"
        f"<strong class='metric-value'>{value:,}</strong></article>"
        for label, value in metrics
    )

    def activity_bars(values: list[tuple[str, int]]) -> str:
        maximum = max((count for _, count in values), default=0)
        return "".join(
            "<div class='activity-item'>"
            f"<span class='activity-label'>{html.escape(label)}</span>"
            f"<div class='activity-track' role='meter' aria-label='{html.escape(label, quote=True)}' "
            f"aria-valuemin='0' aria-valuemax='{maximum}' aria-valuenow='{count}'>"
            f"<span style='width:{int(count * 100 / maximum) if maximum else 0}%'></span></div>"
            f"<strong class='activity-count'>{count:,}</strong></div>"
            for label, count in values
        )

    quick_links = (
        ("Levels", "/dashboard/levels.php", "Browse and search public levels."),
        ("Downloads", "/dashboard/downloads", "Get clients and mod loaders for this GDPS."),
        ("Accounts", "/dashboard/accounts.php", "Find registered accounts by username or ID."),
        ("Register account", "/dashboard/account/register.php", "Create a new Geometry Dash account."),
        ("Log in", "/dashboard/login/login.php", "Sign in to your GDPS account."),
        ("Daily level history", "/dashboard/stats/dailyTable.php", "Browse scheduled daily and weekly levels."),
        ("Map packs", "/dashboard/stats/packTable.php", "Explore packs and their included levels."),
        ("Gauntlets", "/dashboard/stats/gauntletTable.php", "See the levels in each gauntlet."),
        ("Gauntlets manager", "/dashboard/gauntlets/manage", "Create, update, and remove gauntlets."),
        ("Statistics", "/tools/stats/stats.php", "Review ratings, songs, and server activity."),
        ("Moderation", "/control/moderation", "Open authorized moderation tools and logs."),
        ("Admin tools", "/tools/", "Manage accounts, packs, quests, and leaderboards."),
    )
    quick_link_cards = "".join(
        f"<a class='quick-link' href='{path}'><strong>{html.escape(label)}</strong>"
        f"<span>{html.escape(description)}</span></a>"
        for label, path, description in quick_links
        if visible_dashboard_link(path)
    )
    return _page(
        "GDPS Dashboard",
        f"""<p>Live activity and shortcuts for your server.</p>
        <section class="metric-grid" aria-label="Server overview">{metric_cards}</section>
        <section class="panel"><h2>Recent uploads</h2>
        <div class="activity-list">{activity_bars(daily_counts)}</div></section>
        <section class="panel"><h2>Monthly uploads</h2>
        <div class="activity-list">{activity_bars(monthly_counts)}</div></section>
        <section class="panel"><h2>Quick access</h2>
        <div class="quick-links">{quick_link_cards}</div></section>""",
    )


@router.get("/dashboard/stats/dailyTable.php", response_class=HTMLResponse)
@router.get("/tools/stats/dailyTable.php", response_class=HTMLResponse)
async def dashboard_daily_history(request: Request, page: int = 1):
    page = max(page, 1)
    offset = (page - 1) * 25
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        """SELECT d.levelID, d.timestamp, l.levelName, l.userID, l.starStars, l.coins,
                  u.userName AS creator
           FROM dailyfeatures d LEFT JOIN levels l ON l.levelID=d.levelID
           LEFT JOIN users u ON u.userID=l.userID
           WHERE d.timestamp < ? ORDER BY d.feaID DESC LIMIT 25 OFFSET ?""",
        (int(time.time()), offset),
    )
    rows = await cursor.fetchall()
    cursor = await db.execute(
        "SELECT COUNT(*) FROM dailyfeatures WHERE timestamp<?",
        (int(time.time()),),
    )
    total = int((await cursor.fetchone())[0])
    table = "".join(
        "<tr>"
        f"<td>{int(row['levelID'])}</td>"
        f"<td>{html.escape(str(row['levelName'] or 'Deleted level'))}</td>"
        f"<td>{html.escape(str(row['creator'] or 'Unknown'))}</td>"
        f"<td>{int(row['starStars'] or -1)}</td>"
        f"<td>{int(row['coins'] or -1)}</td>"
        f"<td>{_date(int(row['timestamp']))}</td></tr>"
        for row in rows
    )
    return _page(
        "Daily Level History",
        f"""<table><thead><tr><th>Level ID</th><th>Name</th><th>Creator</th>
        <th>Stars</th><th>Coins</th><th>Scheduled time</th></tr></thead>
        <tbody>{table or '<tr><td colspan="6">No daily levels.</td></tr>'}</tbody></table>
        <p>Page {page} of {max(1, (total + 24) // 25)}</p>""",
    )


@router.get("/dashboard/stats/modActionsList.php", response_class=HTMLResponse)
@router.get("/tools/stats/modActionsList.php", response_class=HTMLResponse)
async def dashboard_moderation_history(request: Request, page: int = 1):
    page = max(page, 1)
    offset = (page - 1) * 25
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        """SELECT m.ID, m.type, m.value, m.value2, m.value3, m.timestamp,
                  a.userName AS moderator
           FROM modactions m LEFT JOIN accounts a ON a.accountID=m.account
           ORDER BY m.ID DESC LIMIT 25 OFFSET ?""",
        (offset,),
    )
    rows = await cursor.fetchall()
    cursor = await db.execute("SELECT COUNT(*) FROM modactions")
    total = int((await cursor.fetchone())[0])
    table = "".join(
        "<tr>"
        f"<td>{int(row['ID'])}</td>"
        f"<td>{html.escape(str(row['moderator'] or 'Unknown'))}</td>"
        f"<td>{int(row['type'])}</td>"
        f"<td>{html.escape(str(row['value']))}</td>"
        f"<td>{html.escape(str(row['value2']))}</td>"
        f"<td>{int(row['value3'])}</td>"
        f"<td>{_date(int(row['timestamp']))}</td></tr>"
        for row in rows
    )
    return _page(
        "Moderator Action Log",
        f"""<table><thead><tr><th>ID</th><th>Moderator</th><th>Type</th>
        <th>Value</th><th>Value 2</th><th>Target</th><th>Time</th></tr></thead>
        <tbody>{table or '<tr><td colspan="7">No actions recorded.</td></tr>'}</tbody></table>
        <p>Page {page} of {max(1, (total + 24) // 25)}</p>""",
    )


@router.get("/dashboard/stats/modActions.php", response_class=HTMLResponse)
@router.get("/tools/stats/modActions.php", response_class=HTMLResponse)
async def dashboard_moderator_statistics(request: Request):
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        """SELECT a.accountID, a.userName, u.lastPlayed,
                  COUNT(m.ID) AS action_count,
                  SUM(CASE WHEN m.type=1 THEN 1 ELSE 0 END) AS levels_rated
           FROM accounts a JOIN users u ON u.extID=CAST(a.accountID AS TEXT)
           LEFT JOIN modactions m ON m.account=a.accountID
           GROUP BY a.accountID, a.userName, u.lastPlayed
           ORDER BY a.userName COLLATE NOCASE"""
    )
    rows = await cursor.fetchall()
    moderators = []
    for row in rows:
        account_id = int(row["accountID"])
        if account_id == settings.owner_account_id or await has_permission(
            db, account_id, "toolModactions"
        ):
            moderators.append(row)
    if not moderators:
        return _page(
            "Moderator Statistics",
            "<p>No accounts have the moderator-statistics permission.</p>",
        )
    table = "".join(
        "<tr>"
        f"<td>{html.escape(str(row['userName']))}</td>"
        f"<td>{int(row['action_count'] or 0)}</td>"
        f"<td>{int(row['levels_rated'] or 0)}</td>"
        f"<td>{_date(int(row['lastPlayed'] or 0))}</td></tr>"
        for row in moderators
    )
    return _page(
        "Moderator Statistics",
        f"""<table><thead><tr><th>Moderator</th><th>Actions</th>
        <th>Levels rated</th><th>Last seen</th></tr></thead>
        <tbody>{table}</tbody></table>""",
    )


@router.get("/control/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request):
    account_id, allowed = await _panel_account(request)
    if account_id is None:
        return RedirectResponse("/control/login", status_code=303)
    if not allowed:
        return _page("Access denied", "<p>Control-panel access is required.</p>")

    db: aiosqlite.Connection = request.state.db
    counts: dict[str, int] = {}
    for label, table, condition in (
        ("Accounts", "accounts", ""),
        ("Players", "users", ""),
        ("Levels", "levels", "WHERE isDeleted=0"),
        ("Public levels", "levels", "WHERE unlisted=0 AND isDeleted=0"),
        ("Level comments", "comments", ""),
        ("Moderator actions", "modactions", ""),
        ("Banned players", "users", "WHERE isBanned<>0"),
    ):
        cursor = await db.execute(f"SELECT COUNT(*) FROM {table} {condition}")
        counts[label] = int((await cursor.fetchone())[0])
    summary = "".join(
        f"<tr><th>{html.escape(label)}</th><td>{value:,}</td></tr>"
        for label, value in counts.items()
    )
    cursor = await db.execute(
        """SELECT m.type, m.value, m.value2, m.value3, m.timestamp,
                  a.userName AS moderator
           FROM modactions m LEFT JOIN accounts a ON a.accountID=m.account
           ORDER BY m.ID DESC LIMIT 10"""
    )
    actions = await cursor.fetchall()
    recent = "".join(
        "<tr>"
        f"<td>{html.escape(str(row['moderator'] or 'Unknown'))}</td>"
        f"<td>{int(row['type'])}</td><td>{html.escape(str(row['value']))}</td>"
        f"<td>{html.escape(str(row['value2']))}</td>"
        f"<td>{int(row['value3'])}</td><td>{_date(int(row['timestamp']))}</td>"
        "</tr>"
        for row in actions
    )
    return _page(
        "GDPS Dashboard",
        f"""<p>Welcome, account {account_id}.</p>
        <h2>Server overview</h2><table><tbody>{summary}</tbody></table>
        <h2>Recent moderation actions</h2>
        <table><thead><tr><th>Moderator</th><th>Type</th><th>Value</th>
        <th>Value 2</th><th>Target</th><th>Time</th></tr></thead>
        <tbody>{recent or '<tr><td colspan="6">No actions recorded.</td></tr>'}</tbody></table>
        <p><a href="/control/">Open owner and role controls</a></p>""",
    )


@router.get("/control/moderation", response_class=HTMLResponse)
async def moderation_page(request: Request, page: int = 1):
    account_id, allowed = await _panel_account(request)
    if account_id is None:
        return RedirectResponse("/control/login", status_code=303)
    if not allowed:
        return _page("Access denied", "<p>Control-panel access is required.</p>")
    db: aiosqlite.Connection = request.state.db
    can_view = account_id == settings.owner_account_id or await has_permission(
        db, account_id, "toolModactions"
    )
    can_ban = account_id == settings.owner_account_id or await has_permission(
        db, account_id, "toolLeaderboardsban"
    )
    if not can_view:
        return _page("Access denied", "<p>Missing moderation-log permission.</p>")

    page = max(page, 1)
    offset = (page - 1) * 25
    cursor = await db.execute(
        "SELECT COUNT(*) FROM modactions"
    )
    total = int((await cursor.fetchone())[0])
    cursor = await db.execute(
        """SELECT m.ID, m.type, m.value, m.value2, m.value3, m.timestamp,
                  a.userName AS moderator
           FROM modactions m LEFT JOIN accounts a ON a.accountID=m.account
           ORDER BY m.ID DESC LIMIT 25 OFFSET ?""",
        (offset,),
    )
    rows = await cursor.fetchall()
    listing = "".join(
        "<tr>"
        f"<td>{int(row['ID'])}</td>"
        f"<td>{html.escape(str(row['moderator'] or 'Unknown'))}</td>"
        f"<td>{int(row['type'])}</td>"
        f"<td>{html.escape(str(row['value']))}</td>"
        f"<td>{html.escape(str(row['value2']))}</td>"
        f"<td>{int(row['value3'])}</td>"
        f"<td>{_date(int(row['timestamp']))}</td></tr>"
        for row in rows
    )
    controls = ""
    if can_ban:
        csrf = html.escape(str(request.session.get("csrf_token", "")))
        controls = f"""
        <h2>Leaderboard moderation</h2>
        <p>These actions hide or restore a player on leaderboards and are recorded.</p>
        <form method="post" action="/control/moderation/leaderboard">
          <input type="hidden" name="csrf_token" value="{csrf}">
          <label>Player user ID <input name="user_id" type="number" min="1" required></label>
          <button name="operation" value="ban">Ban from leaderboards</button>
          <button name="operation" value="unban">Unban from leaderboards</button>
        </form>"""
    pages = max(1, (total + 24) // 25)
    return _page(
        "Moderation",
        f"""{controls}
        <h2>Action log ({total})</h2>
        <table><thead><tr><th>ID</th><th>Moderator</th><th>Action type</th>
        <th>Value</th><th>Value 2</th><th>Target</th><th>Time</th></tr></thead>
        <tbody>{listing or '<tr><td colspan="7">No actions recorded.</td></tr>'}</tbody></table>
        <p>Page {page} of {pages} """
        f"""{"<a href='/control/moderation?page=" + str(page - 1) + "'>Previous</a>" if page > 1 else ""}
        {"<a href='/control/moderation?page=" + str(page + 1) + "'>Next</a>" if page < pages else ""}</p>""",
    )


@router.post("/control/moderation/leaderboard")
async def moderate_leaderboard(request: Request):
    account_id, allowed = await _panel_account(request)
    if account_id is None:
        return RedirectResponse("/control/login", status_code=303)
    if not allowed:
        return _page("Access denied", "<p>Control-panel access is required.</p>")
    db: aiosqlite.Connection = request.state.db
    if account_id != settings.owner_account_id and not await has_permission(
        db, account_id, "toolLeaderboardsban"
    ):
        return _page("Access denied", "<p>Missing leaderboard moderation permission.</p>")
    form = await _form(request)
    if not await _valid_csrf(request, form):
        return _page("Request rejected", "<p>Invalid session token.</p>")
    raw_id = _value(form, "user_id")
    if not raw_id.isascii() or not raw_id.isdigit() or len(raw_id) > 10:
        return _page("Request rejected", "<p>Player user ID must be a positive integer.</p>")
    user_id = int(raw_id)
    if user_id <= 0 or user_id > 2**31 - 1:
        return _page("Request rejected", "<p>Player user ID is out of range.</p>")
    operation = _value(form, "operation")
    if operation not in {"ban", "unban"}:
        return _page("Request rejected", "<p>Unknown moderation action.</p>")
    banned = int(operation == "ban")
    cursor = await db.execute(
        "UPDATE users SET isBanned=? WHERE userID=?",
        (banned, user_id),
    )
    if cursor.rowcount == 0:
        return _page("Player not found", "<p>No player has that user ID.</p>")
    await db.execute(
        """INSERT INTO modactions (type, value, value2, timestamp, account)
           VALUES (15, ?, ?, ?, ?)""",
        (str(user_id), str(banned), int(time.time()), account_id),
    )
    await db.commit()
    return RedirectResponse("/control/moderation", status_code=303)


@router.get("/tools/revertLikes.php", response_class=HTMLResponse)
async def revert_likes_form(request: Request):
    account_id = request.session.get("account_id")
    if not isinstance(account_id, int):
        return RedirectResponse("/control/login", status_code=303)
    db: aiosqlite.Connection = request.state.db
    active = await db.execute(
        "SELECT isActive FROM accounts WHERE accountID=?", (account_id,)
    )
    account = await active.fetchone()
    if account is None or not account["isActive"]:
        request.session.clear()
        return RedirectResponse("/control/login", status_code=303)
    if not await has_permission(db, account_id, "toolLeaderboardsban"):
        return _page("Access denied", "<p>Missing this moderation-tool permission.</p>")
    csrf = html.escape(str(request.session.get("csrf_token", "")))
    return _page(
        "Revert level likes",
        f"""<p>Restore the likes counted after the specified Unix timestamp.
        This action is recorded in the moderator log.</p>
        <form method="post" action="/tools/revertLikes.php">
        <input type="hidden" name="csrf_token" value="{csrf}">
        <label>Level ID <input type="number" name="levelID" min="1" required></label>
        <label>Since (Unix timestamp)
        <input type="number" name="timestamp" min="0" required></label>
        <button type="submit">Revert likes</button></form>""",
    )


@router.post("/tools/revertLikes.php", response_class=HTMLResponse)
async def revert_likes(request: Request):
    account_id = request.session.get("account_id")
    if not isinstance(account_id, int):
        return RedirectResponse("/control/login", status_code=303)
    db: aiosqlite.Connection = request.state.db
    active = await db.execute(
        "SELECT isActive FROM accounts WHERE accountID=?", (account_id,)
    )
    account = await active.fetchone()
    if account is None or not account["isActive"]:
        request.session.clear()
        return RedirectResponse("/control/login", status_code=303)
    if not await has_permission(db, account_id, "toolLeaderboardsban"):
        return _page("Access denied", "<p>Missing this moderation-tool permission.</p>")
    form = await _form(request)
    if not await _valid_csrf(request, form):
        return _page("Request rejected", "<p>Invalid session token.</p>")
    raw_level = _value(form, "levelID")
    raw_since = _value(form, "timestamp")
    if (
        not raw_level.isascii() or not raw_level.isdigit() or len(raw_level) > 10
        or not raw_since.isascii() or not raw_since.isdigit() or len(raw_since) > 10
    ):
        return _page("Request rejected", "<p>Level ID and timestamp must be integers.</p>")
    level_id, since = int(raw_level), int(raw_since)
    if level_id <= 0 or level_id > 2**31 - 1 or since > int(time.time()):
        return _page("Request rejected", "<p>Level ID or timestamp is out of range.</p>")
    try:
        await db.execute("BEGIN IMMEDIATE")
        level = await db.execute("SELECT 1 FROM levels WHERE levelID=?", (level_id,))
        if await level.fetchone() is None:
            await db.rollback()
            return _page("Level not found", "<p>No level has that ID.</p>")
        likes = await db.execute(
            """SELECT COUNT(*) FROM actions
               WHERE value=? AND type=3 AND timestamp>=?""",
            (str(level_id), since),
        )
        count = int((await likes.fetchone())[0])
        await db.execute(
            "UPDATE levels SET likes=likes+? WHERE levelID=?",
            (count, level_id),
        )
        await db.execute(
            """INSERT INTO modactions (type, value, value2, value3, timestamp, account)
               VALUES (17, ?, '1', ?, ?, ?)""",
            (str(level_id), since, int(time.time()), account_id),
        )
        await db.commit()
    except aiosqlite.Error:
        await db.rollback()
        raise
    return _page(
        "Likes reverted",
        f"<p>Restored {count} like(s) to level {level_id}.</p>"
        "<p><a href='/tools/revertLikes.php'>Back to tool</a></p>",
    )
