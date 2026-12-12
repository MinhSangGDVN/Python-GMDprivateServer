from __future__ import annotations

import asyncio
import base64
import datetime
import decimal
import hashlib
import hmac
import posixpath
import re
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
    host_key_fingerprint: str = ""


class HostKeyVerificationError(RuntimeError):
    def __init__(self, fingerprint: str, *, mismatch: bool = False):
        self.fingerprint = fingerprint
        self.mismatch = mismatch
        message = (
            "The SFTP host key does not match the supplied fingerprint."
            if mismatch
            else "The SFTP host key is not trusted."
        )
        super().__init__(message)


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


def _split_sql_parts(value: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    quote = ""
    index = 0
    while index < len(value):
        char = value[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                if index + 1 < len(value) and value[index + 1] == quote:
                    index += 2
                    continue
                quote = ""
        elif char in {"'", '"', "`"}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(value[start:index].strip())
            start = index + 1
        index += 1
    parts.append(value[start:].strip())
    return parts


def _sql_statements(dump: str):
    statement: list[str] = []
    quote = ""
    index = 0
    while index < len(dump):
        char = dump[index]
        following = dump[index + 1] if index + 1 < len(dump) else ""
        if quote:
            statement.append(char)
            if char == "\\" and following:
                statement.append(following)
                index += 2
                continue
            if char == quote:
                if following == quote:
                    statement.append(following)
                    index += 2
                    continue
                quote = ""
        elif char in {"'", '"', "`"}:
            quote = char
            statement.append(char)
        elif char == "#" or (
            char == "-" and following == "-" and
            (index + 2 == len(dump) or dump[index + 2].isspace())
        ):
            end = dump.find("\n", index)
            index = len(dump) if end < 0 else end + 1
            continue
        elif char == "/" and following == "*":
            end = dump.find("*/", index + 2)
            if end < 0:
                raise ValueError("The SQL dump contains an unterminated comment")
            index = end + 2
            continue
        elif char == ";":
            text = "".join(statement).strip()
            if text:
                yield text
            statement.clear()
        else:
            statement.append(char)
        index += 1
    text = "".join(statement).strip()
    if text:
        yield text


def _read_sql_identifier(value: str) -> tuple[str, str]:
    match = re.match(r'\s*`((?:``|[^`])+)`', value)
    if match:
        return match.group(1).replace("``", "`"), value[match.end():].strip()
    match = re.match(r"\s*([A-Za-z_][A-Za-z0-9_$]*)", value)
    if not match:
        raise ValueError("The SQL dump contains an invalid identifier")
    return match.group(1), value[match.end():].strip()


def _sql_string(value: str) -> str:
    if len(value) < 2 or value[0] not in {"'", '"'} or value[-1] != value[0]:
        raise ValueError("The SQL dump contains an invalid string literal")
    result: list[str] = []
    index = 1
    while index < len(value) - 1:
        char = value[index]
        if char == "\\" and index + 1 < len(value) - 1:
            index += 1
            char = {
                "0": "\0", "b": "\b", "n": "\n", "r": "\r",
                "t": "\t", "Z": "\x1a",
            }.get(value[index], value[index])
        elif char == value[0] and index + 1 < len(value) - 1 and value[index + 1] == char:
            index += 1
        result.append(char)
        index += 1
    return "".join(result)


def _mysql_literal(value: str):
    value = value.strip()
    if value.upper() == "NULL":
        return None
    if value.startswith(("'", '"')):
        return _sql_string(value)
    if re.fullmatch(r"0[xX][0-9A-Fa-f]+", value):
        return bytes.fromhex(value[2:])
    match = re.fullmatch(r"[xX]'([0-9A-Fa-f]*)'", value)
    if match:
        return bytes.fromhex(match.group(1))
    if re.fullmatch(r"[+-]?\d+", value):
        return int(value)
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?", value):
        return float(value)
    if re.fullmatch(r"[+-]?\d+[eE][+-]?\d+", value):
        return float(value)
    raise ValueError("The SQL dump contains an unsupported INSERT value")


def _insert_rows(target: sqlite3.Connection, statement: str) -> int:
    match = re.match(
        r"INSERT\s+(IGNORE\s+)?INTO\s+((?:`(?:``|[^`])+`|[A-Za-z_][\w$]*))"
        r"(?:\s*\((.*?)\))?\s*VALUES\s*(.*)\s*$",
        statement,
        re.IGNORECASE | re.DOTALL,
    )
    if not match:
        raise ValueError("The SQL dump contains an unsupported INSERT statement")
    table, _ = _read_sql_identifier(match.group(2))
    table_info = target.execute(f"PRAGMA table_info({_quote(table)})").fetchall()
    if not table_info:
        raise ValueError(f"The SQL dump inserts into table {table!r} before creating it")
    if match.group(3):
        columns = [_read_sql_identifier(part)[0] for part in _split_sql_parts(match.group(3))]
    else:
        columns = [row[1] for row in table_info]
    if not columns:
        raise ValueError("The SQL dump contains an INSERT with no columns")
    column_sql = ", ".join(_quote(name) for name in columns)
    placeholders = ", ".join("?" for _ in columns)
    ignore = "OR IGNORE " if match.group(1) else ""
    insert = f"INSERT {ignore}INTO {_quote(table)} ({column_sql}) VALUES ({placeholders})"
    values = match.group(4).strip()
    rows: list[list[str]] = []
    index = 0
    while index < len(values):
        while index < len(values) and (values[index].isspace() or values[index] == ","):
            index += 1
        if index == len(values):
            break
        if values[index] != "(":
            raise ValueError("The SQL dump contains malformed INSERT rows")
        start = index + 1
        depth = 1
        quote = ""
        index += 1
        while index < len(values) and depth:
            char = values[index]
            following = values[index + 1] if index + 1 < len(values) else ""
            if quote:
                if char == "\\":
                    index += 2
                    continue
                if char == quote:
                    if following == quote:
                        index += 2
                        continue
                    quote = ""
            elif char in {"'", '"', "`"}:
                quote = char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            index += 1
        if depth:
            raise ValueError("The SQL dump contains an unterminated INSERT row")
        row = _split_sql_parts(values[start:index - 1])
        if len(row) != len(columns):
            raise ValueError("The SQL dump INSERT column and value counts do not match")
        rows.append(row)
    target.executemany(insert, ([_mysql_literal(value) for value in row] for row in rows))
    return len(rows)


def _create_dump_table(target: sqlite3.Connection, statement: str) -> None:
    match = re.match(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?", statement, re.I)
    if not match:
        raise ValueError("The SQL dump contains an unsupported CREATE TABLE statement")
    table, remainder = _read_sql_identifier(statement[match.end():])
    open_paren = statement.find("(", match.end())
    if open_paren < 0:
        raise ValueError(f"The SQL dump has no column definitions for table {table!r}")
    depth = 0
    quote = ""
    close_paren = -1
    index = open_paren
    while index < len(statement):
        char = statement[index]
        following = statement[index + 1] if index + 1 < len(statement) else ""
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                if following == quote:
                    index += 2
                    continue
                quote = ""
        elif char in {"'", '"', "`"}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                close_paren = index
                break
        index += 1
    if close_paren < 0:
        raise ValueError(f"The SQL dump has unterminated column definitions for {table!r}")

    definitions: list[str] = []
    primary: list[str] = []
    indexes: list[tuple[str, bool, list[str]]] = []
    for part in _split_sql_parts(statement[open_paren + 1:close_paren]):
        upper = part.lstrip().upper()
        if upper.startswith("PRIMARY KEY"):
            key_body = part[part.find("(") + 1:part.rfind(")")]
            primary = [_read_sql_identifier(col)[0] for col in _split_sql_parts(key_body)]
            continue
        index_match = re.match(
            r"\s*(UNIQUE(?:\s+(?:KEY|INDEX))?|KEY|INDEX|FULLTEXT\s+(?:KEY|INDEX)|SPATIAL\s+(?:KEY|INDEX))\s*",
            part,
            re.I,
        )
        if index_match:
            unique = index_match.group(1).upper().startswith("UNIQUE")
            key_name, key_remainder = _read_sql_identifier(part[index_match.end():])
            if key_remainder.startswith("("):
                key_body = key_remainder[1:key_remainder.rfind(")")]
                key_columns = []
                for column in _split_sql_parts(key_body):
                    name, _ = _read_sql_identifier(column)
                    key_columns.append(name)
                indexes.append((key_name, unique, key_columns))
            continue
        if upper.startswith(("CONSTRAINT ", "FOREIGN KEY", "CHECK ")):
            continue

        name, definition = _read_sql_identifier(part)
        type_match = re.match(r"([A-Za-z]+)(?:\s*\([^)]*\))?", definition)
        if not type_match:
            raise ValueError(f"The SQL dump has an unsupported column in {table!r}")
        sql_type = _sqlite_type(type_match.group(1))
        column_definition = f"{_quote(name)} {sql_type}"
        if re.search(r"\bCOLLATE\s+\w*_ci\b", definition, re.I):
            column_definition += " COLLATE NOCASE"
        if re.search(r"\bNOT\s+NULL\b", definition, re.I):
            column_definition += " NOT NULL"
        default = re.search(
            r"\bDEFAULT\s+(NULL|CURRENT_TIMESTAMP(?:\(\))?|"
            r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|'(?:\\.|''|[^'])*'|\"(?:\\.|\"\"|[^\"])*\")",
            definition,
            re.I,
        )
        if default:
            literal = default.group(1)
            if literal.upper().startswith("CURRENT_TIMESTAMP"):
                column_definition += " DEFAULT CURRENT_TIMESTAMP"
            elif literal.upper() == "NULL" or re.fullmatch(r"[+-]?\d+(?:\.\d+)?", literal):
                column_definition += f" DEFAULT {literal}"
            else:
                escaped_default = _sql_string(literal).replace("'", "''")
                column_definition += f" DEFAULT '{escaped_default}'"
        if re.search(r"\bAUTO_INCREMENT\b", definition, re.I) and re.search(
            r"\bPRIMARY\s+KEY\b", definition, re.I
        ):
            column_definition = f"{_quote(name)} INTEGER PRIMARY KEY"
        elif re.search(r"\bPRIMARY\s+KEY\b", definition, re.I):
            primary.append(name)
        definitions.append(column_definition)
    if primary:
        definitions.append(
            "PRIMARY KEY (" + ", ".join(_quote(name) for name in primary) + ")"
        )

    temporary_table = f"__gdps_import_{table}"
    target.execute(f"DROP TABLE IF EXISTS {_quote(temporary_table)}")
    target.execute(
        f"CREATE TABLE {_quote(temporary_table)} ({', '.join(definitions)})"
    )
    target.execute(f"DROP TABLE IF EXISTS {_quote(table)}")
    target.execute(
        f"ALTER TABLE {_quote(temporary_table)} RENAME TO {_quote(table)}"
    )
    for index_name, unique, columns in indexes:
        column_sql = ", ".join(_quote(name) for name in columns)
        unique_sql = "UNIQUE " if unique else ""
        target.execute(
            f"CREATE {unique_sql}INDEX {_quote(f'gdps_{table}_{index_name}')} "
            f"ON {_quote(table)} ({column_sql})"
        )


def _set_dump_primary_key(
    target: sqlite3.Connection, table: str, columns: list[str]
) -> None:
    table_info = target.execute(f"PRAGMA table_info({_quote(table)})").fetchall()
    if not table_info:
        raise ValueError(f"The SQL dump alters a table that does not exist: {table!r}")
    existing_primary = [row[1] for row in table_info if row[5]]
    if existing_primary:
        if existing_primary != columns:
            raise ValueError(f"The SQL dump defines multiple primary keys for {table!r}")
        return
    schema = target.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    if schema is None or not schema[0] or not schema[0].rstrip().endswith(")"):
        raise ValueError(f"Could not rebuild table {table!r} with its primary key")
    indexes = target.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ? "
        "AND sql IS NOT NULL",
        (table,),
    ).fetchall()
    temporary_table = f"__gdps_primary_{table}"
    create_sql = schema[0].rstrip()
    create_sql = re.sub(
        r"^(CREATE TABLE\s+)(?:\"(?:\"\"|[^\"])+\"|`(?:``|[^`])+`|\S+)",
        lambda match: match.group(1) + _quote(temporary_table),
        create_sql,
        count=1,
        flags=re.I,
    )
    primary_sql = ", PRIMARY KEY (" + ", ".join(_quote(name) for name in columns) + ")"
    create_sql = create_sql[:-1] + primary_sql + ")"
    target.execute(f"DROP TABLE IF EXISTS {_quote(temporary_table)}")
    target.execute(create_sql)
    column_sql = ", ".join(_quote(row[1]) for row in table_info)
    target.execute(
        f"INSERT INTO {_quote(temporary_table)} ({column_sql}) "
        f"SELECT {column_sql} FROM {_quote(table)}"
    )
    target.execute(f"DROP TABLE {_quote(table)}")
    target.execute(
        f"ALTER TABLE {_quote(temporary_table)} RENAME TO {_quote(table)}"
    )
    for (index_sql,) in indexes:
        target.execute(index_sql)


