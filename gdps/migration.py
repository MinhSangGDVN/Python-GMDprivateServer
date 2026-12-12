from __future__ import annotations

import asyncio
import datetime
import decimal
import shutil
import sqlite3
import time
from pathlib import Path

import mysql.connector
from mysql.connector import MySQLConnection

from .config import Settings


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


def _connect_mysql(settings: Settings) -> MySQLConnection:
    required = (settings.mysql_host, settings.mysql_user, settings.mysql_database)
    if not all(required):
        raise RuntimeError("Configure all MIGRATION_MYSQL_* connection settings before migrating")
    return mysql.connector.connect(
        host=settings.mysql_host,
        port=settings.mysql_port,
        user=settings.mysql_user,
        password=settings.mysql_password,
        database=settings.mysql_database,
        connection_timeout=10,
    )


def _copy_database(settings: Settings, sqlite_path: Path) -> int:
    source = _connect_mysql(settings)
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
            source_cursor.execute(f"SELECT {', '.join('`' + n.replace('`', '``') + '`' for n in names)} FROM `{table.replace('`', '``')}`")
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


def _copy_asset_dirs(source: Path, destination: Path) -> int:
    copied = 0
    for relative in (Path("data/levels"), Path("songs"), Path("sfx")):
        from_dir = source / relative
        to_dir = destination / relative
        if not from_dir.is_dir():
            continue
        to_dir.mkdir(parents=True, exist_ok=True)
        for item in from_dir.rglob("*"):
            target = to_dir / item.relative_to(from_dir)
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            elif item.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
                copied += 1
    return copied


async def migrate(settings: Settings, sqlite_path: Path, destination: Path) -> dict[str, int]:
    source_path = settings.migration_source_path
    if source_path is None or not source_path.is_dir():
        raise RuntimeError("MIGRATION_SOURCE_PATH must point to an existing old GDPS installation")
    resolved_destination = destination.resolve()
    if source_path == resolved_destination:
        raise RuntimeError("MIGRATION_SOURCE_PATH must not be the current installation")

    # Probe the configured MariaDB connection before any local files are overwritten.
    connection = await asyncio.to_thread(_connect_mysql, settings)
    connection.close()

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

    row_count = await asyncio.to_thread(_copy_database, settings, sqlite_path)
    try:
        asset_count = await asyncio.to_thread(_copy_asset_dirs, source_path, destination)
    except Exception:
        restore = sqlite3.connect(sqlite_path)
        snapshot = sqlite3.connect(backup_path)
        try:
            snapshot.backup(restore)
        finally:
            snapshot.close()
            restore.close()
        raise
    return {"rows": row_count, "files": asset_count}
