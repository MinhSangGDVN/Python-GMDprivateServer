from __future__ import annotations


import asyncio
import base64
import html
import http.client
import logging
import re
import time
import zlib
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from gdps.config import ROOT, settings
from gdps.geometry_dash import clean_field, number_list, xor_cipher
from gdps.legacy_helpers import gen_seed2_no_xor
from gdps.link_api import _remote_login
from gdps.security import verify_password
from gdps.song_tools_api import (
    _PinnedHTTPConnection,
    _PinnedHTTPSConnection,
    _resolve_public,
)

from gdps.client_ip import get_client_ip
router = APIRouter()
logger = logging.getLogger("gdps.level_reupload")
_MAX_LEVEL_BYTES = 12 * 1024 * 1024


def _remote_post(url: str, values: dict[str, str], limit: int) -> str | None:
    if len(url) > 2048:
        return None
    try:
        parsed = urlsplit(url)
        scheme = parsed.scheme.lower()
        if (
            scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
        ):
            return None
        host = parsed.hostname.encode("idna").decode("ascii")
        explicit_port = parsed.port
        port = explicit_port if explicit_port is not None else (443 if scheme == "https" else 80)
        if not 1 <= port <= 65535:
            return None
    except (UnicodeError, ValueError):
        return None
    ip = _resolve_public(host, port)
    if ip is None:
        return None
    connection_type = _PinnedHTTPSConnection if scheme == "https" else _PinnedHTTPConnection
    connection = connection_type(host, port, ip, timeout=12)
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    try:
        connection.request(
            "POST",
            path,
            body=urlencode(values),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Host": parsed.netloc,
                "User-Agent": "GDPS-Python/1.0",
            },
        )
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            return None
        data = response.read(limit + 1)
        if len(data) > limit:
            return None
        return data.decode("utf-8", errors="replace").strip()
    except (OSError, http.client.HTTPException):
        logger.exception("Remote level operation failed")
        return None
    finally:
        connection.close()


def _parse_legacy_level(response: str) -> dict[str, str] | None:
    encoded = response.split("#", 1)[0]
    parts = encoded.split(":")
    if len(parts) < 2:
        return None
    result: dict[str, str] = {}
    for key, value in zip(parts[::2], parts[1::2]):
        if not key.isascii() or not key.isdigit():
            return None
        result[f"a{key}"] = value
    if not result.get("a1", "").isascii() or not result.get("a1", "").isdigit():
        return None
    if not result.get("a4"):
        return None
    return result


def _decode_level(data: str, game_version: int) -> tuple[str, int] | None:
    if not data.startswith("eJ"):
        if len(data.encode("utf-8")) > _MAX_LEVEL_BYTES:
            return None
        return data, game_version
    try:
        compressed = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
        decompressor = zlib.decompressobj()
        decoded = decompressor.decompress(compressed, _MAX_LEVEL_BYTES + 1)
        if len(decoded) > _MAX_LEVEL_BYTES or decompressor.unconsumed_tail:
            return None
        decoded += decompressor.flush(_MAX_LEVEL_BYTES + 1 - len(decoded))
        if len(decoded) > _MAX_LEVEL_BYTES or not decompressor.eof:
            return None
        return decoded.decode("utf-8"), min(game_version, 18)
    except (ValueError, zlib.error, UnicodeDecodeError):
        return None


def _val(values: dict[str, str], key: str, default: str = "0") -> str:
    return values.get(f"a{key}", default) or default


def _integer(values: dict[str, str], key: str, default: int = 0) -> int:
    value = _val(values, key, str(default))
    return int(value) if value.isascii() and value.isdigit() else default


def _safe_host(url: str) -> str | None:
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None or parsed.fragment:
            return None
        return parsed.hostname.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        return None


def _csrf(request: Request) -> str:
    token = request.session.get("level_reupload_csrf")
    if not isinstance(token, str):
        import secrets

        token = secrets.token_urlsafe(32)
        request.session["level_reupload_csrf"] = token
    return token


async def _form(request: Request) -> dict[str, list[str]]:
    return parse_qs(
        (await request.body()).decode("utf-8", errors="replace"),
        keep_blank_values=True,
    )


