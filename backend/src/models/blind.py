"""盲测组、行程批与盲测登记的存储访问。

并发规则（公开与加报按入账先后处理）：所有改变组状态的事务都先
`SELECT ... FOR UPDATE` 锁住盲测组行，PostgreSQL 行锁保证入账顺序。
"""
from uuid import uuid4

from psycopg.types.json import Jsonb

from src.errors import Problem


GROUP_SUMMARY = "id, dataset_id, name, state, created_by, created_at, unsealed_at"
REGISTRATION_SUMMARY = (
    "id, group_id, batch_id, window_samples, state, attempts, created_at, finished_at, failure, report"
)


def create_group(conn, dataset_id, name, actor_id):
    group = conn.execute(
        f"INSERT INTO blind_groups(id,dataset_id,name,created_by) VALUES (%s,%s,%s,%s) "
        f"ON CONFLICT(dataset_id,name) DO NOTHING RETURNING {GROUP_SUMMARY}",
        (uuid4(), dataset_id, name, actor_id),
    ).fetchone()
    if group is None:
        raise Problem(409, "blind_group_name_conflict", "That group name already exists for the batch.")
    return group


def lock_group(conn, group_id):
    group = conn.execute(
        f"SELECT * FROM blind_groups WHERE id=%s FOR UPDATE", (group_id,),
    ).fetchone()
    if group is None:
        raise Problem(404, "blind_group_missing", "Blind group was not found.")
    return group


def get_group(conn, group_id):
    group = conn.execute(f"SELECT {GROUP_SUMMARY} FROM blind_groups WHERE id=%s", (group_id,)).fetchone()
    if group is None:
        raise Problem(404, "blind_group_missing", "Blind group was not found.")
    return group


def list_groups(conn, dataset_id, limit, offset):
    if dataset_id is not None:
        return conn.execute(
            f"SELECT {GROUP_SUMMARY} FROM blind_groups WHERE dataset_id=%s "
            "ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s",
            (dataset_id, limit, offset),
        ).fetchall()
    return conn.execute(
        f"SELECT {GROUP_SUMMARY} FROM blind_groups ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


def insert_batch(conn, group_id, ordinal, holdout_cycles, *, published=False):
    return conn.execute(
        "INSERT INTO stroke_batches(id,group_id,ordinal,holdout_cycles,published) "
        "VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING "
        "RETURNING id,group_id,ordinal,holdout_cycles,published,created_at",
        (uuid4(), group_id, ordinal, Jsonb(sorted(holdout_cycles)), published),
    ).fetchone()


def list_batches(conn, group_id):
    return conn.execute(
        "SELECT id,group_id,ordinal,holdout_cycles,published,created_at "
        "FROM stroke_batches WHERE group_id=%s ORDER BY ordinal",
        (group_id,),
    ).fetchall()


def get_batch(conn, batch_id):
    batch = conn.execute(
        "SELECT id,group_id,ordinal,holdout_cycles,published,created_at FROM stroke_batches WHERE id=%s",
        (batch_id,),
    ).fetchone()
    if batch is None:
        raise Problem(404, "stroke_batch_missing", "Stroke batch was not found.")
    return batch


def find_identity_batch(conn, group_id, holdout_cycles):
    """按行程集合（而非批号）查找同批。"""
    return conn.execute(
        "SELECT id,group_id,ordinal,holdout_cycles,published,created_at FROM stroke_batches "
        "WHERE group_id=%s AND md5(holdout_cycles::text)=md5(%s::jsonb::text)",
        (group_id, Jsonb(sorted(holdout_cycles))),
    ).fetchone()


def list_registrations(conn, group_id):
    return conn.execute(
        f"SELECT {REGISTRATION_SUMMARY} FROM blind_registrations WHERE group_id=%s "
        "ORDER BY window_samples,id",
        (group_id,),
    ).fetchall()


def find_registration(conn, group_id, window_samples):
    return conn.execute(
        f"SELECT {REGISTRATION_SUMMARY} FROM blind_registrations WHERE group_id=%s AND window_samples=%s",
        (group_id, window_samples),
    ).fetchone()


def insert_registration(conn, group_id, batch_id, window_samples):
    return conn.execute(
        "INSERT INTO blind_registrations(id,group_id,batch_id,window_samples) "
        "VALUES (%s,%s,%s,%s) ON CONFLICT(group_id,window_samples) DO NOTHING "
        f"RETURNING {REGISTRATION_SUMMARY}",
        (uuid4(), group_id, batch_id, window_samples),
    ).fetchone()


def get_registration(conn, registration_id, *, lock=False):
    statement = "SELECT * FROM blind_registrations WHERE id=%s FOR UPDATE" if lock else "SELECT * FROM blind_registrations WHERE id=%s"
    registration = conn.execute(statement, (registration_id,)).fetchone()
    if registration is None:
        raise Problem(404, "blind_registration_missing", "Registered window length was not found.")
    return registration


def claim(conn):
    """沿用 runs 表同一套租约：中断后续跑仍用原窗长与原行程批。"""
    job = conn.execute(
        """WITH candidate AS (
            SELECT id FROM blind_registrations
            WHERE state='queued' OR (state='running' AND lease_until<now() AND attempts<3)
            ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1
        ) UPDATE blind_registrations r SET state='running', attempts=r.attempts+1, claim_token=%s,
            lease_until=now()+interval '3 minutes'
        FROM candidate c WHERE r.id=c.id RETURNING r.*""",
        (uuid4(),),
    ).fetchone()
    if job is None:
        conn.execute(
            """UPDATE blind_registrations SET state='failed', failure='Worker lease expired three times.',
            finished_at=now(), claim_token=NULL, lease_until=NULL
            WHERE state='running' AND lease_until<now() AND attempts>=3"""
        )
    return job


def finish(conn, registration_id, claim_token, report, failure):
    state = "failed" if failure else "succeeded"
    payload = Jsonb(report) if report is not None else None
    return conn.execute(
        """UPDATE blind_registrations SET state=%s, report=%s, failure=%s, finished_at=now(),
        lease_until=NULL, claim_token=NULL WHERE id=%s AND claim_token=%s AND state='running' RETURNING id""",
        (state, payload, failure, registration_id, claim_token),
    ).fetchone()


def mark_unsealed(conn, group_id):
    conn.execute(
        "UPDATE blind_groups SET state='unsealed', unsealed_at=now() WHERE id=%s AND state='sealed'",
        (group_id,),
    )
    conn.execute(
        "UPDATE stroke_batches SET published=true WHERE group_id=%s AND published=false",
        (group_id,),
    )


def sealed_holdout_cycles(conn, dataset_id):
    """该观测批次上仍处于封存期的全部盲测行程。"""
    rows = conn.execute(
        """SELECT DISTINCT cycle FROM stroke_batches b
        JOIN blind_groups g ON g.id=b.group_id,
        LATERAL jsonb_array_elements_text(b.holdout_cycles) AS cycle
        WHERE g.dataset_id=%s AND g.state='sealed'""",
        (dataset_id,),
    ).fetchall()
    return [row["cycle"] for row in rows]
