from __future__ import annotations


import asyncio
import http.client
import ipaddress
import html
import logging
import re
import socket
import ssl
from urllib.parse import unquote, urljoin, urlsplit

import aiosqlite
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from gdps.captcha import captcha_response_field, verify_captcha
from gdps.config import settings
from gdps.localization import localized

from gdps.client_ip import get_client_ip
router = APIRouter()
_MAX_AUDIO_BYTES = 25 * 1024 * 1024
_AUDIO_TYPES = ("audio/",)
_AUDIO_SUFFIXES = (".mp3", ".webm", ".mp4", ".wav", ".ogg", ".m4a", ".aac", ".flac")
logger = logging.getLogger("gdps.song_tools")


def _resolve_public(host: str, port: int) -> str | None:
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return None
    ips = {item[4][0] for item in addresses}
    if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
        return None
    return sorted(ips)[0]


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, ip: str, timeout: float):
        super().__init__(host, port, timeout=timeout)
        self._resolved_ip = ip

    def connect(self):
        self.sock = socket.create_connection(
            (self._resolved_ip, self.port), self.timeout, self.source_address
        )
        if self._tunnel_host:
            self._tunnel()


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, ip: str, timeout: float):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._resolved_ip = ip

    def connect(self):
        raw_socket = socket.create_connection(
            (self._resolved_ip, self.port), self.timeout, self.source_address
        )
        if self._tunnel_host:
            self.sock = raw_socket
            self._tunnel()
        self.sock = self._context.wrap_socket(raw_socket, server_hostname=self.host)


def _inspect_audio_url(url: str) -> tuple[float, str] | None:
    current_url = url.strip()
    for _ in range(6):
        if not current_url or re.search(r"[\\\x00-\x20\x7f]", current_url):
            return None
        try:
            parsed = urlsplit(current_url)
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
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        redirected = False
        for method in ("HEAD", "GET"):
            connection = connection_type(host, port, ip, timeout=5)
            try:
                connection.request(
                    method,
                    path,
                    headers={"Host": parsed.netloc, "User-Agent": "GDPS-Python/1.0"},
                )
                response = connection.getresponse()
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.getheader("Location")
                    if not location:
                        return None
                    current_url = urljoin(current_url, location)
                    redirected = True
                    break
                if method == "HEAD" and response.status in {405, 501}:
                    continue
                if response.status < 200 or response.status >= 300:
                    return None
                try:
                    size = int(response.getheader("Content-Length", "0"))
                except ValueError:
                    return None
                mime = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
                if method == "HEAD" and size <= 0:
                    continue
                if method == "GET":
                    if size > _MAX_AUDIO_BYTES:
                        return None
                    body = response.read(_MAX_AUDIO_BYTES + 1)
                    if len(body) > _MAX_AUDIO_BYTES:
                        return None
                    size = size or len(body)
                if size <= 0 or size > _MAX_AUDIO_BYTES:
                    return None
                return size / (1024 * 1024), mime
            except (OSError, ssl.SSLError, http.client.HTTPException):
                return None
            finally:
                connection.close()
        if not redirected:
            return None
    return None


def _clean_name(value: str, limit: int = 100) -> str:
    return " ".join(value.replace("\x00", "").split())[:limit]


def _song_name_from_url(url: str) -> str:
    path = unquote(urlsplit(url).path)
    name = path.rsplit("/", 1)[-1]
    for suffix in _AUDIO_SUFFIXES:
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)]
            break
    return _clean_name(name) or "Reuploaded song"


async def _add_song(
    db: aiosqlite.Connection,
    url: str,
    name: str,
    author: str,
    require_audio: bool = True,
) -> tuple[int | None, str]:
    url = url.strip()
    if url.startswith("https://www.dropbox.com/"):
        url = url.replace("https://www.dropbox.com/", "https://dl.dropboxusercontent.com/", 1)
    elif url.startswith("http://www.dropbox.com/"):
        url = url.replace("http://www.dropbox.com/", "https://dl.dropboxusercontent.com/", 1)
    url = re.sub(r"\?dl=[01]$", "", url)
    info = await asyncio.to_thread(_inspect_audio_url, url)
    if info is None:
        return None, "-2"
    size, mime = info
    if require_audio and not mime.startswith(_AUDIO_TYPES):
        return None, "-4"
    existing = await db.execute("SELECT ID FROM songs WHERE download=? LIMIT 1", (url,))
    row = await existing.fetchone()
    if row is not None:
        return None, "-3"
    try:
        cursor = await db.execute(
            """INSERT INTO songs (name, authorID, authorName, size, download, hash)
               VALUES (?, 9, ?, ?, ?, '')""",
            (_clean_name(name) or _song_name_from_url(url), _clean_name(author) or "Reupload",
             f"{size:.2f}", url),
        )
        await db.commit()
    except aiosqlite.Error:
        await db.rollback()
        raise
    return int(cursor.lastrowid), ""


