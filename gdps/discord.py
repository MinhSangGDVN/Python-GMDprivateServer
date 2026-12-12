from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request

from .config import Settings

API_ROOT = "https://discord.com/api/v10"
USER_AGENT = "GMDprivateServer-Python/0.2"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _request(token: str, method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        API_ROOT + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bot {token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        opener = urllib.request.build_opener(_NoRedirect)
        with opener.open(request, timeout=10) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Discord API returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError("Discord API request failed") from exc
    if not isinstance(result, dict):
        raise RuntimeError("Discord API returned an unexpected response")
    return result


def _require_token(settings: Settings) -> str:
    if not settings.discord_bot_token:
        raise RuntimeError("DISCORD_ENABLED requires DISCORD_BOT_TOKEN")
    return settings.discord_bot_token


async def get_discord_username(settings: Settings, discord_id: str) -> str:
    token = _require_token(settings)
    user = await asyncio.to_thread(_request, token, "GET", f"/users/{discord_id}")
    username = user.get("username")
    discriminator = user.get("discriminator", "0")
    if not isinstance(username, str) or not username:
        raise RuntimeError("Discord API did not return a username")
    return f"{username}#{discriminator}"


async def send_discord_message(settings: Settings, discord_id: str, message: str) -> None:
    token = _require_token(settings)
    channel = await asyncio.to_thread(
        _request, token, "POST", "/users/@me/channels", {"recipient_id": discord_id}
    )
    channel_id = channel.get("id")
    if not isinstance(channel_id, str) or not channel_id.isdigit():
        raise RuntimeError("Discord API did not return a DM channel")
    await asyncio.to_thread(
        _request, token, "POST", f"/channels/{channel_id}/messages", {"content": message}
    )