def _alter_dump_table(target: sqlite3.Connection, statement: str) -> None:
    match = re.match(r"ALTER\s+TABLE\s+", statement, re.I)
    if not match:
        raise ValueError("The SQL dump contains an unsupported ALTER TABLE statement")
    table, operations = _read_sql_identifier(statement[match.end():])
    if not target.execute(f"PRAGMA table_info({_quote(table)})").fetchall():
        raise ValueError(f"The SQL dump alters a table that does not exist: {table!r}")

    for operation in _split_sql_parts(operations):
        primary = re.match(r"\s*ADD\s+PRIMARY\s+KEY\s*", operation, re.I)
        if primary:
            key_definition = operation[primary.end():].strip()
            if not key_definition.startswith("(") or not key_definition.endswith(")"):
                key_definition = key_definition[:key_definition.rfind(")") + 1]
            if not key_definition.startswith("(") or not key_definition.endswith(")"):
                raise ValueError("The SQL dump contains a malformed primary key")
            primary_columns = [
                _read_sql_identifier(column)[0]
                for column in _split_sql_parts(key_definition[1:-1])
            ]
            _set_dump_primary_key(target, table, primary_columns)
            continue
        else:
            if re.fullmatch(r"\s*AUTO_INCREMENT\s*=\s*\d+\s*", operation, re.I):
                continue
            if re.match(
                r"\s*(?:ENGINE|DEFAULT\s+CHARSET|CHARSET|COLLATE)\s*=",
                operation,
                re.I,
            ):
                continue
            if re.match(r"\s*CONVERT\s+TO\s+CHARACTER\s+SET\b", operation, re.I):
                continue
            auto_increment = re.match(
                r"\s*MODIFY\s+", operation, re.I
            )
            if auto_increment:
                column_name, definition = _read_sql_identifier(
                    operation[auto_increment.end():]
                )
                if not re.search(r"\bAUTO_INCREMENT\b", definition, re.I):
                    raise ValueError("The SQL dump contains an unsupported MODIFY operation")
                table_info = target.execute(
                    f"PRAGMA table_info({_quote(table)})"
                ).fetchall()
                if not any(row[1] == column_name and row[5] for row in table_info):
                    raise ValueError(
                        f"AUTO_INCREMENT column {column_name!r} is not a primary key"
                    )
                continue
            key_match = re.match(
                r"\s*ADD\s+(?:(UNIQUE|FULLTEXT|SPATIAL)\s+)?(?:KEY|INDEX)\b",
                operation,
                re.I,
            )
            if not key_match:
                if re.match(r"\s*(?:DISABLE|ENABLE)\s+KEYS\b", operation, re.I):
                    continue
                if re.match(r"\s*ADD\s+CONSTRAINT\b", operation, re.I):
                    continue
                raise ValueError(
                    "The SQL dump contains an unsupported ALTER TABLE operation: "
                    + operation[:120]
                )
            unique = (key_match.group(1) or "").upper() == "UNIQUE"
            key_definition = operation[key_match.end():].strip()
            if key_definition.startswith("("):
                index_name = f"index_{len(operation)}"
            else:
                index_name, key_definition = _read_sql_identifier(key_definition)

        if not key_definition.startswith("(") or not key_definition.endswith(")"):
            key_definition = key_definition[:key_definition.rfind(")") + 1]
        if not key_definition.startswith("(") or not key_definition.endswith(")"):
            raise ValueError("The SQL dump contains a malformed index definition")
        key_columns = []
        for column in _split_sql_parts(key_definition[1:-1]):
            name, _ = _read_sql_identifier(column)
            key_columns.append(name)
        if not key_columns:
            raise ValueError("The SQL dump contains an empty index definition")
        columns = ", ".join(_quote(name) for name in key_columns)
        unique_sql = "UNIQUE " if unique else ""
        target.execute(
            f"CREATE {unique_sql}INDEX IF NOT EXISTS "
            f"{_quote(f'gdps_{table}_{index_name}')} ON {_quote(table)} ({columns})"
        )


