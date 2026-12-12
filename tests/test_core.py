import asyncio
import unittest
import base64
import hmac
import sqlite3
import hashlib
import io
import os
import stat
import tarfile
import tempfile
import time
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import aiosqlite

from gdps.database import connect
from gdps.client_ip import get_client_ip
from gdps.config import ROOT, initialize_session_secret, load_settings, settings
from gdps.cloudflared import _download_verified, start_tunnel
from gdps.captcha import (
    _verify,
    captcha_response_field,
    validate_captcha_settings,
    verify_captcha,
)
from gdps.migration import (
    HostKeyVerificationError,
    MySQLCredentials,
    SFTPCredentials,
    _PinnedHostKeyPolicy,
    _copy_database,
    _copy_sql_dump,
    _download_tree,
    _run_migration,
    _stage_assets,
    _webroot,
)
from gdps.self_update import _apply_archive, update_from_core
from gdps.geometry_dash import gen_multi, gen_solo, gen_solo2, xor_cipher
from gdps.security import hash_gjp2, hash_password, verify_password
from gdps.legacy_helpers import (
    gen_seed2_no_xor,
    get_audio_track,
    get_demon_difficulty,
    get_diff_from_name,
    get_diff_from_stars,
    get_difficulty,
    get_game_version,
    get_gauntlet_name,
    get_length,
    ip_in_range,
    make_time,
)
from gdps.localization import localized, normalize_language
from gdps.locales import LOCALES
from starlette.requests import Request


def _defuse_fixture(password, plaintext):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    def hkdf(secret, salt, info):
        pseudorandom_key = hmac.new(salt, secret, hashlib.sha256).digest()
        return hmac.new(pseudorandom_key, info + b"\x01", hashlib.sha256).digest()

    def encrypt(message, secret, salt, iv, password_secret):
        if password_secret:
            secret = hashlib.pbkdf2_hmac(
                "sha256", hashlib.sha256(secret).digest(), salt, 100000, 32
            )
        authentication_key = hkdf(
            secret, salt, b"DefusePHP|V2|KeyForAuthentication"
        )
        encryption_key = hkdf(secret, salt, b"DefusePHP|V2|KeyForEncryption")
        encryptor = Cipher(algorithms.AES(encryption_key), modes.CTR(iv)).encryptor()
        encrypted = encryptor.update(message) + encryptor.finalize()
        body = bytes.fromhex("def50200") + salt + iv + encrypted
        return body + hmac.new(authentication_key, body, hashlib.sha256).digest()

    def checksummed(header, payload):
        body = header + payload
        return (body + hashlib.sha256(body).digest()).hex()

    key = b"k" * 32
    encoded_key = checksummed(bytes.fromhex("def00000"), key).encode("ascii")
    protected = encrypt(
        encoded_key,
        hashlib.sha256(password.encode()).digest(),
        b"p" * 32,
        b"i" * 16,
        True,
    )
    encrypted_save = encrypt(
        plaintext, key, b"s" * 32, b"v" * 16, False
    ).hex()
    protected_key = checksummed(bytes.fromhex("def10000"), protected)
    return encrypted_save, protected_key


class PasswordTests(unittest.TestCase):
    def test_password_hash_round_trip_and_php_bcrypt_prefix(self):
        stored = hash_password("a-test-password")
        self.assertTrue(verify_password("a-test-password", stored))
        self.assertFalse(verify_password("wrong-password", stored))
        self.assertTrue(verify_password("a-test-password", stored.replace("$2b$", "$2y$", 1)))

    def test_gjp2_hash_uses_legacy_salt_derivation(self):
        stored = hash_gjp2("password")
        import hashlib

        derived = hashlib.sha1(b"passwordmI29fmAnxgTs").hexdigest()
        self.assertTrue(verify_password(derived, stored))

    def test_geometry_dash_hash_and_xor_helpers(self):
        sample = "abc"
        self.assertEqual(
            gen_solo(sample),
            hashlib.sha1(b"abcxI25fpAapCQg").hexdigest(),
        )
        self.assertEqual(
            gen_solo2("1,2,3"),
            hashlib.sha1(b"1,2,3xI25fpAapCQg").hexdigest(),
        )
        self.assertEqual(
            gen_multi([(123, 5, 2)]),
            hashlib.sha1(b"1352xI25fpAapCQg").hexdigest(),
        )
        plain = b"level-data"
        self.assertEqual(xor_cipher(xor_cipher(plain, 26364), 26364), plain)

    def test_default_session_secret_is_replaced_and_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            config_root = Path(directory)
            (config_root / ".env").write_text(
                "OWNER_ACCOUNT_ID=17\nSESSION_SECRET=replace-with...\n",
                encoding="utf-8",
            )
            with patch("gdps.config.ROOT", config_root), patch.dict(
                os.environ, {"SESSION_SECRET": "replace-with..."}
            ):
                initialized = initialize_session_secret(
                    replace(settings, session_secret="replace-with...")
                )
            saved = (config_root / ".env").read_text(encoding="utf-8")
            secret = initialized.session_secret
            self.assertEqual(len(secret), 32)
            self.assertNotIn("replace-with", saved)
            self.assertIn(f"SESSION_SECRET={secret}", saved)
            self.assertIn("OWNER_ACCOUNT_ID=17", saved)

    def test_environment_settings_include_legacy_security_and_chests(self):
        environment = {
            "GDPS_NAME": "Test Server",
            "GDPS_DOWNLOAD_ANDROID_URL": "https://downloads.example.test/android.apk",
            "CAPTCHA_TYPE": "1",
            "HCAPTCHA_SITE_KEY": "site-key",
            "HCAPTCHA_SECRET": "secret",
            "SESSION_GRANTS": "false",
            "UNREGISTERED_SUBMISSIONS": "true",
            "PREACTIVATE_ACCOUNTS": "false",
            "CHEST1_ITEMS": "2,4,6",
            "CLOUDFLARED_VERSION": "2026.12.0",
            "CLOUDFLARED_SHA256_LINUX_AMD64": "a" * 64,
            "CLOUDFLARED_PATH": "data/bin/cloudflared",
            "SERVER_PORT": "9000",
        }
        with patch.dict(os.environ, environment):
            configured = load_settings()
        self.assertEqual(configured.gdps_name, "Test Server")
        self.assertEqual(
            configured.download_links[0],
            (
                "Android",
                "https://downloads.example.test/android.apk",
                "GDPS_DOWNLOAD_ANDROID_URL",
            ),
        )
        self.assertEqual(configured.captcha_type, 1)
        self.assertEqual(configured.hcaptcha_site_key, "site-key")
        self.assertFalse(configured.session_grants)
        self.assertTrue(configured.unregistered_submissions)
        self.assertFalse(configured.preactivate_accounts)
        self.assertEqual(configured.chest1_items, (2, 4, 6))
        self.assertEqual(configured.cloudflared_version, "2026.12.0")
        self.assertEqual(configured.cloudflared_sha256, "a" * 64)
        self.assertEqual(configured.cloudflared_path, ROOT / "data/bin/cloudflared")
        self.assertEqual(configured.server_port, 9000)
        example = (ROOT / ".env.example").read_text(encoding="utf-8")
        self.assertIn("SERVER_PORT=8080\n", example)
        self.assertIn("CLOUDFLARED_PATH=data/bin/cloudflared\n", example)
        self.assertNotIn("CLOUDFLARED_PATH=data/bin/clou\n", example)

    def test_pinned_cloudflared_checksum_and_default_server_port(self):
        with patch.dict(os.environ, {}, clear=True):
            configured = load_settings()
        self.assertEqual(
            configured.cloudflared_sha256,
            "55a73f40dfac9bee4a3bde83d8e8ff9364ba35816c4921adca949dc4fb9ba3ef",
        )
        self.assertEqual(configured.server_port, 8080)

    def test_server_port_must_be_valid(self):
        for port in ("0", "65536", "not-a-port"):
            with self.subTest(port=port), patch.dict(
                os.environ, {"SERVER_PORT": port}, clear=True
            ):
                with self.assertRaisesRegex(RuntimeError, "SERVER_PORT"):
                    load_settings()

    def test_download_urls_require_https(self):
        with patch.dict(
            os.environ,
            {"GDPS_DOWNLOAD_ANDROID_URL": "http://downloads.example.test/android.apk"},
            clear=True,
        ):
            with self.assertRaisesRegex(
                RuntimeError, "GDPS_DOWNLOAD_ANDROID_URL must be an absolute HTTPS URL"
            ):
                load_settings()

    def test_enable_captcha_remains_a_fallback_when_type_is_unset(self):
        with patch.dict(os.environ, {"ENABLE_CAPTCHA": "true"}, clear=True):
            configured = load_settings()
        self.assertEqual(configured.captcha_type, 1)


class LegacyHelperTests(unittest.TestCase):
    def test_main_library_helpers_keep_geometry_dash_values(self):
        self.assertEqual(get_audio_track(0), "Stereo Madness by ForeverBound")
        self.assertEqual(get_audio_track(999), "Unknown by DJVI")
        self.assertEqual(get_difficulty(30, 0, 0), "Hard")
        self.assertEqual(get_difficulty(10, 1, 1), "Auto")
        self.assertEqual(get_demon_difficulty(6), "Extreme")
        self.assertEqual(get_diff_from_name("Demon"), (50, 1, 0))
        self.assertEqual(get_diff_from_stars(5)["diff"], 30)
        self.assertEqual(get_length(5), "Platformer")
        self.assertEqual(get_game_version(11), "1.8")
        self.assertEqual(get_game_version(22), 2.2)
        self.assertEqual(get_gauntlet_name(1), "Fire")
        self.assertEqual(make_time(61), "1 minute")

    def test_ip_in_range_supports_legacy_ipv4_and_ipv6_formats(self):
        self.assertTrue(ip_in_range("192.0.2.14", "192.0.2.*"))
        self.assertTrue(ip_in_range("192.0.2.14", "192.0.2/24"))
        self.assertTrue(ip_in_range("192.0.2.14", "192.0.2.1/255.255.255.0"))
        self.assertTrue(ip_in_range("192.0.2.14", "192.0.2.1-192.0.2.20"))
        self.assertTrue(ip_in_range("2001:db8::1", "2001:db8::/32"))
        self.assertFalse(ip_in_range("192.0.3.14", "192.0.2.*"))
        self.assertFalse(ip_in_range("not-an-ip", "192.0.2.0/24"))

    def test_locale_data_and_php_test_language_fallback(self):
        self.assertEqual(len(LOCALES), 14)
        self.assertIn("homeNavbar", LOCALES["EN"])
        self.assertEqual(localized("homeNavbar", language="RU"), "Домой")
        self.assertEqual(localized("missing", language="TEST"), "lnf:missing")
        self.assertEqual(normalize_language("not-a-locale"), "EN")

    def test_client_ip_only_trusts_cloudflare_and_loopback_proxies(self):
        def request(client_ip, headers):
            return Request(
                {
                    "type": "http",
                    "http_version": "1.1",
                    "method": "GET",
                    "scheme": "http",
                    "path": "/",
                    "raw_path": b"/",
                    "query_string": b"",
                    "headers": [(key.encode(), value.encode()) for key, value in headers.items()],
                    "client": (client_ip, 1234),
                    "server": ("localhost", 80),
                }
            )

        self.assertEqual(
            get_client_ip(
                request("173.245.48.1", {"cf-connecting-ip": "203.0.113.8"})
            ),
            "203.0.113.8",
        )
        self.assertEqual(
            get_client_ip(
                request("127.0.0.1", {"x-forwarded-for": "192.0.2.1, 198.51.100.2"})
            ),
            "198.51.100.2",
        )
        self.assertEqual(
            get_client_ip(
                request("198.51.100.3", {"x-forwarded-for": "203.0.113.8"})
            ),
            "198.51.100.3",
        )
        self.assertEqual(
            get_client_ip(
                request("::1", {"x-forwarded-for": "203.0.113.8"})
            ),
            "::1",
        )

    def test_external_song_discovery_parses_only_matching_song_ids(self):
        from unittest.mock import patch

        from gdps.misc_api import (
            _discover_song,
            _fixed_song_request,
            _newgrounds_song,
            _song_fields,
        )

        response = (
            "1~|~123~|~2~|~Track~|~3~|~9~|~4~|~Artist~|~5~|~4.20"
            "~|~6~|~~|~10~|~https://audio.example/track.mp3"
            "~|~7~|~~|~8~|~1"
        )
        self.assertEqual(
            _song_fields(response, 123),
            ("Track", "9", "Artist", "4.20", "https://audio.example/track.mp3"),
        )
        self.assertIsNone(_song_fields(response, 124))
        with self.assertRaisesRegex(ValueError, "host is not allowed"):
            _fixed_song_request("attacker.example", "/audio")

        with patch("gdps.misc_api._fixed_song_request", return_value=response):
            self.assertEqual(
                _discover_song(123),
                ("Track", "9", "Artist", "4.20", "https://audio.example/track.mp3"),
            )
        with patch(
            "gdps.misc_api._fixed_song_request",
            return_value=(
                '<title>Song Name - Newgrounds.com</title>'
                '{"url":"https:\\/\\/audio.ngfiles.com\\/track.mp3",'
                '"artist":"Song Artist"}'
            ),
        ):
            self.assertEqual(
                _newgrounds_song(123),
                (
                    "Song Name",
                    "1234",
                    "Song Artist",
                    "6.69",
                    "https://audio.ngfiles.com/track.mp3",
                ),
            )


