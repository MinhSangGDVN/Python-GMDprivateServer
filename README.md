# GMDprivateServer
## Geometry Dash Private Server
Basically a Geometry Dash Server Emulator

Supported version of Geometry Dash: 1.0 - 2.2 (some 2.2 features are not implemented)

## Python service

The Python service uses FastAPI and an internal SQLite database while retaining
the original `.php` API paths for client compatibility. The legacy PHP
application sources have been removed. The Python service includes game APIs,
account and social features, levels and lists, scores and comments, dashboards,
moderation, tools, bots, maintenance jobs, and the owner control panel. Matching
an old URL does not guarantee exact feature parity; known behavior differences
are documented below.

### Run the Python service

1. Install Python 3.10 or newer and install dependencies with
   `python -m pip install -r requirements.txt`.
2. Copy `.env.example` to `.env`.
3. Set `GDPS_NAME` to the name shown throughout the dashboard and set
   `OWNER_ACCOUNT_ID` for the existing GDPS owner account. On startup,
   an empty or `replace-with...` `SESSION_SECRET` is replaced in `.env` with a
   generated 32-character secret and used immediately.
4. Set `SERVER_PORT` in `.env` if needed (default `8080`), then start the server
   with `python main.py`. Configure the Cloudflare Tunnel public hostname's
   origin service to use `http://localhost:<SERVER_PORT>`. The console reports
   the resolved SQLite and `.env` paths on startup.
5. Implemented game endpoints include
   `/accounts/registerGJAccount.php`, `/accounts/loginGJAccount.php`,
   `/getGJUserInfo.php`, `/getGJUsers.php`, `/getGJUserList.php`,
   `/getGJMessages.php`, `/getGJScores.php`, `/getGJCreators.php`,
   `/getGJLevels.php`, `/uploadGJLevel.php`, `/downloadGJLevel.php`, and
   `/getGJDailyLevel.php`. Map-pack and gauntlet downloads are available at
   `/getGJMapPacks.php` and `/getGJGauntlets.php`; level lists support browsing
   through `/getGJLevelLists.php` and authenticated create/update/delete at
   `/uploadGJLevelList.php` and `/deleteGJLevelList.php`. Likes, ratings, and
   rating suggestions use the original game routes. Comments include
   `/uploadGJComment.php`,
   `/getGJComments.php`, `/uploadGJAccComment.php`, and the account-comment
   routes; score submissions include `/updateGJUserScore.php`,
   `/getGJLevelScores.php`, and `/getGJLevelScoresPlat.php`. Level commands
   honor legacy `roles`/`roleassign` permissions, while the configured owner
   is treated as an administrator. Level tools also include
   `/updateGJDesc.php`, `/deleteGJLevelUser.php`, and `/reportGJLevel.php`.
   Discord callback routes are available under `/tools/bot/discordLink*.php`
   when explicitly enabled in `.env`.
   GD 2.209-specific endpoints such as `/reportGJContent.php`,
   `/followGJUser.php`, `/syncGJFollowing.php`, `/getGJSongUsage.php`, and
   the `adminGet*.php` routes are not implemented and currently return 404;
   wire-compatible support needs verified request/response captures. The
   existing `/downloadGJLevel22.php` route serves level data for 2.2 clients.
   The owner panel is at `/control/`; the owner can pull the latest `master`
   code from the panel's "Update code from core" action. It preserves `.env`,
   `data/`, and logs; restart the server after a successful update. Dashboard
   metrics are at `/control/dashboard`, and authorized moderation logs and
   leaderboard ban controls are at `/control/moderation`. The legacy-style
   public activity dashboard, daily history, map packs, gauntlets, and report
   list are available under `/dashboard/` and `/tools/stats/`. The responsive dashboard
   includes server metric cards, recent and monthly upload trends, searchable
   public account and level directories, account registration, and shortcuts to
   common tools. The root `index.html` redirects visitors to `/dashboard/` by
   default and can be edited to customize the root page. The dashboard uses
   `logo.png` for its brand mark and `GDPS_NAME` for its displayed server name.
   Signed-in users see logout instead of login/registration; management links
   are shown only to accounts with the relevant privileges. The owner, an
   administrator, or an account with `toolGauntletManage` can manage gauntlet
   level slots at `/dashboard/gauntlets/manage`. Dashboard,
   statistics, and admin tool pages
   share the restrained responsive interface described in `SKILL.md`.
   Signed-in accounts can view their unlisted levels at
   `/dashboard/account/unlisted.php`. Legacy
   statistics endpoints include `/tools/stats/stats.php`,
   `/tools/stats/songList.php`, `/tools/stats/top24h.php`,
   `/tools/stats/vipList.php`, and `/tools/stats/noLogIn.php`.
   Read-only bot endpoints are available under `/tools/bot/`. Maintenance
   tasks and cleanup require `GDPS_CRON_TOKEN` and a POST request with that
   value in the `X-Cron-Token` header; they stay disabled when the token is
   unset. Public song reupload routes are `/tools/songAdd.php` and
   `/dashboard/reupload/songAdd.php`; linking a remote account is available at
   `/tools/linkAcc.php`.
   Dashboard login/logout and language-selection paths are also retained.
   Localization catalogs cover 14 languages; UI localization is partial.
   Moderators with `toolLeaderboardsban` can use `/tools/revertLikes.php`;
   changes are recorded in the moderation log.

