from __future__ import annotations

import html
import time
from urllib.parse import parse_qs

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from .localization import localized

router = APIRouter()


def _label(key: str) -> str:
    return html.escape(localized(key))


async def _form(request: Request) -> dict[str, list[str]]:
    return parse_qs(
        (await request.body()).decode("utf-8", errors="replace"),
        keep_blank_values=True,
    )


def _value(form: dict[str, list[str]], key: str, default: str = "") -> str:
    return form.get(key, [default])[0]


def _page(title: str, body: str) -> HTMLResponse:
    title_key = {
        "Songs": "songs",
        "Server statistics": "statsSection",
        "VIP List": "modTools",
        "Top leaderboard progress": "leaderboardTime",
        "Unused accounts": "accounts",
    }.get(title)
    if title_key:
        title = localized(title_key)
    return HTMLResponse(
        "<!doctype html><meta charset=utf-8>"
        f"<title>{html.escape(title)}</title><h1>{html.escape(title)}</h1>{body}"
    )


@router.get("/tools/stats/songList.php", response_class=HTMLResponse)
@router.post("/tools/stats/songList.php", response_class=HTMLResponse)
async def song_list_statistics(request: Request):
    form = await _form(request) if request.method == "POST" else {}
    search_type = "authorName" if _value(form, "type", "2") == "2" else "name"
    search = _value(form, "name", "reupload")[:255]
    cursor = await request.state.db.execute(
        f"""SELECT ID, name, authorName, size FROM songs
            WHERE {search_type} LIKE ? ORDER BY ID DESC LIMIT 5000""",
        (f"%{search}%",),
    )
    songs = await cursor.fetchall()
    rows = "".join(
        "<tr>"
        f"<td>{int(song['ID'])}</td>"
        f"<td>{html.escape(str(song['name']))}</td>"
        f"<td>{html.escape(str(song['authorName']))}</td>"
        f"<td>{html.escape(str(song['size']))}mb</td></tr>"
        for song in songs
    )
    return _page(
        "Songs",
        f"""<form method="post"><label>Search <input name="name"
        value="{html.escape(search, quote=True)}"></label>
        <select name="type"><option value="1">Song name</option>
        <option value="2">Song author</option></select>
        <button type="submit">Search</button></form>
        <table><thead><tr><th>{_label('ID')}</th><th>{_label('songs')}</th>
        <th>{_label('author')}</th><th>Size</th></tr></thead>
        <tbody>{rows or '<tr><td colspan="4">No songs.</td></tr>'}</tbody></table>""",
    )


@router.get("/tools/stats/top24h.php", response_class=HTMLResponse)
async def top_24_hour_progress(request: Request):
    cutoff = int(time.time()) - 86400
    cursor = await request.state.db.execute(
        """SELECT u.userID, u.userName, SUM(a.value) AS stars
           FROM actions a JOIN users u ON a.account=u.userID
           WHERE a.type=9 AND a.timestamp>? AND u.isBanned=0
           GROUP BY u.userID, u.userName ORDER BY stars DESC LIMIT 100""",
        (cutoff,),
    )
    rows = await cursor.fetchall()
    listing = "".join(
        f"<tr><td>{index}</td><td>{int(row['userID'])}</td>"
        f"<td>{html.escape(str(row['userName']))}</td>"
        f"<td>{int(row['stars'] or 0)}</td></tr>"
        for index, row in enumerate(rows, 1)
    )
    return _page(
        "Top leaderboard progress",
        f"""<table><thead><tr><th>#</th><th>{_label('ID')}</th><th>{_label('name')}</th>
        <th>{_label('stars')}</th></tr></thead><tbody>{listing}</tbody></table>""",
    )


