# GMDprivateServer
## Geometry Dash Private Server
Basically a Geometry Dash Server Emulator

Supported version of Geometry Dash: 1.0 - 2.2 (some 2.2 features are not implemented)

## Python port (in progress)

The Python service uses FastAPI and an internal SQLite database while retaining
the original `.php` API paths. The current port includes game APIs, account and
social features, levels and lists, scores and comments, dashboards, moderation,
tools, bots, maintenance jobs, and the owner control panel. Exact-path auditing
found the remaining unmatched PHP files to be configuration, shared-library,
and localization resources rather than public route scripts. Path coverage
does not guarantee complete feature parity; known behavior gaps are documented
below. Legacy PHP files are retained during migration.

### Run the Python service

1. Install Python 3.10 or newer and install dependencies with
   `python -m pip install -r requirements.txt`.
2. Copy `.env.example` to `.env`.
3. Set the `OWNER_ACCOUNT_ID` for the existing GDPS owner account. On startup,
   an empty or `replace-with...` `SESSION_SECRET` is replaced in `.env` with a
   generated 32-character secret and used immediately.
4. Start the server with `python main.py`. It listens on port 8080 by default.
   The console reports the resolved SQLite and `.env` paths on startup.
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
   The owner panel is at `/control/`; dashboard metrics are at
   `/control/dashboard`, and authorized moderation logs and leaderboard ban
   controls are at `/control/moderation`. The legacy-style public activity
   dashboard, daily history, map packs, gauntlets, and report list are
   available under `/dashboard/` and `/tools/stats/`. Signed-in accounts can
   view their unlisted levels at `/dashboard/account/unlisted.php`. Legacy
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

The SQLite schema for the currently ported functions is created automatically
at `DATABASE_PATH`; the full legacy schema is populated by the optional importer.
`SESSION_COOKIE_SECURE` should be `true` when the panel is accessed over HTTPS;
set it to `false` only for local HTTP development.
Run the focused Python tests with `python -m unittest discover -s tests -v`.

Discord callback routes use `DISCORD_ENABLED`, `DISCORD_SECRET`, and
`DISCORD_BOT_TOKEN`; the integration remains disabled by default.

### Owner controls and migration

The owner account ID is configured with `OWNER_ACCOUNT_ID`. The owner can
assign or remove the `moderator` panel role. Legacy moderation-log and
leaderboard-ban operations additionally honor the imported `toolModactions`
and `toolLeaderboardsban` role permissions; the configured owner can always
perform them.

To migrate data, configure `MIGRATION_SOURCE_PATH` and all `MIGRATION_MYSQL_*`
settings in `.env`, restart, and submit the explicit `OVERWRITE` confirmation
from the owner panel. The migration makes a SQLite backup under `data/backups`
and replaces matching database tables and files. Matching files under
`data/levels`, `songs`, and `sfx` may be overwritten. Review the source and
destination carefully before confirming. This first importer copies database
tables and those asset directories; it does not migrate PHP application code.

Raw SQLite commands are disabled by default. Enabling `ALLOW_RAW_SQL=true`
exposes an owner-only control-panel form that can change or delete database
data.

To enable Cloudflared, set `CLOUDFLARED_ENABLED=true`, provide a tunnel token,
and restart. `.env.example` pins release `2026.12.0` and includes the
official SHA-256 digests for supported Linux, macOS, and Windows architectures.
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

The migration is not complete and legacy PHP files must not be deleted yet.
Cross-server level import and reupload-to-another-server tools are now
available at `/tools/levelReupload.php` and `/tools/levelToGD.php`. Scheduled
jobs, cleanup scripts, and non-Discord bot endpoints under `tools/cron/`,
`tools/cleanup/`, and `tools/bot/` have been ported.
The unmatched PHP resources are configuration, shared-library, and
localization files rather than public route scripts; path matching is not a
feature-parity score. Localization is partial: many dashboard labels remain
English-only. Missing song lookups use bounded HTTPS requests to fixed
Geometry Dash and Newgrounds endpoints and cache valid discoveries.
Account sync now decrypts Defuse v2 password-protected saves and clears the
legacy key file after successful conversion. Password-based sync is required
for those saves; a GJP2-only request cannot unlock a password-protected key.

See the [backwards compatibility section](https://github.com/Cvolton/GMDprivateServer/wiki/Deliberate-differences-from-real-GD)
for information about the original server.

### Branches
- master - This is the main version of the server.
- untested - This branch contains the newest breaking changes. Note that this branch has virtually no support and therefore you're on your own if stuff breaks.

### Legacy PHP server

The original PHP/MySQL setup instructions and update scripts apply only to the
legacy server and are not used by the Python service.

### Credits
Base for account settings and the private messaging system by someguy28

Using this for XOR encryption - https://github.com/sathoro/php-xor-cipher - (incl/lib/XORCipher.php)

Using this for cloud save encryption - https://github.com/defuse/php-encryption - (incl/lib/defuse-crypto.phar)

Most of the stuff in generateHash.php has been figured out by pavlukivan and Italian APK Downloader, so credits to them