def _copy_sql_dump(sql_dump: bytes, sqlite_path: Path) -> int:
    try:
        dump = sql_dump.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("The SQL dump must be UTF-8 encoded") from error
    target = sqlite3.connect(sqlite_path)
    total_rows = 0
    created_tables = 0
    try:
        target.execute("PRAGMA foreign_keys = OFF")
        target.execute("BEGIN IMMEDIATE")
        for statement in _sql_statements(dump):
            normalized = statement.lstrip()
            if re.match(r"CREATE\s+TABLE\b", normalized, re.I):
                _create_dump_table(target, normalized)
                created_tables += 1
            elif re.match(r"INSERT\s+(?:IGNORE\s+)?INTO\b", normalized, re.I):
                total_rows += _insert_rows(target, normalized)
            elif re.match(r"ALTER\s+TABLE\b", normalized, re.I):
                _alter_dump_table(target, normalized)
            elif re.match(
                r"(?:SET\b|START\s+TRANSACTION\b|COMMIT\b|USE\b|"
                r"CREATE\s+DATABASE\b|DROP\s+TABLE\s+IF\s+EXISTS\b|"
                r"LOCK\s+TABLES\b|UNLOCK\s+TABLES\b)",
                normalized,
                re.I,
            ):
                continue
            else:
                raise ValueError("The SQL dump contains an unsupported statement")
        if not created_tables:
            raise ValueError("The SQL dump contains no CREATE TABLE statements")
        target.commit()
        return total_rows
    except Exception:
        target.rollback()
        raise
    finally:
        target.close()


