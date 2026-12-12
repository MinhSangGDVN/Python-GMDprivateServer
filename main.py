from __future__ import annotations

import asyncio
import html
import logging
import secrets
import time
from contextlib import asynccontextmanager
from urllib.parse import parse_qs

import aiosqlite
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from starlette.datastructures import UploadFile
from starlette.middleware.sessions import SessionMiddleware


from gdps.client_ip import get_client_ip
from gdps.cloudflared import start_tunnel
from gdps.admin_tools_api import router as admin_tools_router
from gdps.bots_api import router as bots_router
from gdps.comments_api import router as comments_router
from gdps.config import ROOT, initialize_session_secret, settings
from gdps.control_api import router as control_router
from gdps.captcha import captcha_response_field, validate_captcha_settings, verify_captcha
from gdps.database import connect, connect_request
from gdps.dashboard_ui import (
    dashboard_page,
    reset_dashboard_context,
    set_dashboard_context,
    visible_dashboard_link,
)
from gdps.discord_api import router as discord_router
from gdps.game_auth import log_invalid_login_attempt, too_many_login_attempts
from gdps.level_api import router as level_router
from gdps.levelpacks_api import router as levelpacks_router
from gdps.level_search import router as level_search_router
from gdps.level_tools_api import router as level_tools_router
from gdps.level_reupload_api import router as level_reupload_router
from gdps.link_api import router as link_router
from gdps.localization import reset_request_language, set_request_language
from gdps.interactions_api import router as interactions_router
from gdps.migration import (
    HostKeyVerificationError,
    MySQLCredentials,
    SFTPCredentials,
    migrate,
)
from gdps.misc_api import router as misc_router
from gdps.maintenance_api import router as maintenance_router
from gdps.messages_api import router as messages_router
from gdps.permissions import has_permission
from gdps.scores_api import router as scores_router
from gdps.saves_api import router as saves_router
from gdps.self_update import update_from_core
from gdps.song_tools_api import router as song_tools_router
from gdps.social_api import router as social_router
from gdps.stats_api import router as stats_router
from gdps.security import hash_gjp2, hash_password, verify_password

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("gdps")
MAX_SQL_UPLOAD_BYTES = 50 * 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_captcha_settings(settings)
    db = await connect(settings.database_path)
    app.state.db = db
    app.state.cloudflared = None
    if settings.owner_account_id <= 0:
        logger.warning("Set OWNER_ACCOUNT_ID in %s to enable the owner control panel", ROOT / ".env")
    elif not await account_exists(db, settings.owner_account_id):
        logger.warning(
            "Configured owner account %s is not present in the database; import/register it first",
            settings.owner_account_id,
        )
    logger.info("SQLite database: %s", settings.database_path)
    logger.info("Configuration file: %s", ROOT / ".env")
    try:
        app.state.cloudflared = await start_tunnel(settings)
        yield
    finally:
        process = app.state.cloudflared
        if process is not None and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=10)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
        await db.close()


settings = initialize_session_secret(settings)
logger.info("SESSION_SECRET is ready; configuration file: %s", ROOT / ".env")
app = FastAPI(title=f"{settings.gdps_name} Python Server", version="0.2.0", lifespan=lifespan)
app.include_router(level_router)
app.include_router(admin_tools_router)
app.include_router(levelpacks_router)
app.include_router(interactions_router)
app.include_router(misc_router)
app.include_router(saves_router)
app.include_router(stats_router)
app.include_router(bots_router)
app.include_router(maintenance_router)
app.include_router(song_tools_router)
app.include_router(link_router)
app.include_router(level_reupload_router)
app.include_router(level_search_router)
app.include_router(level_tools_router)
app.include_router(discord_router)
app.include_router(social_router)
app.include_router(messages_router)
app.include_router(scores_router)
app.include_router(comments_router)
app.include_router(control_router)


