from __future__ import annotations

import aiosqlite

from .config import settings

COMMAND_PERMISSIONS = {
    f"command{name}"
    for name in (
        "Rate", "Feature", "Epic", "Unepic", "Verifycoins", "Daily", "Weekly",
        "Delete", "Setacc", "RenameAll", "RenameOwn", "PassAll", "PassOwn",
        "SongAll", "SongOwn", "DescriptionAll", "DescriptionOwn", "PublicAll",
        "PublicOwn", "UnlistAll", "UnlistOwn", "SharecpAll", "SharecpOwn",
        "LdmAll", "LdmOwn",
    )
} | {
    "actionDeleteComment",
    "actionRateDemon",
    "actionRateStars",
    "actionRequestMod",
    "actionSuggestRating",
    "toolLeaderboardsban",
    "toolModactions",
    "toolPackcreate",
    "toolQuestsCreate",
    "toolGauntletManage",
    "toolSuggestlist",
}
IP_PERMISSIONS = {"actionFreeCopy"}


async def has_ip_permission(
    db: aiosqlite.Connection, client_ip: str | None, permission: str
) -> bool:
    if permission not in IP_PERMISSIONS:
        raise ValueError(f"Unknown IP permission: {permission}")
    if not client_ip:
        return False
    cursor = await db.execute(
        f"""SELECT p."{permission}" FROM modips i
            JOIN modipperms p ON p.categoryID = i.modipCategory
            WHERE i.IP = ? LIMIT 1""",
        (client_ip,),
    )
    row = await cursor.fetchone()
    return row is not None and int(row[0] or 0) == 1


async def has_permission(
    db: aiosqlite.Connection, account_id: int, permission: str
) -> bool:
    if permission not in COMMAND_PERMISSIONS:
        raise ValueError(f"Unknown permission: {permission}")
    if account_id == settings.owner_account_id and account_id > 0:
        return True

    account = await db.execute(
        "SELECT isAdmin FROM accounts WHERE accountID = ?", (account_id,)
    )
    row = await account.fetchone()
    if row is None:
        return False
    if int(row["isAdmin"] or 0) == 1:
        return True

    roles = await db.execute(
        f"""SELECT r."{permission}" AS permission FROM roleassign a
            JOIN roles r ON r.roleID = a.roleID
            WHERE a.accountID = ? ORDER BY r.priority DESC""",
        (account_id,),
    )
    for role in await roles.fetchall():
        state = int(role["permission"] or 0)
        if state == 1:
            return True
        if state == 2:
            return False

    default_role = await db.execute(
        f'SELECT "{permission}" FROM roles WHERE isDefault = 1 ORDER BY priority DESC LIMIT 1'
    )
    default = await default_role.fetchone()
    return default is not None and int(default[0] or 0) == 1
