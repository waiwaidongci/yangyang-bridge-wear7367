from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


class HandoffItem(BaseModel):
    id: UUID
    dataset_id: UUID
    run_id: UUID
    status: str
    action: str
    review_ids: list[str]
    created_at: datetime
    withdrawn_at: datetime | None
    withdrawal_reason: str | None