@app.middleware("http")
async def sqlite_request_connection(request: Request, call_next):
    db = await connect_request(settings.database_path)
    request.state.db = db
    dashboard_values = {
        "authenticated": False,
        "is_admin": False,
        "can_manage_accounts": False,
        "can_manage_gauntlets": False,
        "can_moderate": False,
        "can_use_tools": False,
        "can_open_control": False,
        "can_create_packs": False,
        "can_create_quests": False,
        "can_ban_leaderboards": False,
    }
    path = request.url.path
    dashboard_route = (
        path.startswith(("/dashboard", "/control", "/tools/stats/"))
        or path in {
            "/tools",
            "/tools/",
            "/tools/index.php",
            "/tools/account/changePassword.php",
            "/tools/account/changeUsername.php",
            "/tools/leaderboardsBan.php",
            "/tools/leaderboardsUnban.php",
            "/tools/packCreate.php",
            "/tools/addQuests.php",
            "/tools/revertLikes.php",
        }
    )
    account_id = request.session.get("account_id") if dashboard_route else None
    if isinstance(account_id, int):
        cursor = await db.execute(
            "SELECT isActive, isAdmin FROM accounts WHERE accountID=?", (account_id,)
        )
        account = await cursor.fetchone()
        if account is not None and account["isActive"]:
            dashboard_values["authenticated"] = True
            is_owner = account_id == settings.owner_account_id and account_id > 0
            is_admin = bool(account["isAdmin"]) or is_owner
            dashboard_values["is_admin"] = is_admin
            dashboard_values["can_manage_accounts"] = is_admin
            dashboard_values["can_manage_gauntlets"] = await has_permission(
                db, account_id, "toolGauntletManage"
            )
            dashboard_values["can_create_packs"] = await has_permission(
                db, account_id, "toolPackcreate"
            )
            dashboard_values["can_create_quests"] = await has_permission(
                db, account_id, "toolQuestsCreate"
            )
            dashboard_values["can_ban_leaderboards"] = await has_permission(
                db, account_id, "toolLeaderboardsban"
            )
            dashboard_values["can_moderate"] = (
                dashboard_values["can_ban_leaderboards"]
                or await has_permission(db, account_id, "toolModactions")
            )
            dashboard_values["can_use_tools"] = (
                dashboard_values["can_create_packs"]
                or dashboard_values["can_create_quests"]
                or dashboard_values["can_ban_leaderboards"]
            )
            dashboard_values["can_open_control"] = is_admin or await is_moderator(
                db, account_id
            )
    context_token = set_dashboard_context(dashboard_values)
    try:
        return await call_next(request)
    finally:
        reset_dashboard_context(context_token)
        await db.close()


@app.middleware("http")
async def dashboard_language(request: Request, call_next):
    language_token = set_request_language(request.cookies.get("lang"))
    try:
        return await call_next(request)
    finally:
        reset_request_language(language_token)


app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret,
    same_site="lax",
    https_only=settings.session_cookie_secure,
)


async def account_exists(db: aiosqlite.Connection, account_id: int) -> bool:
    cursor = await db.execute("SELECT 1 FROM accounts WHERE accountID = ?", (account_id,))
    return await cursor.fetchone() is not None


async def current_account(request: Request) -> int | None:
    account_id = request.session.get("account_id")
    if not isinstance(account_id, int):
        return None
    return account_id


async def is_moderator(db: aiosqlite.Connection, account_id: int) -> bool:
    cursor = await db.execute(
        """SELECT 1 FROM admin_role_assignments a
           JOIN admin_roles r ON r.role_id = a.role_id
           WHERE a.account_id = ? AND r.role_name = 'moderator'""",
        (account_id,),
    )
    return await cursor.fetchone() is not None


def _form_value(form: dict[str, list[str]], key: str) -> str:
    return form.get(key, [""])[0]


async def _form(request: Request) -> dict[str, list[str]]:
    return parse_qs(
        (await request.body()).decode("utf-8", errors="replace"),
        keep_blank_values=True,
    )


def _page(title: str, body: str) -> HTMLResponse:
    return dashboard_page(title, body)


async def _csrf(request: Request) -> str:
    token = request.session.get("csrf_token")
    if not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        request.session["csrf_token"] = token
    return token


async def _valid_csrf(request: Request, form: dict[str, list[str]]) -> bool:
    expected = request.session.get("csrf_token")
    supplied = _form_value(form, "csrf_token")
    return isinstance(expected, str) and secrets.compare_digest(expected, supplied)


async def _authorized(request: Request, *, owner_only: bool = False) -> tuple[int | None, bool]:
    account_id = await current_account(request)
    if account_id is None:
        return None, False
    cursor = await request.state.db.execute(
        "SELECT isActive FROM accounts WHERE accountID = ?", (account_id,)
    )
    account = await cursor.fetchone()
    if account is None or not account["isActive"]:
        request.session.clear()
        return None, False
    is_owner = account_id == settings.owner_account_id and settings.owner_account_id > 0
    is_mod = await is_moderator(request.state.db, account_id)
    return account_id, is_owner or (is_mod and not owner_only)