class _PinnedHostKeyPolicy(paramiko.MissingHostKeyPolicy):
    def __init__(self, expected_fingerprint: str):
        self.expected_fingerprint = expected_fingerprint.strip()

    def missing_host_key(self, client, hostname, key):
        fingerprint = "SHA256:" + base64.b64encode(
            hashlib.sha256(key.asbytes()).digest()
        ).decode("ascii").rstrip("=")
        if not self.expected_fingerprint:
            raise HostKeyVerificationError(fingerprint)
        if not hmac.compare_digest(self.expected_fingerprint, fingerprint):
            raise HostKeyVerificationError(fingerprint, mismatch=True)
        client.get_host_keys().add(hostname, key.get_name(), key)


def _connect_sftp(credentials: SFTPCredentials):
    if not all((credentials.host, credentials.user, credentials.password)):
        raise RuntimeError("Enter the SFTP host, username, and password before migrating")
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.set_missing_host_key_policy(
        _PinnedHostKeyPolicy(credentials.host_key_fingerprint)
    )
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
    mysql: MySQLCredentials | None,
    sftp: SFTPCredentials | None,
    sqlite_path: Path,
    destination: Path,
    sql_dump: bytes | None,
    import_database: bool,
    import_files: bool,
) -> dict[str, int]:
    if not import_database and not import_files:
        raise RuntimeError("Select database import, file import, or both")
    if import_database and sql_dump is None and mysql is None:
        raise RuntimeError("Select a SQL dump or enter MySQL connection details")
    if import_files and sftp is None:
        raise RuntimeError("Enter SFTP connection details to import files")

    destination.mkdir(parents=True, exist_ok=True)
    file_count = 0
    row_count = 0
    with tempfile.TemporaryDirectory(prefix=".gdps-migration-", dir=destination) as temp:
        stage = Path(temp)
        if import_files:
            file_count = _stage_assets(sftp, stage)

        backup_path = None
        if import_database:
            if sql_dump is None:
                probe = _connect_mysql(mysql)
                probe.close()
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
            if import_database:
                row_count = (
                    _copy_sql_dump(sql_dump, sqlite_path)
                    if sql_dump is not None
                    else _copy_database(mysql, sqlite_path)
                )
            if import_files:
                _install_staged_assets(stage, destination)
        except Exception:
            if backup_path is not None:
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
    mysql: MySQLCredentials | None,
    sftp: SFTPCredentials | None,
    sqlite_path: Path,
    destination: Path,
    *,
    sql_dump: bytes | None = None,
    import_database: bool = True,
    import_files: bool = True,
) -> dict[str, int]:
    return await asyncio.to_thread(
        _run_migration,
        mysql,
        sftp,
        sqlite_path,
        destination,
        sql_dump,
        import_database,
        import_files,
    )
