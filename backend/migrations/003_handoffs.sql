-- A handoff is the single operative conclusion produced when a reviewer approves
-- a run. Re-recording a batch or retrying a run must never leave two operative
-- handoffs for the same batch: approving a new run withdraws the previous one.
-- The partial unique index enforces "at most one current handoff per batch".
CREATE TABLE handoffs (
    id uuid PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    run_id uuid NOT NULL REFERENCES runs(id),
    status text NOT NULL DEFAULT 'current' CHECK (status IN ('current','withdrawn')),
    action text NOT NULL,
    review_ids jsonb NOT NULL CHECK (jsonb_typeof(review_ids) = 'array'),
    created_at timestamptz NOT NULL DEFAULT now(),
    withdrawn_at timestamptz,
    withdrawal_reason text,
    CHECK ((status = 'withdrawn') = (withdrawn_at IS NOT NULL))
);
CREATE UNIQUE INDEX handoffs_one_current ON handoffs (dataset_id) WHERE status = 'current';
CREATE INDEX handoffs_run ON handoffs (run_id);
CREATE INDEX handoffs_dataset_recent ON handoffs (dataset_id, created_at DESC);

-- Backfill for databases created before the handoff lifecycle existed: keep one
-- operative handoff per batch from its most recently created approved run. The
-- unique index guarantees this never produces two current handoffs; older
-- approved runs simply have no operative handoff under the new rule.
INSERT INTO handoffs (id, dataset_id, run_id, status, action, review_ids)
SELECT DISTINCT ON (r.dataset_id)
    gen_random_uuid(),
    r.dataset_id,
    r.id,
    'current',
    r.report -> 'handoff' ->> 'action',
    COALESCE(r.report -> 'handoff' -> 'review_ids', '[]'::jsonb)
FROM runs r
JOIN reviews v ON v.run_id = r.id AND v.verdict = 'approve'
WHERE r.state = 'succeeded'
ORDER BY r.dataset_id, r.created_at DESC, r.id DESC;
