from __future__ import annotations

import asyncio
import datetime
import decimal
import posixpath
import shutil
import sqlite3
import stat
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import mysql.connector
import paramiko
from mysql.connector import MySQLConnection


@dataclass(frozen=True)
class MySQLCredentials:
    host: str
    port: int
    user: str
    password: str
    database: str


@dataclass(frozen=True)
class SFTPCredentials:
    host: str
    port: int
    user: str
    password: str


_ASSET_DIRS = (
    PurePosixPath("data/levels"),
    PurePosixPath("data/accounts"),
    PurePosixPath("songs"),
    PurePosixPath("sfx"),
)
_WEBROOT_CANDIDATES = ("", "public_html", "htdocs", "www", "httpdocs")


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _sqlite_type(mysql_type: str) -> str:
    base = mysql_type.lower().split("(", 1)[0]
    if base in {
        "tinyint", "smallint", "mediumint", "int", "integer", "bigint",
        "bit", "bool", "boolean", "year",
    }:
        return "INTEGER"
    if base in {"float", "double", "decimal", "numeric", "real"}:
        return "REAL"
    if base in {"binary", "varbinary", "blob", "tinyblob", "mediumblob", "longblob"}:
        return "BLOB"
    return "TEXT"


def _sqlite_value(value):
    if isinstance(value, (datetime.date, datetime.datetime, datetime.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    return value


def _connect_mysql(credentials: MySQLCredentials) -> MySQLConnection:
    if not all((credentials.host, credentials.user, credentials.database)):
        raise RuntimeError("Enter the MySQL host, username, and database before migrating")
    return mysql.connector.connect(
        host=credentials.host,
        port=credentials.port,
        user=credentials.user,
        password=credentials.password,
        database=credentials.database,
        connection_timeout=10,
    )


def _copy_database(credentials: MySQLCredentials, sqlite_path: Path) -> int:
    source = _connect_mysql(credentials)
    target = None
    total_rows = 0
    try:
        cursor = source.cursor(dictionary=True)
        cursor.execute("SHOW TABLES")
        tables = [next(iter(row.values())) for row in cursor.fetchall()]
        target = sqlite3.connect(sqlite_path)
        target.execute("PRAGMA foreign_keys = OFF")
        target.execute("BEGIN IMMEDIATE")
        for table in tables:
            source_cursor = source.cursor(dictionary=True)
            source_cursor.execute(f"SHOW FULL COLUMNS FROM `{table.replace('`', '``')}`")
            columns = source_cursor.fetchall()
            if not columns:
                continue
            index_cursor = source.cursor(dictionary=True)
            index_cursor.execute(f"SHOW INDEX FROM `{table.replace('`', '``')}`")
            indexes: dict[str, list[dict]] = {}
            for index in index_cursor.fetchall():
                if index["Key_name"] != "PRIMARY":
                    indexes.setdefault(str(index["Key_name"]), []).append(index)
            index_cursor.close()
            definitions: list[str] = []
            primary: list[str] = []
            for column in columns:
                name = str(column["Field"])
                definition = f"{_quote(name)} {_sqlite_type(str(column['Type']))}"
                collation = str(column.get("Collation") or "")
                if collation.lower().endswith("_ci"):
                    definition += " COLLATE NOCASE"
                if column["Null"] == "NO":
                    definition += " NOT NULL"
                default = column.get("Default")
                if default is not None:
                    if isinstance(default, (int, float)):
                        definition += f" DEFAULT {default}"
                    elif str(default).upper() == "CURRENT_TIMESTAMP":
                        definition += " DEFAULT CURRENT_TIMESTAMP"
                    else:
                        escaped = str(default).replace("'", "''")
                        definition += f" DEFAULT '{escaped}'"
                if column["Key"] == "PRI":
                    primary.append(name)
                definitions.append(definition)
            if primary:
                definitions.append(
                    "PRIMARY KEY (" + ", ".join(_quote(name) for name in primary) + ")"
                )
            temporary_table = f"__gdps_import_{table}"
            target.execute(f"DROP TABLE IF EXISTS {_quote(temporary_table)}")
            target.execute(
                f"CREATE TABLE {_quote(temporary_table)} "
                f"({', '.join(definitions)})"
            )
            names = [str(column["Field"]) for column in columns]
            col_sql = ", ".join(_quote(name) for name in names)
            placeholders = ", ".join("?" for _ in names)
            source_columns = ", ".join(
                "`" + name.replace("`", "``") + "`" for name in names
            )
            source_cursor.execute(
                f"SELECT {source_columns} FROM `{table.replace('`', '``')}`"
            )
            while batch := source_cursor.fetchmany(500):
                rows = [tuple(_sqlite_value(row[name]) for name in names) for row in batch]
                target.executemany(
                    f"INSERT INTO {_quote(temporary_table)} ({col_sql}) VALUES ({placeholders})",
                    rows,
                )
                total_rows += len(rows)
            source_cursor.close()
            target.execute(f"DROP TABLE IF EXISTS {_quote(str(table))}")
            target.execute(
                f"ALTER TABLE {_quote(temporary_table)} RENAME TO {_quote(str(table))}"
            )
            for index_name, parts in indexes.items():
                parts.sort(key=lambda part: int(part["Seq_in_index"]))
                indexed_columns = ", ".join(
                    _quote(str(part["Column_name"])) for part in parts
                )
                unique = "UNIQUE " if int(parts[0]["Non_unique"]) == 0 else ""
                safe_index_name = f"gdps_{table}_{index_name}"
                target.execute(
                    f"CREATE {unique}INDEX {_quote(safe_index_name)} "
                    f"ON {_quote(str(table))} ({indexed_columns})"
                )
        target.commit()
        return total_rows
    except Exception:
        if target is not None:
            target.rollback()
        raise
    finally:
        if target is not None:
            target.close()
        source.close()


def _connect_sftp(credentials: SFTPCredentials):
    if not all((credentials.host, credentials.user, credentials.password)):
        raise RuntimeError("Enter the SFTP host, username, and password before migrating")
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.set_missing_host_key_policy(paramiko.RejectPolicy())
    try:
        client.connect(
            hostname=credentials.host,
            port=credentials.port,
            username=credentials.user,
            password=credentials.password,
            timeout=10,
            banner_timeout=10,
            auth_timeout=10,
            look_for_keys=False,
            allow_agent=False,
        )
        return client, client.open_sftp()
    except Exception:
        client.close()
        raise


def _remote_is_directory(sftp, path: str) -> bool:
    try:
        return stat.S_ISDIR(sftp.lstat(path).st_mode)
    except OSError:
        return False


def _webroot(sftp) -> str:
    for candidate in _WEBROOT_CANDIDATES:
        root = candidate or "."
        if any(
            _remote_is_directory(sftp, posixpath.join(root, str(relative)))
            for relative in _ASSET_DIRS
        ):
            return root
    raise RuntimeError(
        "Could not find data/levels, data/accounts, songs, or sfx in the SFTP home "
        "or a standard webroot folder"
    )


def _download_tree(sftp, remote_dir: str, local_dir: Path) -> int:
    local_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for entry in sftp.listdir_attr(remote_dir):
        name = entry.filename
        if name in {".", ".."} or "/" in name or "\\" in name:
            continue
        remote_path = posixpath.join(remote_dir, name)
        local_path = local_dir / name
        mode = entry.st_mode
        if stat.S_ISDIR(mode):
            copied += _download_tree(sftp, remote_path, local_path)
        elif stat.S_ISREG(mode):
            with sftp.open(remote_path, "rb") as remote, local_path.open("wb") as local:
                shutil.copyfileobj(remote, local, length=1024 * 1024)
            copied += 1
    return copied


def _stage_assets(credentials: SFTPCredentials, stage: Path) -> int:
    client, sftp = _connect_sftp(credentials)
    try:
        root = _webroot(sftp)
        copied = 0
        for relative in _ASSET_DIRS:
            remote_dir = posixpath.join(root, str(relative))
            if not _remote_is_directory(sftp, remote_dir):
                continue
            copied += _download_tree(sftp, remote_dir, stage / Path(str(relative)))
        return copied
    finally:
        sftp.close()
        client.close()


def _install_staged_assets(stage: Path, destination: Path) -> None:
    for item in stage.rglob("*"):
        target = destination / item.relative_to(stage)
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def _run_migration(
    mysql: MySQLCredentials,
    sftp: SFTPCredentials,
    sqlite_path: Path,
    destination: Path,
) -> dict[str, int]:
    probe = _connect_mysql(mysql)
    probe.close()

    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".gdps-migration-", dir=destination) as temp:
        stage = Path(temp)
        file_count = _stage_assets(sftp, stage)

        backup_dir = sqlite_path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_path = backup_dir / f"pre-migration-{int(time.time())}.sqlite3"
        backup = sqlite3.connect(backup_path)
        try:
            current = sqlite3.connect(sqlite_path)
            try:
                current.backup(backup)
            finally:
                current.close()
        finally:
            backup.close()

        try:
            row_count = _copy_database(mysql, sqlite_path)
            _install_staged_assets(stage, destination)
        except Exception:
            restore = sqlite3.connect(sqlite_path)
            snapshot = sqlite3.connect(backup_path)
            try:
                snapshot.backup(restore)
            finally:
                snapshot.close()
                restore.close()
            raise
    return {"rows": row_count, "files": file_count}


async def migrate(
    mysql: MySQLCredentials,
    sftp: SFTPCredentials,
    sqlite_path: Path,
    destination: Path,
) -> dict[str, int]:
    return await asyncio.to_thread(_run_migration, mysql, sftp, sqlite_path, destination)