async def _login_game_account(
    db: aiosqlite.Connection,
    username: str,
    password: str,
    gjp2: str,
    client_ip: str | None = None,
) -> tuple[int, int] | None:
    cursor = await db.execute(
        "SELECT accountID, userName, password, gjp2, isActive FROM accounts WHERE userName = ? COLLATE NOCASE",
        (username,),
    )
    account = await cursor.fetchone()
    if account is None:
        return None
    if await too_many_login_attempts(db, client_ip):
        return None
    if password:
        valid = verify_password(password, account["password"])
    elif gjp2:
        valid = verify_password(gjp2, account["gjp2"])
    else:
        valid = False
    if not valid:
        await log_invalid_login_attempt(db, int(account["accountID"]), client_ip)
        return None
    if not account["isActive"]:
        return None

    account_id = int(account["accountID"])
    cursor = await db.execute("SELECT userID FROM users WHERE extID = ?", (str(account_id),))
    user = await cursor.fetchone()
    if user is None:
        cursor = await db.execute(
            "INSERT INTO users (isRegistered, extID, userName) VALUES (1, ?, ?)",
            (str(account_id), account["userName"]),
        )
        user_id = int(cursor.lastrowid)
    else:
        user_id = int(user["userID"])
    await db.commit()
    return account_id, user_id


async def register_account(request: Request) -> PlainTextResponse:
    form = await _form(request)
    username = _form_value(form, "userName").strip()
    password = _form_value(form, "password")
    email = _form_value(form, "email").strip()
    if not username or not password:
        return PlainTextResponse("-1")
    if len(username) > 20:
        return PlainTextResponse("-4")
    db: aiosqlite.Connection = request.state.db
    try:
        await db.execute(
            """INSERT INTO accounts
               (userName, password, gjp2, email, isActive, registerDate)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                username,
                hash_password(password),
                hash_gjp2(password),
                email,
                int(settings.preactivate_accounts),
                int(time.time()),
            ),
        )
        await db.commit()
    except aiosqlite.IntegrityError:
        return PlainTextResponse("-2")
    return PlainTextResponse("1")


@app.post("/accounts/registerGJAccount.php")
async def register_gj_account(request: Request):
    return await register_account(request)


def _web_account_form(message: str = "") -> HTMLResponse:
    escaped_message = f"<p>{html.escape(message)}</p>" if message else ""
    body = (
        escaped_message
        + "<form method='post'>"
        "<label>Username <input name='username' maxlength='20' required></label><br>"
        "<label>Password <input type='password' name='password' maxlength='20' required></label><br>"
        "<label>Repeat password <input type='password' name='repeatpassword' maxlength='20' required></label><br>"
        "<label>Email <input type='email' name='email' maxlength='50' required></label><br>"
        "<label>Repeat email <input type='email' name='repeatemail' maxlength='50' required></label><br>"
        "<button type='submit'>Register</button></form>"
    )
    return _page("Register account", body)


@app.get("/tools/account/registerAccount.php", response_class=HTMLResponse)
@app.get("/dashboard/account/register.php", response_class=HTMLResponse)
@app.get("/dashboard/account/registerAccount.php", response_class=HTMLResponse)
async def register_account_page():
    return _web_account_form()


@app.post("/tools/account/registerAccount.php", response_class=HTMLResponse)
@app.post("/dashboard/account/register.php", response_class=HTMLResponse)
@app.post("/dashboard/account/registerAccount.php", response_class=HTMLResponse)
async def register_account_web(request: Request):
    form = await _form(request)
    username = _form_value(form, "username").strip()
    password = _form_value(form, "password")
    email = _form_value(form, "email").strip()
    if not all(
        (
            username,
            password,
            _form_value(form, "repeatpassword"),
            email,
            _form_value(form, "repeatemail"),
        )
    ):
        return _web_account_form("All fields are required.")
    if len(username) < 3:
        return _web_account_form("Username should be at least 3 characters.")
    if len(username) > 20 or len(password) > 72 or len(email) > 50:
        return _web_account_form("One or more fields exceed the supported length.")
    if len(password) < 6:
        return _web_account_form("Password should be at least 6 characters.")
    if password != _form_value(form, "repeatpassword"):
        return _web_account_form("Passwords do not match.")
    if email != _form_value(form, "repeatemail"):
        return _web_account_form("Emails do not match.")
    try:
        await request.state.db.execute(
            """INSERT INTO accounts
               (userName, password, gjp2, email, isActive, registerDate)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                username,
                hash_password(password),
                hash_gjp2(password),
                email,
                int(settings.preactivate_accounts),
                int(time.time()),
            ),
        )
        await request.state.db.commit()
    except aiosqlite.IntegrityError:
        return _web_account_form("Username already taken.")
    activation = (
        "No e-mail verification required; you can log in."
        if settings.preactivate_accounts
        else "Account registered. Activate it using the account activation page."
    )
    return _web_account_form("Account registered. " + activation)


