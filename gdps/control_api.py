from __future__ import annotations

import html
import secrets
import time
import datetime as dt
from urllib.parse import parse_qs

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from .config import settings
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
    navigation = (
        f"<nav><a href='/control/'>{html.escape(localized('homeNavbar'))}</a> | "
        f"<a href='/control/moderation'>{html.escape(localized('modTools'))}</a> | "
        f"<a href='/control/'>{_label('accountManagement')}</a> | "
        f"<a href='/control/logout'>{html.escape(localized('logout'))}</a></nav>"
    )
    return HTMLResponse(
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{html.escape(title)}</title>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<style>body{font:16px system-ui;max-width:1100px;margin:2rem auto;padding:0 1rem}"
        "nav{margin-bottom:1.5rem}table{border-collapse:collapse;width:100%}"
        "th,td{border:1px solid #aaa;padding:.4rem;text-align:left}"
        "input,button{font:inherit;padding:.4rem;margin:.25rem}</style>"
        f"</head><body>{navigation}<h1>{html.escape(title)}</h1>{body}</body></html>"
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
    daily_rows: list[str] = []
    for days_ago in range(7, -1, -1):
        start = now - (days_ago + 1) * 86400
        end = now - days_ago * 86400
        cursor = await db.execute(
            "SELECT COUNT(*) FROM levels WHERE uploadDate>? AND uploadDate<=?",
            (start, end),
        )
        label = "Last 24 hours" if days_ago == 0 else f"{days_ago} days ago"
        daily_rows.append(
            f"<tr><td>{label}</td><td>{int((await cursor.fetchone())[0])}</td></tr>"
        )

    today = dt.date.today()
    month_rows: list[str] = []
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
        month_rows.append(
            f"<tr><td>{dt.date(year, month, 1).strftime('%B %Y')}</td>"
            f"<td>{int((await cursor.fetchone())[0])}</td></tr>"
        )
    return _page(
        "GDPS Dashboard",
        f"""<p>Level upload activity.</p>
        <h2>Recent uploads</h2>
        <table><thead><tr><th>Period</th><th>Levels</th></tr></thead>
        <tbody>{''.join(daily_rows)}</tbody></table>
        <h2>Monthly uploads</h2>
        <table><thead><tr><th>Month</th><th>Levels</th></tr></thead>
        <tbody>{''.join(month_rows)}</tbody></table>
        <p><a href="/dashboard/stats/dailyTable.php">Daily level history</a> |
        <a href="/dashboard/stats/packTable.php">Map packs</a> |
        <a href="/dashboard/stats/gauntletTable.php">Gauntlets</a> |
        <a href="/dashboard/account/unlisted.php">My unlisted levels</a> |
        <a href="/tools/stats/reportList.php">Reported levels</a> |
        <a href="/dashboard/stats/modActions.php">Moderator statistics</a> |
        <a href="/dashboard/stats/modActionsList.php">Moderator action log</a> |
        <a href="/control/login">Control panel login</a></p>""",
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
