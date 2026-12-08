"""Persistence for the operative handoff lifecycle.

A batch has zero or one *current* handoff. Issuing a new handoff for a batch
withdraws the previous current one in the same transaction, so a re-recording
or a re-approval can never leave two operative handoffs. Withdrawn handoffs are
kept for audit but can no longer be referenced for release.
"""
from uuid import uuid4

from psycopg.types.json import Jsonb

from src.enums import HandoffStatus


SUMMARY = (
    "h.id, h.dataset_id, h.run_id, h.status, h.action, h.review_ids, "
    "h.created_at, h.withdrawn_at, h.withdrawal_reason"
)


def current_for_dataset(conn, dataset_id, lock=False):
    clause = "FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT {SUMMARY} FROM handoffs h WHERE h.dataset_id=%s AND h.status=%s {clause}",
        (dataset_id, HandoffStatus.CURRENT.value),
    ).fetchone()


def current_for_run(conn, run_id):
    return conn.execute(
        f"SELECT {SUMMARY} FROM handoffs h WHERE h.run_id=%s AND h.status=%s",
        (run_id, HandoffStatus.CURRENT.value),
    ).fetchone()


def retrieve(conn, handoff_id):
    return conn.execute(
        f"SELECT {SUMMARY} FROM handoffs h WHERE h.id=%s", (handoff_id,),
    ).fetchone()


def history_for_dataset(conn, dataset_id):
    return conn.execute(
        f"SELECT {SUMMARY} FROM handoffs h WHERE h.dataset_id=%s ORDER BY h.created_at DESC, h.id DESC",
        (dataset_id,),
    ).fetchall()


def issue(conn, dataset_id, run_id, handoff, reason):
    """Withdraw any operative handoff for the batch, then issue the new one.

    The caller must already hold a row lock on the parent dataset so that two
    concurrent approvals serialize here instead of racing the unique index.
    """
    withdrawn = conn.execute(
        """UPDATE handoffs SET status=%s, withdrawn_at=now(), withdrawal_reason=%s
        WHERE dataset_id=%s AND status=%s RETURNING id""",
        (HandoffStatus.WITHDRAWN.value, reason, dataset_id, HandoffStatus.CURRENT.value),
    ).fetchall()
    conn.execute(
        """INSERT INTO handoffs(id,dataset_id,run_id,status,action,review_ids)
        VALUES (%s,%s,%s,%s,%s,%s)""",
        (
            uuid4(), dataset_id, run_id, HandoffStatus.CURRENT.value,
            handoff["action"], Jsonb(handoff["review_ids"]),
        ),
    )
    return current_for_dataset(conn, dataset_id), [row["id"] for row in withdrawn]