def _activation_form() -> HTMLResponse:
    captcha = ""
    if settings.captcha_type == 1:
        captcha = (
            "<script src='https://js.hcaptcha.com/1/api.js' async defer></script>"
            f"<div class='h-captcha' data-sitekey='{html.escape(settings.hcaptcha_site_key, quote=True)}'></div>"
        )
    elif settings.captcha_type == 2:
        captcha = (
            "<script src='https://challenges.cloudflare.com/turnstile/v0/api.js' async defer></script>"
            f"<div class='cf-turnstile' data-sitekey='{html.escape(settings.turnstile_site_key, quote=True)}'></div>"
        )
    elif settings.captcha_type == 3:
        captcha = (
            "<script src='https://www.google.com/recaptcha/api.js' async defer></script>"
            f"<div class='g-recaptcha' data-sitekey='{html.escape(settings.recaptcha_site_key, quote=True)}'></div>"
        )
    body = (
        "<form method='post'>"
        "<label>Username <input name='userName' required></label><br>"
        "<label>Password <input type='password' name='password' required></label><br>"
        + captcha
        + "<button type='submit'>Activate</button></form>"
    )
    return _page("Activate account", body)


@app.get("/tools/account/activateAccount.php", response_class=HTMLResponse)
async def activate_account_page():
    return _activation_form()


@app.post("/tools/account/activateAccount.php")
async def activate_account(request: Request):
    form = await _form(request)
    username = _form_value(form, "userName").strip()
    password = _form_value(form, "password")
    if not username or not password:
        return _activation_form()
    remote_ip = get_client_ip(request)
    try:
        response_field = captcha_response_field(settings)
        captcha_token = _form_value(form, response_field) if response_field else ""
        captcha_valid = await verify_captcha(settings, captcha_token, remote_ip)
    except RuntimeError:
        logger.exception("hCaptcha verification failed")
        return PlainTextResponse("Captcha verification unavailable", status_code=503)
    if not captcha_valid:
        return PlainTextResponse("Invalid captcha response")
    cursor = await request.state.db.execute(
        "SELECT accountID, password, isActive FROM accounts WHERE userName = ? COLLATE NOCASE",
        (username,),
    )
    account = await cursor.fetchone()
    if account is None or not verify_password(password, account["password"]):
        return PlainTextResponse(
            "Invalid password or nonexistent account. <a href='activateAccount.php'>Try again</a>"
        )
    if account["isActive"]:
        return PlainTextResponse("Account is already activated.")
    await request.state.db.execute(
        "UPDATE accounts SET isActive = 1 WHERE accountID = ?", (account["accountID"],)
    )
    await request.state.db.commit()
    return PlainTextResponse("Account has been successfully activated.")


@app.post("/accounts/loginGJAccount.php")
async def login_gj_account(request: Request):
    form = await _form(request)
    result = await _login_game_account(
        request.state.db,
        _form_value(form, "userName"),
        _form_value(form, "password"),
        _form_value(form, "gjp2"),
        get_client_ip(request),
    )
    return PlainTextResponse(f"{result[0]},{result[1]}" if result else "-1")


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
async def root_page():
    return FileResponse(ROOT / "index.html", media_type="text/html")


@app.get("/logo.png")
async def server_logo():
    return FileResponse(ROOT / "logo.png", media_type="image/png")


