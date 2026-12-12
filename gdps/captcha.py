from __future__ import annotations

import asyncio
import json
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .config import Settings

_PROVIDERS = {
    1: (
        "hCaptcha",
        "https://api.hcaptcha.com/siteverify",
        "HCAPTCHA_SITE_KEY",
        "HCAPTCHA_SECRET",
        "h-captcha-response",
    ),
    2: (
        "Turnstile",
        "https://challenges.cloudflare.com/turnstile/v0/siteverify",
        "TURNSTILE_SITE_KEY",
        "TURNSTILE_SECRET",
        "cf-turnstile-response",
    ),
    3: (
        "reCAPTCHA",
        "https://www.google.com/recaptcha/api/siteverify",
        "RECAPTCHA_SITE_KEY",
        "RECAPTCHA_SECRET",
        "g-recaptcha-response",
    ),
}


def _provider_config(settings: Settings) -> tuple[str, str, str, str, str] | None:
    if settings.captcha_type == 0:
        return None
    try:
        name, url, site_key_field, secret_field, response_field = _PROVIDERS[
            settings.captcha_type
        ]
    except KeyError as exc:
        raise RuntimeError("CAPTCHA_TYPE must be between 0 and 3") from exc
    site_key = getattr(settings, site_key_field.lower())
    secret = getattr(settings, secret_field.lower())
    if not site_key or not secret:
        raise RuntimeError(
            f"CAPTCHA_TYPE={settings.captcha_type} requires "
            f"{site_key_field} and {secret_field}"
        )
    return name, url, site_key, secret, response_field


def validate_captcha_settings(settings: Settings) -> None:
    _provider_config(settings)


def captcha_response_field(settings: Settings) -> str | None:
    provider = _provider_config(settings)
    return provider[4] if provider else None


def _verify(
    provider_name: str,
    verify_url: str,
    secret: str,
    response: str,
    remote_ip: str | None,
) -> bool:
    data = {"secret": secret, "response": response}
    if remote_ip:
        data["remoteip"] = remote_ip
    request = Request(
        verify_url,
        data=urlencode(data).encode("ascii"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as result:
            payload = json.loads(result.read(64 * 1024))
    except (OSError, URLError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"{provider_name} verification request failed") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("success"), bool):
        raise RuntimeError(f"{provider_name} returned an invalid verification response")
    return payload["success"]


async def verify_captcha(
    settings: Settings, response: str, remote_ip: str | None = None
) -> bool:
    provider = _provider_config(settings)
    if provider is None:
        return True
    name, url, _site_key, secret, _response_field = provider
    if not response:
        return False
    return await asyncio.to_thread(_verify, name, url, secret, response, remote_ip)
