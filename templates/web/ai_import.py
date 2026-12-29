"""One-shot import into a new, isolated Cube AI schema. Run in the binding image."""
import datetime
import re
import sqlite3
from pathlib import Path

import sqlalchemy as sa

from ai import Adapter
from service import Instance


def identifier(name):
    if not re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]*", name):
        raise ValueError("unsupported identifier")
    return "`" + name + "`"


def convert(value, sql_type):
    if isinstance(value, str) and sql_type in ("datetime", "timestamp"):
        parsed = datetime.datetime.fromisoformat(value)
        if parsed.tzinfo:
            parsed = parsed.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return parsed
    return value


def migrate(source, target):
    if source.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise ValueError("invalid source")
    rows = source.execute("SELECT slot, instance_uuid, proof FROM cube_instance").fetchall()
    if len(rows) != 1 or rows[0][0] != 1:
        raise ValueError("invalid source identity")
    target.instance.verify(*rows[0][1:])
    tables = {name for name, in source.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    if not {"users", "options", "tokens", "cube_instance"}.issubset(tables):
        raise ValueError("incomplete source")
    seq = dict(source.execute("SELECT name,seq FROM sqlite_sequence")) if "sqlite_sequence" in tables else {}
    tables.difference_update(("sqlite_sequence", "cube_instance"))
    with target.engine.begin() as db:
        target.verify_instance(db)
        if db.exec_driver_sql("SELECT COUNT(*) FROM users").scalar_one():
            raise ValueError("target already initialized")
        engines = dict(db.exec_driver_sql(
            "SELECT TABLE_NAME,ENGINE FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE()").all())
        if not tables.issubset(engines) or any(engines[t] != "InnoDB" for t in tables):
            raise ValueError("missing or nontransactional destination table")
        db.exec_driver_sql("SET time_zone='+00:00'")
        db.exec_driver_sql("SET SESSION sql_mode='STRICT_ALL_TABLES,NO_AUTO_VALUE_ON_ZERO'")
        total = 0
        for name in sorted(tables):
            table = identifier(name)
            reader = source.execute(f"SELECT * FROM {table}")
            cols = [entry[0] for entry in reader.description]
            types = dict(db.exec_driver_sql(
                "SELECT COLUMN_NAME,DATA_TYPE FROM information_schema.columns "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s", (name,)).all())
            if not set(cols).issubset(types):
                raise ValueError("incompatible columns in " + name)
            db.exec_driver_sql(f"DELETE FROM {table}")
            statement = (f"INSERT INTO {table} (" + ",".join(map(identifier, cols))
                         + ") VALUES (" + ",".join(["%s"] * len(cols)) + ")")
            count = 0
            while batch := reader.fetchmany(128):
                values = [tuple(convert(v, types[c]) for c, v in zip(cols, row)) for row in batch]
                db.exec_driver_sql(statement, values)
                count += len(batch)
            if db.exec_driver_sql(f"SELECT COUNT(*) FROM {table}").scalar_one() != count:
                raise ValueError("row count mismatch")
            total += count
        target.verify_instance(db)
    # MySQL DDL commits implicitly. Keep all DDL outside the copy transaction.
    with target.engine.begin() as db:
        for name, value in seq.items():
            if name in tables:
                table = identifier(name)
                db.exec_driver_sql(f"ALTER TABLE {table} AUTO_INCREMENT={int(value) + 1}")
    print("Cube AI SQLite → MySQL verified:", len(tables), "tables,", total, "rows")


if __name__ == "__main__":
    try:
        instance = Instance()
        with sqlite3.connect(Path("/source.db").as_uri() + "?immutable=1&mode=ro", uri=True) as source:
            migrate(source, Adapter(instance))
    except Exception as exc:
        # Never expose column values or credentials in deployment logs.
        detail = getattr(getattr(exc, "orig", None), "args", ())
        code = detail[0] if detail and isinstance(detail[0], int) else ""
        raise SystemExit(f"AI SQLite 迁移失败 {type(exc).__name__} {code}") from None