@app.get("/control/login", response_class=HTMLResponse)
@app.get("/dashboard/login/login.php", response_class=HTMLResponse)
async def control_login_page(request: Request):
    csrf = await _csrf(request)
    return _page(
        "GDPS Control Panel Login",
        f"""<form method="post" action="/control/login">
        <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
        <label>Username <input name="userName" required maxlength="20"></label><br>
        <label>Password <input type="password" name="password" required></label><br>
        <button type="submit">Log in</button></form>""",
    )


@app.post("/control/login")
@app.post("/dashboard/login/login.php")
async def control_login(request: Request):
    form = await _form(request)
    if not await _valid_csrf(request, form):
        return _page("Login failed", "<p>Invalid session token. Reload the page and try again.</p>")
    username = _form_value(form, "userName").strip()
    password = _form_value(form, "password")
    result = await _login_game_account(
        request.state.db, username, password, "", get_client_ip(request)
    )
    if result is None:
        return _page("Login failed", "<p>Invalid account credentials.</p>")
    request.session.clear()
    request.session["account_id"] = result[0]
    request.session["csrf_token"] = secrets.token_urlsafe(32)
    return RedirectResponse("/control/", status_code=303)


@app.get("/control/", response_class=HTMLResponse)
async def control_panel(request: Request):
    account_id, authorized = await _authorized(request)
    if account_id is None:
        return RedirectResponse("/control/login", status_code=303)
    if not authorized:
        return _page("Access denied", "<p>This account has no control panel role.</p>")

    csrf = await _csrf(request)
    db: aiosqlite.Connection = request.state.db
    cursor = await db.execute(
        """SELECT a.accountID, a.userName,
                  EXISTS(SELECT 1 FROM admin_role_assignments ra
                         JOIN admin_roles r ON r.role_id = ra.role_id
                         WHERE ra.account_id = a.accountID AND r.role_name = 'moderator') AS moderator
           FROM accounts a ORDER BY a.accountID LIMIT 500"""
    )
    rows = await cursor.fetchall()
    listing = "".join(
        f"<tr><td>{int(row['accountID'])}</td><td>{html.escape(row['userName'])}</td>"
        f"<td>{'Moderator' if row['moderator'] else ''}</td></tr>"
        for row in rows
    )
    owner_controls = ""
    if account_id == settings.owner_account_id:
        owner_controls = f"""
        <h2>Assign moderator role</h2>
        <form method="post" action="/control/roles">
          <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
          <label>Account ID <input type="number" min="1" name="account_id" required></label>
          <button name="operation" value="assign">Assign</button>
          <button name="operation" value="remove">Remove</button>
        </form>
        <h2>Legacy data migration</h2>
        <p class="warning"><strong>Warning:</strong> This imports the selected database and
        overwrites matching levels, account saves, songs, and SFX from the old server. A SQLite
        backup is created before database replacement. SFTP must be able to access the old server's
        files. Open this page over HTTPS.</p>
        <form method="post" action="/control/migrate" enctype="multipart/form-data">
          <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
          <label><input type="checkbox" name="import_database" value="1" checked>
          Migrate database</label>
          <h3>Database source</h3>
          <p>Upload a Quick export SQL file from phpMyAdmin, or leave it empty and enter MySQL login details.</p>
          <label>phpMyAdmin .sql file <input type="file" name="sql_file" accept=".sql"></label>
          <p>MySQL connection (only needed when no SQL file is uploaded)</p>
          <label>Host <input name="mysql_host" autocomplete="off"></label>
          <label>Port <input name="mysql_port" type="number" min="1" max="65535" value="3306"></label>
          <label>Database <input name="mysql_database" autocomplete="off"></label>
          <label>Username <input name="mysql_user" autocomplete="username"></label>
          <label>Password <input name="mysql_password" type="password" autocomplete="new-password"></label>
          <h3>Old server files</h3>
          <label><input type="checkbox" name="import_files" value="1" checked>
          Migrate levels, account saves, songs, and SFX from SFTP</label>
          <label>SFTP host <input name="sftp_host" autocomplete="off"></label>
          <label>SFTP port <input name="sftp_port" type="number" min="1" max="65535" value="22"></label>
          <label>SFTP username <input name="sftp_user" autocomplete="username"></label>
          <label>SFTP password <input name="sftp_password" type="password" autocomplete="new-password"></label>
          <label>SFTP host key fingerprint
            <input name="sftp_fingerprint" placeholder="SHA256:..." autocomplete="off">
          </label>
          <p>Files are searched in the SFTP home, public_html, htdocs, www, or httpdocs directory.
          Uncheck either migration option to migrate only the other part. Database migration does not
          require SFTP, and file migration does not require MySQL credentials.</p>
          <p>For an unknown host, compare the fingerprint shown after the first attempt with your
          hosting provider before entering it here.</p>
          <label>Type OVERWRITE to proceed <input name="confirmation" required></label>
          <button type="submit">Migrate selected data</button>
        </form>
        <h2>Update code from core</h2>
        <p class="warning">This downloads the latest master branch and overwrites matching code files.
        Server data, logs, and .env files are preserved. Restart the server after updating.</p>
        <form method="post" action="/control/update">
          <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
          <label>Type UPDATE to proceed <input name="confirmation" required></label>
          <button type="submit">Pull latest code</button>
        </form>"""
        if settings.allow_raw_sql:
            owner_controls += f"""
            <h2>Raw SQLite command</h2>
            <p class="warning">Raw SQL is enabled in configuration. Commands can permanently alter
            or delete server data.</p>
            <form method="post" action="/control/sql">
              <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
              <textarea name="sql" rows="5" cols="80" required></textarea><br>
              <label>Type EXECUTE <input name="confirmation" required></label>
              <button type="submit">Execute</button>
            </form>"""

    return _page(
        "GDPS Control Panel",
        f"""<p>Signed in as account {account_id}. <a href="/control/dashboard">Dashboard</a> |
        <a href="/control/moderation">Moderation</a> |
        <a href="/control/logout">Log out</a></p>
        {owner_controls}<h2>Accounts</h2>
        <table><thead><tr><th>ID</th><th>Username</th><th>Role</th></tr></thead>
        <tbody>{listing}</tbody></table>""",
    )


