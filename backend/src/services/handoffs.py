"""Read access to the operative handoff and its withdrawal history."""
from src.database import pool
from src.errors import Problem
from src.models import handoffs


def current(dataset_id):
    with pool.connection() as conn:
        handoff = handoffs.current_for_dataset(conn, dataset_id)
    if handoff is None:
        raise Problem(404, "handoff_missing", "This batch has no operative handoff yet.")
    return handoff


def detail(handoff_id):
    with pool.connection() as conn:
        handoff = handoffs.retrieve(conn, handoff_id)
    if handoff is None:
        raise Problem(404, "handoff_missing", "Handoff was not found.")
    return handoff


def history(dataset_id):
    with pool.connection() as conn:
        return handoffs.history_for_dataset(conn, dataset_id)
