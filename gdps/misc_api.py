from __future__ import annotations


import asyncio
import base64
import html
import json
import logging
import random
import re
import time
from datetime import datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote_plus, urlencode
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request as URLRequest,
    build_opener,
)

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from gdps.client_ip import get_client_ip
from .config import settings
from .game_auth import authenticated_account
from .geometry_dash import (
    clean_field,
    gen_solo3,
    gen_solo4,
    number_field,
    xor_cipher,
)

router = APIRouter()
CUSTOM_CONTENT_URL = "https://geometrydashfiles.b-cdn.net"
GAME_SECRET = "Wmfd2893gb7"
logger = logging.getLogger(__name__)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _read_upstream_response(request: URLRequest) -> str:
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    with opener.open(request, timeout=5) as response:
        body = response.read(2 * 1024 * 1024 + 1)
    if len(body) > 2 * 1024 * 1024:
        raise ValueError("Upstream response exceeds the size limit")
    return body.decode("utf-8", errors="replace")


def _fixed_song_request(
    host: str, path: str, values: dict[str, str] | None = None
) -> str:
    if host not in {"www.boomlings.com", "www.newgrounds.com"}:
        raise ValueError("Song discovery host is not allowed")
    if not path.startswith("/") or re.search(r"[\x00-\x20\x7f]", path):
        raise ValueError("Invalid song discovery path")
    data = urlencode(values).encode("ascii") if values is not None else None
    request = URLRequest(
        f"https://{host}{path}",
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "GDPS-Python/1.0",
        },
        method="POST" if data is not None else "GET",
    )
    return _read_upstream_response(request)


def _song_fields(result: str, song_id: int) -> tuple[str, str, str, str, str] | None:
    fields = result.split("~|~")
    if (
        len(fields) < 15
        or fields[0] != "1"
        or fields[1] != str(song_id)
        or fields[2] != "2"
        or fields[4] != "3"
        or fields[6] != "4"
        or fields[8] != "5"
        or fields[12] != "10"
    ):
        return None
    name, author_id, author, size, download = (
        fields[3], fields[5], fields[7], fields[9], fields[13]
    )
    if not author_id.isascii() or not author_id.isdigit() or len(author_id) > 10:
        return None
    if any(
        len(value) > 2048 or "~|~" in value or "#" in value
        for value in (name, author, size, download)
    ):
        return None
    return name, author_id, author, size, download


def _newgrounds_song(song_id: int) -> tuple[str, str, str, str, str] | None:
    page = _fixed_song_request("www.newgrounds.com", f"/audio/listen/{song_id}")
    url_match = re.search(r'"url":"((?:\\.|[^"\\])*)"', page)
    artist_match = re.search(r'"artist":"((?:\\.|[^"\\])*)"', page)
    title_match = re.search(r"<title>(.*?)</title>", page, re.IGNORECASE | re.DOTALL)
    if url_match is None or artist_match is None or title_match is None:
        return None
    try:
        download = json.loads(f'"{url_match.group(1)}"')
        author = json.loads(f'"{artist_match.group(1)}"')
    except json.JSONDecodeError:
        return None
    name = html.unescape(title_match.group(1)).strip()
    name = re.sub(r"\s*-\s*Newgrounds\.com\s*$", "", name, flags=re.IGNORECASE)
    name = name.replace("#", "")[:200]
    author = author.replace("#", "")[:200]
    if not download.startswith("https://") or not name or not author:
        return None
    return name, "1234", author, "6.69", download


def _discover_song(song_id: int) -> tuple[str, str, str, str, str] | None:
    try:
        response = _fixed_song_request(
            "www.boomlings.com",
            "/database/getGJSongInfo.php",
            {"songID": str(song_id), "secret": GAME_SECRET},
        )
    except (HTTPError, URLError, OSError, TimeoutError, ValueError) as exc:
        logger.warning("Official song lookup failed for %s: %s", song_id, exc)
        response = ""
    fields = _song_fields(response, song_id)
    if fields is not None:
        return fields

    level_form = {
        "gameVersion": "21",
        "binaryVersion": "33",
        "gdw": "0",
        "type": "2",
        "str": "",
        "diff": "-",
        "len": "-",
        "page": "0",
        "total": "9999",
        "uncompleted": "0",
        "onlyCompleted": "0",
        "featured": "0",
        "original": "0",
        "twoPlayer": "0",
        "coins": "0",
        "epic": "0",
        "song": str(song_id),
        "customSong": "1",
        "secret": GAME_SECRET,
    }
    try:
        levels = _fixed_song_request(
            "www.boomlings.com",
            "/database/getGJLevels21.php",
            level_form,
        )
        song_section = levels.split("#")
        if len(song_section) > 2:
            for record in song_section[2].split("~:~"):
                fields = _song_fields(record, song_id)
                if fields is not None:
                    return fields
    except (HTTPError, URLError, OSError, TimeoutError, ValueError) as exc:
        logger.warning("Official level lookup failed for song %s: %s", song_id, exc)

    try:
        return _newgrounds_song(song_id)
    except (HTTPError, URLError, OSError, TimeoutError, ValueError) as exc:
        logger.warning("Newgrounds song lookup failed for %s: %s", song_id, exc)
        return None


