from __future__ import annotations

from pathlib import Path

import aiosqlite

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS accounts (
    accountID INTEGER PRIMARY KEY AUTOINCREMENT,
    userName TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password TEXT NOT NULL,
    gjp2 TEXT,
    email TEXT NOT NULL DEFAULT '',
    isActive INTEGER NOT NULL DEFAULT 1,
    registerDate INTEGER NOT NULL DEFAULT 0,
    isAdmin INTEGER NOT NULL DEFAULT 0,
    discordID INTEGER NOT NULL DEFAULT 0,
    discordLinkReq INTEGER NOT NULL DEFAULT 0,
    mS INTEGER NOT NULL DEFAULT 0,
    frS INTEGER NOT NULL DEFAULT 0,
    cS INTEGER NOT NULL DEFAULT 0,
    youtubeurl TEXT NOT NULL DEFAULT '',
    twitter TEXT NOT NULL DEFAULT '',
    twitch TEXT NOT NULL DEFAULT '',
    discord TEXT NOT NULL DEFAULT '',
    instagram TEXT NOT NULL DEFAULT '',
    tiktok TEXT NOT NULL DEFAULT '',
    custom TEXT NOT NULL DEFAULT '',
    friendsCount INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS users (
    userID INTEGER PRIMARY KEY AUTOINCREMENT,
    isRegistered INTEGER NOT NULL DEFAULT 1,
    extID TEXT NOT NULL UNIQUE,
    userName TEXT NOT NULL DEFAULT 'undefined',
    stars INTEGER NOT NULL DEFAULT 0,
    demons INTEGER NOT NULL DEFAULT 0,
    icon INTEGER NOT NULL DEFAULT 0,
    color1 INTEGER NOT NULL DEFAULT 0,
    color2 INTEGER NOT NULL DEFAULT 3,
    color3 INTEGER NOT NULL DEFAULT 0,
    iconType INTEGER NOT NULL DEFAULT 0,
    coins INTEGER NOT NULL DEFAULT 0,
    userCoins INTEGER NOT NULL DEFAULT 0,
    special INTEGER NOT NULL DEFAULT 0,
    gameVersion INTEGER NOT NULL DEFAULT 0,
    secret TEXT NOT NULL DEFAULT '',
    creatorPoints REAL NOT NULL DEFAULT 0,
    diamonds INTEGER NOT NULL DEFAULT 0,
    moons INTEGER NOT NULL DEFAULT 0,
    accIcon INTEGER NOT NULL DEFAULT 0,
    accShip INTEGER NOT NULL DEFAULT 0,
    accBall INTEGER NOT NULL DEFAULT 0,
    accBird INTEGER NOT NULL DEFAULT 0,
    accDart INTEGER NOT NULL DEFAULT 0,
    accRobot INTEGER NOT NULL DEFAULT 0,
    accGlow INTEGER NOT NULL DEFAULT 0,
    accSpider INTEGER NOT NULL DEFAULT 0,
    accExplosion INTEGER NOT NULL DEFAULT 0,
    accSwing INTEGER NOT NULL DEFAULT 0,
    accJetpack INTEGER NOT NULL DEFAULT 0,
    dinfo TEXT NOT NULL DEFAULT '',
    sinfo TEXT NOT NULL DEFAULT '',
    pinfo TEXT NOT NULL DEFAULT '',
    isBanned INTEGER NOT NULL DEFAULT 0,
    isCreatorBanned INTEGER NOT NULL DEFAULT 0,
    IP TEXT NOT NULL DEFAULT '127.0.0.1',
    lastPlayed INTEGER NOT NULL DEFAULT 0,
    orbs INTEGER NOT NULL DEFAULT 0,
    completedLvls INTEGER NOT NULL DEFAULT 0,
    chest1time INTEGER NOT NULL DEFAULT 0,
    chest2time INTEGER NOT NULL DEFAULT 0,
    chest1count INTEGER NOT NULL DEFAULT 0,
    chest2count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS admin_roles (
    role_id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS admin_role_assignments (
    account_id INTEGER NOT NULL,
    role_id INTEGER NOT NULL REFERENCES admin_roles(role_id) ON DELETE CASCADE,
    PRIMARY KEY (account_id, role_id)
);
CREATE TABLE IF NOT EXISTS panel_audit (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS levels (
    levelID INTEGER PRIMARY KEY AUTOINCREMENT,
    gameVersion INTEGER NOT NULL DEFAULT 0,
    binaryVersion INTEGER NOT NULL DEFAULT 0,
    userName TEXT NOT NULL DEFAULT '',
    levelName TEXT NOT NULL,
    levelDesc TEXT NOT NULL DEFAULT '',
    levelVersion INTEGER NOT NULL DEFAULT 1,
    levelLength INTEGER NOT NULL DEFAULT 0,
    audioTrack INTEGER NOT NULL DEFAULT 0,
    auto INTEGER NOT NULL DEFAULT 0,
    password INTEGER NOT NULL DEFAULT 0,
    original INTEGER NOT NULL DEFAULT 0,
    twoPlayer INTEGER NOT NULL DEFAULT 0,
    songID INTEGER NOT NULL DEFAULT 0,
    songIDs TEXT NOT NULL DEFAULT '',
    sfxIDs TEXT NOT NULL DEFAULT '',
    objects INTEGER NOT NULL DEFAULT 0,
    coins INTEGER NOT NULL DEFAULT 0,
    requestedStars INTEGER NOT NULL DEFAULT 0,
    extraString TEXT NOT NULL DEFAULT '',
    levelString TEXT,
    levelInfo TEXT NOT NULL DEFAULT '',
    secret TEXT NOT NULL DEFAULT '',
    starDifficulty INTEGER NOT NULL DEFAULT 0,
    downloads INTEGER NOT NULL DEFAULT 300,
    likes INTEGER NOT NULL DEFAULT 100,
    starDemon INTEGER NOT NULL DEFAULT 0,
    starAuto INTEGER NOT NULL DEFAULT 0,
    starStars INTEGER NOT NULL DEFAULT 0,
    uploadDate INTEGER NOT NULL DEFAULT 0,
    updateDate INTEGER NOT NULL DEFAULT 0,
    rateDate INTEGER NOT NULL DEFAULT 0,
    starCoins INTEGER NOT NULL DEFAULT 0,
    starFeatured INTEGER NOT NULL DEFAULT 0,
    starHall INTEGER NOT NULL DEFAULT 0,
    starEpic INTEGER NOT NULL DEFAULT 0,
    starDemonDiff INTEGER NOT NULL DEFAULT 0,
    userID INTEGER NOT NULL DEFAULT 0,
    extID TEXT NOT NULL DEFAULT '',
    unlisted INTEGER NOT NULL DEFAULT 0,
    originalReup INTEGER NOT NULL DEFAULT 0,
    hostname TEXT NOT NULL DEFAULT '',
    isCPShared INTEGER NOT NULL DEFAULT 0,
    isDeleted INTEGER NOT NULL DEFAULT 0,
    isLDM INTEGER NOT NULL DEFAULT 0,
    unlisted2 INTEGER NOT NULL DEFAULT 0,
    wt INTEGER NOT NULL DEFAULT 0,
    wt2 INTEGER NOT NULL DEFAULT 0,
    ts INTEGER NOT NULL DEFAULT 0,
    settingsString TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_levels_public_search
    ON levels (unlisted, isDeleted, uploadDate);
CREATE TABLE IF NOT EXISTS dailyfeatures (
    feaID INTEGER PRIMARY KEY AUTOINCREMENT,
    levelID INTEGER NOT NULL,
    timestamp INTEGER NOT NULL,
    type INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_dailyfeatures_type_time
    ON dailyfeatures (type, timestamp);
CREATE TABLE IF NOT EXISTS friendships (
    ID INTEGER PRIMARY KEY AUTOINCREMENT,
    person1 INTEGER NOT NULL,
    person2 INTEGER NOT NULL,
    isNew1 INTEGER NOT NULL DEFAULT 0,
    isNew2 INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS links (
    ID INTEGER PRIMARY KEY AUTOINCREMENT,
    accountID INTEGER NOT NULL,
    targetAccountID INTEGER NOT NULL UNIQUE,
    server TEXT NOT NULL,
    timestamp INTEGER NOT NULL DEFAULT 0,
    userID INTEGER NOT NULL DEFAULT 0,
    targetUserID INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS blocks (
    ID INTEGER PRIMARY KEY AUTOINCREMENT,
    person1 INTEGER NOT NULL,
    person2 INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS friendreqs (
    ID INTEGER PRIMARY KEY AUTOINCREMENT,
    accountID INTEGER NOT NULL,
    toAccountID INTEGER NOT NULL,
    comment TEXT NOT NULL DEFAULT '',
    uploadDate INTEGER NOT NULL DEFAULT 0,
    isNew INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_friendreqs_inbox ON friendreqs (toAccountID, uploadDate);
CREATE INDEX IF NOT EXISTS idx_friendreqs_sender ON friendreqs (accountID, uploadDate);
CREATE TABLE IF NOT EXISTS actions_downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    levelID INTEGER NOT NULL,
    ip BLOB NOT NULL,
    uploadDate TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_downloads_level_ip
    ON actions_downloads (levelID, ip);
CREATE TABLE IF NOT EXISTS actions (
    ID INTEGER PRIMARY KEY AUTOINCREMENT,
    type INTEGER NOT NULL,
    value TEXT NOT NULL DEFAULT '',
    timestamp INTEGER NOT NULL DEFAULT 0,
    value2 TEXT NOT NULL DEFAULT '',
    value3 INTEGER NOT NULL DEFAULT 0,
    value4 INTEGER NOT NULL DEFAULT 0,
    value5 INTEGER NOT NULL DEFAULT 0,
    value6 INTEGER NOT NULL DEFAULT 0,
    account INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_actions_session_grants
    ON actions (type, value, value2, timestamp);
CREATE TABLE IF NOT EXISTS reports (
    ID INTEGER PRIMARY KEY AUTOINCREMENT,
    levelID INTEGER NOT NULL,
    hostname TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reports_level_host
    ON reports (levelID, hostname);
CREATE TABLE IF NOT EXISTS comments (
    commentID INTEGER PRIMARY KEY AUTOINCREMENT,
    userID INTEGER NOT NULL,
    userName TEXT NOT NULL DEFAULT '',
    comment TEXT NOT NULL DEFAULT '',
    secret TEXT NOT NULL DEFAULT 'none',
    levelID INTEGER NOT NULL,
    timestamp INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0,
    percent INTEGER NOT NULL DEFAULT 0,
    isSpam INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_comments_level_time ON comments (levelID, timestamp);
CREATE INDEX IF NOT EXISTS idx_comments_user_time ON comments (userID, timestamp);
CREATE TABLE IF NOT EXISTS acccomments (
    commentID INTEGER PRIMARY KEY AUTOINCREMENT,
    userID INTEGER NOT NULL,
    userName TEXT NOT NULL DEFAULT '',
    comment TEXT NOT NULL DEFAULT '',
    secret TEXT NOT NULL DEFAULT 'unused',
    timestamp INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0,
    isSpam INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_acccomments_user_time ON acccomments (userID, timestamp);
CREATE TABLE IF NOT EXISTS levelscores (
    scoreID INTEGER PRIMARY KEY AUTOINCREMENT,
    accountID INTEGER NOT NULL,
    levelID INTEGER NOT NULL,
    percent INTEGER NOT NULL DEFAULT 0,
    uploadDate INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    coins INTEGER NOT NULL DEFAULT 0,
    clicks INTEGER NOT NULL DEFAULT 0,
    time INTEGER NOT NULL DEFAULT 0,
    progresses TEXT NOT NULL DEFAULT '',
    dailyID INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_levelscores_account_level ON levelscores (accountID, levelID, dailyID);
CREATE TABLE IF NOT EXISTS platscores (
    scoreID INTEGER PRIMARY KEY AUTOINCREMENT,
    accountID INTEGER NOT NULL,
    levelID INTEGER NOT NULL,
    time INTEGER NOT NULL DEFAULT 0,
    points INTEGER NOT NULL DEFAULT 0,
    timestamp INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_platscores_account_level ON platscores (accountID, levelID);
CREATE TABLE IF NOT EXISTS modactions (
    ID INTEGER PRIMARY KEY AUTOINCREMENT,
    type INTEGER NOT NULL DEFAULT 0,
    value TEXT NOT NULL DEFAULT '0',
    timestamp INTEGER NOT NULL DEFAULT 0,
    value2 TEXT NOT NULL DEFAULT '0',
    value3 INTEGER NOT NULL DEFAULT 0,
    value4 TEXT NOT NULL DEFAULT '0',
    value5 INTEGER NOT NULL DEFAULT 0,
    value6 INTEGER NOT NULL DEFAULT 0,
    account INTEGER NOT NULL DEFAULT 0,
    value7 TEXT NOT NULL DEFAULT '0'
);
CREATE TABLE IF NOT EXISTS modipperms (
    categoryID INTEGER PRIMARY KEY,
    actionFreeCopy INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS modips (
    ID INTEGER PRIMARY KEY,
    IP TEXT NOT NULL,
    isMod INTEGER NOT NULL DEFAULT 0,
    accountID INTEGER NOT NULL DEFAULT 0,
    modipCategory INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_modips_ip ON modips (IP);
CREATE TABLE IF NOT EXISTS cpshares (
    shareID INTEGER PRIMARY KEY AUTOINCREMENT,
    levelID INTEGER NOT NULL,
    userID INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS songs (
    ID INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '',
    authorID INTEGER NOT NULL DEFAULT 0,
    authorName TEXT NOT NULL DEFAULT '',
    size TEXT NOT NULL DEFAULT '',
    download TEXT NOT NULL DEFAULT '',
    hash TEXT NOT NULL DEFAULT '',
    isDisabled INTEGER NOT NULL DEFAULT 0,
    levelsCount INTEGER NOT NULL DEFAULT 0,
    reuploadTime INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS quests (
    ID INTEGER PRIMARY KEY AUTOINCREMENT,
    type INTEGER NOT NULL DEFAULT 0,
    amount INTEGER NOT NULL DEFAULT 0,
    reward INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS lists (
    listID INTEGER PRIMARY KEY AUTOINCREMENT,
    listName TEXT NOT NULL DEFAULT '',
    listDesc TEXT NOT NULL DEFAULT '',
    listVersion INTEGER NOT NULL DEFAULT 1,
    accountID INTEGER NOT NULL DEFAULT 0,
    downloads INTEGER NOT NULL DEFAULT 0,
    starDifficulty INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0,
    starFeatured INTEGER NOT NULL DEFAULT 0,
    starStars INTEGER NOT NULL DEFAULT 0,
    listlevels TEXT NOT NULL DEFAULT '',
    countForReward INTEGER NOT NULL DEFAULT 0,
    uploadDate INTEGER NOT NULL DEFAULT 0,
    updateDate INTEGER NOT NULL DEFAULT 0,
    original INTEGER NOT NULL DEFAULT 0,
    unlisted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS gauntlets (
    ID INTEGER PRIMARY KEY AUTOINCREMENT,
    level1 INTEGER NOT NULL DEFAULT 0,
    level2 INTEGER NOT NULL DEFAULT 0,
    level3 INTEGER NOT NULL DEFAULT 0,
    level4 INTEGER NOT NULL DEFAULT 0,
    level5 INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS mappacks (
    ID INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '',
    levels TEXT NOT NULL DEFAULT '',
    stars INTEGER NOT NULL DEFAULT 0,
    coins INTEGER NOT NULL DEFAULT 0,
    difficulty INTEGER NOT NULL DEFAULT 0,
    rgbcolors TEXT NOT NULL DEFAULT '0,0,0',
    colors2 TEXT NOT NULL DEFAULT 'none'
);
CREATE TABLE IF NOT EXISTS suggest (
    ID INTEGER PRIMARY KEY AUTOINCREMENT,
    suggestBy INTEGER NOT NULL DEFAULT 0,
    suggestLevelId INTEGER NOT NULL DEFAULT 0,
    suggestDifficulty INTEGER NOT NULL DEFAULT 0,
    suggestStars INTEGER NOT NULL DEFAULT 0,
    suggestFeatured INTEGER NOT NULL DEFAULT 0,
    suggestAuto INTEGER NOT NULL DEFAULT 0,
    suggestDemon INTEGER NOT NULL DEFAULT 0,
    timestamp INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS messages (
    messageID INTEGER PRIMARY KEY AUTOINCREMENT,
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    accID INTEGER NOT NULL DEFAULT 0,
    userID INTEGER NOT NULL DEFAULT 0,
    userName TEXT NOT NULL DEFAULT '',
    toAccountID INTEGER NOT NULL DEFAULT 0,
    secret TEXT NOT NULL DEFAULT '',
    timestamp INTEGER NOT NULL DEFAULT 0,
    isNew INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS roles (
    roleID INTEGER PRIMARY KEY AUTOINCREMENT,
    roleName TEXT NOT NULL DEFAULT '',
    modBadgeLevel INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 0,
    isDefault INTEGER NOT NULL DEFAULT 0,
    commentColor TEXT NOT NULL DEFAULT '000,000,000'
);
CREATE TABLE IF NOT EXISTS actions_likes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    itemID INTEGER NOT NULL,
    type INTEGER NOT NULL,
    isLike INTEGER NOT NULL,
    ip BLOB NOT NULL,
    uploadDate TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS roleassign (
    assignID INTEGER PRIMARY KEY AUTOINCREMENT,
    roleID INTEGER NOT NULL,
    accountID INTEGER NOT NULL
);
INSERT OR IGNORE INTO admin_roles (role_name) VALUES ('moderator');
"""

_ADDITIONAL_COLUMNS = {
    "accounts": {
        "isAdmin": "INTEGER NOT NULL DEFAULT 0",
        "mS": "INTEGER NOT NULL DEFAULT 0",
        "frS": "INTEGER NOT NULL DEFAULT 0",
        "cS": "INTEGER NOT NULL DEFAULT 0",
        "youtubeurl": "TEXT NOT NULL DEFAULT ''",
        "twitter": "TEXT NOT NULL DEFAULT ''",
        "twitch": "TEXT NOT NULL DEFAULT ''",
        "discord": "TEXT NOT NULL DEFAULT ''",
        "instagram": "TEXT NOT NULL DEFAULT ''",
        "tiktok": "TEXT NOT NULL DEFAULT ''",
        "custom": "TEXT NOT NULL DEFAULT ''",
        "friendsCount": "INTEGER NOT NULL DEFAULT 0",
    },
    "users": {
        "special": "INTEGER NOT NULL DEFAULT 0",
        "gameVersion": "INTEGER NOT NULL DEFAULT 0",
        "secret": "TEXT NOT NULL DEFAULT ''",
        "creatorPoints": "REAL NOT NULL DEFAULT 0",
        "diamonds": "INTEGER NOT NULL DEFAULT 0",
        "moons": "INTEGER NOT NULL DEFAULT 0",
        "accIcon": "INTEGER NOT NULL DEFAULT 0",
        "accShip": "INTEGER NOT NULL DEFAULT 0",
        "accBall": "INTEGER NOT NULL DEFAULT 0",
        "accBird": "INTEGER NOT NULL DEFAULT 0",
        "accDart": "INTEGER NOT NULL DEFAULT 0",
        "accRobot": "INTEGER NOT NULL DEFAULT 0",
        "accGlow": "INTEGER NOT NULL DEFAULT 0",
        "accSpider": "INTEGER NOT NULL DEFAULT 0",
        "accExplosion": "INTEGER NOT NULL DEFAULT 0",
        "accSwing": "INTEGER NOT NULL DEFAULT 0",
        "accJetpack": "INTEGER NOT NULL DEFAULT 0",
        "dinfo": "TEXT NOT NULL DEFAULT ''",
        "sinfo": "TEXT NOT NULL DEFAULT ''",
        "pinfo": "TEXT NOT NULL DEFAULT ''",
        "isBanned": "INTEGER NOT NULL DEFAULT 0",
        "isCreatorBanned": "INTEGER NOT NULL DEFAULT 0",
        "IP": "TEXT NOT NULL DEFAULT '127.0.0.1'",
        "lastPlayed": "INTEGER NOT NULL DEFAULT 0",
        "orbs": "INTEGER NOT NULL DEFAULT 0",
        "completedLvls": "INTEGER NOT NULL DEFAULT 0",
        "chest1time": "INTEGER NOT NULL DEFAULT 0",
        "chest2time": "INTEGER NOT NULL DEFAULT 0",
        "chest1count": "INTEGER NOT NULL DEFAULT 0",
        "chest2count": "INTEGER NOT NULL DEFAULT 0",
    },
    "actions": {
        "value3": "INTEGER NOT NULL DEFAULT 0",
        "value4": "INTEGER NOT NULL DEFAULT 0",
        "value5": "INTEGER NOT NULL DEFAULT 0",
        "value6": "INTEGER NOT NULL DEFAULT 0",
        "account": "INTEGER NOT NULL DEFAULT 0",
    },
    "messages": {"isNew": "INTEGER NOT NULL DEFAULT 0"},
    "roles": {
        "modBadgeLevel": "INTEGER NOT NULL DEFAULT 0",
        "priority": "INTEGER NOT NULL DEFAULT 0",
        "isDefault": "INTEGER NOT NULL DEFAULT 0",
        "commentColor": "TEXT NOT NULL DEFAULT '000,000,000'",
        **{
            f"command{permission}": "INTEGER NOT NULL DEFAULT 0"
            for permission in (
                "Rate", "Feature", "Epic", "Unepic", "Verifycoins", "Daily",
                "Weekly", "Delete", "Setacc", "RenameAll", "RenameOwn",
                "PassAll", "PassOwn", "SongAll", "SongOwn", "DescriptionAll",
                "DescriptionOwn", "PublicAll", "PublicOwn", "UnlistAll",
                "UnlistOwn", "SharecpAll", "SharecpOwn", "LdmAll", "LdmOwn",
            )
        },
        "actionSuggestRating": "INTEGER NOT NULL DEFAULT 0",
        "actionRateDemon": "INTEGER NOT NULL DEFAULT 0",
        "actionRateStars": "INTEGER NOT NULL DEFAULT 0",
        "actionRequestMod": "INTEGER NOT NULL DEFAULT 0",
        "actionDeleteComment": "INTEGER NOT NULL DEFAULT 0",
        "toolLeaderboardsban": "INTEGER NOT NULL DEFAULT 0",
        "toolPackcreate": "INTEGER NOT NULL DEFAULT 0",
        "toolQuestsCreate": "INTEGER NOT NULL DEFAULT 0",
        "toolGauntletManage": "INTEGER NOT NULL DEFAULT 0",
        "toolModactions": "INTEGER NOT NULL DEFAULT 0",
        "toolSuggestlist": "INTEGER NOT NULL DEFAULT 0",
        "profilecommandDiscord": "INTEGER NOT NULL DEFAULT 1",
    },
    "lists": {
        "listName": "TEXT NOT NULL DEFAULT ''",
        "listDesc": "TEXT NOT NULL DEFAULT ''",
        "listVersion": "INTEGER NOT NULL DEFAULT 1",
        "accountID": "INTEGER NOT NULL DEFAULT 0",
        "downloads": "INTEGER NOT NULL DEFAULT 0",
        "likes": "INTEGER NOT NULL DEFAULT 0",
        "starStars": "INTEGER NOT NULL DEFAULT 0",
        "starDifficulty": "INTEGER NOT NULL DEFAULT 0",
        "starFeatured": "INTEGER NOT NULL DEFAULT 0",
        "countForReward": "INTEGER NOT NULL DEFAULT 0",
        "uploadDate": "INTEGER NOT NULL DEFAULT 0",
        "updateDate": "INTEGER NOT NULL DEFAULT 0",
        "original": "INTEGER NOT NULL DEFAULT 0",
        "unlisted": "INTEGER NOT NULL DEFAULT 0",
    },
    "suggest": {
        "suggestBy": "INTEGER NOT NULL DEFAULT 0",
        "suggestDifficulty": "INTEGER NOT NULL DEFAULT 0",
        "suggestStars": "INTEGER NOT NULL DEFAULT 0",
        "suggestFeatured": "INTEGER NOT NULL DEFAULT 0",
        "suggestAuto": "INTEGER NOT NULL DEFAULT 0",
        "suggestDemon": "INTEGER NOT NULL DEFAULT 0",
    },
}


async def _ensure_additional_columns(db: aiosqlite.Connection) -> None:
    for table, columns in _ADDITIONAL_COLUMNS.items():
        cursor = await db.execute(f"PRAGMA table_info({table})")
        existing = {str(row["name"]) for row in await cursor.fetchall()}
        for column, definition in columns.items():
            if column not in existing:
                await db.execute(
                    f'ALTER TABLE "{table}" ADD COLUMN "{column}" {definition}'
                )


async def connect(path: Path) -> aiosqlite.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = await aiosqlite.connect(path, timeout=10)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA foreign_keys = ON")
    await db.execute("PRAGMA journal_mode = WAL")
    await db.executescript(SCHEMA)
    await _ensure_additional_columns(db)
    await db.execute(
        """INSERT INTO roles (
               roleName, isDefault, commandRenameOwn, commandPassOwn, commandSongOwn,
               commandDescriptionOwn, commandPublicOwn, commandUnlistOwn,
               commandSharecpOwn, commandLdmOwn
           )
           SELECT 'Default', 1, 1, 1, 1, 1, 1, 1, 1, 1
           WHERE NOT EXISTS (SELECT 1 FROM roles WHERE isDefault=1)"""
    )
    await db.commit()
    return db


async def connect_request(path: Path) -> aiosqlite.Connection:
    db = await aiosqlite.connect(path, timeout=10)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA foreign_keys = ON")
    return db
