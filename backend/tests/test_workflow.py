"""End-to-end behaviour required by the re-recording / handoff redesign."""
import random
import time

from src.domain.contract import Parameters
from src.domain.algorithm import evaluate
from src.enums import Role
from tests.helpers import auth_headers, make_user

from src.domain.fixture import sample_rows


def _shuffled(rows):
    out = rows.copy()
    random.Random(2026).shuffle(out)
    assert [r["id"] for r in out] != [r["id"] for r in rows]
    return out


def _ingest(client, headers, name, rows):
    return client.post("/api/joint-surveys", json={"name": name, "rows": rows}, headers=headers)


def _approve_run(client, reviewer_headers, run_id):
    return client.put(
        f"/api/runs/{run_id}/review",
        json={"verdict": "approve", "note": "Holdout metric within the 2.5 threshold."},
        headers=reviewer_headers,
    )


def test_shuffled_rerecord_is_same_batch_and_keeps_conclusion(client):
    analyst = make_user(Role.ANALYST)
    headers = auth_headers(analyst)
    base = sample_rows()

    first = _ingest(client, headers, "bridge-joint-w18", base)
    assert first.status_code == 201, first.text
    batch_id = first.json()["id"]

    # Shuffled re-recording of the identical 180 observations.
    second = _ingest(client, headers, "bridge-joint-w18", _shuffled(base))
    assert second.status_code == 201, second.text
    assert second.json()["id"] == batch_id, "re-record must resolve to the same batch number"
    assert second.json()["checksum"] == first.json()["checksum"], "checksum must be order independent"

    # Original 180 records are retained in full and returned by batch number.
    started = time.perf_counter()
    records = client.get(f"/api/joint-surveys/{batch_id}/records", headers=headers)
    elapsed = time.perf_counter() - started
    assert records.status_code == 200
    body = records.json()
    assert body["row_count"] == 180
    assert len(body["rows"]) == 180
    assert {row["id"] for row in body["rows"]} == {row["id"] for row in base}
    assert elapsed < 5.0, f"full batch returned in {elapsed:.3f}s, must be under 5s"


def test_candidates_and_metric_stable_across_rerecord_and_retry(client):
    params = Parameters()
    base = sample_rows()
    result_a = evaluate(base, params)
    result_b = evaluate(_shuffled(base), params)
    result_c = evaluate(base, params)  # retry

    assert result_a["metrics"] == result_b["metrics"] == result_c["metrics"]
    flagged_a = [r["id"] for r in result_a["records"] if r["review"]]
    flagged_b = [r["id"] for r in result_b["records"] if r["review"]]
    assert flagged_a == flagged_b
    assert len(flagged_a) == 19  # the previously lost 19th candidate is preserved


def _two_approved_runs_on_same_batch(client, analyst_headers, reviewer_headers):
    base = sample_rows()
    batch = _ingest(client, analyst_headers, "handoff-batch", base).json()["id"]

    def submit():
        resp = client.post(
            "/api/runs", json={"dataset_id": batch, "parameters": {"trees": 40}},
            headers=analyst_headers,
        )
        assert resp.status_code == 202, resp.text
        return resp.json()["id"]

    run_one = submit()
    run_two = submit()
    return batch, run_one, run_two


def _complete_runs(run_ids):
    """Drive the queued runs through the real worker computation inline."""
    from src.services.compute import process_one

    processed = 0
    while processed < len(run_ids):
        if process_one():
            processed += 1
        else:
            break
    from src.models import runs as run_model
    from src.database import pool

    with pool.connection() as conn:
        states = {rid: run_model.retrieve(conn, rid)["state"] for rid in run_ids}
    assert all(state == "succeeded" for state in states.values()), states


def test_only_one_current_handoff_and_withdrawn_cannot_be_referenced(client):
    analyst = make_user(Role.ANALYST)
    reviewer = make_user(Role.REVIEWER)
    analyst_headers, reviewer_headers = auth_headers(analyst), auth_headers(reviewer)

    batch, run_one, run_two = _two_approved_runs_on_same_batch(client, analyst_headers, reviewer_headers)
    _complete_runs([run_one, run_two])

    # First approval creates the operative handoff.
    assert _approve_run(client, reviewer_headers, run_one).status_code == 200
    current_one = client.get(f"/api/joint-surveys/{batch}/handoff", headers=analyst_headers)
    assert current_one.status_code == 200
    first_handoff = current_one.json()
    assert first_handoff["status"] == "current"
    assert client.get(f"/api/runs/{run_one}/release", headers=analyst_headers).status_code == 200

    # Second approval withdraws the first and becomes the single current handoff.
    assert _approve_run(client, reviewer_headers, run_two).status_code == 200
    current_two = client.get(f"/api/joint-surveys/{batch}/handoff", headers=analyst_headers).json()
    assert current_two["status"] == "current"
    assert current_two["run_id"] == run_two
    assert current_two["id"] != first_handoff["id"]

    # Exactly one current handoff exists for the batch.
    history = client.get(f"/api/joint-surveys/{batch}/handoff/history", headers=reviewer_headers)
    assert history.status_code == 200
    items = history.json()
    assert len([h for h in items if h["status"] == "current"]) == 1
    withdrawn = next(h for h in items if h["id"] == first_handoff["id"])
    assert withdrawn["status"] == "withdrawn"
    assert withdrawn["withdrawn_at"] is not None

    # The withdrawn handoff (run one) can no longer be referenced for release.
    blocked = client.get(f"/api/runs/{run_one}/release", headers=analyst_headers)
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "handoff_withdrawn"
    blocked_csv = client.get(f"/api/runs/{run_one}/release.csv", headers=analyst_headers)
    assert blocked_csv.status_code == 409

    # The current handoff still releases.
    assert client.get(f"/api/runs/{run_two}/release", headers=analyst_headers).status_code == 200
    assert client.get(f"/api/runs/{run_two}/release.csv", headers=analyst_headers).status_code == 200

    # The withdrawn handoff remains readable by id for audit.
    audited = client.get(f"/api/handoffs/{first_handoff['id']}", headers=analyst_headers)
    assert audited.status_code == 200
    assert audited.json()["status"] == "withdrawn"


def test_retry_of_failed_or_queued_run_reuses_idempotency_key(client):
    analyst = make_user(Role.ANALYST)
    headers = auth_headers(analyst)
    batch = _ingest(client, headers, "idem-batch", sample_rows()).json()["id"]
    payload = {"dataset_id": batch, "parameters": {"trees": 40}}
    first = client.post("/api/runs", json=payload, headers={**headers, "Idempotency-Key": "k-123"})
    duplicate = client.post("/api/runs", json=payload, headers={**headers, "Idempotency-Key": "k-123"})
    assert first.status_code == 202 and duplicate.status_code == 202
    assert first.json()["id"] == duplicate.json()["id"]


def test_name_filter_finds_batch_number(client):
    analyst = make_user(Role.ANALYST)
    headers = auth_headers(analyst)
    batch = _ingest(client, headers, "lookup-batch", sample_rows()).json()
    found = client.get("/api/joint-surveys", params={"name": "lookup-batch"}, headers=headers)
    assert found.status_code == 200
    assert [item["id"] for item in found.json()] == [batch["id"]]
