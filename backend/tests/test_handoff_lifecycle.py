"""Concurrency, lifecycle and audit guarantees around the single handoff."""
import threading

from src.database import pool
from src.enums import HandoffStatus, Role, Verdict
from src.models import handoffs as handoff_model
from src.schemas.reviews import ReviewInput
from src.services import reviews as review_service
from tests.helpers import auth_headers, make_user

from src.domain.fixture import sample_rows


def _ingest_and_run(client, headers, name, trees=40):
    batch = client.post(
        "/api/joint-surveys", json={"name": name, "rows": sample_rows()}, headers=headers,
    ).json()["id"]
    run = client.post(
        "/api/runs", json={"dataset_id": batch, "parameters": {"trees": trees}}, headers=headers,
    ).json()["id"]
    from src.services.compute import process_one

    while process_one():
        pass
    return batch, run


def _review(verdict, note="Holdout metric reviewed and acceptable for this shift."):
    return ReviewInput(verdict=verdict, note=note)


def test_concurrent_approvals_leave_exactly_one_current_handoff(client):
    analyst = make_user(Role.ANALYST)
    reviewer = make_user(Role.REVIEWER)
    headers = auth_headers(analyst)
    batch, run_one = _ingest_and_run(client, headers, "concurrent-batch-1")
    # A second run on the same batch.
    run_two = client.post(
        "/api/runs", json={"dataset_id": batch, "parameters": {"trees": 40}}, headers=headers,
    ).json()["id"]
    from src.services.compute import process_one

    while process_one():
        pass

    barrier = threading.Barrier(2)
    errors = []

    def approve(run_id):
        try:
            barrier.wait()
            review_service.decide(run_id, reviewer["id"], _review(Verdict.APPROVE))
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    t1 = threading.Thread(target=approve, args=(run_one,))
    t2 = threading.Thread(target=approve, args=(run_two,))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert not errors, errors

    with pool.connection() as conn:
        current = handoff_model.current_for_dataset(conn, batch)
        history = handoff_model.history_for_dataset(conn, batch)
    assert current is not None
    assert len([h for h in history if h["status"] == HandoffStatus.CURRENT.value]) == 1
    # Both runs are approved; the superseded handoff was withdrawn, not deleted.
    assert len(history) == 2
    assert len([h for h in history if h["status"] == HandoffStatus.WITHDRAWN.value]) == 1


def test_database_rejects_two_current_handoffs(client):
    """The partial unique index is a defense-in-depth backstop."""
    analyst = make_user(Role.ANALYST)
    headers = auth_headers(analyst)
    batch, run = _ingest_and_run(client, headers, "index-backstop")
    reviewer = make_user(Role.REVIEWER)
    review_service.decide(run, reviewer["id"], _review(Verdict.APPROVE))

    import psycopg
    from psycopg.types.json import Jsonb
    from uuid import uuid4

    # A current handoff already exists for the batch; inserting a second must fail.
    raised = None
    with pool.connection() as conn:
        try:
            conn.execute(
                "INSERT INTO handoffs(id,dataset_id,run_id,status,action,review_ids) "
                "VALUES (%s,%s,%s,%s,%s,%s)",
                (uuid4(), batch, run, HandoffStatus.CURRENT.value, "y", Jsonb(["x"])),
            )
        except psycopg.errors.UniqueViolation as exc:
            raised = exc
        conn.rollback()
    assert isinstance(raised, psycopg.errors.UniqueViolation)


def test_reject_creates_no_handoff_and_blocks_release(client):
    analyst = make_user(Role.ANALYST)
    reviewer = make_user(Role.REVIEWER)
    headers = auth_headers(analyst)
    batch, run = _ingest_and_run(client, headers, "rejected-batch")
    review_service.decide(run, reviewer["id"], _review(Verdict.REJECT, "Quality below the team standard, reject."))

    with pool.connection() as conn:
        assert handoff_model.current_for_dataset(conn, batch) is None
        assert handoff_model.history_for_dataset(conn, batch) == []
    blocked = client.get(f"/api/runs/{run}/release", headers=headers)
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "release_not_approved"


def test_repeated_identical_approval_is_idempotent_and_keeps_one_handoff(client):
    analyst = make_user(Role.ANALYST)
    reviewer = make_user(Role.REVIEWER)
    headers = auth_headers(analyst)
    batch, run = _ingest_and_run(client, headers, "idem-approval")
    payload = {"verdict": "approve", "note": "Holdout metric within the 2.5 threshold."}
    first = client.put(f"/api/runs/{run}/review", json=payload, headers=auth_headers(reviewer))
    second = client.put(f"/api/runs/{run}/review", json=payload, headers=auth_headers(reviewer))
    assert first.status_code == 200 and second.status_code == 200
    with pool.connection() as conn:
        history = handoff_model.history_for_dataset(conn, batch)
    assert len(history) == 1 and history[0]["status"] == HandoffStatus.CURRENT.value


def test_handoff_candidates_match_triage_and_are_stable(client):
    analyst = make_user(Role.ANALYST)
    reviewer = make_user(Role.REVIEWER)
    headers = auth_headers(analyst)
    batch, run = _ingest_and_run(client, headers, "candidate-match")
    review_service.decide(run, reviewer["id"], _review(Verdict.APPROVE))

    triage = client.get(f"/api/runs/{run}/triage", headers=headers).json()
    handoff = client.get(f"/api/joint-surveys/{batch}/handoff", headers=headers).json()
    triage_ids = [item["id"] for item in triage["items"]]
    assert triage["total"] == 19
    assert sorted(triage_ids) == sorted(handoff["review_ids"])
    assert handoff["action"] == "schedule_joint_resurvey"


def test_rerecord_and_reapproval_preserve_audit_trail(client):
    analyst = make_user(Role.ANALYST)
    reviewer = make_user(Role.REVIEWER)
    headers = auth_headers(analyst)
    import random

    base = sample_rows()
    shuffled = base.copy(); random.Random(11).shuffle(shuffled)
    name = "audit-batch"
    client.post("/api/joint-surveys", json={"name": name, "rows": base}, headers=headers)
    client.post("/api/joint-surveys", json={"name": name, "rows": shuffled}, headers=headers)

    batch, run = _ingest_and_run(client, headers, "audit-approval-target")
    review_service.decide(run, reviewer["id"], _review(Verdict.APPROVE))

    from src.models import audit

    with pool.connection() as conn:
        actions = [row["action"] for row in audit.recent(conn, 100)]
    assert "dataset.rerecorded" in actions
    assert "handoff.issued" in actions
