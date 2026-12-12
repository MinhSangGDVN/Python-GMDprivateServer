from __future__ import annotations

import os
import platform
import secrets
import tempfile
from dataclasses import dataclass
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values, load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

_DEFAULT_CLOUDFLARED_VERSION = "2026.12.0"
_CLOUDFLARED_CHECKSUM_ENV = {
    ("Linux", "x86_64"): "CLOUDFLARED_SHA256_LINUX_AMD64",
    ("Linux", "aarch64"): "CLOUDFLARED_SHA256_LINUX_ARM64",
    ("Darwin", "x86_64"): "CLOUDFLARED_SHA256_DARWIN_AMD64",
    ("Darwin", "arm64"): "CLOUDFLARED_SHA256_DARWIN_ARM64",
    ("Windows", "amd64"): "CLOUDFLARED_SHA256_WINDOWS_AMD64",
    ("Windows", "x86_64"): "CLOUDFLARED_SHA256_WINDOWS_AMD64",
}
_DEFAULT_CLOUDFLARED_CHECKSUMS = {
    "CLOUDFLARED_SHA256_LINUX_AMD64": (
        "55a73f40dfac9bee4a3bde83d8e8ff9364ba35816c4921adca949dc4fb9ba3ef"
    ),
    "CLOUDFLARED_SHA256_LINUX_ARM64": (
        "113022beb797eb4bb1fa4a32f451aac7ea013dbfad1a55ee22b59c424bf2d373"
    ),
    "CLOUDFLARED_SHA256_DARWIN_AMD64": (
        "09d1bf18ac1659e14d008e4111be2e312b0227173ace39f96219c8e1fa3bf5a7"
    ),
    "CLOUDFLARED_SHA256_DARWIN_ARM64": (
        "898c3fbb9660b56c1badc03e9cb978e9c503c206dc9ce611126da681de726d60"
    ),
    "CLOUDFLARED_SHA256_WINDOWS_AMD64": (
        "d0e5ea55d46d0d28e5b55029f5a960b08751594634eb75e43652aeeb0082bcba"
    ),
}


def _bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _path(name: str, default: str) -> Path:
    value = Path(os.getenv(name, default)).expanduser()
    return value if value.is_absolute() else ROOT / value