@app.post("/control/roles")
async def update_role(request: Request):
    account_id, authorized = await _authorized(request, owner_only=True)
    if not authorized or account_id != settings.owner_account_id:
        return _page("Access denied", "<p>Only the configured owner may assign roles.</p>")
    form = await _form(request)
    if not await _valid_csrf(request, form):
        return _page("Request rejected", "<p>Invalid session token.</p>")
    try:
        target_id = int(_form_value(form, "account_id"))
    except ValueError:
        return _page("Request rejected", "<p>Account ID must be an integer.</p>")
    db: aiosqlite.Connection = request.state.db
    if not await account_exists(db, target_id):
        return _page("Request rejected", "<p>Account does not exist.</p>")
    operation = _form_value(form, "operation")
    cursor = await db.execute("SELECT role_id FROM admin_roles WHERE role_name = 'moderator'")
    role = await cursor.fetchone()
    if role is None:
        raise RuntimeError("The moderator role was not initialized")
    if operation == "assign":
        await db.execute(
            "INSERT OR IGNORE INTO admin_role_assignments (account_id, role_id) VALUES (?, ?)",
            (target_id, int(role["role_id"])),
        )
    elif operation == "remove":
        await db.execute(
            "DELETE FROM admin_role_assignments WHERE account_id = ? AND role_id = ?",
            (target_id, int(role["role_id"])),
        )
    else:
        return _page("Request rejected", "<p>Unknown role operation.</p>")
    await db.execute(
        "INSERT INTO panel_audit (account_id, action, created_at) VALUES (?, ?, ?)",
        (account_id, f"{operation}_moderator:{target_id}", int(time.time())),
    )
    await db.commit()
    return RedirectResponse("/control/", status_code=303)