class CaptchaTests(unittest.TestCase):
    def test_provider_verification_uses_fixed_https_endpoints(self):
        import asyncio

        providers = (
            (1, "hcaptcha_site_key", "hcaptcha_secret", "h-captcha-response",
             "https://api.hcaptcha.com/siteverify", "hCaptcha"),
            (2, "turnstile_site_key", "turnstile_secret", "cf-turnstile-response",
             "https://challenges.cloudflare.com/turnstile/v0/siteverify", "Turnstile"),
            (3, "recaptcha_site_key", "recaptcha_secret", "g-recaptcha-response",
             "https://www.google.com/recaptcha/api/siteverify", "reCAPTCHA"),
        )
        for captcha_type, site_field, secret_field, response_field, endpoint, name in providers:
            configured = replace(
                settings,
                captcha_type=captcha_type,
                **{site_field: "site-key", secret_field: "secret"},
            )
            validate_captcha_settings(configured)
            self.assertEqual(captcha_response_field(configured), response_field)
            with patch("gdps.captcha._verify", return_value=True) as verify:
                self.assertTrue(
                    asyncio.run(verify_captcha(configured, "captcha-response", "127.0.0.1"))
                )
                verify.assert_called_once_with(
                    name, endpoint, "secret", "captcha-response", "127.0.0.1"
                )
            with self.subTest(provider=name), patch(
                "gdps.captcha.urlopen", return_value=io.BytesIO(b'{"success":true}')
            ) as fetch:
                self.assertTrue(_verify(name, endpoint, "secret", "captcha-response", "127.0.0.1"))
                request = fetch.call_args.args[0]
                self.assertEqual(request.full_url, endpoint)
                self.assertIn(b"secret=secret", request.data)
                self.assertIn(b"remoteip=127.0.0.1", request.data)

    def test_off_disables_verification(self):
        import asyncio

        configured = replace(settings, captcha_type=0)
        self.assertTrue(asyncio.run(verify_captcha(configured, "")))

    def test_selected_captcha_requires_its_site_key_and_secret(self):
        import asyncio

        configured = replace(
            settings,
            captcha_type=2,
            turnstile_site_key="site-key",
            turnstile_secret="",
        )
        with self.assertRaisesRegex(RuntimeError, "TURNSTILE_SITE_KEY and TURNSTILE_SECRET"):
            asyncio.run(verify_captcha(configured, "response"))

    def test_unknown_captcha_type_is_rejected(self):
        configured = replace(settings, captcha_type=4)
        with self.assertRaisesRegex(RuntimeError, "CAPTCHA_TYPE must be between 0 and 3"):
            validate_captcha_settings(configured)


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_downloads_page_shows_links_and_admin_configuration_hint(self):
        from gdps.control_api import dashboard_downloads
        from gdps.dashboard_ui import reset_dashboard_context, set_dashboard_context

        configured = replace(
            settings,
            gdps_download_android_url="https://downloads.example.test/android.apk",
        )
        admin_token = set_dashboard_context(
            {
                "authenticated": True,
                "is_admin": True,
                "can_manage_accounts": True,
                "can_manage_gauntlets": False,
                "can_moderate": False,
                "can_use_tools": False,
                "can_open_control": False,
            }
        )
        try:
            with patch("gdps.control_api.settings", configured):
                response = await dashboard_downloads()
            self.assertIn(b"https://downloads.example.test/android.apk", response.body)
            self.assertIn(b"GDPS_DOWNLOAD_IOS_URL", response.body)
        finally:
            reset_dashboard_context(admin_token)

        guest_token = set_dashboard_context({"authenticated": False, "is_admin": False})
        try:
            with patch("gdps.control_api.settings", configured):
                response = await dashboard_downloads()
            self.assertNotIn(b"GDPS_DOWNLOAD_IOS_URL", response.body)
        finally:
            reset_dashboard_context(guest_token)

    async def test_dashboard_navigation_tracks_login_and_admin_permissions(self):
        from gdps.dashboard_ui import dashboard_page, reset_dashboard_context, set_dashboard_context

        guest_token = set_dashboard_context(
            {
                "authenticated": False,
                "can_manage_accounts": False,
                "can_manage_gauntlets": False,
                "can_moderate": False,
                "can_use_tools": False,
                "can_open_control": False,
            }
        )
        try:
            response = dashboard_page("Overview", "")
            self.assertIn(b"/dashboard/account/register.php", response.body)
            self.assertIn(b"/dashboard/login/login.php", response.body)
            self.assertNotIn(b"/dashboard/gauntlets/manage", response.body)
        finally:
            reset_dashboard_context(guest_token)

        admin_token = set_dashboard_context(
            {
                "authenticated": True,
                "can_manage_accounts": True,
                "can_manage_gauntlets": True,
                "can_moderate": True,
                "can_use_tools": True,
                "can_open_control": True,
            }
        )
        try:
            response = dashboard_page("Overview", "")
            self.assertNotIn(b"/dashboard/account/register.php", response.body)
            self.assertNotIn(b"/dashboard/login/login.php", response.body)
            self.assertIn(b"/control/logout", response.body)
            self.assertIn(b"/dashboard/gauntlets/manage", response.body)
            self.assertIn(b"/logo.png", response.body)
        finally:
            reset_dashboard_context(admin_token)

    async def _request(self, db, values):
        from starlette.requests import Request
        from urllib.parse import urlencode

        body = urlencode(values).encode()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/",
            "raw_path": b"/",
            "query_string": b"",
            "headers": [(b"content-type", b"application/x-www-form-urlencoded")],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
            "state": {"db": db},
            "session": {},
        }

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        return Request(scope, receive)

    @staticmethod
    def _gjp2(password):
        import hashlib

        return hashlib.sha1((password + "mI29fmAnxgTs").encode()).hexdigest()

    async def test_level_search_resolves_signed_numeric_ids(self):
        import tempfile
        from pathlib import Path

        from gdps.level_search import get_levels

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.execute(
                    """INSERT INTO levels (levelID, gameVersion, levelName, userID)
                       VALUES (-12, 21, 'Negative ID level', 0)"""
                )
                await db.commit()
                response = await get_levels(
                    await self._request(
                        db, {"type": "0", "str": "-12", "gameVersion": "21"}
                    )
                )
                self.assertIn(b"1:-12:2:Negative ID level", response.body)
                self.assertIn(b"#1:0:10#", response.body)

                response = await get_levels(
                    await self._request(
                        db,
                        {"type": "0", "str": "-2147483649", "gameVersion": "21"},
                    )
                )
                self.assertEqual(response.body, b"-1")
            finally:
                await db.close()

    async def test_level_upload_and_download_preserve_level_string(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from gdps.level_api import download_level, upload_level

        level_string = "1,1,2,3;1,4,5,6:7|8~9)"
        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.execute(
                    """INSERT INTO accounts (accountID, userName, password, gjp2)
                       VALUES (77, 'LevelUploader', ?, ?)""",
                    (
                        hash_password("level-password"),
                        hash_gjp2("level-password"),
                    ),
                )
                await db.commit()
                upload_request = await self._request(
                    db,
                    {
                        "accountID": "77",
                        "gjp2": self._gjp2("level-password"),
                        "gameVersion": "22",
                        "levelName": "Raw payload",
                        "levelString": level_string,
                    },
                )
                levels_path = Path(directory) / "levels"
                with patch("gdps.level_api.LEVELS_PATH", levels_path):
                    upload_response = await upload_level(upload_request)
                    self.assertNotEqual(upload_response.body, b"-1")

                    download_response = await download_level(
                        await self._request(
                            db,
                            {
                                "levelID": upload_response.body.decode(),
                                "gameVersion": "22",
                            },
                        )
                    )

                payload = download_response.body.decode().split("#", 1)[0]
                self.assertIn(f":4:{level_string}:5:", payload)
            finally:
                await db.close()

    async def test_2209_level_download_includes_date_fields_for_binary_51(self):
        import tempfile
        from pathlib import Path

        from gdps.level_api import download_level

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.execute(
                    """INSERT INTO levels
                       (levelID, levelName, levelString, uploadDate, updateDate)
                       VALUES (8801, '2209 dates', 'level-data', 1710000000, 1710000123)"""
                )
                await db.commit()
                response = await download_level(
                    await self._request(
                        db,
                        {
                            "levelID": "8801",
                            "gameVersion": "22",
                            "binaryVersion": "51",
                        },
                    )
                )
                self.assertIn(b":62:1710000000:63:1710000123#", response.body)

                legacy_response = await download_level(
                    await self._request(
                        db,
                        {
                            "levelID": "8801",
                            "gameVersion": "22",
                            "binaryVersion": "50",
                        },
                    )
                )
                self.assertNotIn(b":62:", legacy_response.body)
            finally:
                await db.close()

    async def test_download_rejects_level_without_stored_data(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from gdps.level_api import download_level

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.execute(
                    "INSERT INTO levels (levelID, levelName) VALUES (8802, 'Missing data')"
                )
                await db.commit()
                with patch("gdps.level_api.LEVELS_PATH", Path(directory) / "levels"):
                    with self.assertLogs("gdps.level_api", level="ERROR"):
                        response = await download_level(
                            await self._request(db, {"levelID": "8802", "gameVersion": "22"})
                        )
                self.assertEqual(response.body, b"-1")
            finally:
                await db.close()

    async def test_download_logs_payload_file_without_level_database_row(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from gdps.level_api import download_level

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                levels_path = Path(directory) / "levels"
                levels_path.mkdir()
                (levels_path / "8806").write_text("level-data", encoding="utf-8")
                with patch("gdps.level_api.LEVELS_PATH", levels_path):
                    with self.assertLogs("gdps.level_api", level="ERROR") as logged:
                        response = await download_level(
                            await self._request(db, {"levelID": "8806", "gameVersion": "22"})
                        )

                self.assertEqual(response.body, b"-1")
                self.assertIn("no matching levels database row", logged.output[0])
            finally:
                await db.close()

    async def test_2209_download_unwraps_gzip_base64_level_files(self):
        import base64
        import gzip
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from gdps.level_api import download_level
        from gdps.geometry_dash import gen_solo

        raw_level = "kS38,1_140_2_140_3_142"
        stored_file = base64.urlsafe_b64encode(gzip.compress(raw_level.encode())).decode()
        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.execute(
                    "INSERT INTO levels (levelID, levelName) VALUES (8803, 'Gzip data')"
                )
                await db.commit()
                levels_path = Path(directory) / "levels"
                levels_path.mkdir()
                (levels_path / "8803").write_text(stored_file, encoding="utf-8")
                with patch("gdps.level_api.LEVELS_PATH", levels_path):
                    response = await download_level(
                        await self._request(
                            db,
                            {
                                "levelID": "8803",
                                "gameVersion": "22",
                                "binaryVersion": "51",
                            },
                        )
                    )

                response_text = response.body.decode()
                fields, hashes = response_text.split("#", 1)
                parts = fields.split(":")
                level_start = parts.index("4") + 1
                level_end = parts.index("5", level_start)
                level_wire = ":".join(parts[level_start:level_end])
                self.assertEqual(level_wire, raw_level)
                self.assertEqual(hashes.split("#", 1)[0], gen_solo(raw_level))
            finally:
                await db.close()

    async def test_download_accepts_binary_gzip_and_falls_back_to_database_copy(self):
        import gzip
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from gdps.level_api import download_level

        raw_level = "kS38,1_140_2_140_3_142"
        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.executemany(
                    """INSERT INTO levels (levelID, levelName, levelString)
                       VALUES (?, ?, ?)""",
                    (
                        (8804, "Binary gzip", ""),
                        (8805, "Database fallback", raw_level),
                    ),
                )
                await db.commit()
                levels_path = Path(directory) / "levels"
                levels_path.mkdir()
                (levels_path / "8804").write_bytes(gzip.compress(raw_level.encode("utf-8")))
                (levels_path / "8805").write_bytes(b"")

                with patch("gdps.level_api.LEVELS_PATH", levels_path):
                    binary_response = await download_level(
                        await self._request(db, {"levelID": "8804", "gameVersion": "22"})
                    )
                    fallback_response = await download_level(
                        await self._request(db, {"levelID": "8805", "gameVersion": "22"})
                    )

                for response in (binary_response, fallback_response):
                    self.assertIn(f":4:{raw_level}:5:".encode(), response.body)
            finally:
                await db.close()

    async def test_song_info_discovers_and_caches_missing_songs(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from gdps.misc_api import get_song_info

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                with patch(
                    "gdps.misc_api._discover_song",
                    return_value=(
                        "Discovered track",
                        "1234",
                        "Artist",
                        "6.69",
                        "https://audio.example/track.mp3",
                    ),
                ) as discover:
                    response = await get_song_info(
                        await self._request(db, {"songID": "7654321"})
                    )
                self.assertIn(b"1~|~7654321~|~2~|~Discovered track", response.body)
                self.assertTrue(response.body.endswith(b"8~|~1"))
                self.assertIn(b"https://audio.example/track.mp3", response.body)
                discover.assert_called_once_with(7654321)

                response = await get_song_info(
                    await self._request(db, {"songID": "7654321"})
                )
                self.assertTrue(response.body.endswith(b"8~|~0"))
                self.assertIn(b"https%3A%2F%2Faudio.example%2Ftrack.mp3", response.body)

                with patch("gdps.misc_api._discover_song", return_value=None):
                    response = await get_song_info(
                        await self._request(db, {"songID": "7654322"})
                    )
                self.assertEqual(response.body, b"-1")
            finally:
                await db.close()

    async def test_login_failures_are_rate_limited_by_client_ip(self):
        from gdps.game_auth import log_invalid_login_attempt, too_many_login_attempts

        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                now = int(time.time())
                await db.executemany(
                    "INSERT INTO actions (type, value, timestamp, value2) VALUES (6, ?, ?, ?)",
                    [("17", now, "192.0.2.17")] * 7,
                )
                await db.commit()
                self.assertFalse(await too_many_login_attempts(db, "192.0.2.17"))
                self.assertFalse(await too_many_login_attempts(db, "192.0.2.18"))

                await log_invalid_login_attempt(db, 17, "192.0.2.17")
                self.assertTrue(await too_many_login_attempts(db, "192.0.2.17"))
                self.assertFalse(await too_many_login_attempts(db, None))
            finally:
                await db.close()

    async def test_game_authentication_logs_and_limits_bad_gjp2_attempts(self):
        import tempfile
        from pathlib import Path

        from gdps.game_auth import authenticated_account

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.execute(
                    """INSERT INTO accounts (accountID, userName, password, gjp2)
                       VALUES (44, 'RateLimited', ?, ?)""",
                    (hash_password("valid-password"), hash_password("valid-gjp2")),
                )
                await db.commit()
                bad_credentials = {"accountID": ["44"], "gjp2": ["invalid"]}
                for _ in range(8):
                    self.assertIsNone(
                        await authenticated_account(db, bad_credentials, "192.0.2.44")
                    )
                self.assertIsNone(
                    await authenticated_account(db, bad_credentials, "192.0.2.44")
                )
                cursor = await db.execute(
                    "SELECT COUNT(*) FROM actions WHERE type=6 AND value2='192.0.2.44'"
                )
                self.assertEqual((await cursor.fetchone())[0], 8)
            finally:
                await db.close()

    async def test_moderator_ip_permission_allows_free_level_copy(self):
        import tempfile
        from pathlib import Path

        from gdps.level_api import download_level
        from gdps.permissions import has_ip_permission

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.execute(
                    "INSERT INTO modipperms (categoryID, actionFreeCopy) VALUES (3, 1)"
                )
                await db.execute(
                    """INSERT INTO modips (ID, IP, isMod, accountID, modipCategory)
                       VALUES (1, '198.51.100.27', 1, 17, 3)"""
                )
                await db.execute(
                    """INSERT INTO levels (levelID, levelName, password, levelString)
                       VALUES (987654321, 'Copy-protected', 1234, 'level-data')"""
                )
                await db.commit()
                self.assertTrue(
                    await has_ip_permission(db, "198.51.100.27", "actionFreeCopy")
                )
                self.assertFalse(
                    await has_ip_permission(db, "198.51.100.28", "actionFreeCopy")
                )

                request = await self._request(
                    db,
                    {
                        "levelID": "987654321",
                        "gameVersion": "21",
                        "inc": "1",
                    },
                )
                request.scope["client"] = ("198.51.100.27", 12345)
                response = await download_level(request)
                payload = response.body.decode().split("#", 1)[0].split(":")
                password_field = payload[payload.index("27") + 1]
                expected_password = base64.b64encode(xor_cipher(b"1", 26364)).decode()
                self.assertEqual(password_field, expected_password)
                expected_check = "0,0,0,987654321,0,0,1,0"
                self.assertIn(f"#{gen_solo2(expected_check)}", response.body.decode())

                cursor = await db.execute(
                    "SELECT downloads FROM levels WHERE levelID=987654321"
                )
                self.assertEqual((await cursor.fetchone())[0], 301)
            finally:
                await db.close()

    async def test_sync_account_decrypts_defuse_protected_save(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from gdps.defuse_crypto import decrypt_defuse_save
        from gdps.saves_api import sync_account

        password = "legacy-save-password"
        plaintext = b"save-payload;local-levels"
        ciphertext, protected_key = _defuse_fixture(password, plaintext)
        self.assertEqual(
            decrypt_defuse_save(ciphertext, protected_key, password), plaintext
        )
        with self.assertRaisesRegex(ValueError, "authentication failed"):
            decrypt_defuse_save(ciphertext, protected_key, "wrong-password")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "accounts"
            save_path = root / "55"
            key_path = root / "keys" / "55"
            save_path.parent.mkdir(parents=True)
            key_path.parent.mkdir(parents=True)
            save_path.write_text(ciphertext, encoding="ascii")
            key_path.write_text(protected_key, encoding="ascii")
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.execute(
                    "INSERT INTO accounts (accountID, userName, password) VALUES (55, 'Legacy', ?)",
                    (hash_password(password),),
                )
                await db.commit()
                request = await self._request(
                    db, {"accountID": "55", "password": password}
                )
                with patch("gdps.saves_api.ACCOUNT_DATA_PATH", root):
                    response = await sync_account(request)
                self.assertEqual(response.body, plaintext + b";21;30;a;a")
                self.assertEqual(save_path.read_bytes(), plaintext)
                self.assertEqual(key_path.read_bytes(), b"")
            finally:
                await db.close()

    async def test_initial_schema_and_case_insensitive_account_names(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.execute(
                    "INSERT INTO accounts (userName, password) VALUES ('Owner', 'hash')"
                )
                await db.commit()
                with self.assertRaises(aiosqlite.IntegrityError):
                    await db.execute(
                        "INSERT INTO accounts (userName, password) VALUES ('owner', 'hash')"
                    )
                cursor = await db.execute(
                    "SELECT role_name FROM admin_roles WHERE role_name = 'moderator'"
                )
                self.assertIsNotNone(await cursor.fetchone())
                cursor = await db.execute(
                    "SELECT commandRenameOwn FROM roles WHERE isDefault=1"
                )
                self.assertEqual((await cursor.fetchone())[0], 1)
            finally:
                await db.close()

    async def test_level_list_schema_upgrades_existing_minimal_table(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gdps.sqlite3"
            legacy = sqlite3.connect(path)
            legacy.execute(
                "CREATE TABLE lists (listID INTEGER PRIMARY KEY, listlevels TEXT NOT NULL DEFAULT '')"
            )
            legacy.execute("INSERT INTO lists (listID, listlevels) VALUES (9, '1,2,3')")
            legacy.commit()
            legacy.close()

            db = await connect(path)
            try:
                cursor = await db.execute("PRAGMA table_info(lists)")
                columns = {row["name"] for row in await cursor.fetchall()}
                self.assertTrue(
                    {
                        "listName",
                        "listDesc",
                        "listVersion",
                        "accountID",
                        "downloads",
                        "likes",
                        "uploadDate",
                        "updateDate",
                        "original",
                    }.issubset(columns)
                )
                cursor = await db.execute(
                    "SELECT listID, listlevels, listVersion FROM lists WHERE listID=9"
                )
                self.assertEqual(tuple(await cursor.fetchone()), (9, "1,2,3", 1))
            finally:
                await db.close()

    async def test_level_pack_and_gauntlet_download_routes(self):
        import tempfile
        from pathlib import Path

        from gdps.geometry_dash import gen_multi, gen_solo2
        from gdps.levelpacks_api import get_gauntlets, get_map_packs

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.executemany(
                    """INSERT INTO mappacks
                       (ID, name, levels, stars, coins, difficulty, rgbcolors, colors2)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (pack_id, f"Pack {pack_id}", "1,2,3", 5, 2, 3, "1,2,3", "none")
                        for pack_id in range(1, 13)
                    ],
                )
                await db.execute(
                    """INSERT INTO mappacks
                       (ID, name, levels, stars, coins, difficulty, rgbcolors, colors2)
                       VALUES (13, 'Custom colors', '4,5,6', 8, 4, 4, '1,2,3', '4,5,6')"""
                )
                await db.executemany(
                    """INSERT INTO gauntlets (ID, level1, level2, level3, level4, level5)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    [(1, 11, 12, 13, 14, 15), (2, 21, 22, 23, 24, 0)],
                )
                await db.commit()

                response = await get_map_packs(await self._request(db, {"page": "0"}))
                expected_hash = gen_multi([(i, 5, 2) for i in range(1, 11)])
                self.assertEqual(
                    response.body.decode(),
                    "|".join(
                        f"1:{i}:2:Pack {i}:3:1,2,3:4:5:5:2:6:3:7:1,2,3:8:1,2,3"
                        for i in range(1, 11)
                    )
                    + f"#13:0:10#{expected_hash}",
                )

                response = await get_map_packs(await self._request(db, {"page": "1"}))
                self.assertIn("1:13:2:Custom colors", response.body.decode())
                self.assertIn(":8:4,5,6", response.body.decode())
                self.assertIn("#13:10:10#", response.body.decode())

                response = await get_gauntlets(await self._request(db, {}))
                self.assertEqual(
                    response.body.decode(),
                    "1:1:3:11,12,13,14,15#"
                    + gen_solo2("11112131415"),
                )
            finally:
                await db.close()

    async def test_level_list_search_filters_friends_and_download_limit(self):
        import tempfile
        import time
        from pathlib import Path

        from gdps.levelpacks_api import get_level_lists
        from gdps.security import hash_password

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                password = "list-search-password"
                await db.executemany(
                    """INSERT INTO accounts (accountID, userName, password, gjp2)
                       VALUES (?, ?, ?, ?)""",
                    [
                        (77, "Owner", hash_password(password), hash_password(self._gjp2(password))),
                        (88, "Friend", hash_password(password), hash_password(self._gjp2(password))),
                    ],
                )
                await db.executemany(
                    """INSERT INTO users (userID, extID, userName)
                       VALUES (?, ?, ?)""",
                    [(7, "77", "Owner"), (8, "88", "Friend")],
                )
                now = int(time.time())
                await db.executemany(
                    """INSERT INTO lists (
                           listID, listName, listDesc, listVersion, accountID,
                           starDifficulty, likes, starFeatured, starStars, listlevels,
                           countForReward, uploadDate, updateDate, unlisted
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (1, "Public list", "Description", 2, 77, 4, 9, 0, 0,
                         "1,2,3", 3, now - 60, now - 30, 0),
                        (2, "Hidden list", "Private", 1, 77, 4, 1, 0, 0,
                         "4,5", 0, now - 50, 0, 1),
                        (3, "Friend list", "Shared", 1, 88, 5, 5, 1, 5,
                         "6,7", 2, now - 40, 0, 0),
                    ],
                )
                await db.execute(
                    "INSERT INTO friendships (person1, person2) VALUES (77, 88)"
                )
                await db.execute(
                    """INSERT INTO suggest
                       (suggestBy, suggestLevelId, suggestDifficulty, suggestStars, timestamp)
                       VALUES (77, -3, 5, 5, ?)""",
                    (now,),
                )
                await db.commit()

                response = await get_level_lists(
                    await self._request(
                        db, {"type": "0", "str": "Public", "diff": "4"}
                    )
                )
                body = response.body.decode()
                self.assertIn(
                    f"1:1:2:Public list:3:Description:5:2:49:77:50:Owner:"
                    f"10:0:7:4:14:9:19:0:51:1,2,3:55:0:56:3:28:{now - 60}:29:{now - 30}",
                    body,
                )
                self.assertTrue(body.endswith("#1:0:10#Sa1ntSosetHuiHelloFromGreenCatsServerLOL"))
                self.assertIn("#7:Owner:77", body)

                friend_form = {
                    "type": "13",
                    "accountID": "77",
                    "gjp2": self._gjp2(password),
                }
                response = await get_level_lists(await self._request(db, friend_form))
                self.assertIn("Friend list", response.body.decode())
                self.assertNotIn("Hidden list", response.body.decode())

                response = await get_level_lists(
                    await self._request(db, {"type": "7"})
                )
                self.assertIn("Friend list", response.body.decode())

                direct_request = {"type": "0", "str": "1"}
                for _ in range(3):
                    response = await get_level_lists(
                        await self._request(db, direct_request)
                    )
                    self.assertNotEqual(response.body, b"-1")
                cursor = await db.execute("SELECT downloads FROM lists WHERE listID=1")
                self.assertEqual((await cursor.fetchone())[0], 2)
                cursor = await db.execute(
                    "SELECT COUNT(*) FROM actions_downloads WHERE levelID=-1"
                )
                self.assertEqual((await cursor.fetchone())[0], 2)
            finally:
                await db.close()

    async def test_level_list_upload_update_delete_authorization(self):
        import tempfile
        from pathlib import Path

        from gdps.levelpacks_api import (
            delete_level_list,
            upload_level_list,
        )
        from gdps.security import hash_password

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                password = "list-owner-password"
                await db.execute(
                    """INSERT INTO accounts (accountID, userName, password, gjp2)
                       VALUES (44, 'ListOwner', ?, ?)""",
                    (
                        hash_password(password),
                        hash_password(self._gjp2(password)),
                    ),
                )
                await db.execute(
                    """INSERT INTO accounts (accountID, userName, password, gjp2)
                       VALUES (45, 'OtherUser', ?, ?)""",
                    (
                        hash_password(password),
                        hash_password(self._gjp2(password)),
                    ),
                )
                await db.commit()
                credentials = {
                    "accountID": "44",
                    "gjp2": self._gjp2(password),
                    "secret": "Wmfd2893gb7",
                    "listName": "My list",
                    "listDesc": "Description",
                    "listLevels": "10,20,30",
                    "difficulty": "4",
                    "listVersion": "2",
                    "original": "7",
                    "unlisted": "1",
                }
                response = await upload_level_list(
                    await self._request(db, {**credentials, "secret": "invalid"})
                )
                self.assertEqual(response.body, b"-100")
                response = await upload_level_list(
                    await self._request(db, {**credentials, "listLevels": "10,nope"})
                )
                self.assertEqual(response.body, b"-6")

                response = await upload_level_list(await self._request(db, credentials))
                list_id = int(response.body)
                self.assertGreater(list_id, 0)
                cursor = await db.execute(
                    """SELECT listName, listDesc, listVersion, accountID, listlevels,
                              starDifficulty, original, unlisted, uploadDate
                       FROM lists WHERE listID=?""",
                    (list_id,),
                )
                created = await cursor.fetchone()
                self.assertEqual(
                    tuple(created[:8]),
                    ("My list", "Description", 2, 44, "10,20,30", 4, 7, 1),
                )
                self.assertGreater(int(created["uploadDate"]), 0)

                updated_credentials = {
                    **credentials,
                    "listID": str(list_id),
                    "listDesc": "Updated",
                    "listLevels": "30,40",
                }
                response = await upload_level_list(
                    await self._request(db, updated_credentials)
                )
                self.assertEqual(response.body.decode(), str(list_id))
                cursor = await db.execute(
                    "SELECT listDesc, listlevels, listName FROM lists WHERE listID=?",
                    (list_id,),
                )
                self.assertEqual(tuple(await cursor.fetchone()), ("Updated", "30,40", "My list"))

                other_credentials = {
                    "accountID": "45",
                    "gjp2": self._gjp2(password),
                    "listID": str(list_id),
                }
                response = await delete_level_list(
                    await self._request(db, other_credentials)
                )
                self.assertEqual(response.body, b"-1")
                owner_credentials = {
                    "accountID": "44",
                    "gjp2": self._gjp2(password),
                    "listID": str(list_id),
                }
                response = await delete_level_list(
                    await self._request(db, owner_credentials)
                )
                self.assertEqual(response.body, b"1")
            finally:
                await db.close()

    async def test_like_rating_and_suggestion_routes(self):
        import tempfile
        from pathlib import Path

        from gdps.interactions_api import (
            like_item,
            rate_demon,
            rate_or_suggest_stars,
            rate_stars,
        )
        from gdps.security import hash_password

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                password = "moderator-password"
                gjp2 = self._gjp2(password)
                await db.executemany(
                    """INSERT INTO accounts (accountID, userName, password, gjp2)
                       VALUES (?, ?, ?, ?)""",
                    [
                        (77, "Moderator", hash_password(password), hash_password(gjp2)),
                        (88, "Rater", hash_password(password), hash_password(gjp2)),
                    ],
                )
                rating_role = await db.execute(
                    """INSERT INTO roles (roleName, actionRateStars, actionRateDemon)
                       VALUES ('Rater role', 1, 1)"""
                )
                suggestion_role = await db.execute(
                    """INSERT INTO roles (roleName, actionSuggestRating)
                       VALUES ('Suggestion role', 1)"""
                )
                await db.executemany(
                    "INSERT INTO roleassign (roleID, accountID) VALUES (?, ?)",
                    [(rating_role.lastrowid, 77), (suggestion_role.lastrowid, 88)],
                )
                await db.execute(
                    """INSERT INTO levels (levelID, levelName, extID, userID, likes)
                       VALUES (101, 'Rated level', '77', 1, 0)"""
                )
                await db.execute(
                    """INSERT INTO comments (commentID, userID, levelID, likes)
                       VALUES (201, 1, 101, 2)"""
                )
                await db.execute(
                    """INSERT INTO acccomments (commentID, userID, likes)
                       VALUES (301, 1, 1)"""
                )
                await db.execute(
                    """INSERT INTO lists (listID, listName, accountID, listlevels, likes)
                       VALUES (401, 'Liked list', 77, '101', 3)"""
                )
                await db.commit()
                credentials = {"accountID": "77", "gjp2": gjp2}

                for values in (
                    {"itemID": "101", "type": "1"},
                    {"itemID": "201", "type": "2", "like": "0"},
                    {"itemID": "301", "type": "3"},
                    {"itemID": "401", "type": "4"},
                ):
                    response = await like_item(
                        await self._request(db, values)
                    )
                    self.assertEqual(response.body, b"1")
                response = await like_item(
                    await self._request(db, {"levelID": "101"})
                )
                self.assertEqual(response.body, b"1")
                response = await like_item(
                    await self._request(db, {"levelID": "101"})
                )
                self.assertEqual(response.body, b"1")
                response = await like_item(
                    await self._request(db, {"levelID": "101"})
                )
                self.assertEqual(response.body, b"-1")
                cursor = await db.execute("SELECT likes FROM levels WHERE levelID=101")
                self.assertEqual((await cursor.fetchone())[0], 3)
                cursor = await db.execute("SELECT likes FROM comments WHERE commentID=201")
                self.assertEqual((await cursor.fetchone())[0], 1)
                cursor = await db.execute(
                    "SELECT likes FROM acccomments WHERE commentID=301"
                )
                self.assertEqual((await cursor.fetchone())[0], 2)
                cursor = await db.execute("SELECT likes FROM lists WHERE listID=401")
                self.assertEqual((await cursor.fetchone())[0], 4)

                response = await rate_stars(
                    await self._request(db, {**credentials, "levelID": "101"})
                )
                self.assertEqual(response.body, b"1")
                response = await rate_or_suggest_stars(
                    await self._request(
                        db,
                        {
                            **credentials,
                            "levelID": "101",
                            "stars": "10",
                            "feature": "2",
                        },
                    )
                )
                self.assertEqual(response.body, b"1")
                response = await rate_demon(
                    await self._request(
                        db, {**credentials, "levelID": "101", "rating": "5"}
                    )
                )
                self.assertEqual(response.body, b"101")
                cursor = await db.execute(
                    """SELECT starStars, starDifficulty, starDemon, starFeatured,
                              starEpic, starCoins, starDemonDiff
                       FROM levels WHERE levelID=101"""
                )
                self.assertEqual(tuple(await cursor.fetchone()), (10, 50, 1, 1, 1, 1, 6))
                cursor = await db.execute(
                    "SELECT type FROM modactions WHERE account=77 ORDER BY ID"
                )
                self.assertEqual([row[0] for row in await cursor.fetchall()], [1, 1, 2, 3, 10])

                response = await rate_or_suggest_stars(
                    await self._request(
                        db,
                        {
                            "accountID": "88",
                            "gjp2": gjp2,
                            "levelID": "101",
                            "stars": "3",
                            "feature": "1",
                        },
                    )
                )
                self.assertEqual(response.body, b"1")
                cursor = await db.execute(
                    """SELECT suggestBy, suggestDifficulty, suggestStars,
                              suggestFeatured, suggestAuto, suggestDemon
                       FROM suggest WHERE suggestLevelId=101"""
                )
                self.assertEqual(tuple(await cursor.fetchone()), (88, 20, 3, 1, 0, 0))
            finally:
                await db.close()

    async def test_daily_challenge_reward_and_mod_access_routes(self):
        import base64
        import tempfile
        from pathlib import Path

        from gdps.geometry_dash import gen_solo3, gen_solo4, xor_cipher
        from gdps.misc_api import get_challenges, get_rewards, request_user_access
        from gdps.security import hash_password

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.executemany(
                    """INSERT INTO quests (type, amount, reward, name)
                       VALUES (?, ?, ?, ?)""",
                    [(1, 10, 5, "Collect stars"), (2, 20, 6, "Collect orbs"),
                     (3, 30, 7, "Complete levels")],
                )
                account_password = "daily-user-password"
                account_gjp2 = self._gjp2(account_password)
                await db.execute(
                    """INSERT INTO accounts (accountID, userName, password, gjp2)
                       VALUES (77, 'DailyUser', ?, ?)""",
                    (hash_password(account_password), hash_password(account_gjp2)),
                )
                role = await db.execute(
                    """INSERT INTO roles (roleName, actionRequestMod, modBadgeLevel)
                       VALUES ('Mod applicant', 1, 2)"""
                )
                await db.execute(
                    "INSERT INTO roleassign (roleID, accountID) VALUES (?, 77)",
                    (role.lastrowid,),
                )
                await db.commit()

                challenge_check = "SaKuJ" + base64.b64encode(
                    xor_cipher(b"quest-check", 19847)
                ).decode()
                response = await get_challenges(
                    await self._request(
                        db,
                        {
                            "accountID": "0",
                            "udid": "test-device-id",
                            "chk": challenge_check,
                        },
                    )
                )
                challenge_payload, challenge_hash = response.body.decode().split("|")
                challenge_encoded = challenge_payload.removeprefix("SaKuJ")
                self.assertEqual(challenge_hash, gen_solo3(challenge_encoded))
                challenge_decoded = xor_cipher(
                    base64.b64decode(challenge_encoded), 19847
                ).decode()
                self.assertIn(":quest-check:test-device-id:0:", challenge_decoded)
                self.assertIn("Collect stars", challenge_decoded)
                self.assertIn("Collect orbs", challenge_decoded)
                self.assertIn("Complete levels", challenge_decoded)

                reward_check = "SaKuJ" + base64.b64encode(
                    xor_cipher(b"reward-check", 59182)
                ).decode()
                reward_form = {
                    "accountID": "77",
                    "gjp2": account_gjp2,
                    "gameVersion": "22",
                    "chk": reward_check,
                    "rewardType": "1",
                }
                response = await get_rewards(await self._request(db, reward_form))
                reward_payload, reward_hash = response.body.decode().split("|")
                reward_encoded = reward_payload.removeprefix("SaKuJ")
                self.assertEqual(reward_hash, gen_solo4(reward_encoded))
                reward_decoded = xor_cipher(
                    base64.b64decode(
                        reward_encoded.replace("_", "/").replace("-", "+")
                        + "=" * (-len(reward_encoded) % 4)
                    ),
                    59182,
                ).decode()
                self.assertIn(":reward-check:", reward_decoded)
                self.assertTrue(reward_decoded.endswith(":1"))
                cursor = await db.execute(
                    "SELECT chest1count FROM users WHERE extID='77'"
                )
                self.assertEqual((await cursor.fetchone())[0], 1)
                self.assertEqual(
                    (await get_rewards(await self._request(db, reward_form))).body,
                    b"-1",
                )

                response = await request_user_access(
                    await self._request(
                        db,
                        {
                            "accountID": "77",
                            "gjp2": account_gjp2,
                        },
                    )
                )
                self.assertEqual(response.body, b"2")
            finally:
                await db.close()

    async def test_account_save_backup_and_sync(self):
        import base64
        import gzip
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from gdps.saves_api import backup_account, sync_account
        from gdps.security import hash_password

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                password = "save-account-password"
                await db.execute(
                    """INSERT INTO accounts (accountID, userName, password, gjp2)
                       VALUES (77, 'SaveUser', ?, ?)""",
                    (
                        hash_password(password),
                        hash_password(self._gjp2(password)),
                    ),
                )
                await db.execute(
                    "INSERT INTO users (extID, userName) VALUES ('77', 'SaveUser')"
                )
                await db.commit()
                old_data = (
                    "<d><k>14</k><s>1234</s><k>GS_value</k><d>"
                    "<s>dummy</s><k>4</k><s>42</s>"
                    f"<k>GJA_002</k><s>{password}</s></d></d>"
                ).encode()
                save_component = base64.b64encode(gzip.compress(old_data)).decode()
                save_component = save_component.replace("+", "-").replace("/", "_")
                with patch("gdps.saves_api.ACCOUNT_DATA_PATH", Path(directory) / "accounts"):
                    response = await backup_account(
                        await self._request(
                            db,
                            {
                                "userName": "SaveUser",
                                "password": password,
                                "saveData": f"{save_component};local-level-data",
                            },
                        )
                    )
                    self.assertEqual(response.body, b"1")
                    stored = (Path(directory) / "accounts" / "77").read_text()
                    compressed = base64.b64decode(
                        stored.split(";", 1)[0].replace("-", "+").replace("_", "/")
                        + "=" * (-len(stored.split(";", 1)[0]) % 4)
                    )
                    saved_data = gzip.decompress(compressed).decode()
                    self.assertIn("<k>GJA_002</k><s>password</s>", saved_data)
                    self.assertEqual(stored.split(";", 1)[1], "local-level-data")
                    cursor = await db.execute(
                        "SELECT orbs, completedLvls FROM users WHERE extID='77'"
                    )
                    self.assertEqual(tuple(await cursor.fetchone()), (1234, 42))

                    response = await sync_account(
                        await self._request(
                            db,
                            {"accountID": "77", "password": password},
                        )
                    )
                    self.assertEqual(
                        response.body.decode(), stored + ";21;30;a;a"
                    )
                    self.assertEqual(
                        (
                            await backup_account(
                                await self._request(
                                    db,
                                    {
                                        "accountID": "77",
                                        "password": "wrong",
                                        "saveData": f"{save_component};",
                                    },
                                )
                            )
                        ).body,
                        b"-1",
                    )
            finally:
                await db.close()

    async def test_moderation_pack_quest_and_account_tools(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from gdps.admin_tools_api import (
            _form_page,
            ban_leaderboard_user,
            change_password,
            change_username,
            create_map_pack,
            create_quest,
            tools_index,
            unban_leaderboard_user,
        )
        from gdps.dashboard_ui import reset_dashboard_context, set_dashboard_context
        from gdps.security import hash_password, verify_password

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                context_token = set_dashboard_context(
                    {
                        "authenticated": True,
                        "can_manage_accounts": True,
                        "can_manage_gauntlets": True,
                        "can_moderate": True,
                        "can_use_tools": True,
                        "can_create_packs": True,
                        "can_create_quests": True,
                        "can_ban_leaderboards": True,
                        "can_open_control": True,
                    }
                )
                try:
                    tools = await tools_index()
                    self.assertIn(b"class='tool-grid'", tools.body)
                    self.assertIn(b"Create map pack", tools.body)
                    form_page = await _form_page("/tools/packCreate.php")
                    self.assertIn(b"class='form-grid'", form_page.body)
                    self.assertIn(b'action=\'/tools/packCreate.php\'', form_page.body)
                    self.assertIn(b"/logo.png", form_page.body)
                finally:
                    reset_dashboard_context(context_token)

                password = "admin-tool-password"
                await db.execute(
                    """INSERT INTO accounts (accountID, userName, password, gjp2)
                       VALUES (77, 'ToolAdmin', ?, ?)""",
                    (
                        hash_password(password),
                        hash_password(self._gjp2(password)),
                    ),
                )
                role = await db.execute(
                    """INSERT INTO roles
                       (roleName, toolPackcreate, toolQuestsCreate, toolLeaderboardsban)
                       VALUES ('Tool role', 1, 1, 1)"""
                )
                await db.execute(
                    "INSERT INTO roleassign (roleID, accountID) VALUES (?, 77)",
                    (role.lastrowid,),
                )
                await db.execute(
                    """INSERT INTO levels (levelID, levelName, userID, extID)
                       VALUES (301, 'Pack level one', 1, '77'),
                              (302, 'Pack level two', 1, '77')"""
                )
                await db.execute(
                    """INSERT INTO users (userID, extID, userName)
                       VALUES (9, '999', 'Leaderboard target')"""
                )
                await db.commit()
                admin = {"userName": "ToolAdmin", "password": password}

                response = await create_map_pack(
                    await self._request(
                        db,
                        {
                            **admin,
                            "packName": "Test pack",
                            "levels": "301,302",
                            "stars": "10",
                            "coins": "2",
                            "color": "ff00aa",
                        },
                    )
                )
                self.assertIn(b"Test pack", response.body)
                cursor = await db.execute(
                    "SELECT levels, stars, coins, difficulty, rgbcolors FROM mappacks"
                )
                self.assertEqual(
                    tuple(await cursor.fetchone()),
                    ("301,302", 10, 2, 6, "255,0,170"),
                )

                response = await create_quest(
                    await self._request(
                        db,
                        {
                            **admin,
                            "type": "1",
                            "amount": "500",
                            "reward": "20",
                            "names": "Collect orbs",
                        },
                    )
                )
                self.assertIn(b"Quest added successfully", response.body)
                cursor = await db.execute(
                    "SELECT type, amount, reward, name FROM quests"
                )
                self.assertEqual(tuple(await cursor.fetchone()), (1, 500, 20, "Collect orbs"))

                response = await ban_leaderboard_user(
                    await self._request(db, {**admin, "userID": "9"})
                )
                self.assertIn(b"Banned successfully", response.body)
                response = await unban_leaderboard_user(
                    await self._request(db, {**admin, "userID": "9"})
                )
                self.assertIn(b"Unbanned successfully", response.body)
                cursor = await db.execute("SELECT isBanned FROM users WHERE userID=9")
                self.assertEqual((await cursor.fetchone())[0], 0)

                with patch("gdps.admin_tools_api.ROOT", Path(directory)):
                    response = await change_password(
                        await self._request(
                            db,
                            {
                                "userName": "ToolAdmin",
                                "oldpassword": password,
                                "newpassword": "replacement-password",
                            },
                        )
                    )
                    self.assertIn(b"Password changed", response.body)
                    response = await change_username(
                        await self._request(
                            db,
                            {
                                "userName": "ToolAdmin",
                                "password": "replacement-password",
                                "newusr": "RenamedAdmin",
                            },
                        )
                    )
                    self.assertIn(b"Username changed", response.body)
                cursor = await db.execute(
                    "SELECT userName, password, gjp2 FROM accounts WHERE accountID=77"
                )
                updated = await cursor.fetchone()
                self.assertEqual(updated["userName"], "RenamedAdmin")
                self.assertTrue(verify_password("replacement-password", updated["password"]))
                self.assertTrue(
                    verify_password(self._gjp2("replacement-password"), updated["gjp2"])
                )
            finally:
                await db.close()

    async def test_control_dashboard_and_owner_leaderboard_moderation(self):
        from gdps.control_api import (
            dashboard,
            dashboard_accounts,
            dashboard_gauntlets,
            dashboard_levels,
            dashboard_map_packs,
            legacy_dashboard_home,
            level_report_statistics,
            level_rating_suggestions,
            moderate_leaderboard,
            dashboard_unlisted_levels,
            revert_likes,
            revert_likes_form,
            gauntlet_manager,
            update_gauntlet,
        )

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.execute(
                    """INSERT INTO accounts
                       (accountID, userName, password, isActive)
                       VALUES (77, 'SiteOwner', 'hash', 1)"""
                )
                await db.execute(
                    """INSERT INTO accounts
                       (accountID, userName, password, email, isActive, registerDate)
                       VALUES (78, 'OtherAccount', 'hash', 'private@example.test', 0, 100)"""
                )
                await db.execute(
                    """INSERT INTO accounts (accountID, userName, password, isActive)
                       VALUES (79, 'RegularAccount', 'hash', 1)"""
                )
                await db.execute(
                    """INSERT INTO accounts (accountID, userName, password, isActive)
                       VALUES (80, 'GauntletModerator', 'hash', 1)"""
                )
                gauntlet_role = await db.execute(
                    """INSERT INTO roles (roleName, toolGauntletManage)
                       VALUES ('Gauntlet management', 1)"""
                )
                await db.execute(
                    "INSERT INTO roleassign (roleID, accountID) VALUES (?, 80)",
                    (gauntlet_role.lastrowid,),
                )
                suggestion_role = await db.execute(
                    """INSERT INTO roles
                       (roleName, toolSuggestlist, toolLeaderboardsban)
                       VALUES ('Moderation tools', 1, 1)"""
                )
                await db.execute(
                    "INSERT INTO roleassign (roleID, accountID) VALUES (?, 77)",
                    (suggestion_role.lastrowid,),
                )
                await db.execute(
                    """INSERT INTO users (userID, isRegistered, extID, userName)
                       VALUES (7, 1, '77', 'SiteOwner')"""
                )
                await db.execute(
                    """INSERT INTO levels (levelID, levelName, extID, userID)
                       VALUES (707, 'Public level', '77', 7)"""
                )
                await db.execute(
                    """INSERT INTO levels
                       (levelID, levelName, extID, userID, unlisted)
                       VALUES (708, 'Private unlisted', '77', 7, 1)"""
                )
                await db.execute(
                    """INSERT INTO levels
                       (levelID, levelName, extID, userID, unlisted2)
                       VALUES (709, 'Private secondary-unlisted', '77', 7, 1)"""
                )
                await db.execute(
                    """INSERT INTO mappacks (ID, name, levels, stars, coins)
                       VALUES (1, 'Starter pack', '707,708', 5, 3)"""
                )
                await db.execute(
                    """INSERT INTO gauntlets (ID, level1, level2, level3, level4, level5)
                       VALUES (1, 707, 708, 0, 0, 0)"""
                )
                await db.execute(
                    "INSERT INTO reports (levelID, hostname) VALUES (707, 'test-ip')"
                )
                await db.execute(
                    "UPDATE levels SET likes=2 WHERE levelID=707"
                )
                await db.executemany(
                    """INSERT INTO actions (type, value, timestamp)
                       VALUES (3, '707', ?)""",
                    [(100,), (101,), (99,)],
                )
                await db.execute(
                    """INSERT INTO suggest
                       (suggestBy, suggestLevelId, suggestDifficulty, suggestStars,
                        suggestFeatured, timestamp)
                       VALUES (77, 707, 3, 5, 1, 1000)"""
                )
                await db.commit()
                response = await legacy_dashboard_home(await self._request(db, {}))
                self.assertIn(b"Recent uploads", response.body)
                self.assertIn(b"Monthly uploads", response.body)
                self.assertIn(b"class=\"metric-grid\"", response.body)
                self.assertEqual(response.body.count(b"class='metric-card'"), 4)
                self.assertIn(b"Quick access", response.body)
                self.assertIn(b"role='meter'", response.body)
                response = await dashboard_accounts(await self._request(db, {}))
                self.assertIn(b"SiteOwner", response.body)
                self.assertIn(b"OtherAccount", response.body)
                self.assertNotIn(b"private@example.test", response.body)
                response = await dashboard_accounts(await self._request(db, {}), q="%")
                self.assertIn(b"No accounts found", response.body)
                response = await dashboard_levels(await self._request(db, {}))
                self.assertIn(b"Public level", response.body)
                self.assertNotIn(b"Private unlisted", response.body)
                self.assertNotIn(b"Private secondary-unlisted", response.body)
                response = await dashboard_levels(await self._request(db, {}), q="707")
                self.assertIn(b"Public level", response.body)
                self.assertIn(b"1 public levels", response.body)
                response = await dashboard_map_packs(await self._request(db, {}))
                self.assertIn(b"Starter pack", response.body)
                self.assertIn(b"Public level", response.body)
                self.assertIn(b"Private unlisted", response.body)
                response = await dashboard_gauntlets(await self._request(db, {}))
                self.assertIn(b"Fire", response.body)
                response = await level_report_statistics(await self._request(db, {}))
                self.assertIn(b"Public level", response.body)
                unlisted_request = await self._request(db, {})
                unlisted_request.scope["session"] = {"account_id": 77}
                response = await dashboard_unlisted_levels(unlisted_request)
                self.assertIn(b"Private unlisted", response.body)
                self.assertNotIn(b"Public level", response.body)
                request = await self._request(db, {})
                request.scope["session"] = {"account_id": 77}
                response = await level_rating_suggestions(request)
                self.assertIn(b"SiteOwner", response.body)
                self.assertIn(b"Hard", response.body)
                tool_request = await self._request(db, {})
                tool_request.scope["session"] = {
                    "account_id": 77,
                    "csrf_token": "csrf-value",
                }
                response = await revert_likes_form(tool_request)
                self.assertIn(b"Since (Unix timestamp)", response.body)
                tool_request = await self._request(
                    db,
                    {
                        "csrf_token": "csrf-value",
                        "levelID": "707",
                        "timestamp": "100",
                    },
                )
                tool_request.scope["session"] = {
                    "account_id": 77,
                    "csrf_token": "csrf-value",
                }
                response = await revert_likes(tool_request)
                self.assertIn(b"Restored 2 like(s)", response.body)
                cursor = await db.execute("SELECT likes FROM levels WHERE levelID=707")
                self.assertEqual((await cursor.fetchone())[0], 4)
                cursor = await db.execute(
                    "SELECT type, value, value2, value3 FROM modactions WHERE type=17"
                )
                self.assertEqual(tuple(await cursor.fetchone()), (17, "707", "1", 100))

                request = await self._request(db, {})
                request.scope["session"] = {
                    "account_id": 77,
                    "csrf_token": "csrf-value",
                }
                with patch(
                    "gdps.control_api.settings",
                    replace(settings, owner_account_id=77),
                ):
                    response = await dashboard(request)
                    self.assertIn("Public levels".encode(), response.body)

                    manager_request = await self._request(db, {})
                    manager_request.scope["session"] = {
                        "account_id": 77,
                        "csrf_token": "manager-csrf",
                    }
                    response = await gauntlet_manager(manager_request)
                    self.assertIn(b"Add or replace a gauntlet", response.body)
                    save_request = await self._request(
                        db,
                        {
                            "csrf_token": "manager-csrf",
                            "operation": "save",
                            "gauntlet_id": "2",
                            "level1": "707",
                            "level2": "708",
                            "level3": "0",
                            "level4": "0",
                            "level5": "0",
                        },
                    )
                    save_request.scope["session"] = {
                        "account_id": 77,
                        "csrf_token": "manager-csrf",
                    }
                    response = await update_gauntlet(save_request)
                    self.assertEqual(response.status_code, 303)
                    cursor = await db.execute(
                        "SELECT level1, level2, level3, level4, level5 FROM gauntlets WHERE ID=2"
                    )
                    self.assertEqual(tuple(await cursor.fetchone()), (707, 708, 0, 0, 0))

                    regular_request = await self._request(db, {})
                    regular_request.scope["session"] = {"account_id": 79}
                    response = await gauntlet_manager(regular_request)
                    self.assertIn(b"requires admin access", response.body)

                    authorized_request = await self._request(db, {})
                    authorized_request.scope["session"] = {"account_id": 80}
                    response = await gauntlet_manager(authorized_request)
                    self.assertIn(b"Add or replace a gauntlet", response.body)

                    delete_request = await self._request(
                        db,
                        {
                            "csrf_token": "manager-csrf",
                            "operation": "delete",
                            "gauntlet_id": "2",
                        },
                    )
                    delete_request.scope["session"] = {
                        "account_id": 77,
                        "csrf_token": "manager-csrf",
                    }
                    response = await update_gauntlet(delete_request)
                    self.assertEqual(response.status_code, 303)
                    cursor = await db.execute("SELECT 1 FROM gauntlets WHERE ID=2")
                    self.assertIsNone(await cursor.fetchone())

                    request = await self._request(
                        db,
                        {
                            "csrf_token": "csrf-value",
                            "user_id": "7",
                            "operation": "ban",
                        },
                    )
                    request.scope["session"] = {
                        "account_id": 77,
                        "csrf_token": "csrf-value",
                    }
                    response = await moderate_leaderboard(request)
                    self.assertEqual(response.status_code, 303)
                    cursor = await db.execute("SELECT isBanned FROM users WHERE userID=7")
                    self.assertEqual((await cursor.fetchone())[0], 1)
                    cursor = await db.execute(
                        "SELECT type, value, value2 FROM modactions WHERE type=15"
                    )
                    self.assertEqual(tuple(await cursor.fetchone()), (15, "7", "1"))
            finally:
                await db.close()

    async def test_legacy_statistics_pages_read_sqlite_data(self):
        from gdps.stats_api import (
            accounts_without_game_users,
            server_statistics,
            song_list_statistics,
            top_24_hour_progress,
            vip_list,
        )

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.execute(
                    """INSERT INTO accounts
                       (accountID, userName, password, registerDate)
                       VALUES (78, 'UnusedAccount', 'placeholder', 100)"""
                )
                await db.execute(
                    """INSERT INTO users
                       (userID, extID, userName, lastPlayed)
                       VALUES (7, '77', 'ActivePlayer', ?)""",
                    (int(time.time()),),
                )
                await db.execute(
                    """INSERT INTO levels
                       (levelID, levelName, starStars, starDifficulty)
                       VALUES (707, 'Rated level', 5, 3)"""
                )
                await db.execute(
                    """INSERT INTO songs (ID, name, authorName, size)
                       VALUES (3, 'Example song', 'Example artist', '4.2')"""
                )
                await db.execute(
                    "INSERT INTO actions (type, value, timestamp, account) VALUES (9, '5', ?, 7)",
                    (int(time.time()),),
                )
                role = await db.execute(
                    "INSERT INTO roles (roleName, priority) VALUES ('Moderator', 1)"
                )
                await db.execute(
                    "INSERT INTO roleassign (roleID, accountID) VALUES (?, 77)",
                    (role.lastrowid,),
                )
                await db.commit()

                song_response = await song_list_statistics(
                    await self._request(db, {"name": "Example", "type": "1"})
                )
                self.assertIn(b"Example song", song_response.body)
                self.assertIn(b"Example artist", song_response.body)
                self.assertIn(
                    b"ActivePlayer",
                    (await top_24_hour_progress(await self._request(db, {}))).body,
                )
                self.assertIn(
                    b"Moderator",
                    (await vip_list(await self._request(db, {}))).body,
                )
                self.assertIn(
                    b"UnusedAccount",
                    (await accounts_without_game_users(await self._request(db, {}))).body,
                )
                stats_response = await server_statistics(await self._request(db, {}))
                self.assertIn(b"Level ratings", stats_response.body)
                self.assertIn(b"Active players", stats_response.body)
            finally:
                await db.close()

    async def test_read_only_bot_endpoints_and_cron_token_gate(self):
        from gdps.bots_api import (
            level_search_bot,
            song_search_bot,
            who_rated_bot,
        )
        from gdps.maintenance_api import run_job

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.execute(
                    """INSERT INTO accounts
                       (accountID, userName, password) VALUES (77, 'Moderator', 'hash')"""
                )
                await db.execute(
                    """INSERT INTO users
                       (userID, extID, userName, stars, lastPlayed)
                       VALUES (7, '77', 'Moderator', 5, ?)""",
                    (int(time.time()),),
                )
                await db.execute(
                    """INSERT INTO levels
                       (levelID, levelName, levelDesc, userID, extID, starStars)
                       VALUES (707, 'Safe Search', '', 7, '77', 5)"""
                )
                await db.execute(
                    """INSERT INTO songs (ID, name, authorName)
                       VALUES (5000001, 'Test_Song', 'Artist')"""
                )
                await db.execute(
                    """INSERT INTO modactions (type, value3, account)
                       VALUES (1, 707, 77)"""
                )
                await db.execute(
                    """INSERT INTO friendships (person1, person2) VALUES (77, 78)"""
                )
                await db.commit()
                level_response = await level_search_bot(
                    await self._request(db, {}), "Safe"
                )
                self.assertIn(b"Safe Search", level_response.body)
                song_response = await song_search_bot(
                    await self._request(db, {}), "Test"
                )
                self.assertIn(b"Test Song", song_response.body)
                who_response = await who_rated_bot(
                    await self._request(db, {}), "707"
                )
                self.assertIn(b"Moderator did!", who_response.body)

                with patch(
                    "gdps.maintenance_api.settings",
                    replace(settings, gdps_cron_token="a-secret-token"),
                ):
                    denied = await run_job(await self._request(db, {}), "friendsLeaderboard")
                    self.assertEqual(denied.status_code, 404)
                    authorized = await self._request(db, {})
                    authorized.scope["headers"].append(
                        (b"x-cron-token", b"a-secret-token")
                    )
                    response = await run_job(authorized, "friendsLeaderboard")
                self.assertIn(b"Recalculated friend counts", response.body)
                cursor = await db.execute(
                    "SELECT friendsCount FROM accounts WHERE accountID=77"
                )
                self.assertEqual(int((await cursor.fetchone())[0]), 1)
                autoban_request = await self._request(db, {})
                autoban_request.scope["headers"].append(
                    (b"x-cron-token", b"a-secret-token")
                )
                with patch(
                    "gdps.maintenance_api.settings",
                    replace(settings, gdps_cron_token="a-secret-token"),
                ):
                    response = await run_job(autoban_request, "autoban")
                self.assertIn(b"Autoban complete", response.body)
                cursor = await db.execute("SELECT isBanned FROM users WHERE userID=7")
                self.assertEqual(int((await cursor.fetchone())[0]), 0)
            finally:
                await db.close()

    async def test_song_reupload_validates_external_metadata_and_preserves_php_paths(self):
        from gdps.song_tools_api import _resolve_public, public_song_add

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                self.assertIsNone(_resolve_public("127.0.0.1", 443))
                request = await self._request(
                    db,
                    {"songlink": "https://audio.example/music.mp3"},
                )
                with patch(
                    "gdps.song_tools_api._inspect_audio_url",
                    return_value=(2.5, "audio/mpeg"),
                ):
                    response = await public_song_add(request)
                self.assertIn(b"Song reuploaded:", response.body)
                cursor = await db.execute(
                    "SELECT name, authorName, size, download FROM songs"
                )
                song = await cursor.fetchone()
                self.assertEqual(
                    tuple(song),
                    ("music", "Reupload", "2.50", "https://audio.example/music.mp3"),
                )
            finally:
                await db.close()

    async def test_account_linking_verifies_once_and_persists_only_target_ids(self):
        from gdps.link_api import link_accounts
        from gdps.security import hash_password

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                await db.execute(
                    """INSERT INTO accounts
                       (accountID, userName, password)
                       VALUES (77, 'LocalUser', ?)""",
                    (hash_password("local-password"),),
                )
                await db.execute(
                    """INSERT INTO users (userID, extID, userName)
                       VALUES (7, '77', 'LocalUser')"""
                )
                await db.commit()
                get_request = await self._request(db, {})
                get_request.scope["method"] = "GET"
                page = await link_accounts(get_request)
                self.assertIn(b"target password", page.body)
                csrf = get_request.session["link_account_csrf"]
                post_request = await self._request(
                    db,
                    {
                        "csrf_token": csrf,
                        "userhere": "LocalUser",
                        "passhere": "local-password",
                        "usertarg": "RemoteUser",
                        "passtarg": "remote-password",
                        "server": "https://gd.example/login.php",
                    },
                )
                post_request.scope["session"]["link_account_csrf"] = csrf
                with patch("gdps.link_api._remote_login", return_value="222,333") as remote:
                    response = await link_accounts(post_request)
                self.assertIn(b"Account linked successfully", response.body)
                remote_values = remote.call_args.args[1]
                self.assertEqual(remote_values["password"], "remote-password")
                cursor = await db.execute(
                    "SELECT accountID, targetAccountID, server, userID, targetUserID FROM links"
                )
                linked = await cursor.fetchone()
                self.assertEqual(
                    tuple(linked),
                    (77, 222, "gd.example", 7, 333),
                )
            finally:
                await db.close()

    async def test_cross_server_level_reupload_routes_are_bounded_and_write_local_data(self):
        from gdps.level_reupload_api import (
            _decode_level,
            _parse_legacy_level,
            reupload_level,
            reupload_to_game,
        )
        from gdps.legacy_helpers import gen_seed2_no_xor
        from gdps.security import hash_password

        self.assertEqual(_decode_level("raw-level", 22), ("raw-level", 22))
        self.assertIsNone(_decode_level("eJinvalid", 22))
        self.assertEqual(
            _parse_legacy_level("1:123:2:Imported:4:raw-level"),
            {"a1": "123", "a2": "Imported", "a4": "raw-level"},
        )
        self.assertEqual(len(gen_seed2_no_xor(b"a" * 100)), 40)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = await connect(root / "gdps.sqlite3")
            try:
                await db.execute(
                    """INSERT INTO accounts (accountID, userName, password)
                       VALUES (77, 'LocalUser', ?)""",
                    (hash_password("local-password"),),
                )
                await db.execute(
                    """INSERT INTO users (userID, extID, userName)
                       VALUES (7, '77', 'LocalUser')"""
                )
                await db.execute(
                    """INSERT INTO levels (levelID, levelName, levelDesc, userID, extID)
                       VALUES (707, 'Local level', '', 7, '77')"""
                )
                await db.commit()
                (root / "data" / "levels").mkdir(parents=True)
                (root / "data" / "levels" / "707").write_bytes(b"level-data")

                get_request = await self._request(db, {})
                get_request.scope["method"] = "GET"
                with patch("gdps.level_reupload_api.ROOT", root):
                    await reupload_level(get_request)
                csrf = get_request.session["level_reupload_csrf"]
                import_request = await self._request(
                    db,
                    {
                        "csrf_token": csrf,
                        "levelid": "123",
                        "server": "https://gd.example/downloadGJLevel22.php",
                    },
                )
                import_request.scope["session"]["level_reupload_csrf"] = csrf
                remote_level = (
                    "1:123:2:Imported:3:Description:4:raw-level:5:1:6:89:"
                    "9:3:12:0:13:22:15:2:18:0:27:0:31:0:35:0:37:0:"
                    "39:0:52::53::57:0"
                )
                with patch("gdps.level_reupload_api.ROOT", root), patch(
                    "gdps.level_reupload_api._remote_post", return_value=remote_level
                ):
                    imported = await reupload_level(import_request)
                self.assertIn(b"Level reuploaded, ID:", imported.body)
                self.assertTrue((root / "data" / "levels" / "708").is_file())

                game_request = await self._request(
                    db,
                    {
                        "csrf_token": csrf,
                        "userhere": "LocalUser",
                        "passhere": "local-password",
                        "levelID": "707",
                        "usertarg": "RemoteUser",
                        "passtarg": "remote-password",
                        "server": "https://gd.example/database/",
                    },
                )
                game_request.scope["session"]["level_reupload_csrf"] = csrf
                with patch("gdps.level_reupload_api.ROOT", root), patch(
                    "gdps.level_reupload_api._remote_login", return_value="222,333"
                ), patch(
                    "gdps.level_reupload_api._remote_post", return_value="9001"
                ) as remote_upload:
                    uploaded = await reupload_to_game(game_request)
                self.assertIn(b"Level reuploaded: 9001", uploaded.body)
                self.assertEqual(remote_upload.call_args.args[0],
                                 "https://gd.example/database/uploadGJLevel21.php")
                payload = remote_upload.call_args.args[1]
                self.assertEqual(payload["levelString"], "level-data")
                self.assertEqual(
                    payload["seed2"],
                    base64.b64encode(
                        xor_cipher(gen_seed2_no_xor(b"level-data").encode(), 41274)
                    ).decode(),
                )
            finally:
                await db.close()

    async def test_database_connect_adds_profile_columns_to_existing_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "existing.sqlite3"
            legacy = sqlite3.connect(path)
            legacy.executescript(
                """CREATE TABLE accounts (
                       accountID INTEGER PRIMARY KEY, userName TEXT, password TEXT,
                       gjp2 TEXT, email TEXT, isActive INTEGER, registerDate INTEGER,
                       discordID INTEGER, discordLinkReq INTEGER
                   );
                   CREATE TABLE users (
                       userID INTEGER PRIMARY KEY, isRegistered INTEGER, extID TEXT,
                       userName TEXT, stars INTEGER, demons INTEGER, icon INTEGER,
                       color1 INTEGER, color2 INTEGER, color3 INTEGER, iconType INTEGER,
                       coins INTEGER, userCoins INTEGER
                   );"""
            )
            legacy.close()
            db = await connect(path)
            try:
                for table, expected in (
                    ("accounts", "youtubeurl"),
                    ("users", "creatorPoints"),
                    ("users", "isCreatorBanned"),
                    ("messages", "isNew"),
                ):
                    cursor = await db.execute(f"PRAGMA table_info({table})")
                    columns = {row["name"] for row in await cursor.fetchall()}
                    self.assertIn(expected, columns)
            finally:
                await db.close()

    async def test_comment_upload_runs_authorized_level_command_and_stores_comments(self):
        from gdps.comments_api import upload_level_comment

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                password = "test-password"
                await db.execute(
                    """INSERT INTO accounts
                       (accountID, userName, password, gjp2, isActive)
                       VALUES (801, 'LevelOwner', ?, ?, 1)""",
                    (hash_password(password), hash_gjp2(password)),
                )
                await db.execute(
                    "INSERT INTO users (isRegistered, extID, userName) VALUES (1, '801', 'LevelOwner')"
                )
                role = await db.execute(
                    "INSERT INTO roles (roleName, commandRenameOwn) VALUES ('Uploader', 1)"
                )
                await db.execute(
                    "INSERT INTO roleassign (roleID, accountID) VALUES (?, 801)",
                    (role.lastrowid,),
                )
                await db.execute(
                    """INSERT INTO levels (levelID, levelName, extID, userID)
                       VALUES (600, 'Before', '801', 1)"""
                )
                await db.commit()
                auth = {"accountID": "801", "gjp2": self._gjp2(password)}

                response = await upload_level_comment(
                    await self._request(
                        db,
                        {
                            **auth,
                            "gameVersion": "22",
                            "userName": "LevelOwner",
                            "levelID": "600",
                            "comment": "!rename After",
                        },
                    )
                )
                self.assertEqual(response.body, b"temp_0_Command executed successfully!")
                cursor = await db.execute(
                    "SELECT levelName FROM levels WHERE levelID=600"
                )
                self.assertEqual((await cursor.fetchone())["levelName"], "After")
                cursor = await db.execute("SELECT COUNT(*) FROM comments")
                self.assertEqual((await cursor.fetchone())[0], 0)

                response = await upload_level_comment(
                    await self._request(
                        db,
                        {
                            **auth,
                            "gameVersion": "19",
                            "userName": "LevelOwner",
                            "levelID": "600",
                            "comment": "A normal comment",
                        },
                    )
                )
                self.assertEqual(response.body, b"1")
                cursor = await db.execute("SELECT comment FROM comments")
                stored = str((await cursor.fetchone())["comment"])
                self.assertEqual(
                    __import__("base64").b64decode(stored).decode(),
                    "A normal comment",
                )
            finally:
                await db.close()

    async def test_user_score_submission_updates_stats_and_delta_action(self):
        from gdps.scores_api import update_user_score

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                password = "test-password"
                await db.execute(
                    """INSERT INTO accounts
                       (accountID, userName, password, gjp2, isActive)
                       VALUES (901, 'Player', ?, ?, 1)""",
                    (hash_password(password), hash_gjp2(password)),
                )
                await db.execute(
                    """INSERT INTO users
                       (isRegistered, extID, userName, stars, coins, demons,
                        userCoins, diamonds, moons)
                       VALUES (1, '901', 'Player', 4, 2, 1, 3, 1, 0)"""
                )
                await db.execute(
                    """INSERT INTO levels
                       (levelID, levelName, starDemon, starDemonDiff, levelLength)
                       VALUES (990, 'Rated', 1, 3, 0)"""
                )
                await db.commit()
                response = await update_user_score(
                    await self._request(
                        db,
                        {
                            "accountID": "901",
                            "gjp2": self._gjp2(password),
                            "userName": "Player",
                            "secret": "unused",
                            "stars": "10",
                            "demons": "2",
                            "icon": "5",
                            "color1": "1",
                            "color2": "2",
                            "coins": "4",
                            "userCoins": "8",
                            "diamonds": "3",
                            "moons": "1",
                            "dinfo": "990",
                            "sinfo": "1,2,3,4,5,6,7,8,9,10,11,12",
                        },
                    )
                )
                self.assertEqual(response.body, b"1")
                cursor = await db.execute(
                    "SELECT stars, coins, demons, dinfo, sinfo, pinfo FROM users WHERE extID='901'"
                )
                user = await cursor.fetchone()
                self.assertEqual((user["stars"], user["coins"], user["demons"]), (10, 4, 2))
                self.assertEqual(user["dinfo"], "2,0,0,0,0,0,0,0,0,0,0,0")
                self.assertEqual(user["sinfo"], "1,2,3,4,5,6,0,0")
                self.assertEqual(user["pinfo"], "7,8,9,10,11,12,0")
                cursor = await db.execute(
                    """SELECT type, value, value2, value3, value4, value5, value6
                       FROM actions WHERE type=9"""
                )
                action = await cursor.fetchone()
                self.assertEqual(
                    tuple(action),
                    (9, "6", "2", 1, 5, 2, 1),
                )
            finally:
                await db.close()

    async def test_level_and_platformer_score_routes_save_and_return_records(self):
        from gdps.scores_api import get_level_platformer_scores, get_level_scores

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                password = "test-password"
                await db.execute(
                    """INSERT INTO accounts
                       (accountID, userName, password, gjp2, isActive)
                       VALUES (902, 'Runner', ?, ?, 1)""",
                    (hash_password(password), hash_gjp2(password)),
                )
                await db.execute(
                    "INSERT INTO users (isRegistered, extID, userName) VALUES (1, '902', 'Runner')"
                )
                await db.commit()
                auth = {"accountID": "902", "gjp2": self._gjp2(password)}

                response = await get_level_scores(
                    await self._request(
                        db,
                        {
                            **auth,
                            "levelID": "700",
                            "percent": "100",
                            "s1": "8355",
                            "s2": "3993",
                            "s3": "4088",
                            "s9": "5820",
                        },
                    )
                )
                self.assertIn(b":3:100:6:1", response.body)
                cursor = await db.execute(
                    "SELECT percent, coins, attempts, clicks, time FROM levelscores"
                )
                self.assertEqual(tuple(await cursor.fetchone()), (100, 1, 1, 2, 3))

                response = await get_level_platformer_scores(
                    await self._request(
                        db,
                        {
                            **auth,
                            "levelID": "700",
                            "time": "50",
                            "points": "100",
                            "mode": "1",
                        },
                    )
                )
                self.assertIn(b":3:100:6:1", response.body)
                await get_level_platformer_scores(
                    await self._request(
                        db,
                        {
                            **auth,
                            "levelID": "700",
                            "time": "40",
                            "points": "120",
                            "mode": "1",
                        },
                    )
                )
                cursor = await db.execute(
                    "SELECT time, points FROM platscores WHERE accountID=902"
                )
                self.assertEqual(tuple(await cursor.fetchone()), (40, 120))
            finally:
                await db.close()

    async def test_friend_request_acceptance_and_profile_state(self):
        from gdps.social_api import (
            accept_friend_request,
            get_friend_requests,
            get_user_info,
            get_user_list,
            upload_friend_request,
        )

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                password = "test-password"
                for account_id, username in ((101, "Alice"), (102, "Bob")):
                    await db.execute(
                        """INSERT INTO accounts
                           (accountID, userName, password, gjp2, isActive)
                           VALUES (?, ?, ?, ?, 1)""",
                        (
                            account_id,
                            username,
                            hash_password(password),
                            hash_gjp2(password),
                        ),
                    )
                    await db.execute(
                        "INSERT INTO users (isRegistered, extID, userName) VALUES (1, ?, ?)",
                        (str(account_id), username),
                    )
                await db.commit()
                alice_auth = {
                    "accountID": "101",
                    "gjp2": self._gjp2(password),
                }
                bob_auth = {
                    "accountID": "102",
                    "gjp2": self._gjp2(password),
                    "gameVersion": "22",
                    "page": "0",
                }
                response = await upload_friend_request(
                    await self._request(
                        db, {**alice_auth, "toAccountID": "102", "comment": "Hello"}
                    )
                )
                self.assertEqual(response.body, b"1")

                response = await get_friend_requests(
                    await self._request(db, {**bob_auth, "getSent": "0"})
                )
                self.assertIn(b"1:Alice", response.body)
                self.assertIn(b":35:Hello", response.body)
                cursor = await db.execute("SELECT ID FROM friendreqs")
                request_id = int((await cursor.fetchone())["ID"])

                response = await accept_friend_request(
                    await self._request(db, {**bob_auth, "requestID": str(request_id)})
                )
                self.assertEqual(response.body, b"1")
                response = await get_user_list(
                    await self._request(db, {**alice_auth, "type": "0"})
                )
                self.assertIn(b"1:Bob", response.body)
                response = await get_user_info(
                    await self._request(
                        db,
                        {
                            **alice_auth,
                            "targetAccountID": "102",
                        },
                    )
                )
                self.assertIn(b":31:1:", response.body)
            finally:
                await db.close()

    async def test_private_message_round_trip_and_recipient_deletion(self):
        from gdps.messages_api import (
            delete_messages,
            download_message,
            get_messages,
            upload_message,
        )

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                password = "test-password"
                for account_id, username in ((201, "Sender"), (202, "Recipient")):
                    await db.execute(
                        """INSERT INTO accounts
                           (accountID, userName, password, gjp2, isActive, mS)
                           VALUES (?, ?, ?, ?, 1, 0)""",
                        (
                            account_id,
                            username,
                            hash_password(password),
                            hash_gjp2(password),
                        ),
                    )
                    await db.execute(
                        "INSERT INTO users (isRegistered, extID, userName) VALUES (1, ?, ?)",
                        (str(account_id), username),
                    )
                await db.commit()
                sender_auth = {
                    "accountID": "201",
                    "gjp2": self._gjp2(password),
                }
                recipient_auth = {
                    "accountID": "202",
                    "gjp2": self._gjp2(password),
                }
                response = await upload_message(
                    await self._request(
                        db,
                        {
                            **sender_auth,
                            "toAccountID": "202",
                            "subject": "Hello",
                            "body": "A private message",
                            "secret": "secret",
                        },
                    )
                )
                self.assertEqual(response.body, b"1")
                response = await get_messages(
                    await self._request(db, recipient_auth)
                )
                self.assertIn(b"6:Sender", response.body)
                cursor = await db.execute("SELECT messageID FROM messages")
                message_id = int((await cursor.fetchone())["messageID"])
                response = await download_message(
                    await self._request(
                        db, {**recipient_auth, "messageID": str(message_id)}
                    )
                )
                self.assertIn(b":5:A private message:", response.body)
                cursor = await db.execute(
                    "SELECT isNew FROM messages WHERE messageID=?", (message_id,)
                )
                self.assertEqual(int((await cursor.fetchone())["isNew"]), 1)
                response = await delete_messages(
                    await self._request(
                        db,
                        {
                            **recipient_auth,
                            "messageID": str(message_id),
                        },
                    )
                )
                self.assertEqual(response.body, b"1")
                cursor = await db.execute("SELECT count(*) FROM messages")
                self.assertEqual(int((await cursor.fetchone())[0]), 0)
            finally:
                await db.close()

    async def test_leaderboard_and_creator_records(self):
        from gdps.scores_api import get_creators, get_scores

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                password = "test-password"
                await db.execute(
                    """INSERT INTO accounts
                       (accountID, userName, password, gjp2, isActive)
                       VALUES (301, 'LeaderboardUser', ?, ?, 1)""",
                    (hash_password(password), hash_gjp2(password)),
                )
                await db.execute(
                    """INSERT INTO users
                       (isRegistered, extID, userName, stars, gameVersion, creatorPoints)
                       VALUES (1, '301', 'LeaderboardUser', 150, 22, 12.5)"""
                )
                await db.commit()
                auth = {
                    "accountID": "301",
                    "gjp2": self._gjp2(password),
                    "gameVersion": "22",
                }
                response = await get_scores(
                    await self._request(db, {**auth, "type": "top"})
                )
                self.assertIn(b"1:LeaderboardUser", response.body)
                self.assertIn(b":3:150:", response.body)
                response = await get_creators(await self._request(db, {}))
                self.assertIn(b"1:LeaderboardUser", response.body)
                self.assertIn(b":8:12", response.body)
            finally:
                await db.close()

    async def test_level_report_update_and_owner_delete_tools(self):
        from gdps.geometry_dash import decode_urlsafe_base64, encode_urlsafe_base64
        from gdps.level_tools_api import (
            delete_user_level,
            report_level,
            update_level_description,
        )
        import gdps.level_tools_api as level_tools

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = await connect(root / "gdps.sqlite3")
            try:
                password = "test-password"
                await db.execute(
                    """INSERT INTO accounts
                       (accountID, userName, password, gjp2, isActive)
                       VALUES (401, 'LevelOwner', ?, ?, 1)""",
                    (hash_password(password), hash_gjp2(password)),
                )
                cursor = await db.execute(
                    """INSERT INTO users (isRegistered, extID, userName)
                       VALUES (1, '401', 'LevelOwner')"""
                )
                user_id = int(cursor.lastrowid)
                await db.execute(
                    """INSERT INTO levels (levelID, levelName, userID, extID)
                       VALUES (42, 'Owned level', ?, '401')""",
                    (user_id,),
                )
                await db.commit()
                auth = {
                    "accountID": "401",
                    "gjp2": self._gjp2(password),
                }

                response = await report_level(
                    await self._request(db, {"levelID": "42"})
                )
                self.assertEqual(response.body, b"1")
                response = await report_level(
                    await self._request(db, {"levelID": "42"})
                )
                self.assertEqual(response.body, b"-1")

                encoded = encode_urlsafe_base64(b"<c2>description")
                response = await update_level_description(
                    await self._request(
                        db, {**auth, "levelID": "42", "levelDesc": encoded}
                    )
                )
                self.assertEqual(response.body, b"1")
                cursor = await db.execute(
                    "SELECT levelDesc FROM levels WHERE levelID=42"
                )
                self.assertEqual(
                    decode_urlsafe_base64((await cursor.fetchone())["levelDesc"]),
                    b"<c2>description</c>",
                )

                levels_dir = root / "data" / "levels"
                levels_dir.mkdir(parents=True)
                level_file = levels_dir / "42"
                level_file.write_text("level-data", encoding="utf-8")
                with patch.object(level_tools, "LEVELS_PATH", levels_dir):
                    response = await delete_user_level(
                        await self._request(db, {**auth, "levelID": "42"})
                    )
                self.assertEqual(response.body, b"1")
                self.assertFalse(level_file.exists())
                self.assertEqual(
                    (levels_dir / "deleted" / "42").read_text(encoding="utf-8"),
                    "level-data",
                )
            finally:
                await db.close()

    async def test_session_grant_caches_valid_gjp_per_ip_for_one_hour(self):
        import base64
        from gdps.game_auth import authenticated_account

        with tempfile.TemporaryDirectory() as directory:
            db = await connect(Path(directory) / "gdps.sqlite3")
            try:
                password = "test-password"
                await db.execute(
                    """INSERT INTO accounts
                       (accountID, userName, password, gjp2, isActive)
                       VALUES (9, 'Player', ?, ?, 1)""",
                    (hash_password(password), hash_gjp2(password)),
                )
                await db.commit()
                encrypted = base64.b64encode(xor_cipher(password.encode(), 37526)).decode()
                form = {"accountID": ["9"], "gjp": [encrypted]}
                with patch("gdps.game_auth.settings", replace(settings, session_grants=True)):
                    self.assertIsNotNone(await authenticated_account(db, form, "127.0.0.1"))
                    await db.execute("UPDATE accounts SET password = 'invalid' WHERE accountID = 9")
                    await db.commit()
                    self.assertIsNotNone(await authenticated_account(db, form, "127.0.0.1"))
                    self.assertIsNone(await authenticated_account(db, form, "127.0.0.2"))
            finally:
                await db.close()


class MigrationTests(unittest.TestCase):
    def test_sftp_unknown_host_requires_matching_sha256_fingerprint(self):
        class Key:
            def asbytes(self):
                return b"host key"

            def get_name(self):
                return "ssh-ed25519"

        class HostKeys:
            def __init__(self):
                self.added = []

            def add(self, hostname, key_type, key):
                self.added.append((hostname, key_type, key))

        class Client:
            def __init__(self):
                self.host_keys = HostKeys()

            def get_host_keys(self):
                return self.host_keys

        key = Key()
        client = Client()
        with self.assertRaises(HostKeyVerificationError) as caught:
            _PinnedHostKeyPolicy("").missing_host_key(client, "old.example", key)
        fingerprint = caught.exception.fingerprint
        self.assertTrue(fingerprint.startswith("SHA256:"))
        self.assertEqual(client.host_keys.added, [])

        _PinnedHostKeyPolicy(fingerprint).missing_host_key(client, "old.example", key)
        self.assertEqual(len(client.host_keys.added), 1)

        with self.assertRaises(HostKeyVerificationError) as mismatch:
            _PinnedHostKeyPolicy("SHA256:wrong").missing_host_key(
                client, "old.example", key
            )
        self.assertTrue(mismatch.exception.mismatch)

    def test_imports_phpmyadmin_quick_sql_dump(self):
        dump = b"""-- phpMyAdmin SQL Dump
/*!40101 SET NAMES utf8mb4 */;
DROP TABLE IF EXISTS `accounts`;
CREATE TABLE `accounts` (
  `accountID` int(11) NOT NULL AUTO_INCREMENT,
  `userName` varchar(30) NOT NULL,
  `note` text
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT INTO `accounts` (`accountID`, `userName`, `note`) VALUES
(3, 'Migrated', 'line\\nquote\\'s'),
(4, 'Second', NULL);
ALTER TABLE `accounts`
  ADD PRIMARY KEY (`accountID`),
  ADD UNIQUE KEY `userName` (`userName`);
ALTER TABLE `accounts` AUTO_INCREMENT = 10;
ALTER TABLE `accounts` ENGINE=InnoDB;
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "database.sqlite3"
            target = sqlite3.connect(path)
            target.execute("CREATE TABLE accounts (accountID INTEGER PRIMARY KEY, userName TEXT)")
            target.execute("INSERT INTO accounts VALUES (1, 'Old')")
            target.commit()
            target.close()

            self.assertEqual(_copy_sql_dump(dump, path), 2)

            target = sqlite3.connect(path)
            try:
                self.assertEqual(
                    target.execute(
                        "SELECT accountID, userName, note FROM accounts ORDER BY accountID"
                    ).fetchall(),
                    [(3, "Migrated", "line\nquote's"), (4, "Second", None)],
                )
                unique_indexes = [
                    row[1] for row in target.execute("PRAGMA index_list(accounts)") if row[2]
                ]
                self.assertEqual(len(unique_indexes), 1)
                self.assertEqual(
                    target.execute("PRAGMA table_info(accounts)").fetchall()[0][5],
                    1,
                )
            finally:
                target.close()

    def test_file_only_migration_does_not_need_database_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage_file = Path("data/levels/42")

            def stage_assets(credentials, stage):
                target = stage / stage_file
                target.parent.mkdir(parents=True)
                target.write_bytes(b"level")
                return 1

            with patch("gdps.migration._stage_assets", side_effect=stage_assets):
                result = _run_migration(
                    None,
                    SFTPCredentials("old.example", 22, "user", "password"),
                    root / "data/gdps.sqlite3",
                    root,
                    None,
                    False,
                    True,
                )

            self.assertEqual(result, {"rows": 0, "files": 1})
            self.assertEqual((root / stage_file).read_bytes(), b"level")

    def test_database_only_migration_does_not_need_sftp_credentials(self):
        dump = b"""CREATE TABLE `accounts` (`accountID` int NOT NULL);
INSERT INTO `accounts` (`accountID`) VALUES (7);
"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "data/gdps.sqlite3"
            result = _run_migration(
                None,
                None,
                database,
                root,
                dump,
                True,
                False,
            )
            target = sqlite3.connect(database)
            try:
                self.assertEqual(
                    target.execute("SELECT accountID FROM accounts").fetchall(),
                    [(7,)],
                )
            finally:
                target.close()

            self.assertEqual(result, {"rows": 1, "files": 0})
            backups = list((root / "data/backups").glob("pre-migration-*.sqlite3"))
            self.assertEqual(len(backups), 1)

    def test_import_replaces_rows_and_preserves_unique_indexes(self):
        columns = [
            {"Field": "accountID", "Type": "int(11)", "Null": "NO", "Default": None, "Key": "PRI"},
            {"Field": "userName", "Type": "varchar(30)", "Null": "NO", "Default": None, "Key": "UNI"},
            {"Field": "password", "Type": "varchar(255)", "Null": "NO", "Default": None, "Key": ""},
            {"Field": "isActive", "Type": "tinyint(1)", "Null": "NO", "Default": 1, "Key": ""},
        ]
        indexes = [
            {"Key_name": "PRIMARY", "Seq_in_index": 1, "Column_name": "accountID", "Non_unique": 0},
            {"Key_name": "userName", "Seq_in_index": 1, "Column_name": "userName", "Non_unique": 0},
        ]

        class Cursor:
            def __init__(self):
                self.rows = []

            def execute(self, query):
                if query == "SHOW TABLES":
                    self.rows = [{"Tables_in_gdps": "accounts"}]
                elif query.startswith("SHOW FULL COLUMNS"):
                    self.rows = columns
                elif query.startswith("SHOW INDEX"):
                    self.rows = indexes
                elif query.startswith("SELECT "):
                    self.rows = [{
                        "accountID": 3,
                        "userName": "Migrated",
                        "password": "hash",
                        "isActive": 1,
                    }]

            def fetchall(self):
                return self.rows

            def fetchmany(self, size):
                rows, self.rows = self.rows[:size], self.rows[size:]
                return rows

            def close(self):
                pass

        class Connection:
            def cursor(self, dictionary=False):
                return Cursor()

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "database.sqlite3"
            target = sqlite3.connect(path)
            target.execute("CREATE TABLE accounts (accountID INTEGER PRIMARY KEY, userName TEXT)")
            target.execute("INSERT INTO accounts VALUES (1, 'Old')")
            target.commit()
            target.close()
            with patch("gdps.migration._connect_mysql", return_value=Connection()):
                self.assertEqual(
                    _copy_database(
                        MySQLCredentials("localhost", 3306, "user", "", "gdps"),
                        path,
                    ),
                    1,
                )

            target = sqlite3.connect(path)
            try:
                self.assertEqual(
                    target.execute("SELECT accountID, userName FROM accounts").fetchall(),
                    [(3, "Migrated")],
                )
                unique_indexes = [
                    row[1] for row in target.execute("PRAGMA index_list(accounts)") if row[2]
                ]
                self.assertEqual(len(unique_indexes), 1)
            finally:
                target.close()

    def test_sftp_source_discovers_common_webroot_and_copies_nested_files(self):
        class Entry:
            def __init__(self, filename, mode):
                self.filename = filename
                self.st_mode = mode

        class SFTP:
            directories = {"public_html/data/levels", "public_html/data/levels/sub"}

            def lstat(self, path):
                if path in self.directories:
                    return type("Attributes", (), {"st_mode": stat.S_IFDIR})()
                raise FileNotFoundError(path)

            def listdir_attr(self, path):
                if path == "public_html/data/levels":
                    return [
                        Entry("one", stat.S_IFREG),
                        Entry("sub", stat.S_IFDIR),
                        Entry("linked", stat.S_IFLNK),
                    ]
                if path == "public_html/data/levels/sub":
                    return [Entry("two", stat.S_IFREG)]
                return []

            def open(self, path, mode):
                return io.BytesIO(path.encode())

        with tempfile.TemporaryDirectory() as directory:
            sftp = SFTP()
            self.assertEqual(_webroot(sftp), "public_html")
            copied = _download_tree(
                sftp, "public_html/data/levels", Path(directory) / "levels"
            )
            self.assertEqual(copied, 2)
            self.assertEqual(
                (Path(directory) / "levels" / "one").read_bytes(),
                b"public_html/data/levels/one",
            )
            self.assertEqual(
                (Path(directory) / "levels" / "sub" / "two").read_bytes(),
                b"public_html/data/levels/sub/two",
            )
            self.assertFalse((Path(directory) / "levels" / "linked").exists())

    def test_sftp_stages_level_files_and_account_saves(self):
        class Entry:
            def __init__(self, filename, mode):
                self.filename = filename
                self.st_mode = mode

        class SFTP:
            directories = {
                "public_html/data/levels",
                "public_html/data/accounts",
                "public_html/data/accounts/keys",
            }

            def lstat(self, path):
                if path in self.directories:
                    return type("Attributes", (), {"st_mode": stat.S_IFDIR})()
                raise FileNotFoundError(path)

            def listdir_attr(self, path):
                if path == "public_html/data/levels":
                    return [Entry("42", stat.S_IFREG)]
                if path == "public_html/data/accounts":
                    return [Entry("17", stat.S_IFREG), Entry("keys", stat.S_IFDIR)]
                if path == "public_html/data/accounts/keys":
                    return [Entry("17", stat.S_IFREG)]
                return []

            def open(self, path, mode):
                return io.BytesIO(path.encode())

            def close(self):
                pass

        class Client:
            def close(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            sftp = SFTP()
            credentials = SFTPCredentials("old.example", 22, "user", "password")
            with patch("gdps.migration._connect_sftp", return_value=(Client(), sftp)):
                copied = _stage_assets(credentials, Path(directory))
            self.assertEqual(copied, 3)
            self.assertTrue((Path(directory) / "data/levels/42").is_file())
            self.assertTrue((Path(directory) / "data/accounts/17").is_file())
            self.assertTrue((Path(directory) / "data/accounts/keys/17").is_file())


class CloudflaredTests(unittest.TestCase):
    def test_enabling_cloudflared_downloads_before_requiring_token(self):
        payload = b"verified test binary"
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {
                "CLOUDFLARED_ENABLED": "false",
                "CLOUDFLARED_TOKEN": "",
                "CLOUDFLARED_PATH": str(Path(directory) / "cloudflared"),
                "CLOUDFLARED_SHA256": hashlib.sha256(payload).hexdigest(),
            },
        ):
            disabled = load_settings()
            with patch(
                "gdps.cloudflared.urllib.request.urlopen",
                return_value=io.BytesIO(payload),
            ) as download:
                self.assertIsNone(asyncio.run(start_tunnel(disabled)))
                download.assert_not_called()

                os.environ["CLOUDFLARED_ENABLED"] = "true"
                enabled = load_settings()
                with self.assertRaisesRegex(
                    RuntimeError, "CLOUDFLARED_ENABLED requires CLOUDFLARED_TOKEN"
                ):
                    asyncio.run(start_tunnel(enabled))
                download.assert_called_once()
                self.assertEqual(enabled.cloudflared_path.read_bytes(), payload)

    def test_binary_is_written_only_after_checksum_validation(self):
        payload = b"trusted test binary"
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / "cloudflared"
            configured = replace(
                settings,
                cloudflared_version="2026.1.0",
                cloudflared_sha256=hashlib.sha256(payload).hexdigest(),
                cloudflared_path=binary,
            )
            with patch("gdps.cloudflared.urllib.request.urlopen", return_value=io.BytesIO(payload)):
                _download_verified(configured)
            self.assertEqual(binary.read_bytes(), payload)
            self.assertTrue(binary.stat().st_mode & 0o100)

            bad_config = replace(configured, cloudflared_sha256="0" * 64)
            with patch("gdps.cloudflared.urllib.request.urlopen", return_value=io.BytesIO(payload)):
                with self.assertRaisesRegex(RuntimeError, "SHA-256"):
                    _download_verified(bad_config)
            self.assertEqual(binary.read_bytes(), payload)

    def test_macos_archive_is_verified_before_extracting_binary(self):
        executable = b"cloudflared test executable"
        archive_buffer = io.BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
            entry = tarfile.TarInfo("cloudflared")
            entry.size = len(executable)
            archive.addfile(entry, io.BytesIO(executable))
        archive_bytes = archive_buffer.getvalue()
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / "cloudflared"
            configured = replace(
                settings,
                cloudflared_version="2026.12.0",
                cloudflared_sha256=hashlib.sha256(archive_bytes).hexdigest(),
                cloudflared_path=binary,
            )
            with (
                patch("gdps.cloudflared.platform.system", return_value="Darwin"),
                patch("gdps.cloudflared.platform.machine", return_value="arm64"),
                patch(
                    "gdps.cloudflared.urllib.request.urlopen",
                    return_value=io.BytesIO(archive_bytes),
                ),
            ):
                _download_verified(configured)
            self.assertEqual(binary.read_bytes(), executable)
            self.assertEqual(
                Path(str(binary) + ".sha256").read_text(encoding="ascii").strip(),
                configured.cloudflared_sha256,
            )


class SelfUpdateTests(unittest.TestCase):
    def test_update_copies_code_but_preserves_runtime_files(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("Python-GMDprivateServer-master/main.py", "updated code")
            archive.writestr("Python-GMDprivateServer-master/.env", "secret")
            archive.writestr("Python-GMDprivateServer-master/.ENV", "secret")
            archive.writestr(
                "Python-GMDprivateServer-master/data/gdps.sqlite3", "database"
            )
            archive.writestr(
                "Python-GMDprivateServer-master/tools/logs/cplog.txt", "log"
            )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text("keep secret", encoding="utf-8")
            (root / "data").mkdir()
            (root / "data/gdps.sqlite3").write_text("keep database", encoding="utf-8")
            (root / "tools/logs").mkdir(parents=True)
            (root / "tools/logs/cplog.txt").write_text("keep log", encoding="utf-8")

            with patch(
                "gdps.self_update.urllib.request.urlopen",
                return_value=io.BytesIO(buffer.getvalue()),
            ) as urlopen:
                updated = update_from_core(root)

            self.assertIn("refs/heads/master.zip", urlopen.call_args.args[0].full_url)
            self.assertEqual(updated, 1)
            self.assertEqual((root / "main.py").read_text(encoding="utf-8"), "updated code")
            self.assertEqual((root / ".env").read_text(encoding="utf-8"), "keep secret")
            self.assertFalse((root / ".ENV").exists())
            self.assertEqual(
                (root / "data/gdps.sqlite3").read_text(encoding="utf-8"),
                "keep database",
            )
            self.assertEqual(
                (root / "tools/logs/cplog.txt").read_text(encoding="utf-8"),
                "keep log",
            )

    def test_update_rejects_archive_path_traversal(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                "Python-GMDprivateServer-master/../../outside.txt",
                "outside",
            )

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, "unexpected path"):
                _apply_archive(Path(directory), buffer.getvalue())
            self.assertFalse((Path(directory).parent / "outside.txt").exists())


if __name__ == "__main__":
    unittest.main()
