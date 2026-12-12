from __future__ import annotations

import asyncio
import html
import http.client
import logging
import secrets
import time
from urllib.parse import urlencode, urlsplit

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from gdps.security import verify_password
from gdps.song_tools_api import _PinnedHTTPConnection, _PinnedHTTPSConnection, _resolve_public

router = APIRouter()
logger = logging.getLogger("gdps.account_link")


def _remote_login(url: str, values: dict[str, str]) -> str | None:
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
    connection = connection_type(host, port, ip, timeout=8)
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
        if response.status < 200 or response.status >= 300:
            return None
        result = response.read(2049).decode("utf-8", errors="replace").strip()
        if len(result) > 2048:
            return None
        return result
    except (OSError, http.client.HTTPException):
        logger.exception("Remote account verification request failed")
        return None
    finally:
        connection.close()


async def _link_page(request: Request, message: str = "") -> HTMLResponse:
    token = request.session.get("link_account_csrf")
    if not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        request.session["link_account_csrf"] = token
    return HTMLResponse(
        "<!doctype html><meta charset=utf-8><title>Link accounts</title>"
        "<h1>Link accounts</h1>"
        "<p>The target password is used only for one-time verification and is not stored.</p>"
        f"<p>{html.escape(message)}</p>"
        '<form method="post"><h2>This server</h2>'
        '<label>Username <input name="userhere" required></label>'
        '<label>Password <input type="password" name="passhere" required></label>'
        '<h2>Target server</h2>'
        '<label>Username <input name="usertarg" required></label>'
        '<label>Password <input type="password" name="passtarg" required></label>'
        '<label>Login URL <input name="server" type="url" required '
        'value="https://www.boomlings.com/database/accounts/loginGJAccount.php"></label>'
        f'<input type="hidden" name="csrf_token" value="{html.escape(token, quote=True)}">'
        '<button type="submit">Link accounts</button></form>'
    )


async def link_accounts(request: Request):
    if request.method == "GET":
        return await _link_page(request)
    form = await request.body()
    from urllib.parse import parse_qs

    values = parse_qs(form.decode("utf-8", errors="replace"), keep_blank_values=True)
    value = lambda key: values.get(key, [""])[0].strip()
    token = request.session.get("link_account_csrf", "")
    if not token or not secrets.compare_digest(str(token), value("csrf_token")):
        return PlainTextResponse("Invalid session token.", status_code=403)
    local_name, local_password = value("userhere"), value("passhere")
    target_name, target_password, login_url = (
        value("usertarg"),
        value("passtarg"),
        value("server"),
    )
    if (
        not local_name or len(local_name) > 69
        or not target_name or len(target_name) > 69
        or not local_password or len(local_password) > 256
        or not target_password or len(target_password) > 256
    ):
        return PlainTextResponse("Invalid account credentials.")
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        "SELECT accountID, userName, password FROM accounts WHERE userName=? COLLATE NOCASE",
        (local_name,),
    )
    account = await cursor.fetchone()
    if account is None or not verify_password(local_password, account["password"]):
        return await _link_page(request, "Invalid local username/password combination.")

    try:
        parsed = urlsplit(login_url)
    except ValueError:
        return await _link_page(request, "Invalid target server URL.")
    request_host = request.headers.get("host", "").split(":", 1)[0].strip("[]").lower()
    remote_host = (parsed.hostname or "").lower()
    if not remote_host or remote_host == request_host:
        return await _link_page(request, "You cannot link two accounts on the same server.")
    remote_values = {
        "userName": target_name,
        "udid": "S" + "".join(str(secrets.randbelow(900_000_000) + 100_000_000) for _ in range(4))
        + str(secrets.randbelow(9) + 1),
        "password": target_password,
        "sID": str(secrets.randbelow(900_000_000) + 100_000_000)
        + str(secrets.randbelow(90_000_000) + 10_000_000),
        "secret": "Wmfv3899gc9",
    }
    remote_result = await asyncio.to_thread(_remote_login, login_url, remote_values)
    if remote_result in {None, "", "-1", "No no no"}:
        return await _link_page(request, "Could not verify the target account.")
    remote_parts = remote_result.split(",")
    if len(remote_parts) < 2 or not all(
        item.isascii() and item.isdigit() for item in remote_parts[:2]
    ):
        return await _link_page(request, "The target server returned an invalid response.")
    target_account_id, target_user_id = map(int, remote_parts[:2])
    cursor = await db.execute(
        "SELECT userID FROM users WHERE extID=? LIMIT 1",
        (str(int(account["accountID"])),),
    )
    user = await cursor.fetchone()
    user_id = int(user["userID"]) if user is not None else 0
    cursor = await db.execute(
        "SELECT 1 FROM links WHERE targetAccountID=? LIMIT 1", (target_account_id,)
    )
    if await cursor.fetchone() is not None:
        return await _link_page(request, "The target account is already linked.")
    try:
        await db.execute(
            """INSERT INTO links
               (accountID, targetAccountID, server, timestamp, userID, targetUserID)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                int(account["accountID"]),
                target_account_id,
                remote_host,
                int(time.time()),
                user_id,
                target_user_id,
            ),
        )
        await db.commit()
    except aiosqlite.IntegrityError:
        await db.rollback()
        return await _link_page(request, "The target account is already linked.")
    except aiosqlite.Error:
        await db.rollback()
        raise
    return await _link_page(request, "Account linked successfully.")


@router.get("/tools/linkAcc.php", response_class=HTMLResponse)
@router.post("/tools/linkAcc.php")
async def link_accounts_endpoint(request: Request):
    return await link_accounts(request)