@app.post("/control/migrate")
async def migrate_legacy(request: Request):
    account_id, authorized = await _authorized(request, owner_only=True)
    if not authorized or account_id != settings.owner_account_id:
        return _page("Access denied", "<p>Only the configured owner may migrate data.</p>")
    if request.url.scheme != "https":
        return _page(
            "Migration unavailable",
            "<p>Use an HTTPS connection to submit migration data or credentials.</p>",
        )
    content_length = request.headers.get("content-length", "")
    if (
        not content_length.isdigit()
        or int(content_length) > MAX_SQL_UPLOAD_BYTES + 2 * 1024 * 1024
    ):
        return _page("Migration cancelled", "<p>The upload must be under 50 MiB.</p>")
    async with request.form(max_files=1, max_fields=30, max_part_size=1024 * 1024) as submitted:
        upload = submitted.get("sql_file")
        form = {
            key: [value]
            for key, value in submitted.multi_items()
            if isinstance(value, str)
        }
        sql_dump = None
        if isinstance(upload, UploadFile) and upload.filename:
            if not upload.filename.lower().endswith(".sql"):
                return _page(
                    "Migration cancelled",
                    "<p>Choose a .sql file exported from phpMyAdmin.</p>",
                )
            sql_dump = await upload.read(MAX_SQL_UPLOAD_BYTES + 1)
            if len(sql_dump) > MAX_SQL_UPLOAD_BYTES:
                return _page("Migration cancelled", "<p>The SQL file exceeds the 50 MiB limit.</p>")
    if not await _valid_csrf(request, form):
        return _page("Request rejected", "<p>Invalid session token.</p>")
    if _form_value(form, "confirmation") != "OVERWRITE":
        return _page("Migration cancelled", "<p>Enter OVERWRITE exactly to confirm migration.</p>")
    import_database = _form_value(form, "import_database") == "1"
    import_files = _form_value(form, "import_files") == "1"
    if not import_database and not import_files:
        return _page("Migration cancelled", "<p>Select database migration, file migration, or both.</p>")
    mysql = None
    sftp = None
    if import_database and sql_dump is None:
        try:
            mysql_port = int(_form_value(form, "mysql_port"))
        except ValueError:
            return _page("Migration cancelled", "<p>Enter a valid MySQL port.</p>")
        if not 1 <= mysql_port <= 65535:
            return _page(
                "Migration cancelled",
                "<p>The MySQL port must be between 1 and 65535.</p>",
            )
        mysql = MySQLCredentials(
            host=_form_value(form, "mysql_host").strip(),
            port=mysql_port,
            user=_form_value(form, "mysql_user").strip(),
            password=_form_value(form, "mysql_password"),
            database=_form_value(form, "mysql_database").strip(),
        )
    if import_files:
        try:
            sftp_port = int(_form_value(form, "sftp_port"))
        except ValueError:
            return _page("Migration cancelled", "<p>Enter a valid SFTP port.</p>")
        if not 1 <= sftp_port <= 65535:
            return _page(
                "Migration cancelled",
                "<p>The SFTP port must be between 1 and 65535.</p>",
            )
        sftp = SFTPCredentials(
            host=_form_value(form, "sftp_host").strip(),
            port=sftp_port,
            user=_form_value(form, "sftp_user").strip(),
            password=_form_value(form, "sftp_password"),
            host_key_fingerprint=_form_value(form, "sftp_fingerprint").strip(),
        )
    try:
        counts = await migrate(
            mysql,
            sftp,
            settings.database_path,
            ROOT,
            sql_dump=sql_dump,
            import_database=import_database,
            import_files=import_files,
        )
    except HostKeyVerificationError as error:
        logger.warning(
            "SFTP host key verification failed; presented fingerprint: %s",
            error.fingerprint,
        )
        message = (
            "The SFTP host key did not match the fingerprint provided."
            if error.mismatch
            else "The SFTP host key is not yet trusted."
        )
        return _page(
            "Verify SFTP host",
            f"<p>{message} Presented fingerprint: "
            f"<code>{html.escape(error.fingerprint)}</code>.</p>"
            "<p>Verify it with your hosting provider, then enter it in the SFTP host key "
            "fingerprint field and retry. Do not trust an unverified fingerprint.</p>",
        )
    except Exception as error:
        logger.exception("Legacy data migration failed")
        if sql_dump is not None and isinstance(error, ValueError):
            return _page(
                "SQL import failed",
                f"<p>{html.escape(str(error))}</p>"
                "<p>Use a phpMyAdmin Quick export including structure and data.</p>",
            )
        return _page(
            "Migration failed",
            "<p>The migration failed. The error was logged; review server logs and the pre-migration backup.</p>",
        )
    results = []
    if import_database:
        results.append(f"Imported {counts['rows']} database rows.")
    if import_files:
        results.append(f"Copied {counts['files']} asset files.")
    return _page("Migration complete", f"<p>{html.escape(' '.join(results))}</p>")