def _reupload_form(request: Request, message: str = "") -> HTMLResponse:
    token = html.escape(_csrf(request), quote=True)
    return HTMLResponse(
        "<!doctype html><meta charset=utf-8><title>Reupload a level</title>"
        "<h1>Reupload a level</h1>"
        "<p>Imports a public level from a remote GDPS. Review the source URL carefully.</p>"
        f"<p>{html.escape(message)}</p>"
        '<form method="post"><label>Level ID <input name="levelid" required></label>'
        '<label>Source download URL <input name="server" type="url" required '
        'value="https://www.boomlings.com/database/downloadGJLevel22.php"></label>'
        f'<input type="hidden" name="csrf_token" value="{token}">'
        '<button type="submit">Reupload level</button></form>'
    )


async def reupload_level(request: Request):
    if request.method == "GET":
        return _reupload_form(request)
    import secrets

    form = await _form(request)
    if not secrets.compare_digest(
        str(request.session.get("level_reupload_csrf", "")),
        form.get("csrf_token", [""])[0],
    ):
        return PlainTextResponse("Invalid session token.", status_code=403)
    level_id_text = form.get("levelid", [""])[0]
    if not re.fullmatch(r"[0-9]{1,10}", level_id_text):
        return PlainTextResponse("Invalid level ID.")
    source_url = form.get("server", [""])[0].strip()
    host = _safe_host(source_url)
    request_host = request.headers.get("host", "").split(":", 1)[0].strip("[]").lower()
    if host is None:
        return PlainTextResponse("Invalid server URL.")
    if host == request_host:
        return PlainTextResponse("You cannot reupload from this server.")
    response = await asyncio.to_thread(
        _remote_post,
        source_url,
        {
            "gameVersion": "22",
            "binaryVersion": "37",
            "gdw": "0",
            "levelID": level_id_text,
            "secret": "Wmfd2893gb7",
            "inc": "0",
            "extras": "0",
        },
        _MAX_LEVEL_BYTES * 2,
    )
    if response in {None, "", "-1", "No no no"}:
        return PlainTextResponse("The source level could not be downloaded.")
    fields = _parse_legacy_level(response)
    if fields is None:
        return PlainTextResponse("The source server returned invalid level data.")
    decoded_level = _decode_level(_val(fields, "4", ""), _integer(fields, "13", 0))
    if decoded_level is None:
        return PlainTextResponse("The source level data is invalid or too large.")
    level_string, game_version = decoded_level
    if len(level_string.encode("utf-8")) > _MAX_LEVEL_BYTES:
        return PlainTextResponse("The source level is too large.")
    try:
        original_id = int(_val(fields, "1"))
    except ValueError:
        return PlainTextResponse("The source server returned an invalid level ID.")
    db: aiosqlite.Connection = request.state.db
    existing = await db.execute(
        "SELECT 1 FROM levels WHERE originalReup=? OR original=? LIMIT 1",
        (original_id, original_id),
    )
    if await existing.fetchone() is not None:
        return PlainTextResponse("This level has already been reuploaded.")
    if host == "www.boomlings.com":
        stars = _integer(fields, "18")
        star_coins = _integer(fields, "38") if stars else 0
        difficulty = _integer(fields, "9") if stars else 0
        demon = _integer(fields, "17") if stars else 0
        auto = _integer(fields, "25") if stars else 0
    else:
        stars = star_coins = difficulty = demon = auto = 0
    password = 0
    encoded_password = _val(fields, "27")
    if encoded_password != "0":
        try:
            password = int(xor_cipher(base64.b64decode(encoded_password), 26364).decode())
        except (ValueError, UnicodeDecodeError, base64.binascii.Error):
            password = 0
    linked = await db.execute(
        "SELECT accountID, userID FROM links WHERE targetUserID=? AND server=? LIMIT 1",
        (_integer(fields, "6"), host),
    )
    link = await linked.fetchone()
    user_id = int(link["userID"]) if link else settings.reupload_user_id
    account_id = int(link["accountID"]) if link else settings.reupload_account_id
    now = int(time.time())
    columns = (
        "levelName, gameVersion, binaryVersion, userName, levelDesc, levelVersion, "
        "levelLength, audioTrack, auto, password, original, twoPlayer, songID, objects, "
        "coins, requestedStars, extraString, levelString, levelInfo, secret, uploadDate, "
        "updateDate, originalReup, userID, extID, unlisted, hostname, starStars, starCoins, "
        "starDifficulty, starDemon, starAuto, isLDM, songIDs, sfxIDs, ts"
    )
    row_values = (
        clean_field(_val(fields, "2", "Reuploaded level"))[:100],
        game_version,
        27,
        "Reupload",
        clean_field(_val(fields, "3", ""))[:1000],
        _integer(fields, "5", 1),
        _integer(fields, "15"),
        _integer(fields, "12"),
        0,
        password,
        original_id,
        _integer(fields, "31"),
        _integer(fields, "35"),
        0,
        _integer(fields, "37"),
        _integer(fields, "39"),
        clean_field(_val(fields, "36", "")),
        "",
        "",
        "",
        now,
        now,
        original_id,
        user_id,
        str(account_id),
        0,
        get_client_ip(request) or "",
        stars,
        star_coins,
        difficulty,
        demon,
        auto,
        _integer(fields, "40"),
        number_list(_val(fields, "52", "")),
        number_list(_val(fields, "53", "")),
        _integer(fields, "57"),
    )
    level_path: Path | None = None
    try:
        await db.execute("BEGIN IMMEDIATE")
        placeholders = ",".join("?" for _ in row_values)
        cursor = await db.execute(
            f"INSERT INTO levels ({columns}) VALUES ({placeholders})", row_values
        )
        new_id = int(cursor.lastrowid)
        level_path = ROOT / "data" / "levels" / str(new_id)
        await asyncio.to_thread(_atomic_write, level_path, level_string.encode("utf-8"))
        await db.commit()
        return PlainTextResponse(f"Level reuploaded, ID: {new_id}")
    except (OSError, aiosqlite.Error, ValueError):
        logger.exception("Remote level import failed for source level %s", original_id)
        await db.rollback()
        if level_path is not None:
            await asyncio.to_thread(level_path.unlink, missing_ok=True)
        return PlainTextResponse("Level reupload failed.", status_code=500)