The dashboard's `/dashboard/downloads` page supports optional HTTPS links set
with `GDPS_DOWNLOAD_ANDROID_URL`, `GDPS_DOWNLOAD_IOS_URL`,
`GDPS_DOWNLOAD_WINDOWS_URL`, `GDPS_DOWNLOAD_MACOS_URL`, and
`GDPS_DOWNLOAD_GEODE_URL`. Unconfigured platforms are marked unavailable;
admins are shown the missing variable names. Set them in `.env` and restart
the service to publish the links.

The SQLite schema for the currently ported functions is created automatically
at `DATABASE_PATH`; the full legacy schema is populated by the optional importer.
`SESSION_COOKIE_SECURE` should be `true` when the panel is accessed over HTTPS;
set it to `false` only for local HTTP development.
Run the focused Python tests with `python -m unittest discover -s tests -v`.

Discord callback routes use `DISCORD_ENABLED`, `DISCORD_SECRET`, and
`DISCORD_BOT_TOKEN`; the integration remains disabled by default.

### Quick deployment and updates on Pterodactyl

For a new server, create a Python server with an empty persistent directory,
open its console, and clone the repository into that directory:

```sh
git clone --branch master --single-branch \
  https://github.com/MinhSangGDVN/Python-GMDprivateServer.git .
python -m pip install -r requirements.txt
```

Copy `.env.example` to `.env`, configure the owner and any download URLs, and
set the Pterodactyl startup command to `python main.py`. Keep `.env` and the
`data/` directory on the server's persistent volume.

To update an existing checkout, stop the server first, then run this as
`update_server.py` in the repository directory. It verifies the configured
GitHub origin and fast-forwards the tracked files (including `main.py`); it
does not replace this application entry point with updater code:

```python
from pathlib import Path
import subprocess

server_root = Path(__file__).resolve().parent
origin = subprocess.run(
    ["git", "-C", str(server_root), "remote", "get-url", "origin"],
    check=True,
    capture_output=True,
    text=True,
).stdout.strip()
allowed_origins = {
    "https://github.com/MinhSangGDVN/Python-GMDprivateServer",
    "https://github.com/MinhSangGDVN/Python-GMDprivateServer.git",
}
if origin not in allowed_origins:
    raise RuntimeError(f"Unexpected Git origin: {origin}")

subprocess.run(
    ["git", "-C", str(server_root), "pull", "--ff-only", "origin", "master"],
    check=True,
)
```

Run the updater with `python update_server.py`.
After it finishes, run `python -m pip install -r requirements.txt` again if
dependencies changed, then start the server. `--ff-only` refuses to overwrite
local tracked edits or diverged history; review/back up those changes rather
than using a destructive reset. `.env` and ignored runtime data remain local.

### Owner controls and migration

The owner account ID is configured with `OWNER_ACCOUNT_ID`. The owner can
assign or remove the `moderator` panel role. Legacy moderation-log and
leaderboard-ban operations additionally honor the imported `toolModactions`
and `toolLeaderboardsban` role permissions; the configured owner can always
perform them.