async def _form(request: Request) -> dict[str, list[str]]:
    return parse_qs(
        (await request.body()).decode("utf-8", errors="replace"),
        keep_blank_values=True,
    )


def _value(form: dict[str, list[str]], key: str, default: str = "") -> str:
    return form.get(key, [default])[0]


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


async def _get_submission_ext_id(
    request: Request, form: dict[str, list[str]]
) -> str | None:
    game_version = number_field(_value(form, "gameVersion"))
    udid = clean_field(_value(form, "udid"))
    if udid and game_version < 20 and settings.unregistered_submissions:
        return None if udid.isdigit() else udid
    if _value(form, "accountID") in ("", "0"):
        return None
    account = await authenticated_account(
        request.state.db,
        form,
        get_client_ip(request),
    )
    return str(account["accountID"]) if account is not None else None


def _decode_check(value: str, key: int) -> str:
    encoded = value[5:]
    encoded += "=" * (-len(encoded) % 4)
    encrypted = base64.b64decode(encoded, validate=False)
    return xor_cipher(encrypted, key).decode("utf-8", errors="replace")


def _daily_ids(now: int) -> tuple[int, int, int]:
    local_tz = datetime.now().astimezone().tzinfo
    epoch = int(datetime(2000, 12, 17, tzinfo=local_tz).timestamp())
    base = ((now - epoch) // 86_400) * 3
    return base, base + 1, base + 2


def _seconds_until_midnight(now: int) -> int:
    current = datetime.fromtimestamp(now).astimezone()
    tomorrow = (current + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return max(0, int(tomorrow.timestamp()) - now)


async def get_challenges(request: Request):
    form = await _form(request)
    account_id = clean_field(_value(form, "accountID"))
    udid = clean_field(_value(form, "udid"))
    if udid.isdigit():
        return PlainTextResponse("-1")
    if account_id in ("", "0") and not udid:
        return PlainTextResponse("-1")
    ext_id = account_id if account_id not in ("", "0") else udid
    db: aiosqlite.Connection = request.state.db
    user_id = await _get_user_id(db, ext_id)
    await db.commit()
    try:
        check = _decode_check(_value(form, "chk"), 19847)
    except (ValueError, UnicodeDecodeError):
        return PlainTextResponse("-1")
    cursor = await db.execute("SELECT type, amount, reward, name FROM quests")
    quests = await cursor.fetchall()
    if len(quests) < 3:
        return PlainTextResponse("-1")
    selected = random.sample(quests, 3)
    now = int(time.time())
    quest_ids = _daily_ids(now)
    time_left = _seconds_until_midnight(now)
    quest_payloads = [
        f"{quest_id},{int(quest['type'])},{int(quest['amount'])},"
        f"{int(quest['reward'])},{quest['name']}"
        for quest_id, quest in zip(quest_ids, selected)
    ]
    payload = (
        f"SaKuJ:{user_id}:{check}:{udid}:{account_id}:{time_left}:"
        + ":".join(quest_payloads)
    )
    encoded = base64.b64encode(xor_cipher(payload.encode("utf-8"), 19847)).decode("ascii")
    return PlainTextResponse(f"SaKuJ{encoded}|{gen_solo3(encoded)}")


def _random_chest_reward(
    minimum_orbs: int,
    maximum_orbs: int,
    minimum_diamonds: int,
    maximum_diamonds: int,
    items: tuple[int, ...],
    minimum_keys: int,
    maximum_keys: int,
) -> str:
    if not items:
        raise RuntimeError("Chest reward item lists must not be empty")
    return ",".join(
        map(
            str,
            (
                random.randint(minimum_orbs, maximum_orbs),
                random.randint(minimum_diamonds, maximum_diamonds),
                random.choice(items),
                random.randint(minimum_keys, maximum_keys),
            ),
        )
    )


async def get_rewards(request: Request):
    form = await _form(request)
    ext_id = await _get_submission_ext_id(request, form)
    if ext_id is None:
        return PlainTextResponse("-1")
    db: aiosqlite.Connection = request.state.db
    user_id = await _get_user_id(db, ext_id)
    await db.commit()
    try:
        check = _decode_check(_value(form, "chk"), 59182)
    except (ValueError, UnicodeDecodeError):
        return PlainTextResponse("-1")

    now = int(time.time()) + 100
    reward_type = number_field(_value(form, "rewardType"))
    await db.execute("BEGIN IMMEDIATE")
    cursor = await db.execute(
        """SELECT chest1time, chest1count, chest2time, chest2count
           FROM users WHERE userID=?""",
        (user_id,),
    )
    user = await cursor.fetchone()
    if user is None:
        await db.rollback()
        return PlainTextResponse("-1")

    chest1_count = int(user["chest1count"])
    chest2_count = int(user["chest2count"])
    chest1_left = max(
        0, settings.chest1_wait - (now - int(user["chest1time"]))
    )
    chest2_left = max(
        0, settings.chest2_wait - (now - int(user["chest2time"]))
    )
    if reward_type == 1:
        if chest1_left:
            await db.rollback()
            return PlainTextResponse("-1")
        chest1_count += 1
        chest1_left = settings.chest1_wait
        await db.execute(
            "UPDATE users SET chest1count=?, chest1time=? WHERE userID=?",
            (chest1_count, now, user_id),
        )
    elif reward_type == 2:
        if chest2_left:
            await db.rollback()
            return PlainTextResponse("-1")
        chest2_count += 1
        chest2_left = settings.chest2_wait
        await db.execute(
            "UPDATE users SET chest2count=?, chest2time=? WHERE userID=?",
            (chest2_count, now, user_id),
        )

    chest1_reward = _random_chest_reward(
        settings.chest1_min_orbs,
        settings.chest1_max_orbs,
        settings.chest1_min_diamonds,
        settings.chest1_max_diamonds,
        settings.chest1_items,
        settings.chest1_min_keys,
        settings.chest1_max_keys,
    )
    chest2_reward = _random_chest_reward(
        settings.chest2_min_orbs,
        settings.chest2_max_orbs,
        settings.chest2_min_diamonds,
        settings.chest2_max_diamonds,
        settings.chest2_items,
        settings.chest2_min_keys,
        settings.chest2_max_keys,
    )
    await db.commit()
    payload = (
        f"1:{user_id}:{check}:{clean_field(_value(form, 'udid'))}:"
        f"{clean_field(_value(form, 'accountID'))}:{chest1_left}:{chest1_reward}:"
        f"{chest1_count}:{chest2_left}:{chest2_reward}:{chest2_count}:{reward_type}"
    )
    encoded = base64.b64encode(xor_cipher(payload.encode("utf-8"), 59182)).decode("ascii")
    encoded = encoded.replace("/", "_").replace("+", "-")
    return PlainTextResponse(f"SaKuJ{encoded}|{gen_solo4(encoded)}")


async def get_account_url(request: Request):
    parent = request.url.path.rsplit("/", 1)[0]
    return PlainTextResponse(
        f"{request.url.scheme}://{request.url.netloc}{parent}"
    )


async def get_top_artists(request: Request):
    form = await _form(request)
    page = min(number_field(_value(form, "page")), 1_073_741_823)
    offset = page * 20
    if settings.top_artists_redirect:
        body = urlencode({"page": offset, "secret": GAME_SECRET}).encode("ascii")
        upstream_request = URLRequest(
            "http://www.boomlings.com/database/getGJTopArtists.php",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            response_body = await asyncio.to_thread(
                _read_upstream_response, upstream_request
            )
            return PlainTextResponse(response_body)
        except (OSError, TimeoutError, URLError, ValueError):
            return PlainTextResponse("Top artists upstream unavailable", status_code=502)

    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        """SELECT authorName, download FROM songs
           WHERE authorName NOT LIKE '%Reupload%' AND authorName NOT LIKE 'unknown'
           GROUP BY authorName ORDER BY COUNT(authorName) DESC
           LIMIT 20 OFFSET ?""",
        (offset,),
    )
    artists = await cursor.fetchall()
    cursor = await db.execute(
        """SELECT COUNT(DISTINCT authorName) FROM songs
           WHERE authorName NOT LIKE '%Reupload%' AND authorName NOT LIKE 'unknown'"""
    )
    total = int((await cursor.fetchone())[0])
    records: list[str] = []
    for artist in artists:
        name = str(artist["authorName"])
        record = f"4:{name}"
        if str(artist["download"]).startswith("https://api.soundcloud.com"):
            encoded_name = quote_plus(name)
            if "+" in encoded_name:
                artist_url = (
                    "../redirect?q=https%3A%2F%2Fsoundcloud.com%2F"
                    f"search%2Fpeople?q={name}"
                )
            else:
                artist_url = f"../redirect?q=https%3A%2F%2Fsoundcloud.com%2F{name}"
            record += f":7:{artist_url}"
        records.append(record)
    return PlainTextResponse("|".join(records) + f"#{total}:{offset}:20")


async def get_song_info(request: Request):
    form = await _form(request)
    song_text = _value(form, "songID")
    if not song_text:
        return PlainTextResponse("-1")
    song_id = number_field(song_text)
    if song_id <= 0:
        return PlainTextResponse("-1")
    discovered_for_response = False
    cursor = await request.state.db.execute(
        """SELECT ID, name, authorID, authorName, size, isDisabled, download
           FROM songs WHERE ID=? LIMIT 1""",
        (song_id,),
    )
    song = await cursor.fetchone()
    if song is None:
        try:
            discovered = await asyncio.to_thread(_discover_song, song_id)
        except (HTTPError, URLError, OSError, TimeoutError, ValueError):
            logger.warning("Song discovery failed for song %s", song_id, exc_info=True)
            discovered = None
        if discovered is None:
            return PlainTextResponse("-1")
        name, author_id, author_name, size, download = discovered
        try:
            await request.state.db.execute(
                """INSERT INTO songs (ID, name, authorID, authorName, size, download)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (song_id, name, int(author_id), author_name, size, download),
            )
            await request.state.db.commit()
        except aiosqlite.IntegrityError:
            await request.state.db.rollback()
            cursor = await request.state.db.execute(
                """SELECT ID, name, authorID, authorName, size, isDisabled, download
                   FROM songs WHERE ID=? LIMIT 1""",
                (song_id,),
            )
            song = await cursor.fetchone()
            if song is None:
                raise
        else:
            discovered_for_response = True
            song = {
                "ID": song_id,
                "name": name,
                "authorID": int(author_id),
                "authorName": author_name,
                "size": size,
                "isDisabled": 0,
                "download": download,
            }
    if int(song["isDisabled"]):
        return PlainTextResponse("-2")
    download = str(song["download"])
    if ":" in download and not discovered_for_response:
        download = quote_plus(download, safe="")
    return PlainTextResponse(
        f"1~|~{song['ID']}~|~2~|~{song['name']}~|~3~|~{song['authorID']}"
        f"~|~4~|~{song['authorName']}~|~5~|~{song['size']}~|~6~|~~|~"
        f"10~|~{download}~|~7~|~~|~8~|~{int(discovered_for_response)}"
    )


async def request_user_access(request: Request):
    form = await _form(request)
    account = await authenticated_account(
        request.state.db,
        form,
        get_client_ip(request),
    )
    if account is None:
        return PlainTextResponse("-1")
    account_id = int(account["accountID"])
    cursor = await request.state.db.execute(
        "SELECT MAX(r.actionRequestMod) FROM roleassign a JOIN roles r ON r.roleID=a.roleID "
        "WHERE a.accountID=?",
        (account_id,),
    )
    request_permission = int((await cursor.fetchone())[0] or 0)
    if request_permission < 1:
        return PlainTextResponse("")
    cursor = await request.state.db.execute(
        "SELECT MAX(r.modBadgeLevel) FROM roleassign a JOIN roles r ON r.roleID=a.roleID "
        "WHERE a.accountID=?",
        (account_id,),
    )
    badge = int((await cursor.fetchone())[0] or 0)
    return PlainTextResponse("2" if badge >= 2 else str(badge))


@router.post("/getGJChallenges.php")
@router.post("/incl/rewards/getGJChallenges.php")
async def challenges_endpoint(request: Request):
    return await get_challenges(request)


@router.post("/getGJRewards.php")
@router.post("/incl/rewards/getGJRewards.php")
async def rewards_endpoint(request: Request):
    return await get_rewards(request)


@router.post("/getGJTopArtists.php")
@router.post("/incl/misc/getTopArtists.php")
async def top_artists_endpoint(request: Request):
    return await get_top_artists(request)


@router.post("/getGJSongInfo.php")
@router.post("/incl/misc/getGJSongInfo.php")
async def song_info_endpoint(request: Request):
    return await get_song_info(request)


@router.post("/getAccountURL.php")
@router.post("/incl/misc/getAccountURL.php")
@router.get("/getAccountURL.php")
async def account_url_endpoint(request: Request):
    return await get_account_url(request)


@router.post("/getCustomContentURL.php")
@router.get("/getCustomContentURL.php")
async def custom_content_endpoint():
    return PlainTextResponse(CUSTOM_CONTENT_URL)


@router.post("/requestUserAccess.php")
@router.post("/incl/mods/requestUserAccess.php")
async def request_user_access_endpoint(request: Request):
    return await request_user_access(request)
