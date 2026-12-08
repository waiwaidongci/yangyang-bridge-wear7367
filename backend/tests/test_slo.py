"""The 5-second service-level objective for whole-batch reads."""
import time

from src.enums import Role, Verdict
from src.schemas.reviews import ReviewInput
from src.services import reviews as review_service
from tests.helpers import auth_headers, make_user

from src.domain.fixture import sample_rows


def _approved_batch(client, headers, name):
    batch = client.post(
        "/api/joint-surveys", json={"name": name, "rows": sample_rows()}, headers=headers,
    ).json()["id"]
    run = client.post(
        "/api/runs", json={"dataset_id": batch, "parameters": {"trees": 40}}, headers=headers,
    ).json()["id"]
    from src.services.compute import process_one

    while process_one():
        pass
    reviewer = make_user(Role.REVIEWER)
    review_service.decide(
        run, reviewer["id"],
        ReviewInput(verdict=Verdict.APPROVE, note="Holdout metric within the 2.5 threshold."),
    )
    return batch, run


def test_full_batch_records_return_under_five_seconds(client):
    analyst = make_user(Role.ANALYST)
    headers = auth_headers(analyst)
    batch, _run = _approved_batch(client, headers, "slo-records")

    timings = []
    for _ in range(3):
        started = time.perf_counter()
        resp = client.get(f"/api/joint-surveys/{batch}/records", headers=headers)
        timings.append(time.perf_counter() - started)
        assert resp.status_code == 200
        assert len(resp.json()["rows"]) == 180
    assert max(timings) < 5.0, timings


def test_release_payload_return_under_five_seconds(client):
    analyst = make_user(Role.ANALYST)
    headers = auth_headers(analyst)
    batch, run = _approved_batch(client, headers, "slo-release")

    started = time.perf_counter()
    release = client.get(f"/api/runs/{run}/release", headers=headers)
    json_elapsed = time.perf_counter() - started
    assert release.status_code == 200
    assert json_elapsed < 5.0

    started = time.perf_counter()
    csv_resp = client.get(f"/api/runs/{run}/release.csv", headers=headers)
    csv_elapsed = time.perf_counter() - started
    assert csv_resp.status_code == 200
    assert csv_elapsed < 5.0
    # Header plus one CSV line per holdout record.
    assert csv_resp.text.count("\n") > 1