@router.get("/tools/stats/vipList.php", response_class=HTMLResponse)
async def vip_list(request: Request):
    cursor = await request.state.db.execute(
        "SELECT roleID, roleName FROM roles WHERE priority>0 ORDER BY priority DESC"
    )
    roles = await cursor.fetchall()
    sections = []
    for role in roles:
        cursor = await request.state.db.execute(
            """SELECT u.userName, u.lastPlayed FROM roleassign a
               JOIN users u ON CAST(a.accountID AS TEXT)=u.extID
               WHERE a.roleID=? ORDER BY u.userName""",
            (int(role["roleID"]),),
        )
        members = await cursor.fetchall()
        rows = "".join(
            f"<tr><td>{html.escape(str(member['userName']))}</td>"
            f"<td>{time.strftime('%d/%m/%Y %H:%M:%S', time.localtime(int(member['lastPlayed'])))}</td></tr>"
            for member in members
        )
        sections.append(
            f"<h2>{html.escape(str(role['roleName']))}</h2><table>"
            f"<thead><tr><th>{_label('name')}</th><th>{_label('lastSeen')}</th></tr></thead>"
            f"<tbody>{rows or '<tr><td colspan=\"2\">No members.</td></tr>'}</tbody></table>"
        )
    return _page("VIP List", "".join(sections) or "<p>No privileged roles.</p>")


@router.get("/tools/stats/noLogIn.php", response_class=HTMLResponse)
async def accounts_without_game_users(request: Request):
    cursor = await request.state.db.execute(
        """SELECT a.accountID, a.userName, a.registerDate
           FROM accounts a LEFT JOIN users u ON u.extID=CAST(a.accountID AS TEXT)
           WHERE u.userID IS NULL ORDER BY a.accountID"""
    )
    accounts = await cursor.fetchall()
    now = int(time.time())
    rows = "".join(
        f"<tr><td>{index}</td><td>{int(row['accountID'])}</td>"
        f"<td>{html.escape(str(row['userName']))}</td>"
        f"<td>{time.strftime('%d/%m/%Y %H:%M:%S', time.localtime(int(row['registerDate'])))}</td>"
        f"<td>{int(int(row['registerDate']) < now - 30 * 86400)}</td></tr>"
        for index, row in enumerate(accounts, 1)
    )
    return _page(
        "Unused accounts",
        f"""<table><thead><tr><th>#</th><th>{_label('ID')}</th><th>{_label('name')}</th>
        <th>Registration date</th><th>Older than 30 days</th></tr></thead>
        <tbody>{rows or '<tr><td colspan="5">No unused accounts.</td></tr>'}</tbody></table>""",
    )


@router.get("/tools/stats/stats.php", response_class=HTMLResponse)
async def server_statistics(request: Request):
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        """SELECT starDifficulty, starDemon, starAuto, starStars, starFeatured,
                  starEpic, COUNT(*) AS amount
           FROM levels GROUP BY starDifficulty, starDemon, starAuto,
             starStars, starFeatured, starEpic ORDER BY amount DESC"""
    )
    difficulty_rows = await cursor.fetchall()
    levels = "".join(
        f"<tr><td>{int(row['starDifficulty'])}</td><td>{int(row['starDemon'])}</td>"
        f"<td>{int(row['starAuto'])}</td><td>{int(row['starStars'])}</td>"
        f"<td>{int(row['starFeatured'])}</td><td>{int(row['starEpic'])}</td>"
        f"<td>{int(row['amount'])}</td></tr>"
        for row in difficulty_rows
    )
    counts = []
    for title, table in (("Levels", "levels"), ("Players", "users"), ("Accounts", "accounts")):
        cursor = await db.execute(f"SELECT COUNT(*) FROM {table}")
        counts.append(f"<tr><td>{title}</td><td>{int((await cursor.fetchone())[0])}</td></tr>")
    active_cursor = await db.execute(
        "SELECT COUNT(*) FROM users WHERE lastPlayed>?",
        (int(time.time()) - 7 * 86400,),
    )
    counts.append(f"<tr><td>Active players (7 days)</td><td>{int((await active_cursor.fetchone())[0])}</td></tr>")
    return _page(
        "Server statistics",
        f"""<h2>Counts</h2><table><tbody>{''.join(counts)}</tbody></table>
        <h2>Level ratings</h2><table><thead><tr><th>Difficulty</th><th>Demon</th>
        <th>Auto</th><th>Stars</th><th>Featured</th><th>Epic</th><th>Levels</th></tr></thead>
        <tbody>{levels or '<tr><td colspan="7">No levels.</td></tr>'}</tbody></table>""",
    )