@app.post("/control/update")
async def update_from_core_route(request: Request):
    account_id, authorized = await _authorized(request, owner_only=True)
    if not authorized or account_id != settings.owner_account_id:
        return _page("Access denied", "<p>Only the configured owner may update server code.</p>")
    form = await _form(request)
    if not await _valid_csrf(request, form):
        return _page("Request rejected", "<p>Invalid session token.</p>")
    if _form_value(form, "confirmation") != "UPDATE":
        return _page("Update cancelled", "<p>Enter UPDATE exactly to confirm.</p>")
    try:
        updated_files = await asyncio.to_thread(update_from_core, ROOT)
    except Exception:
        logger.exception("Core code update failed")
        return _page(
            "Update failed",
            "<p>The code update failed. The error was logged; review server logs.</p>",
        )
    await request.state.db.execute(
        "INSERT INTO panel_audit (account_id, action, created_at) VALUES (?, ?, ?)",
        (account_id, f"update_from_core:{updated_files}", int(time.time())),
    )
    await request.state.db.commit()
    logger.info("Owner account %s updated %s files from core", account_id, updated_files)
    return _page(
        "Core update complete",
        f"<p>Updated {updated_files} file(s). Restart the server to load the new code.</p>",
    )


@app.post("/control/sql")
async def raw_sql(request: Request):
    if not settings.allow_raw_sql:
        return PlainTextResponse("Raw SQL is disabled in configuration", status_code=404)
    account_id, authorized = await _authorized(request, owner_only=True)
    if not authorized or account_id != settings.owner_account_id:
        return _page("Access denied", "<p>Only the configured owner may execute raw SQL.</p>")
    form = await _form(request)
    if not await _valid_csrf(request, form) or _form_value(form, "confirmation") != "EXECUTE":
        return _page("Request rejected", "<p>Invalid confirmation or session token.</p>")
    statement = _form_value(form, "sql").strip()
    if not statement:
        return _page("Request rejected", "<p>SQL command cannot be empty.</p>")
    try:
        cursor = await request.state.db.execute(statement)
        result = await cursor.fetchmany(100) if cursor.description else []
        await request.state.db.commit()
    except aiosqlite.Error as exc:
        logger.warning("Owner raw SQL command failed: %s", exc)
        return _page("SQL failed", f"<pre>{html.escape(str(exc))}</pre>")
    rendered = html.escape(repr([tuple(row) for row in result]))
    return _page("SQL executed", f"<p>Rows affected: {cursor.rowcount}</p><pre>{rendered}</pre>")


@app.get("/control/logout")
async def control_logout(request: Request):
    request.session.clear()
    return RedirectResponse("/control/login", status_code=303)


@app.get("/dashboard/login/logout.php", response_class=HTMLResponse)
async def dashboard_logout_page(request: Request):
    csrf = await _csrf(request)
    return _page(
        "Log out",
        "<section class='panel'><p>End this dashboard session?</p>"
        "<form method='post' action='/dashboard/login/logout.php'>"
        f"<input type='hidden' name='csrf_token' value='{html.escape(csrf)}'>"
        "<button type='submit'>Log out</button></form></section>",
    )


@app.post("/dashboard/login/logout.php")
async def dashboard_logout(request: Request):
    form = await _form(request)
    if not await _valid_csrf(request, form):
        return HTMLResponse("Invalid session token.", status_code=403)
    request.session.clear()
    return RedirectResponse("/dashboard/login/login.php", status_code=303)


@app.get("/dashboard/lang/switchLang.php")
async def dashboard_switch_language(request: Request, lang: str = ""):
    allowed = {
        "CS", "DE", "EE", "EN", "EO", "ES", "GR", "HR", "ID", "IT", "PT",
        "RU", "TH", "TR", "TEST",
    }
    language = lang.upper()
    if language not in allowed:
        return RedirectResponse("/dashboard/", status_code=303)
    response = RedirectResponse("/dashboard/", status_code=303)
    response.set_cookie("lang", language, max_age=2_147_483_647, path="/")
    return response


@app.get("/dashboard/errors/404.php", response_class=HTMLResponse)
async def dashboard_not_found_page():
    return dashboard_page(
        "Not found",
        "<section class='panel'><p>The requested dashboard page was not found.</p></section>",
        status_code=404,
    )


@app.get("/dashboard/errors/418.php", response_class=HTMLResponse)
async def dashboard_teapot_page():
    return dashboard_page(
        "Error 418",
        "<section class='panel'><p>This server is a teapot.</p></section>",
        status_code=418,
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=settings.server_port, reload=False)
