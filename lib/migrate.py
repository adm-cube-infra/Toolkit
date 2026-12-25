"""Run as the local PostgreSQL owner, reading only the supplied release migrations."""
import json
import sys


def apply_sql(db, steps):
    db.execute("SELECT pg_advisory_xact_lock(71932, 81)")
    db.execute("CREATE TABLE IF NOT EXISTS public.cube_toolkit_migrations "
               "(name text primary key, sha text not null, installed timestamptz default now())")
    done = db.execute("SELECT name,sha FROM public.cube_toolkit_migrations ORDER BY name").fetchall()
    if done != [(name, sha) for name, sha, _ in steps[:len(done)]]:
        raise ValueError("数据库迁移历史不匹配，禁止降级或改写已有迁移")
    for name, sha, sql in steps[len(done):]:
        db.execute(sql)
        db.execute("INSERT INTO public.cube_toolkit_migrations(name,sha) VALUES(%s,%s)", (name,sha))


if __name__ == "__main__":
    import psycopg
    with psycopg.connect(dbname="cube_portal", port=int(sys.argv[1]),
                         host="/var/run/postgresql") as db:
        apply_sql(db, json.load(sys.stdin))