def _atomic_write(path: Path, content: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(content)
    temporary.replace(path)


@router.get("/tools/levelReupload.php")
@router.post("/tools/levelReupload.php")
async def level_reupload_endpoint(request: Request):
    return await reupload_level(request)


def _to_gd_form(request: Request, message: str = "") -> HTMLResponse:
    token = html.escape(_csrf(request), quote=True)
    return HTMLResponse(
        "<!doctype html><meta charset=utf-8><title>Reupload to Geometry Dash</title>"
        "<h1>Reupload a level to another server</h1>"
        "<p>Your target-server password is used once for verification and is not stored.</p>"
        f"<p>{html.escape(message)}</p>"
        '<form method="post"><label>Local username <input name="userhere" required></label>'
        '<label>Local password <input name="passhere" type="password" required></label>'
        '<label>Level ID <input name="levelID" required></label>'
        '<label>Target username <input name="usertarg" required></label>'
        '<label>Target password <input name="passtarg" type="password" required></label>'
        '<label>Target server base URL <input name="server" type="url" required '
        'value="https://www.boomlings.com/database/"></label>'
        f'<input type="hidden" name="csrf_token" value="{token}">'
        '<button type="submit">Reupload</button></form>'
    )


async def reupload_to_game(request: Request):
    if request.method == "GET":
        return _to_gd_form(request)
    import secrets

    form = await _form(request)
    if not secrets.compare_digest(
        str(request.session.get("level_reupload_csrf", "")),
        form.get("csrf_token", [""])[0],
    ):
        return PlainTextResponse("Invalid session token.", status_code=403)
    def value(key: str) -> str:
        return form.get(key, [""])[0].strip()

    level_text = value("levelID")
    if not re.fullmatch(r"[0-9]{1,10}", level_text):
        return PlainTextResponse("Invalid level ID.")
    base_url = value("server")
    host = _safe_host(base_url)
    if host is None:
        return PlainTextResponse("Invalid target server URL.")
    parsed = urlsplit(base_url)
    base = urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/") + "/", "", ""))
    login_url = base + "accounts/loginGJAccount.php"
    upload_url = base + "uploadGJLevel21.php"
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        "SELECT accountID, password FROM accounts WHERE userName=? COLLATE NOCASE",
        (value("userhere"),),
    )
    account = await cursor.fetchone()
    if account is None or not verify_password(value("passhere"), account["password"]):
        return _to_gd_form(request, "Wrong local username/password combination.")
    cursor = await db.execute(
        """SELECT * FROM levels WHERE levelID=? AND userID IN
           (SELECT userID FROM users WHERE extID=?) LIMIT 1""",
        (int(level_text), str(account["accountID"])),
    )
    level = await cursor.fetchone()
    if level is None:
        return _to_gd_form(request, "This level does not belong to that account.")
    level_path = ROOT / "data" / "levels" / level_text
    try:
        level_data = await asyncio.to_thread(level_path.read_bytes)
    except OSError:
        logger.exception("Could not read level data for level %s", level_text)
        return PlainTextResponse("Could not read the local level data.", status_code=500)
    if not level_data or len(level_data) > _MAX_LEVEL_BYTES:
        return PlainTextResponse("The local level data is empty or too large.")
    target_password = value("passtarg")
    if len(target_password) > 256 or len(value("usertarg")) > 69:
        return PlainTextResponse("Target credentials exceed the allowed length.")
    udid = "S" + "".join(
        str(secrets.randbelow(900_000_000) + 100_000_000) for _ in range(4)
    ) + str(secrets.randbelow(9) + 1)
    login_result = await asyncio.to_thread(
        _remote_login,
        login_url,
        {
            "userName": value("usertarg"),
            "udid": udid,
            "password": target_password,
            "sID": str(secrets.randbelow(900_000_000) + 100_000_000)
            + str(secrets.randbelow(90_000_000) + 10_000_000),
            "secret": "Wmfv3899gc9",
        },
    )
    if login_result in {None, "", "-1", "No no no"}:
        return _to_gd_form(request, "Target server login failed.")
    target_parts = login_result.split(",")
    if (
        len(target_parts) < 2
        or not target_parts[0].isascii()
        or not target_parts[0].isdigit()
        or len(target_parts[0]) > 10
    ):
        return _to_gd_form(request, "Target server returned an invalid login response.")
    seed2 = gen_seed2_no_xor(level_data)
    payload = {
        "gameVersion": str(int(level["gameVersion"])),
        "binaryVersion": str(int(level["binaryVersion"])),
        "gdw": "0",
        "accountID": target_parts[0],
        "gjp": base64.b64encode(xor_cipher(target_password.encode(), 37526)).decode(),
        "userName": value("usertarg"),
        "levelID": "0",
        "levelName": clean_field(str(level["levelName"])),
        "levelDesc": str(level["levelDesc"]),
        "levelVersion": str(int(level["levelVersion"])),
        "levelLength": str(int(level["levelLength"])),
        "audioTrack": str(int(level["audioTrack"])),
        "auto": str(int(level["auto"])),
        "password": str(int(level["password"])),
        "original": "0",
        "twoPlayer": str(int(level["twoPlayer"])),
        "songID": str(int(level["songID"])),
        "objects": str(int(level["objects"])),
        "coins": str(int(level["coins"])),
        "requestedStars": str(int(level["requestedStars"])),
        "unlisted": "0",
        "wt": "0",
        "wt2": "3",
        "extraString": str(level["extraString"]),
        "seed": "v2R5VPi53f",
        "seed2": base64.b64encode(xor_cipher(seed2.encode(), 41274)).decode(),
        "levelString": level_data.decode("utf-8"),
        "levelInfo": str(level["levelInfo"]),
        "secret": "Wmfd2893gb7",
    }
    result = await asyncio.to_thread(_remote_post, upload_url, payload, 4096)
    if result in {None, "", "-1", "No no no"}:
        return _to_gd_form(request, "Uploading the level to the target server failed.")
    return _to_gd_form(request, f"Level reuploaded: {result}")


@router.get("/tools/levelToGD.php")
@router.post("/tools/levelToGD.php")
async def level_to_game_endpoint(request: Request):
    return await reupload_to_game(request)

