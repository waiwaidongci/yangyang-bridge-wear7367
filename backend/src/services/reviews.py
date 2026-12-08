from src.database import pool
from src.enums import RunState, Verdict
from src.errors import Problem
from src.models import audit, handoffs, reviews, runs


def read(run_id):
    with pool.connection() as conn:
        review = reviews.retrieve(conn, run_id)
    if review is None:
        raise Problem(404, "review_missing", "The run has no final review.")
    return review


def decide(run_id, actor_id, data):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id, lock=True)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        existing = reviews.retrieve(conn, run_id)
        if existing is not None:
            if existing["verdict"] == data.verdict and existing["note"] == data.note:
                return existing
            raise Problem(409, "review_finalized", "This run already has a final review.")
        if run["state"] != RunState.SUCCEEDED:
            raise Problem(409, "run_not_complete", "Review requires a successful run.")
        report = run["report"]
        if data.verdict == Verdict.APPROVE and not report["handoff"]["eligible"]:
            raise Problem(409, "gate_not_met", "The reported value did not meet the handoff rule.")
        review = reviews.create(conn, run_id, actor_id, data)
        audit.record(conn, actor_id, "review.finalized", run_id, {"verdict": data.verdict.value})

        if data.verdict == Verdict.APPROVE:
            # Lock the parent batch so concurrent approvals serialize and the
            # "one current handoff per batch" invariant always holds.
            conn.execute("SELECT id FROM datasets WHERE id=%s FOR UPDATE", (run["dataset_id"],))
            reason = f"Superseded by approved run {run_id}."
            handoff, withdrawn = handoffs.issue(
                conn, run["dataset_id"], run_id, report["handoff"], reason,
            )
            audit.record(
                conn, actor_id, "handoff.issued", handoff["id"],
                {"dataset_id": str(run["dataset_id"]), "run_id": str(run_id),
                 "action": handoff["action"], "withdrawn_handoffs": [str(handled) for handled in withdrawn]},
            )
    return review