def _integer(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc


def _port(name: str, default: int) -> int:
    value = _integer(name, default)
    if not 1 <= value <= 65535:
        raise RuntimeError(f"{name} must be between 1 and 65535")
    return value


def _integer_list(name: str, default: str) -> tuple[int, ...]:
    try:
        return tuple(int(item.strip()) for item in os.getenv(name, default).split(",") if item.strip())
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a comma-separated list of integers") from exc


def _https_url(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an absolute HTTPS URL") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or any(character.isspace() for character in value)
    ):
        raise RuntimeError(f"{name} must be an absolute HTTPS URL")
    return value


@dataclass(frozen=True)
class Settings:
    database_path: Path
    gdps_name: str
    gdps_download_android_url: str
    gdps_download_ios_url: str
    gdps_download_windows_url: str
    gdps_download_macos_url: str
    gdps_download_geode_url: str
    owner_account_id: int
    session_secret: str
    session_cookie_secure: bool
    allow_raw_sql: bool
    gdps_cron_token: str
    cloudflared_enabled: bool
    cloudflared_token: str
    cloudflared_version: str
    cloudflared_sha256: str
    cloudflared_path: Path
    server_port: int
    migration_source_path: Path | None
    mysql_host: str
    mysql_port: int
    mysql_user: str
    mysql_password: str
    mysql_database: str
    discord_enabled: bool
    discord_secret: str
    discord_bot_token: str
    session_grants: bool
    unregistered_submissions: bool
    preactivate_accounts: bool
    captcha_type: int
    hcaptcha_site_key: str
    hcaptcha_secret: str
    turnstile_site_key: str
    turnstile_secret: str
    recaptcha_site_key: str
    recaptcha_secret: str
    chest1_min_orbs: int
    chest1_max_orbs: int
    chest1_min_diamonds: int
    chest1_max_diamonds: int
    chest1_items: tuple[int, ...]
    chest1_min_keys: int
    chest1_max_keys: int
    chest2_min_orbs: int
    chest2_max_orbs: int
    chest2_min_diamonds: int
    chest2_max_diamonds: int
    chest2_items: tuple[int, ...]
    chest2_min_keys: int
    chest2_max_keys: int
    chest1_wait: int
    chest2_wait: int
    reupload_user_id: int
    reupload_account_id: int
    top_artists_redirect: bool

    @property
    def captcha_enabled(self) -> bool:
        return self.captcha_type != 0

    @property
    def download_links(self) -> tuple[tuple[str, str, str], ...]:
        return (
            ("Android", self.gdps_download_android_url, "GDPS_DOWNLOAD_ANDROID_URL"),
            ("iOS", self.gdps_download_ios_url, "GDPS_DOWNLOAD_IOS_URL"),
            ("Windows", self.gdps_download_windows_url, "GDPS_DOWNLOAD_WINDOWS_URL"),
            ("macOS", self.gdps_download_macos_url, "GDPS_DOWNLOAD_MACOS_URL"),
            ("Geode", self.gdps_download_geode_url, "GDPS_DOWNLOAD_GEODE_URL"),
        )


def load_settings() -> Settings:
    owner_id = _integer("OWNER_ACCOUNT_ID", 0)
    mysql_port = _integer("MIGRATION_MYSQL_PORT", 3306)
    migration_path = os.getenv("MIGRATION_SOURCE_PATH", "").strip()
    platform_checksum_env = _CLOUDFLARED_CHECKSUM_ENV.get(
        (platform.system(), platform.machine().lower())
    )
    captcha_type_text = os.getenv("CAPTCHA_TYPE", "").strip()
    captcha_type = (
        _integer("CAPTCHA_TYPE", 0)
        if captcha_type_text
        else (1 if _bool("ENABLE_CAPTCHA") else 0)
    )
    if captcha_type not in (0, 1, 2, 3):
        raise RuntimeError(
            "CAPTCHA_TYPE must be 0 (off), 1 (hCaptcha), 2 (Turnstile), or 3 (reCAPTCHA)"
        )
    cloudflared_version = os.getenv(
        "CLOUDFLARED_VERSION", _DEFAULT_CLOUDFLARED_VERSION
    ).strip().removeprefix("v")
    cloudflared_sha256 = (
        os.getenv(platform_checksum_env, "").strip() if platform_checksum_env else ""
    ) or os.getenv("CLOUDFLARED_SHA256", "").strip()
    if not cloudflared_sha256 and cloudflared_version == _DEFAULT_CLOUDFLARED_VERSION:
        cloudflared_sha256 = _DEFAULT_CLOUDFLARED_CHECKSUMS.get(
            platform_checksum_env or "", ""
        )
    return Settings(
        database_path=_path("DATABASE_PATH", "data/gdps.sqlite3"),
        gdps_name=os.getenv("GDPS_NAME", "GDPS").strip() or "GDPS",
        gdps_download_android_url=_https_url("GDPS_DOWNLOAD_ANDROID_URL"),
        gdps_download_ios_url=_https_url("GDPS_DOWNLOAD_IOS_URL"),
        gdps_download_windows_url=_https_url("GDPS_DOWNLOAD_WINDOWS_URL"),
        gdps_download_macos_url=_https_url("GDPS_DOWNLOAD_MACOS_URL"),
        gdps_download_geode_url=_https_url("GDPS_DOWNLOAD_GEODE_URL"),
        owner_account_id=owner_id,
        session_secret=os.getenv("SESSION_SECRET", ""),
        session_cookie_secure=_bool("SESSION_COOKIE_SECURE", False),
        allow_raw_sql=_bool("ALLOW_RAW_SQL"),
        gdps_cron_token=os.getenv("GDPS_CRON_TOKEN", "").strip(),
        cloudflared_enabled=_bool("CLOUDFLARED_ENABLED"),
        cloudflared_token=os.getenv("CLOUDFLARED_TOKEN", "").strip(),
        cloudflared_version=cloudflared_version,
        cloudflared_sha256=cloudflared_sha256.lower(),
        cloudflared_path=_path("CLOUDFLARED_PATH", "data/bin/cloudflared"),
        server_port=_port("SERVER_PORT", 8080),
        migration_source_path=(
            Path(migration_path).expanduser().resolve() if migration_path else None
        ),
        mysql_host=os.getenv("MIGRATION_MYSQL_HOST", "127.0.0.1"),
        mysql_port=mysql_port,
        mysql_user=os.getenv("MIGRATION_MYSQL_USER", ""),
        mysql_password=os.getenv("MIGRATION_MYSQL_PASSWORD", ""),
        mysql_database=os.getenv("MIGRATION_MYSQL_DATABASE", ""),
        discord_enabled=_bool("DISCORD_ENABLED"),
        discord_secret=os.getenv("DISCORD_SECRET", ""),
        discord_bot_token=os.getenv("DISCORD_BOT_TOKEN", ""),
        session_grants=_bool("SESSION_GRANTS", True),
        unregistered_submissions=_bool("UNREGISTERED_SUBMISSIONS"),
        preactivate_accounts=_bool("PREACTIVATE_ACCOUNTS", True),
        captcha_type=captcha_type,
        hcaptcha_site_key=os.getenv("HCAPTCHA_SITE_KEY", ""),
        hcaptcha_secret=os.getenv("HCAPTCHA_SECRET", ""),
        turnstile_site_key=os.getenv("TURNSTILE_SITE_KEY", ""),
        turnstile_secret=os.getenv("TURNSTILE_SECRET", ""),
        recaptcha_site_key=os.getenv("RECAPTCHA_SITE_KEY", ""),
        recaptcha_secret=os.getenv("RECAPTCHA_SECRET", ""),
        chest1_min_orbs=_integer("CHEST1_MIN_ORBS", 200),
        chest1_max_orbs=_integer("CHEST1_MAX_ORBS", 400),
        chest1_min_diamonds=_integer("CHEST1_MIN_DIAMONDS", 2),
        chest1_max_diamonds=_integer("CHEST1_MAX_DIAMONDS", 10),
        chest1_items=_integer_list("CHEST1_ITEMS", "1,2,3,4,5,6,10,11,12,13,14"),
        chest1_min_keys=_integer("CHEST1_MIN_KEYS", 1),
        chest1_max_keys=_integer("CHEST1_MAX_KEYS", 6),
        chest2_min_orbs=_integer("CHEST2_MIN_ORBS", 2000),
        chest2_max_orbs=_integer("CHEST2_MAX_ORBS", 4000),
        chest2_min_diamonds=_integer("CHEST2_MIN_DIAMONDS", 20),
        chest2_max_diamonds=_integer("CHEST2_MAX_DIAMONDS", 100),
        chest2_items=_integer_list("CHEST2_ITEMS", "1,2,3,4,5,6,10,11,12,13,14"),
        chest2_min_keys=_integer("CHEST2_MIN_KEYS", 1),
        chest2_max_keys=_integer("CHEST2_MAX_KEYS", 6),
        chest1_wait=_integer("CHEST1_WAIT", 3600),
        chest2_wait=_integer("CHEST2_WAIT", 14400),
        reupload_user_id=_integer("REUPLOAD_USER_ID", 71),
        reupload_account_id=_integer("REUPLOAD_ACCOUNT_ID", 71),
        top_artists_redirect=_bool("TOP_ARTISTS_REDIRECT"),
    )


settings = load_settings()


def initialize_session_secret(current: Settings) -> Settings:
    config_path = ROOT / ".env"
    configured_secret = dotenv_values(config_path).get("SESSION_SECRET") if config_path.exists() else None
    config_has_placeholder = isinstance(configured_secret, str) and (
        not configured_secret.strip()
        or configured_secret.strip().lower().startswith("replace-with")
    )
    value = current.session_secret.strip()
    value_is_valid = bool(value) and len(value) >= 32 and not value.lower().startswith("replace-with")
    if value_is_valid and not config_has_placeholder:
        return current

    try:
        import fcntl

        lock_path = ROOT / ".env.lock"
        lock_file = lock_path.open("a+")
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
    except ImportError:
        lock_file = None

    try:
        configured_secret = (
            dotenv_values(config_path).get("SESSION_SECRET") if config_path.exists() else None
        )
        if (
            isinstance(configured_secret, str)
            and len(configured_secret.strip()) >= 32
            and not configured_secret.strip().lower().startswith("replace-with")
        ):
            generated = configured_secret.strip()
        else:
            generated = secrets.token_urlsafe(24)
            if len(generated) != 32:
                raise RuntimeError("Unable to generate a 32-character SESSION_SECRET")

            lines = (
                config_path.read_text(encoding="utf-8").splitlines()
                if config_path.exists()
                else []
            )
            updated: list[str] = []
            replaced = False
            for line in lines:
                key, separator, _ = line.partition("=")
                normalized_key = key.strip().removeprefix("export").strip()
                if separator and normalized_key == "SESSION_SECRET":
                    if not replaced:
                        updated.append(f"SESSION_SECRET={generated}")
                        replaced = True
                else:
                    updated.append(line)
            if not replaced:
                updated.append(f"SESSION_SECRET={generated}")

            fd, temporary_name = tempfile.mkstemp(prefix=".env-", dir=ROOT)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as config_file:
                    config_file.write("\n".join(updated) + "\n")
                os.chmod(temporary_name, 0o600)
                os.replace(temporary_name, config_path)
            finally:
                if os.path.exists(temporary_name):
                    os.unlink(temporary_name)
    finally:
        if lock_file is not None:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            lock_file.close()

    os.environ["SESSION_SECRET"] = generated
    return replace(current, session_secret=generated)
