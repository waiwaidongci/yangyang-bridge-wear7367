from uuid import uuid4

from psycopg.types.json import Jsonb


SUMMARY = "id, name, checksum, row_count, created_at"


def insert(conn, name, checksum, rows, actor_id):
    created = conn.execute(
        f"INSERT INTO datasets(id,name,checksum,rows,row_count,created_by) "
        f"VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(name) DO NOTHING RETURNING {SUMMARY}",
        (uuid4(), name, checksum, Jsonb(rows), len(rows), actor_id),
    ).fetchone()
    if created:
        return created, True
    return conn.execute(f"SELECT {SUMMARY} FROM datasets WHERE name=%s", (name,)).fetchone(), False


def retrieve(conn, dataset_id):
    return conn.execute("SELECT * FROM datasets WHERE id=%s", (dataset_id,)).fetchone()


def retrieve_by_name(conn, name):
    return conn.execute("SELECT * FROM datasets WHERE name=%s", (name,)).fetchone()


def latest(conn, limit, offset, name=None):
    if name is None:
        query = f"SELECT {SUMMARY} FROM datasets"
        args = ()
    else:
        query = f"SELECT {SUMMARY} FROM datasets WHERE name=%s"
        args = (name,)
    return conn.execute(
        query + " ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (*args, limit, offset),
    ).fetchall()