def _captcha_widget() -> str:
    if settings.captcha_type == 1:
        return (
            "<script src='https://js.hcaptcha.com/1/api.js' async defer></script>"
            f"<div class='h-captcha' data-sitekey='{html.escape(settings.hcaptcha_site_key, quote=True)}'></div>"
        )
    if settings.captcha_type == 2:
        return (
            "<script src='https://challenges.cloudflare.com/turnstile/v0/api.js' async defer></script>"
            f"<div class='cf-turnstile' data-sitekey='{html.escape(settings.turnstile_site_key, quote=True)}'></div>"
        )
    if settings.captcha_type == 3:
        return (
            "<script src='https://www.google.com/recaptcha/api.js' async defer></script>"
            f"<div class='g-recaptcha' data-sitekey='{html.escape(settings.recaptcha_site_key, quote=True)}'></div>"
        )
    return ""


def _form() -> HTMLResponse:
    return HTMLResponse(
        f"<!doctype html><meta charset=utf-8><title>{html.escape(localized('songAdd'))}</title>"
        f"<h1>{html.escape(localized('songAdd'))}</h1><p>"
        "Direct audio and Dropbox links only; "
        "video-platform links are not accepted.</p>"
        f'<form method="post"><label>{html.escape(localized("songAddUrlFieldLabel"))}'
        f'<input name="songlink" placeholder="{html.escape(localized("songAddUrlFieldPlaceholder"), quote=True)}" required></label>'
        f"{_captcha_widget()}<button type=\"submit\">{html.escape(localized('reuploadBTN'))}</button></form>"
    )


async def _song_add(request: Request):
    if request.method == "GET":
        return _form()
    body = (await request.body()).decode("utf-8", errors="replace")
    from urllib.parse import parse_qs

    form = parse_qs(body, keep_blank_values=True)
    url = form.get("songlink", form.get("url", [""]))[0]
    response_field = captcha_response_field(settings) if settings.captcha_enabled else ""
    captcha_token = form.get(response_field, [""])[0] if response_field else ""
    try:
        captcha_valid = await verify_captcha(
            settings,
            captcha_token,
            get_client_ip(request),
        )
    except RuntimeError:
        logger.exception("Song reupload CAPTCHA verification failed")
        return PlainTextResponse("Captcha verification unavailable", status_code=503)
    if not captcha_valid:
        return PlainTextResponse("Invalid captcha response")
    song_id, error = await _add_song(request.state.db, url, _song_name_from_url(url), "Reupload")
    if error == "-2":
        return PlainTextResponse(localized("songAddError-2"))
    if error == "-3":
        return PlainTextResponse(localized("songAddError-3"))
    if error == "-4":
        return PlainTextResponse(localized("songAddError-4"))
    if song_id is None:
        return PlainTextResponse("Song upload failed.", status_code=500)
    return PlainTextResponse(f"Song reuploaded: {song_id}")


@router.get("/tools/songAdd.php")
@router.post("/tools/songAdd.php")
async def public_song_add(request: Request):
    return await _song_add(request)


@router.get("/dashboard/reupload/songAdd.php")
@router.post("/dashboard/reupload/songAdd.php")
async def dashboard_song_add(request: Request):
    return await _song_add(request)


@router.get("/tools/bot/songAddBot.php")
async def bot_song_add(request: Request, link: str = "", name: str = "", author: str = ""):
    song_id, error = await _add_song(request.state.db, link, name, author)
    messages = {
        "-2": "Invalid song URL.",
        "-3": "This song already exists in our database.",
        "-4": "The URL does not point to a valid audio file.",
    }
    if error:
        return PlainTextResponse(messages[error])
    return PlainTextResponse(str(song_id))

