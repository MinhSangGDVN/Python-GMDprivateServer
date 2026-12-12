from __future__ import annotations

from contextvars import ContextVar

from gdps.locales import LOCALES

_language: ContextVar[str] = ContextVar("gdps_dashboard_language", default="EN")
SUPPORTED_LANGUAGES = tuple(sorted(LOCALES))


def normalize_language(value: str | None) -> str:
    if not isinstance(value, str) or not value.isascii() or not value.isalpha():
        return "EN"
    language = value.upper()
    return language if language in LOCALES or language == "TEST" else "EN"


def set_request_language(value: str | None):
    return _language.set(normalize_language(value))


def reset_request_language(token) -> None:
    _language.reset(token)


def localized(key: str, *values: object, language: str | None = None) -> str:
    selected = normalize_language(language) if language is not None else _language.get()
    if selected == "TEST":
        result = f"lnf:{key}"
    else:
        result = LOCALES.get(selected, LOCALES["EN"]).get(key, f"lnf:{key}")
    if values:
        return result % values
    return result
