import hashlib
import json

from src.database import pool
from src.domain.contract import MIN_ROWS, canonical, normalize
from src.errors import Problem
from src.models import audit, datasets


def prepare(data):
    try:
        rows = normalize([row.model_dump() for row in data.rows])
    except ValueError as error:
        raise Problem(422, "invalid_observations", str(error)) from None
    if len(rows) < MIN_ROWS:
        raise Problem(422, "insufficient_rows", f"This project requires at least {MIN_ROWS} observations.")
    # Hash the canonical (id-sorted) ordering so a shuffled re-recording of the
    # same 180 observations yields the identical checksum and stays the same batch.
    ordered = canonical(rows)
    checksum = hashlib.sha256(
        json.dumps(ordered, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
    ).hexdigest()
    return ordered, checksum


def ingest(data, actor_id):
    rows, checksum = prepare(data)
    with pool.connection() as conn:
        item, created = datasets.insert(conn, data.name, checksum, rows, actor_id)
        if item["checksum"] != checksum:
            raise Problem(409, "dataset_name_conflict", "That name already identifies different observations.")
        if created:
            audit.record(conn, actor_id, "dataset.ingested", item["id"], {"rows": len(rows), "checksum": checksum})
        else:
            # Re-recording (including a shuffled retry) resolves to the same batch;
            # the original rows stay untouched and the repeat is recorded, not overwritten.
            audit.record(
                conn, actor_id, "dataset.rerecorded", item["id"],
                {"rows": len(rows), "checksum": checksum, "reused": True},
            )
    return item


def detail(dataset_id):
    with pool.connection() as conn:
        record = datasets.retrieve(conn, dataset_id)
    if record is None:
        raise Problem(404, "dataset_missing", "Observation batch was not found.")
    return {**record, "preview": record["rows"][:5]}


def full_records(dataset_id):
    """Return every observation of a batch by its batch number (dataset id).

    One primary-key lookup returns the whole 180-row batch, including all
    original records after any number of shuffled re-recordings.
    """
    with pool.connection() as conn:
        record = datasets.retrieve(conn, dataset_id)
    if record is None:
        raise Problem(404, "dataset_missing", "Observation batch was not found.")
    return {
        "batch_no": record["id"],
        "name": record["name"],
        "checksum": record["checksum"],
        "row_count": record["row_count"],
        "created_at": record["created_at"],
        "rows": record["rows"],
    }


def list_batches(limit, offset, name=None):
    with pool.connection() as conn:
        return datasets.latest(conn, limit, offset, name)