To migrate data, open the owner panel and choose database migration, file
migration, or both. For the database, upload a UTF-8 `.sql` Quick export from
phpMyAdmin or enter the old server's MySQL login details. The SQL importer
supports phpMyAdmin `CREATE TABLE`, `INSERT`, and common index/`AUTO_INCREMENT`
`ALTER TABLE` statements.
File migration uses SFTP to find `data/levels`, `data/accounts` (including
account saves), `songs`, and `sfx` in the SFTP home or a common webroot
directory (`public_html`, `htdocs`, `www`, or `httpdocs`); it does not require
database credentials. Database-only migration does not require SFTP. A SQLite
backup is created under `data/backups` before replacing database tables. The
old server's SSH host key is verified using a SHA256 fingerprint. On the first
attempt, verify the displayed fingerprint with your hosting provider before
entering it in the SFTP fingerprint field. Use HTTPS to submit a SQL dump,
credentials, or fingerprint; SQL uploads are limited to 50 MiB.
Level editor payloads are stored in `data/levels/<levelID>`; database-only
migration may therefore leave levels without playable object data. Use file
migration as well, or restore the matching level files.
Legacy level files stored as Base64-wrapped gzip (`H4sI...`) or raw gzip are
unwrapped before the game protocol response is encoded. An empty or unreadable
file falls back to `levels.levelString` when a database copy is available. For
modern clients, `kS1` payloads are zlib/Base64 encoded while `kS38` payloads
remain raw; invalid or oversized stored data fails closed and is logged.

Raw SQLite commands are disabled by default. Enabling `ALLOW_RAW_SQL=true`
exposes an owner-only control-panel form that can change or delete database
data.

To enable Cloudflared, set `CLOUDFLARED_ENABLED=true`, provide a tunnel token,
and restart. Enabling it downloads the verified binary on startup; if the token
is missing, the binary is still downloaded and startup reports the missing-token
error. Release `2026.12.0` and its official SHA-256 digests for supported
Linux, macOS, and Windows architectures are preconfigured; existing `.env` files
do not need checksum entries for this pinned release.
The server selects the matching digest, verifies the downloaded release asset,
and stores the executable at `data/bin/cloudflared`. See the
[official Cloudflared release](https://github.com/cloudflare/cloudflared/releases/tag/2026.12.0)
before changing the pinned release or digests.

Legacy security settings, including `SESSION_GRANTS`,
`UNREGISTERED_SUBMISSIONS`, and `PREACTIVATE_ACCOUNTS`, are configured through
environment variables. The account-activation tool supports
`CAPTCHA_TYPE=0` (off), `1` (hCaptcha), `2` (Cloudflare Turnstile), or `3`
(Google reCAPTCHA); set the selected provider's site key and secret in `.env`.
The old `ENABLE_CAPTCHA` option remains a fallback when `CAPTCHA_TYPE` is
unset. Daily-chest challenge/reward and top-artist API routes are implemented;
translation catalogs are available for 14 languages and are used by the
control-panel navigation, statistics pages, and song reupload form. Dashboard
localization remains incomplete.

Cross-server level import and reupload-to-another-server tools are available at
`/tools/levelReupload.php` and `/tools/levelToGD.php`. Scheduled jobs, cleanup
scripts, and non-Discord bot endpoints under `tools/cron/`, `tools/cleanup/`,
and `tools/bot/` are implemented. Localization is partial: many dashboard
labels remain English-only. Missing song lookups use bounded HTTPS requests to fixed
Geometry Dash and Newgrounds endpoints and cache valid discoveries.
Account sync now decrypts Defuse v2 password-protected saves and clears the
legacy key file after successful conversion. Password-based sync is required
for those saves; a GJP2-only request cannot unlock a password-protected key.

See the [backwards compatibility section](https://github.com/Cvolton/GMDprivateServer/wiki/Deliberate-differences-from-real-GD)
for information about the original server.

### Branches
- master - This is the main version of the server.
- untested - This branch contains the newest breaking changes. Note that this branch has virtually no support and therefore you're on your own if stuff breaks.

### Legacy endpoint compatibility

Clients may continue using the original `.php` endpoint paths; FastAPI handles
these routes directly. No PHP runtime or PHP application source is included.

### Credits
Base for account settings and the private messaging system by someguy28

Using this for XOR encryption - https://github.com/sathoro/php-xor-cipher - (incl/lib/XORCipher.php)

Using this for cloud save encryption - https://github.com/defuse/php-encryption - (incl/lib/defuse-crypto.phar)

Most of the stuff in generateHash.php has been figured out by pavlukivan and Italian APK Downloader, so credits to them
